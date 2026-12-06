"""Yerel otonom kodlama motoru (API'siz, %100 yerel model): Planla -> Uygula -> Doğrula -> Onar.

Büyük/çok-dosyalı projelerde ana sohbet bağlamını şişirmeden SIDE_SLOT üzerinde derin düşünme (think=True)
ile çalışır, sadece kod çalışma alanı araçlarını kullanır ve değiştirilen dosyaları gerçek testlerle doğrular.
"""
import json
import re
import threading
import time
from pathlib import Path

import codews
import guard
import turn
import uibridge

F = None  # friday modülü; friday.py bağlar (bind)

WORKER_TOOLS = (
    "code_symbols", "code_search", "code_read", "code_edit",
    "code_patch", "code_file_op", "code_git", "run_tests", "code_task",
)

PLAN_SYSTEM = (
    "Sen kıdemli bir yerel yazılım mimarısın. Görev için 3 ile 8 arasında kısa, somut ve sıralı uygulama adımı üret.\n"
    "Her satıra yalnız bir adım yaz (ör. '1. Sembolleri incele'). Gereksiz giriş/açıklama yazma, Türkçe yaz."
)

WORKER_SYSTEM = (
    "Sen FRIDAY içinde çalışan kıdemli bir yerel yazılım mühendisisin. API yok, tamamen yerelsin ve sadece "
    "projenin kod araçlarına erişimin var.\n"
    "Kurallar:\n"
    "1. Düzenlemeden önce ilgili dosyaları mutlaka code_symbols, code_search ve code_read ile oku; asla tahmin etme.\n"
    "2. Birden fazla dosya veya blok değiştirirken atomik code_patch kullan; tek küçük değişiklikte code_edit kullan.\n"
    "3. Adımları bitirdikçe code_task(done='...') ile işaretle.\n"
    "4. İşin bitince run_tests ile testleri çalıştır; hata çıkarsa kök nedeni oku ve düzelt.\n"
    "5. Araç çıktılarını asla uydurma; sonunda yaptığın değişiklikleri ve test sonucunu Türkçe, kısa ve dürüstçe özetle."
)


def bind(friday):
    global F
    F = friday


def _emit(event):
    if F is not None and getattr(F, "UI_EMIT", None):
        try:
            F.UI_EMIT(event)
        except Exception:
            pass


def _worker_specs():
    pool = []
    seen = set()
    sources = [getattr(F, "ALL_TOOL_SPECS", []) if F is not None else [], codews.TOOL_SPECS]
    for src in sources:
        for spec in src:
            name = (spec.get("function") or {}).get("name")
            if name in WORKER_TOOLS and name not in seen:
                seen.add(name)
                pool.append(spec)
    return pool


def _spec_params(name, specs):
    for spec in specs:
        fn = spec.get("function") or {}
        if fn.get("name") == name:
            return fn.get("parameters") or {"type": "object", "properties": {}}
    return None


def _parse_plan_steps(text):
    steps = []
    for raw in (text or "").splitlines():
        ln = re.sub(r"^\s*(?:[-*]|\d+[.)])\s*", "", raw).strip()
        if ln and not ln.startswith("#") and len(ln) > 3:
            steps.append(ln[:140])
        if len(steps) >= 8:
            break
    if not steps:
        steps = [
            "İlgili dosya ve sembolleri incele (code_symbols/code_search/code_read)",
            "Gerekli değişiklikleri uygula (code_edit/code_patch)",
            "Testleri çalıştır ve hataları onar (run_tests)",
        ]
    return steps


def _parse_edited_files(name, args, result, edited):
    out = str(result or "")
    if guard.outcome(name, out) != "ok":
        return
    if name == "code_edit":
        f = args.get("file")
        if f and f not in edited:
            edited.append(f)
    elif name == "code_patch" and not out.startswith("Yama iptal"):
        raw = args.get("edits")
        try:
            items = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            items = []
        if isinstance(items, list):
            for it in items:
                f = isinstance(it, dict) and it.get("file")
                if f and f not in edited:
                    edited.append(f)
    elif name == "code_file_op":
        act = args.get("action")
        target = args.get("dest") if act in ("move", "copy") else args.get("path")
        if target and act in ("move", "copy", "delete") and target not in edited:
            edited.append(target)


def _syntax_errors(root: Path, edited: list) -> list:
    errs = []
    for rel in edited:
        p, err = codews._file(rel)
        if err or p is None or not p.is_file():
            continue
        if p.suffix.lower() in (".py", ".json"):
            text, rerr = codews._read_checked(p)
            if text is None:
                errs.append(rerr)
            else:
                w = codews._check_syntax(p, text).strip()
                if w:
                    errs.append(w)
    return errs


def _tests_failed(test_output: str) -> bool:
    if not test_output:
        return True
    lines = [ln.strip() for ln in test_output.splitlines() if ln.strip()]
    head = lines[1] if len(lines) >= 2 and lines[0].startswith("$ ") else (lines[0] if lines else "")
    return not head.startswith("GEÇTİ")


def _extract_test_summary(test_output: str) -> str:
    if not test_output:
        return "atlandı"
    lines = [ln.strip() for ln in test_output.splitlines() if ln.strip()]
    return " | ".join(lines[:3])[:400]


def _call_worker_tool(name, raw_args, specs):
    if name not in WORKER_TOOLS or name not in codews.TOOLS:
        msg = f"ENGELLENDİ: Otopilot yalnız yerel kod araçlarını ({', '.join(WORKER_TOOLS)}) kullanabilir."
        return msg, "blocked", msg, {}
    impl = codews.TOOLS[name]
    t0 = time.monotonic()
    _emit({"type": "tool", "name": name, "detail": F.tool_detail(raw_args) if F else ""})
    raw = None
    try:
        args, bad = guard.validate(name, raw_args, _spec_params(name, specs), impl)
        if bad:
            return bad, "fail", bad, args if isinstance(args, dict) else {}
        raw = impl(**args)
        status = guard.outcome(name, raw)
        return str(raw), status, raw, args
    except Exception as e:
        raw = f"Araç hatası: {e}"
        return raw, "fail", raw, {}
    finally:
        elapsed = int((time.monotonic() - t0) * 1000)
        if F is not None and getattr(F, "tool_done", None):
            _emit(F.tool_done(name, raw, elapsed, owner=True))


def _execute(goal: str, verify_cmd: str = "", max_steps: int = 30, max_repairs: int = 3) -> str:
    root = codews.STATE.get("root")
    specs = _worker_specs()
    ckpt_info = "yok (git deposu değil)"
    if (root / ".git").exists():
        ckpt_res = codews.code_git("checkpoint", f"autopilot:{goal[:40]}")
        ckpt_info = ckpt_res

    snapshot = codews.project_snapshot(max_symbols_chars=3500)

    # Faz 1: Derin düşünme ile plan çıkar ve .friday_task.md içine yaz
    plan_msgs = [
        {"role": "system", "content": PLAN_SYSTEM},
        {"role": "user", "content": f"Hedef: {goal}\n\nProje Özeti:\n{snapshot}"},
    ]
    effort_key = getattr(F, "EFFORT", "medium")
    think_flag = (False if effort_key == "low" else True) if getattr(F, "THINK", False) else None
    try:
        plan_reply = F.chat_once(F.MODEL, plan_msgs, tools=None, think=think_flag, slot=F.SIDE_SLOT)
    except Exception as e:
        return f"Otopilot plan aşamasında beyne ulaşamadı: {e}"
    plan_steps = _parse_plan_steps(plan_reply.get("content") or "")
    plan_text = codews.code_task(goal=f"{goal.strip()}\n" + "\n".join(plan_steps))
    _emit({"type": "notice", "text": f"Otopilot planı hazır ({len(plan_steps)} adım): {goal[:60]}"})

    # Faz 2 & 3: Odaklı uygulama + deterministik doğrulama + onarım döngüsü
    msgs = [
        {"role": "system", "content": WORKER_SYSTEM},
        {"role": "user", "content": (
            f"HEDEF: {goal}\n"
            f"DOĞRULAMA KOMUTU: {verify_cmd.strip() or '(otomatik algılanan run_tests)'}\n\n"
            f"PROJE ÖZETİ:\n{snapshot}\n\n"
            f"GÖREV PLANI:\n{plan_text}"
        )},
    ]

    steps = 0
    repairs = 0
    edited_files = []
    recent_calls = []
    last_verify = ""
    aborted = False
    final_note = ""

    while steps < max_steps:
        if turn.CANCEL.is_set():
            aborted = True
            break
        turn.fit_context(msgs, specs)
        try:
            msg = F.chat_once(F.MODEL, msgs, specs, think=think_flag, slot=F.SIDE_SLOT)
        except Exception as e:
            final_note = f"Model çağrısı başarısız: {e}"
            break
        if turn.CANCEL.is_set():
            aborted = True
            break
        msg.pop("thinking", None)
        calls = msg.get("tool_calls") or []
        if calls:
            msgs.append(msg)
            for call in calls:
                if turn.CANCEL.is_set():
                    aborted = True
                    break
                fn = call.get("function") or {}
                name = fn.get("name", "")
                raw_args = fn.get("arguments")
                res_text, status, raw, valid_args = _call_worker_tool(name, raw_args, specs)
                _parse_edited_files(name, valid_args, res_text, edited_files)
                if name == "run_tests" and status in ("ok", "fail"):
                    last_verify = str(res_text)

                if len(calls) == 1:
                    sig = (name, json.dumps(valid_args, sort_keys=True, ensure_ascii=False))
                    recent_calls.append(sig)
                    if len(recent_calls) > 3:
                        recent_calls.pop(0)
                    if len(recent_calls) == 3 and len(set(recent_calls)) == 1:
                        res_text += ("\n(Sistem: Aynı aracı aynı argümanlarla 3 kez üst üste çağırdın. "
                                     "Yaklaşımını değiştir veya sorunu özetle.)")
                else:
                    recent_calls.clear()

                msgs.append({"role": "tool", "tool_name": name, "content": str(res_text)})
            if aborted:
                break
            steps += 1
            continue

        # Model araç çağırmayı tamamladı -> Faz 3 deterministik doğrulama
        msgs.append(msg)
        final_note = (msg.get("content") or "").strip()

        if edited_files or verify_cmd.strip():
            syn_errs = _syntax_errors(root, edited_files)
            try:
                test_res = codews.run_tests(verify_cmd)
            except OSError as e:
                test_res = f"Test çalıştırma hatası: {e}"
            last_verify = test_res
            failed = bool(syn_errs) or _tests_failed(test_res)
            if failed and repairs < max_repairs and steps < max_steps:
                repairs += 1
                err_parts = []
                if syn_errs:
                    err_parts.append("Sözdizimi hataları:\n" + "\n".join(syn_errs))
                err_parts.append("Test çıktısı:\n" + test_res)
                repair_prompt = (
                    f"(Otopilot Doğrulama — Onarım Turu {repairs}/{max_repairs}): Değişiklik sonrası doğrulama "
                    f"başarısız oldu. İlgili satırları code_read ile incele, kök nedeni düzelt ve tekrar test et.\n\n"
                    + "\n\n".join(err_parts)
                )
                msgs.append({"role": "user", "content": repair_prompt})
                steps += 1
                continue
        break

    # Faz 4: Yapılandırılmış mühendislik raporu
    final_failed = (bool(_syntax_errors(root, edited_files)) or _tests_failed(last_verify)) if (edited_files or verify_cmd.strip()) else False
    if aborted:
        status_label = "Durduruldu (CANCEL)"
    elif steps >= max_steps and final_failed:
        status_label = "Adım sınırı doldu (kısmi/başarısız)"
    elif edited_files or verify_cmd.strip():
        status_label = "Başarılı (doğrulandı)" if not final_failed else "Doğrulama başarısız"
    else:
        status_label = "Tamamlandı"

    diff_stat = ""
    if (root / ".git").exists():
        c, out, _ = codews._git(root, "diff", "--stat")
        if c == 0 and out.strip():
            diff_stat = out.strip()
    changed_summary = diff_stat or (", ".join(edited_files) if edited_files else "Yok")
    verify_summary = _extract_test_summary(last_verify)

    report_lines = [
        f"Durum: {status_label}",
        f"Hedef: {goal}",
        f"Adımlar: {steps}/{max_steps} | Onarım turları: {repairs}/{max_repairs}",
        f"Checkpoint: {ckpt_info}",
        f"Değişen dosyalar:\n{changed_summary}",
        f"Doğrulama: {verify_summary}",
    ]
    if final_note:
        report_lines.append(f"Özet: {turn.clean_reply(final_note)[:800]}")
    report = "\n".join(report_lines)

    # Eğer foreground turn.call_tool dışında çağrıldıysa UI paneline bir kez gönder
    panels = getattr(F, "PANELS", None)
    no_ui = getattr(F, "_no_ui", None)
    if F is not None and not getattr(panels, "on", False) and getattr(F, "UI_EMIT", no_ui) is not no_ui:
        if panels is not None:
            panels.on = True
        try:
            uibridge.ui_panel("text", "Otopilot Raporu", report)
        finally:
            if panels is not None:
                panels.on = False
    return report


def run_autopilot(goal: str, verify_cmd: str = "", background: bool = False,
                  max_steps: int | None = None, max_repairs: int | None = None) -> str:
    """Büyük kodlama işini yerel Planla-Uygula-Doğrula-Onar döngüsüyle yürütür."""
    if not codews.STATE.get("root"):
        return "Önce open_project ile bir proje aç."
    if codews.STATE.get("readonly"):
        return "Bu proje (FRIDAY'in kendi kodu) salt okunur açıldı; düzenlemiyorum."
    if not (goal or "").strip():
        return "Otopilot için bir hedef (goal) belirt."
    if F is None:
        return "Otopilot hazır değil (friday modülü bağlı değil)."
    eprof = (getattr(F, "EFFORT_PROFILES", None) or {}).get(getattr(F, "EFFORT", "medium"), {})
    if max_steps is None:
        max_steps = int(eprof.get("autopilot_steps", 30))
    if max_repairs is None:
        max_repairs = int(eprof.get("autopilot_repairs", 3))

    if background:
        tid = len(F.BG_TASKS) + 1
        F.BG_TASKS[tid] = {"title": f"otopilot: {goal[:50]}", "status": "çalışıyor", "result": ""}

        def work():
            F.BG.quiet = True
            try:
                res = _execute(goal, verify_cmd=verify_cmd, max_steps=max_steps, max_repairs=max_repairs)
            except Exception as e:
                res = f"Otopilot hatası: {e}"
            finally:
                F.BG.quiet = False
            F._bg_finish(tid, res)

        threading.Thread(target=work, daemon=True).start()
        return f"Kod otopilotu arka planda başlatıldı (iş #{tid}). Bitince haber vereceğim."

    return _execute(goal, verify_cmd=verify_cmd, max_steps=max_steps, max_repairs=max_repairs)
