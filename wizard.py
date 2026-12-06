"""FRIDAY Görsel Kurulum Sihirbazı ve HuggingFace Model İndirme Yöneticisi.

%100 Python standart kütüphanesiyle çalışır — temiz Windows kurulumunda `pip install` öncesinde
açılabilir. Donanımı algılar, 3 doğrulanmış GGUF modelinden uygun olanı önerir, HuggingFace
üzerinden kaldığı yerden devam edebilen (HTTP Range) indirme yapar ve temel ayarları kaydeder.

Kullanım:
  python wizard.py
  python wizard.py --port 8790 --no-browser
"""
import argparse
import ctypes
import http.server
import json
import os
import re
import secrets
import select
import shutil
import socketserver
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

import doctor

BASE = Path(__file__).resolve().parent
LLAMA_RELEASES_URL = "https://github.com/ggml-org/llama.cpp/releases"
ALLOWED_HF_HOSTS = frozenset({"huggingface.co", "hf.co"})
LOCAL_TEST_HOSTS = frozenset({"127.0.0.1", "localhost"})
ALLOW_LOCAL_TEST_HOSTS = False  # Yalnızca birim testlerde yerel mock sunucu için açılır
_NOWIN = 0x08000000 if os.name == "nt" else 0
_SAFE_FILE_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_HF_REPO_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")

MODEL_CATALOG = [
    {
        "id": "qwen3-8b",
        "title": "Hafif · Hızlı Başlangıç",
        "name": "Qwen3-8B Q4_K_M",
        "repo": "unsloth/Qwen3-8B-GGUF",
        "filename": "Qwen3-8B-Q4_K_M.gguf",
        "size_gb": 5.03,
        "size_bytes": 5027784800,
        "min_ram_gb": 8,
        "rec_vram_gb": 6,
        "perf_mode": "hafif",
        "url": "https://huggingface.co/unsloth/Qwen3-8B-GGUF/resolve/main/Qwen3-8B-Q4_K_M.gguf",
        "repo_url": "https://huggingface.co/unsloth/Qwen3-8B-GGUF",
        "badge": "Hızlı & Hafif",
        "desc": "8 GB RAM veya düşük VRAM bilgisayarlar için en hızlı Türkçe model; Hızlı Low katmanı için de idealdir.",
    },
    {
        "id": "qwen36-35b-q2",
        "title": "Dengeli · 16 GB RAM (Önerilen)",
        "name": "Qwen3.6-35B-A3B UD-Q2_K_XL",
        "repo": "unsloth/Qwen3.6-35B-A3B-GGUF",
        "filename": "Qwen3.6-35B-A3B-UD-Q2_K_XL.gguf",
        "size_gb": 12.29,
        "size_bytes": 12290628576,
        "min_ram_gb": 16,
        "rec_vram_gb": 8,
        "perf_mode": "hafif",
        "url": "https://huggingface.co/unsloth/Qwen3.6-35B-A3B-GGUF/resolve/main/Qwen3.6-35B-A3B-UD-Q2_K_XL.gguf",
        "repo_url": "https://huggingface.co/unsloth/Qwen3.6-35B-A3B-GGUF",
        "badge": "Önerilen · MoE",
        "desc": "35B toplam / 3B aktif parametre (MoE). 16 GB RAM'de hızlı ve yüksek kaliteli araç/kod/kurumsal otomasyon.",
    },
    {
        "id": "qwen36-35b-iq3",
        "title": "Zirve · Yüksek Kalite",
        "name": "Qwen3.6-35B-A3B UD-IQ3_XXS",
        "repo": "unsloth/Qwen3.6-35B-A3B-GGUF",
        "filename": "Qwen3.6-35B-A3B-UD-IQ3_XXS.gguf",
        "size_gb": 13.21,
        "size_bytes": 13211155424,
        "min_ram_gb": 16,
        "rec_vram_gb": 8,
        "perf_mode": "dengeli",
        "url": "https://huggingface.co/unsloth/Qwen3.6-35B-A3B-GGUF/resolve/main/Qwen3.6-35B-A3B-UD-IQ3_XXS.gguf",
        "repo_url": "https://huggingface.co/unsloth/Qwen3.6-35B-A3B-GGUF",
        "badge": "Yüksek Kalite · MoE",
        "desc": "Daha yüksek hassasiyetli 35B MoE nicelemesi. Derin muhakeme, uzun kodlama ve karmaşık belge analizi için.",
    },
]

ADDON_CATALOG = [
    {
        "id": "vision-mmproj",
        "title": "Ekran & Kamera Görme Modülü",
        "desc": "Qwen3.6-35B-A3B modelleri için ekran görüntüsü ve kamera analizi (look_at_screen / look_at_camera) çoklu-kipli projeksiyonu.",
        "dest_dir": "models",
        "size_gb": 0.90,
        "alt_filenames": ["mmproj-F16.gguf", "mmproj-Q8_0.gguf"],
        "files": [
            {
                "filename": "mmproj-F16.gguf",
                "url": "https://huggingface.co/unsloth/Qwen3.6-35B-A3B-GGUF/resolve/main/mmproj-F16.gguf",
                "size_bytes": 899283680,
            }
        ],
    },
    {
        "id": "voice-tr-dfki",
        "title": "Türkçe Seslendirme (Piper TTS)",
        "desc": "Doğal Türkçe sesli yanıtlar (tr_TR-dfki-medium) için yerel ONNX ses paketi.",
        "dest_dir": "voices",
        "size_gb": 0.06,
        "alt_filenames": [],
        "files": [
            {
                "filename": "tr_TR-dfki-medium.onnx",
                "url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/tr/tr_TR/dfki/medium/tr_TR-dfki-medium.onnx",
                "size_bytes": 63201294,
            },
            {
                "filename": "tr_TR-dfki-medium.onnx.json",
                "url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/tr/tr_TR/dfki/medium/tr_TR-dfki-medium.onnx.json",
                "size_bytes": 4960,
            },
        ],
    },
]


def safe_filename(name: str, require_gguf: bool = False) -> str:
    fn = str(name or "").strip()
    if not fn or ".." in fn or "/" in fn or "\\" in fn or ":" in fn:
        raise ValueError(f"Geçersiz dosya adı: {name}")
    if not _SAFE_FILE_RE.match(fn):
        raise ValueError(f"Dosya adında izin verilmeyen karakter: {name}")
    if require_gguf and not fn.lower().endswith(".gguf"):
        raise ValueError("Özel model dosyası '.gguf' uzantılı olmalıdır.")
    return fn


def validate_hf_url(url: str, allow_local: bool | None = None) -> str:
    raw = str(url or "").strip()
    if not raw:
        raise ValueError("İndirme URL'si boş olamaz.")
    p = urllib.parse.urlparse(raw)
    if p.username or p.password:
        raise ValueError("URL içinde kullanıcı adı veya parola bulunamaz.")
    host = (p.hostname or "").lower()
    use_local = ALLOW_LOCAL_TEST_HOSTS if allow_local is None else bool(allow_local)
    if host in ALLOWED_HF_HOSTS:
        if p.scheme.lower() != "https":
            raise ValueError("HuggingFace bağlantısı HTTPS olmalıdır.")
        if host == "hf.co":
            p = p._replace(netloc="huggingface.co")
        if not p.path or p.path == "/":
            raise ValueError("HuggingFace dosya yolu eksik.")
        return urllib.parse.urlunparse(p)
    if use_local and host in LOCAL_TEST_HOSTS and p.scheme.lower() in ("http", "https"):
        return raw
    raise ValueError("Yalnızca 'https://huggingface.co/...' veya 'https://hf.co/...' bağlantıları desteklenir.")


def build_hf_resolve_url(repo_or_url: str, filename: str = "", require_gguf: bool = False,
                         allow_local: bool | None = None) -> tuple[str, str]:
    raw = str(repo_or_url or "").strip()
    if not raw:
        raise ValueError("HuggingFace depo adı (ör. unsloth/Qwen3-8B-GGUF) veya URL girin.")
    if "://" in raw:
        norm = re.sub(r"/blob/([^/]+)/", r"/resolve/\1/", raw, count=1)
        clean_url = validate_hf_url(norm, allow_local=allow_local)
        path_name = urllib.parse.unquote(urllib.parse.urlparse(clean_url).path.rsplit("/", 1)[-1])
        fn = safe_filename(filename or path_name, require_gguf=require_gguf)
        return clean_url, fn

    repo = raw.strip("/")
    if not _HF_REPO_RE.match(repo):
        raise ValueError("Depo biçimi 'kullanici/depo-adi' şeklinde olmalıdır.")
    fn = safe_filename(filename, require_gguf=require_gguf)
    url = f"https://huggingface.co/{repo}/resolve/main/{urllib.parse.quote(fn)}"
    return url, fn


def _windows_ram_gb() -> float | None:
    if os.name != "nt":
        return None
    try:
        class _MEMSTAT(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]
        st = _MEMSTAT()
        st.dwLength = ctypes.sizeof(_MEMSTAT)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return round(st.ullTotalPhys / (1024 ** 3), 1)
    except Exception:
        return None
    return None


def _nvidia_gpu_info() -> tuple[str | None, float | None]:
    if not shutil.which("nvidia-smi"):
        return None, None
    try:
        res = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=3,
            creationflags=_NOWIN,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return None, None
        first = res.stdout.strip().splitlines()[0]
        parts = [p.strip() for p in first.split(",")]
        name = parts[0] if parts else None
        vram_mb = float(parts[1]) if len(parts) > 1 and parts[1].replace(".", "", 1).isdigit() else None
        vram_gb = round(vram_mb / 1024.0, 1) if vram_mb is not None else None
        return name, vram_gb
    except Exception:
        return None, None


def detect_hardware(base: Path | None = None) -> dict:
    root = Path(base) if base else BASE
    ram_gb = _windows_ram_gb()
    if ram_gb is None:
        ram_gb = 16.0
    try:
        disk = shutil.disk_usage(str(root))
        free_disk_gb = round(disk.free / (1024 ** 3), 1)
        total_disk_gb = round(disk.total / (1024 ** 3), 1)
    except Exception:
        free_disk_gb, total_disk_gb = 0.0, 0.0
    gpu_name, vram_gb = _nvidia_gpu_info()
    return {
        "ram_gb": ram_gb,
        "free_disk_gb": free_disk_gb,
        "total_disk_gb": total_disk_gb,
        "cpu_cores": os.cpu_count() or 4,
        "gpu_name": gpu_name,
        "vram_gb": vram_gb,
        "os": os.name,
    }


def recommend_model_id(hw: dict) -> str:
    ram = float(hw.get("ram_gb") or 0)
    if ram >= 24:
        return "qwen36-35b-iq3"
    if ram >= 15:
        return "qwen36-35b-q2"
    return "qwen3-8b"


class _StripAuthRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Redirect sonrası HuggingFace dışındaki CDN hostlarına Authorization başlığı sızdırmaz."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None:
            new_host = (urllib.parse.urlparse(newurl).hostname or "").lower()
            if new_host not in ALLOWED_HF_HOSTS and "Authorization" in new_req.headers:
                new_req.remove_header("Authorization")
        return new_req


_OPENER = urllib.request.build_opener(_StripAuthRedirectHandler())


class DownloadManager:
    """Devam ettirilebilir (HTTP Range) tek seferde bir arka plan indirme kuyruğu."""

    def __init__(self, base: Path, min_free_margin: int = 512 * 1024 * 1024):
        self.base = Path(base)
        self.min_free_margin = int(min_free_margin)
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._thread = None
        self._job = {
            "id": "",
            "status": "idle",
            "title": "",
            "filename": "",
            "downloaded": 0,
            "total": 0,
            "percent": 0.0,
            "speed_bps": 0,
            "eta_sec": None,
            "error": "",
            "url": "",
        }

    def status(self) -> dict:
        with self._lock:
            return dict(self._job)

    def cancel(self, job_id: str = "") -> bool:
        with self._lock:
            if self._job["status"] != "downloading":
                return False
            if job_id and self._job["id"] != job_id:
                return False
            self._cancel.set()
            return True

    def start_files(self, job_id: str, title: str, file_specs: list[dict],
                    hf_token: str = "", allow_local: bool | None = None) -> dict:
        if not file_specs:
            raise ValueError("İndirilecek dosya listesi boş.")
        clean_specs = []
        total_expected = 0
        for sp in file_specs:
            url = validate_hf_url(sp["url"], allow_local=allow_local)
            dest = Path(sp["dest"])
            size_hint = int(sp.get("size_bytes") or 0)
            total_expected += max(0, size_hint)
            clean_specs.append({"url": url, "dest": dest, "size_bytes": size_hint})

        # Başlamadan önce boş disk kontrolü
        target_dir = clean_specs[0]["dest"].parent
        target_dir.mkdir(parents=True, exist_ok=True)
        existing_bytes = sum(
            (sp["dest"].with_name(sp["dest"].name + ".part")).stat().st_size
            for sp in clean_specs
            if sp["dest"].with_name(sp["dest"].name + ".part").is_file()
        )
        needed = max(0, total_expected - existing_bytes)
        free_bytes = shutil.disk_usage(str(target_dir)).free
        if needed > 0 and needed > max(0, free_bytes - self.min_free_margin):
            raise RuntimeError(
                f"Yetersiz disk alanı: gereken ~{needed / (1024**3):.2f} GB, "
                f"boş alan {free_bytes / (1024**3):.2f} GB."
            )

        with self._lock:
            if self._job["status"] == "downloading":
                raise RuntimeError("Zaten devam eden bir indirme var; önce tamamlanmasını bekleyin veya iptal edin.")
            self._cancel.clear()
            jid = f"{job_id}_{int(time.time())}"
            self._job = {
                "id": jid,
                "status": "downloading",
                "title": str(title),
                "filename": clean_specs[0]["dest"].name,
                "downloaded": 0,
                "total": total_expected,
                "percent": 0.0,
                "speed_bps": 0,
                "eta_sec": None,
                "error": "",
                "url": clean_specs[0]["url"],
            }
            self._thread = threading.Thread(
                target=self._worker,
                args=(jid, clean_specs, str(hf_token or "").strip()),
                daemon=True,
                name="friday-hf-dl",
            )
            self._thread.start()
            return dict(self._job)

    def _update(self, **kw):
        with self._lock:
            self._job.update(kw)

    def _worker(self, jid: str, specs: list[dict], token: str):
        completed_prefix = 0
        try:
            total_hint = sum(max(0, int(s["size_bytes"] or 0)) for s in specs)
            t0 = time.monotonic()
            for idx, sp in enumerate(specs):
                if self._cancel.is_set():
                    self._update(status="cancelled", error="Kullanıcı tarafından iptal edildi.", speed_bps=0, eta_sec=None)
                    return
                dest: Path = sp["dest"]
                dest.parent.mkdir(parents=True, exist_ok=True)
                part = dest.with_name(dest.name + ".part")
                existing = part.stat().st_size if part.is_file() else 0
                url = sp["url"]
                self._update(filename=dest.name, url=url)

                headers = {"User-Agent": "FRIDAY-Wizard/1.0"}
                if token:
                    headers["Authorization"] = f"Bearer {token}"
                if existing > 0:
                    headers["Range"] = f"bytes={existing}-"

                req = urllib.request.Request(url, headers=headers)
                try:
                    resp = _OPENER.open(req, timeout=30)
                except urllib.error.HTTPError as he:
                    if he.code == 416 and existing > 0:
                        expected = int(sp.get("size_bytes") or 0)
                        cr_hdr = (he.headers.get("Content-Range") or "") if he.headers else ""
                        cr_match = re.match(r"^bytes\s+\*/(\d+)$", str(cr_hdr).strip(), re.I)
                        cr_total = int(cr_match.group(1)) if cr_match else None
                        if expected > 0 and existing == expected and (cr_total is None or cr_total == existing):
                            os.replace(part, dest)
                            completed_prefix += existing
                            continue
                        part.unlink(missing_ok=True)
                        raise RuntimeError(
                            f"HTTP 416: Kısmi dosya boyutu uyuşmuyor (mevcut={existing}, beklenen={expected or (cr_total or '?')}); bozuk .part temizlendi."
                        ) from he
                    raise RuntimeError(f"HTTP {he.code}: {he.reason}") from he

                with resp:
                    status_code = getattr(resp, "status", 200)
                    cl_hdr = resp.headers.get("Content-Length")
                    rem_len = int(cl_hdr) if cl_hdr and cl_hdr.isdigit() else 0

                    if status_code == 206 and existing > 0:
                        file_total = existing + rem_len if rem_len else max(existing, int(sp["size_bytes"] or 0))
                        mode = "ab"
                        written_file = existing
                    else:
                        file_total = rem_len or int(sp["size_bytes"] or 0)
                        mode = "wb"
                        written_file = 0

                    # Gerçek sunucu Content-Length ile disk alanı son kez doğrula
                    need_now = max(0, file_total - written_file)
                    free_now = shutil.disk_usage(str(dest.parent)).free
                    if need_now > 0 and need_now > max(0, free_now - self.min_free_margin):
                        raise RuntimeError(
                            f"Yetersiz disk alanı: kalan {need_now / (1024**3):.2f} GB, "
                            f"boş {free_now / (1024**3):.2f} GB."
                        )

                    overall_total = total_hint if len(specs) > 1 and total_hint >= completed_prefix + file_total else (completed_prefix + file_total)
                    if overall_total > 0:
                        self._update(total=overall_total)

                    bytes_since_t0 = 0
                    last_tick = time.monotonic()
                    with open(part, mode) as fh:
                        while True:
                            if self._cancel.is_set():
                                self._update(status="cancelled", error="Kullanıcı tarafından iptal edildi.", speed_bps=0, eta_sec=None)
                                return
                            chunk = resp.read(1024 * 1024)
                            if not chunk:
                                break
                            fh.write(chunk)
                            written_file += len(chunk)
                            bytes_since_t0 += len(chunk)
                            now = time.monotonic()
                            if now - last_tick >= 0.2 or (file_total and written_file >= file_total):
                                elapsed = max(0.05, now - t0)
                                speed = int(bytes_since_t0 / elapsed)
                                dl_now = completed_prefix + written_file
                                tot_now = max(overall_total, dl_now) if overall_total else dl_now
                                pct = round((dl_now * 100.0 / tot_now), 1) if tot_now > 0 else 0.0
                                eta = int((tot_now - dl_now) / speed) if speed > 0 and tot_now >= dl_now else None
                                self._update(
                                    downloaded=dl_now,
                                    total=tot_now,
                                    percent=min(100.0, pct),
                                    speed_bps=speed,
                                    eta_sec=eta,
                                )
                                last_tick = now
                os.replace(part, dest)
                completed_prefix += written_file

            self._update(
                status="done",
                downloaded=completed_prefix,
                total=max(completed_prefix, self.status().get("total") or 0),
                percent=100.0,
                speed_bps=0,
                eta_sec=0,
                error="",
            )
        except Exception as e:
            self._update(status="error", error=str(e)[:280], speed_bps=0, eta_sec=None)


class WizardState:
    def __init__(self, base: Path | None = None, min_free_margin: int = 512 * 1024 * 1024,
                 allow_local: bool | None = None, enable_launch: bool = True):
        self.base = Path(base) if base else BASE
        self.allow_local = allow_local
        self.enable_launch = enable_launch
        self.downloader = DownloadManager(self.base, min_free_margin=min_free_margin)
        self._pip_lock = threading.Lock()
        self._pip_job = {"status": "idle", "returncode": None, "log": []}

    def _read_prefs(self) -> dict:
        pf = self.base / "perf_mode.json"
        try:
            data = json.loads(pf.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _write_prefs(self, updates: dict) -> dict:
        pf = self.base / "perf_mode.json"
        data = self._read_prefs()
        data.update(updates)
        pf.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return data

    def _scan_models(self, active_gguf: str) -> list[dict]:
        mdir = self.base / "models"
        seen = set()
        out = []
        for item in MODEL_CATALOG:
            p = mdir / item["filename"]
            installed = p.is_file() and p.stat().st_size > 1024 * 1024
            seen.add(item["filename"])
            out.append({
                **item,
                "installed": installed,
                "size_actual_gb": round(p.stat().st_size / 1e9, 2) if p.is_file() else 0.0,
                "active": (active_gguf == item["filename"]),
                "custom": False,
            })
        if mdir.is_dir():
            for p in sorted(mdir.glob("*.gguf")):
                if p.name in seen or p.name.lower().startswith("mmproj"):
                    continue
                out.append({
                    "id": f"custom-{p.name}",
                    "title": "Özel / Yerel Model",
                    "name": p.stem,
                    "repo": "",
                    "filename": p.name,
                    "size_gb": round(p.stat().st_size / 1e9, 2),
                    "size_bytes": p.stat().st_size,
                    "min_ram_gb": 8,
                    "rec_vram_gb": 6,
                    "perf_mode": "dengeli",
                    "url": "",
                    "repo_url": "",
                    "badge": "Yerel",
                    "desc": "models/ klasöründe bulunan ek GGUF modeli.",
                    "installed": True,
                    "size_actual_gb": round(p.stat().st_size / 1e9, 2),
                    "active": (active_gguf == p.name),
                    "custom": True,
                })
        return out

    def _scan_addons(self) -> list[dict]:
        out = []
        for ad in ADDON_CATALOG:
            ddir = self.base / ad["dest_dir"]
            if ad["alt_filenames"]:
                installed = any((ddir / fn).is_file() and (ddir / fn).stat().st_size > 1024 for fn in ad["alt_filenames"])
            else:
                installed = all((ddir / f["filename"]).is_file() and (ddir / f["filename"]).stat().st_size > 512 for f in ad["files"])
            out.append({**ad, "installed": installed})
        return out

    def snapshot(self) -> dict:
        hw = detect_hardware(self.base)
        prefs = self._read_prefs()
        active_gguf = str(prefs.get("gguf") or "").strip()
        if not active_gguf:
            # İlk kurulumda kurulu ilk katalog modelini önizle
            for cand in ("Qwen3.6-35B-A3B-Uncensored-IQ3_M.gguf", "Qwen3.6-35B-A3B-UD-IQ3_XXS.gguf",
                         "Qwen3.6-35B-A3B-UD-Q2_K_XL.gguf", "Qwen3-8B-Q4_K_M.gguf"):
                if (self.base / "models" / cand).is_file():
                    active_gguf = cand
                    break
            if not active_gguf and (self.base / "models").is_dir():
                for p in sorted((self.base / "models").glob("*.gguf")):
                    if not p.name.lower().startswith("mmproj") and p.is_file():
                        active_gguf = p.name
                        break
        doc = doctor.run_checks(self.base)
        with self._pip_lock:
            pip_state = {"status": self._pip_job["status"], "returncode": self._pip_job["returncode"],
                         "log": list(self._pip_job["log"])}
        return {
            "hardware": hw,
            "recommended_id": recommend_model_id(hw),
            "doctor": doc,
            "models": self._scan_models(active_gguf),
            "addons": self._scan_addons(),
            "prefs": {
                "mode": prefs.get("mode", "dengeli"),
                "effort": prefs.get("effort", "medium"),
                "gguf": active_gguf,
            },
            "download": self.downloader.status(),
            "pip_job": pip_state,
            "call_setup": self.call_setup_status(),
            "mcp_active": (self.base / "mcp_servers.json").is_file(),
            "llama_release_url": LLAMA_RELEASES_URL,
        }

    def start_download(self, body: dict) -> dict:
        token = str(body.get("hf_token") or "").strip()
        item_id = str(body.get("item_id") or "").strip()
        addon_id = str(body.get("addon_id") or "").strip()
        if item_id:
            item = next((m for m in MODEL_CATALOG if m["id"] == item_id), None)
            if not item:
                raise ValueError(f"Bilinmeyen model kimliği: {item_id}")
            specs = [{"url": item["url"], "dest": self.base / "models" / item["filename"], "size_bytes": item["size_bytes"]}]
            return self.downloader.start_files(item["id"], item["name"], specs, hf_token=token, allow_local=self.allow_local)

        if addon_id:
            ad = next((a for a in ADDON_CATALOG if a["id"] == addon_id), None)
            if not ad:
                raise ValueError(f"Bilinmeyen eklenti kimliği: {addon_id}")
            specs = [
                {"url": f["url"], "dest": self.base / ad["dest_dir"] / f["filename"], "size_bytes": f["size_bytes"]}
                for f in ad["files"]
            ]
            return self.downloader.start_files(ad["id"], ad["title"], specs, hf_token=token, allow_local=self.allow_local)

        repo_or_url = str(body.get("custom_repo_or_url") or "").strip()
        custom_fn = str(body.get("custom_filename") or "").strip()
        url, fn = build_hf_resolve_url(repo_or_url, custom_fn, require_gguf=True, allow_local=self.allow_local)
        specs = [{"url": url, "dest": self.base / "models" / fn, "size_bytes": 0}]
        return self.downloader.start_files("custom", fn, specs, hf_token=token, allow_local=self.allow_local)

    def start_pip_install(self) -> dict:
        with self._pip_lock:
            if self._pip_job["status"] == "running":
                return dict(self._pip_job)
            self._pip_job = {"status": "running", "returncode": None, "log": ["pip install başlatılıyor..."]}

        def _run():
            req = self.base / "requirements.txt"
            if not req.is_file():
                with self._pip_lock:
                    self._pip_job = {"status": "error", "returncode": 1, "log": ["requirements.txt bulunamadı."]}
                return
            try:
                proc = subprocess.Popen(
                    [sys.executable, "-m", "pip", "install", "-r", str(req)],
                    cwd=str(self.base),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=_NOWIN,
                )
                assert proc.stdout is not None
                for raw in proc.stdout:
                    line = raw.rstrip()
                    if line:
                        with self._pip_lock:
                            self._pip_job["log"] = (self._pip_job["log"] + [line])[-60:]
                rc = proc.wait()
                with self._pip_lock:
                    self._pip_job["returncode"] = rc
                    self._pip_job["status"] = "done" if rc == 0 else "error"
            except Exception as e:
                with self._pip_lock:
                    self._pip_job["status"] = "error"
                    self._pip_job["returncode"] = 1
                    self._pip_job["log"] = (self._pip_job["log"] + [f"Hata: {e}"])[-60:]

        threading.Thread(target=_run, daemon=True, name="friday-wiz-pip").start()
        with self._pip_lock:
            return dict(self._pip_job)

    def configure(self, body: dict) -> dict:
        updates = {}
        mode = str(body.get("perf_mode") or "").strip().lower()
        if mode in ("hafif", "dengeli", "zirve"):
            updates["mode"] = mode
        elif mode:
            raise ValueError(f"Geçersiz performans modu: {mode}")

        effort = str(body.get("effort") or "").strip().lower()
        if effort in ("low", "medium", "high", "xhigh", "ultra"):
            updates["effort"] = effort
        elif effort:
            raise ValueError(f"Geçersiz efor seviyesi: {effort}")

        gguf = str(body.get("active_gguf") or "").strip()
        if gguf:
            updates["gguf"] = safe_filename(gguf, require_gguf=True)

        if "owner_name" in body:  # arayanlara söylenecek ad/hitap (ör. "Ayşe Hanım"); boş = genel ifade
            updates["owner_name"] = " ".join(str(body.get("owner_name") or "").split())[:60]

        prefs = self._write_prefs(updates) if updates else self._read_prefs()

        mcp_copied = False
        ex = self.base / "mcp_servers.example.json"
        tgt = self.base / "mcp_servers.json"
        if body.get("enable_demo_mcp"):
            if ex.is_file() and not tgt.is_file():
                shutil.copyfile(ex, tgt)
                mcp_copied = True
        elif body.get("enable_demo_mcp") is False and tgt.is_file():
            try:
                cfg = json.loads(tgt.read_text(encoding="utf-8"))
                servers = cfg.get("servers") if isinstance(cfg, dict) else None
                if isinstance(servers, dict) and "erp_demo" in servers:
                    servers.pop("erp_demo", None)
                    if servers:
                        tgt.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
                    else:
                        tgt.unlink(missing_ok=True)
            except Exception:
                pass

        shortcut_path = ""
        if body.get("create_shortcut") and os.name == "nt":
            bat = self.base / "start_friday.bat"
            if bat.is_file():
                bat_ps = str(bat).replace("'", "''")
                base_ps = str(self.base).replace("'", "''")
                ps_code = (
                    "$d=[Environment]::GetFolderPath('Desktop');"
                    "$p=Join-Path $d 'FRIDAY.lnk';"
                    "$w=New-Object -ComObject WScript.Shell;"
                    "$s=$w.CreateShortcut($p);"
                    f"$s.TargetPath='{bat_ps}';"
                    f"$s.WorkingDirectory='{base_ps}';"
                    "$s.Description='FRIDAY Yerel Asistan';"
                    "$s.Save();Write-Output $p"
                )
                r = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", ps_code],
                    capture_output=True, text=True, timeout=10, creationflags=_NOWIN,
                )
                if r.returncode == 0:
                    shortcut_path = r.stdout.strip()

        return {
            "ok": True,
            "prefs": prefs,
            "mcp_copied": mcp_copied,
            "mcp_active": (self.base / "mcp_servers.json").is_file(),
            "shortcut_path": shortcut_path,
        }

    def launch_friday(self) -> dict:
        if not self.enable_launch:
            msg = "Test modunda başlatma devre dışı."
            return {"ok": False, "error": msg, "message": msg}
        bat = self.base / "start_friday.bat"
        if not bat.is_file():
            raise FileNotFoundError("start_friday.bat bulunamadı.")
        subprocess.Popen(["cmd", "/c", str(bat)], cwd=str(self.base), creationflags=_NOWIN)
        return {"ok": True, "message": "FRIDAY başlatılıyor..."}

    @staticmethod
    def call_setup_status() -> dict:
        """WhatsApp aramaları kurulum işinin durumu (callsetup.py; FRIDAY klasöründeki modül)."""
        try:
            import callsetup
            return {"available": True, **callsetup.status()}
        except Exception as e:  # noqa: BLE001 — sihirbaz kütüphaneler kurulmadan da açılır
            return {"available": False, "error": f"{type(e).__name__}: {e}"[:200]}

    def start_call_setup(self) -> dict:
        """WhatsApp aramaları tek tık kurulumu: eksik kütüphane, VB-Cable (tek UAC), WhatsApp Desktop, mikrofon."""
        if not self.enable_launch:
            msg = "Test modunda başlatma devre dışı."
            return {"ok": False, "error": msg, "message": msg}
        import callsetup
        started = callsetup.start()
        return {"ok": True, "message": "Kurulum başladı." if started else "Kurulum zaten sürüyor.",
                "call_setup": self.call_setup_status()}

    def connect_phone(self) -> dict:
        """telefon_bagla.bat'ı ayrı bir konsol penceresinde açar (Tailscale kurulumu/girişi soru sorabilir)."""
        if not self.enable_launch:
            msg = "Test modunda başlatma devre dışı."
            return {"ok": False, "error": msg, "message": msg}
        bat = self.base / "telefon_bagla.bat"
        if not bat.is_file():
            raise FileNotFoundError("telefon_bagla.bat bulunamadı.")
        subprocess.Popen(["cmd", "/c", "start", "FRIDAY Telefonu Bagla", str(bat)], cwd=str(self.base))
        return {"ok": True, "message": "Açılan pencerede adımları izleyin; sonunda QR kod sayfası açılacak."}


def _is_local_host(hdr: str, expected_port: int | None = None) -> bool:
    raw = str(hdr or "").strip().lower()
    if not raw:
        return False
    port_str = ""
    if raw.startswith("["):
        end = raw.find("]")
        if end == -1:
            return False
        host = raw[1:end]
        rest = raw[end + 1:]
        if rest:
            if not rest.startswith(":") or not rest[1:].isdigit():
                return False
            port_str = rest[1:]
    elif raw == "::1":
        host = "::1"
    else:
        host, sep, port_str = raw.partition(":")
        if sep and not port_str.isdigit():
            return False
    if host not in ("127.0.0.1", "localhost", "::1"):
        return False
    if expected_port is not None:
        if not port_str or int(port_str) != expected_port:
            return False
    return True


class WizardServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True

    def __init__(self, server_address, base: Path | None = None, min_free_margin: int = 512 * 1024 * 1024,
                 allow_local: bool | None = None, enable_launch: bool = True):
        self.token = secrets.token_urlsafe(24)
        self.state = WizardState(base=base, min_free_margin=min_free_margin,
                                 allow_local=allow_local, enable_launch=enable_launch)
        super().__init__(server_address, _WizardHandler)

    @property
    def port(self) -> int:
        return self.server_address[1]


class _WizardHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def _send_json(self, code: int, obj: dict):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def _drain(self, n: int, wait: float = 0.05, cap: int = 1 << 20):
        if n <= 0:
            return
        try:
            left = min(n, cap)
            while left > 0:
                if not select.select([self.connection], [], [], wait)[0]:
                    break
                chunk = self.rfile.read1(min(left, 65536))
                if not chunk:
                    break
                left -= len(chunk)
                wait = 0.01
        except (OSError, ValueError, TypeError, AttributeError):
            pass

    def _drain_small_body(self, limit: int = 65536):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if 0 < n <= limit:
            self._drain(n, wait=0.05, cap=limit)

    def _check_auth(self) -> bool:
        if not _is_local_host(self.headers.get("Host", ""), self.server.port):
            self._drain_small_body()
            self._send_json(403, {"ok": False, "error": "Yerel olmayan Host reddedildi."})
            return False
        origin = self.headers.get("Origin")
        if origin is not None:
            parsed = urllib.parse.urlparse(origin)
            oh = (parsed.hostname or "").lower()
            try:
                op = parsed.port
            except ValueError:
                op = None
            if parsed.scheme.lower() != "http" or oh not in ("127.0.0.1", "localhost", "::1") or op != self.server.port:
                self._drain_small_body()
                self._send_json(403, {"ok": False, "error": "Yerel olmayan Origin reddedildi."})
                return False
        tok = self.headers.get("X-Wizard-Token", "")
        if not secrets.compare_digest(tok, self.server.token):
            self._drain_small_body()
            self._send_json(403, {"ok": False, "error": "Geçersiz veya eksik sihirbaz oturum anahtarı."})
            return False
        return True

    def _read_json(self, n: int) -> dict:
        raw = self.rfile.read(n) if n > 0 else b"{}"
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {}

    def do_GET(self):
        if not _is_local_host(self.headers.get("Host", ""), self.server.port):
            self._send_json(403, {"ok": False, "error": "Yerel olmayan Host reddedildi."})
            return
        path = self.path.split("?", 1)[0]
        if path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            return
        if path in ("/", "/index.html"):
            html_file = self.server.state.base / "ui" / "wizard.html"
            if not html_file.is_file():
                html_file = BASE / "ui" / "wizard.html"
            raw = html_file.read_text(encoding="utf-8")
            # Not: tek <script> sözleşmesini korumak için token'ı meta etiketinde veriyoruz
            raw = raw.replace("</head>", f'<meta name="wizard-token" content="{self.server.token}">\n</head>', 1)
            data = raw.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/api/state":
            tok = self.headers.get("X-Wizard-Token", "")
            if not secrets.compare_digest(tok, self.server.token):
                self._send_json(403, {"ok": False, "error": "Geçersiz veya eksik sihirbaz oturum anahtarı."})
                return
            self._send_json(200, {"ok": True, **self.server.state.snapshot()})
            return
        self._send_json(404, {"ok": False, "error": "Bulunamadı"})

    def do_POST(self):
        if not self._check_auth():
            return
        if (self.headers.get("Transfer-Encoding") or "").strip():
            self.close_connection = True
            self._send_json(411, {"ok": False, "error": "Geçerli bir Content-Length gerekli."})
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if n < 0:
            self.close_connection = True
            self._send_json(411, {"ok": False, "error": "Geçerli bir Content-Length gerekli."})
            return
        if n > 1024 * 1024:
            self.close_connection = True
            self._send_json(413, {"ok": False, "error": "İstek boyutu sınırı aşıldı."})
            self._drain(n, wait=0.2, cap=1 << 20)
            return
        path = self.path.split("?", 1)[0]
        try:
            body = self._read_json(n)
            if path == "/api/download":
                res = self.server.state.start_download(body)
                self._send_json(200, {"ok": True, "download": res})
            elif path == "/api/download/cancel":
                ok = self.server.state.downloader.cancel(str(body.get("job_id") or ""))
                payload = {"ok": ok, "download": self.server.state.downloader.status()}
                if not ok:
                    payload["error"] = "Aktif indirme bulunamadı."
                self._send_json(200, payload)
            elif path == "/api/pip/install":
                pip_res = self.server.state.start_pip_install()
                self._send_json(200, {"ok": True, "pip_job": pip_res})
            elif path == "/api/configure":
                res = self.server.state.configure(body)
                self._send_json(200, res)
            elif path == "/api/launch":
                res = self.server.state.launch_friday()
                self._send_json(200, res)
            elif path == "/api/phone/connect":
                res = self.server.state.connect_phone()
                self._send_json(200, res)
            elif path == "/api/calls/setup":
                res = self.server.state.start_call_setup()
                self._send_json(200, res)
            else:
                self._send_json(404, {"ok": False, "error": "Bilinmeyen uç nokta"})
        except Exception as e:
            self._send_json(400, {"ok": False, "error": str(e)})


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="FRIDAY Görsel Kurulum Sihirbazı")
    ap.add_argument("--port", type=int, default=8790, help="Dinlenecek port (varsayılan 8790, doluysa otomatik)")
    ap.add_argument("--no-browser", action="store_true", help="Tarayıcıyı otomatik açma")
    ap.add_argument("--base", default=str(BASE), help="FRIDAY kök klasörü")
    args = ap.parse_args(argv)

    base = Path(args.base).resolve()
    try:
        srv = WizardServer(("127.0.0.1", args.port), base=base)
    except OSError:
        srv = WizardServer(("127.0.0.1", 0), base=base)

    url = f"http://127.0.0.1:{srv.port}/"
    print(f"FRIDAY Kurulum Sihirbazı hazır: {url}", flush=True)
    print("Kapatmak için bu pencerede Ctrl+C tuşlarına basın.", flush=True)
    if not args.no_browser:
        threading.Timer(0.3, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.shutdown()
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
