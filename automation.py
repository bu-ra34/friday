"""FRIDAY v3 Otomasyon Motoru: Klasör İzleme, Dosya Anlık Yedekleme (Undo), Toplantı Ses Dökümü ve Muhasebe ROI/CSV.

%100 Python standart kütüphanesi ve yerel modüller (`docs`, `rag`, `workflows`, isteğe bağlı `skills`) ile çalışır.
Fatura adayları asla otomatik onaylanmaz; yalnızca bildirim ve `draft_invoice` önerisi üretilir.
"""
import contextlib
import csv
import hashlib
import os
import re
import shutil
import sqlite3
import sys
import threading
import time
import uuid
import wave
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

import docs
import rag
import workflows

try:
    import skills
except ImportError:
    skills = None

BASE = Path(__file__).parent
DB_PATH = os.environ.get("FRIDAY_DB", BASE / "memory.db")
SNAPSHOTS_DIR = BASE / "backups" / "snapshots"
EXPORTS_DIR = BASE / "exports"

SECTION = "automation"
HINTS = (
    r"izle\w*|klasör izle\w*|watcher\b|yedek\w*|snapshot\w*|geri al\w*|undo\b|"
    r"toplantı\w*|transkrip\w*|ses kayd\w*|muhasebe\w*|csv\b|roi\b"
)
GUIDE = (
    "Otomasyon araçları: klasör izleme (watch_add, watch_list, watch_remove), "
    "dosya anlık yedeği ve geri yükleme (snapshot_file, snapshot_restore, snapshot_list), "
    "toplantı ses dökümü (transcribe_meeting) ve muhasebe CSV aktarımı (export_accounting_csv). "
    "İzlenen fatura adayları asla otomatik onaylanmaz; yalnız taslak önerilir."
)

ON_NOTICE = None       # callable(str)
TRANSCRIBE_FN = None   # injectable callable(Path) -> str; yoksa lazy faster_whisper

VALID_WATCH_MODES = ("rag_index", "audio_transcribe", "invoice_scan")
MAX_WATCH_FILE_BYTES = 25 * 1024 * 1024

_CENT = Decimal("0.01")
_ZERO = Decimal("0.00")

_watcher_started = False
_watcher_lock = threading.Lock()
_watch_stop = threading.Event()
_watcher_thread: threading.Thread | None = None
_whisper_model = None
_whisper_lock = threading.Lock()
_schema_lock = threading.Lock()
_schema_ready: set[str] = set()

_WATCH_DOC_EXTS = frozenset({".pdf", ".docx", ".xlsx", ".csv", ".tsv", ".yaml", ".yml", ".xml"}) | set(
    getattr(docs, "TEXT_EXT", set())
)
_WATCH_AUDIO_EXTS = frozenset({".mp3", ".wav", ".m4a", ".ogg", ".flac", ".webm", ".aac", ".wma", ".opus"})

_AMOUNT_RE = re.compile(
    r"(?:(?:₺|\$|€)\s*\d[\d.,]*|\b\d[\d.,]*\s*(?:(?:TL|TRY|USD|EUR)\b|₺|\$|€)|"
    r"\b(?:TL|TRY|USD|EUR)\s*\d[\d.,]*\b)",
    re.IGNORECASE,
)
_TAX_ID_RE = re.compile(r"\b\d{10,11}\b")
_DECISION_KW = (
    "karar", "kararlastir", "onaylan", "kabul ed", "anlas", "belirlen",
    "decided", "agreed", "approved",
)
_ACTION_KW = (
    "yapilacak", "yapacak", "hazirla", "gonder", "paylas", "takip", "olustur",
    "tamamla", "aksiyon", "gorev", "sorumlu", "kadar", "action", "todo",
    "follow up", "will send", "assigned",
)


def _resolve_path(path: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(str(path or "").strip().strip('"')))).resolve()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _norm_workspace(workspace: str) -> str:
    clean = re.sub(r"[^a-z0-9_-]+", "", rag.fold_tr(str(workspace or "")).replace(" ", "_"))[:32]
    return clean or "genel"


def _emit_notice(text: str):
    if callable(ON_NOTICE):
        try:
            ON_NOTICE(text)
        except Exception:
            pass


def _rag_index_file(path: str, title: str = "", workspace: str = "", allow_any_path: bool = False) -> dict:
    try:
        return rag.index_file(path, title=title, workspace=workspace, allow_any_path=allow_any_path)
    except TypeError:
        try:
            return rag.index_file(path, title=title, workspace=workspace)
        except TypeError:
            return rag.index_file(path, title=title)


def _rag_index_text(text: str, title: str, source: str = "not", path: str = "", workspace: str = "") -> dict:
    try:
        return rag.index_text(text, title=title, source=source, path=path, workspace=workspace)
    except TypeError:
        return rag.index_text(text, title=title, source=source, path=path)


def ensure_tables(db: sqlite3.Connection):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS watch_rules (
            id TEXT PRIMARY KEY,
            folder TEXT NOT NULL,
            mode TEXT NOT NULL,
            workspace TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            created_ts TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS watch_seen (
            rule_id TEXT NOT NULL,
            rel_path TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            processed_ts TEXT NOT NULL,
            PRIMARY KEY (rule_id, rel_path)
        );
        CREATE TABLE IF NOT EXISTS file_snapshots (
            id TEXT PRIMARY KEY,
            ts TEXT NOT NULL,
            orig_path TEXT NOT NULL,
            backup_path TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            size INTEGER NOT NULL,
            note TEXT DEFAULT '',
            restored_ts TEXT DEFAULT ''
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


# --- Klasör İzleyici (Folder Watcher) ---
def add_watch_rule(folder: str, mode: str = "rag_index", workspace: str = "genel") -> dict:
    raw = str(folder or "").strip()
    if not raw:
        raise ValueError("İzlenecek klasör yolu gerekli.")
    p = _resolve_path(raw)
    if not p.is_dir():
        raise ValueError(f"Klasör bulunamadı: {p}")
    m = str(mode or "rag_index").strip().lower()
    if m not in VALID_WATCH_MODES:
        raise ValueError(f"Geçersiz izleme modu: {m}. Geçerli modlar: {', '.join(VALID_WATCH_MODES)}")
    ws = _norm_workspace(workspace)
    rid = "wr_" + uuid.uuid4().hex[:8]
    now = datetime.now().isoformat(timespec="seconds")

    with contextlib.closing(_db()) as db:
        db.execute(
            "INSERT INTO watch_rules (id, folder, mode, workspace, enabled, created_ts) VALUES (?, ?, ?, ?, 1, ?)",
            (rid, str(p), m, ws, now),
        )
        db.commit()

    workflows.record_audit(
        "watcher",
        "rule_added",
        rid,
        f"Klasör izleme kuralı eklendi: {p} ({m}, {ws})",
        details={"folder": str(p), "mode": m, "workspace": ws},
        status="ok",
    )
    return {
        "id": rid,
        "folder": str(p),
        "mode": m,
        "workspace": ws,
        "enabled": True,
        "created_ts": now,
    }


def list_watch_rules() -> list[dict]:
    with contextlib.closing(_db()) as db:
        rows = db.execute(
            "SELECT id, folder, mode, workspace, enabled, created_ts FROM watch_rules ORDER BY created_ts DESC, rowid DESC"
        ).fetchall()
    return [
        {
            "id": r[0],
            "folder": r[1],
            "mode": r[2],
            "workspace": r[3],
            "enabled": bool(r[4]),
            "created_ts": r[5],
        }
        for r in rows
    ]


def remove_watch_rule(rule_id: str) -> bool:
    rid = str(rule_id or "").strip()
    if not rid:
        return False
    with contextlib.closing(_db()) as db:
        cur = db.execute("DELETE FROM watch_rules WHERE id=?", (rid,))
        db.execute("DELETE FROM watch_seen WHERE rule_id=?", (rid,))
        db.commit()
        ok = cur.rowcount > 0
    if ok:
        workflows.record_audit("watcher", "rule_removed", rid, f"Klasör izleme kuralı kaldırıldı: {rid}", status="ok")
    return ok


def _extract_tax_ids(text: str) -> list[str]:
    seen = []
    for raw in _TAX_ID_RE.findall(text or ""):
        ok, clean, _kind = workflows.validate_tax_id(raw)
        if ok and clean not in seen:
            seen.append(clean)
    return seen


def _extract_amounts(text: str) -> list[str]:
    seen = []
    for m in _AMOUNT_RE.findall(text or ""):
        val = " ".join(m.split())
        if val and val not in seen:
            seen.append(val)
    return seen


def _is_supported_watch_file(mode: str, fp: Path) -> bool:
    ext = fp.suffix.lower()
    if mode in ("rag_index", "invoice_scan"):
        return ext in _WATCH_DOC_EXTS
    if mode == "audio_transcribe":
        return ext in _WATCH_AUDIO_EXTS
    return False


def _is_watch_link(p: Path) -> bool:
    if p.is_symlink():
        return True
    is_junc = getattr(os.path, "isjunction", None)
    return bool(callable(is_junc) and is_junc(str(p)))


def _iter_watch_files(folder: Path) -> list[Path]:
    files: list[Path] = []
    if _is_watch_link(folder):
        return files
    try:
        root_res = folder.resolve()
        top_entries = sorted(folder.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return files
    skip_dirs = getattr(docs, "SKIP_DIRS", ())
    for entry in top_entries:
        if entry.name.startswith(".") or docs._is_secret(entry) or _is_watch_link(entry):
            continue
        try:
            if not entry.resolve().is_relative_to(root_res):
                continue
        except OSError:
            continue
        if entry.is_file():
            files.append(entry)
        elif entry.is_dir():
            if entry.name.lower() in skip_dirs:
                continue
            try:
                sub_entries = sorted(entry.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                continue
            for sub in sub_entries:
                if sub.name.startswith(".") or docs._is_secret(sub) or _is_watch_link(sub):
                    continue
                try:
                    if not sub.resolve().is_relative_to(root_res):
                        continue
                except OSError:
                    continue
                if sub.is_file():
                    files.append(sub)
    return files


def _process_watch_file(rule: dict, fp: Path) -> dict:
    mode = rule["mode"]
    ws = rule["workspace"]
    if mode == "rag_index":
        info = _rag_index_file(str(fp), title=fp.name, workspace=ws, allow_any_path=True)
        return {"doc_id": info.get("doc_id", ""), "chunks": info.get("chunks", 0)}
    if mode == "audio_transcribe":
        res = transcribe_audio_file(str(fp), title=fp.name, workspace=ws)
        return {"doc_id": res.get("doc_id", ""), "chunks": res.get("chunks", 0), "actions": res.get("actions", {})}
    if mode == "invoice_scan":
        info = _rag_index_file(str(fp), title=fp.name, workspace=ws, allow_any_path=True)
        try:
            text = rag.extract_file_text(fp, allow_any_path=True)
        except TypeError:
            try:
                text = rag.extract_file_text(fp)
            except Exception:
                text = ""
        except Exception:
            text = ""
        tax_ids = _extract_tax_ids(text)
        amounts = _extract_amounts(text)
        workflows.record_audit(
            "watcher",
            "invoice_candidate",
            fp.name,
            f"Fatura adayı tarandı: {fp.name} (VKN/TCKN: {', '.join(tax_ids) or '-'}, Tutar: {', '.join(amounts) or '-'})",
            details={
                "rule_id": rule["id"],
                "file": str(fp),
                "doc_id": info.get("doc_id", ""),
                "tax_ids": tax_ids,
                "amounts": amounts,
            },
            status="candidate",
        )
        notice = (
            f"İzlenen klasörde fatura adayı bulundu ({fp.name}). "
            f"VKN/TCKN: {', '.join(tax_ids) or 'belirtilmedi'} | Tutar: {', '.join(amounts) or 'belirtilmedi'}. "
            f"Otomatik onay yapılmadı; taslak açmak için draft_invoice kullanabilirsiniz."
        )
        _emit_notice(notice)
        try:
            import channels
            if hasattr(channels, "notify_owner"):
                channels.notify_owner(notice)
        except Exception:
            pass
        return {"doc_id": info.get("doc_id", ""), "tax_ids": tax_ids, "amounts": amounts}
    raise ValueError(f"Desteklenmeyen mod: {mode}")


def scan_watch_rules_once(rule_id: str = "") -> list[dict]:
    rid_filter = str(rule_id or "").strip()
    with contextlib.closing(_db()) as db:
        if rid_filter:
            rows = db.execute(
                "SELECT id, folder, mode, workspace, enabled, created_ts FROM watch_rules WHERE enabled=1 AND id=?",
                (rid_filter,),
            ).fetchall()
        else:
            rows = db.execute(
                "SELECT id, folder, mode, workspace, enabled, created_ts FROM watch_rules WHERE enabled=1"
            ).fetchall()

    rules = [
        {"id": r[0], "folder": r[1], "mode": r[2], "workspace": r[3], "enabled": bool(r[4]), "created_ts": r[5]}
        for r in rows
    ]
    results = []
    for rule in rules:
        folder = Path(rule["folder"])
        if not folder.is_dir():
            continue
        entries = _iter_watch_files(folder)

        for fp in entries:
            if not _is_supported_watch_file(rule["mode"], fp):
                continue
            try:
                if fp.stat().st_size > MAX_WATCH_FILE_BYTES:
                    continue
                sha = _sha256_file(fp)
            except OSError:
                continue

            rel = fp.relative_to(folder).as_posix()
            err_marker = f"error:{sha}"
            with contextlib.closing(_db()) as db:
                seen = db.execute(
                    "SELECT sha256 FROM watch_seen WHERE rule_id=? AND rel_path=?",
                    (rule["id"], rel),
                ).fetchone()
            if seen and seen[0] in (sha, err_marker):
                continue

            try:
                outcome = _process_watch_file(rule, fp)
            except Exception as e:
                workflows.record_audit(
                    "watcher",
                    "scan_error",
                    rel,
                    f"Dosya işlenemedi ({rule['mode']}): {e}",
                    details={"rule_id": rule["id"], "file": str(fp)},
                    status="error",
                )
                now = datetime.now().isoformat(timespec="seconds")
                with contextlib.closing(_db()) as db:
                    db.execute(
                        "INSERT OR REPLACE INTO watch_seen (rule_id, rel_path, sha256, processed_ts) VALUES (?, ?, ?, ?)",
                        (rule["id"], rel, err_marker, now),
                    )
                    db.commit()
                continue

            now = datetime.now().isoformat(timespec="seconds")
            with contextlib.closing(_db()) as db:
                db.execute(
                    "INSERT OR REPLACE INTO watch_seen (rule_id, rel_path, sha256, processed_ts) VALUES (?, ?, ?, ?)",
                    (rule["id"], rel, sha, now),
                )
                db.commit()
            results.append({
                "rule_id": rule["id"],
                "mode": rule["mode"],
                "workspace": rule["workspace"],
                "file": str(fp),
                "rel_path": rel,
                "sha256": sha,
                "processed_ts": now,
                **outcome,
            })
    return results


def start_watcher(interval: float = 15.0):
    """Etkin izleme kuralları için idempotent arka plan iş parçacığını başlatır."""
    global _watcher_started, _watcher_thread
    with _watcher_lock:
        if _watcher_started:
            return
        _watcher_started = True
        _watch_stop.clear()
    sleep_sec = max(0.5, float(interval or 15.0))

    def _loop():
        while not _watch_stop.wait(sleep_sec):
            try:
                scan_watch_rules_once()
            except Exception:
                pass

    t = threading.Thread(target=_loop, name="friday-watcher", daemon=True)
    with _watcher_lock:
        _watcher_thread = t
    t.start()


def stop_watcher(timeout: float = 2.0):
    """Arka plan klasör izleyici iş parçacığını durdurur."""
    global _watcher_started, _watcher_thread
    with _watcher_lock:
        _watch_stop.set()
        t = _watcher_thread
        _watcher_started = False
        _watcher_thread = None
    if t is not None and t.is_alive() and t is not threading.current_thread():
        t.join(timeout=timeout)


# --- Anlık Yedekleme / Tek Tık Geri Yükleme (Snapshots / Undo) ---
def _has_symlink_or_junction(p: Path) -> bool:
    is_junc = getattr(os.path, "isjunction", None)
    for node in (p, *p.parents):
        if node.is_symlink():
            return True
        if callable(is_junc) and is_junc(str(node)):
            return True
    return False


def create_snapshot(path: str, note: str = "") -> dict:
    raw = str(path or "").strip()
    if not raw:
        raise ValueError("Yedeklenecek dosya yolu gerekli.")
    raw_path = Path(os.path.expandvars(os.path.expanduser(raw.strip('"'))))
    p = _resolve_path(raw)
    if docs._is_secret(raw_path) or docs._is_secret(p):
        raise ValueError("Gizli bilgi içerebilen dosya yedeklenemez.")
    if not p.is_file():
        raise ValueError(f"Dosya bulunamadı: {p}")

    snap_id = "snap_" + uuid.uuid4().hex[:10]
    now = datetime.now().isoformat(timespec="seconds")
    sha = _sha256_file(p)
    size = p.stat().st_size
    clean_note = " ".join(str(note or "").split())[:200]
    backup_path = SNAPSHOTS_DIR / snap_id / p.name
    backup_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(p, backup_path)

    with contextlib.closing(_db()) as db:
        db.execute(
            "INSERT INTO file_snapshots (id, ts, orig_path, backup_path, sha256, size, note, restored_ts) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, '')",
            (snap_id, now, str(p), str(backup_path), sha, size, clean_note),
        )
        db.commit()

    workflows.record_audit(
        "snapshot",
        "created",
        snap_id,
        f"Dosya yedeği alındı: {p.name}",
        details={"orig_path": str(p), "backup_path": str(backup_path), "sha256": sha, "size": size, "note": clean_note},
        status="ok",
    )
    return {
        "id": snap_id,
        "ts": now,
        "orig_path": str(p),
        "backup_path": str(backup_path),
        "sha256": sha,
        "size": size,
        "note": clean_note,
        "restored_ts": "",
    }


def list_snapshots(limit: int = 30) -> list[dict]:
    lim = max(1, min(200, int(limit or 30)))
    with contextlib.closing(_db()) as db:
        rows = db.execute(
            "SELECT id, ts, orig_path, backup_path, sha256, size, note, restored_ts "
            "FROM file_snapshots ORDER BY ts DESC, rowid DESC LIMIT ?",
            (lim,),
        ).fetchall()
    return [
        {
            "id": r[0],
            "ts": r[1],
            "orig_path": r[2],
            "backup_path": r[3],
            "sha256": r[4],
            "size": r[5],
            "note": r[6],
            "restored_ts": r[7],
        }
        for r in rows
    ]


def restore_snapshot(snap_id: str) -> dict:
    sid = str(snap_id or "").strip()
    if not sid:
        raise ValueError("Yedek kimliği gerekli.")
    with contextlib.closing(_db()) as db:
        row = db.execute(
            "SELECT id, ts, orig_path, backup_path, sha256, size, note, restored_ts "
            "FROM file_snapshots WHERE id=?",
            (sid,),
        ).fetchone()
    if not row:
        raise ValueError(f"Yedek bulunamadı: {sid}")

    orig_path = Path(row[2])
    backup_path = Path(row[3])
    if not backup_path.is_file():
        raise ValueError(f"Yedek dosyası diskte bulunamadı: {backup_path}")
    if _has_symlink_or_junction(orig_path):
        raise ValueError(f"Sembolik bağlantı hedefine geri yükleme engellendi: {orig_path}")
    if orig_path.exists():
        expected_target = orig_path.parent.resolve() / orig_path.name
        if os.path.normcase(str(orig_path.resolve())) != os.path.normcase(str(expected_target)):
            raise ValueError(f"Sembolik bağlantı hedefine geri yükleme engellendi: {orig_path}")
    if docs._is_secret(orig_path) or docs._is_secret(orig_path.resolve()):
        raise ValueError(f"Gizli bilgi içerebilen hedefe geri yükleme engellendi: {orig_path}")

    orig_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(backup_path, orig_path)
    now = datetime.now().isoformat(timespec="seconds")

    with contextlib.closing(_db()) as db:
        db.execute("UPDATE file_snapshots SET restored_ts=? WHERE id=?", (now, sid))
        db.commit()

    workflows.record_audit(
        "snapshot",
        "restored",
        sid,
        f"Yedek geri yüklendi: {orig_path.name}",
        details={"orig_path": str(orig_path), "backup_path": str(backup_path), "restored_ts": now},
        status="ok",
    )
    return {
        "ok": True,
        "id": row[0],
        "ts": row[1],
        "orig_path": str(orig_path),
        "backup_path": str(backup_path),
        "sha256": row[4],
        "size": row[5],
        "note": row[6],
        "restored_ts": now,
    }


# --- Toplantı Ses Dökümü ve Aksiyon Çıkarımı ---
def extract_meeting_actions(transcript: str) -> dict:
    text = str(transcript or "").strip()
    decisions: list[str] = []
    actions: list[str] = []
    amounts = _extract_amounts(text)
    tax_ids = _extract_tax_ids(text)

    if text:
        chunks = [seg.strip() for seg in re.split(r"[\r\n]+|(?<=[.!?])\s+", text) if seg.strip()]
        for seg in chunks:
            folded = rag.fold_tr(seg)
            clean_seg = " ".join(seg.split())[:240]
            if any(kw in folded for kw in _DECISION_KW) and clean_seg not in decisions:
                decisions.append(clean_seg)
            if any(kw in folded for kw in _ACTION_KW) and clean_seg not in actions:
                actions.append(clean_seg)

    return {
        "decisions": decisions,
        "actions": actions,
        "amounts": amounts,
        "tax_ids": tax_ids,
    }


def _get_whisper_model():
    global _whisper_model
    with _whisper_lock:
        if _whisper_model is not None:
            return _whisper_model
        voice_mod = sys.modules.get("voice")
        if voice_mod is None:
            try:
                import voice as voice_mod
            except Exception:
                voice_mod = None
        if voice_mod is not None:
            loaded = getattr(voice_mod, "_whisper", None)
            if loaded is not None:
                return loaded() if callable(loaded) else loaded
        try:
            from faster_whisper import WhisperModel
        except ImportError as e:
            raise RuntimeError("faster_whisper kurulu değil; ses dökümü yapılamıyor.") from e
        model_name = os.environ.get("FRIDAY_WHISPER", "small").strip() or "small"
        _whisper_model = WhisperModel(model_name, device="cpu", compute_type="int8")
        return _whisper_model


def _decode_audio_to_float32(path: Path):
    import numpy as np

    if path.suffix.lower() == ".wav":
        try:
            with wave.open(str(path), "rb") as wf:
                if wf.getcomptype() == "NONE":
                    nch = wf.getnchannels()
                    sw = wf.getsampwidth()
                    rate = wf.getframerate()
                    nframes = wf.getnframes()
                    if sw in (1, 2, 3, 4) and nch >= 1 and rate > 0:
                        raw = wf.readframes(nframes)
                        if not raw or nframes == 0:
                            return np.zeros(0, dtype=np.float32)
                        if sw == 1:
                            arr = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
                        elif sw == 2:
                            arr = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
                        elif sw == 3:
                            b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3)
                            i32 = (
                                b[:, 0].astype(np.int32)
                                | (b[:, 1].astype(np.int32) << 8)
                                | (b[:, 2].astype(np.int8).astype(np.int32) << 16)
                            )
                            arr = i32.astype(np.float32) / 8388608.0
                        else:
                            arr = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
                        if nch > 1:
                            arr = arr.reshape(-1, nch).mean(axis=1)
                        if rate != 16000 and len(arr) > 0:
                            target_len = max(1, int(round(len(arr) * 16000 / rate)))
                            x_old = np.linspace(0.0, 1.0, num=len(arr), endpoint=False)
                            x_new = np.linspace(0.0, 1.0, num=target_len, endpoint=False)
                            arr = np.interp(x_new, x_old, arr).astype(np.float32)
                        return np.ascontiguousarray(arr, dtype=np.float32)
        except (wave.Error, EOFError, ValueError):
            pass

    try:
        import av
    except ImportError as e:
        raise RuntimeError("Ses dosyası çözümlenemedi: av (PyAV) kurulu değil.") from e

    with av.open(str(path), mode="r") as container:
        resampler = av.AudioResampler(format="flt", layout="mono", rate=16000)
        chunks = []
        for frame in container.decode(audio=0):
            for rf in resampler.resample(frame):
                chunks.append(rf.to_ndarray().reshape(-1))
        for rf in resampler.resample(None):
            chunks.append(rf.to_ndarray().reshape(-1))
        if not chunks:
            return np.zeros(0, dtype=np.float32)
        return np.ascontiguousarray(np.concatenate(chunks), dtype=np.float32)


def transcribe_audio_file(path: str, title: str = "", workspace: str = "") -> dict:
    raw = str(path or "").strip()
    if not raw:
        raise ValueError("Ses dosyası yolu gerekli.")
    p = _resolve_path(raw)
    if not p.is_file():
        raise ValueError(f"Ses dosyası bulunamadı: {p}")

    if callable(TRANSCRIBE_FN):
        transcript = str(TRANSCRIBE_FN(p) or "").strip()
    else:
        audio_np = _decode_audio_to_float32(p)
        if len(audio_np) == 0:
            raise ValueError("Ses dosyası boş.")
        model = _get_whisper_model()
        segments, _info = model.transcribe(audio_np, language="tr")
        transcript = " ".join(s.text.strip() for s in segments if getattr(s, "text", "").strip()).strip()

    if not transcript:
        raise ValueError("Ses dosyasından metin çıkarılamadı.")

    extracted = extract_meeting_actions(transcript)
    clean_title = " ".join(str(title or p.stem).split())[:120] or p.name
    ws_raw = str(workspace or "").strip()
    if ws_raw:
        ws = _norm_workspace(ws_raw)
    elif skills is not None and hasattr(skills, "get_active_workspace"):
        ws = _norm_workspace(skills.get_active_workspace())
    else:
        ws = "genel"

    summary_lines = [f"# {clean_title}", "", "## Döküm", transcript]
    if extracted["decisions"]:
        summary_lines += ["", "## Kararlar"] + [f"- {d}" for d in extracted["decisions"]]
    if extracted["actions"]:
        summary_lines += ["", "## Aksiyonlar"] + [f"- {a}" for a in extracted["actions"]]
    if extracted["amounts"]:
        summary_lines += ["", f"Tutarlar: {', '.join(extracted['amounts'])}"]
    if extracted["tax_ids"]:
        summary_lines += ["", f"VKN/TCKN: {', '.join(extracted['tax_ids'])}"]

    rag_info = _rag_index_text(
        "\n".join(summary_lines),
        title=clean_title,
        source="toplanti",
        path=str(p),
        workspace=ws,
    )

    workflows.record_audit(
        "meeting",
        "transcribed",
        clean_title,
        f"Toplantı dökümü oluşturuldu ve indekslendi: {clean_title} ({rag_info['chunks']} parça)",
        details={
            "path": str(p),
            "workspace": ws,
            "doc_id": rag_info["doc_id"],
            "actions": extracted,
        },
        status="ok",
    )
    return {
        "title": clean_title,
        "transcript": transcript,
        "actions": extracted,
        "doc_id": rag_info["doc_id"],
        "chunks": rag_info["chunks"],
    }


# --- ROI Özeti & Muhasebe CSV Dışa Aktarımı ---
def _safe_query_one(db_path, sql: str, params=(), default=0):
    p = Path(str(db_path))
    if str(db_path) != ":memory:" and not p.exists():
        return default
    try:
        with contextlib.closing(sqlite3.connect(db_path)) as db:
            db.execute("PRAGMA busy_timeout=3000")
            row = db.execute(sql, params).fetchone()
            return row[0] if row and row[0] is not None else default
    except sqlite3.Error:
        return default


def _safe_query_all(db_path, sql: str, params=()) -> list:
    p = Path(str(db_path))
    if str(db_path) != ":memory:" and not p.exists():
        return []
    try:
        with contextlib.closing(sqlite3.connect(db_path)) as db:
            db.execute("PRAGMA busy_timeout=3000")
            return db.execute(sql, params).fetchall()
    except sqlite3.Error:
        return []


def roi_summary() -> dict:
    docs_indexed = int(_safe_query_one(rag.DB_PATH, "SELECT COUNT(*) FROM rag_docs", default=0))
    invoices_draft = int(_safe_query_one(
        workflows.DB_PATH, "SELECT COUNT(*) FROM invoice_drafts WHERE status='draft'", default=0
    ))
    invoices_approved = int(_safe_query_one(
        workflows.DB_PATH, "SELECT COUNT(*) FROM invoice_drafts WHERE status='approved'", default=0
    ))
    total_rows = _safe_query_all(
        workflows.DB_PATH,
        "SELECT total FROM invoice_drafts WHERE status='approved' AND UPPER(currency) IN ('TRY', 'TL')",
    )
    approved_sum = _ZERO
    for (val,) in total_rows:
        try:
            approved_sum += Decimal(str(val).replace(",", ".").strip())
        except (InvalidOperation, AttributeError, ValueError):
            pass
    approved_total_try = str(approved_sum.quantize(_CENT, rounding=ROUND_HALF_UP))

    workflows_count = int(_safe_query_one(workflows.DB_PATH, "SELECT COUNT(*) FROM workflows", default=0))
    audit_events = int(_safe_query_one(workflows.DB_PATH, "SELECT COUNT(*) FROM audit_log", default=0))

    with contextlib.closing(_db()) as db:
        snapshots_count = int(db.execute("SELECT COUNT(*) FROM file_snapshots").fetchone()[0])
        watch_rules_count = int(db.execute("SELECT COUNT(*) FROM watch_rules").fetchone()[0])

    est_minutes_saved = (
        docs_indexed * 3
        + (invoices_draft + invoices_approved) * 12
        + workflows_count * 10
        + snapshots_count * 5
        + audit_events
    )
    return {
        "docs_indexed": docs_indexed,
        "invoices_draft": invoices_draft,
        "invoices_approved": invoices_approved,
        "approved_total_try": approved_total_try,
        "workflows_count": workflows_count,
        "audit_events": audit_events,
        "snapshots_count": snapshots_count,
        "watch_rules_count": watch_rules_count,
        "est_minutes_saved": int(est_minutes_saved),
    }


def _csv_safe(val) -> str:
    s = "" if val is None else str(val)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r", "\n"):
        return "'" + s
    return s


def export_invoices_csv(status: str = "approved") -> dict:
    st = str(status or "").strip().lower()
    if st and st not in ("all", "tumu", "tümü"):
        rows = _safe_query_all(
            workflows.DB_PATH,
            "SELECT id, ts, approved_ts, customer, tax_id, subtotal, vat_rate, vat_amount, "
            "total, currency, status, source_ref FROM invoice_drafts WHERE status=? ORDER BY ts DESC",
            (st,),
        )
    else:
        rows = _safe_query_all(
            workflows.DB_PATH,
            "SELECT id, ts, approved_ts, customer, tax_id, subtotal, vat_rate, vat_amount, "
            "total, currency, status, source_ref FROM invoice_drafts ORDER BY ts DESC",
        )

    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = EXPORTS_DIR / f"muhasebe_ozet_{ts}.csv"
    idx = 2
    while out_path.exists():
        out_path = EXPORTS_DIR / f"muhasebe_ozet_{ts}_{idx}.csv"
        idx += 1
    header = [
        "id", "tarih", "onay_tarihi", "musteri", "vkn_tckn",
        "ara_toplam", "kdv_orani", "kdv_tutari", "genel_toplam",
        "para_birimi", "durum", "kaynak",
    ]
    safe_rows = [[_csv_safe(cell) for cell in row] for row in rows]
    with open(out_path, "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(safe_rows)

    workflows.record_audit(
        "accounting",
        "csv_exported",
        out_path.name,
        f"Muhasebe CSV dışa aktarıldı: {len(rows)} satır (durum={st or 'tümü'})",
        details={"path": str(out_path), "count": len(rows), "status": st},
        status="ok",
    )
    return {"ok": True, "path": str(out_path), "count": len(rows)}


# --- FRIDAY Araçları (8 adet) ---
def watch_add(folder: str, mode: str = "rag_index", workspace: str = "genel") -> str:
    """Bir klasörü belirtilen modda (rag_index, audio_transcribe, invoice_scan) otomatik izlemeye alır."""
    try:
        rule = add_watch_rule(folder, mode=mode, workspace=workspace)
        return (
            f"Klasör izleme eklendi: {rule['id']} | {rule['folder']} | "
            f"mod={rule['mode']} | çalışma alanı={rule['workspace']}"
        )
    except Exception as e:
        return f"Hata: {e}"


def watch_list() -> str:
    """Kayıtlı klasör izleme kurallarını listeler."""
    rules = list_watch_rules()
    if not rules:
        return "Kayıtlı klasör izleme kuralı yok."
    return "\n".join(
        f"- [{r['id']}] {r['folder']} · mod: {r['mode']} · alan: {r['workspace']} · "
        f"{'açık' if r['enabled'] else 'kapalı'}"
        for r in rules
    )


def watch_remove(rule_id: str) -> str:
    """Kayıtlı bir klasör izleme kuralını kaldırır."""
    return "İzleme kuralı kaldırıldı." if remove_watch_rule(rule_id) else f"İzleme kuralı bulunamadı: {rule_id}"


def snapshot_file(path: str, note: str = "") -> str:
    """Bir dosyanın geri yüklenebilir anlık yedeğini alır."""
    try:
        snap = create_snapshot(path, note=note)
        return f"Anlık yedek alındı: {snap['id']} | {Path(snap['orig_path']).name} ({snap['size']} bayt)"
    except Exception as e:
        return f"Hata: {e}"


def snapshot_restore(snap_id: str) -> str:
    """Daha önce alınan anlık yedeği tek tıkla özgün konumuna geri yükler."""
    try:
        res = restore_snapshot(snap_id)
        return f"Yedek geri yüklendi: {res['id']} -> {res['orig_path']}"
    except Exception as e:
        return f"Hata: {e}"


def snapshot_list() -> str:
    """Alınmış dosya anlık yedeklerini listeler."""
    items = list_snapshots(30)
    if not items:
        return "Henüz alınmış anlık dosya yedeği yok."
    return "\n".join(
        f"- [{s['id']}] {Path(s['orig_path']).name} ({s['size']} bayt) · {s['ts'].replace('T', ' ')}"
        + (f" · not: {s['note']}" if s["note"] else "")
        + (f" · geri yüklendi: {s['restored_ts']}" if s["restored_ts"] else "")
        for s in items
    )


def export_accounting_csv(status: str = "approved") -> str:
    """Faturaları muhasebe uyumlu UTF-8-SIG CSV dosyasına dışa aktarır."""
    try:
        res = export_invoices_csv(status=status)
        return f"Muhasebe CSV oluşturuldu: {res['path']} ({res['count']} kayıt)"
    except Exception as e:
        return f"Hata: {e}"


def transcribe_meeting(path: str, title: str = "") -> str:
    """Toplantı ses kaydının dökümünü çıkarır, karar/aksiyon/tutarları ayıklar ve bilgi bankasına ekler."""
    try:
        res = transcribe_audio_file(path, title=title)
        act = res["actions"]
        return (
            f"Toplantı dökümü tamamlandı: {res['title']} (belge={res['doc_id']}, {res['chunks']} parça) | "
            f"Karar: {len(act['decisions'])}, Aksiyon: {len(act['actions'])}, "
            f"Tutar: {len(act['amounts'])}, VKN/TCKN: {len(act['tax_ids'])}"
        )
    except Exception as e:
        return f"Hata: {e}"


TOOLS = {
    f.__name__: f
    for f in (
        watch_add,
        watch_list,
        watch_remove,
        snapshot_file,
        snapshot_restore,
        snapshot_list,
        export_accounting_csv,
        transcribe_meeting,
    )
}

TOOL_SPECS = [
    {"type": "function", "function": {
        "name": "watch_add",
        "description": "Bir klasörü otomatik izlemeye al (rag_index, audio_transcribe veya invoice_scan)",
        "parameters": {"type": "object", "properties": {
            "folder": {"type": "string", "description": "İzlenecek klasör yolu"},
            "mode": {"type": "string", "description": "İzleme modu: rag_index, audio_transcribe veya invoice_scan"},
            "workspace": {"type": "string", "description": "Hedef çalışma alanı (varsayılan genel)"}},
            "required": ["folder"]},
    }},
    {"type": "function", "function": {
        "name": "watch_list",
        "description": "Tanımlı klasör izleme kurallarını listele",
        "parameters": {"type": "object", "properties": {}},
    }},
    {"type": "function", "function": {
        "name": "watch_remove",
        "description": "Kimliğine göre bir klasör izleme kuralını kaldır",
        "parameters": {"type": "object", "properties": {
            "rule_id": {"type": "string", "description": "Kaldırılacak izleme kuralı kimliği"}},
            "required": ["rule_id"]},
    }},
    {"type": "function", "function": {
        "name": "snapshot_file",
        "description": "Düzenleme öncesi bir dosyanın geri yüklenebilir anlık yedeğini al",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "Yedeklenecek dosya yolu"},
            "note": {"type": "string", "description": "İsteğe bağlı yedek notu"}},
            "required": ["path"]},
    }},
    {"type": "function", "function": {
        "name": "snapshot_restore",
        "description": "Alınmış anlık yedeği özgün dosya yoluna tek tıkla geri yükle",
        "parameters": {"type": "object", "properties": {
            "snap_id": {"type": "string", "description": "Geri yüklenecek yedek kimliği"}},
            "required": ["snap_id"]},
    }},
    {"type": "function", "function": {
        "name": "snapshot_list",
        "description": "Kayıtlı dosya anlık yedeklerini listele",
        "parameters": {"type": "object", "properties": {}},
    }},
    {"type": "function", "function": {
        "name": "export_accounting_csv",
        "description": "Fatura kayıtlarını muhasebe için UTF-8-SIG CSV dosyasına aktar",
        "parameters": {"type": "object", "properties": {
            "status": {"type": "string", "description": "Filtrelenecek fatura durumu (varsayılan approved)"}},
        },
    }},
    {"type": "function", "function": {
        "name": "transcribe_meeting",
        "description": "Toplantı ses kaydını yazıya dök, karar/aksiyon/tutarları çıkar ve bilgi bankasına ekle",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "Ses dosyası yolu (.wav, .mp3, .m4a vb.)"},
            "title": {"type": "string", "description": "İsteğe bağlı toplantı başlığı"}},
            "required": ["path"]},
    }},
]
