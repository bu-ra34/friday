"""Dinleyip düşünme (overhear): sahibin tesadüfen duyulan kısa sözlerinin kalıcı deposu.

voice.ON_OVERHEAR buraya bağlanır (friday.py) ve yakaladığı snippet'i store() ile yazar. idle.py'nin 'overhear' işi
recent_unprocessed() ile okur, beyinle düşünür, mark_processed() ile işaretler. FRIDAY_DB-duyarlı: testlerde geçici
kopyaya yazar, GERÇEK memory.db'ye asla dokunmaz. Son MAX_ROWS kayıt tutulur (eskiler atılır). voice.py DB bilmesin
diye depo buradadır; burada ses/model yoktur.

Beynin çıkardığı kalıcı bilgiler doğrudan hafızaya girmez: propose_fact() ile 'overheard_facts' tablosunda bekler, sahip
İç ses'te onaylayınca (approve_fact) aynı işlemde facts tablosuna "@overhear" kaynağıyla yazılır. Aç/kapat tercihi de
'settings' tablosunda kalıcıdır (get_enabled/set_enabled).
"""
import os
import sqlite3
import string
import threading
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).parent
MAX_ROWS = 500  # yaklaşık son 500 snippet tutulur
MAX_PENDING = 20  # onay bekleyen bilgi sayısı üst sınırı; doluysa yenisi atılır
MAX_FACT = 500  # bilgi metni en fazla bu kadar karakter
BUSY_TIMEOUT = 5.0  # kilitli veritabanını en fazla bu kadar saniye bekler (testler kısaltır)
_lock = threading.RLock()
_db = None


def db():
    global _db
    with _lock:
        if _db is None:
            _db = sqlite3.connect(os.environ.get("FRIDAY_DB", BASE / "memory.db"), check_same_thread=False,
                                  timeout=BUSY_TIMEOUT)
            _db.execute("CREATE TABLE IF NOT EXISTS overheard (id INTEGER PRIMARY KEY, ts TEXT, text TEXT,"
                        " processed INTEGER DEFAULT 0)")
            _db.execute("CREATE TABLE IF NOT EXISTS overheard_facts (id INTEGER PRIMARY KEY, ts TEXT, text TEXT,"
                        " status TEXT DEFAULT 'pending')")
            _db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
            _db.commit()
        return _db


def store(text, ts=None):
    """Bir overhear snippet'ini saklar ve son MAX_ROWS kaydı tutacak şekilde eskileri atar. ts: epoch saniye (yoksa
    şimdi). voice.ON_OVERHEAR buna bağlanır."""
    text = " ".join((text or "").split())[:1000]
    if not text:
        return
    stamp = datetime.fromtimestamp(ts) if ts else datetime.now()
    d = db()
    with _lock, d:  # `with d`: yazma başarısız olursa geri alınır (yarım işlem sonraki commit'e kalmaz)
        nt = norm(text)
        for prev_text, prev_ts in d.execute("SELECT text, ts FROM overheard ORDER BY id DESC LIMIT 10").fetchall():
            if norm(prev_text) != nt:
                continue
            try:
                if abs((stamp - datetime.fromisoformat(prev_ts)).total_seconds()) < 60:
                    return
            except Exception:
                return
        d.execute("INSERT INTO overheard (ts, text, processed) VALUES (?,?,0)",
                  (stamp.isoformat(timespec="seconds"), text))
        d.execute("DELETE FROM overheard WHERE id <= (SELECT MAX(id) FROM overheard) - ?", (MAX_ROWS,))


def recent_unprocessed(n=20):
    """Henüz işlenmemiş en eski n snippet (eskiden yeniye): [{id, ts, text}]."""
    d = db()
    with _lock:
        rows = d.execute("SELECT id, ts, text FROM overheard WHERE processed=0 ORDER BY id LIMIT ?",
                         (int(n),)).fetchall()
    return [{"id": i, "ts": t, "text": x} for i, t, x in rows]


def mark_processed(ids):
    """Verilen id'leri işlendi olarak işaretler."""
    ids = [(int(i),) for i in ids]
    if not ids:
        return
    d = db()
    with _lock, d:
        d.executemany("UPDATE overheard SET processed=1 WHERE id=?", ids)


# --- bilgi önerileri: onay bekleyen kalıcı bilgiler ------------------------------------------------------------
_PUNCT = string.punctuation + "…“”‘’«»–—" + string.whitespace


def norm(text):
    """Karşılaştırma için sadeleştirir: Türkçe-güvenli küçük harf (İ->i, I->ı), boşluklar tek, baş/son noktalama atılır."""
    text = (text or "").replace("İ", "i").replace("I", "ı").casefold().replace("i\u0307", "i")
    return " ".join(text.split()).strip(_PUNCT)


def is_duplicate(text, known=()):
    """Sadeleştirilmiş hâliyle known'da ya da overheard_facts'te (her durumda) zaten var mı (boş metin de sayılır)."""
    key = norm(text)
    if not key or key in {norm(k) for k in known}:
        return True
    d = db()
    with _lock:
        return any(norm(t) == key for (t,) in d.execute("SELECT text FROM overheard_facts"))


def propose_fact(text, known=()):
    """Kalıcı bilgi önerisini onay beklemek üzere saklar; id döner. Boşsa, aynısı (ne durumda olursa olsun: reddedilen
    bir daha sorulmaz) zaten varsa, known'da (facts metinleri) varsa ya da bekleyen MAX_PENDING doluysa None."""
    text = " ".join((text or "").split())[:MAX_FACT]
    key = norm(text)
    if not key or key in {norm(k) for k in known}:
        return None
    d = db()
    with _lock, d:
        if any(norm(t) == key for (t,) in d.execute("SELECT text FROM overheard_facts")):
            return None
        if d.execute("SELECT COUNT(*) FROM overheard_facts WHERE status='pending'").fetchone()[0] >= MAX_PENDING:
            return None
        cur = d.execute("INSERT INTO overheard_facts (ts, text, status) VALUES (?, ?, 'pending')",
                        (datetime.now().isoformat(timespec="seconds"), text))
        return cur.lastrowid


def pending_facts():
    """Onay bekleyen bilgiler (eskiden yeniye): [{id, ts, text}]."""
    d = db()
    with _lock:
        rows = d.execute("SELECT id, ts, text FROM overheard_facts WHERE status='pending' ORDER BY id").fetchall()
    return [{"id": i, "ts": t, "text": x} for i, t, x in rows]


def approve_fact(fid):
    """Bekleyen bilgiyi TEK işlemde onaylar: facts tablosuna "@overhear" kaynağıyla yazar (sadeleştirilmiş hâliyle aynısı
    zaten varsa yazmaz) ve durumu 'approved' yapar; ikisi birlikte kalıcı olur ya da hiçbiri (kilit/hata: geri alınır,
    bilgi beklemeye devam eder, istisna çağırana gider). Metni döner; bekleyen değilse None. facts'e overhear'ın kendi
    bağlantısıyla yazılır: friday.DB aynı dosyayı okuduğundan build_system hemen görür."""
    d = db()
    with _lock:
        d.execute("CREATE TABLE IF NOT EXISTS facts (id INTEGER PRIMARY KEY, ts TEXT, text TEXT, source TEXT)")
        with d:
            row = d.execute("SELECT text FROM overheard_facts WHERE id=? AND status='pending'", (int(fid),)).fetchone()
            if not row:
                return None
            if norm(row[0]) not in {norm(t) for (t,) in d.execute("SELECT text FROM facts")}:
                d.execute("INSERT INTO facts (ts, text, source) VALUES (?,?,?)",
                          (datetime.now().isoformat(), row[0], "@overhear"))
            d.execute("UPDATE overheard_facts SET status='approved' WHERE id=?", (int(fid),))
    return row[0]


def resolve_fact(fid, ok):
    """Bekleyen bilgiyi onaylar (approve_fact: hafızaya yazar) ya da reddeder ('rejected'). Onaylandıysa metni döner;
    reddedildiyse, id yoksa ya da zaten karara bağlanmışsa None."""
    if ok:
        return approve_fact(fid)
    d = db()
    with _lock, d:
        d.execute("UPDATE overheard_facts SET status='rejected' WHERE id=? AND status='pending'", (int(fid),))
    return None


def pending_full():
    """Bekleyen bilgi sayısı MAX_PENDING'e ulaştı mı (yeni öneriler atılır)."""
    d = db()
    with _lock:
        return d.execute("SELECT COUNT(*) FROM overheard_facts WHERE status='pending'").fetchone()[0] >= MAX_PENDING


# --- ayar: dinleyip düşünme açık mı (yeniden başlatmada korunur) --------------------------------------------------
def get_enabled(default=True):
    """Kalıcı aç/kapat tercihi; hiç kaydedilmediyse default."""
    d = db()
    with _lock:
        row = d.execute("SELECT value FROM settings WHERE key='overhear'").fetchone()
    return default if row is None else row[0] == "1"


def set_enabled(on):
    d = db()
    with _lock, d:
        d.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('overhear', ?)", ("1" if on else "0",))
