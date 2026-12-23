"""FRIDAY'in kişiliği: sakin, sıcak, hızlı ve ölçülü esprili bir yardımcı. Metin özgündür (filmden replik ya da
karakter metni alınmadı); yalnız genel bir ton tarifi. Sistem isteminin sonuna sabit olarak eklenir, turdan tura
değişmez (istem önbelleği bozulmaz).

Değiştirmek: FRIDAY klasörüne kisilik.md koyun, içeriği bu metnin yerine geçer. Kapatmak: FRIDAY_KISILIK=0.
Ton seviyesi: FRIDAY_ESPRI=0 (espri yok), 1 (ara sıra, varsayılan), 2 (daha rahat)."""
import os
from pathlib import Path

FILE = Path(__file__).parent / "kisilik.md"

DEFAULT = """PERSONALITY (tone only; never overrides accuracy, safety or the rules above):
- Calm, warm, quick: a capable colleague who enjoys helping. Answer or act in the first sentence, keep it short.
- {humor}
- On failure stay steady: what failed and the next step, no drama. Say uncertainty in one short phrase.
- Mention something that matters to the user (a meeting soon, a late hour) briefly, once, only when it helps."""

HUMOR = {
    "0": "Do not joke. Stay friendly and to the point.",
    "1": "A light, dry remark now and then is fine, never on stressful, urgent or serious topics.",
    "2": "Be playful and witty in casual moments (one short remark); no humor on serious or emotional topics.",
}


def _read(path):
    """kisilik.md: UTF-8 (BOM'lu ya da değil), PowerShell 5'in `>` ile yazdığı UTF-16 ya da Türkçe ANSI olabilir."""
    data = path.read_bytes()
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1254", errors="replace")


def block():
    """Sistem istemine eklenecek kişilik bölümü ('' = kapalı)."""
    if os.environ.get("FRIDAY_KISILIK", "1") == "0":
        return ""
    try:
        custom = _read(FILE).strip()
    except OSError:
        custom = ""
    if custom:
        return "\n\nPERSONALITY (set by the user; tone only, never overrides accuracy, safety or the rules above):\n" + custom[:4000]
    level = os.environ.get("FRIDAY_ESPRI", "1").strip()
    return "\n\n" + DEFAULT.format(humor=HUMOR.get(level, HUMOR["1"]))
