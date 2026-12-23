"""Hatırlatıcılar: memory.db'de saklanır, FRIDAY açıkken arka plandaki bir iş parçacığı zamanı gelince
Windows bildirimi gösterir ve (sesli moddaysa) söyler. Tekrarlı olanlar (her gün / hafta içi) yeniden kurulur."""
import contextlib
import math
import os
import sqlite3
import subprocess
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

_DEFAULT_DB_PATH = Path(__file__).parent / "memory.db"
DB_PATH = os.environ.get("FRIDAY_DB", _DEFAULT_DB_PATH)
_INITIAL_DB_PATH = DB_PATH
GUN = ["Pzt", "Sal", "Çar", "Per", "Cum", "Cmt", "Paz"]
REPEATS = {"": None, "günlük": 1, "hafta içi": "weekdays", "haftalık": 7}


def _db_path():
    if DB_PATH != _INITIAL_DB_PATH:
        return DB_PATH
    return os.environ.get("FRIDAY_DB", _DEFAULT_DB_PATH)


def _db():
    db = sqlite3.connect(_db_path(), timeout=5.0)
    db.execute("CREATE TABLE IF NOT EXISTS reminders (id INTEGER PRIMARY KEY, due TEXT, text TEXT, repeat TEXT, "
               "done INTEGER DEFAULT 0)")
    return db


def _parse(when):
    """'25' / '25 dk' = 25 dakika sonra; '18:30' = bugün (geçtiyse yarın); '2026-10-28 09:00' = tam tarih."""
    w = str(when).strip().lower().replace("dakika", "").replace("dk", "").strip()
    if w.endswith("."):
        w = w.rstrip(" .")
    now = datetime.now()
    if w.replace(".", "", 1).isdigit():
        mins = float(w)
        if not math.isfinite(mins) or mins < 0 or mins > 52560000:
            raise ValueError("geçersiz dakika")
        return now + timedelta(minutes=mins)
    for fmt in ("%Y-%m-%d %H:%M", "%d.%m.%Y %H:%M", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.strptime(w, fmt)
        except ValueError:
            pass
    t = datetime.strptime(w, "%H:%M")
    due = now.replace(hour=t.hour, minute=t.minute, second=0, microsecond=0)
    return due if due > now else due + timedelta(days=1)


def _next(due, repeat):
    step = REPEATS.get(repeat)
    if step == "weekdays":
        due += timedelta(days=1)
        while due.weekday() >= 5:
            due += timedelta(days=1)
        return due
    return due + timedelta(days=step) if step else None


def set_reminder(when: str, text: str, repeat: str = "") -> str:
    try:
        due = _parse(when)
    except (ValueError, OverflowError):
        return "Zaman anlaşılamadı. Dakika ('25'), saat ('18:30') ya da 'YYYY-AA-GG SS:DD' ver."
    repeat = (repeat or "").strip().lower()
    if repeat not in REPEATS:
        return f"Tekrar seçenekleri: {', '.join(r or 'boş' for r in REPEATS)}"
    with contextlib.closing(_db()) as db:
        db.execute("INSERT INTO reminders (due, text, repeat) VALUES (?, ?, ?)",
                   (due.isoformat(timespec="minutes"), str(text or ""), repeat))
        db.commit()
    return f"Hatırlatıcı kuruldu: {due:%d.%m.%Y %H:%M}" + (f" ({repeat})" if repeat else "") + f" — {text}"


def list_reminders() -> str:
    with contextlib.closing(_db()) as db:
        rows = db.execute("SELECT id, due, text, repeat FROM reminders WHERE done=0 ORDER BY due").fetchall()
    if not rows:
        return "Kurulu hatırlatıcı yok."
    lines = []
    for i, d, t, r in rows:
        try:
            due_str = f"{datetime.fromisoformat(d):%d.%m %H:%M}"
        except (TypeError, ValueError):
            due_str = str(d or "?")
        lines.append(f"#{i} {due_str}{' (' + r + ')' if r else ''}: {t}")
    return "\n".join(lines)


def cancel_reminder(reminder_id: str) -> str:
    try:
        rid = int(str(reminder_id).strip("# "))
    except (TypeError, ValueError):
        return "Geçersiz hatırlatıcı numarası."
    with contextlib.closing(_db()) as db:
        n = db.execute("UPDATE reminders SET done=1 WHERE id=? AND done=0", (rid,)).rowcount
        db.commit()
    return "İptal edildi." if n else "Bu numarada aktif hatırlatıcı yok."


def notify(title, text):
    """Windows bildirimi (ek paket gerektirmez; PowerShell'in kendi uygulama kimliğiyle gösterilir)."""
    esc = lambda s: s.replace("&", "&amp;").replace("<", "&lt;").replace("'", "''")  # noqa: E731
    ps = ("[Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime]>$null;"
          "[Windows.Data.Xml.Dom.XmlDocument,Windows.Data.Xml.Dom,ContentType=WindowsRuntime]>$null;"
          "$x=New-Object Windows.Data.Xml.Dom.XmlDocument;"
          f"$x.LoadXml('<toast scenario=\"reminder\"><visual><binding template=\"ToastGeneric\"><text>{esc(title)}</text>"
          f"<text>{esc(text)}</text></binding></visual><actions><action content=\"Tamam\" arguments=\"ok\"/></actions></toast>');"
          "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("
          "'{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe')"
          ".Show([Windows.UI.Notifications.ToastNotification]::new($x))")
    try:  # bildirim gösterilemese de hatırlatıcı döngüsü takılmasın
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, timeout=20,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        pass


def start(on_due):
    """Arka plan döngüsü: her 20 sn'de zamanı gelenleri bulur, on_due(text) çağırır. Kaçırılanlar (FRIDAY kapalıyken
    zamanı geçenler) açılışta 'gecikmeli' olarak bildirilir."""
    def loop():
        while True:
            try:
                now = datetime.now()
                with contextlib.closing(_db()) as db:
                    due_rows = db.execute(
                        "SELECT id, due, text, repeat FROM reminders WHERE done=0 AND due<=?",
                        (now.isoformat(timespec="minutes"),)).fetchall()
                    for i, due, text, repeat in due_rows:
                        try:
                            d = datetime.fromisoformat(due)
                        except (TypeError, ValueError):
                            db.execute("UPDATE reminders SET done=1 WHERE id=?", (i,))
                            db.commit()
                            continue
                        late = now - d > timedelta(minutes=5)
                        try:
                            on_due(text + (f" (gecikmeli, {d:%d.%m %H:%M} içindi)" if late else ""))
                        except Exception:
                            pass
                        nxt = _next(d, (repeat or "").strip().lower())
                        while nxt and nxt <= now:
                            nxt = _next(nxt, (repeat or "").strip().lower())
                        if nxt:
                            db.execute("UPDATE reminders SET due=? WHERE id=?", (nxt.isoformat(timespec="minutes"), i))
                        else:
                            db.execute("UPDATE reminders SET done=1 WHERE id=?", (i,))
                        db.commit()
            except Exception:
                pass
            time.sleep(20)
    threading.Thread(target=loop, daemon=True).start()


# --- Yerel takvim: etkinlikler + otomatik hatırlatma -------------------------------------------------------
def _cal():
    db = _db()
    db.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, start TEXT, title TEXT, note TEXT, "
               "reminder_id INTEGER)")
    return db


def add_event(start: str, title: str, remind_minutes: str = "30", note: str = "") -> str:
    """start: '2026-10-31 15:00' ya da '15:00' (bugün/yarın). remind_minutes: kaç dk önce hatırlatılsın (0 = yok)."""
    try:
        when = _parse(start)
    except (ValueError, OverflowError):
        return "Tarih anlaşılamadı. 'YYYY-AA-GG SS:DD' ya da 'SS:DD' ver."
    try:
        mins_f = float(remind_minutes if remind_minutes not in (None, "") else 0)
        if not math.isfinite(mins_f) or mins_f < 0 or mins_f > 52560000:
            raise ValueError
        mins = int(mins_f)
        rem_due = when - timedelta(minutes=mins)
    except (TypeError, ValueError, OverflowError):
        return "Hatırlatma dakikası geçerli bir sayı olmalı (ör. 30 veya 0)."
    with contextlib.closing(_cal()) as db:
        rid = None
        if mins > 0 and rem_due > datetime.now():
            cur = db.execute("INSERT INTO reminders (due, text, repeat) VALUES (?, ?, '')",
                             (rem_due.isoformat(timespec="minutes"),
                              f"{mins} dakika sonra: {title} ({when:%H:%M})"))
            rid = cur.lastrowid
        db.execute("INSERT INTO events (start, title, note, reminder_id) VALUES (?, ?, ?, ?)",
                   (when.isoformat(timespec="minutes"), str(title or ""), str(note or ""), rid))
        db.commit()
    return f"Takvime eklendi: {when:%d.%m.%Y} {GUN[when.weekday()]} {when:%H:%M} — {title}" + (f" ({mins} dk önce hatırlatılacak)" if rid else "")


def list_events(days: str = "7", start_date: str = "") -> str:
    """Bugünden (ya da start_date'ten, 'YYYY-AA-GG') itibaren `days` gün içindeki etkinlikler."""
    try:
        start = datetime.strptime(start_date, "%Y-%m-%d") if start_date else datetime.now().replace(hour=0, minute=0)
    except ValueError:
        return "start_date biçimi YYYY-AA-GG olmalı."
    try:
        d_val = float(days if days not in (None, "") else 7)
        if not math.isfinite(d_val) or d_val < 0 or d_val > 36500:
            raise ValueError
        end = start + timedelta(days=int(d_val))
    except (TypeError, ValueError, OverflowError):
        return "Gün sayısı geçerli bir sayı olmalı (ör. 7)."
    with contextlib.closing(_cal()) as db:
        rows = db.execute("SELECT id, start, title, note FROM events WHERE start >= ? AND start < ? ORDER BY start",
                          (start.isoformat(timespec="minutes"), end.isoformat(timespec="minutes"))).fetchall()
    if not rows:
        return f"{start:%d.%m} - {end:%d.%m} arasında etkinlik yok."
    lines = []
    for i, s, t, n in rows:
        try:
            d = datetime.fromisoformat(s)
            lines.append(f"#{i} {d:%d.%m} {GUN[d.weekday()]} {d:%H:%M} {t}" + (f" — {n}" if n else ""))
        except (TypeError, ValueError):
            lines.append(f"#{i} {s or '?'} {t}" + (f" — {n}" if n else ""))
    return "\n".join(lines)


def delete_event(event_id: str) -> str:
    try:
        eid = int(str(event_id).strip("# "))
    except (TypeError, ValueError):
        return "Geçersiz etkinlik numarası."
    with contextlib.closing(_cal()) as db:
        row = db.execute("SELECT reminder_id FROM events WHERE id=?", (eid,)).fetchone()
        if not row:
            return "Bu numarada etkinlik yok."
        db.execute("DELETE FROM events WHERE id=?", (eid,))
        if row[0]:
            db.execute("UPDATE reminders SET done=1 WHERE id=?", (row[0],))
        db.commit()
    return "Etkinlik silindi."


TOOLS = {f.__name__: f for f in (set_reminder, list_reminders, cancel_reminder, add_event, list_events, delete_event)}
TOOL_SPECS = [
    {"type": "function", "function": {"name": "set_reminder",
     "description": "Hatırlatıcı/alarm/zamanlayıcı kur. Zamanı geldiğinde Windows bildirimi ve sesli uyarı verilir",
     "parameters": {"type": "object", "properties": {
         "when": {"type": "string", "description": "Dakika ('25'), saat ('18:30') ya da tam tarih ('2026-10-28 09:00')"},
         "text": {"type": "string", "description": "Hatırlatılacak şey"},
         "repeat": {"type": "string", "description": "boş | günlük | hafta içi | haftalık"}},
         "required": ["when", "text"]}}},
    {"type": "function", "function": {"name": "list_reminders", "description": "Kurulu hatırlatıcıları listele",
     "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {"name": "cancel_reminder", "description": "Hatırlatıcıyı numarasıyla iptal et",
     "parameters": {"type": "object", "properties": {"reminder_id": {"type": "string"}}, "required": ["reminder_id"]}}},
    {"type": "function", "function": {"name": "add_event",
     "description": "Takvime etkinlik/randevu/toplantı ekle (varsayılan 30 dk önce hatırlatır). Göreli günleri "
                    "('cuma', 'yarın') mesajdaki [Şu an] tarihine göre YYYY-AA-GG'ye çevir",
     "parameters": {"type": "object", "properties": {
         "start": {"type": "string", "description": "'YYYY-AA-GG SS:DD'"}, "title": {"type": "string"},
         "remind_minutes": {"type": "string", "description": "Kaç dk önce hatırlatılsın, 0 = yok"},
         "note": {"type": "string"}}, "required": ["start", "title"]}}},
    {"type": "function", "function": {"name": "list_events",
     "description": "Takvimdeki etkinlikler ('yarın ne var', 'bu hafta programım')",
     "parameters": {"type": "object", "properties": {
         "days": {"type": "string", "description": "Kaç gün (varsayılan 7)"},
         "start_date": {"type": "string", "description": "YYYY-AA-GG, boş = bugün"}}, "required": []}}},
    {"type": "function", "function": {"name": "delete_event", "description": "Etkinliği numarasıyla sil",
     "parameters": {"type": "object", "properties": {"event_id": {"type": "string"}}, "required": ["event_id"]}}},
]
