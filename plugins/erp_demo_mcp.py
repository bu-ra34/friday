"""FRIDAY Yerel ERP / Cari Demo MCP Sunucusu (%100 Python standart kütüphanesi, offline).

Kullanım:
  python plugins/erp_demo_mcp.py [--db data/erp_demo.db]

Araçlar:
  - cari_ara(q="")
  - stok_sorgula(q="")
  - cari_ekle(name, tax_id, tax_office="", email="")
  - siparis_ozet(customer, items_json)
"""
import argparse
import contextlib
import json
import os
import re
import sqlite3
import sys
import unicodedata
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DEFAULT_DB = BASE / "data" / "erp_demo.db"
_TR_FOLD = str.maketrans("çğıöşüâîû", "cgiosuaiu")


def _fold_tr(val: str) -> str:
    s = unicodedata.normalize("NFC", str(val or ""))
    s = s.replace("İ", "i").replace("I", "ı").lower().replace("i\u0307", "i")
    return " ".join(s.translate(_TR_FOLD).split())


def _escape_like(s: str) -> str:
    return str(s).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

SEED_CUSTOMERS = [
    ("ABC Teknoloji A.Ş.", "3250567893", "Maslak VD", "muhasebe@abctek.local"),
    ("Anadolu Lojistik Ltd. Şti.", "6120457810", "İkitelli VD", "finans@anadoluloj.local"),
    ("Yıldız Makine Sanayi A.Ş.", "8450123902", "Bursa Ertuğrulgazi VD", "fatura@yildizmak.local"),
]

SEED_PRODUCTS = [
    ("YAZ-001", "Yıllık Bakım Sözleşmesi", "12500.00", 20, 99),
    ("SUN-002", "Yerel Sunucu Kurulumu", "18000.00", 20, 12),
    ("DAN-003", "Süreç Otomasyon Danışmanlığı", "4500.00", 20, 40),
    ("LIS-004", "Ek Kullanıcı Lisansı", "1500.00", 20, 250),
]


def _validate_vkn(vkn: str) -> bool:
    if len(vkn) != 10 or not vkn.isdigit():
        return False
    d = [int(c) for c in vkn]
    total = 0
    for i in range(9):
        t = (d[i] + 9 - i) % 10
        v = (t * pow(2, 9 - i)) % 9
        if t != 0 and v == 0:
            v = 9
        total += v
    return ((10 - (total % 10)) % 10) == d[9]


def _validate_tckn(tckn: str) -> bool:
    if len(tckn) != 11 or not tckn.isdigit() or tckn[0] == "0":
        return False
    d = [int(c) for c in tckn]
    d10 = ((sum(d[0:9:2]) * 7) - sum(d[1:8:2])) % 10
    d11 = sum(d[:10]) % 10
    return d[9] == d10 and d[10] == d11


def validate_tax_id(tax_id: str) -> tuple[bool, str, str]:
    clean = re.sub(r"[\s\-]+", "", str(tax_id or "").strip())
    if _validate_vkn(clean):
        return True, clean, "VKN"
    if _validate_tckn(clean):
        return True, clean, "TCKN"
    return False, clean, "Geçersiz VKN/TCKN (kontrol hanesi doğrulaması başarısız)."


def _dec(val, name: str) -> Decimal:
    try:
        d = Decimal(str(val).replace(",", ".").strip())
    except (InvalidOperation, AttributeError, ValueError) as e:
        raise ValueError(f"Geçersiz sayısal değer ({name}): {val}") from e
    if not d.is_finite():
        raise ValueError(f"Sonlu olmayan değer ({name})")
    return d


def _q2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def init_db(db_path: Path):
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(str(db_path))) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS customers ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "name TEXT NOT NULL, "
            "tax_id TEXT NOT NULL UNIQUE, "
            "tax_office TEXT DEFAULT '', "
            "email TEXT DEFAULT '')"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS products ("
            "sku TEXT PRIMARY KEY, "
            "name TEXT NOT NULL, "
            "unit_price TEXT NOT NULL, "
            "vat_rate INTEGER NOT NULL DEFAULT 20, "
            "stock INTEGER NOT NULL DEFAULT 0)"
        )
        c_cnt = db.execute("SELECT COUNT(*) FROM customers").fetchone()[0]
        if c_cnt == 0:
            db.executemany(
                "INSERT INTO customers (name, tax_id, tax_office, email) VALUES (?, ?, ?, ?)",
                SEED_CUSTOMERS,
            )
        p_cnt = db.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        if p_cnt == 0:
            db.executemany(
                "INSERT INTO products (sku, name, unit_price, vat_rate, stock) VALUES (?, ?, ?, ?, ?)",
                SEED_PRODUCTS,
            )
        db.commit()


def _conn(db_path: Path):
    init_db(db_path)
    db = sqlite3.connect(str(db_path))
    db.create_function("fold_tr", 1, _fold_tr)
    return db


def _softened_tokens(q_clean: str) -> list[str]:
    toks = _fold_tr(q_clean).split()
    if not toks:
        return []
    out = []
    changed = False
    for tok in toks:
        if len(tok) >= 5 and tok[-1] in ("k", "p", "c", "t"):
            out.append(tok[:-1])
            changed = True
        else:
            out.append(tok)
    return out if changed else []


def _col_token_filter(cols: tuple[str, ...], tokens: list[str]) -> tuple[str, list[str]]:
    # Each token must match at least one searchable column (handles multi-word + Turkish k->g softening).
    clauses = []
    params = []
    for tok in tokens:
        or_parts = " OR ".join(f"fold_tr({col}) LIKE ? ESCAPE '\\'" for col in cols)
        clauses.append(f"({or_parts})")
        pat = f"%{_escape_like(tok)}%"
        params.extend([pat] * len(cols))
    return " AND ".join(clauses), params


def tool_cari_ara(db_path: Path, q: str = "") -> str:
    q_clean = " ".join(str(q or "").split())
    with contextlib.closing(_conn(db_path)) as db:
        if not q_clean:
            rows = db.execute(
                "SELECT id, name, tax_id, tax_office, email FROM customers ORDER BY id LIMIT 25"
            ).fetchall()
        else:
            term = f"%{_escape_like(q_clean)}%"
            rows = db.execute(
                "SELECT id, name, tax_id, tax_office, email FROM customers "
                "WHERE fold_tr(name) LIKE fold_tr(?) ESCAPE '\\' "
                "OR tax_id LIKE ? ESCAPE '\\' "
                "OR fold_tr(tax_office) LIKE fold_tr(?) ESCAPE '\\' "
                "ORDER BY id LIMIT 25",
                (term, term, term),
            ).fetchall()
            if not rows:
                stoks = _softened_tokens(q_clean)
                if stoks:
                    where_sql, params = _col_token_filter(("name", "tax_office"), stoks)
                    rows = db.execute(
                        f"SELECT id, name, tax_id, tax_office, email FROM customers WHERE {where_sql} ORDER BY id LIMIT 25",
                        params,
                    ).fetchall()
    data = [
        {"id": r[0], "name": r[1], "tax_id": r[2], "tax_office": r[3], "email": r[4]}
        for r in rows
    ]
    return json.dumps({"count": len(data), "customers": data}, ensure_ascii=False)


def tool_stok_sorgula(db_path: Path, q: str = "") -> str:
    q_clean = " ".join(str(q or "").split())
    with contextlib.closing(_conn(db_path)) as db:
        if not q_clean:
            rows = db.execute(
                "SELECT sku, name, unit_price, vat_rate, stock FROM products ORDER BY sku LIMIT 50"
            ).fetchall()
        else:
            term = f"%{_escape_like(q_clean)}%"
            rows = db.execute(
                "SELECT sku, name, unit_price, vat_rate, stock FROM products "
                "WHERE fold_tr(sku) LIKE fold_tr(?) ESCAPE '\\' "
                "OR fold_tr(name) LIKE fold_tr(?) ESCAPE '\\' ORDER BY sku LIMIT 50",
                (term, term),
            ).fetchall()
            if not rows:
                stoks = _softened_tokens(q_clean)
                if stoks:
                    where_sql, params = _col_token_filter(("sku", "name"), stoks)
                    rows = db.execute(
                        f"SELECT sku, name, unit_price, vat_rate, stock FROM products WHERE {where_sql} ORDER BY sku LIMIT 50",
                        params,
                    ).fetchall()
    data = [
        {"sku": r[0], "name": r[1], "unit_price": r[2], "vat_rate": r[3], "stock": r[4]}
        for r in rows
    ]
    return json.dumps({"count": len(data), "products": data}, ensure_ascii=False)


def tool_cari_ekle(db_path: Path, name: str, tax_id: str, tax_office: str = "", email: str = "") -> str:
    clean_name = " ".join(str(name or "").split())[:120]
    if not clean_name:
        raise ValueError("Müşteri/firma ünvanı boş olamaz.")
    ok, clean_tid, kind = validate_tax_id(tax_id)
    if not ok:
        raise ValueError(kind)
    with contextlib.closing(_conn(db_path)) as db:
        try:
            cur = db.execute(
                "INSERT INTO customers (name, tax_id, tax_office, email) VALUES (?, ?, ?, ?)",
                (clean_name, clean_tid, str(tax_office or "").strip()[:80], str(email or "").strip()[:120]),
            )
            db.commit()
        except sqlite3.IntegrityError as e:
            raise ValueError(f"Bu {kind} zaten kayıtlı: {clean_tid}") from e
        cid = cur.lastrowid
    return json.dumps(
        {"ok": True, "id": cid, "name": clean_name, "tax_id": clean_tid, "tax_kind": kind},
        ensure_ascii=False,
    )


def tool_siparis_ozet(db_path: Path, customer: str, items_json: str) -> str:
    cust_q = str(customer or "").strip()
    if not cust_q:
        raise ValueError("Müşteri adı veya VKN/TCKN gerekli.")
    try:
        items = json.loads(items_json) if isinstance(items_json, str) else items_json
    except json.JSONDecodeError as e:
        raise ValueError(f"items_json geçerli JSON değil: {e}") from e
    if not isinstance(items, list) or not items:
        raise ValueError("items_json en az 1 kalem içermeli.")

    with contextlib.closing(_conn(db_path)) as db:
        c_row = db.execute(
            "SELECT id, name, tax_id, tax_office FROM customers "
            "WHERE tax_id=? OR fold_tr(name) LIKE fold_tr(?) ESCAPE '\\' ORDER BY id LIMIT 1",
            (re.sub(r"[\s\-]+", "", cust_q), f"%{_escape_like(' '.join(cust_q.split()))}%"),
        ).fetchone()
        if not c_row:
            stoks = _softened_tokens(cust_q)
            if stoks:
                where_sql, params = _col_token_filter(("name",), stoks)
                c_row = db.execute(
                    f"SELECT id, name, tax_id, tax_office FROM customers WHERE {where_sql} ORDER BY id LIMIT 1",
                    params,
                ).fetchone()
        if not c_row:
            raise ValueError(f"Cari kayıt bulunamadı: {cust_q}")

        lines = []
        subtotal = Decimal("0.00")
        vat_total = Decimal("0.00")
        for it in items:
            if not isinstance(it, dict):
                raise ValueError("Her kalem nesne olmalı.")
            sku = str(it.get("sku") or "").strip().upper()
            raw_qty = it.get("qty")
            qty = _dec(1 if raw_qty is None else raw_qty, "qty")
            if qty <= 0:
                raise ValueError("Miktar 0'dan büyük olmalı.")
            raw_up = it.get("unit_price")
            raw_vat = it.get("vat_rate")
            if sku:
                p_row = db.execute(
                    "SELECT sku, name, unit_price, vat_rate FROM products WHERE upper(sku)=?",
                    (sku,),
                ).fetchone()
                if not p_row:
                    raise ValueError(f"SKU bulunamadı: {sku}")
                p_name = p_row[1]
                unit_price = _dec(p_row[2] if raw_up is None else raw_up, "unit_price")
                vat_rate = _dec(p_row[3] if raw_vat is None else raw_vat, "vat_rate")
            else:
                p_name = str(it.get("name") or "Hizmet").strip()[:120]
                unit_price = _dec(0 if raw_up is None else raw_up, "unit_price")
                vat_rate = _dec(20 if raw_vat is None else raw_vat, "vat_rate")
            if unit_price < 0:
                raise ValueError("Birim fiyat negatif olamaz.")
            if vat_rate < 0 or vat_rate > 100:
                raise ValueError("KDV oranı 0 ile 100 arasında olmalı.")
            line_sub = _q2(qty * unit_price)
            line_vat = _q2(line_sub * vat_rate / Decimal("100"))
            subtotal += line_sub
            vat_total += line_vat
            lines.append({
                "sku": sku,
                "name": p_name,
                "qty": str(qty),
                "unit_price": str(_q2(unit_price)),
                "vat_rate": str(vat_rate),
                "line_total": str(line_sub),
            })

    grand = _q2(subtotal + vat_total)
    return json.dumps(
        {
            "customer": c_row[1],
            "tax_id": c_row[2],
            "tax_office": c_row[3],
            "items": lines,
            "subtotal": str(_q2(subtotal)),
            "vat_amount": str(_q2(vat_total)),
            "total": str(grand),
            "currency": "TRY",
        },
        ensure_ascii=False,
    )


TOOL_DEFS = [
    {
        "name": "cari_ara",
        "description": "Demo ERP veritabanında firma ünvanı, VKN veya vergi dairesine göre cari ara",
        "inputSchema": {
            "type": "object",
            "properties": {"q": {"type": "string", "description": "Aranacak ünvan/VKN (boşsa tümü)"}},
        },
    },
    {
        "name": "stok_sorgula",
        "description": "Demo ERP ürün/hizmet kataloğunda SKU, fiyat, KDV ve stok sorgula",
        "inputSchema": {
            "type": "object",
            "properties": {"q": {"type": "string", "description": "SKU veya ürün adı (boşsa tümü)"}},
        },
    },
    {
        "name": "cari_ekle",
        "description": "Yeni cari müşteri ekle (10 haneli VKN veya 11 haneli TCKN kontrol hanesi doğrulanır)",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Firma veya kişi ünvanı"},
                "tax_id": {"type": "string", "description": "10 haneli VKN veya 11 haneli TCKN"},
                "tax_office": {"type": "string", "description": "Vergi dairesi (isteğe bağlı)"},
                "email": {"type": "string", "description": "E-posta adresi (isteğe bağlı)"},
            },
            "required": ["name", "tax_id"],
        },
    },
    {
        "name": "siparis_ozet",
        "description": "Cari ve SKU/kalem listesinden deterministik Decimal sipariş özeti hesapla",
        "inputSchema": {
            "type": "object",
            "properties": {
                "customer": {"type": "string", "description": "Müşteri ünvanı veya VKN"},
                "items_json": {
                    "type": "string",
                    "description": 'JSON dizi: [{"sku":"YAZ-001","qty":2}] veya [{"name":"Hizmet","qty":1,"unit_price":1000}]',
                },
            },
            "required": ["customer", "items_json"],
        },
    },
]


def _handle_request(db_path: Path, msg: dict):
    mid = msg.get("id")
    method = msg.get("method")
    raw_params = msg.get("params")
    if mid is None:
        return None
    if raw_params is not None and not isinstance(raw_params, dict):
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "Invalid params"}}
    params = raw_params or {}
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": mid,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "friday-erp-demo", "version": "1.0.0"},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOL_DEFS}}
    if method == "tools/call":
        tname = params.get("name")
        raw_args = params.get("arguments")
        if raw_args is not None and not isinstance(raw_args, dict):
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "Invalid arguments"}}
        args = raw_args or {}
        try:
            if tname == "cari_ara":
                txt = tool_cari_ara(db_path, q=args.get("q", ""))
            elif tname == "stok_sorgula":
                txt = tool_stok_sorgula(db_path, q=args.get("q", ""))
            elif tname == "cari_ekle":
                txt = tool_cari_ekle(
                    db_path,
                    name=args.get("name", ""),
                    tax_id=args.get("tax_id", ""),
                    tax_office=args.get("tax_office", ""),
                    email=args.get("email", ""),
                )
            elif tname == "siparis_ozet":
                txt = tool_siparis_ozet(
                    db_path,
                    customer=args.get("customer", ""),
                    items_json=args.get("items_json", "[]"),
                )
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": mid,
                    "result": {"isError": True, "content": [{"type": "text", "text": f"Bilinmeyen araç: {tname}"}]},
                }
            return {"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": txt}]}}
        except Exception as e:
            return {
                "jsonrpc": "2.0",
                "id": mid,
                "result": {"isError": True, "content": [{"type": "text", "text": str(e)}]},
            }
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def main(argv=None):
    ap = argparse.ArgumentParser(description="FRIDAY Yerel ERP/Cari Demo MCP Sunucusu")
    ap.add_argument("--db", default=os.environ.get("FRIDAY_ERP_DEMO_DB", str(DEFAULT_DB)))
    args = ap.parse_args(argv)
    db_path = Path(args.db)
    init_db(db_path)

    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(msg, dict):
            continue
        resp = _handle_request(db_path, msg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
