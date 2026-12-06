"""e-Fatura / e-Arşiv entegrasyonu.

Akış: draft_invoice → approve_invoice (iç onay + arşiv) → send_einvoice (resmî gönderim).

- Onaylı her fatura için GİB UBL-TR 1.2 XML üretilir (`exports/einvoice/`). Bu XML herhangi bir özel entegratöre
  veya GİB e-Arşiv portalına elle yüklenebilir (sağlayıcı "file").
- Sağlayıcı "parasut": Paraşüt API v4 ile fatura oluşturur; alıcı e-Fatura mükellefiyse e-Fatura, değilse e-Arşiv keser.
- Varsayılan mod "dry_run": hiçbir şey gönderilmez, yalnız ne gönderileceği raporlanır. Gerçek gönderim için
  `efatura.json` içinde `"mode": "live"` gerekir ve her gönderimde ayrıca kullanıcı onay kartı çıkar.
- Aynı fatura iki kez gönderilemez; her adım denetim kaydına (audit_log) yazılır.
"""
import contextlib
import json
import urllib.parse
import urllib.request
import uuid
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from xml.sax.saxutils import escape as _x

import workflows

BASE = Path(__file__).parent
CONFIG_PATH = BASE / "efatura.json"
OUT_DIR = BASE / "exports" / "einvoice"

SECTION = "efatura"
HINTS = r"fatura\w*|e-?fatura\w*|e-?arşiv\w*|gib\b|paraşüt\w*|parasut\w*|resm[iî]\w*"
GUIDE = ("e-Fatura: yalnız onaylı (approved) faturalar send_einvoice ile resmî gönderilir; kullanıcı ayrıca onaylar. "
         "efatura_status ile yapılandırma ve gönderim durumunu göster. Gönderilmeyen faturaya 'resmî' deme.")

CONFIRM = None  # friday.py bağlar; None ise workflows.CONFIRM kullanılır
HTTP = None     # testler için: lambda method, url, headers, body -> (status, dict)

PARASUT_API = "https://api.parasut.com"


# --- Yapılandırma ---------------------------------------------------------------
def load_config() -> dict:
    cfg = {"provider": "file", "mode": "dry_run", "seller": {}, "parasut": {}, "series": "FRD"}
    if CONFIG_PATH.exists():
        cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
    return cfg


def _seller_problems(seller: dict) -> list[str]:
    need = {"name": "ünvan", "tax_id": "VKN/TCKN", "tax_office": "vergi dairesi", "city": "il", "address": "adres"}
    return [f"satıcı {tr}" for k, tr in need.items() if not str(seller.get(k, "")).strip()]


# --- Kayıt tablosu --------------------------------------------------------------
def _db():
    db = workflows._db()
    db.execute("""CREATE TABLE IF NOT EXISTS einvoice_submissions (
        draft_id TEXT PRIMARY KEY, ts TEXT NOT NULL, provider TEXT, mode TEXT, kind TEXT,
        status TEXT, invoice_no TEXT, uuid TEXT, remote_id TEXT, xml_path TEXT, message TEXT)""")
    return db


def submission(draft_id: str) -> dict | None:
    with contextlib.closing(_db()) as db:
        r = db.execute("SELECT draft_id, ts, provider, mode, kind, status, invoice_no, uuid, remote_id, xml_path, "
                       "message FROM einvoice_submissions WHERE draft_id=?", (draft_id,)).fetchone()
    keys = ("draft_id", "ts", "provider", "mode", "kind", "status", "invoice_no", "uuid", "remote_id",
            "xml_path", "message")
    return dict(zip(keys, r)) if r else None


def _save(rec: dict):
    with contextlib.closing(_db()) as db:
        db.execute("INSERT OR REPLACE INTO einvoice_submissions VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                   tuple(rec.get(k, "") for k in ("draft_id", "ts", "provider", "mode", "kind", "status",
                                                  "invoice_no", "uuid", "remote_id", "xml_path", "message")))
        db.commit()


def _get_invoice(draft_id: str) -> dict:
    for inv in workflows.list_invoices_data(limit=100):
        if inv["id"] == draft_id:
            return inv
    raise ValueError(f"Fatura bulunamadı: {draft_id}")


def _next_invoice_no(series: str, year: int) -> str:
    prefix = f"{(series or 'FRD').upper()[:3]:A<3}{year}"
    with contextlib.closing(_db()) as db:
        n = db.execute("SELECT COUNT(*) FROM einvoice_submissions WHERE invoice_no LIKE ?", (prefix + "%",)).fetchone()[0]
    return f"{prefix}{n + 1:09d}"


# --- UBL-TR XML -----------------------------------------------------------------
def _party(p: dict, tag: str) -> str:
    tid = str(p.get("tax_id", ""))
    scheme = "TCKN" if len(tid) == 11 else "VKN"
    person = ""
    if scheme == "TCKN":
        first, _, last = str(p.get("name", "")).strip().rpartition(" ")
        person = (f"<cac:Person><cbc:FirstName>{_x(first or last)}</cbc:FirstName>"
                  f"<cbc:FamilyName>{_x(last)}</cbc:FamilyName></cac:Person>")
    return (f"<cac:{tag}><cac:Party>"
            f"<cac:PartyIdentification><cbc:ID schemeID=\"{scheme}\">{_x(tid)}</cbc:ID></cac:PartyIdentification>"
            f"<cac:PartyName><cbc:Name>{_x(p.get('name', ''))}</cbc:Name></cac:PartyName>"
            f"<cac:PostalAddress><cbc:StreetName>{_x(p.get('address', ''))}</cbc:StreetName>"
            f"<cbc:CitySubdivisionName>{_x(p.get('district', ''))}</cbc:CitySubdivisionName>"
            f"<cbc:CityName>{_x(p.get('city', ''))}</cbc:CityName>"
            f"<cac:Country><cbc:Name>Türkiye</cbc:Name></cac:Country></cac:PostalAddress>"
            f"<cac:PartyTaxScheme><cac:TaxScheme><cbc:Name>{_x(p.get('tax_office', ''))}</cbc:Name>"
            f"</cac:TaxScheme></cac:PartyTaxScheme>{person}</cac:Party></cac:{tag}>")


def build_ubl(inv: dict, seller: dict, buyer: dict, invoice_no: str, inv_uuid: str,
              profile: str = "EARSIVFATURA", issued: datetime | None = None) -> str:
    """Onaylı fatura kaydından GİB UBL-TR 1.2 (SATIS) XML üretir. Tutarlar taslaktaki Decimal değerlerdir."""
    issued = issued or datetime.now()
    cur = inv.get("currency", "TRY").upper().replace("TL", "TRY")
    rate = Decimal(str(inv["vat_rate"]))
    lines = []
    for i, it in enumerate(inv["items"], 1):
        lt = Decimal(str(it["line_total"]))
        lvat = (lt * rate / 100).quantize(Decimal("0.01"))
        lines.append(
            f"<cac:InvoiceLine><cbc:ID>{i}</cbc:ID>"
            f"<cbc:InvoicedQuantity unitCode=\"C62\">{_x(str(it['qty']))}</cbc:InvoicedQuantity>"
            f"<cbc:LineExtensionAmount currencyID=\"{cur}\">{lt}</cbc:LineExtensionAmount>"
            f"<cac:TaxTotal><cbc:TaxAmount currencyID=\"{cur}\">{lvat}</cbc:TaxAmount>"
            f"<cac:TaxSubtotal><cbc:TaxableAmount currencyID=\"{cur}\">{lt}</cbc:TaxableAmount>"
            f"<cbc:TaxAmount currencyID=\"{cur}\">{lvat}</cbc:TaxAmount><cbc:Percent>{_x(str(inv['vat_rate']))}</cbc:Percent>"
            f"<cac:TaxCategory><cac:TaxScheme><cbc:Name>KDV</cbc:Name><cbc:TaxTypeCode>0015</cbc:TaxTypeCode>"
            f"</cac:TaxScheme></cac:TaxCategory></cac:TaxSubtotal></cac:TaxTotal>"
            f"<cac:Item><cbc:Name>{_x(it['name'])}</cbc:Name></cac:Item>"
            f"<cac:Price><cbc:PriceAmount currencyID=\"{cur}\">{_x(str(it['unit_price']))}</cbc:PriceAmount></cac:Price>"
            f"</cac:InvoiceLine>")
    return (
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>"
        "<Invoice xmlns=\"urn:oasis:names:specification:ubl:schema:xsd:Invoice-2\" "
        "xmlns:cac=\"urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2\" "
        "xmlns:cbc=\"urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2\">"
        "<cbc:UBLVersionID>2.1</cbc:UBLVersionID><cbc:CustomizationID>TR1.2</cbc:CustomizationID>"
        f"<cbc:ProfileID>{profile}</cbc:ProfileID><cbc:ID>{_x(invoice_no)}</cbc:ID>"
        f"<cbc:CopyIndicator>false</cbc:CopyIndicator><cbc:UUID>{inv_uuid}</cbc:UUID>"
        f"<cbc:IssueDate>{issued:%Y-%m-%d}</cbc:IssueDate><cbc:IssueTime>{issued:%H:%M:%S}</cbc:IssueTime>"
        f"<cbc:InvoiceTypeCode>SATIS</cbc:InvoiceTypeCode><cbc:DocumentCurrencyCode>{cur}</cbc:DocumentCurrencyCode>"
        f"<cbc:LineCountNumeric>{len(lines)}</cbc:LineCountNumeric>"
        + _party(seller, "AccountingSupplierParty") + _party(buyer, "AccountingCustomerParty") +
        f"<cac:TaxTotal><cbc:TaxAmount currencyID=\"{cur}\">{inv['vat_amount']}</cbc:TaxAmount>"
        f"<cac:TaxSubtotal><cbc:TaxableAmount currencyID=\"{cur}\">{inv['subtotal']}</cbc:TaxableAmount>"
        f"<cbc:TaxAmount currencyID=\"{cur}\">{inv['vat_amount']}</cbc:TaxAmount><cbc:Percent>{_x(str(inv['vat_rate']))}</cbc:Percent>"
        "<cac:TaxCategory><cac:TaxScheme><cbc:Name>KDV</cbc:Name><cbc:TaxTypeCode>0015</cbc:TaxTypeCode>"
        "</cac:TaxScheme></cac:TaxCategory></cac:TaxSubtotal></cac:TaxTotal>"
        f"<cac:LegalMonetaryTotal><cbc:LineExtensionAmount currencyID=\"{cur}\">{inv['subtotal']}</cbc:LineExtensionAmount>"
        f"<cbc:TaxExclusiveAmount currencyID=\"{cur}\">{inv['subtotal']}</cbc:TaxExclusiveAmount>"
        f"<cbc:TaxInclusiveAmount currencyID=\"{cur}\">{inv['total']}</cbc:TaxInclusiveAmount>"
        f"<cbc:PayableAmount currencyID=\"{cur}\">{inv['total']}</cbc:PayableAmount></cac:LegalMonetaryTotal>"
        + "".join(lines) + "</Invoice>")


# --- Paraşüt API v4 -------------------------------------------------------------
def _http(method: str, url: str, headers: dict, body=None):
    if HTTP is not None:
        return HTTP(method, url, headers, body)
    data = None
    if body is not None:
        if headers.get("Content-Type") == "application/x-www-form-urlencoded":
            data = urllib.parse.urlencode(body).encode()
        else:
            data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}


class Parasut:
    def __init__(self, conf: dict):
        miss = [k for k in ("client_id", "client_secret", "username", "password", "company_id") if not conf.get(k)]
        if miss:
            raise ValueError("Paraşüt ayarı eksik: " + ", ".join(miss))
        self.c = conf
        self.base = conf.get("api_url", PARASUT_API).rstrip("/")
        self.token = ""

    def _auth(self):
        st, js = _http("POST", f"{self.base}/oauth/token", {"Content-Type": "application/x-www-form-urlencoded"}, {
            "grant_type": "password", "client_id": self.c["client_id"], "client_secret": self.c["client_secret"],
            "username": self.c["username"], "password": self.c["password"],
            "redirect_uri": "urn:ietf:wg:oauth:2.0:oob"})
        if st != 200 or not js.get("access_token"):
            raise RuntimeError(f"Paraşüt girişi başarısız (HTTP {st}).")
        self.token = js["access_token"]

    def call(self, method: str, path: str, body=None):
        if not self.token:
            self._auth()
        url = f"{self.base}/v4/{self.c['company_id']}/{path.lstrip('/')}"
        st, js = _http(method, url, {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json",
                                     "Accept": "application/json"}, body)
        if st >= 400:
            err = "; ".join(str(e.get("detail") or e.get("title")) for e in js.get("errors", [])) or js
            raise RuntimeError(f"Paraşüt hatası (HTTP {st}): {err}")
        return js

    def contact_id(self, buyer: dict) -> str:
        tid = buyer["tax_id"]
        js = self.call("GET", "contacts?" + urllib.parse.urlencode({"filter[tax_number]": tid}))
        if js.get("data"):
            return js["data"][0]["id"]
        js = self.call("POST", "contacts", {"data": {"type": "contacts", "attributes": {
            "name": buyer["name"], "tax_number": tid, "tax_office": buyer.get("tax_office", ""),
            "city": buyer.get("city", ""), "district": buyer.get("district", ""), "address": buyer.get("address", ""),
            "email": buyer.get("email", ""), "contact_type": "person" if len(tid) == 11 else "company",
            "account_type": "customer"}}})
        return js["data"]["id"]

    def einvoice_address(self, tax_id: str) -> str:
        js = self.call("GET", "e_invoice_inboxes?" + urllib.parse.urlencode({"filter[vkn]": tax_id}))
        return (js.get("data") or [{}])[0].get("attributes", {}).get("e_invoice_address", "")

    def send(self, inv: dict, buyer: dict, invoice_no: str) -> dict:
        cid = self.contact_id(buyer)
        cur = inv.get("currency", "TRY").upper()
        details = [{"type": "sales_invoice_details", "attributes": {
            "quantity": str(it["qty"]), "unit_price": str(it["unit_price"]),
            "vat_rate": str(inv["vat_rate"]), "description": it["name"]}} for it in inv["items"]]
        js = self.call("POST", "sales_invoices", {"data": {"type": "sales_invoices", "attributes": {
            "item_type": "invoice", "issue_date": datetime.now().strftime("%Y-%m-%d"),
            "invoice_series": invoice_no[:3], "invoice_id": int(invoice_no[7:]),
            "currency": "TRL" if cur in ("TRY", "TL") else cur, "description": f"FRIDAY {inv['id']}"},
            "relationships": {"contact": {"data": {"id": cid, "type": "contacts"}},
                              "details": {"data": details}}}})
        sid = js["data"]["id"]
        addr = self.einvoice_address(buyer["tax_id"])
        if addr:
            job = self.call("POST", "e_invoices", {"data": {"type": "e_invoices", "attributes": {
                "scenario": "basic", "to": addr},
                "relationships": {"invoice": {"data": {"id": sid, "type": "sales_invoices"}}}}})
            kind = "e-Fatura"
        else:
            job = self.call("POST", "e_archives", {"data": {"type": "e_archives", "attributes": {},
                "relationships": {"sales_invoice": {"data": {"id": sid, "type": "sales_invoices"}}}}})
            kind = "e-Arşiv"
        return {"kind": kind, "remote_id": sid, "job_id": (job.get("data") or {}).get("id", "")}


# --- Ana işlem ------------------------------------------------------------------
def send_einvoice_data(draft_id: str, buyer_extra: dict | None = None, confirm_fn=None) -> dict:
    cfg = load_config()
    did = str(draft_id).strip()
    prev = submission(did)
    if prev and prev["status"] == "sent":
        return {"ok": False, "status": "already_sent",
                "message": f"Bu fatura zaten resmî gönderildi ({prev['kind']} {prev['invoice_no']})."}
    inv = _get_invoice(did)
    if inv["status"] != "approved":
        return {"ok": False, "status": "not_approved",
                "message": "Önce faturayı onaylayın (approve_invoice); taslak resmî gönderilemez."}
    seller = cfg.get("seller") or {}
    problems = _seller_problems(seller)
    if problems:
        return {"ok": False, "status": "config",
                "message": "efatura.json eksik: " + ", ".join(problems) + ". Örnek: efatura.example.json"}
    buyer = {"name": inv["customer"], "tax_id": inv["tax_id"], **(buyer_extra or {})}

    now = datetime.now()
    invoice_no = prev["invoice_no"] if prev and prev.get("invoice_no") else _next_invoice_no(cfg.get("series", "FRD"), now.year)
    inv_uuid = prev["uuid"] if prev and prev.get("uuid") else str(uuid.uuid4()).upper()
    profile = "EARSIVFATURA" if len(buyer["tax_id"]) == 11 else "TEMELFATURA"
    xml = build_ubl(inv, seller, buyer, invoice_no, inv_uuid, profile=profile, issued=now)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    xml_path = OUT_DIR / f"{invoice_no}.xml"
    xml_path.write_text(xml, encoding="utf-8")
    rec = {"draft_id": did, "ts": now.isoformat(timespec="seconds"), "provider": cfg["provider"],
           "mode": cfg["mode"], "kind": "", "status": "prepared", "invoice_no": invoice_no, "uuid": inv_uuid,
           "remote_id": "", "xml_path": str(xml_path), "message": ""}

    if cfg["provider"] == "file":
        rec.update(kind="UBL-TR XML", message="XML hazır; entegratör veya GİB portalına yükleyin.")
        _save(rec)
        workflows.record_audit("einvoice", "xml_prepared", did, f"UBL-TR XML hazırlandı: {xml_path.name}",
                               status="prepared")
        return {"ok": True, "status": "prepared", "invoice_no": invoice_no, "xml_path": str(xml_path),
                "message": f"Resmî gönderim yapılmadı. UBL-TR XML hazırlandı: {xml_path.name}. "
                           "Bu dosyayı entegratörünüze veya GİB e-Arşiv portalına yükleyin."}

    if cfg["provider"] != "parasut":
        raise ValueError(f"Bilinmeyen sağlayıcı: {cfg['provider']}")
    api = Parasut(cfg.get("parasut") or {})
    if cfg["mode"] != "live":
        rec.update(message="dry_run: gönderilmedi")
        _save(rec)
        workflows.record_audit("einvoice", "dry_run", did, f"Deneme modu: {invoice_no} gönderilmedi", status="dry_run")
        return {"ok": True, "status": "dry_run", "invoice_no": invoice_no, "xml_path": str(xml_path),
                "message": f"DENEME MODU: {invoice_no} Paraşüt'e gönderilmedi. Gerçek gönderim için efatura.json "
                           "içinde \"mode\": \"live\" yapın."}

    checker = confirm_fn or CONFIRM or workflows.CONFIRM
    summary = (f"RESMÎ FATURA GÖNDERİMİ (geri alınamaz, yalnız iptal/iade faturasıyla düzeltilir)\n"
               f"Fatura No: {invoice_no}\nAlıcı: {buyer['name']} ({buyer['tax_id']})\n"
               f"Genel Toplam: {inv['total']} {inv['currency']}\nSağlayıcı: Paraşüt")
    if not checker("Resmî e-Fatura Gönderimi", summary):
        workflows.record_audit("einvoice", "send_rejected", did, "Resmî gönderim reddedildi", status="rejected")
        return {"ok": False, "status": "rejected", "message": "Resmî gönderim iptal edildi; hiçbir şey gönderilmedi."}
    try:
        res = api.send(inv, buyer, invoice_no)
    except Exception as e:
        rec.update(status="error", message=str(e))
        _save(rec)
        workflows.record_audit("einvoice", "send_error", did, str(e)[:300], status="error")
        return {"ok": False, "status": "error", "message": f"Gönderim başarısız: {e}"}
    rec.update(status="sent", kind=res["kind"], remote_id=res["remote_id"], message=f"job {res['job_id']}")
    _save(rec)
    workflows.record_audit("einvoice", "sent", did, f"{res['kind']} gönderildi: {invoice_no} · {inv['total']} "
                           f"{inv['currency']}", details=res, status="sent")
    return {"ok": True, "status": "sent", "invoice_no": invoice_no, **res,
            "message": f"{res['kind']} Paraşüt'e gönderildi: {invoice_no}. GİB onayı birkaç dakika sürebilir."}


# --- FRIDAY araçları ------------------------------------------------------------
def send_einvoice(draft_id: str, buyer_city: str = "", buyer_address: str = "", buyer_tax_office: str = "",
                  buyer_email: str = "") -> str:
    """Onaylı faturayı resmî e-Fatura/e-Arşiv olarak gönderir (ya da UBL-TR XML hazırlar)."""
    extra = {k: v for k, v in (("city", buyer_city), ("address", buyer_address),
                               ("tax_office", buyer_tax_office), ("email", buyer_email)) if v}
    try:
        return send_einvoice_data(draft_id, extra)["message"]
    except Exception as e:
        return f"Hata: {e}"


def efatura_status(draft_id: str = "") -> str:
    """e-Fatura yapılandırmasını veya bir faturanın resmî gönderim durumunu gösterir."""
    if draft_id:
        s = submission(draft_id.strip())
        if not s:
            return "Bu fatura için resmî gönderim yapılmadı; şu an yalnız iç kayıttır, mali geçerliliği yok."
        return f"{s['invoice_no']} · {s['kind'] or '-'} · durum: {s['status']} · mod: {s['mode']} · {s['message']}"
    cfg = load_config()
    probs = _seller_problems(cfg.get("seller") or {})
    return (f"Sağlayıcı: {cfg['provider']} · mod: {cfg['mode']}"
            + (f" · eksik: {', '.join(probs)}" if probs else " · satıcı bilgileri tamam"))


TOOLS = {f.__name__: f for f in (send_einvoice, efatura_status)}
TOOL_SPECS = [
    {"type": "function", "function": {
        "name": "send_einvoice",
        "description": "ONAYLI faturayı resmî e-Fatura/e-Arşiv olarak gönder (kullanıcı ayrıca onaylar) veya UBL-TR XML hazırla",
        "parameters": {"type": "object", "properties": {
            "draft_id": {"type": "string"},
            "buyer_city": {"type": "string", "description": "Alıcı ili"},
            "buyer_address": {"type": "string", "description": "Alıcı adresi"},
            "buyer_tax_office": {"type": "string", "description": "Alıcı vergi dairesi"},
            "buyer_email": {"type": "string"}},
            "required": ["draft_id"]}}},
    {"type": "function", "function": {
        "name": "efatura_status",
        "description": "e-Fatura ayarlarını veya bir faturanın resmî gönderim durumunu göster",
        "parameters": {"type": "object", "properties": {"draft_id": {"type": "string"}}}}},
]
