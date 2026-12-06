"""FRIDAY Harici Kanallar (Telegram Bot & Günlük Yönetici Brifingi).

%100 Python standart kütüphanesi ile çalışır (harici pip bağımlılığı yoktur).
Güvenlik kuralları:
- Tüm gelen Telegram güncellemeleri yalnızca kayıtlı `owner_chat_id` üzerinden kabul edilir.
- Yetkisiz `chat_id` denemeleri `workflows.record_audit(..., status="rejected")` ile denetim kaydına yazılır.
- Fatura onayı yalnızca doğrulanmış sahip (owner) satır içi buton tıklaması (`approve_inv:<id>`) ile yapılır.
- `telegram_status()` ham `bot_token` değerini asla döndürmez (`...XXXX` biçiminde maskeler).
"""
import json
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

import rag
import workflows

try:
    import automation
except ImportError:  # eşzamanlı kurulum / erken import durumunda güvenli yedek
    automation = None

try:
    import skills
except ImportError:
    skills = None

BASE = Path(__file__).parent
CONFIG_FILE = BASE / "channels.json"
API_BASE = "https://api.telegram.org"

SECTION = "channels"
HINTS = (
    r"telegram\w*|brifing\w*|briefing\w*|bildirim\w*|kanal\w*|"
    r"özet gönder|mesaj gönder|yönetici özeti"
)
GUIDE = (
    "Telegram ve günlük yönetici brifingi araçları: anlık özet üretmek için briefing_now, "
    "kayıtlı sahip Telegram sohbetine mesaj göndermek için telegram_send kullan. "
    "Başka birine WhatsApp mesajı istenirse telegram_send değil phone_do(action='whatsapp', arg='kişi|mesaj'); "
    "Instagram DM için phone_do(action='instagram', arg='kullanıcıadı|mesaj')."
)

ON_NOTICE = None     # callable(str)
CHAT_HANDLER = None  # callable(str) -> str

_DEFAULT_TIMES = ["08:30", "18:30"]
_TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")

_cfg_lock = threading.Lock()
_poll_lock = threading.Lock()
_poll_offset = 0
_poll_epoch = 0
_sched_lock = threading.Lock()
_sched_started = False
_stop_event = threading.Event()
_sched_thread: threading.Thread | None = None
_BOT_TOKEN_RE = re.compile(r"\bbot[0-9A-Za-z:_-]+")


def _mod_automation():
    global automation
    if automation is None:
        import automation as _auto
        automation = _auto
    return automation


def _mod_skills():
    global skills
    if skills is None:
        import skills as _sk
        skills = _sk
    return skills


def _default_config() -> dict:
    return {
        "telegram": {
            "enabled": False,
            "bot_token": "",
            "owner_chat_id": "",
            "briefing_times": list(_DEFAULT_TIMES),
        }
    }


def _normalize_times(times) -> list[str]:
    if times is None:
        return list(_DEFAULT_TIMES)
    if isinstance(times, str):
        raw_items = [x.strip() for x in times.split(",") if x.strip()]
    elif isinstance(times, (list, tuple)):
        raw_items = [str(x or "").strip() for x in times if str(x or "").strip()]
    else:
        raise ValueError("briefing_times liste olmalıdır (örn. ['08:30', '18:30']).")
    out: list[str] = []
    for item in raw_items:
        if not _TIME_RE.match(item):
            raise ValueError(f"Geçersiz brifing saati (HH:MM olmalı): {item}")
        if item not in out:
            out.append(item)
    return out


def _mask_token(token: str) -> str:
    t = str(token or "").strip()
    if not t:
        return ""
    if len(t) <= 4:
        return "..." + ("*" * len(t))
    return "..." + t[-4:]


def _redact_bot_token(text: str, token: str = "") -> str:
    out = _BOT_TOKEN_RE.sub("bot***", str(text or ""))
    tok = str(token or "").strip()
    if tok:
        out = out.replace(tok, "***")
    return out


def load_config() -> dict:
    """channels.json yapılandırmasını okur; eksik/bozuksa güvenli varsayılanları döndürür."""
    default = _default_config()
    with _cfg_lock:
        if not CONFIG_FILE.is_file():
            return default
        try:
            raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            return default
    if not isinstance(raw, dict):
        return default
    tg = raw.get("telegram") if isinstance(raw.get("telegram"), dict) else raw
    times = default["telegram"]["briefing_times"]
    if "briefing_times" in tg:
        try:
            times = _normalize_times(tg.get("briefing_times"))
        except ValueError:
            times = list(_DEFAULT_TIMES)
    return {
        "telegram": {
            "enabled": bool(tg.get("enabled", False)),
            "bot_token": str(tg.get("bot_token") or "").strip(),
            "owner_chat_id": str(tg.get("owner_chat_id") or "").strip(),
            "briefing_times": times,
        }
    }


def save_telegram_config(
    bot_token: str = "",
    owner_chat_id: str = "",
    enabled: bool = True,
    briefing_times: list[str] | None = None,
) -> dict:
    """Telegram yapılandırmasını kaydeder; boş bot_token mevcut token'ı korur."""
    global _poll_offset, _poll_epoch
    existing = load_config()["telegram"]
    new_token = str(bot_token or "").strip() or existing.get("bot_token", "")
    new_chat_id = str(owner_chat_id or "").strip()
    if bool(enabled) and (not new_token or not new_chat_id):
        raise ValueError("Telegram'ı etkinleştirmek için bot_token ve owner_chat_id gerekli.")
    if briefing_times is None:
        new_times = list(existing.get("briefing_times") or _DEFAULT_TIMES)
    else:
        new_times = _normalize_times(briefing_times)

    payload = {
        "telegram": {
            "enabled": bool(enabled),
            "bot_token": new_token,
            "owner_chat_id": new_chat_id,
            "briefing_times": new_times,
        }
    }
    with _cfg_lock:
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if new_token != existing.get("bot_token", ""):
        with _poll_lock:
            _poll_offset = 0
            _poll_epoch += 1
    return telegram_status()


def telegram_status() -> dict:
    """Ham bot_token'ı asla döndürmeden Telegram kanal durumunu verir."""
    tg = load_config()["telegram"]
    token = tg.get("bot_token", "")
    chat_id = tg.get("owner_chat_id", "")
    is_enabled = bool(tg.get("enabled", False))
    is_configured = bool(token and chat_id)
    thread_ok = _sched_thread is None or _sched_thread.is_alive()
    return {
        "enabled": is_enabled,
        "configured": is_configured,
        "owner_chat_id": chat_id,
        "token_masked": _mask_token(token),
        "briefing_times": list(tg.get("briefing_times") or []),
        "running": bool(_sched_started and thread_ok and is_enabled and is_configured),
    }


def build_daily_briefing() -> str:
    """Günlük Türkçe yönetici brifingini derler."""
    now_str = datetime.now().strftime("%d.%m.%Y %H:%M")

    try:
        workspace = _mod_skills().get_active_workspace()
    except Exception:
        workspace = "genel"

    try:
        drafts = workflows.list_invoices_data(status="draft")
    except Exception:
        drafts = []

    try:
        wfs = workflows.list_workflows_data()
    except Exception:
        wfs = []

    try:
        audits = workflows.recent_audit(8)
    except Exception:
        audits = []

    try:
        roi = _mod_automation().roi_summary()
    except Exception:
        roi = {}

    try:
        docs = rag.list_docs(5)
    except Exception:
        docs = []

    active_wfs = sum(1 for w in wfs if w.get("enabled"))
    lines = [
        f"📊 FRIDAY Yönetici Brifingi ({now_str})",
        f"🗂️ Çalışma Alanı: {workspace}",
        "",
        f"🧾 Onay Bekleyen Taslak Faturalar ({len(drafts)}):",
    ]
    if drafts:
        for d in drafts[:5]:
            lines.append(f"• [{d['id']}] {d['customer']} · {d['total']} {d['currency']}")
    else:
        lines.append("• Bekleyen taslak fatura yok.")

    lines.extend([
        "",
        f"⚙️ İş Akışları: {active_wfs}/{len(wfs)} aktif",
        (
            "📈 ROI Özeti: "
            f"{roi.get('docs_indexed', 0)} belge | "
            f"{roi.get('invoices_approved', 0)} onaylı fatura ({roi.get('approved_total_try', '0.00')} TRY) | "
            f"{roi.get('snapshots_count', 0)} anlık görüntü | "
            f"{roi.get('watch_rules_count', 0)} izleme | "
            f"~{roi.get('est_minutes_saved', 0)} dk tasarruf"
        ),
        "",
        f"📚 Son Belgeler ({len(docs)}):",
    ])
    if docs:
        lines.append("• " + ", ".join(str(d.get("title") or d.get("doc_id") or "") for d in docs[:5]))
    else:
        lines.append("• Bilgi bankasında henüz belge yok.")

    lines.append("")
    lines.append(f"🛡️ Son Denetim Kayıtları ({len(audits)}):")
    if audits:
        for a in audits[:5]:
            ts_short = str(a.get("ts") or "")[:16].replace("T", " ")
            lines.append(f"• [{ts_short}] {a.get('category')}/{a.get('action')}: {str(a.get('summary') or '')[:80]}")
    else:
        lines.append("• Denetim kaydı yok.")

    return "\n".join(lines)


def _chunk_text(text: str, limit: int = 3800) -> list[str]:
    clean = str(text or "")
    if not clean:
        return []
    if len(clean) <= limit:
        return [clean]
    chunks: list[str] = []
    rest = clean
    while len(rest) > limit:
        cut = rest.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = limit
        chunks.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip("\n")
    if rest:
        chunks.append(rest)
    return chunks


class TelegramBot:
    """Telegram Bot API istemcisi ve sahip doğrulamalı komut/buton işleyicisi."""

    def __init__(self, token: str = "", owner_chat_id: str = ""):
        if not token and not owner_chat_id:
            tg = load_config()["telegram"]
            token = tg.get("bot_token", "")
            owner_chat_id = tg.get("owner_chat_id", "")
        self.token = str(token or "").strip()
        self.owner_chat_id = str(owner_chat_id or "").strip()

    def api_call(self, method: str, payload: dict | None = None, timeout: float = 30.0) -> dict:
        if not self.token:
            return {"ok": False, "description": "Telegram bot token ayarlı değil."}
        url = f"{API_BASE.rstrip('/')}/bot{self.token}/{str(method).lstrip('/')}"
        body = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {"ok": True, "result": parsed}
        except urllib.error.HTTPError as e:
            err_body = ""
            try:
                err_body = e.read().decode("utf-8", errors="replace")
                parsed = json.loads(err_body)
                if isinstance(parsed, dict):
                    if isinstance(parsed.get("description"), str):
                        parsed["description"] = _redact_bot_token(parsed["description"], self.token)
                    return parsed
            except Exception:
                pass
            desc = _redact_bot_token(err_body or str(e), self.token)
            return {"ok": False, "error_code": e.code, "description": desc}
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
            return {"ok": False, "description": _redact_bot_token(str(e), self.token)}

    def send_message(self, text: str, reply_markup: dict | None = None) -> list[dict]:
        if not self.token or not self.owner_chat_id:
            return [{"ok": False, "description": "Telegram yapılandırılmamış."}]
        chunks = _chunk_text(text, limit=3800)
        if not chunks:
            return []
        results: list[dict] = []
        for idx, chunk in enumerate(chunks):
            payload: dict = {"chat_id": self.owner_chat_id, "text": chunk}
            if reply_markup is not None and idx == len(chunks) - 1:
                payload["reply_markup"] = reply_markup
            results.append(self.api_call("sendMessage", payload))
        return results

    def _reject_unauthorized(self, chat_id, user_id) -> dict:
        workflows.record_audit(
            "telegram",
            "unauthorized_blocked",
            str(chat_id or ""),
            f"Yetkisiz Telegram erişimi engellendi (chat_id={chat_id}, user_id={user_id})",
            details={"chat_id": str(chat_id or ""), "user_id": str(user_id or "")},
            status="rejected",
            actor="telegram",
        )
        return {"ok": False, "reason": "unauthorized"}

    def _is_owner_chat(self, chat_id, from_id=None, chat_type: str = "private") -> bool:
        owner = str(self.owner_chat_id or "").strip()
        if not owner or str(chat_id or "").strip() != owner:
            return False
        uid = "" if from_id is None else str(from_id).strip()
        ctype = str(chat_type or "").strip().lower()
        if uid or ctype != "private":
            return uid == owner
        return True

    def _handle_callback(self, cb: dict) -> dict:
        msg = cb.get("message") or {}
        chat = msg.get("chat") or {}
        chat_id = chat.get("id", "")
        chat_type = chat.get("type", "")
        user_id = (cb.get("from") or {}).get("id", "")
        if not self._is_owner_chat(chat_id, from_id=user_id, chat_type=chat_type):
            return self._reject_unauthorized(chat_id, user_id)

        cb_id = str(cb.get("id") or "")
        data = str(cb.get("data") or "").strip()

        if data.startswith("approve_inv:"):
            draft_id = data.split(":", 1)[1].strip()
            try:
                res = workflows.approve_invoice_data(draft_id, confirm_fn=lambda k, t: True)
            except Exception as e:
                res = {"ok": False, "status": "error", "message": f"Fatura onaylanamadı: {e}"}
            out_msg = str(res.get("message") or "İşlem tamamlandı.")
            if cb_id:
                self.api_call("answerCallbackQuery", {"callback_query_id": cb_id, "text": out_msg[:180]})
            self.send_message(out_msg)
            return {"ok": bool(res.get("ok")), "action": "approve_inv", "draft_id": draft_id, "result": res}

        if data.startswith("cancel_inv:"):
            draft_id = data.split(":", 1)[1].strip()
            ok = workflows.cancel_invoice_data(draft_id)
            out_msg = (
                f"Fatura taslağı iptal edildi: {draft_id}"
                if ok
                else f"Fatura taslağı iptal edilemedi veya bulunamadı: {draft_id}"
            )
            if cb_id:
                self.api_call("answerCallbackQuery", {"callback_query_id": cb_id, "text": out_msg[:180]})
            self.send_message(out_msg)
            return {"ok": ok, "action": "cancel_inv", "draft_id": draft_id}

        if cb_id:
            self.api_call("answerCallbackQuery", {"callback_query_id": cb_id, "text": "Bilinmeyen işlem."})
        return {"ok": False, "reason": "unknown_callback"}

    def handle_update(self, update: dict) -> dict:
        if not isinstance(update, dict):
            return self._reject_unauthorized("", "")

        if "callback_query" in update and isinstance(update["callback_query"], dict):
            return self._handle_callback(update["callback_query"])

        msg = update.get("message") or update.get("edited_message") or {}
        chat = msg.get("chat") or {}
        chat_id = chat.get("id", "")
        chat_type = chat.get("type", "")
        user_id = (msg.get("from") or {}).get("id", "")
        if not self._is_owner_chat(chat_id, from_id=user_id, chat_type=chat_type):
            return self._reject_unauthorized(chat_id, user_id)

        text = str(msg.get("text") or "").strip()
        if not text:
            return {"ok": True, "action": "empty"}

        parts = text.split(None, 1)
        cmd = parts[0].split("@", 1)[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd == "/durum":
            try:
                roi = _mod_automation().roi_summary()
            except Exception:
                roi = {}
            try:
                ws = _mod_skills().get_active_workspace()
            except Exception:
                ws = "genel"
            drafts = workflows.list_invoices_data(status="draft", limit=10)
            reply = (
                f"🟢 FRIDAY Çevrimiçi\n"
                f"• Çalışma Alanı: {ws}\n"
                f"• Bekleyen Fatura Taslağı: {len(drafts)}\n"
                f"• İndeksli Belge: {roi.get('docs_indexed', 0)}\n"
                f"• Onaylı Fatura: {roi.get('invoices_approved', 0)} ({roi.get('approved_total_try', '0.00')} TRY)\n"
                f"• Tahmini Tasarruf: ~{roi.get('est_minutes_saved', 0)} dk"
            )
            self.send_message(reply)
            return {"ok": True, "command": "/durum", "reply": reply}

        if cmd == "/brifing":
            reply = build_daily_briefing()
            self.send_message(reply)
            return {"ok": True, "command": "/brifing", "reply": reply}

        if cmd == "/faturalar":
            drafts = workflows.list_invoices_data(status="draft", limit=10)
            if not drafts:
                reply = "Onay bekleyen taslak fatura yok."
                self.send_message(reply)
                return {"ok": True, "command": "/faturalar", "count": 0, "reply": reply}
            lines = [f"🧾 Taslak Faturalar ({len(drafts)}):"]
            keyboard = []
            for d in drafts:
                lines.append(f"• [{d['id']}] {d['customer']} (VKN/TCKN: {d['tax_id']}) · {d['total']} {d['currency']}")
                keyboard.append([
                    {"text": "✅ Onayla " + d["id"], "callback_data": "approve_inv:" + d["id"]},
                    {"text": "❌ İptal", "callback_data": "cancel_inv:" + d["id"]},
                ])
            reply = "\n".join(lines)
            self.send_message(reply, reply_markup={"inline_keyboard": keyboard})
            return {"ok": True, "command": "/faturalar", "count": len(drafts), "reply": reply}

        if cmd == "/ara":
            if not arg:
                reply = "Kullanım: /ara <aranacak ifade>"
            else:
                hits = rag.search(arg, top_k=3)
                if not hits:
                    reply = f"Bilgi bankasında '{arg}' için eşleşen kayıt bulunamadı."
                else:
                    reply = "\n\n".join(
                        f"[{h['title']} · skor {h['score']:.2f}]\n{h['text'][:450]}"
                        for h in hits
                    )
            self.send_message(reply)
            return {"ok": True, "command": "/ara", "query": arg, "reply": reply}

        if cmd in ("/start", "/yardim", "/help"):
            reply = (
                "🤖 FRIDAY Telegram Komutları:\n"
                "• /durum — Sistem ve ROI özeti\n"
                "• /brifing — Günlük yönetici brifingi\n"
                "• /faturalar — Taslak faturalar ve tek tıkla onay\n"
                "• /ara <sorgu> — Bilgi bankasında arama"
            )
            self.send_message(reply)
            return {"ok": True, "command": cmd, "reply": reply}

        if callable(CHAT_HANDLER):
            handler = CHAT_HANDLER

            def _run_chat():
                try:
                    reply = str(handler(text) or "").strip() or "Tamam."
                except Exception as e:
                    reply = f"İstek işlenirken hata oluştu: {e}"
                try:
                    self.send_message(reply)
                except Exception:
                    pass

            threading.Thread(target=_run_chat, name="friday-tg-chat", daemon=True).start()
            return {"ok": True, "command": "chat", "queued": True}

        reply = (
            "FRIDAY sohbet motoru şu an çevrimdışı. "
            "Kullanılabilir komutlar: /durum, /brifing, /faturalar, /ara <sorgu>"
        )
        self.send_message(reply)
        return {"ok": True, "command": "chat", "reply": reply}


def notify_owner(text: str) -> bool:
    """Telegram yapılandırılmış ve etkinse sahip sohbetine bildirim gönderir."""
    msg = str(text or "").strip()
    if not msg:
        return False
    try:
        cfg = load_config()["telegram"]
        token = str(cfg.get("bot_token") or "").strip()
        chat_id = str(cfg.get("owner_chat_id") or "").strip()
        if not (cfg.get("enabled") and token and chat_id):
            return False
        bot = TelegramBot(token, chat_id)
        results = bot.send_message(msg)
        return bool(results) and all(isinstance(r, dict) and r.get("ok") for r in results)
    except Exception:
        return False


def start_channels():
    """Telegram polling ve zamanlanmış günlük brifing daemon iş parçacığını başlatır (idempotent)."""
    global _sched_started, _sched_thread, _poll_offset
    with _sched_lock:
        if _sched_started:
            return
        _sched_started = True
        _stop_event.clear()

    def _loop():
        global _poll_offset
        last_token = ""
        last_checked_min = ""
        sent_stamps: set[str] = set()
        while not _stop_event.is_set():
            try:
                cfg = load_config()["telegram"]
                enabled = bool(cfg.get("enabled"))
                token = str(cfg.get("bot_token") or "").strip()
                chat_id = str(cfg.get("owner_chat_id") or "").strip()
                if not (enabled and token and chat_id):
                    _stop_event.wait(5.0)
                    continue

                if token != last_token:
                    with _poll_lock:
                        _poll_offset = 0
                    last_token = token

                with _poll_lock:
                    cur_offset = _poll_offset
                    cur_epoch = _poll_epoch

                bot = TelegramBot(token, chat_id)
                res = bot.api_call(
                    "getUpdates",
                    {"offset": cur_offset, "timeout": 15, "allowed_updates": ["message", "callback_query"]},
                    timeout=20.0,
                )
                if _stop_event.is_set():
                    break
                if res.get("ok"):
                    new_offset = cur_offset
                    updates = res.get("result")
                    if isinstance(updates, list):
                        for upd in updates:
                            if not isinstance(upd, dict):
                                continue
                            uid = upd.get("update_id")
                            if isinstance(uid, int):
                                new_offset = max(new_offset, uid + 1)
                            try:
                                bot.handle_update(upd)
                            except Exception:
                                pass
                    with _poll_lock:
                        if _poll_epoch == cur_epoch and last_token == token:
                            _poll_offset = max(_poll_offset, new_offset)
                else:
                    _stop_event.wait(3.0)

                if _stop_event.is_set():
                    break

                now = datetime.now()
                minute_stamp = now.strftime("%Y-%m-%d %H:%M")
                if minute_stamp != last_checked_min:
                    last_checked_min = minute_stamp
                    hhmm = now.strftime("%H:%M")
                    if hhmm in (cfg.get("briefing_times") or []) and minute_stamp not in sent_stamps:
                        sent_stamps.add(minute_stamp)
                        if len(sent_stamps) > 64:
                            sent_stamps = {s for s in sent_stamps if s.startswith(now.strftime("%Y-%m-%d"))}
                        brief_text = build_daily_briefing()
                        bot.send_message(brief_text)
                        if callable(ON_NOTICE):
                            try:
                                ON_NOTICE("Günlük Telegram yönetici brifingi gönderildi.")
                            except Exception:
                                pass
            except Exception:
                _stop_event.wait(3.0)

    t = threading.Thread(target=_loop, name="friday-channels", daemon=True)
    with _sched_lock:
        _sched_thread = t
    t.start()


def stop_channels(timeout: float = 2.0):
    """Telegram polling ve brifing arka plan iş parçacığını durdurur."""
    global _sched_started, _sched_thread
    with _sched_lock:
        _stop_event.set()
        t = _sched_thread
        _sched_started = False
        _sched_thread = None
    if t is not None and t.is_alive() and t is not threading.current_thread():
        t.join(timeout=timeout)


# --- FRIDAY Araçları ---
def briefing_now() -> str:
    """Anlık günlük yönetici brifingi derler ve döndürür."""
    try:
        return build_daily_briefing()
    except Exception as e:
        return f"Hata: Brifing oluşturulamadı: {e}"


def telegram_send(text: str) -> str:
    """Kayıtlı sahip Telegram sohbetine mesaj gönderir."""
    msg = str(text or "").strip()
    if not msg:
        return "Hata: Gönderilecek mesaj metni boş olamaz."
    cfg = load_config()["telegram"]
    token = str(cfg.get("bot_token") or "").strip()
    chat_id = str(cfg.get("owner_chat_id") or "").strip()
    if not token or not chat_id:
        return "Hata: Telegram henüz yapılandırılmamış (bot_token ve owner_chat_id gerekli)."
    if not cfg.get("enabled"):
        return "Hata: Telegram kanalı şu an devre dışı."
    try:
        bot = TelegramBot(token, chat_id)
        results = bot.send_message(msg)
    except Exception as e:
        return _redact_bot_token(f"Hata: Telegram mesajı gönderilemedi: {e}", token)
    if results and all(isinstance(r, dict) and r.get("ok") for r in results):
        workflows.record_audit(
            "telegram",
            "message_sent",
            chat_id,
            f"Telegram mesajı gönderildi ({len(msg)} karakter)",
            status="ok",
        )
        return f"Telegram mesajı gönderildi ({len(results)} parça)."
    return _redact_bot_token(f"Hata: Telegram mesajı gönderilemedi: {results}", token)


TOOLS = {f.__name__: f for f in (briefing_now, telegram_send)}
TOOL_SPECS = [
    {
        "type": "function",
        "function": {
            "name": "briefing_now",
            "description": "Bekleyen faturalar, iş akışları, ROI ve son belgelerden anlık Türkçe yönetici brifingi oluştur",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "telegram_send",
            "description": "Yapılandırılmış sahip Telegram sohbetine doğrudan mesaj gönder",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Gönderilecek mesaj metni"}
                },
                "required": ["text"],
            },
        },
    },
]
