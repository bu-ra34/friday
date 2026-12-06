"""Onay kapılı İş Akışı (Workflow), deterministik Fatura Taslağı ve değişmez Denetim Kaydı (Audit Log).

Kurumsal güvenilirlik kuralları:
- Tüm parasal hesaplamalar `decimal.Decimal` (`ROUND_HALF_UP`, 2 ondalık) ile yapılır; LLM matematik yapmaz.
- Fatura kesmeden önce VKN (10 hane) / TCKN (11 hane) ve kalemler doğrulanır; her zaman taslak açılır.
- Resmîleştirme için `CONFIRM` (insan onayı) zorunludur ve onaylanınca `exports/invoices/` altına arşivlenir.
- `audit_log` tablosuna yalnız ekleme yapılır (silme/sıfırlama fonksiyonu bilerek yoktur).
"""
import contextlib
import html as _html
import json
import os
import re
import sqlite3
import sys
import threading
import time
import uuid
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

BASE = Path(__file__).parent
DB_PATH = os.environ.get("FRIDAY_DB", BASE / "memory.db")
EXPORTS_DIR = BASE / "exports" / "invoices"

SECTION = "workflow"
HINTS = (r"iş akışı|workflow\w*|fatura\w*|taslak\w*|vkn\b|tckn\b|kdv\b|"
         r"denetim\w*|audit\b|muhasebe\w*|otomatik\w*")
GUIDE = ("Kurumsal iş akışı ve fatura kuralları: tutarları kendin hesaplama, draft_invoice aracıyla deterministik "
         "taslak oluştur (önce RAG/mail/dosyadan bilgileri doğrula). Resmîleştirmek için approve_invoice kullanıcıya "
         "onay kartı sunar. Geçmiş işlemler için audit_recent kullan.")

CONFIRM = lambda kind, text: True  # friday.py başlatırken gerçek confirm() ile bağlar
ON_PANEL = None   # lambda title, text: ...
ON_NOTICE = None  # lambda text: ...

_CENT = Decimal("0.01")
_ZERO = Decimal("0.00")
_sched_started = False
_sched_lock = threading.Lock()
_sched_stop = threading.Event()
_sched_thread: threading.Thread | None = None
_schema_lock = threading.Lock()
_schema_ready: set[str] = set()


def _fmt_dec(d: Decimal) -> str:
    s = format(d, "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


def ensure_tables(db: sqlite3.Connection):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS workflows (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            description TEXT DEFAULT '',
            schedule TEXT DEFAULT '',
            steps_json TEXT NOT NULL,
            enabled INTEGER DEFAULT 1,
            require_approval INTEGER DEFAULT 1,
            amount_limit REAL DEFAULT 0,
            created_ts TEXT NOT NULL,
            last_run_ts TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            actor TEXT NOT NULL,
            category TEXT NOT NULL,
            action TEXT NOT NULL,
            target TEXT DEFAULT '',
            summary TEXT NOT NULL,
            details_json TEXT DEFAULT '{}',
            status TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS invoice_drafts (
            id TEXT PRIMARY KEY,
            ts TEXT NOT NULL,
            customer TEXT NOT NULL,
            tax_id TEXT NOT NULL,
            items_json TEXT NOT NULL,
            subtotal TEXT NOT NULL,
            vat_rate TEXT NOT NULL,
            vat_amount TEXT NOT NULL,
            total TEXT NOT NULL,
            currency TEXT DEFAULT 'TRY',
            source_ref TEXT DEFAULT '',
            status TEXT DEFAULT 'draft',
            approved_ts TEXT DEFAULT '',
            export_path TEXT DEFAULT ''
        );
    """)
    db.commit()


def _db() -> sqlite3.Connection:
    db_str = str(DB_PATH)
    is_mem = db_str == ":memory:"
    resolved_key = "" if is_mem else str(Path(db_str).resolve())
    if not is_mem:
        Path(resolved_key).parent.mkdir(parents=True, exist_ok=True)
    existed = (not is_mem) and Path(resolved_key).is_file()
    db = sqlite3.connect(DB_PATH)
    db.execute("PRAGMA busy_timeout=5000")
    if is_mem:
        ensure_tables(db)
    else:
        with _schema_lock:
            if (not existed) or (resolved_key not in _schema_ready):
                ensure_tables(db)
                _schema_ready.add(resolved_key)
    return db


def record_audit(category: str, action: str, target: str = "", summary: str = "",
                 details=None, status: str = "ok", actor: str = "friday") -> int:
    """Denetim kaydına değiştirilemez bir satır ekler."""
    ts = datetime.now().isoformat(timespec="seconds")
    det = json.dumps(details if details is not None else {}, ensure_ascii=False)[:4000]
    with contextlib.closing(_db()) as db:
        cur = db.execute(
            "INSERT INTO audit_log (ts, actor, category, action, target, summary, details_json, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (ts, str(actor)[:40], str(category)[:32], str(action)[:48],
             str(target)[:120], str(summary)[:500], det, str(status)[:24]),
        )
        db.commit()
        return cur.lastrowid


def recent_audit(limit: int = 30, category: str = "") -> list[dict]:
    lim = max(1, min(200, int(limit or 30)))
    cat = str(category or "").strip()
    with contextlib.closing(_db()) as db:
        if cat:
            rows = db.execute(
                "SELECT id, ts, actor, category, action, target, summary, details_json, status "
                "FROM audit_log WHERE category=? ORDER BY id DESC LIMIT ?",
                (cat, lim),
            ).fetchall()
        else:
            rows = db.execute(
                "SELECT id, ts, actor, category, action, target, summary, details_json, status "
                "FROM audit_log ORDER BY id DESC LIMIT ?",
                (lim,),
            ).fetchall()
    return [
        {
            "id": r[0], "ts": r[1], "actor": r[2], "category": r[3], "action": r[4],
            "target": r[5], "summary": r[6], "details": json.loads(r[7] or "{}"), "status": r[8],
        }
        for r in rows
    ]


def validate_tax_id(tax_id: str) -> tuple[bool, str, str]:
    """Türkiye VKN (10 hane) veya TCKN (11 hane, ilk hane 0 olamaz) biçimini doğrular."""
    clean = re.sub(r"[\s\-]+", "", str(tax_id or "").strip())
    if not clean.isdigit():
        return False, clean, "Geçersiz VKN/TCKN (yalnız rakam ve 10/11 hane olmalı)."
    if len(clean) == 10:
        return True, clean, "VKN"
    if len(clean) == 11 and clean[0] != "0":
        return True, clean, "TCKN"
    return False, clean, "Geçersiz VKN/TCKN (10 haneli VKN veya 0 ile başlamayan 11 haneli TCKN olmalı)."


def _dec(val, name: str) -> Decimal:
    try:
        d = Decimal(str(val).replace(",", ".").strip())
    except (InvalidOperation, AttributeError, ValueError) as e:
        raise ValueError(f"Geçersiz sayısal değer ({name}): {val}") from e
    if not d.is_finite():
        raise ValueError(f"Sonlu olmayan değer ({name})")
    return d


def draft_invoice_data(customer: str, tax_id: str, items, vat_rate=20, currency: str = "TRY",
                       source_ref: str = "") -> dict:
    cust = " ".join(str(customer or "").split())[:120]
    if not cust:
        raise ValueError("Müşteri/ünvan boş olamaz.")
    ok_tid, clean_tid, tid_kind = validate_tax_id(tax_id)
    if not ok_tid:
        raise ValueError(tid_kind)

    if isinstance(items, str):
        try:
            items = json.loads(items)
        except json.JSONDecodeError as e:
            raise ValueError(f"Kalem listesi geçerli JSON değil: {e}") from e
    if not isinstance(items, list) or not items:
        raise ValueError("En az bir fatura kalemi gerekli.")

    vat_dec = _dec(vat_rate, "kdv_orani")
    if vat_dec < _ZERO or vat_dec > Decimal("100"):
        raise ValueError("KDV oranı 0 ile 100 arasında olmalıdır.")

    parsed_items = []
    subtotal = _ZERO
    for idx, it in enumerate(items, 1):
        if not isinstance(it, dict):
            raise ValueError(f"{idx}. kalem nesne olmalı.")
        name = " ".join(str(it.get("name") or it.get("urun") or "").split())[:120]
        if not name:
            raise ValueError(f"{idx}. kalem adı boş.")
        qty = _dec(it.get("qty", it.get("adet", 1)), f"{name} adet")
        unit_p = _dec(it.get("unit_price", it.get("birim_fiyat", 0)), f"{name} birim_fiyat")
        if qty <= _ZERO or unit_p < _ZERO:
            raise ValueError(f"{name}: adet > 0 ve birim fiyat >= 0 olmalı.")
        line_total = (qty * unit_p).quantize(_CENT, rounding=ROUND_HALF_UP)
        subtotal += line_total
        parsed_items.append({
            "name": name,
            "qty": _fmt_dec(qty),
            "unit_price": str(unit_p.quantize(_CENT, rounding=ROUND_HALF_UP)),
            "line_total": str(line_total),
        })

    subtotal = subtotal.quantize(_CENT, rounding=ROUND_HALF_UP)
    vat_amount = (subtotal * vat_dec / Decimal("100")).quantize(_CENT, rounding=ROUND_HALF_UP)
    total = (subtotal + vat_amount).quantize(_CENT, rounding=ROUND_HALF_UP)
    curr = (str(currency or "TRY").strip().upper()[:8]) or "TRY"
    did = "inv_" + uuid.uuid4().hex[:8]
    now = datetime.now().isoformat(timespec="seconds")

    with contextlib.closing(_db()) as db:
        db.execute(
            "INSERT INTO invoice_drafts (id, ts, customer, tax_id, items_json, subtotal, vat_rate, "
            "vat_amount, total, currency, source_ref, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft')",
            (did, now, cust, clean_tid, json.dumps(parsed_items, ensure_ascii=False),
             str(subtotal), _fmt_dec(vat_dec), str(vat_amount), str(total), curr,
             str(source_ref or "")[:200]),
        )
        db.commit()

    record_audit("invoice", "draft_created", did,
                 f"{cust} ({tid_kind}: {clean_tid}) · {total} {curr}",
                 details={"customer": cust, "tax_id": clean_tid, "total": str(total), "currency": curr},
                 status="draft")

    draft = {
        "id": did, "ts": now, "customer": cust, "tax_id": clean_tid, "tax_kind": tid_kind,
        "items": parsed_items, "subtotal": str(subtotal), "vat_rate": _fmt_dec(vat_dec),
        "vat_amount": str(vat_amount), "total": str(total), "currency": curr,
        "source_ref": str(source_ref or ""), "status": "draft",
    }
    if ON_PANEL is not None:
        try:
            lines = [f"Fatura Taslağı: {did}", f"Müşteri: {cust} ({tid_kind}: {clean_tid})", ""]
            lines += [f"- {x['name']} × {x['qty']} @ {x['unit_price']} = {x['line_total']} {curr}" for x in parsed_items]
            lines += ["", f"Ara Toplam: {subtotal} {curr}", f"KDV (%{draft['vat_rate']}): {vat_amount} {curr}",
                      f"GENEL TOPLAM: {total} {curr}", "Durum: TASLAK (Onay bekliyor)"]
            ON_PANEL(f"Fatura Taslağı · {cust}", "\n".join(lines))
        except Exception:
            pass
    return draft


def _row_to_invoice(r) -> dict:
    return {
        "id": r[0], "ts": r[1], "customer": r[2], "tax_id": r[3],
        "items": json.loads(r[4] or "[]"), "subtotal": r[5], "vat_rate": r[6],
        "vat_amount": r[7], "total": r[8], "currency": r[9], "source_ref": r[10],
        "status": r[11], "approved_ts": r[12], "export_path": r[13],
    }


def list_invoices_data(status: str = "", limit: int = 30) -> list[dict]:
    lim = max(1, min(100, int(limit or 30)))
    st = str(status or "").strip().lower()
    with contextlib.closing(_db()) as db:
        if st:
            rows = db.execute(
                "SELECT id, ts, customer, tax_id, items_json, subtotal, vat_rate, vat_amount, total, "
                "currency, source_ref, status, approved_ts, export_path "
                "FROM invoice_drafts WHERE status=? ORDER BY ts DESC LIMIT ?",
                (st, lim),
            ).fetchall()
        else:
            rows = db.execute(
                "SELECT id, ts, customer, tax_id, items_json, subtotal, vat_rate, vat_amount, total, "
                "currency, source_ref, status, approved_ts, export_path "
                "FROM invoice_drafts ORDER BY ts DESC LIMIT ?",
                (lim,),
            ).fetchall()
    return [_row_to_invoice(r) for r in rows]


def _render_invoice_html(inv: dict) -> str:
    rows_html = "".join(
        f"<tr><td>{_html.escape(it['name'])}</td><td>{_html.escape(it['qty'])}</td>"
        f"<td>{_html.escape(it['unit_price'])}</td><td>{_html.escape(it['line_total'])} {_html.escape(inv['currency'])}</td></tr>"
        for it in inv["items"]
    )
    return (
        "<!doctype html><meta charset='utf-8'><title>Fatura</title>"
        "<style>body{font-family:Segoe UI,sans-serif;max-width:720px;margin:2rem auto;color:#111}"
        "table{width:100%;border-collapse:collapse;margin:1rem 0}th,td{border:1px solid #ccc;padding:8px;text-align:left}"
        ".tot{font-size:1.15em;font-weight:700}</style>"
        f"<h2>Fatura Arşivi · {_html.escape(inv['id'])}</h2>"
        f"<p><b>Müşteri:</b> {_html.escape(inv['customer'])} · <b>VKN/TCKN:</b> {_html.escape(inv['tax_id'])}<br>"
        f"<b>Onay Zamanı:</b> {_html.escape(inv['approved_ts'])}</p>"
        f"<table><tr><th>Ürün/Hizmet</th><th>Adet</th><th>Birim</th><th>Tutar</th></tr>{rows_html}</table>"
        f"<p>Ara Toplam: {_html.escape(inv['subtotal'])} {_html.escape(inv['currency'])}<br>"
        f"KDV (%{_html.escape(inv['vat_rate'])}): {_html.escape(inv['vat_amount'])} {_html.escape(inv['currency'])}<br>"
        f"<span class='tot'>Genel Toplam: {_html.escape(inv['total'])} {_html.escape(inv['currency'])}</span></p>"
    )


def approve_invoice_data(draft_id: str, confirm_fn=None) -> dict:
    did = str(draft_id or "").strip()
    if not did:
        raise ValueError("Taslak kimliği gerekli.")
    with contextlib.closing(_db()) as db:
        row = db.execute(
            "SELECT id, ts, customer, tax_id, items_json, subtotal, vat_rate, vat_amount, total, "
            "currency, source_ref, status, approved_ts, export_path FROM invoice_drafts WHERE id=?",
            (did,),
        ).fetchone()
    if not row:
        raise ValueError(f"Fatura taslağı bulunamadı: {did}")
    inv = _row_to_invoice(row)
    if inv["status"] != "draft":
        raise ValueError(f"Bu taslak artık '{inv['status']}' durumunda.")

    summary = (
        f"Fatura: {inv['id']}\n"
        f"Müşteri: {inv['customer']} (VKN/TCKN: {inv['tax_id']})\n"
        f"Kalem sayısı: {len(inv['items'])} | Ara Toplam: {inv['subtotal']} {inv['currency']}\n"
        f"KDV (%{inv['vat_rate']}): {inv['vat_amount']} {inv['currency']}\n"
        f"GENEL TOPLAM: {inv['total']} {inv['currency']}"
    )
    checker = confirm_fn if callable(confirm_fn) else CONFIRM
    if not checker("Fatura Onayı", summary):
        record_audit("invoice", "approve_rejected", did, f"Onay reddedildi: {inv['customer']} · {inv['total']} {inv['currency']}",
                     status="rejected")
        return {"ok": False, "status": "rejected", "message": "Fatura onayı reddedildi; taslak olarak bırakıldı."}

    now = datetime.now().isoformat(timespec="seconds")
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    html_path = EXPORTS_DIR / f"fatura_{did}.html"
    json_path = EXPORTS_DIR / f"fatura_{did}.json"
    with contextlib.closing(_db()) as db:
        cur = db.execute(
            "UPDATE invoice_drafts SET status='approved', approved_ts=?, export_path=? WHERE id=? AND status='draft'",
            (now, str(html_path), did),
        )
        db.commit()
        if cur.rowcount != 1:
            raise ValueError(f"Bu taslak artık 'draft' durumunda değil: {did}")
    inv["status"] = "approved"
    inv["approved_ts"] = now
    inv["export_path"] = str(html_path)
    html_path.write_text(_render_invoice_html(inv), encoding="utf-8")
    json_path.write_text(json.dumps(inv, ensure_ascii=False, indent=2), encoding="utf-8")
    record_audit("invoice", "approved", did,
                 f"Onaylandı ve arşivlendi: {inv['customer']} · {inv['total']} {inv['currency']}",
                 details={"export_path": str(html_path)}, status="approved")
    if ON_PANEL is not None:
        try:
            ON_PANEL(f"Fatura Arşivi · {inv['customer']}",
                     f"Fatura: {did}\nGENEL TOPLAM: {inv['total']} {inv['currency']}\n"
                     f"Durum: ONAYLANDI ({now})\nArşiv: {html_path.name}\n\n"
                     "Not: Henüz resmî değil. Resmî e-Fatura/e-Arşiv için: \"e-faturasını gönder\" deyin.")
        except Exception:
            pass
    return {
        "ok": True, "status": "approved",
        "message": f"Fatura onaylandı ve arşivlendi: {html_path.name}",
        "invoice": inv,
    }


def cancel_invoice_data(draft_id: str) -> bool:
    did = str(draft_id or "").strip()
    if not did:
        return False
    with contextlib.closing(_db()) as db:
        cur = db.execute("UPDATE invoice_drafts SET status='cancelled' WHERE id=? AND status='draft'", (did,))
        db.commit()
        ok = cur.rowcount > 0
    if ok:
        record_audit("invoice", "cancelled", did, "Fatura taslağı iptal edildi", status="cancelled")
    return ok


# --- İş Akışı (Workflow) Motoru ---
def create_workflow_data(name: str, steps, description: str = "", schedule: str = "",
                         require_approval: bool = True, amount_limit: float = 0.0) -> dict:
    clean = " ".join(str(name or "").split())[:100]
    if not clean:
        raise ValueError("İş akışı adı gerekli.")
    if isinstance(steps, str):
        try:
            parsed = json.loads(steps)
            steps = parsed if isinstance(parsed, list) else [{"type": "ask", "prompt": ln.strip()}
                                                              for ln in steps.splitlines() if ln.strip()]
        except json.JSONDecodeError:
            steps = [{"type": "ask", "prompt": ln.strip()} for ln in steps.splitlines() if ln.strip()]
    if not isinstance(steps, list) or not steps:
        raise ValueError("En az bir iş akışı adımı gerekli.")
    wid = "wf_" + uuid.uuid4().hex[:8]
    now = datetime.now().isoformat(timespec="seconds")
    sched = str(schedule or "").strip()[:40]
    with contextlib.closing(_db()) as db:
        db.execute(
            "INSERT INTO workflows (id, name, description, schedule, steps_json, enabled, require_approval, "
            "amount_limit, created_ts, last_run_ts) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, '')",
            (wid, clean, str(description or "")[:300], sched, json.dumps(steps, ensure_ascii=False),
             1 if require_approval else 0, float(amount_limit or 0.0), now),
        )
        db.commit()
    record_audit("workflow", "created", wid, f"İş akışı oluşturuldu: {clean}",
                 details={"schedule": sched, "steps": len(steps)}, status="ok")
    return {
        "id": wid, "name": clean, "description": str(description or "")[:300], "schedule": sched,
        "steps": steps, "enabled": True, "require_approval": bool(require_approval),
        "amount_limit": float(amount_limit or 0.0), "created_ts": now, "last_run_ts": "",
    }


def list_workflows_data(limit: int = 50) -> list[dict]:
    lim = max(1, min(100, int(limit or 50)))
    with contextlib.closing(_db()) as db:
        rows = db.execute(
            "SELECT id, name, description, schedule, steps_json, enabled, require_approval, amount_limit, created_ts, last_run_ts "
            "FROM workflows ORDER BY created_ts DESC LIMIT ?",
            (lim,),
        ).fetchall()
    return [
        {
            "id": r[0], "name": r[1], "description": r[2], "schedule": r[3],
            "steps": json.loads(r[4] or "[]"), "enabled": bool(r[5]),
            "require_approval": bool(r[6]), "amount_limit": r[7],
            "created_ts": r[8], "last_run_ts": r[9],
        }
        for r in rows
    ]


def toggle_workflow_data(wf_id: str, enabled: bool) -> bool:
    with contextlib.closing(_db()) as db:
        cur = db.execute("UPDATE workflows SET enabled=? WHERE id=?", (1 if enabled else 0, str(wf_id or "").strip()))
        db.commit()
        ok = cur.rowcount > 0
    if ok:
        record_audit("workflow", "toggled", str(wf_id), f"Durum: {'açık' if enabled else 'kapalı'}")
    return ok


def delete_workflow_data(wf_id: str) -> bool:
    with contextlib.closing(_db()) as db:
        cur = db.execute("DELETE FROM workflows WHERE id=?", (str(wf_id or "").strip(),))
        db.commit()
        ok = cur.rowcount > 0
    if ok:
        record_audit("workflow", "deleted", str(wf_id), "İş akışı silindi")
    return ok


def run_workflow_data(wf_id_or_name: str, ask_fn=None) -> dict:
    key = str(wf_id_or_name or "").strip()
    with contextlib.closing(_db()) as db:
        row = db.execute(
            "SELECT id, name, description, schedule, steps_json, enabled, require_approval, amount_limit, created_ts, last_run_ts "
            "FROM workflows WHERE id=? OR LOWER(name)=LOWER(?)",
            (key, key),
        ).fetchone()
    if not row:
        raise ValueError(f"İş akışı bulunamadı: {key}")
    wf = {
        "id": row[0], "name": row[1], "steps": json.loads(row[4] or "[]"),
        "require_approval": bool(row[6]),
    }
    if wf["require_approval"]:
        if not CONFIRM("İş Akışı Onayı", f"'{wf['name']}' iş akışı ({len(wf['steps'])} adım) çalıştırılsın mı?"):
            record_audit("workflow", "run_rejected", wf["id"], f"Onay reddedildi: {wf['name']}", status="rejected")
            return {"ok": False, "status": "rejected", "message": "İş akışı onayı reddedildi."}

    outputs = []
    for idx, step in enumerate(wf["steps"], 1):
        if isinstance(step, str):
            step = {"type": "ask", "prompt": step}
        kind = str(step.get("type") or "ask").lower()
        if kind == "rag_search":
            import rag
            res = rag.rag_search(str(step.get("query") or ""), top_k=int(step.get("top_k", 3)))
        elif kind == "draft_invoice":
            inv = draft_invoice_data(
                customer=step.get("customer", ""),
                tax_id=step.get("tax_id", ""),
                items=step.get("items", []),
                vat_rate=step.get("vat_rate", 20),
                currency=step.get("currency", "TRY"),
                source_ref=f"wf:{wf['id']}",
            )
            res = f"Taslak açıldı: {inv['id']} ({inv['total']} {inv['currency']})"
        elif kind == "mcp_call":
            import mcpclient
            res = mcpclient.MANAGER.call_tool(str(step.get("tool") or ""), **(step.get("args") or {}))
        elif kind == "notice":
            msg = str(step.get("text") or "")
            if ON_NOTICE is not None:
                ON_NOTICE(msg)
            res = msg
        else:
            prompt = str(step.get("prompt") or step.get("text") or "")
            res = str(ask_fn(prompt)) if ask_fn else f"[Adım kaydedildi]: {prompt}"
        outputs.append(f"{idx}. [{kind}] {str(res)[:240]}")

    now = datetime.now().isoformat(timespec="seconds")
    with contextlib.closing(_db()) as db:
        db.execute("UPDATE workflows SET last_run_ts=? WHERE id=?", (now, wf["id"]))
        db.commit()
    summary = "\n".join(outputs)
    record_audit("workflow", "executed", wf["id"], f"{wf['name']} çalıştırıldı ({len(outputs)} adım)",
                 details={"outputs": outputs[:10]}, status="ok")
    return {"ok": True, "status": "ok", "message": f"İş akışı tamamlandı: {wf['name']}", "outputs": outputs, "summary": summary}


def _due_now(wf: dict, now: datetime) -> bool:
    if not wf.get("enabled") or not wf.get("schedule"):
        return False
    sched = wf["schedule"].strip().lower()
    last = wf.get("last_run_ts") or ""
    if sched.startswith("daily "):
        hhmm = sched.split(None, 1)[1][:5]
        if now.strftime("%H:%M") >= hhmm and last[:10] != now.strftime("%Y-%m-%d"):
            return True
    elif sched.startswith("every "):
        m = re.match(r"every\s+(\d+)\s*m", sched)
        if m:
            mins = max(1, int(m.group(1)))
            if not last:
                return True
            try:
                prev = datetime.fromisoformat(last)
                return (now - prev).total_seconds() >= mins * 60
            except ValueError:
                return True
    return False


def _set_bg_quiet():
    for mod_name in ("friday", "__main__"):
        mod = sys.modules.get(mod_name)
        bg = getattr(mod, "BG", None) if mod is not None else None
        if bg is not None:
            try:
                bg.quiet = True
            except Exception:
                pass


def start_scheduler(ask_fn=None, interval: int = 60):
    """Zamanlanmış etkin iş akışları için arka plan denetleyicisini başlatır."""
    global _sched_started, _sched_thread
    with _sched_lock:
        if _sched_started:
            return
        _sched_started = True
        _sched_stop.clear()

    wait_sec = max(0.5, float(interval or 60))

    def loop():
        _set_bg_quiet()
        while not _sched_stop.wait(wait_sec):
            try:
                _set_bg_quiet()
                now = datetime.now()
                for wf in list_workflows_data(50):
                    if _sched_stop.is_set():
                        break
                    if _due_now(wf, now):
                        run_workflow_data(wf["id"], ask_fn=ask_fn)
            except Exception:
                pass

    t = threading.Thread(target=loop, name="friday-workflows", daemon=True)
    with _sched_lock:
        _sched_thread = t
    t.start()


def stop_scheduler(timeout: float = 2.0):
    """Arka plan iş akışı zamanlayıcısını durdurur."""
    global _sched_started, _sched_thread
    with _sched_lock:
        _sched_stop.set()
        t = _sched_thread
        _sched_started = False
        _sched_thread = None
    if t is not None and t.is_alive() and t is not threading.current_thread():
        t.join(timeout=timeout)


# --- FRIDAY Araçları ---
def draft_invoice(customer: str, tax_id: str, items_json: str, vat_rate: float = 20,
                  currency: str = "TRY", source_ref: str = "") -> str:
    """Deterministik hesaplamayla yeni fatura taslağı oluşturur (asla doğrudan kesmez)."""
    try:
        inv = draft_invoice_data(customer, tax_id, items_json, vat_rate=vat_rate,
                                 currency=currency, source_ref=source_ref)
        return (f"Fatura taslağı oluşturuldu: {inv['id']} | {inv['customer']} ({inv['tax_kind']}: {inv['tax_id']}) | "
                f"Ara Toplam: {inv['subtotal']} + KDV %{inv['vat_rate']} ({inv['vat_amount']}) = "
                f"GENEL TOPLAM: {inv['total']} {inv['currency']}. "
                f"Resmîleştirmek için kullanıcı onayıyla approve_invoice('{inv['id']}') gerekir.")
    except Exception as e:
        return f"Hata: {e}"


def approve_invoice(draft_id: str) -> str:
    """Fatura taslağını kullanıcı onay kartıyla resmîleştirir ve arşivler."""
    try:
        return approve_invoice_data(draft_id)["message"]
    except Exception as e:
        return f"Hata: {e}"


def list_invoices(status: str = "") -> str:
    """Kayıtlı fatura taslaklarını ve onaylı faturaları listeler."""
    items = list_invoices_data(status=status, limit=25)
    if not items:
        return "Kayıtlı fatura veya taslak yok."
    return "\n".join(
        f"- [{x['id']}] {x['customer']} (VKN/TCKN: {x['tax_id']}) · {x['total']} {x['currency']} · durum: {x['status']}"
        for x in items
    )


def workflow_create(name: str, steps_json: str, schedule: str = "", require_approval: bool = True) -> str:
    """Tekrarlanabilir iş akışı tanımlar."""
    try:
        wf = create_workflow_data(name, steps_json, schedule=schedule, require_approval=require_approval)
        return f"İş akışı kaydedildi: {wf['name']} (id={wf['id']}, {len(wf['steps'])} adım)."
    except Exception as e:
        return f"Hata: {e}"


def workflow_list() -> str:
    """Kayıtlı iş akışlarını listeler."""
    items = list_workflows_data(30)
    if not items:
        return "Kayıtlı iş akışı yok."
    return "\n".join(
        f"- [{w['id']}] {w['name']} · {'açık' if w['enabled'] else 'kapalı'} · {len(w['steps'])} adım"
        + (f" · zamanlama: {w['schedule']}" if w['schedule'] else "")
        for w in items
    )


def workflow_run(name_or_id: str) -> str:
    """Bir iş akışını onay kapısından geçirerek çalıştırır."""
    try:
        res = run_workflow_data(name_or_id)
        return res.get("summary") or res["message"]
    except Exception as e:
        return f"Hata: {e}"


def audit_recent(limit: int = 15, category: str = "") -> str:
    """Değiştirilemez son denetim kayıtlarını listeler."""
    items = recent_audit(limit=limit, category=category)
    if not items:
        return "Henüz denetim kaydı yok."
    return "\n".join(
        f"[{a['ts'].replace('T', ' ')}] ({a['category']}/{a['action']} · {a['status']}) {a['summary']}"
        for a in items
    )


TOOLS = {f.__name__: f for f in (
    draft_invoice, approve_invoice, list_invoices, workflow_create, workflow_list, workflow_run, audit_recent
)}
TOOL_SPECS = [
    {"type": "function", "function": {
        "name": "draft_invoice",
        "description": "Müşteri, VKN/TCKN ve kalem listesi JSON'ından deterministik hesapla fatura TASLAĞI aç (doğrudan kesmez)",
        "parameters": {"type": "object", "properties": {
            "customer": {"type": "string", "description": "Müşteri veya firma adı"},
            "tax_id": {"type": "string", "description": "10 haneli VKN veya 11 haneli TCKN"},
            "items_json": {"type": "string", "description": 'JSON dizi: [{"name":"Hizmet","qty":1,"unit_price":1000}]'},
            "vat_rate": {"type": "number", "description": "KDV yüzdesi (varsayılan 20)"},
            "currency": {"type": "string", "description": "Para birimi (varsayılan TRY)"},
            "source_ref": {"type": "string", "description": "Kaynak referans (mail/belge id)"}},
            "required": ["customer", "tax_id", "items_json"]},
    }},
    {"type": "function", "function": {
        "name": "approve_invoice",
        "description": "Fatura taslağına kullanıcı onay kartıyla İÇ onay ver ve arşivle (resmî değil; resmî gönderim send_einvoice)",
        "parameters": {"type": "object", "properties": {"draft_id": {"type": "string"}}, "required": ["draft_id"]},
    }},
    {"type": "function", "function": {
        "name": "list_invoices",
        "description": "Fatura taslaklarını ve onaylanmış faturaları listele",
        "parameters": {"type": "object", "properties": {"status": {"type": "string"}}},
    }},
    {"type": "function", "function": {
        "name": "workflow_create",
        "description": "Çok adımlı, onay kapılı iş akışı tanımla",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string"},
            "steps_json": {"type": "string", "description": "Adım listesi JSON veya satır satır talimat"},
            "schedule": {"type": "string", "description": "Örn: daily 18:00 veya every 60m (boş = manuel)"},
            "require_approval": {"type": "boolean"}},
            "required": ["name", "steps_json"]},
    }},
    {"type": "function", "function": {
        "name": "workflow_list",
        "description": "Tanımlı iş akışlarını listele",
        "parameters": {"type": "object", "properties": {}},
    }},
    {"type": "function", "function": {
        "name": "workflow_run",
        "description": "Tanımlı bir iş akışını onay alarak çalıştır",
        "parameters": {"type": "object", "properties": {"name_or_id": {"type": "string"}}, "required": ["name_or_id"]},
    }},
    {"type": "function", "function": {
        "name": "audit_recent",
        "description": "Son denetim kayıtlarını (fatura/iş akışı/eklenti geçmişi) göster",
        "parameters": {"type": "object", "properties": {
            "limit": {"type": "integer"}, "category": {"type": "string"}}},
    }},
]
