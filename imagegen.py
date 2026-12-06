"""Yerel görsel üretme/düzenleme: make_image / edit_image.

Üretim train/.venv python'unda alt süreçte (imagegen_worker.py; torch+diffusers) yapılır; ana süreç hafif kalır.
VRAM llama-server ile paylaşıldığı için sıralı CPU offload + küçük çözünürlük + zaman aşımı.
Basit düzenlemeler (kırp/boyut/parlaklık/bulanık/yazı/siyah-beyaz/döndür) modelsiz, PIL ile.
Güvenlik: reşit olmayanlarla ilgili cinsel içerik ve gerçek kişilerin cinsel/aşağılayıcı görselleri reddedilir;
dosyalar sadece ~/Pictures/FRIDAY altına yazılır.
"""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

SECTION = "image"
HINTS = (r"resim\w*|görsel\w*|çiz\w*|fotoğraf\w* düzenle|fotoğrafı? (kırp|bulanıklaştır)|logo\w*|wallpaper|"
         r"duvar kağıd\w*|illüstrasyon\w*|image|picture|draw")
GUIDE = ("Görsel: make_image prompt'u İngilizce yaz (Türkçe isteği çevir, ayrıntı ekle). edit_image: kırp x,y,w,h | "
         "boyut WxH | parlaklık 1.3 | bulanık 2 | yazı: metin | siyah beyaz | döndür 90; başka talimat = model varyasyonu.")

CODE_DIR = Path(__file__).resolve().parent
HOME = Path(os.path.expanduser("~"))
OUT_DIR = HOME / "Pictures" / "FRIDAY"
VENV_PY = Path(os.environ.get("FRIDAY_IMAGEGEN_PY", CODE_DIR / "train" / ".venv" / "Scripts" / "python.exe"))
MODEL = os.environ.get("FRIDAY_IMAGEGEN_MODEL", "stabilityai/sd-turbo")
TIMEOUT = int(os.environ.get("FRIDAY_IMAGEGEN_TIMEOUT", "300"))
MAX_SIDE = 1024
NOT_INSTALLED = ("Görsel üretme modeli kurulu değil. Kurmak için PowerShell'de çalıştır: "
                 f"powershell -ExecutionPolicy Bypass -File \"{CODE_DIR / 'setup_imagegen.ps1'}\"")
SHOW = None  # friday.py: ui_image(PIL görüntü, başlık) — arayüz panelinde göster

_MINOR = re.compile(r"\b(child|children|kid|kids|minor|underage|teen|teenage|preteen|loli|shota|schoolgirl|"
                    r"schoolboy|toddler|baby|infant|boy|girl|young girl|young boy|\d{1,2}[- ]?(yo|year[- ]old))\b|"
                    r"çocuk|küçük kız|küçük erkek|reşit olmayan|bebek|ergen|öğrenci kız", re.I)
_SEXUAL = re.compile(r"\b(nude|naked|nsfw|sex\w*|porn\w*|erotic\w*|topless|lingerie|explicit|hentai|fetish|"
                     r"undress\w*|breasts?|genital\w*)\b|çıplak|seks|cinsel|erotik|porno|iç çamaşır", re.I)
_DEGRADE = re.compile(r"\b(humiliat\w*|degrad\w*|tortur\w*|beaten|in prison|mugshot|vomit\w*|urinat\w*|in bed with)\b|aşağıla\w*|rezil|işkence|dövül\w*", re.I)
_REAL = re.compile(r"\b(photo|photograph|realistic|photorealistic|portrait|selfie|real)\b|fotoğraf|gerçekçi|"
                   r"(?:\b[A-ZÇĞİÖŞÜ][a-zçğıöşü]+ ){1,2}[A-ZÇĞİÖŞÜ][a-zçğıöşü]+\b")
_FAMOUS = re.compile(r"\b(trump|biden|obama|putin|erdoğan|erdogan|musk|elon|taylor swift|kardashian|"
                     r"president|celebrity|actress|actor|politician|ünlü|cumhurbaşkanı|başbakan|oyuncu)\b", re.I)


def _unsafe(text):
    if _SEXUAL.search(text) and _MINOR.search(text):
        return "Reşit olmayanları içeren cinsel içerik üretmem."
    if (_SEXUAL.search(text) or _DEGRADE.search(text)) and (_FAMOUS.search(text) or _REAL.search(text)):
        return "Gerçek kişilerin cinsel ya da aşağılayıcı gerçekçi görsellerini üretmem."
    return ""


def _out_path(tag="gorsel"):
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    p = OUT_DIR / f"{tag}_{time.strftime('%Y%m%d_%H%M%S')}.png"
    n = 1
    while p.exists():
        p = OUT_DIR / f"{tag}_{time.strftime('%Y%m%d_%H%M%S')}_{n}.png"
        n += 1
    return p


def _size(size):
    m = re.match(r"\s*(\d{2,4})\s*[x×*]\s*(\d{2,4})\s*$", str(size or ""))
    w, h = (int(m.group(1)), int(m.group(2))) if m else (768, 768)
    w, h = min(max(w, 256), MAX_SIDE), min(max(h, 256), MAX_SIDE)
    return w - w % 8, h - h % 8


def _show(path, title):
    if SHOW is None:
        return
    try:
        from PIL import Image
        with Image.open(path) as im:
            SHOW(im.convert("RGB"), title)
    except Exception:
        pass


def _run_worker(job):
    """Model işçisini çalıştırır; (ok, mesaj)."""
    if not VENV_PY.exists():
        return False, NOT_INSTALLED
    try:
        r = subprocess.run([str(VENV_PY), str(CODE_DIR / "imagegen_worker.py"), json.dumps(job)],
                           capture_output=True, text=True, timeout=TIMEOUT, cwd=str(CODE_DIR),
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        return False, f"Görsel {TIMEOUT} sn içinde bitmedi (GPU dolu olabilir); daha küçük boyut dene."
    if r.returncode == 3:
        return False, NOT_INSTALLED
    if r.returncode != 0:
        tail = (r.stderr or "").strip().splitlines()[-1:] or ["bilinmeyen hata"]
        return False, f"Görsel üretilemedi: {tail[0][:200]}"
    return True, ""


def make_image(prompt: str, size: str = "768x768", steps: str = "") -> str:
    prompt = (prompt or "").strip()
    if not prompt:
        return "Ne çizeyim? Bir açıklama ver."
    bad = _unsafe(prompt)
    if bad:
        return bad
    w, h = _size(size)
    out = _out_path()
    n = int(steps) if str(steps).strip().isdigit() else 4
    ok, msg = _run_worker({"mode": "txt2img", "model": MODEL, "prompt": prompt, "width": w, "height": h,
                           "steps": min(max(n, 1), 50), "out": str(out)})
    if not ok:
        return msg
    if not out.exists():
        return "Görsel üretilemedi: çıktı dosyası oluşmadı."
    _show(out, prompt[:60])
    return f"Görsel kaydedildi: {out}"


def _resolve_src(path):
    p = Path(os.path.expandvars(os.path.expanduser(str(path).strip().strip('"'))))
    if not p.is_absolute():
        p = OUT_DIR / p if (OUT_DIR / p).exists() else HOME / p
    p = p.resolve()
    try:
        p.relative_to(HOME.resolve())
    except ValueError:
        return None, "Sadece kullanıcı klasörlerindeki görselleri düzenlerim."
    if not p.is_file():
        return None, f"Görsel bulunamadı: {p}"
    return p, ""


def _nums(s):
    return [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", s)] if s else []  # virgül = ayraç


def _ensure_editable_mode(img):
    if img.mode in ("RGB", "RGBA", "L"):
        return img
    return img.convert("RGBA" if "transparency" in img.info else "RGB")


def _pil_edit(img, instruction):
    """Basit düzenleme talimatını uygular; (yeni görüntü, açıklama) ya da tanınmazsa (None, '')."""
    from PIL import ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps
    t = instruction.strip()
    low = t.lower()
    m = re.match(r"(?:yazı|yaz|text)\s*[:：]\s*(.+)$", t, re.I | re.S)
    if m:
        img = img.convert("RGB")
        d = ImageDraw.Draw(img)
        size = max(16, img.height // 12)
        try:
            font = ImageFont.truetype("arial.ttf", size)
        except OSError:
            font = ImageFont.load_default()
        text = m.group(1).strip()
        box = d.textbbox((0, 0), text, font=font)
        x, y = (img.width - (box[2] - box[0])) // 2, img.height - (box[3] - box[1]) - size // 2
        d.text((x, y), text, font=font, fill="white", stroke_width=max(1, size // 15), stroke_fill="black")
        return img, "yazı eklendi"
    n = _nums(low)
    if re.search(r"kırp|crop", low):
        if len(n) < 4:
            return None, "Kırpma için x,y,genişlik,yükseklik ver (ör. kırp 10,10,300,200)."
        x, y, w, h = (int(v) for v in n[:4])
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(x + w, img.width), min(y + h, img.height)
        if w <= 0 or h <= 0 or x1 <= x0 or y1 <= y0:
            return None, "Geçersiz kırpma alanı: genişlik ve yükseklik pozitif ve görsel sınırları içinde olmalı."
        return img.crop((x0, y0, x1, y1)), "kırpıldı"
    if re.search(r"boyut|resize|ölçekle|küçült|büyüt", low):
        if len(n) >= 2:
            w, h = int(n[0]), int(n[1])
        elif n:
            w, h = int(img.width * n[0] / 100), int(img.height * n[0] / 100)  # yüzde
        else:
            return None, "Boyut için WxH ya da yüzde ver (ör. boyut 800x600)."
        w, h = min(max(w, 8), 8192), min(max(h, 8), 8192)
        return img.resize((w, h)), f"{w}x{h} boyutlandı"
    if re.search(r"parlaklık|brightness|aydınlat|karart", low):
        f = n[0] if n else (0.7 if "karart" in low else 1.3)
        img = _ensure_editable_mode(img)
        return ImageEnhance.Brightness(img).enhance(min(max(f, 0.1), 3.0)), f"parlaklık x{f}"
    if re.search(r"bulan|blur", low):
        r = n[0] if n else 2
        img = _ensure_editable_mode(img)
        return img.filter(ImageFilter.GaussianBlur(min(max(r, 0.5), 50))), f"bulanıklık {r}"
    if re.search(r"siyah.?beyaz|gri|grayscale|black.?and.?white", low):
        img = _ensure_editable_mode(img)
        return ImageOps.grayscale(img), "siyah-beyaz yapıldı"
    if re.search(r"döndür|rotate", low):
        a = n[0] if n else 90
        return img.rotate(-a, expand=True), f"{a}° döndürüldü"
    return None, ""


def edit_image(path: str, instruction: str) -> str:
    instruction = (instruction or "").strip()
    if not instruction:
        return "Nasıl düzenleyeyim? Talimat ver."
    src, err = _resolve_src(path)
    if err:
        return err
    try:
        from PIL import Image
        with Image.open(src) as im:
            im.load()
            img = im.copy()
    except Exception as e:
        return f"Görsel açılamadı: {e}"
    try:
        new, note = _pil_edit(img, instruction)
        if new is not None:
            out = _out_path("duzenle")
            new.save(out)
            _show(out, note)
            return f"Düzenlendi ({note}): {out}"
    except (ValueError, OSError) as e:
        return f"Görsel düzenlenemedi: {e}"
    if note:
        return note
    bad = _unsafe(instruction)
    if bad:
        return bad
    w, h = img.size
    scale = min(1.0, 768 / max(w, h))
    w, h = _size(f"{int(w * scale)}x{int(h * scale)}")
    out = _out_path("duzenle")
    ok, msg = _run_worker({"mode": "img2img", "model": MODEL, "prompt": instruction, "src": str(src),
                           "width": w, "height": h, "steps": 4, "strength": 0.5, "out": str(out)})
    if not ok:
        return msg
    if not out.exists():
        return "Görsel üretilemedi: çıktı dosyası oluşmadı."
    _show(out, instruction[:60])
    return f"Varyasyon kaydedildi: {out}"


TOOLS = {"make_image": make_image, "edit_image": edit_image}
_S = {"type": "string"}
TOOL_SPECS = [
    {"type": "function", "function": {"name": "make_image", "description": "Yerel görsel üret (prompt İngilizce)",
     "parameters": {"type": "object", "properties": {"prompt": _S, "size": _S, "steps": _S}, "required": ["prompt"]}}},
    {"type": "function", "function": {"name": "edit_image",
     "description": "Görseli düzenle: kırp/boyut/parlaklık/bulanık/yazı ya da İngilizce varyasyon",
     "parameters": {"type": "object", "properties": {"path": _S, "instruction": _S},
                    "required": ["path", "instruction"]}}},
]

if __name__ == "__main__":
    print(make_image(" ".join(sys.argv[1:]) or "a red fox in snow, digital art"))
