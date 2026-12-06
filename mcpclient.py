"""Yerel MCP (Model Context Protocol) istemci motoru (100% Python standart kütüphanesi).

Stdio (JSON-RPC 2.0 satır akışı) ve yerel HTTP (127.0.0.1/localhost) MCP sunucularını keşfeder,
araçlarını FRIDAY'in araç havuzuna bağlar. Güvenlik: varsayılan `trust="ask"` her harici araç
çağrısında kullanıcı onayı (confirm) ister; uzak HTTP sunucuları açıkça izin verilmedikçe reddedilir.
"""
import atexit
import collections
import json
import os
import queue
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
MCP_CONFIG_FILE = BASE / "mcp_servers.json"
SECTION = "mcp"
HINTS = (r"mcp\b|eklenti\w*|entegrasyon\w*|erp\b|crm\b|paraşüt|logo\b|mikro\b|"
         r"qnb\b|efinans|bizimhesap|veritaban\w*")
GUIDE = ("MCP eklentileri: harici sistem araçları (mcp_<sunucu>__<araç>) bağlıdır. "
         "Bağlı sunucuları görmek için mcp_list_servers, yapılandırmayı yenilemek için mcp_reload kullan.")

CONFIRM = lambda kind, text: True  # friday.py başlatırken gerçek confirm() ile bağlar
_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_NOWIN = 0x08000000 if os.name == "nt" else 0


def _clean_ident(name: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(name or "").strip()).strip("_")
    return s or "item"


def _extract_mcp_text(result) -> str:
    if isinstance(result, dict):
        items = result.get("content")
        if isinstance(items, list):
            parts = []
            for it in items:
                if isinstance(it, dict):
                    if it.get("type") == "text" and it.get("text") is not None:
                        parts.append(str(it["text"]))
                    elif it.get("text") is not None:
                        parts.append(str(it["text"]))
                    else:
                        parts.append(json.dumps(it, ensure_ascii=False))
                else:
                    parts.append(str(it))
            text = "\n".join(p for p in parts if p).strip()
            if result.get("isError"):
                return f"Hata (MCP): {text or 'bilinmeyen hata'}"
            if text:
                return text
        if "structuredContent" in result:
            return json.dumps(result["structuredContent"], ensure_ascii=False)
    if result is None:
        return "(boş yanıt)"
    return json.dumps(result, ensure_ascii=False) if isinstance(result, (dict, list)) else str(result)


class _StdioTransport:
    """Alt süreç üzerinde satır-tabanlı JSON-RPC 2.0 MCP bağlantısı."""

    def __init__(self, command: str, args=None, env=None, timeout: float = 20.0):
        self.command = str(command)
        self.args = [str(a) for a in (args or [])]
        self.timeout = float(timeout)
        self._lock = threading.Lock()
        self._seq = 0
        self._q = queue.Queue()
        self._stderr_lines = collections.deque(maxlen=10)
        proc_env = os.environ.copy()
        if isinstance(env, dict):
            for k, v in env.items():
                proc_env[str(k)] = str(v)
        self.proc = subprocess.Popen(
            [self.command, *self.args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(BASE),
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=proc_env,
            creationflags=_NOWIN,
        )
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()
        self._stderr_reader = threading.Thread(target=self._drain_stderr, daemon=True)
        self._stderr_reader.start()

    def _drain_stderr(self):
        try:
            while self.proc.stderr:
                line = self.proc.stderr.readline()
                if not line:
                    break
                s = line.strip()
                if s:
                    self._stderr_lines.append(s[:240])
        except Exception:
            pass

    def _read_loop(self):
        try:
            while self.proc.stdout:
                line = self.proc.stdout.readline()
                if not line:
                    break
                s = line.strip()
                if not s:
                    continue
                try:
                    self._q.put(json.loads(s))
                except json.JSONDecodeError:
                    continue
        except Exception:
            pass
        finally:
            self._q.put(None)

    def notify(self, method: str, params=None):
        if self.proc.poll() is not None or not self.proc.stdin:
            return
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        with self._lock:
            self.proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()

    def request(self, method: str, params=None):
        with self._lock:
            if self.proc.poll() is not None:
                err_tail = " | ".join(self._stderr_lines)
                msg = f"MCP sunucusu kapandı (kod {self.proc.returncode})"
                if err_tail:
                    msg += f": {err_tail[:180]}"
                raise RuntimeError(msg)
            self._seq += 1
            req_id = self._seq
            msg = {"jsonrpc": "2.0", "id": req_id, "method": method}
            if params is not None:
                msg["params"] = params
            self.proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()

            deadline = time.monotonic() + self.timeout
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError(f"MCP '{method}' zaman aşımı ({self.timeout:.0f} sn)")
                try:
                    resp = self._q.get(timeout=left)
                except queue.Empty as e:
                    raise TimeoutError(f"MCP '{method}' zaman aşımı") from e
                if resp is None:
                    err_tail = " | ".join(self._stderr_lines)
                    msg = "MCP sunucu akışı kapandı"
                    if err_tail:
                        msg += f": {err_tail[:180]}"
                    raise RuntimeError(msg)
                if isinstance(resp, dict) and resp.get("id") == req_id:
                    if "error" in resp and resp["error"] is not None:
                        err = resp["error"]
                        detail = err.get("message", err) if isinstance(err, dict) else str(err)
                        raise RuntimeError(f"MCP JSON-RPC hatası: {detail}")
                    return resp.get("result")

    def close(self):
        proc = self.proc
        if proc is None:
            return
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            try:
                if pipe:
                    pipe.close()
            except Exception:
                pass
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


def _validate_http_url(url: str, allow_remote: bool = False) -> str:
    clean_url = str(url or "").strip()
    parsed = urllib.parse.urlsplit(clean_url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"Geçersiz MCP URL: {url}")
    if not allow_remote and parsed.hostname.lower() not in _LOCAL_HOSTS:
        raise ValueError(f"Güvenlik: yalnız yerel MCP adresine (127.0.0.1/localhost) izin verilir ({parsed.hostname})")
    return clean_url


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """HTTP yönlendirmelerinde SSRF (uzak adrese sıçrama) koruması."""

    def __init__(self, allow_remote: bool = False):
        self.allow_remote = bool(allow_remote)

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            _validate_http_url(newurl, allow_remote=self.allow_remote)
        except ValueError as e:
            if fp is not None:
                try:
                    fp.close()
                except Exception:
                    pass
            raise urllib.error.HTTPError(req.full_url, code, str(e), headers, None) from e
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _HttpTransport:
    """Yerel HTTP JSON-RPC 2.0 MCP istemcisi (SSRF korumalı)."""

    def __init__(self, url: str, headers=None, timeout: float = 20.0, allow_remote: bool = False):
        self.allow_remote = bool(allow_remote)
        self.url = _validate_http_url(url, allow_remote=self.allow_remote)
        self.headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if isinstance(headers, dict):
            for k, v in headers.items():
                self.headers[str(k)] = str(v)
        self.timeout = float(timeout)
        self._opener = urllib.request.build_opener(_SafeRedirectHandler(self.allow_remote))
        self._lock = threading.Lock()
        self._seq = 0

    def notify(self, method: str, params=None):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        req = urllib.request.Request(self.url, json.dumps(msg, ensure_ascii=False).encode("utf-8"), self.headers)
        try:
            with self._opener.open(req, timeout=min(5.0, self.timeout)):
                pass
        except Exception:
            pass

    def request(self, method: str, params=None):
        with self._lock:
            self._seq += 1
            req_id = self._seq
            msg = {"jsonrpc": "2.0", "id": req_id, "method": method}
            if params is not None:
                msg["params"] = params
            req = urllib.request.Request(self.url, json.dumps(msg, ensure_ascii=False).encode("utf-8"), self.headers)
            with self._opener.open(req, timeout=self.timeout) as r:
                raw = r.read().decode("utf-8", "replace").strip()
            if not raw:
                return {}
            resp = json.loads(raw)
            if isinstance(resp, dict) and resp.get("error"):
                err = resp["error"]
                detail = err.get("message", err) if isinstance(err, dict) else str(err)
                raise RuntimeError(f"MCP HTTP hatası: {detail}")
            return resp.get("result") if isinstance(resp, dict) else resp

    def close(self):
        pass


class MCPManager:
    """Yapılandırılmış MCP sunucularını ve keşfedilen araçları yönetir."""

    def __init__(self, config_path=None):
        self._config_path = config_path
        self._lock = threading.RLock()
        self._servers = {}  # name -> {"cfg": dict, "transport": obj|None, "tools": list, "error": str, "connected": bool}
        self._tool_index = {}  # full_name -> (server_name, orig_tool_name, spec)

    def config_path(self) -> Path:
        return Path(self._config_path) if self._config_path else MCP_CONFIG_FILE

    def load_config(self) -> dict:
        p = self.config_path()
        if not p.exists():
            return {"servers": {}}
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("servers"), dict):
                return data
        except Exception:
            pass
        return {"servers": {}}

    def save_config(self, cfg: dict):
        p = self.config_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")

    def _disconnect_one(self, name: str):
        info = self._servers.get(name)
        if info and info.get("transport") is not None:
            try:
                info["transport"].close()
            except Exception:
                pass
            info["transport"] = None
            info["connected"] = False

    def disconnect_all(self):
        with self._lock:
            for name in list(self._servers):
                self._disconnect_one(name)
            self._tool_index.clear()

    def connect_server(self, name: str, cfg: dict) -> dict:
        enabled = cfg.get("enabled", True) is not False
        rec = {"cfg": dict(cfg), "transport": None, "tools": [], "error": "", "connected": False}
        with self._lock:
            self._disconnect_one(name)
            self._servers[name] = rec
            self._rebuild_index()
        if not enabled:
            return rec

        tr_kind = str(cfg.get("transport") or ("http" if cfg.get("url") else "stdio")).strip().lower()
        tr = None
        try:
            if tr_kind == "http":
                tr = _HttpTransport(
                    cfg.get("url", ""),
                    headers=cfg.get("headers"),
                    timeout=float(cfg.get("timeout", 20.0)),
                    allow_remote=bool(cfg.get("allow_remote", False)),
                )
            else:
                cmd = str(cfg.get("command") or "").strip()
                if not cmd:
                    raise ValueError("Stdio MCP için 'command' gerekli")
                tr = _StdioTransport(cmd, args=cfg.get("args"), env=cfg.get("env"),
                                     timeout=float(cfg.get("timeout", 20.0)))
            tr.request("initialize", {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "FRIDAY", "version": "2.0"},
            })
            tr.notify("notifications/initialized", {})
            listed = tr.request("tools/list", {}) or {}
            raw_tools = listed.get("tools") or []
            srv_slug = _clean_ident(name)
            tools = []
            for td in raw_tools:
                if not isinstance(td, dict) or not td.get("name"):
                    continue
                orig = str(td["name"])
                full = f"mcp_{srv_slug}__{_clean_ident(orig)}"
                params = td.get("inputSchema")
                if not isinstance(params, dict):
                    params = {"type": "object", "properties": {}}
                desc = str(td.get("description") or orig).strip()
                spec = {
                    "type": "function",
                    "function": {
                        "name": full,
                        "description": f"[MCP:{name}] {desc}"[:500],
                        "parameters": params,
                    },
                }
                tools.append((full, orig, spec))
            rec["transport"] = tr
            rec["tools"] = tools
            rec["connected"] = True
        except Exception as e:
            rec["error"] = str(e)[:240]
            if tr is not None:
                try:
                    tr.close()
                except Exception:
                    pass
            rec["transport"] = None

        with self._lock:
            prev = self._servers.get(name)
            if prev and prev.get("transport") is not None and prev.get("transport") is not rec.get("transport"):
                try:
                    prev["transport"].close()
                except Exception:
                    pass
            self._servers[name] = rec
            self._rebuild_index()
        return rec

    def _rebuild_index(self):
        self._tool_index.clear()
        for srv_name, rec in self._servers.items():
            if rec.get("connected"):
                for full, orig, spec in rec.get("tools", []):
                    self._tool_index[full] = (srv_name, orig, spec)

    def connect_all(self):
        cfg = self.load_config()
        servers = cfg.get("servers") or {}
        with self._lock:
            self.disconnect_all()
            self._servers.clear()
            self._rebuild_index()
        for name, scfg in servers.items():
            if isinstance(scfg, dict):
                self.connect_server(str(name), scfg)

    def reload(self) -> list[dict]:
        self.connect_all()
        return self.list_servers()

    def _sync_stdio_liveness(self, name: str, rec: dict):
        tr = rec.get("transport")
        proc = getattr(tr, "proc", None)
        if tr is not None and proc is not None and proc.poll() is not None:
            if rec.get("connected"):
                rec["connected"] = False
            if not rec.get("error"):
                rec["error"] = f"MCP sunucusu kapandı (kod {proc.returncode})"

    def list_servers(self) -> list[dict]:
        cfg_srvs = (self.load_config().get("servers") or {})
        with self._lock:
            names = list(dict.fromkeys([*cfg_srvs.keys(), *self._servers.keys()]))
            out = []
            for n in names:
                rec = self._servers.get(n) or {}
                if rec:
                    self._sync_stdio_liveness(n, rec)
                c = rec.get("cfg") or cfg_srvs.get(n) or {}
                out.append({
                    "name": n,
                    "transport": str(c.get("transport") or ("http" if c.get("url") else "stdio")).lower(),
                    "command": str(c.get("command") or ""),
                    "args": list(c.get("args") or []),
                    "url": str(c.get("url") or ""),
                    "trust": str(c.get("trust") or "ask"),
                    "enabled": c.get("enabled", True) is not False,
                    "connected": bool(rec.get("connected")),
                    "tool_count": len(rec.get("tools") or []),
                    "tools": [t[0] for t in (rec.get("tools") or [])],
                    "error": str(rec.get("error") or ""),
                })
            return out

    def add_server(self, name: str, transport: str = "stdio", command: str = "",
                   args=None, url: str = "", trust: str = "ask", enabled: bool = True,
                   allow_remote: bool = False) -> dict:
        clean = _clean_ident(name)
        tr_kind = str(transport or "stdio").strip().lower()
        if tr_kind not in ("stdio", "http"):
            raise ValueError("Geçersiz aktarım türü (stdio veya http olmalı)")
        tr_trust = str(trust or "ask").strip().lower()
        if tr_trust not in ("ask", "allow"):
            tr_trust = "ask"
        clean_cmd = str(command or "").strip()
        clean_url = str(url or "").strip()
        if tr_kind == "stdio":
            if not clean_cmd:
                raise ValueError("Stdio MCP için komut gerekli")
        else:
            clean_url = _validate_http_url(clean_url, allow_remote=bool(allow_remote))
        scfg = {
            "transport": tr_kind,
            "command": clean_cmd,
            "args": [str(x) for x in (args or [])],
            "url": clean_url,
            "trust": tr_trust,
            "enabled": bool(enabled),
        }
        if allow_remote:
            scfg["allow_remote"] = True
        with self._lock:
            cfg = self.load_config()
            cfg.setdefault("servers", {})[clean] = scfg
            self.save_config(cfg)
        self.connect_server(clean, scfg)
        return next(s for s in self.list_servers() if s["name"] == clean)

    def toggle_server(self, name: str, enabled: bool) -> dict | None:
        with self._lock:
            cfg = self.load_config()
            srvs = cfg.get("servers") or {}
            if name not in srvs:
                return None
            srvs[name]["enabled"] = bool(enabled)
            self.save_config(cfg)
            scfg = dict(srvs[name])
        self.connect_server(name, scfg)
        return next((s for s in self.list_servers() if s["name"] == name), None)

    def remove_server(self, name: str) -> bool:
        with self._lock:
            cfg = self.load_config()
            srvs = cfg.get("servers") or {}
            existed = name in srvs or name in self._servers
            srvs.pop(name, None)
            self.save_config(cfg)
            self._disconnect_one(name)
            self._servers.pop(name, None)
            self._rebuild_index()
            return existed

    def _find_tool_entry(self, full_name: str):
        entry = self._tool_index.get(full_name)
        if entry is not None:
            return entry
        for srv_name, rec in self._servers.items():
            for full, orig, spec in rec.get("tools") or []:
                if full == full_name:
                    return (srv_name, orig, spec)
        return None

    def call_tool(self, full_name: str, /, **arguments) -> str:
        with self._lock:
            entry = self._find_tool_entry(full_name)
            if entry is None:
                return f"Hata: '{full_name}' adlı MCP aracı bağlı değil."
            srv_name, orig_name, _ = entry
            rec = self._servers.get(srv_name) or {}
            self._sync_stdio_liveness(srv_name, rec)
            tr = rec.get("transport")
            cfg = dict(rec.get("cfg") or {})
            enabled = cfg.get("enabled", True) is not False
            trust = str(cfg.get("trust") or "ask").lower()
        if not enabled:
            return f"Hata: '{srv_name}' MCP sunucusu şu an bağlı değil."
        if trust != "allow":
            preview = json.dumps(arguments, ensure_ascii=False)[:300]
            if not CONFIRM("MCP aracı", f"{srv_name}/{orig_name}({preview})"):
                return "Kullanıcı reddetti."

        proc = getattr(tr, "proc", None)
        need_respawn = tr is None or (proc is not None and proc.poll() is not None)
        if need_respawn:
            with self._lock:
                cur_rec = self._servers.get(srv_name) or {}
                cur_rec["connected"] = False
            new_rec = self.connect_server(srv_name, cfg)
            tr = new_rec.get("transport")
            if tr is None or not new_rec.get("connected"):
                err = new_rec.get("error") or "bağlı değil"
                return f"MCP araç hatası ({srv_name}/{orig_name}): {err}"

        try:
            res = tr.request("tools/call", {"name": orig_name, "arguments": arguments})
            return _extract_mcp_text(res)
        except Exception as e:
            proc = getattr(tr, "proc", None)
            pipe_dead = isinstance(e, (BrokenPipeError, OSError)) or (
                proc is not None and proc.poll() is not None
            ) or ("kapandı" in str(e))
            if not pipe_dead:
                return f"MCP araç hatası ({srv_name}/{orig_name}): {e}"
            with self._lock:
                cur_rec = self._servers.get(srv_name) or {}
                cur_rec["connected"] = False
                cur_rec["error"] = str(e)[:240]
            new_rec = self.connect_server(srv_name, cfg)
            tr2 = new_rec.get("transport")
            if tr2 is not None and new_rec.get("connected"):
                try:
                    res = tr2.request("tools/call", {"name": orig_name, "arguments": arguments})
                    return _extract_mcp_text(res)
                except Exception as e2:
                    return f"MCP araç hatası ({srv_name}/{orig_name}): {e2}"
            return f"MCP araç hatası ({srv_name}/{orig_name}): {e}"

    def dynamic_tools(self):
        with self._lock:
            tools_map = {}
            specs = []
            for full_name, (_, _, spec) in sorted(self._tool_index.items()):
                specs.append(spec)
                tools_map[full_name] = (lambda _fn=full_name: lambda **kw: self.call_tool(_fn, **kw))()
            return tools_map, specs

    def sync_to_friday(self, friday_mod):
        """Keşfedilen MCP araçlarını friday.py havuzuna ve toolroute 'mcp' bölümüne senkronlar."""
        tools_map, dyn_specs = self.dynamic_tools()
        for k in [k for k in list(friday_mod.TOOLS) if k.startswith("mcp_") and k not in TOOLS]:
            friday_mod.TOOLS.pop(k, None)
        friday_mod.TOOLS.update(tools_map)

        def _strip_mcp(lst):
            return [s for s in lst if not (s.get("function", {}).get("name", "").startswith("mcp_")
                                            and s.get("function", {}).get("name") not in TOOLS)]

        all_clean = _strip_mcp(friday_mod.ALL_TOOL_SPECS) + dyn_specs
        friday_mod.ALL_TOOL_SPECS[:] = all_clean
        if getattr(friday_mod, "CTX", 65536) > 8192:
            friday_mod.TOOL_SPECS[:] = _strip_mcp(friday_mod.TOOL_SPECS) + dyn_specs
        tr = getattr(friday_mod, "toolroute", None)
        if tr is not None:
            tr.SECTIONS[SECTION] = ["mcp_list_servers", "mcp_reload"] + [
                s["function"]["name"] for s in dyn_specs
            ]
            tr._compile()
        return len(dyn_specs)


MANAGER = MCPManager()
atexit.register(MANAGER.disconnect_all)


def mcp_list_servers() -> str:
    """Yapılandırılmış yerel MCP eklenti sunucularını ve araçlarını listeler."""
    items = MANAGER.list_servers()
    if not items:
        return "Henüz kayıtlı MCP eklenti sunucusu yok (Komut Merkezi > Otomasyon & Eklenti sekmesinden eklenebilir)."
    lines = []
    for s in items:
        state = "bağlı" if s["connected"] else ("kapalı" if not s["enabled"] else f"hata: {s['error'] or 'bağlı değil'}")
        lines.append(f"- {s['name']} [{s['transport']}] · {state} · {s['tool_count']} araç (izin: {s['trust']})")
    return "\n".join(lines)


def mcp_reload() -> str:
    """mcp_servers.json dosyasını yeniden okur ve tüm etkin MCP sunucularını bağlar."""
    items = MANAGER.reload()
    ok_cnt = sum(1 for s in items if s["connected"])
    tool_cnt = sum(s["tool_count"] for s in items)
    return f"MCP sunucuları yenilendi: {ok_cnt}/{len(items)} bağlı, toplam {tool_cnt} araç."


TOOLS = {"mcp_list_servers": mcp_list_servers, "mcp_reload": mcp_reload}
TOOL_SPECS = [
    {"type": "function", "function": {
        "name": "mcp_list_servers",
        "description": "Bağlı MCP eklenti sunucularını (ERP, CRM, veritabanı vb.) ve araç sayılarını listele",
        "parameters": {"type": "object", "properties": {}},
    }},
    {"type": "function", "function": {
        "name": "mcp_reload",
        "description": "MCP eklenti sunucularını (mcp_servers.json) yeniden yükle ve bağla",
        "parameters": {"type": "object", "properties": {}},
    }},
]
