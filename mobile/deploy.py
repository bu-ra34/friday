"""FRIDAY mobile'ı PC'den telefona (Termux sshd) kopyalar. PC'de çalışır.
  python deploy.py --key C:\\yol\\anahtar [--host 192.168.1.184] [--port 8022] [--user u0_a123] [--tokens] [--facts] [--bridge] [--dry-run]
Ortam: FRIDAY_PHONE_HOST / FRIDAY_PHONE_PORT / FRIDAY_PHONE_USER / FRIDAY_PHONE_KEY.
Tokenlar (spotify_token.json, google_token.json, credentials.json) yalnızca --tokens verilirse kopyalanır, okunmaz.
--facts: memory.db salt-okunur açılır, sadece facts tablosu geçici bir SQLite'a yazılıp ~/friday/pc_facts.db olarak gider
(telefonda core.import_facts(pc_db_path) ile alınır).
--bridge: PC köprüsünün gizli anahtarını (bridge_secret.txt, `python bridge.py --init` üretir) okumadan kopyalar."""
import argparse
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent          # mobile/
ROOT = HERE.parent                              # friday/
REMOTE = "friday"                               # uzak ev dizinine göre: ~/friday
SHARED = ["ui.py", "spotify.py", "gmail.py", "reminders.py"]
TOKENS = ["spotify_token.json", "google_token.json", "credentials.json"]
BRIDGE_SECRET = "bridge_secret.txt"


def plan(tokens=False, mobile=HERE, root=ROOT, bridge=False):
    """[(yerel yol, uzak göreli yol)] — var olmayanlar da listelenir, kopyalarken atlanır."""
    files = [(p, f"{REMOTE}/{p.name}") for p in sorted(mobile.glob("*.py")) if p.name != "deploy.py"]
    files.append((mobile / "brain.sh", f"{REMOTE}/brain.sh"))
    files.append((mobile / "boot_bridge.sh", f"{REMOTE}/boot_bridge.sh"))
    files += [(root / n, f"{REMOTE}/{n}") for n in SHARED]
    files.append((root / "ui" / "index.html", f"{REMOTE}/ui/index.html"))
    for p in sorted((mobile / "pwa").glob("*")):
        if p.is_file():
            files.append((p, f"{REMOTE}/pwa/{p.name}"))
    if tokens:
        files += [(root / n, f"{REMOTE}/{n}") for n in TOKENS]
    if bridge:
        files.append((root / BRIDGE_SECRET, f"{REMOTE}/{BRIDGE_SECRET}"))
    return files


def export_facts(src_db, out_db):
    """src_db'yi SALT-OKUNUR açar; facts tablosunu (aynı şema + indeksler) out_db'ye yazar. Satır sayısını döndürür."""
    src = sqlite3.connect(Path(src_db).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        ddl = [r[0] for r in src.execute("SELECT sql FROM sqlite_master WHERE tbl_name='facts' AND sql IS NOT NULL "
                                         "ORDER BY type='index'")]
        if not ddl:
            raise RuntimeError("memory.db'de facts tablosu yok")
        cur = src.execute("SELECT * FROM facts")
        cols = len(cur.description)
        rows = cur.fetchall()
    finally:
        src.close()
    Path(out_db).unlink(missing_ok=True)
    out = sqlite3.connect(out_db)
    try:
        for s in ddl:
            out.execute(s)
        out.executemany(f"INSERT INTO facts VALUES ({','.join('?' * cols)})", rows)
        out.commit()
    finally:
        out.close()
    return len(rows)


def _ssh_opts(a, port_flag):
    return ["-i", a.key, port_flag, str(a.port), "-o", "BatchMode=yes", "-o", "ConnectTimeout=10"] + (
        ["-o", f"UserKnownHostsFile={os.environ['FRIDAY_PHONE_KNOWN_HOSTS']}"]
        if os.environ.get("FRIDAY_PHONE_KNOWN_HOSTS") else [])  # telefonun anahtarı ayrı dosyada tutulabilir


def _target(a):
    return f"{a.user}@{a.host}" if a.user else a.host


def main(argv=None):
    ap = argparse.ArgumentParser(description="FRIDAY mobile'ı telefona kopyala")
    ap.add_argument("--host", default=os.environ.get("FRIDAY_PHONE_HOST", "192.168.1.184"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("FRIDAY_PHONE_PORT", 8022)))
    ap.add_argument("--user", default=os.environ.get("FRIDAY_PHONE_USER", ""))
    ap.add_argument("--key", default=os.environ.get("FRIDAY_PHONE_KEY"), help="SSH özel anahtar dosyası (zorunlu)")
    ap.add_argument("--tokens", action="store_true", help="token/kimlik dosyalarını da kopyala")
    ap.add_argument("--facts", action="store_true", help="memory.db'deki facts tablosunu pc_facts.db olarak gönder")
    ap.add_argument("--bridge", action="store_true", help="köprü gizli anahtarını (bridge_secret.txt) kopyala")
    ap.add_argument("--boot", action="store_true", help="Termux:Boot otomatik başlangıç betiğini (~/.termux/boot/friday-bridge.sh) kur")
    ap.add_argument("--dry-run", action="store_true", help="sadece ne kopyalanacağını yaz")
    a = ap.parse_args(argv)
    if not a.key:
        ap.error("--key zorunlu (SSH özel anahtar dosyası)")

    files = plan(a.tokens, bridge=a.bridge)
    present = [(l, r) for l, r in files if l.exists()]
    for l, r in files:
        print(f"{'  ' if l.exists() else '! '}{l.relative_to(ROOT)} -> ~/{r}" + ("" if l.exists() else "  (yok, atlanacak)"))
    if a.facts:
        print(f"  memory.db (salt-okunur, sadece facts) -> ~/{REMOTE}/pc_facts.db")
    print(f"Hedef: {_target(a)}:{a.port}  anahtar: {a.key}")
    if a.dry_run:
        print("(deneme: hiçbir şey kopyalanmadı)")
        return 0
    if not Path(a.key).is_file():
        print(f"Anahtar dosyası yok: {a.key}")
        return 1
    ssh, scp = shutil.which("ssh"), shutil.which("scp")
    if not (ssh and scp):
        print("ssh/scp bulunamadı (Windows OpenSSH ya da Git Bash gerekli).")
        return 1

    def run(cmd):
        r = subprocess.run(cmd, timeout=300)
        if r.returncode:
            raise SystemExit(f"Başarısız ({r.returncode}): {' '.join(cmd[:1] + cmd[-2:])}")

    t = _target(a)
    run([ssh, *_ssh_opts(a, "-p"), t, f"mkdir -p {REMOTE}/ui {REMOTE}/pwa"])
    by_dir = {}
    for l, r in present:
        by_dir.setdefault(r.rsplit("/", 1)[0], []).append(str(l))
    for d, locals_ in by_dir.items():
        run([scp, *_ssh_opts(a, "-P"), *locals_, f"{t}:{d}/"])
    with tempfile.TemporaryDirectory() as tmp:
        if a.facts:
            out = Path(tmp) / "pc_facts.db"
            n = export_facts(ROOT / "memory.db", out)
            run([scp, *_ssh_opts(a, "-P"), str(out), f"{t}:{REMOTE}/pc_facts.db"])
            print(f"{n} bilgi gönderildi (pc_facts.db).")
    if a.tokens:
        run([ssh, *_ssh_opts(a, "-p"), t, "chmod 600 " + " ".join(f"{REMOTE}/{n}" for n in TOKENS) + " 2>/dev/null; true"])
    if a.bridge:
        run([ssh, *_ssh_opts(a, "-p"), t, f"chmod 600 {REMOTE}/{BRIDGE_SECRET} 2>/dev/null; true"])
    run([ssh, *_ssh_opts(a, "-p"), t, f"sed -i 's/\\r$//' {REMOTE}/boot_bridge.sh 2>/dev/null; chmod +x {REMOTE}/brain.sh {REMOTE}/boot_bridge.sh"])
    if a.bridge or a.boot:
        run([ssh, *_ssh_opts(a, "-p"), t,
             f"mkdir -p ~/.termux/boot && cp ~/{REMOTE}/boot_bridge.sh ~/.termux/boot/friday-bridge.sh && chmod +x ~/.termux/boot/friday-bridge.sh"])
    print(f"Tamam: {len(present)} dosya kopyalandı.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
