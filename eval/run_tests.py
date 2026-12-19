"""Tüm birim/entegrasyon testlerini tek komutla koşar (LLM, mikrofon, kamera gerekmez).

    python eval/run_tests.py            # eval/ ve mobile/tests/ altındaki her şey
    python eval/run_tests.py -k guard   # adında 'guard' geçen testler

Windows'ta tam kurulumda gerçek paketler kullanılır. Linux'ta ya da paketleri eksik bir makinede (ör. GitHub
Actions) masaüstü/ses paketlerinin yerine `platform_stubs` sahteleri konur; böylece FRIDAY'in kendi mantığı
(araç yönlendirme, güvenlik kapıları, hafıza, iş akışları, köprü protokolü ...) her yerde sınanır.
"""
import argparse
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(HERE))

import platform_stubs  # noqa: E402

# Yalnızca Windows'ta anlamlı olan testler (C:\\ yolları, cmd/powershell, ctypes.windll, CREATE_NO_WINDOW,
# depoda olmayan yüz modelleri ...). Windows dışında atlanır; Windows'ta her zaman koşar.
WINDOWS_ONLY = {
    "test_background_mode.TestBackgroundBlock.test_paths_outside_owner_blocked": "Windows kullanıcı klasörü yolları",
    "test_background_mode.TestOwnerArea.test_paths": "Windows kullanıcı klasörü yolları",
    "test_coding_peak.TestStarkHudTelemetry.test_uibridge_telemetry_without_gpu_or_with_failing_smi": "Windows bellek API'si",
    "test_face.TestEnroll.test_camera_failure": "models/face/ depoda yok",
    "test_face.TestEnroll.test_collects_only_good_samples_and_saves": "models/face/ depoda yok",
    "test_face.TestEnroll.test_esc_cancels_without_saving": "models/face/ depoda yok",
    "test_face.TestRealModels.test_feature_pipeline_matches_opencv_cosine": "models/face/ depoda yok",
    "test_face.TestRealModels.test_blank_frame": "models/face/ depoda yok",
    "test_full_e2e_matrix.TestPhase2SwarmRegressions.test_codews_copy_blocks_out_of_root_link_and_selfdev_nonzero_rc": "cmd mklink",
    "test_full_e2e_matrix.TestRealFileFormatUploadMatrix.test_all_supported_formats_and_security_rejections": "Windows kullanıcı klasörü yolları",
    "test_live_stream.TestLiveStream.test_run_streams_output_live": "subprocess.CREATE_NO_WINDOW",
    "test_packaging_and_e2e.TestBusinessWorkflowE2E.test_real_demo_erp_mcp_order_to_approved_invoice_e2e": "Windows kullanıcı klasörü yolları",
    "test_packaging_and_e2e.TestPackagingAndDoctor.test_setup_ps1_parses_cleanly": "PowerShell",
    "test_packaging_and_e2e.TestPackagingAndDoctor.test_doctor_run_checks_and_cli_json": "doctor.py Windows denetimleri",
    "test_phone_app.PollChannel.test_poll_timeout_returns_empty_and_marks_online": "Windows oturum sahibi",
    "test_ui.TestMainWithUI.test_arayuzsuz_flag": "ctypes.windll",
    "test_ui.TestMainWithUI.test_console_and_ui_share_conversation": "ctypes.windll",
    "test_voice_learn.TestVoiceHardening.test_warmup_independent_and_no_mic_fallback": "gerçek ses paketleri",
}


def _iter_tests(suite):
    for t in suite:
        if isinstance(t, unittest.TestSuite):
            yield from _iter_tests(t)
        else:
            yield t


def _skip_windows_only(suite):
    """Windows dışında WINDOWS_ONLY'deki testleri 'atlandı' olarak işaretler (koşmaz, başarısız da sayılmaz)."""
    if sys.platform == "win32":
        return 0
    n = 0
    for test in _iter_tests(suite):
        why = WINDOWS_ONLY.get(test.id())
        if why and hasattr(test, "_testMethodName"):
            def skipped(*_a, **_k):
                pass
            skipped.__unittest_skip__ = True
            skipped.__unittest_skip_why__ = f"yalnız Windows: {why}"
            setattr(test, test._testMethodName, skipped)
            n += 1
    return n


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("-k", dest="pattern", action="append", help="yalnızca adı bu kalıba uyan testler")
    ap.add_argument("-q", "--quiet", action="store_true")
    args = ap.parse_args(argv)

    stubbed = platform_stubs.install()
    if stubbed:
        print("Sahtelenen (bu makinede kurulu olmayan) paketler: " + ", ".join(stubbed))

    # mobile/tests'teki dosya adları eval/ ile çakışıyor (test_bridge.py): ayrı süreçte ve ÖNCE koşulur,
    # çünkü eval testleri yüklenince subprocess'i yan etki diye kapatır (eval/run.py).
    mobile_ok = True
    mobile_tests = BASE / "mobile" / "tests"
    if mobile_tests.is_dir() and not args.pattern:
        print("--- mobile/tests ---", flush=True)
        # Her dosya kendi sürecinde: test_bridge, test_core'dan önce koşunca yönlendirici durumu kirleniyor.
        for path in sorted(mobile_tests.glob("test_*.py")):
            cmd = [sys.executable, "-m", "unittest", str(path.relative_to(BASE))]
            mobile_ok = subprocess.run(cmd, cwd=str(BASE)).returncode == 0 and mobile_ok
        print("\n--- eval ---", flush=True)

    loader = unittest.TestLoader()
    if args.pattern:
        loader.testNamePatterns = [p if "*" in p else f"*{p}*" for p in args.pattern]
    suite = unittest.TestSuite()
    # Alfabetik sıra test_ui'yi test_units'ten önce koşar (README'deki sıra şartı).
    suite.addTests(loader.discover(str(HERE), pattern="test_*.py", top_level_dir=str(HERE)))
    skipped = _skip_windows_only(suite)
    if skipped:
        print(f"Windows dışında atlanan test: {skipped}")
    result = unittest.TextTestRunner(verbosity=1 if args.quiet else 2).run(suite)
    return 0 if result.wasSuccessful() and mobile_ok else 1


if __name__ == "__main__":
    sys.exit(main())
