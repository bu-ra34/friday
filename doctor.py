"""FRIDAY Kurulum ve Sistem Sağlığı Kontrol Aracı (salt-okunur, yan etkisiz).

Kullanım:
  python doctor.py
  python doctor.py --json
  python doctor.py --strict
"""
import argparse
import ast
import importlib.util
import json
import os
import shutil
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent

CORE_MODULES = (
    ("pyautogui", "pyautogui", "Ekran/fare otomasyonu"),
    ("pyperclip", "pyperclip", "Pano erişimi"),
    ("pywinauto", "pywinauto", "Windows pencere kontrolü"),
    ("PIL", "Pillow", "Görüntü işleme"),
    ("numpy", "numpy", "Sayısal işlemler"),
    ("scipy", "scipy", "Ekran hedef tespiti"),
)

OPTIONAL_GROUPS = (
    ("sounddevice", "sounddevice", "Ses / mikrofon"),
    ("faster_whisper", "faster-whisper", "Yerel konuşma tanıma"),
    ("piper", "piper-tts", "Türkçe seslendirme"),
    ("sherpa_onnx", "sherpa-onnx", "Konuşmacı doğrulama"),
    ("cv2", "opencv-python", "Yüz tanıma (YuNet + SFace)"),
    ("pypdf", "pypdf", "PDF metin okuma"),
    ("pdfplumber", "pdfplumber", "PDF tablo okuma"),
    ("docx", "python-docx", "Word belgesi"),
    ("openpyxl", "openpyxl", "Excel okuma/yazma"),
    ("pycaw", "pycaw", "Sistem ses seviyesi"),
    ("pystray", "pystray", "Sistem tepsisi simgesi"),
    ("playwright", "playwright", "Tarayıcı otomasyonu"),
    ("soundcard", "soundcard", "WhatsApp aramaları: hoparlör dinleme"),
    ("psutil", "psutil", "WhatsApp aramaları: süreç bulma"),
)

REQUIRED_GITIGNORE = (
    "uploads/",
    "exports/",
    "data/",
    "mcp_servers.json",
    "channels.json",
    "SOUL.md",
    "perf_mode.json",
    "*token*.json",
    "memory.db*",
    "bridge_secret.txt",
)

CORE_CODE_FILES = (
    "friday.py",
    "turn.py",
    "guard.py",
    "ui.py",
    "uibridge.py",
    "mcpclient.py",
    "rag.py",
    "workflows.py",
    "skills.py",
    "automation.py",
    "channels.py",
    "voice.py",
    "address.py",
    "overhear.py",
    "mind.py",
    "wizard.py",
    "plugins/erp_demo_mcp.py",
)


def _has_spec(mod_name: str) -> bool:
    try:
        return importlib.util.find_spec(mod_name) is not None
    except Exception:
        return False


def _syntax_ok(path: Path) -> tuple[bool, str]:
    if not path.is_file():
        return False, "dosya yok"
    try:
        src = path.read_text(encoding="utf-8")
        ast.parse(src, filename=str(path))
        return True, "ok"
    except Exception as e:
        return False, str(e)[:160]


def run_checks(base: Path | None = None) -> dict:
    root = Path(base) if base else BASE
    py_ver = sys.version_info
    py_ok = (py_ver.major, py_ver.minor) >= (3, 11)

    core_deps = [
        {"import": imp, "package": pkg, "purpose": desc, "installed": _has_spec(imp)}
        for imp, pkg, desc in CORE_MODULES
    ]
    optional_deps = [
        {"import": imp, "package": pkg, "purpose": desc, "installed": _has_spec(imp)}
        for imp, pkg, desc in OPTIONAL_GROUPS
    ]

    llama_exe = root / "llama" / "llama-server.exe"
    ggufs = [
        p for p in (sorted((root / "models").glob("*.gguf")) if (root / "models").is_dir() else [])
        if not p.name.lower().startswith("mmproj")
    ]
    ollama_bin = shutil.which("ollama")
    has_backend = bool(ollama_bin or (llama_exe.is_file() and len(ggufs) > 0))

    voices_onnx = sorted((root / "voices").glob("*.onnx")) if (root / "voices").is_dir() else []
    face_dir = root / "models" / "face"
    face_files = sorted(face_dir.glob("*")) if face_dir.is_dir() else []

    gi_path = root / ".gitignore"
    gi_text = gi_path.read_text(encoding="utf-8", errors="replace") if gi_path.is_file() else ""
    gi_lines = {ln.strip() for ln in gi_text.splitlines() if ln.strip() and not ln.strip().startswith("#")}
    missing_gi = [p for p in REQUIRED_GITIGNORE if p not in gi_lines]

    mcp_example = (root / "mcp_servers.example.json").is_file()
    mcp_active = (root / "mcp_servers.json").is_file()

    modules = []
    for rel in CORE_CODE_FILES:
        ok, msg = _syntax_ok(root / rel)
        modules.append({"file": rel, "ok": ok, "detail": msg})

    core_missing = [d["package"] for d in core_deps if not d["installed"]]
    mod_bad = [m["file"] for m in modules if not m["ok"]]
    opt_missing = [d["package"] for d in optional_deps if not d["installed"]]

    ok = bool(py_ok and not core_missing and not missing_gi and not mod_bad and mcp_example)
    ready_to_run = bool(
        ok
        and (
            (llama_exe.is_file() and len(ggufs) > 0)
            or bool(ollama_bin and os.environ.get("FRIDAY_BACKEND") == "ollama")
        )
    )
    strict_ok = bool(ok and has_backend and not opt_missing)

    return {
        "ok": ok,
        "ready_to_run": ready_to_run,
        "strict_ok": strict_ok,
        "python": {
            "version": f"{py_ver.major}.{py_ver.minor}.{py_ver.micro}",
            "recommended": "3.12",
            "ok": py_ok,
        },
        "core_deps": core_deps,
        "optional_deps": optional_deps,
        "backends": {
            "llama_server_exe": llama_exe.is_file(),
            "gguf_count": len(ggufs),
            "ollama_in_path": bool(ollama_bin),
            "any_ready": has_backend,
        },
        "assets": {
            "voices_onnx_count": len(voices_onnx),
            "face_model_files": len(face_files),
            "mcp_example_exists": mcp_example,
            "mcp_servers_active": mcp_active,
        },
        "security": {
            "gitignore_exists": gi_path.is_file(),
            "missing_gitignore_rules": missing_gi,
            "ok": gi_path.is_file() and not missing_gi,
        },
        "modules": modules,
    }


def _print_report(rep: dict):
    py = rep["python"]
    print(f"=== FRIDAY Sistem Sağlığı Kontrolü ===")
    print(f"[{'OK' if py['ok'] else 'EKSIK'}] Python {py['version']} (önerilen {py['recommended']})")

    core_miss = [d["package"] for d in rep["core_deps"] if not d["installed"]]
    print(f"[{'OK' if not core_miss else 'EKSIK'}] Çekirdek paketler: "
          + ("tümü kurulu" if not core_miss else ", ".join(core_miss) + " eksik"))

    opt_miss = [d["package"] for d in rep["optional_deps"] if not d["installed"]]
    print(f"[{'OK' if not opt_miss else 'UYARI'}] Opsiyonel paketler: "
          + ("tümü kurulu" if not opt_miss else ", ".join(opt_miss) + " eksik"))

    bk = rep["backends"]
    print(f"[{'OK' if bk['any_ready'] else 'UYARI'}] Yerel LLM arka ucu: "
          f"llama-server={'var' if bk['llama_server_exe'] else 'yok'}, "
          f"gguf={bk['gguf_count']}, ollama={'var' if bk['ollama_in_path'] else 'yok'}")
    if not bk["llama_server_exe"]:
        print("  [UYARI] llama/llama-server.exe eksik — llama.cpp Windows sürümünü indirip llama/ klasörüne yerleştirin.")
    if bk["gguf_count"] == 0:
        print("  [UYARI] models/ içinde LLM .gguf dosyası yok — kurulum sihirbazıyla (python wizard.py) bir model indirin.")

    ast_info = rep["assets"]
    print(f"[{'OK' if ast_info['mcp_example_exists'] else 'EKSIK'}] MCP örnek yapılandırma & demo ERP: "
          f"örnek={'var' if ast_info['mcp_example_exists'] else 'yok'}, "
          f"etkin_mcp={'var' if ast_info['mcp_servers_active'] else 'yok'}")
    print(f"[{'OK' if ast_info['voices_onnx_count'] else 'UYARI'}] Ses/Yüz varlıkları: "
          f"voices_onnx={ast_info['voices_onnx_count']}, yüz={ast_info['face_model_files']}")

    sec = rep["security"]
    print(f"[{'OK' if sec['ok'] else 'EKSIK'}] .gitignore gizli/çalışma koruması: "
          + ("tamam" if sec["ok"] else "eksik: " + ", ".join(sec["missing_gitignore_rules"])))

    bad_mods = [m["file"] for m in rep["modules"] if not m["ok"]]
    print(f"[{'OK' if not bad_mods else 'EKSIK'}] Çekirdek modüller ({len(rep['modules'])} dosya): "
          + ("tümü sağlam" if not bad_mods else ", ".join(bad_mods)))

    rtr = rep.get("ready_to_run", bk["any_ready"])
    print(f"\nSonuç: {'HAZIR' if rep['ok'] else 'EKSİK VAR'} "
          f"(çalıştırma={'HAZIR' if rtr else 'UYARI'}, strict={'OK' if rep['strict_ok'] else 'UYARI'})")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="FRIDAY sistem sağlığı ve kurulum kontrolü")
    ap.add_argument("--json", action="store_true", help="JSON çıktısı ver")
    ap.add_argument("--strict", action="store_true", help="Opsiyonel paket/arka uç eksikse de hata kodu dön")
    args = ap.parse_args(argv)

    rep = run_checks()
    sys.stdout.reconfigure(encoding="utf-8")  # Türkçe çıktı Windows konsol kodlamasında bozulmasın
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        _print_report(rep)

    passed = rep["strict_ok"] if args.strict else rep["ok"]
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
