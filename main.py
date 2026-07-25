"""
TailscaleDummy for Android
Point at a folder. Get a public HTTPS URL.

Separate from the Windows product (apps/flet-desktop). Same core idea:
local folder HTTP server + reverse tunnel + clean remote browse UI.
"""

from __future__ import annotations

import base64
import html as _html
import json
import mimetypes as _mime
import os
import queue as _queue
import re as _re
import secrets
import select
import socket
import threading
import time
import urllib.parse as _urlparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable

import flet as ft

# ── palette (matches Windows app) ─────────────────────────────────────────────
BG = "#0B0B14"
SURFACE = "#13131F"
SURFACE2 = "#1B1B2E"
BORDER = "#252540"
ACCENT = "#7C3AED"
ACCENT_HL = "#9F67FF"
GREEN = "#22C55E"
GREEN_DIM = "#14532D"
RED = "#EF4444"
RED_DIM = "#450A0A"
YELLOW = "#F59E0B"
TEXT = "#F1F5F9"
MUTED = "#64748B"
WHITE = "#FFFFFF"

APP_DIR_NAME = "tailscaledummy-android"
CONFIG_NAME = "config.json"

# Tunnel providers: pure-Python SSH (paramiko) — no native binaries.
# Pinggy on 443 works on more mobile networks than port-22-only hosts.
TUNNELS = {
    "pinggy": {
        "label": "Pinggy",
        "host": "a.pinggy.io",
        "port": 443,
        "remote_port": 0,  # server assigns
        "hint": "HTTPS tunnel via Pinggy · port 443 · best on mobile data",
    },
    "serveo": {
        "label": "Serveo",
        "host": "serveo.net",
        "port": 22,
        "remote_port": 80,
        "hint": "HTTPS tunnel via Serveo · no account · needs outbound port 22",
    },
    "local": {
        "label": "LAN only",
        "host": "",
        "port": 0,
        "remote_port": 0,
        "hint": "No public tunnel · same Wi‑Fi only · http://phone-ip:port",
    },
}

_URL_HOST_OK = _re.compile(
    r"pinggy|serveousercontent\.com|serveo\.net|localhost\.run|lhr\.life|trycloudflare",
    _re.I,
)
_URL_SKIP = _re.compile(r"dashboard\.pinggy|^(?:www\.)?pinggy\.io$|github\.com", _re.I)


def _extract_tunnel_urls(text: str) -> list[str]:
    """Pull individual tunnel URLs out of possibly ANSI-/jam-concatenated SSH output."""
    clean = _re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text)
    clean = _re.sub(r"\x1b.", "", clean)
    out: list[str] = []
    for m in _re.finditer(r"https?://", clean):
        start = m.start()
        rest = clean[start:]
        end = len(rest)
        i = 7 if rest.startswith("http://") else 8  # after scheme://
        while i < len(rest):
            # next jammed scheme
            if rest.startswith("http://", i) or rest.startswith("https://", i):
                end = i
                break
            ch = rest[i]
            if ch in " \t\n\r'\"<>|│\x1b)":
                end = i
                break
            i += 1
        raw = rest[:end].rstrip(").,;'\"<>|│/")
        try:
            host = raw.split("://", 1)[1].split("/", 1)[0].split(":", 1)[0]
        except Exception:
            continue
        if not host or "." not in host:
            continue
        if _URL_SKIP.search(host):
            continue
        if not _URL_HOST_OK.search(host):
            continue
        if raw not in out:
            out.append(raw)
    return out


# ── config ────────────────────────────────────────────────────────────────────

def _data_dir() -> Path:
    base = os.environ.get("FLET_APP_STORAGE_DATA") or str(Path.home() / f".{APP_DIR_NAME}")
    p = Path(base)
    p.mkdir(parents=True, exist_ok=True)
    return p


def config_path() -> Path:
    return _data_dir() / CONFIG_NAME


def load_config() -> dict:
    p = config_path()
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {"backend": "pinggy", "password": "", "last_folder": ""}


def save_config(cfg: dict) -> None:
    try:
        config_path().write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    except Exception:
        pass


# ── remote browse UI ──────────────────────────────────────────────────────────

_PAGE_TMPL = """\
<!DOCTYPE html><html><head><meta charset=utf-8><title>{title}</title>
<meta name=viewport content="width=device-width,initial-scale=1">
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{font-family:system-ui,-apple-system,'Segoe UI',sans-serif;background:#0B0B14;color:#F1F5F9;min-height:100vh}}
header{{background:#13131F;border-bottom:1px solid #252540;padding:16px 20px;display:flex;align-items:center;gap:10px}}
header h1{{font-size:16px;font-weight:700;color:#fff}}
header p{{font-size:11px;color:#64748B;margin-top:3px}}
.wrap{{padding:16px 20px 40px}}
.crumb{{font-size:11px;color:#64748B;font-family:ui-monospace,monospace;margin-bottom:14px;word-break:break-all}}
table{{width:100%;border-collapse:collapse}}
th{{font-size:11px;color:#64748B;font-weight:600;padding:7px 10px;border-bottom:1px solid #252540;text-align:left}}
td{{padding:12px 10px;border-bottom:1px solid #1B1B2E;font-size:14px;vertical-align:middle}}
td:first-child{{width:28px;font-size:16px}}
td:nth-child(3){{color:#64748B;font-size:12px;white-space:nowrap;width:90px}}
td:last-child{{text-align:right;width:110px}}
a{{color:#F1F5F9;text-decoration:none}}a:hover{{color:#9F67FF}}
.dl{{display:inline-block;background:#1B1B2E;border:1px solid #252540;color:#9F67FF;
     padding:6px 14px;border-radius:6px;font-size:12px;font-weight:500}}
.dl:hover{{background:#252540;color:#9F67FF}}
.meta{{margin-top:24px;font-size:11px;color:#64748B;text-align:center}}
</style></head><body>
<header><div><h1>&#x1F6E1; TailscaleDummy</h1>
<p>Shared securely from Android</p></div></header>
<div class=wrap><div class=crumb>{crumb}</div>
<table><tr><th></th><th>Name</th><th>Size</th><th></th></tr>
{rows}</table>
<p class=meta>Read-only listing · path traversal blocked · stop sharing from the app when done</p>
</div></body></html>"""


def _fmt_size(n: int) -> str:
    if n >= 1 << 20:
        return f"{n / (1 << 20):.1f} MB"
    if n >= 1 << 10:
        return f"{n / (1 << 10):.1f} KB"
    return f"{n} B"


class SecureFolderHandler(BaseHTTPRequestHandler):
    """Serve one folder with optional Basic auth and path-escape checks."""

    base_dir: Path = Path(".")
    password: str = ""  # empty = no auth
    log_fn: Callable[[str], None] | None = None
    access_token: str = ""  # optional path prefix token

    def log_message(self, fmt, *args):
        if self.log_fn:
            try:
                self.log_fn(fmt % args)
            except Exception:
                pass

    def _unauthorized(self):
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="TailscaleDummy"')
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        body = b"Password required"
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _check_auth(self) -> bool:
        if not self.password:
            return True
        hdr = self.headers.get("Authorization", "")
        if not hdr.startswith("Basic "):
            self._unauthorized()
            return False
        try:
            raw = base64.b64decode(hdr[6:].strip()).decode("utf-8", errors="replace")
            # accept "user:pass" or ":pass" or "pass"
            if ":" in raw:
                _, pwd = raw.split(":", 1)
            else:
                pwd = raw
            if secrets.compare_digest(pwd, self.password):
                return True
        except Exception:
            pass
        self._unauthorized()
        return False

    def _strip_token(self, path: str) -> str | None:
        """If access_token is set, require /t/<token>/... prefix."""
        if not self.access_token:
            return path
        prefix = f"/t/{self.access_token}"
        if path == prefix or path.startswith(prefix + "/"):
            rest = path[len(prefix) :] or "/"
            return rest if rest.startswith("/") else "/" + rest
        self.send_error(403, "Invalid or missing share token")
        return None

    def do_GET(self):
        if not self._check_auth():
            return
        try:
            raw = _urlparse.unquote(self.path.split("?", 1)[0])
            raw = self._strip_token(raw)
            if raw is None:
                return
            target = (self.base_dir / raw.lstrip("/")).resolve()
            try:
                target.relative_to(self.base_dir.resolve())
            except ValueError:
                self.send_error(403, "Forbidden")
                return
            if not target.exists():
                self.send_error(404)
                return
            if target.is_dir():
                self._listing(target, raw)
            else:
                self._download(target)
        except Exception as exc:
            if self.log_fn:
                self.log_fn(f"Server error: {exc}")
            try:
                self.send_error(500, str(exc))
            except Exception:
                pass

    def _listing(self, d: Path, url: str):
        try:
            entries = sorted(d.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))
        except OSError:
            self.send_error(403)
            return
        rows: list[str] = []
        if d.resolve() != self.base_dir.resolve():
            parent = url.rstrip("/").rsplit("/", 1)[0] or "/"
            rows.append(
                f'<tr><td>&#x1F4C2;</td><td><a href="{_html.escape(parent)}/">..</a></td>'
                f"<td></td><td></td></tr>"
            )
        for e in entries:
            if e.name.startswith("."):
                continue
            name = _html.escape(e.name)
            href = url.rstrip("/") + "/" + _urlparse.quote(e.name)
            if self.access_token:
                # url already includes token path when client navigates relative links under /t/token/
                pass
            if e.is_dir():
                rows.append(
                    f'<tr><td>&#x1F4C2;</td><td><a href="{href}/">{name}/</a></td>'
                    f"<td>—</td><td></td></tr>"
                )
            else:
                try:
                    sz = _fmt_size(e.stat().st_size)
                except OSError:
                    sz = "?"
                rows.append(
                    f'<tr><td>&#x1F4C4;</td><td><a href="{href}">{name}</a></td><td>{sz}</td>'
                    f'<td><a class=dl href="{href}" download>&#x2193; Download</a></td></tr>'
                )
        page = _PAGE_TMPL.format(
            title=_html.escape(d.name or "Files"),
            crumb=_html.escape(url or "/"),
            rows="\n".join(rows),
        )
        body = page.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _download(self, p: Path):
        mime, _ = _mime.guess_type(str(p))
        try:
            size = p.stat().st_size
        except OSError:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", mime or "application/octet-stream")
        self.send_header("Content-Length", str(size))
        self.send_header(
            "Content-Disposition",
            f'attachment; filename="{_urlparse.quote(p.name)}"',
        )
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        with open(p, "rb") as f:
            while True:
                chunk = f.read(64 * 1024)
                if not chunk:
                    break
                self.wfile.write(chunk)


def start_folder_server(
    folder: Path,
    password: str = "",
    access_token: str = "",
    log_fn: Callable[[str], None] | None = None,
    bind_host: str = "127.0.0.1",
) -> tuple[ThreadingHTTPServer, int]:
    """Bind to an ephemeral local port and serve `folder`."""
    folder = folder.resolve()

    class Handler(SecureFolderHandler):
        base_dir = folder
        # set below

    Handler.password = password or ""
    Handler.access_token = access_token or ""
    Handler.log_fn = log_fn

    # Port 0 → OS assigns a free port
    # bind_host 0.0.0.0 for LAN share; 127.0.0.1 for reverse-tunnel only
    srv = ThreadingHTTPServer((bind_host, 0), Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True, name="folder-http")
    t.start()
    return srv, port


# ── reverse SSH tunnel (paramiko) ─────────────────────────────────────────────

def _pipe_channels(chan, sock: socket.socket):
    try:
        while True:
            r, _, _ = select.select([chan, sock], [], [], 1.0)
            if chan in r:
                data = chan.recv(65536)
                if not data:
                    break
                sock.sendall(data)
            if sock in r:
                data = sock.recv(65536)
                if not data:
                    break
                chan.sendall(data)
    except Exception:
        pass
    finally:
        try:
            chan.close()
        except Exception:
            pass
        try:
            sock.close()
        except Exception:
            pass


def _lan_urls(port: int) -> list[str]:
    """Best-effort LAN URLs for same-Wi‑Fi access."""
    urls: list[str] = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        if ip and not ip.startswith("127."):
            urls.append(f"http://{ip}:{port}/")
    except Exception:
        pass
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127."):
                u = f"http://{ip}:{port}/"
                if u not in urls:
                    urls.append(u)
    except Exception:
        pass
    return urls or [f"http://127.0.0.1:{port}/"]


class ReverseTunnel:
    """Keep a reverse port-forward alive and capture the public HTTPS URL."""

    def __init__(self):
        self._client = None
        self._transport = None
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self.url: str | None = None
        self.error: str | None = None
        self._http_server: ThreadingHTTPServer | None = None

    def stop(self):
        self._stop.set()
        try:
            if self._transport:
                self._transport.close()
        except Exception:
            pass
        try:
            if self._client:
                self._client.close()
        except Exception:
            pass
        if self._http_server:
            try:
                threading.Thread(target=self._http_server.shutdown, daemon=True).start()
            except Exception:
                pass
            self._http_server = None
        self._client = None
        self._transport = None

    def start_lan(self, local_port: int, log_fn: Callable[[str], None] | None = None) -> tuple[bool, str]:
        """Rebind the folder server concept: expose existing port via LAN URLs.

        The folder server already listens on 127.0.0.1 only for tunnel mode.
        For LAN mode the caller should start the server on 0.0.0.0 — we just report URLs.
        """
        urls = _lan_urls(local_port)
        if log_fn:
            for u in urls:
                log_fn(f"LAN: {u}")
        self.url = urls[0]
        return True, urls[0]

    def start(
        self,
        local_port: int,
        backend: str = "pinggy",
        log_fn: Callable[[str], None] | None = None,
        timeout: float = 45.0,
    ) -> tuple[bool, str]:
        if backend == "local":
            return self.start_lan(local_port, log_fn=log_fn)

        try:
            import paramiko
        except ImportError:
            return False, "paramiko is not installed (required for tunnels on Android)"

        conf = TUNNELS.get(backend) or TUNNELS["pinggy"]
        host = conf["host"]
        ssh_port = int(conf["port"])
        remote_port = int(conf["remote_port"])

        if log_fn:
            log_fn(f"Connecting to {host}:{ssh_port}…")

        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

        def _try_connect(username: str) -> Exception | None:
            try:
                client.connect(
                    hostname=host,
                    port=ssh_port,
                    username=username,
                    password="",
                    allow_agent=False,
                    look_for_keys=False,
                    timeout=20,
                    banner_timeout=25,
                    auth_timeout=20,
                )
                return None
            except paramiko.AuthenticationException as exc:
                # Serveo often only allows keyboard-interactive / publickey
                try:
                    transport = paramiko.Transport((host, ssh_port))
                    transport.connect()
                    transport.auth_interactive_dumb(username)
                    client._transport = transport  # noqa: SLF001 — attach for get_transport()
                    return None
                except Exception as exc2:
                    return exc2 or exc
            except Exception as exc:
                return exc

        last_err: Exception | None = None
        for username in ("tunnel", "tdummy", "nouser"):
            last_err = _try_connect(username)
            if last_err is None:
                break
        if last_err is not None:
            try:
                client.close()
            except Exception:
                pass
            return False, f"SSH connect failed: {last_err}"

        transport = client.get_transport()
        if not transport or not transport.is_active():
            client.close()
            return False, "No SSH transport"
        transport.set_keepalive(30)
        self._client = client
        self._transport = transport

        # Capture server messages (URL announcements) on a session channel
        url_q: _queue.Queue[str | None] = _queue.Queue()

        def _feed(text: str):
            clean_all = _re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text)
            clean_all = _re.sub(r"\x1b.", "", clean_all)
            if log_fn:
                for line in clean_all.splitlines():
                    line = line.strip()
                    if line and not set(line) <= set("│┌┐└┘─| "):
                        line = _re.sub(r"\s{2,}", " ", line)
                        if len(line) > 3:
                            log_fn(line[:200])
            for raw in _extract_tunnel_urls(text):
                url_q.put(raw)

        def _reader():
            try:
                sess = transport.open_session()
                sess.set_combine_stderr(True)
                # Wide TTY so Pinggy does not jam URLs together as hard
                sess.get_pty(term="xterm", width=200, height=50)
                sess.invoke_shell()
                buf = ""
                while not self._stop.is_set():
                    if sess.recv_ready():
                        chunk = sess.recv(8192).decode("utf-8", errors="replace")
                        buf += chunk
                        _feed(chunk)
                        if len(buf) > 20000:
                            buf = buf[-8000:]
                    elif sess.recv_stderr_ready():
                        chunk = sess.recv_stderr(8192).decode("utf-8", errors="replace")
                        _feed(chunk)
                    elif sess.exit_status_ready():
                        break
                    else:
                        time.sleep(0.1)
            except Exception as exc:
                if log_fn:
                    log_fn(f"SSH session reader: {exc}")

        # Request reverse port forward BEFORE opening the interactive shell
        try:
            allocated = transport.request_port_forward("", remote_port)
            if log_fn:
                log_fn(
                    f"Reverse forward requested "
                    f"(remote port {allocated if allocated not in (None, 0) else remote_port or 'auto'})"
                )
        except Exception as exc:
            try:
                transport.request_port_forward("", 80)
                if log_fn:
                    log_fn("Reverse forward on remote :80")
            except Exception as exc2:
                self.stop()
                return False, f"Port forward failed: {exc2 or exc}"

        threading.Thread(target=_reader, daemon=True, name="ssh-reader").start()

        def _accept_loop():
            while not self._stop.is_set():
                try:
                    chan = transport.accept(1.0)
                except Exception:
                    if self._stop.is_set() or not transport.is_active():
                        break
                    continue
                if chan is None:
                    if not transport.is_active():
                        break
                    continue

                def _handle(ch=chan):
                    try:
                        sock = socket.create_connection(("127.0.0.1", local_port), timeout=10)
                    except Exception:
                        try:
                            ch.close()
                        except Exception:
                            pass
                        return
                    _pipe_channels(ch, sock)

                threading.Thread(target=_handle, daemon=True).start()

        t = threading.Thread(target=_accept_loop, daemon=True, name="ssh-accept")
        t.start()
        self._threads.append(t)

        # Wait for public URL in server chatter
        deadline = time.time() + timeout
        seen: set[str] = set()
        while time.time() < deadline and not self._stop.is_set():
            try:
                u = url_q.get(timeout=0.5)
            except _queue.Empty:
                if not transport.is_active():
                    self.stop()
                    return False, "SSH transport closed before URL was received"
                continue
            if not u or u in seen:
                continue
            seen.add(u)
            if u.startswith("http://"):
                u = "https://" + u[len("http://") :]
            u = u.rstrip("/")
            self.url = u
            # If we only saw http first, wait briefly for the https twin
            if u.startswith("https://"):
                return True, u
            deadline_https = min(deadline, time.time() + 3)
            while time.time() < deadline_https:
                try:
                    u2 = url_q.get(timeout=0.3)
                except _queue.Empty:
                    continue
                if not u2:
                    continue
                if u2.startswith("http://"):
                    u2 = "https://" + u2[len("http://") :]
                u2 = u2.rstrip("/")
                if u2.startswith("https://") and not _URL_SKIP.search(u2):
                    self.url = u2
                    return True, u2
            return True, u

        self.stop()
        return False, f"Timed out waiting for public URL from {conf['label']} ({timeout:.0f}s)"


# ── storage helpers ───────────────────────────────────────────────────────────

def common_folders() -> list[tuple[str, Path]]:
    """Best-effort Android / desktop public folders."""
    candidates: list[tuple[str, str]] = []
    # Android shared storage
    for label, rel in [
        ("Downloads", "Download"),
        ("Downloads", "Downloads"),
        ("Documents", "Documents"),
        ("Pictures", "Pictures"),
        ("DCIM", "DCIM"),
        ("Movies", "Movies"),
        ("Music", "Music"),
    ]:
        candidates.append((label, f"/storage/emulated/0/{rel}"))
        candidates.append((label, f"/sdcard/{rel}"))

    home = Path.home()
    candidates.extend(
        [
            ("Home", str(home)),
            ("Downloads", str(home / "Downloads")),
            ("Documents", str(home / "Documents")),
            ("Desktop", str(home / "Desktop")),
        ]
    )

    # Flet storage paths if present
    for env_key, label in [
        ("FLET_APP_STORAGE_DATA", "App data"),
        ("FLET_APP_STORAGE_CACHE", "App cache"),
    ]:
        v = os.environ.get(env_key)
        if v:
            candidates.append((label, v))

    out: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for label, path_s in candidates:
        try:
            p = Path(path_s)
            if not p.is_dir():
                continue
            key = str(p.resolve())
            if key in seen:
                continue
            seen.add(key)
            out.append((label, p))
        except Exception:
            continue
    return out


# ── Flet UI helpers ───────────────────────────────────────────────────────────

def pad(horizontal=0, vertical=0, all=None):
    if all is not None:
        return ft.Padding(left=all, top=all, right=all, bottom=all)
    return ft.Padding(left=horizontal, right=horizontal, top=vertical, bottom=vertical)


def all_border(w, color):
    s = ft.BorderSide(w, color)
    return ft.Border(top=s, right=s, bottom=s, left=s)


def card(content, padding_val=16):
    return ft.Container(
        content=content,
        bgcolor=SURFACE,
        border_radius=12,
        padding=padding_val if not isinstance(padding_val, int) else pad(all=padding_val),
        border=all_border(1, BORDER),
    )


def lbl(text, size=12, color=MUTED, weight=ft.FontWeight.W_400):
    return ft.Text(text, size=size, color=color, weight=weight)


# ── main ──────────────────────────────────────────────────────────────────────

async def main(page: ft.Page):
    page.title = "TailscaleDummy"
    page.bgcolor = BG
    page.padding = 0
    page.theme = ft.Theme(font_family="Roboto")
    page.scroll = ft.ScrollMode.AUTO

    cfg = load_config()
    state: dict = {
        "phase": "idle",
        "url": None,
        "folder": cfg.get("last_folder") or None,
        "server": None,
        "tunnel": None,
        "port": None,
        "token": "",
        "cancel": threading.Event(),
    }

    folder_field = ft.Ref[ft.TextField]()
    status_badge = ft.Ref[ft.Container]()
    status_text = ft.Ref[ft.Text]()
    url_row = ft.Ref[ft.Row]()
    url_text = ft.Ref[ft.Text]()
    deploy_btn = ft.Ref[ft.Button]()
    stop_btn = ft.Ref[ft.OutlinedButton]()
    log_col = ft.Ref[ft.Column]()
    pwd_field = ft.Ref[ft.TextField]()
    backend_btns: dict[str, ft.Ref] = {
        "pinggy": ft.Ref[ft.Container](),
        "serveo": ft.Ref[ft.Container](),
        "local": ft.Ref[ft.Container](),
    }
    footer_text = ft.Ref[ft.Text]()
    shortcuts_row = ft.Ref[ft.Row]()

    file_picker = ft.FilePicker()
    clipboard = ft.Clipboard()
    page.services.append(file_picker)
    page.services.append(clipboard)

    def log(msg: str, color=MUTED):
        if not log_col.current:
            return
        log_col.current.controls.append(
            ft.Text(f"› {msg}", size=12, color=color, font_family="monospace")
        )
        if len(log_col.current.controls) > 50:
            log_col.current.controls.pop(0)
        page.update()

    def set_phase(phase: str):
        state["phase"] = phase
        badge_map = {
            "idle": ("Idle", MUTED, SURFACE2),
            "starting": ("Starting", YELLOW, "#2D1F00"),
            "waiting": ("Tunneling", ACCENT_HL, "#1E133A"),
            "live": ("Live", GREEN, GREEN_DIM),
            "stopping": ("Stopping", RED, RED_DIM),
        }
        txt, col, bg = badge_map.get(phase, ("…", MUTED, SURFACE2))
        if status_badge.current:
            status_badge.current.bgcolor = bg
            status_text.current.color = col
            status_text.current.value = txt
        is_live = phase == "live"
        is_busy = phase in ("starting", "waiting", "stopping")
        if deploy_btn.current:
            deploy_btn.current.disabled = is_live or is_busy
        if stop_btn.current:
            stop_btn.current.visible = is_live or is_busy
            stop_btn.current.disabled = phase == "stopping"
        if url_row.current:
            url_row.current.visible = is_live
        page.update()

    def set_backend(name: str):
        cfg["backend"] = name
        save_config(cfg)
        for key, ref in backend_btns.items():
            if ref.current:
                active = key == name
                ref.current.bgcolor = ACCENT if active else SURFACE2
                # update text color via child
                if ref.current.content:
                    ref.current.content.color = WHITE if active else MUTED
        if footer_text.current:
            footer_text.current.value = TUNNELS[name]["hint"]
        page.update()

    def select_folder(path: str):
        path = (path or "").strip()
        if not path:
            return
        p = Path(path).expanduser()
        try:
            p = p.resolve()
        except Exception:
            pass
        if not p.is_dir():
            log(f"Not a directory: {path}", RED)
            return
        state["folder"] = str(p)
        cfg["last_folder"] = str(p)
        save_config(cfg)
        if folder_field.current:
            folder_field.current.value = str(p)
        log(f"Folder: {p}", TEXT)
        page.update()

    async def on_browse(_):
        try:
            path = await file_picker.get_directory_path(dialog_title="Select folder to share")
            if path:
                select_folder(path)
        except Exception as exc:
            log(f"Picker error: {exc}", RED)
            log("Try a shortcut below or type a path.", MUTED)

    def on_folder_submit(_):
        if folder_field.current:
            select_folder(folder_field.current.value or "")

    def stop_share() -> bool:
        state["cancel"].set()
        tun: ReverseTunnel | None = state.get("tunnel")
        if tun:
            try:
                tun.stop()
            except Exception:
                pass
            state["tunnel"] = None
        srv = state.get("server")
        if srv:
            try:
                threading.Thread(target=srv.shutdown, daemon=True).start()
            except Exception:
                pass
            state["server"] = None
        state["url"] = None
        state["port"] = None
        state["token"] = ""
        return True

    def on_stop(_):
        def run():
            set_phase("stopping")
            stop_share()
            log("Share stopped. Public URL is offline.", MUTED)
            set_phase("idle")

        threading.Thread(target=run, daemon=True).start()

    def on_deploy(_):
        folder = (state.get("folder") or (folder_field.current.value if folder_field.current else "") or "").strip()
        if not folder or not Path(folder).is_dir():
            log("Select a valid folder first.", RED)
            return
        password = (pwd_field.current.value if pwd_field.current else "") or ""
        password = password.strip()
        cfg["password"] = password
        save_config(cfg)
        backend = cfg.get("backend") or "pinggy"

        state["cancel"].clear()
        stop_share()  # clean previous
        state["cancel"].clear()

        def run():
            set_phase("starting")
            try:
                base = Path(folder).resolve()
            except Exception as exc:
                log(f"Invalid folder: {exc}", RED)
                set_phase("idle")
                return

            # Optional path token (extra obscurity on top of password)
            token = secrets.token_urlsafe(8)
            state["token"] = token

            bind = "0.0.0.0" if backend == "local" else "127.0.0.1"
            log(f"Starting file server for {base.name}…", TEXT)
            try:
                srv, port = start_folder_server(
                    base,
                    password=password,
                    access_token=token,
                    log_fn=lambda m: log(m, MUTED),
                    bind_host=bind,
                )
            except Exception as exc:
                log(f"File server failed: {exc}", RED)
                set_phase("idle")
                return

            state["server"] = srv
            state["port"] = port
            log(f"Local server on {bind}:{port}", GREEN)

            # Quick local probe
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=2):
                    pass
            except OSError as exc:
                log(f"Server probe failed: {exc}", RED)
                stop_share()
                set_phase("idle")
                return

            set_phase("waiting")
            tun = ReverseTunnel()
            state["tunnel"] = tun

            if backend == "local":
                log("LAN mode — no public tunnel.", TEXT)
                ok, result = tun.start_lan(port, log_fn=lambda m: log(m, MUTED))
            else:
                log(f"Opening tunnel ({TUNNELS[backend]['label']})…", TEXT)
                ok, result = tun.start(
                    port, backend=backend, log_fn=lambda m: log(m, MUTED), timeout=50
                )
                if state["cancel"].is_set():
                    stop_share()
                    set_phase("idle")
                    return
                if not ok:
                    alt = "serveo" if backend == "pinggy" else "pinggy"
                    log(f"Tunnel failed: {result}", YELLOW)
                    log(f"Trying fallback: {TUNNELS[alt]['label']}…", TEXT)
                    tun.stop()
                    tun = ReverseTunnel()
                    state["tunnel"] = tun
                    ok, result = tun.start(
                        port, backend=alt, log_fn=lambda m: log(m, MUTED), timeout=50
                    )
                    if not ok:
                        log(f"Tunnel error: {result}", RED)
                        log("Tip: try LAN only on the same Wi‑Fi, or another network.", MUTED)
                        stop_share()
                        set_phase("idle")
                        return

            if state["cancel"].is_set():
                stop_share()
                set_phase("idle")
                return
            if not ok:
                log(f"Share failed: {result}", RED)
                stop_share()
                set_phase("idle")
                return

            public = result.rstrip("/")
            # Append token path segment
            if public.endswith("/"):
                public = public.rstrip("/")
            share_url = f"{public}/t/{token}/"
            state["url"] = share_url
            if url_text.current:
                url_text.current.value = share_url
            if password:
                log("Share password is enabled (browser will prompt).", ACCENT_HL)
            log(f"Live → {share_url}", GREEN)
            set_phase("live")

        threading.Thread(target=run, daemon=True).start()

    async def on_copy(_):
        if not state.get("url"):
            return
        try:
            await clipboard.set(state["url"])
            log("URL copied.", ACCENT_HL)
        except Exception as exc:
            log(f"Copy failed: {exc}", RED)

    # ── layout ────────────────────────────────────────────────────────────────

    header = ft.Container(
        content=ft.Row(
            [
                ft.Column(
                    [
                        ft.Row(
                            [
                                ft.Icon(ft.Icons.SHIELD_ROUNDED, color=ACCENT, size=22),
                                ft.Text(
                                    "TailscaleDummy",
                                    size=18,
                                    color=WHITE,
                                    weight=ft.FontWeight.W_700,
                                ),
                            ],
                            spacing=8,
                        ),
                        lbl("Android · share a folder · public HTTPS URL"),
                    ],
                    spacing=2,
                    expand=True,
                ),
                ft.Container(
                    content=ft.Text(
                        "Idle",
                        size=11,
                        color=MUTED,
                        ref=status_text,
                        weight=ft.FontWeight.W_600,
                    ),
                    ref=status_badge,
                    bgcolor=SURFACE2,
                    border_radius=6,
                    padding=pad(horizontal=10, vertical=4),
                ),
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
        ),
        bgcolor=SURFACE,
        padding=pad(horizontal=16, vertical=14),
        border=ft.Border(bottom=ft.BorderSide(1, BORDER)),
    )

    # Shortcuts chips
    chips: list[ft.Control] = []
    for label, path in common_folders()[:8]:
        chips.append(
            ft.Container(
                content=ft.Text(label, size=11, color=TEXT, weight=ft.FontWeight.W_500),
                bgcolor=SURFACE2,
                border_radius=16,
                padding=pad(horizontal=12, vertical=8),
                border=all_border(1, BORDER),
                on_click=lambda e, p=str(path): select_folder(p),
            )
        )

    folder_section = card(
        ft.Column(
            [
                lbl("FOLDER TO SHARE", size=11, weight=ft.FontWeight.W_600),
                ft.Container(height=8),
                ft.TextField(
                    ref=folder_field,
                    value=state["folder"] or "",
                    hint_text="Path or Browse…",
                    hint_style=ft.TextStyle(color=MUTED),
                    text_style=ft.TextStyle(color=TEXT, size=13),
                    bgcolor=SURFACE2,
                    border_color=BORDER,
                    focused_border_color=ACCENT,
                    border_radius=8,
                    content_padding=pad(horizontal=14, vertical=12),
                    on_submit=on_folder_submit,
                    expand=True,
                ),
                ft.Container(height=8),
                ft.Button(
                    content="Browse",
                    icon=ft.Icons.FOLDER_OPEN_ROUNDED,
                    on_click=on_browse,
                    bgcolor=SURFACE2,
                    color=TEXT,
                    style=ft.ButtonStyle(
                        shape=ft.RoundedRectangleBorder(radius=8),
                        side=ft.BorderSide(1, BORDER),
                        padding=pad(horizontal=14, vertical=12),
                    ),
                    expand=True,
                ),
                ft.Container(height=10),
                lbl("Shortcuts", size=11),
                ft.Container(height=6),
                ft.Row(ref=shortcuts_row, controls=chips, wrap=True, spacing=8, run_spacing=8)
                if chips
                else lbl("No common folders found — use Browse.", size=11),
            ],
            spacing=0,
        )
    )

    _backend = cfg.get("backend") or "pinggy"
    if _backend not in TUNNELS:
        _backend = "pinggy"
        cfg["backend"] = _backend

    action_section = card(
        ft.Column(
            [
                lbl("SHARE PASSWORD (optional)", size=11, weight=ft.FontWeight.W_600),
                ft.Container(height=6),
                ft.TextField(
                    ref=pwd_field,
                    value=cfg.get("password") or "",
                    password=True,
                    can_reveal_password=True,
                    hint_text="Leave empty for open link",
                    hint_style=ft.TextStyle(color=MUTED),
                    text_style=ft.TextStyle(color=TEXT, size=13),
                    bgcolor=SURFACE2,
                    border_color=BORDER,
                    focused_border_color=ACCENT,
                    border_radius=8,
                    content_padding=pad(horizontal=14, vertical=12),
                ),
                ft.Container(height=14),
                ft.Row(
                    [
                        lbl("TUNNEL", size=10, weight=ft.FontWeight.W_600),
                        ft.Row(
                            [
                                ft.Container(
                                    ref=backend_btns["pinggy"],
                                    content=ft.Text(
                                        "Pinggy",
                                        size=11,
                                        color=WHITE if _backend == "pinggy" else MUTED,
                                        weight=ft.FontWeight.W_600,
                                    ),
                                    bgcolor=ACCENT if _backend == "pinggy" else SURFACE2,
                                    border_radius=6,
                                    padding=pad(horizontal=12, vertical=8),
                                    on_click=lambda _: set_backend("pinggy"),
                                ),
                                ft.Container(
                                    ref=backend_btns["serveo"],
                                    content=ft.Text(
                                        "Serveo",
                                        size=11,
                                        color=WHITE if _backend == "serveo" else MUTED,
                                        weight=ft.FontWeight.W_600,
                                    ),
                                    bgcolor=ACCENT if _backend == "serveo" else SURFACE2,
                                    border_radius=6,
                                    padding=pad(horizontal=12, vertical=8),
                                    on_click=lambda _: set_backend("serveo"),
                                ),
                                ft.Container(
                                    ref=backend_btns["local"],
                                    content=ft.Text(
                                        "LAN",
                                        size=11,
                                        color=WHITE if _backend == "local" else MUTED,
                                        weight=ft.FontWeight.W_600,
                                    ),
                                    bgcolor=ACCENT if _backend == "local" else SURFACE2,
                                    border_radius=6,
                                    padding=pad(horizontal=12, vertical=8),
                                    on_click=lambda _: set_backend("local"),
                                ),
                            ],
                            spacing=6,
                            wrap=True,
                        ),
                    ],
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Container(height=12),
                ft.Button(
                    ref=deploy_btn,
                    content="Deploy",
                    icon=ft.Icons.ROCKET_LAUNCH_ROUNDED,
                    on_click=on_deploy,
                    bgcolor=ACCENT,
                    color=WHITE,
                    style=ft.ButtonStyle(
                        shape=ft.RoundedRectangleBorder(radius=8),
                        padding=pad(horizontal=20, vertical=16),
                        text_style=ft.TextStyle(size=15, weight=ft.FontWeight.W_600),
                    ),
                    expand=True,
                ),
                ft.Container(height=10),
                ft.OutlinedButton(
                    ref=stop_btn,
                    content="Stop",
                    icon=ft.Icons.STOP_ROUNDED,
                    visible=False,
                    on_click=on_stop,
                    style=ft.ButtonStyle(
                        color=RED,
                        side=ft.BorderSide(1, RED),
                        shape=ft.RoundedRectangleBorder(radius=8),
                        padding=pad(horizontal=20, vertical=14),
                    ),
                    expand=True,
                ),
                ft.Container(height=8),
                ft.Row(
                    ref=url_row,
                    visible=False,
                    controls=[
                        ft.Icon(ft.Icons.PUBLIC_ROUNDED, color=GREEN, size=16),
                        ft.Text(
                            "",
                            ref=url_text,
                            size=12,
                            color=GREEN,
                            weight=ft.FontWeight.W_500,
                            expand=True,
                            selectable=True,
                        ),
                        ft.Button(
                            content="Copy",
                            icon=ft.Icons.COPY_ROUNDED,
                            on_click=on_copy,
                            bgcolor=SURFACE2,
                            color=GREEN,
                            style=ft.ButtonStyle(
                                shape=ft.RoundedRectangleBorder(radius=6),
                                side=ft.BorderSide(1, GREEN_DIM),
                                padding=pad(horizontal=10, vertical=6),
                            ),
                        ),
                    ],
                    spacing=8,
                ),
            ],
            spacing=0,
        )
    )

    log_section = card(
        ft.Column(
            [
                ft.Row(
                    [
                        ft.Icon(ft.Icons.TERMINAL_ROUNDED, color=MUTED, size=14),
                        lbl("Activity", size=11, weight=ft.FontWeight.W_600),
                    ],
                    spacing=6,
                ),
                ft.Divider(height=12, color=BORDER),
                ft.Column(
                    ref=log_col,
                    controls=[lbl("Select a folder, then tap Deploy.")],
                    spacing=4,
                    scroll=ft.ScrollMode.AUTO,
                    height=200,
                ),
            ],
            spacing=0,
        ),
        padding_val=14,
    )

    footer = ft.Container(
        content=ft.Row(
            [
                ft.Icon(ft.Icons.LOCK_ROUNDED, color=MUTED, size=12),
                ft.Text(
                    ref=footer_text,
                    value=TUNNELS[_backend]["hint"],
                    size=11,
                    color=MUTED,
                    expand=True,
                ),
            ],
            spacing=6,
        ),
        padding=pad(horizontal=8, vertical=8),
    )

    notice = ft.Container(
        content=ft.Text(
            "Files stay on this device. The public URL works until you tap Stop. "
            "Use a share password for anything non-public.",
            size=11,
            color=MUTED,
        ),
        padding=pad(horizontal=4, vertical=4),
    )

    page.add(
        ft.Column(
            [
                header,
                ft.Container(
                    content=ft.Column(
                        [folder_section, action_section, log_section, notice, footer],
                        spacing=12,
                    ),
                    padding=pad(all=14),
                    expand=True,
                ),
            ],
            spacing=0,
            expand=True,
        )
    )

    if state["folder"]:
        log(f"Last folder: {state['folder']}", MUTED)
    set_phase("idle")


ft.run(main)
