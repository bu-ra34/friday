"""Ekranda tıklanacak yeri bulma (click_on_screen için): "numaralı işaretleme" (set-of-marks).

1. Klasik görüntü işleme (numpy + scipy.ndimage) aday öğeleri bulur: simge boyutundaki lekeler ve yatayda
   birleştirilmiş yazı öbekleri. Uzun düz çizgiler (pencere/kutu kenarları) önce silinir ki bir çerçeve içindekileri
   yutmasın.
2. Her adayın etrafına numaralı renkli kutu çizilir; görme modeli hedefin KENDİSİ olan kutunun numarasını (ya da
   null) söyler. Hedef "simge/ikon/logo" diyorsa sadece simge biçimli adaylar çizilir: FRIDAY'in kendi terminalinde
   hedefin adının geçtiği yazı satırları seçenek olmaz.
3. Yakın bakış: seçilen kutunun çevresi kesilip 2x büyütülür, yeniden işaretlenip tekrar sorulur ("önce ne
   gördüğünü yaz, sonra numara ya da null"). Komşu simgeyle karıştırmayı düzeltir, "burada yok" demeye izin verir.
4. Kör doğrulama: seçilen öğenin küçük bir kesiti hedefin adı SÖYLENMEDEN tarif ettirilir, sonra metin bir yargıç
   tarifle hedefi karşılaştırır. Uydurma eşleşmeleri reddeder (Steam istendi, yapboz simgesi seçilmişti).
Tıklama noktası = seçilen aday kutusunun merkezi.

Ölçüm (28.10.2026, Opera GX kenar çubuğu + sahte FRIDAY terminali olan ekranlar): 7 görünür hedefte 6 isabet,
isabetlerde ortalama 2.6 px sapma, 0 yanlış tıklama, ekranda olmayan 2 hedefin ikisi de reddedildi. Eski iki
aşamalı koordinat sorusu aynı sette 7/18 tutturdu, Spotify simgesini 4 denemenin hiçbirinde bulamadı (GX temasında
simge altın sarısı, model "Spotify yok" diyordu) ve terminaldeki "Spotify" yazısına tıkladı.
Hedef başına 2 tam görüntü + 1 küçük kesit + 1 metin isteği: boş sunucuda ~26-30 sn.
"""
import base64
import io
import json
import re
import urllib.request

import numpy as np
from PIL import Image, ImageDraw, ImageFont


class _LazyNdimage:
    """scipy.ndimage ilk kullanımda yüklenir: FRIDAY açılışında ~0,2-0,3 sn kazandırır (ekrana tıklama nadir)."""

    def __getattr__(self, name):
        from scipy import ndimage
        globals()["ndi"] = ndimage
        return getattr(ndimage, name)


ndi = _LazyNdimage()

LLAMA_URL = "http://127.0.0.1:8080"

# --- ayarlar (karşılaştırma setinde ayarlandı) ---
P = dict(
    edge_t=40,          # kenar sayılan RGB farkı
    line_len=110,       # bu uzunlukta (px) düz kenarlar içerik değil çerçevedir
    icon_dil=2,         # bir simgenin çizgilerini birbirine yapıştıran genişletme (px)
    gap=6,              # harfleri/kelimeleri tek öbekte birleştiren yatay boşluk (px)
    icon_min=7, icon_max=64,
    icon_aspect=2.5,    # simgeler kabaca karedir; daha geniş tek leke bir kelimedir
    send_max=1600,      # modele giden görüntünün uzun kenarı (friday._vision ile aynı)
    font_px=15,         # numara yazısının yüksekliği (gönderilen görüntü pikseli)
    max_marks=140,      # ilk geçişte en fazla işaret (aşılırsa önce simge biçimliler)
    zoom=True,          # ilk cevabın çevresinde ikinci, yakın işaretleme geçişi
    zoom_box=(520, 300),  # yakın bakış kesitinin (g, y) boyutu, asıl piksel
    zoom_scale=2.0,
    verify=True,        # kör kontrol: seçilen öğeyi hedefin adını söylemeden tarif ettir, metin yargıç karşılaştırsın
    verify_side=320,    # doğrulama kesitinin büyütülmüş uzun kenarı (px)
    icon_words=r"simge|ikon|icon|logo",  # hedef simge istiyorsa sadece simge biçimli adaylar (yazı satırı yok)
)

PALETTE = [(230, 25, 75), (0, 130, 200), (245, 130, 48), (145, 30, 180), (60, 180, 75),
           (240, 50, 230), (0, 128, 128), (170, 110, 40), (128, 0, 0), (0, 0, 128)]


# --- aday bulma ---------------------------------------------------------------------------------------------------
def _edges(a, t):
    a = a.astype(np.int16)
    dx = np.abs(np.diff(a, axis=1)).max(axis=2)
    dy = np.abs(np.diff(a, axis=0)).max(axis=2)
    e = np.zeros(a.shape[:2], bool)
    e[:, 1:] |= dx > t
    e[1:, :] |= dy > t
    return e


def _boxes(mask):
    lab, n = ndi.label(mask)
    out = []
    for i, sl in enumerate(ndi.find_objects(lab), 1):
        if sl is None:
            continue
        out.append((sl[1].start, sl[0].start, sl[1].stop, sl[0].stop, int((lab[sl] == i).sum())))
    return out


def detect(img, p=P, band_w=None):
    """Aday kutular [(x0, y0, x1, y1, tür)] görüntü pikselinde; tür 'icon' ya da 'text'.
    band_w: tam ekranın/pencerenin genişliği (kesitler için) - bunun %60'ından geniş yazı bir sayfa şerididir."""
    a = np.asarray(img.convert("RGB"))
    e = _edges(a, p["edge_t"])
    L = p["line_len"]
    lines = ndi.binary_opening(e, np.ones((1, L), bool)) | ndi.binary_opening(e, np.ones((L, 1), bool))
    e &= ~ndi.binary_dilation(lines, iterations=1)
    d = p["icon_dil"]
    blobs = [b for b in _boxes(ndi.binary_dilation(e, iterations=d))]
    blobs = [(x0 + d, y0 + d, x1 - d, y1 - d, n) for x0, y0, x1, y1, n in blobs]
    blobs = [b for b in blobs if b[2] - b[0] >= 3 and b[3] - b[1] >= 3]
    g = p["gap"]
    phr_mask = ndi.binary_dilation(e, np.ones((3, 2 * g + 1), bool))
    lab, _ = ndi.label(phr_mask)
    groups = {}
    for b in blobs:
        cy, cx = (b[1] + b[3]) // 2, (b[0] + b[2]) // 2
        k = lab[min(cy, lab.shape[0] - 1), min(cx, lab.shape[1] - 1)]
        if k == 0:  # merkez bir deliğe düştü (halka biçimli simge): lekenin herhangi bir pikselini kullan
            sub = lab[b[1]:b[3], b[0]:b[2]]
            nz = sub[sub > 0]
            k = int(nz[0]) if nz.size else -id(b)
        groups.setdefault(k, []).append(b)
    cands = []
    lo, hi = p["icon_min"], p["icon_max"]
    for k, bs in groups.items():
        x0, y0 = min(b[0] for b in bs), min(b[1] for b in bs)
        x1, y1 = max(b[2] for b in bs), max(b[3] for b in bs)
        w, h = x1 - x0, y1 - y0
        if h > 2.2 * hi or w > (band_w or a.shape[1]) * 0.6:   # büyük resimler / sayfa boyu şeritler tıklama hedefi değil
            continue
        if len(bs) == 1 or (w <= hi and h <= hi and w <= 1.6 * h):
            if lo <= w <= hi and lo <= h <= hi:   # simgeler kabaca kare; daha geniş leke kısa bir kelime
                kind = "icon" if max(w, h) <= p["icon_aspect"] * min(w, h) else "text"
                cands.append((x0, y0, x1, y1, kind))
            elif w > hi and 6 <= h <= hi:          # tek uzun leke: bir kelime / altı çizili bağlantı
                cands.append((x0, y0, x1, y1, "text"))
        else:
            if 6 <= h <= 2 * hi:
                cands.append((x0, y0, x1, y1, "text"))
    return _dedupe(cands)


def _iou(a, b):
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / u if u else 0


def _dedupe(c):
    c = sorted(c, key=lambda b: (b[1] // 8, b[0]))
    out = []
    for b in c:
        if all(_iou(b, o) < 0.6 for o in out):
            out.append(b)
    return out


# --- işaretleri çizme ---------------------------------------------------------------------------------------------
def _font(px):
    for f in ("C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/segoeuib.ttf"):
        try:
            return ImageFont.truetype(f, px)
        except OSError:
            pass
    return ImageFont.load_default()


def render(img, cands, scale, font_px):
    """Numaralı kutuları çizer. img zaten gönderilecek çözünürlükte; adaylar asıl piksel * scale."""
    im = img.convert("RGB").copy()
    dr = ImageDraw.Draw(im)
    f = _font(font_px)
    placed = []
    W, H = im.size
    boxes = [tuple(v * scale for v in c[:4]) for c in cands]
    for i, (x0, y0, x1, y1) in enumerate(boxes):
        col = PALETTE[i % len(PALETTE)]
        dr.rectangle((x0 - 2, y0 - 2, x1 + 2, y1 + 2), outline=col, width=2)
    for i, (x0, y0, x1, y1) in enumerate(boxes):
        col = PALETTE[i % len(PALETTE)]
        s = str(i + 1)
        tw = dr.textlength(s, font=f) + 4
        th = font_px + 2
        opts = [(x1 + 3, (y0 + y1 - th) / 2), (x0 - tw - 3, (y0 + y1 - th) / 2), (x0 - 2, y0 - th - 3),
                (x0 - 2, y1 + 3), (x1 - tw, y0 - th - 3), (x0, y0)]
        best = None
        for n_opt, (ox, oy) in enumerate(opts):
            r = (ox, oy, ox + tw, oy + th)
            if r[0] < 0 or r[1] < 0 or r[2] > W or r[3] > H:
                continue
            hits = sum(1 for q in placed if not (r[2] <= q[0] or r[0] >= q[2] or r[3] <= q[1] or r[1] >= q[3]))
            # etiketin başka adayları örten oranı (simgenin üstündeki etiket onu gizler)
            cover = sum(max(0, min(r[2], q[2]) - max(r[0], q[0])) * max(0, min(r[3], q[3]) - max(r[1], q[1]))
                        for j, q in enumerate(boxes) if j != i) / (tw * th)
            score = hits * 10 + cover + (0.8 if n_opt == len(opts) - 1 else 0)  # son seçenek = kendi kutusunun üstü
            if best is None or score < best[0]:
                best = (score, r)
            if score == 0:
                break
        r = best[1] if best else (max(0, x0), max(0, y0), max(0, x0) + tw, max(0, y0) + th)
        placed.append(r)
        dr.rectangle(r, fill=col)
        dr.text((r[0] + 2, r[1]), s, font=f, fill=(255, 255, 255))
    return im


# --- model ------------------------------------------------------------------------------------------------------
def _vision(im, question, max_tokens=80):
    """im=None: sadece metin isteği."""
    content = [{"type": "text", "text": question}]
    if im is not None:
        buf = io.BytesIO()
        im.convert("RGB").save(buf, "JPEG", quality=90)
        url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
        content.insert(0, {"type": "image_url", "image_url": {"url": url}})
    # Yuva 1: FRIDAY'in sohbeti yuva 0'da, onun önbelleğine dokunma (friday.SIDE_SLOT)
    body = {"messages": [{"role": "user", "content": content}], "max_tokens": max_tokens, "temperature": 0, "id_slot": 1}
    req = urllib.request.Request(LLAMA_URL + "/v1/chat/completions", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=240) as r:
        return json.load(r)["choices"][0]["message"]["content"].strip()


def _ask(target, n, zoomed=False):
    if zoomed:
        return (f'Bu, ekranın 2 kat büyütülmüş bir parçası. Tıklanabilir öğelerin etrafına renkli kutular çizildi, '
                f'her kutunun yanında 1-{n} arası bir numara var. Tıklanacak hedef: "{target}".\n'
                'Önce hedefe en çok benzeyen kutudaki öğenin gerçekte ne olduğunu birkaç kelimeyle yaz (şekline ve '
                'yazısına bak; simgeler temaya göre farklı renkte olabilir). Sonra karar ver: o öğe gerçekten hedefse '
                'numarasını, değilse ya da emin değilsen null yaz. Bir yazıda hedefin adının geçmesi o yazıyı hedef '
                'yapmaz.\n'
                'Sadece JSON yaz: {"gordugum": "<kısa tanım>", "n": <numara ya da null>}')
    return (f'Görüntüdeki tıklanabilir öğelerin etrafına renkli kutular çizildi ve her kutunun yanına '
            f'1-{n} arası bir numara yazıldı. Tıklanacak hedef: "{target}".\n'
            'Hedefin KENDİSİNİ (simge, düğme, kutu, bağlantı) çevreleyen kutunun numarasını seç. Bir yazıda '
            'hedefin adının geçmesi (ör. terminal, sohbet ya da belge metni) o yazıyı hedef yapmaz. Simgeler '
            'temaya göre farklı renkte olabilir; şekline bak. Hedef hiçbir kutuda yoksa null yaz.\n'
            'Sadece JSON yaz: {"n": <numara>} ya da {"n": null}')


DESCRIBE = ('Bu küçük görüntü bir ekran görüntüsünden kesildi. Ortadaki öğe ne? Simgeyse hangi uygulamanın ya da '
            'markanın logosu olduğunu veya neyi gösterdiğini (şeklini), yazıysa ne yazdığını en fazla 10 kelimeyle '
            'Türkçe yaz.')


def _judge(target, desc):
    q = (f'Bir ekranda tıklanacak hedef: "{target}".\n'
         f'Ekrandaki bir aday öğeye bakan biri onu şöyle tarif etti: "{desc}".\n'
         'Önce hedefin ne olduğunu (marka/uygulama adı, yazısı ya da şekli) ve adayın ne olduğunu birkaç kelimeyle '
         'yaz, sonra ikisi aynı şey mi karar ver. Bir giriş kutusunun ipucu yazısı ya da bir düğmenin/bağlantının '
         'yazısı o kutu/düğme sayılır; renk farkı önemsizdir; tarif çevrilmiş olabilir. Aday başka bir marka, '
         'uygulama, simge ya da işlevse hayır.\n'
         'Sadece JSON yaz: {"hedef": "...", "aday": "...", "ayni": "evet" ya da "hayır"}')
    out = _vision(None, q, max_tokens=80)
    m = re.search(r'"ayni"\s*:\s*"([^"]*)"', out)
    verdict = m.group(1) if m else out
    return not re.search(r"hay[ıi]r|\bno\b", verdict, re.I), out


def _verify(img, box, target, p):
    """Seçilen öğenin kör kontrolü. (uygun mu, tarif, yargıcın cevabı) döner."""
    x0, y0, x1, y1 = box
    m = 14
    w, h = max(x1 - x0, 28) + 2 * m, max(y1 - y0, 28) + 2 * m
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    a = (int(max(cx - w / 2, 0)), int(max(cy - h / 2, 0)), int(min(cx + w / 2, img.width)), int(min(cy + h / 2, img.height)))
    crop = img.crop(a)
    z = min(4.0, p["verify_side"] / max(crop.size))
    crop = crop.resize((max(1, round(crop.width * z)), max(1, round(crop.height * z))), Image.LANCZOS)
    desc = _vision(crop, DESCRIBE, max_tokens=40)
    ok, raw = _judge(target, desc)
    return ok, desc, raw


def _parse(out, n):
    m = re.search(r'"n"\s*:\s*(null|\d+)', out)
    if m:
        v = m.group(1)
    else:
        if re.search(r"null|none|yok", out, re.I):
            return None
        m = re.search(r"\d+", out)
        if not m:
            return "?"
        v = m.group(0)
    if v == "null":
        return None
    k = int(v)
    return k - 1 if 1 <= k <= n else "?"


def _icon_mode(target, p):
    return bool(p.get("icon_words")) and re.search(p["icon_words"], target, re.I) is not None


def _som_pass(img, target, p):
    """Bütün görüntüde işaretleme sorusu. (sıra ya da None/'?', adaylar, cevap) döner."""
    cands = detect(img, p)
    if _icon_mode(target, p):
        cands = [c for c in cands if c[4] == "icon"]
    if len(cands) > p["max_marks"]:
        cands = sorted(cands, key=lambda c: c[4] != "icon")[:p["max_marks"]]
        cands = sorted(cands, key=lambda b: (b[1] // 8, b[0]))
    if not cands:
        return None, cands, ""
    s = min(1.0, p["send_max"] / max(img.size))
    small = img.resize((round(img.width * s), round(img.height * s)), Image.LANCZOS) if s != 1 else img
    raw = _vision(render(small, cands, s, p["font_px"]), _ask(target, len(cands)))
    return _parse(raw, len(cands)), cands, raw


def locate_trace(image, target, window_rect=None, p=None):
    """(nokta ya da None, iz) — iz, hata ayıklama için her adımın cevabını tutar."""
    p = dict(P, **(p or {}))
    off = (0, 0)
    img = image.convert("RGB")
    if window_rect:
        a = (max(window_rect[0], 0), max(window_rect[1], 0),
             min(window_rect[2], img.width), min(window_rect[3], img.height))
        if a[2] > a[0] and a[3] > a[1]:
            img, off = img.crop(a), (a[0], a[1])
    tr = {"target": target, "icon_mode": _icon_mode(target, p)}
    k, cands, raw = _som_pass(img, target, p)
    tr.update(n1=len(cands), raw1=raw, pick1=k if isinstance(k, int) else str(k))
    if not isinstance(k, int):
        tr["point"] = None
        return None, tr
    c = cands[k]
    tr["box1"] = list(c[:4])
    pt = ((c[0] + c[2]) / 2, (c[1] + c[3]) / 2)
    final_box = c[:4]
    if p["zoom"]:
        zw, zh = p["zoom_box"]
        left = int(min(max(pt[0] - zw / 2, 0), max(img.width - zw, 0)))
        top = int(min(max(pt[1] - zh / 2, 0), max(img.height - zh, 0)))
        crop = img.crop((left, top, min(left + zw, img.width), min(top + zh, img.height)))
        z = p["zoom_scale"]
        big = crop.resize((round(crop.width * z), round(crop.height * z)), Image.LANCZOS)
        # adaylar asıl çözünürlükteki kesitte bulunur, büyütülmüş olana çizilir
        cands2 = detect(crop, p, band_w=img.width)
        if _icon_mode(target, p):
            cands2 = [c for c in cands2 if c[4] == "icon"]
        kx, ky = pt[0] - left, pt[1] - top
        if len(cands2) > 40:
            cands2 = sorted(cands2, key=lambda c: ((c[0] + c[2]) / 2 - kx) ** 2 + ((c[1] + c[3]) / 2 - ky) ** 2)[:40]
            cands2 = sorted(cands2, key=lambda b: (b[1] // 8, b[0]))
        if cands2:
            raw2 = _vision(render(big, cands2, z, round(p["font_px"] * 1.2)), _ask(target, len(cands2), zoomed=True))
            k2 = _parse(raw2, len(cands2))
            tr.update(n2=len(cands2), raw2=raw2, pick2=k2 if isinstance(k2, int) else str(k2), crop=[left, top])
            if k2 is None:          # yakından bakınca burada değil: tıklama
                tr["point"] = None
                return None, tr
            if isinstance(k2, int):
                c2 = cands2[k2]
                pt = (left + (c2[0] + c2[2]) / 2, top + (c2[1] + c2[3]) / 2)
                tr["box2"] = [c2[0] + left, c2[1] + top, c2[2] + left, c2[3] + top]
                final_box = tuple(tr["box2"])
    if p["verify"]:
        ok, desc, jraw = _verify(img, final_box, target, p)
        tr.update(verify_desc=desc, verify_judge=jraw, verified=ok)
        if not ok:
            tr["point"] = None
            return None, tr
    pt = (pt[0] + off[0], pt[1] + off[1])
    tr["point"] = [round(pt[0], 1), round(pt[1], 1)]
    return pt, tr


def locate(image, target, window_rect=None):
    """Görüntü pikselinde (x, y) ya da hedef görüntüde yoksa None."""
    return locate_trace(image, target, window_rect)[0]
