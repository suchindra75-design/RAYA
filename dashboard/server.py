"""
dashboard/server.py — Raya phone remote-control dashboard

Two ways in, both serving the same page:

  Same Wi-Fi   HTTPS on ports 8000 (QR link) and 8001 (typed-in address). NOT
               started with the app: it starts when you press Remote Control and
               stops by itself after IDLE_STOP_SECS with no phone and no activity.
  Anywhere     "Always available" in Settings. Listens only on this computer
               (127.0.0.1:PRIVATE_PORT); Tailscale carries it to your own devices
               over HTTPS (dashboard/tailnet.py). Never on the network or internet.

Security model:
  - The Anywhere listener also checks who is asking: Tailscale names the account
    behind each request, and only the account this computer is signed in to gets
    past PrivateGate. Pairing is still needed on top of that.
  - TLS uses a certificate generated on this computer (config/certs/), never
    the one that shipped with the download. If no certificate can be made,
    the dashboard refuses to start rather than falling back to plain HTTP.
  - Pairing keys are single-use, expire in 10 minutes, and failed attempts
    are rate-limited per address. Session tokens expire after TOKEN_TTL_SECS,
    remembered-device tokens after DEVICE_TTL_SECS without use. Only hashes of
    device tokens are kept, on disk only while "Always available" is on.
    "Forget all phones" signs every phone out at once.
  - Approval cards can be answered on a paired phone. The answer names the exact
    version of the card the phone showed; if the card changed since, it's refused.
  - Commands are additionally AES-256-CBC encrypted by the phone page
    (CryptoJS, served locally after a one-time download).

Install deps:  pip install fastapi "uvicorn[standard]" cryptography
"""

import asyncio
import base64
import datetime as _dt
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import socket
import string
import time
from pathlib import Path

_DEPS_OK = False
try:
    from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Request
    from fastapi.responses import HTMLResponse, JSONResponse, FileResponse
    import uvicorn
    _DEPS_OK = True
except ImportError:
    pass

# python-multipart is required for file uploads — optional dependency
_UPLOAD_OK = False
try:
    from fastapi import UploadFile, File as FastAPIFile
    _UPLOAD_OK = True
except Exception:
    pass

BASE_DIR    = Path(__file__).resolve().parent.parent
STATIC_DIR  = Path(__file__).parent / "static"
PORT        = 8000
PRIVATE_PORT = 8010                 # "Always available": this computer only, behind Tailscale
SEND_TIMEOUT_SECS = 2                # a phone that takes longer has gone; it reconnects by itself
PHONES_FILE = BASE_DIR / "config" / "phones.json"
MAX_UPLOAD_MB = 500

CERT_DIR    = BASE_DIR / "config" / "certs"
KEY_FILE    = CERT_DIR / "raya.key"
CERT_FILE   = CERT_DIR / "raya.crt"
# SHA-256 of the certificate that shipped with the public download. Its private
# key is public, so it is always replaced by one generated on this computer.
_SHIPPED_CERT_SHA256 = bytes.fromhex(
    "60CF6EB16C2F234041D03B85E8315D521486463FACBBE824B7E0D985A3F1B654"
)

TOKEN_TTL_SECS   = 12 * 3600        # a phone browser session
DEVICE_TTL_SECS  = 30 * 24 * 3600   # a remembered phone is forgotten after this long unused
IDLE_STOP_SECS   = 15 * 60          # stop the server after this long with no phone/activity
FAIL_WINDOW_SECS = 10 * 60          # pairing failures are counted over this window
MAX_FAILS_PER_IP = 5                # then that address is refused until the window passes
MAX_FAILS_TOTAL  = 30               # then every outstanding pairing key is cancelled


def _make_uploads_dir() -> Path:
    """Return (and create) the cross-platform uploads folder."""
    for candidate in [
        Path.home() / "Downloads" / "Raya Uploads",
        Path.home() / "Documents" / "Raya Uploads",
        BASE_DIR / "uploads",
    ]:
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            return candidate
        except Exception:
            pass
    return BASE_DIR / "uploads"


UPLOADS_DIR = _make_uploads_dir()

def _get_gemini_key() -> str | None:
    try:
        import json as _json
        with open(BASE_DIR / "config" / "api_keys.json", "r", encoding="utf-8") as f:
            return _json.load(f).get("gemini_api_key")
    except Exception:
        return None

_KEY_CHARS = [c for c in (string.ascii_uppercase + string.digits)
              if c not in ('O', 'I', 'L', '0', '1')]

# ── AES-256-CBC ───────────────────────────────────────────────────────────────
_AES_SALT = b'RAYA-DASHBOARD-v1'


def _derive_key(session_key: str) -> bytes:
    """SHA-256(sessionKey‖salt) → 32-byte AES-256 key (microseconds, no PBKDF2 needed)."""
    return hashlib.sha256(session_key.encode('utf-8') + _AES_SALT).digest()


def _decrypt_cbc(aes_key: bytes, enc_b64: str) -> str:
    """Decrypt base64(IV[16] ‖ ciphertext) with AES-256-CBC + PKCS7."""
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from cryptography.hazmat.primitives import padding as sym_pad
    raw      = base64.b64decode(enc_b64)
    iv, ct   = raw[:16], raw[16:]
    dec      = Cipher(algorithms.AES(aes_key), modes.CBC(iv)).decryptor()
    padded   = dec.update(ct) + dec.finalize()
    unpadder = sym_pad.PKCS7(128).unpadder()
    return (unpadder.update(padded) + unpadder.finalize()).decode('utf-8')


# ── CryptoJS (auto-download once, served locally) ─────────────────────────────
_CRYPTOJS_CDN  = ("https://cdnjs.cloudflare.com/ajax/libs/"
                  "crypto-js/4.2.0/crypto-js.min.js")
_CRYPTOJS_FILE = STATIC_DIR / "crypto-js.min.js"


def _ensure_network_access(port: int) -> None:
    """Cross-platform, best-effort: open port in the OS firewall for LAN access.

    Runs in a background thread — never blocks uvicorn startup.

    Windows : writes a .bat file, runs it elevated via Windows ShellExecuteW
              (native UAC dialog, guaranteed to appear). One-time setup.
    macOS   : osascript admin dialog if the Application Firewall is on.
    Linux   : pkexec GUI → sudo -n → prints manual command as fallback.
    """
    import sys, subprocess, os, tempfile, threading

    # ── Windows ──────────────────────────────────────────────────────────────
    if sys.platform == "win32":
        import ctypes, time

        port_rule = f"Raya Dashboard Port {port}"
        prog_rule  = "Raya Dashboard Python"
        py_exe     = sys.executable

        def _netsh_rule_exists(name: str) -> bool:
            try:
                r = subprocess.run(
                    ["netsh", "advfirewall", "firewall", "show", "rule", f"name={name}"],
                    capture_output=True, text=True, timeout=5,
                )
                return r.returncode == 0 and "No rules match" not in r.stdout
            except Exception:
                return False

        def _network_is_public() -> bool:
            try:
                r = subprocess.run(
                    ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                     "(Get-NetConnectionProfile | "
                     "Where-Object {$_.NetworkCategory -eq 'Public'} | "
                     "Measure-Object).Count"],
                    capture_output=True, text=True, timeout=6,
                )
                return r.stdout.strip() not in ("", "0")
            except Exception:
                return False

        # Rules added before the rename to Raya still count: re-adding them
        # under the new name would need another administrator prompt.
        need_port    = not (_netsh_rule_exists(port_rule)
                            or _netsh_rule_exists(f"JARVIS Dashboard Port {port}"))
        need_prog    = not (_netsh_rule_exists(prog_rule)
                            or _netsh_rule_exists("JARVIS Dashboard Python"))

        # Networks marked "Public" are left alone on purpose: silently switching
        # them to "Private" would relax Windows' protections on café/hotel Wi-Fi.
        if _network_is_public():
            print("[Dashboard] This network is marked Public in Windows, so phones may not be "
                  "able to connect. Only change it to Private in Windows Settings if you trust it.")

        if not need_port and not need_prog:
            return  # already fully configured

        # Build a .bat file — netsh only, runs fast when elevated
        bat_lines = ["@echo off"]
        if need_port:
            bat_lines.append(
                f'netsh advfirewall firewall add rule '
                f'name="{port_rule}" protocol=TCP dir=in '
                f'localport={port} action=allow'
            )
        if need_prog:
            bat_lines.append(
                f'netsh advfirewall firewall add rule '
                f'name="{prog_rule}" dir=in action=allow '
                f'program="{py_exe}" enable=yes'
            )

        bat_body = "\r\n".join(bat_lines) + "\r\n"
        fd, bat_path = tempfile.mkstemp(suffix=".bat", prefix="raya_fw_")
        try:
            os.write(fd, bat_body.encode("mbcs"))   # Windows cmd.exe expects ANSI
            os.close(fd)
        except Exception:
            try:
                os.close(fd)
            except Exception:
                pass
            return

        # ── Try running directly (succeeds when already admin) ────────────────
        try:
            r = subprocess.run(
                [bat_path], capture_output=True, timeout=8, shell=True
            )
            if r.returncode == 0:
                print(f"[Dashboard] Firewall configured for port {port}.")
                try:
                    os.unlink(bat_path)
                except Exception:
                    pass
                return
        except Exception:
            pass

        # ── ShellExecuteW: native UAC elevation (most reliable on Windows) ────
        # ShellExecuteW with verb "runas" always shows the UAC dialog regardless
        # of UAC level settings. Non-blocking — uvicorn is already running.
        print("[Dashboard] One-time network setup required.")
        print("[Dashboard] >>> A Windows security dialog will appear — click 'Yes' <<<")
        try:
            ret = ctypes.windll.shell32.ShellExecuteW(
                None,       # hwnd  (no parent window)
                "runas",    # verb  (request elevation)
                bat_path,   # file  (our .bat)
                None,       # params
                None,       # working dir
                0,          # SW_HIDE (run without a visible cmd window)
            )
            if int(ret) > 32:
                # ShellExecuteW returns immediately; bat finishes in ~1 second.
                # Sleep briefly so the rules are in place before the first retry.
                time.sleep(2)
                print(f"[Dashboard] Network setup complete — port {port} is open.")
                print("[Dashboard] Refresh your phone browser to connect.")
            else:
                print("[Dashboard] Setup was not allowed.")
                print("[Dashboard] Phone connections may fail until Raya is run as Administrator.")
        except Exception as e:
            print(f"[Dashboard] Firewall setup error: {e}")
        finally:
            # Cleanup after the bat has had time to run
            def _cleanup(path: str) -> None:
                time.sleep(5)
                try:
                    os.unlink(path)
                except Exception:
                    pass
            threading.Thread(target=_cleanup, args=(bat_path,), daemon=True).start()
        return

    # ── macOS ─────────────────────────────────────────────────────────────────
    if sys.platform == "darwin":
        fw_ctl = "/usr/libexec/ApplicationFirewall/socketfilterfw"
        try:
            r = subprocess.run(
                [fw_ctl, "--getglobalstate"], capture_output=True, text=True, timeout=5,
            )
            if "disabled" in r.stdout.lower():
                return  # firewall off — nothing to do

            py = sys.executable
            listed = subprocess.run(
                [fw_ctl, "--listapps"], capture_output=True, text=True, timeout=5,
            )
            if py in listed.stdout:
                return  # already allowed

            print("[Dashboard] One-time network setup — enter your password in the macOS dialog.")
            subprocess.run(
                ["osascript", "-e",
                 f'do shell script "{fw_ctl} --add {py} && {fw_ctl} --unblockapp {py}"'
                 f' with administrator privileges'],
                timeout=60,
            )
        except Exception:
            pass  # macOS firewall is off by default — silent failure is fine
        return

    # ── Linux ─────────────────────────────────────────────────────────────────
    def _privileged(cmd: list[str]) -> bool:
        for prefix in (["pkexec"], ["sudo", "-n"]):
            try:
                r = subprocess.run(prefix + cmd, capture_output=True, timeout=30)
                if r.returncode == 0:
                    return True
            except Exception:
                pass
        return False

    try:  # ufw
        r = subprocess.run(["ufw", "status"], capture_output=True, text=True, timeout=5)
        if "active" in r.stdout.lower():
            if _privileged(["ufw", "allow", f"{port}/tcp"]):
                print(f"[Dashboard] ufw: port {port} allowed.")
            else:
                print(f"[Dashboard] Run manually:  sudo ufw allow {port}/tcp")
            return
    except FileNotFoundError:
        pass

    try:  # firewalld
        r = subprocess.run(
            ["firewall-cmd", "--state"], capture_output=True, text=True, timeout=5,
        )
        if "running" in r.stdout.lower():
            ok = (_privileged(["firewall-cmd", "--add-port", f"{port}/tcp", "--permanent"])
                  and _privileged(["firewall-cmd", "--reload"]))
            if ok:
                print(f"[Dashboard] firewalld: port {port} allowed.")
            else:
                print(f"[Dashboard] Run manually:  sudo firewall-cmd --add-port={port}/tcp --permanent && sudo firewall-cmd --reload")
            return
    except FileNotFoundError:
        pass

    try:  # iptables (not persistent but works until reboot)
        r = subprocess.run(["iptables", "-L", "INPUT", "-n"], capture_output=True, timeout=5)
        if r.returncode == 0:
            if _privileged(["iptables", "-A", "INPUT", "-p", "tcp", "--dport", str(port), "-j", "ACCEPT"]):
                print(f"[Dashboard] iptables: port {port} opened.")
            else:
                print(f"[Dashboard] Run manually:  sudo iptables -A INPUT -p tcp --dport {port} -j ACCEPT")
    except FileNotFoundError:
        pass  # no iptables means firewall is probably off — nothing to do


def _ensure_crypto_js() -> None:
    if _CRYPTOJS_FILE.exists():
        return
    try:
        import urllib.request
        print("[Dashboard] Downloading CryptoJS (one-time setup)…")
        urllib.request.urlretrieve(_CRYPTOJS_CDN, str(_CRYPTOJS_FILE))
        print("[Dashboard] CryptoJS cached — will serve locally from now on.")
    except Exception as e:
        print(f"[Dashboard] CryptoJS download failed: {e}")
        print(f"[Dashboard] Encryption will fall back to CDN load on client.")


_ensure_crypto_js()


# ── Per-computer TLS certificate ──────────────────────────────────────────────

def _cert_needs_renewal(ip: str) -> str | None:
    """Return why the certificate must be (re)generated, or None if it's fine."""
    if not (KEY_FILE.exists() and CERT_FILE.exists()):
        return "no certificate yet"
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes
        cert = x509.load_pem_x509_certificate(CERT_FILE.read_bytes())
        if cert.fingerprint(hashes.SHA256()) == _SHIPPED_CERT_SHA256:
            return "replacing the certificate that shipped with the download"
        not_after = cert.not_valid_after_utc
        if not_after - _dt.datetime.now(_dt.timezone.utc) < _dt.timedelta(days=30):
            return "certificate expires soon"
        try:
            san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            ips = {str(a) for a in san.get_values_for_type(x509.IPAddress)}
        except x509.ExtensionNotFound:
            ips = set()
        if ip not in ips:
            return f"this computer's address changed to {ip}"
    except Exception as e:
        return f"certificate unreadable ({e})"
    return None


def _write_private(path: Path, data: bytes) -> None:
    """Write a file readable only by the current user, replacing it atomically."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def _ensure_cert(ip: str) -> bool:
    """Make sure a certificate generated on this computer exists for `ip`."""
    reason = _cert_needs_renewal(ip)
    if reason is None:
        try:
            os.chmod(KEY_FILE, 0o600)
        except Exception:
            pass
        return True
    try:
        from cryptography import x509
        from cryptography.x509.oid import NameOID
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        print(f"[Dashboard] Creating a new HTTPS certificate ({reason}).")
        key  = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Raya (this computer)"),
            x509.NameAttribute(NameOID.COMMON_NAME, f"raya-{socket.gethostname()}"[:64]),
        ])
        alt = [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
        if ip and ip != "127.0.0.1":
            alt.append(x509.IPAddress(ipaddress.ip_address(ip)))
        now  = _dt.datetime.now(_dt.timezone.utc)
        cert = (
            x509.CertificateBuilder()
            .subject_name(name).issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - _dt.timedelta(minutes=5))
            .not_valid_after(now + _dt.timedelta(days=397))
            .add_extension(x509.SubjectAlternativeName(alt), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .sign(key, hashes.SHA256())
        )
        CERT_DIR.mkdir(parents=True, exist_ok=True)
        _write_private(KEY_FILE, key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ))
        CERT_FILE.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        print("[Dashboard] New certificate ready. Your phone will ask you to accept it once.")
        return True
    except Exception as e:
        print(f"[Dashboard] Could not create an HTTPS certificate: {e}")
        return False


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("0.0.0.0", port))
            return True
        except OSError:
            return False


# ── helpers ───────────────────────────────────────────────────────────────────

def _local_ip() -> str:
    """Return the best LAN-facing IPv4 address, no internet required."""
    # Method 1: route trick (fast, works when internet is available)
    for probe in ("8.8.8.8", "1.1.1.1", "192.168.1.1"):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(0.5)
            s.connect((probe, 80))
            ip = s.getsockname()[0]
            s.close()
            if not ip.startswith("127."):
                return ip
        except Exception:
            pass

    # Method 2: hostname resolution (works offline on most systems)
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if not ip.startswith("127."):
            return ip
    except Exception:
        pass

    # Method 3: enumerate all interfaces (fully offline, no external deps)
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127.") and not ip.startswith("169.254."):
                return ip
    except Exception:
        pass

    return "127.0.0.1"


def _read(name: str) -> str:
    return (STATIC_DIR / name).read_text(encoding="utf-8")


def _note_page(title: str, text: str, script: str = "") -> str:
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Raya</title><link rel="stylesheet" href="/static/app/raya.css"><style>
  body{{padding:32px 24px}} h1{{font-size:2.25rem;line-height:1.08;margin-bottom:12px}} p{{font-size:1.1875rem;color:var(--quiet)}}
</style></head><body><h1>{title}</h1><p>{text}</p>{script}</body></html>"""


_ASSETS = {"raya.css": "text/css", "home.css": "text/css", "home.js": "text/javascript",
           "national-park-regular.ttf": "font/ttf", "national-park-bold.ttf": "font/ttf"}
_IMAGES = {p.name for p in (STATIC_DIR / "img").glob("*.png")}


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class PrivateGate:
    """In front of the page for the Anywhere listener: only the owner's own devices.

    Tailscale Serve adds Tailscale-User-Login itself and removes any copy a client
    sends. Requests without it (Funnel, tagged machines, programs on this computer)
    and requests for another host name (a web page trying to reach 127.0.0.1
    through your browser) are refused before they reach the page."""

    def __init__(self, app, host: str, owner: str):
        self.app, self.host, self.owner = app, host.lower(), owner.lower()

    def allowed(self, scope) -> bool:
        h = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        host = h.get("host", "").lower().rsplit(":", 1)[0]
        login = h.get("tailscale-user-login", "").strip().lower()
        if "tailscale-funnel-request" in h or not self.owner:
            return False
        return host == self.host and hmac.compare_digest(login.encode(), self.owner.encode())

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan" or self.allowed(scope):
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            await receive()
            return await send({"type": "websocket.close", "code": 1008})
        await send({"type": "http.response.start", "status": 403,
                    "headers": [(b"content-type", b"text/plain; charset=utf-8")]})
        await send({"type": "http.response.body",
                    "body": b"This page only opens on the owner's own devices."})


class _Speaker:
    """One phone that plays Raya's voice. Its own queue, so a slow phone never holds up the rest."""

    def __init__(self, ws):
        self.ws = ws
        self.q: asyncio.Queue = asyncio.Queue(maxsize=3000)
        self.task = asyncio.create_task(self._run())

    async def _run(self):
        try:
            while True:
                item = await self.q.get()
                if isinstance(item, bytes):
                    await self.ws.send_bytes(item)
                else:
                    await self.ws.send_json(item)
        except Exception:
            pass                                    # the phone went away; /ws cleans up


# ── DashboardServer ───────────────────────────────────────────────────────────

class DashboardServer:

    def __init__(self):
        self._ip                          = _local_ip()
        self._tokens: dict[str, float]    = {}   # auth_token → expiry (epoch secs)
        self._token_keys: dict[str, str]  = {}   # auth_token → session_key
        self._fails: dict[str, list[float]] = {} # client IP → failed pairing times
        self._servers: list               = []   # running uvicorn.Server objects
        self._server_tasks: list          = []
        self._watchdog_task               = None
        self._start_lock                  = asyncio.Lock()
        self._last_activity               = time.time()
        self._log_callback                = None
        self._aes_cache:  dict[str, bytes]= {}   # session_key → AES bytes
        self._clients: set[WebSocket]     = set()
        self._history: list[dict]         = []
        self._command_queue               = asyncio.Queue()
        self._wake_callback               = None
        self._connect_callback            = None
        self._interrupt_callback          = None
        self._private_server              = None  # the "Always available" listener
        self._private_task                = None
        self._private_purge               = None
        self._private_url                 = ""
        self._speakers: dict              = {}    # websocket → _Speaker
        self._cards: dict[str, dict]      = {}    # card id → {req, rev, view}: approvals waiting now
        self._state                       = "sleeping"
        from home.cloud import open_hub
        self.home                         = open_hub()         # the ESP32's line: here, or on the server
        self.home.on_change(self._home_changed)
        self._home_tasks: set             = set()
        self._pending_keys: dict[str, float] = {}
        self._device_sessions: dict[str, dict] = {}  # hash of device token → {name, expires}
        self._phone_audio_queue: asyncio.Queue    = asyncio.Queue(maxsize=200)
        self._uploads_dir                 = UPLOADS_DIR
        self._login_html                  = _read("login.html")
        self._app_html                    = _read("app.html")
        self._phones_file                 = PHONES_FILE
        self.app                          = self._build_app()

    # ── one-time key management ───────────────────────────────────────────

    def new_key(self, expiry_secs: int = 600) -> str:
        now = time.time()
        self._pending_keys = {k: v for k, v in self._pending_keys.items() if v > now}
        key = ''.join(secrets.choice(_KEY_CHARS) for _ in range(6))
        self._pending_keys[key] = now + expiry_secs
        self._touch()
        return key

    def get_url(self) -> str:
        return f"https://{self._ip}:{PORT}"

    def get_manual_url(self) -> str:
        """Address to type into a phone browser (alias port, also HTTPS)."""
        return f"{self._ip}:{PORT + 1}"

    @property
    def running(self) -> bool:
        """The same-Wi-Fi listeners are on."""
        return bool(self._servers)

    @property
    def private_url(self) -> str:
        """The Anywhere address, or "" while that listener is off or not linked yet."""
        return self._private_url if self._private_server is not None else ""

    # ── remembered phones ────────────────────────────────────────────────

    def _remember_phone(self, name: str) -> str:
        tok = secrets.token_urlsafe(32)
        self._device_sessions[_hash(tok)] = {"name": name[:60], "expires": time.time() + DEVICE_TTL_SECS}
        self._save_phones()
        return tok

    def _save_phones(self) -> None:
        if self._private_server is None:             # same-Wi-Fi only: nothing outlives the session
            return
        try:
            self._phones_file.parent.mkdir(parents=True, exist_ok=True)
            _write_private(self._phones_file, json.dumps(self._device_sessions, indent=1).encode())
        except OSError as e:
            print(f"[Dashboard] Couldn't save the remembered phones: {e}")

    def _saved_phones(self) -> dict[str, dict]:
        try:
            d = json.loads(self._phones_file.read_text(encoding="utf-8"))
            now = time.time()
            return {str(k): {"name": str(v.get("name", "")), "expires": float(v["expires"])}
                    for k, v in d.items() if float(v["expires"]) > now}
        except FileNotFoundError:
            return {}
        except Exception as e:
            print(f"[Dashboard] Remembered phones unreadable ({e}); they'll need to pair again.")
            return {}

    @property
    def remembered(self) -> int:
        """Phones that can sign in without a code, counting saved ones while the link is off."""
        if self._private_server is not None:
            return len(self._device_sessions)
        return len({**self._saved_phones(), **self._device_sessions})

    async def forget_phones(self) -> None:
        """Sign every phone out now: remembered tokens, open sessions and unused codes."""
        self._device_sessions.clear()
        self._tokens.clear()
        self._token_keys.clear()
        self._aes_cache.clear()
        self._pending_keys.clear()
        try:
            self._phones_file.unlink(missing_ok=True)
        except OSError as e:
            print(f"[Dashboard] Couldn't delete the remembered phones: {e}")
        await self._drop_clients(4001)

    async def _drop_clients(self, code: int) -> None:
        for ws in list(self._clients):
            try:
                await ws.close(code=code)
            except Exception:
                pass
        self._clients.clear()

    # ── tokens, activity and rate limiting ───────────────────────────────

    def _touch(self) -> None:
        self._last_activity = time.time()

    def _token_valid(self, tok: str) -> bool:
        exp = self._tokens.get(tok)
        if exp is None:
            return False
        if exp <= time.time():
            self._tokens.pop(tok, None)
            self._token_keys.pop(tok, None)
            return False
        self._touch()
        return True

    def _issue_token(self, session_key: str) -> str:
        tok = secrets.token_urlsafe(32)
        self._tokens[tok] = time.time() + TOKEN_TTL_SECS
        self._token_keys[tok] = session_key
        self._aes_key(session_key)
        self._touch()
        return tok

    def _recent_fails(self, ip: str) -> list[float]:
        cutoff = time.time() - FAIL_WINDOW_SECS
        lst = [t for t in self._fails.get(ip, []) if t > cutoff]
        if lst:
            self._fails[ip] = lst
        else:
            self._fails.pop(ip, None)
        return lst

    def _blocked(self, ip: str) -> bool:
        return len(self._recent_fails(ip)) >= MAX_FAILS_PER_IP

    def _record_fail(self, ip: str) -> None:
        self._fails.setdefault(ip, []).append(time.time())
        total = sum(len(self._recent_fails(k)) for k in list(self._fails))
        if total >= MAX_FAILS_TOTAL and self._pending_keys:
            self._pending_keys.clear()
            self._log("Remote: too many wrong pairing attempts — all pairing codes cancelled.")
        elif len(self._fails.get(ip, [])) == MAX_FAILS_PER_IP:
            self._log(f"Remote: blocked {ip} for 10 minutes after repeated wrong pairing codes.")

    def _purge_expired(self) -> None:
        now = time.time()
        for tok in [t for t, exp in self._tokens.items() if exp <= now]:
            self._tokens.pop(tok, None)
            self._token_keys.pop(tok, None)
        gone = [d for d, s in self._device_sessions.items() if s.get("expires", 0) <= now]
        for dev in gone:
            self._device_sessions.pop(dev, None)
        if gone:
            self._save_phones()
        self._pending_keys = {k: v for k, v in self._pending_keys.items() if v > now}
        for ip in list(self._fails):
            self._recent_fails(ip)

    def _log(self, text: str) -> None:
        print(f"[Dashboard] {text}")
        if self._log_callback:
            try:
                self._log_callback(f"SYS: {text}")
            except Exception:
                pass

    def _aes_key(self, session_key: str) -> bytes:
        if session_key not in self._aes_cache:
            self._aes_cache[session_key] = _derive_key(session_key)
        return self._aes_cache[session_key]

    def _decrypt(self, token: str, enc_b64: str) -> str | None:
        sk = self._token_keys.get(token)
        if not sk:
            return None
        try:
            return _decrypt_cbc(self._aes_key(sk), enc_b64)
        except Exception:
            return None

    # ── callbacks ────────────────────────────────────────────────────────

    def set_wake_callback(self, fn) -> None:
        self._wake_callback = fn

    def set_connect_callback(self, fn) -> None:
        self._connect_callback = fn

    def set_log_callback(self, fn) -> None:
        self._log_callback = fn

    def set_interrupt_callback(self, fn) -> None:
        self._interrupt_callback = fn

    # ── Raya's voice on the phone ────────────────────────────────────────

    @property
    def has_speaker(self) -> bool:
        return bool(self._speakers)

    def send_voice(self, pcm24: bytes) -> None:
        """Queue Raya's voice (24 kHz int16) for the phones that play it."""
        self._to_speakers(pcm24)

    def flush_voice(self) -> None:
        """Stop talking on the phones now."""
        for sp in self._speakers.values():
            while not sp.q.empty():
                sp.q.get_nowait()
        self._to_speakers({"type": "voice_flush"})

    def _to_speakers(self, item) -> None:
        for ws, sp in list(self._speakers.items()):
            try:
                sp.q.put_nowait(item)
            except asyncio.QueueFull:                # minutes behind: that phone isn't really there
                self._drop_speaker(ws)

    def _drop_speaker(self, ws) -> None:
        sp = self._speakers.pop(ws, None)
        if sp is not None:
            sp.task.cancel()

    # ── approval cards on the phone ──────────────────────────────────────

    @staticmethod
    def _card_view(req) -> dict:
        """What the phone shows for a waiting approval: everything that will happen, in full."""
        card = getattr(req, "card", None)
        if card is not None:
            view = {"title": card.title, "note": card.note, "verb": card.verb or "Allow",
                    "fields": [{"label": f.label, "value": f.value} for f in card.fields]}
        else:
            view = {"title": req.title, "note": "", "verb": "Allow",
                    "fields": [{"label": "", "value": req.detail}] if req.detail else []}
        return view

    @staticmethod
    def _rev(view: dict) -> str:
        return _hash(json.dumps(view, sort_keys=True))[:16]

    def _card_msg(self, cid: str) -> dict:
        c = self._cards[cid]
        return {"type": "card", "id": cid, "rev": c["rev"], "left": max(0, round(c["until"] - time.time())), **c["view"]}

    async def track_card(self, req) -> None:
        """Show one waiting approval on the phones until somebody answers it anywhere."""
        cid, last = secrets.token_urlsafe(9), None
        try:
            while not req.event.is_set():
                view = self._card_view(req)
                rev = self._rev(view)
                if rev != last:                      # new, or changed by voice on the Mac
                    until = self._cards[cid]["until"] if last else time.time() + req.timeout
                    self._cards[cid] = {"req": req, "rev": rev, "view": view, "until": until}
                    last = rev
                    await self.broadcast(self._card_msg(cid), keep=False)
                await asyncio.sleep(0.2)
        finally:
            self._cards.pop(cid, None)
        d = getattr(req, "decision", None)
        ok = d.approved if d is not None else getattr(req, "approved", False)
        await self.broadcast({"type": "card_done", "id": cid, "approved": bool(ok)}, keep=False)

    def _answer_card(self, cid: str, rev: str, approve: bool) -> str:
        """ok | gone | changed"""
        c = self._cards.get(cid)
        if c is None or c["req"].event.is_set():
            return "gone"
        req = c["req"]
        if not approve:
            req.answer(False, "phone") if hasattr(req, "card") else req.answer(False)
            return "ok"
        # Only what the person read may be approved: compare with the card as it is now.
        lock = getattr(req, "_lock", None)
        if lock is None:
            if self._rev(self._card_view(req)) != rev:
                return "changed"
            req.answer(True)
            return "ok"
        return req.answer_if(lambda: self._rev(self._card_view(req)) == rev, "phone")

    # ── broadcast ────────────────────────────────────────────────────────

    def _home_changed(self, snap: dict) -> None:
        t = asyncio.get_running_loop().create_task(self.broadcast({"type": "home", **snap}, keep=False))
        self._home_tasks.add(t)
        t.add_done_callback(self._home_tasks.discard)

    async def broadcast(self, msg: dict, keep: bool = True) -> None:
        if msg.get("type") == "status":
            self._state, keep = msg.get("state", ""), False      # sent fresh to every new phone
        if keep:
            self._history.append(msg)
        if len(self._history) > 300:
            self._history = self._history[-300:]
        async def _send(ws):
            try:                                     # a phone that stopped reading mustn't hold Raya up
                await asyncio.wait_for(ws.send_json(msg), SEND_TIMEOUT_SECS)
            except Exception:
                self._clients.discard(ws)
                self._drop_speaker(ws)
        await asyncio.gather(*(_send(ws) for ws in list(self._clients)))

    # ── FastAPI app ───────────────────────────────────────────────────────

    def _build_app(self) -> "FastAPI":
        app = FastAPI(docs_url=None, redoc_url=None)

        def _auth(req: Request) -> bool:
            tok = req.headers.get("authorization", "").removeprefix("Bearer ").strip()
            return bool(tok) and self._token_valid(tok)

        def _client_ip(req) -> str:
            return req.client.host if req.client else "?"

        def _phone_name(req) -> str:
            ua = req.headers.get("user-agent", "")
            for k in ("iPhone", "iPad", "Android"):
                if k in ua:
                    return k
            return "Phone"

        _too_many = {"ok": False, "error": "Too many wrong codes. Wait 10 minutes and scan a new QR code."}

        # serve CryptoJS from local cache, fallback to CDN redirect
        @app.get("/static/crypto.js")
        async def serve_crypto():
            if _CRYPTOJS_FILE.exists():
                return FileResponse(str(_CRYPTOJS_FILE),
                                    media_type="application/javascript")
            from fastapi.responses import RedirectResponse
            return RedirectResponse(_CRYPTOJS_CDN)

        @app.get("/manifest.webmanifest")
        async def manifest():
            return FileResponse(str(STATIC_DIR / "manifest.webmanifest"), media_type="application/manifest+json")

        @app.get("/static/img/{name}")
        async def image(name: str):
            if name not in _IMAGES:
                return JSONResponse({"error": "Not found"}, status_code=404)
            return FileResponse(str(STATIC_DIR / "img" / name), headers={"Cache-Control": "max-age=86400"})

        @app.get("/static/app/{name}")
        async def asset(name: str):
            if name not in _ASSETS:
                return JSONResponse({"error": "Not found"}, status_code=404)
            font = name.endswith(".ttf")
            return FileResponse(str(STATIC_DIR / name), media_type=_ASSETS[name],
                                headers={"Cache-Control": "max-age=2592000" if font else "no-store"})

        # ── Home: what the ESP32 switches ─────────────────────────────────────

        async def _home_call(req: Request, do):
            """Run one Home request and answer with what is true afterwards."""
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            from home.hub import HomeError
            try:
                body = await req.json()
                assert isinstance(body, dict)
            except Exception:
                return JSONResponse({"error": "Bad request"}, status_code=400)
            try:
                await do(body)
            except HomeError as e:
                return JSONResponse({"ok": False, "error": e.code, "text": str(e), **self.home.snapshot()},
                                    status_code={"offline": 503, "timeout": 504, "unknown": 404}.get(e.code, 400))
            return JSONResponse({"ok": True, **self.home.snapshot()})

        @app.post("/api/home/set")
        async def home_set(req: Request):
            async def do(body):
                from home.hub import HomeError
                if not isinstance(body.get("on"), bool):
                    raise HomeError("bad", "Say on or off.")
                if body.get("id") == "all":
                    if body["on"]:
                        raise HomeError("bad", "Only everything off can be done at once.")
                    return await self.home.all_off()
                await self.home.set({str(body.get("id", "")): body["on"]})
            return await _home_call(req, do)

        @app.post("/api/home/rename")
        async def home_rename(req: Request):
            async def do(body):
                await self.home.rename(str(body.get("id", "")), str(body.get("name", "")))
            return await _home_call(req, do)

        @app.get("/login", response_class=HTMLResponse)
        async def login_page():
            return HTMLResponse(self._login_html)

        @app.get("/", response_class=HTMLResponse)
        async def index():
            # Auth is handled client-side via sessionStorage bearer token.
            # Server-side header auth can't work here because browser navigations
            # don't send custom headers (location.href doesn't carry Authorization).
            return HTMLResponse(self._app_html, headers={"Cache-Control": "no-store"})

        @app.post("/login")
        async def login(req: Request):
            ip = _client_ip(req)
            if self._blocked(ip):
                return JSONResponse(_too_many, status_code=429)
            try:
                body = await req.json()
            except Exception:
                return JSONResponse({"ok": False}, status_code=400)
            entered = str(body.get("pin", "")).strip().upper()
            now     = time.time()
            if entered in self._pending_keys and self._pending_keys[entered] > now:
                del self._pending_keys[entered]          # one-time use
                tok = self._issue_token(entered)
                if self._connect_callback:
                    self._connect_callback()
                asyncio.create_task(self.broadcast(
                    {"type": "sys", "text": "Remote connection established."}
                ))
                # Bearer token in response body — no cookies needed (works on any browser/HTTP)
                return JSONResponse({"ok": True, "token": tok, "device_token": self._remember_phone(_phone_name(req))})
            self._record_fail(ip)
            return JSONResponse({"ok": False, "error": "Invalid or expired key"},
                                status_code=401)

        @app.get("/auto-login")
        async def auto_login(req: Request, key: str = ""):
            """QR code target — validates one-time key, creates session, redirects phone."""
            now = time.time()
            ip  = _client_ip(req)
            if self._blocked(ip):
                return JSONResponse(_too_many, status_code=429)
            key = key.strip().upper()
            if not key or key not in self._pending_keys or self._pending_keys[key] <= now:
                if key:
                    self._record_fail(ip)
                return HTMLResponse(_note_page(
                    "This code has expired",
                    "In Raya on your Mac, open Settings, Remote, and press Show pairing code for a new one.",
                    # an old link opened again on a phone that is already paired
                    "<script>if(localStorage.getItem('raya_device_token'))location.replace('/login')</script>"),
                    status_code=401)

            del self._pending_keys[key]
            tok     = self._issue_token(key)
            dev_tok = self._remember_phone(_phone_name(req))

            if self._connect_callback:
                self._connect_callback()
            asyncio.create_task(self.broadcast(
                {"type": "sys", "text": "Remote connection established via QR code."}
            ))

            return HTMLResponse(_note_page("Connecting to Raya…", "", f"""<script>
  sessionStorage.setItem('raya_token','{tok}');
  sessionStorage.setItem('raya_key','{key}');
  localStorage.setItem('raya_device_token','{dev_tok}');
  location.replace('/');
</script>"""))

        @app.post("/api/device-login")
        async def device_login_ep(req: Request):
            """Return a fresh auth token for a previously paired device token."""
            ip = _client_ip(req)
            try:
                body = await req.json()
            except Exception:
                return JSONResponse({"ok": False}, status_code=400)
            dev_tok = str(body.get("device_token") or "").strip()
            dev     = self._device_sessions.get(_hash(dev_tok)) if dev_tok else None
            # A remembered phone always gets in, even while wrong codes from the same
            # address are being refused: its token can't be guessed.
            if dev is None or dev.get("expires", 0) <= time.time():
                if self._blocked(ip):
                    return JSONResponse(_too_many, status_code=429)
                if dev_tok:
                    self._record_fail(ip)
                return JSONResponse({"ok": False}, status_code=401)
            dev["expires"] = time.time() + DEVICE_TTL_SECS
            self._save_phones()
            session_key = secrets.token_urlsafe(24)      # new every time; never stored
            tok = self._issue_token(session_key)
            if self._connect_callback:
                self._connect_callback()
            return JSONResponse({"ok": True, "token": tok, "key": session_key})

        @app.post("/api/revoke-devices")
        async def revoke_devices(req: Request):
            """Invalidate all persistent device tokens (admin action)."""
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            count = len(self._device_sessions)
            await self.forget_phones()
            return JSONResponse({"ok": True, "revoked": count})

        @app.post("/api/approve")
        async def approve_ep(req: Request):
            """Answer an approval card shown on the phone."""
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            try:
                body = await req.json()
            except Exception:
                return JSONResponse({"error": "Bad request"}, status_code=400)
            approve = body.get("approve")
            if not isinstance(approve, bool):
                return JSONResponse({"error": "Bad request"}, status_code=400)
            cid = str(body.get("id", ""))
            r = self._answer_card(cid, str(body.get("rev", "")), approve)
            if r == "ok":
                return JSONResponse({"ok": True})
            return JSONResponse({"ok": False, "error": r}, status_code=409)

        @app.post("/api/command")
        async def command(req: Request):
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            body  = await req.json()
            token = req.headers.get("authorization", "").removeprefix("Bearer ").strip()
            enc   = body.get("enc", "")
            if enc:
                text = self._decrypt(token, enc)
                if text is None:
                    return JSONResponse({"error": "Decryption failed"}, status_code=400)
            else:
                text = (body.get("text") or "").strip()
            if text:
                # Every phone shows it; the one that sent it already does (same cid).
                await self.broadcast({"type": "log", "speaker": "user", "text": text,
                                      "cid": str(body.get("cid", ""))[:40]})
                await self._command_queue.put(text)
                if self._wake_callback:
                    self._wake_callback()
            return JSONResponse({"ok": True})

        @app.post("/api/wake")
        async def wake_ep(req: Request):
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            if self._wake_callback:
                self._wake_callback()
            return JSONResponse({"ok": True})

        # ── Phone mic real-time audio → Gemini Live ──────────────────────────

        @app.websocket("/ws/phone-audio")
        async def phone_audio_ws(websocket: WebSocket, token: str = ""):
            tok = token.strip()
            if not tok or not self._token_valid(tok):
                await websocket.close(code=4001)
                return
            await websocket.accept()
            if self._wake_callback:
                self._wake_callback()
            try:
                while True:
                    data = await websocket.receive_bytes()
                    if not self._token_valid(tok):   # signed out while talking
                        await websocket.close(code=4001)
                        return
                    if len(data) > 64000 or len(data) % 2:   # not 16-bit sound from our page
                        continue
                    if self._phone_audio_queue.full():       # drop the oldest rather than block
                        self._phone_audio_queue.get_nowait()
                    # An empty message means "I've finished talking".
                    self._phone_audio_queue.put_nowait({"data": data, "mime_type": "audio/pcm",
                                                        "at": time.monotonic()})
                    if data and self._wake_callback:         # she may have dozed off since Talk was tapped
                        self._wake_callback()
            except WebSocketDisconnect:
                pass

        # ── File sharing ──────────────────────────────────────────────────────

        def _safe_filename(raw: str) -> str:
            name = Path(raw).name                          # strip path components
            name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', name).strip(". ")
            return name or "upload"

        if _UPLOAD_OK:
            @app.post("/api/upload")
            async def upload_file(req: Request, file: UploadFile = FastAPIFile(...)):
                if not _auth(req):
                    return JSONResponse({"error": "Unauthorized"}, status_code=401)

                safe = _safe_filename(file.filename or "upload")
                dest = self._uploads_dir / safe
                stem, suffix = Path(safe).stem, Path(safe).suffix
                counter = 1
                while dest.exists():
                    dest = self._uploads_dir / f"{stem}_{counter}{suffix}"
                    counter += 1

                size = 0
                max_bytes = MAX_UPLOAD_MB * 1024 * 1024
                try:
                    with open(dest, "wb") as fout:
                        while True:
                            chunk = await file.read(65536)
                            if not chunk:
                                break
                            size += len(chunk)
                            if size > max_bytes:
                                fout.close()
                                dest.unlink(missing_ok=True)
                                return JSONResponse(
                                    {"error": f"File too large (max {MAX_UPLOAD_MB} MB)"},
                                    status_code=413,
                                )
                            fout.write(chunk)
                except Exception as exc:
                    try:
                        dest.unlink(missing_ok=True)
                    except Exception:
                        pass
                    return JSONResponse({"error": str(exc)}, status_code=500)

                asyncio.create_task(self.broadcast({
                    "type": "file_received",
                    "name": dest.name,
                    "size": size,
                    "saved_to": str(self._uploads_dir),
                }))
                return JSONResponse({"ok": True, "name": dest.name, "size": size})
        else:
            @app.post("/api/upload")
            async def upload_unavailable(req: Request):
                return JSONResponse(
                    {"error": "File uploads require: pip install python-multipart"},
                    status_code=503,
                )

        @app.get("/api/files")
        async def list_files(req: Request):
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            files = []
            try:
                for f in sorted(
                    (p for p in self._uploads_dir.iterdir() if p.is_file()),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                ):
                    files.append({"name": f.name, "size": f.stat().st_size})
            except Exception:
                pass
            return JSONResponse({"files": files})

        @app.get("/uploads/{filename}")
        async def download_file(filename: str, token: str = ""):
            # Auth via query param — browser <a download> can't send custom headers
            tok = token.strip()
            if not tok or not self._token_valid(tok):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            safe = re.sub(r'[/\\]', '', filename)
            path = self._uploads_dir / safe
            if not path.exists() or not path.is_file():
                return JSONResponse({"error": "Not found"}, status_code=404)
            return FileResponse(str(path), filename=safe)

        @app.websocket("/ws")
        async def ws_ep(websocket: WebSocket, token: str = ""):
            tok = token.strip()
            if not tok or not self._token_valid(tok):
                await websocket.close(code=4001)
                return
            await websocket.accept()
            self._clients.add(websocket)
            for entry in self._history[-50:]:
                try:
                    await websocket.send_json(entry)
                except Exception:
                    break
            try:
                await websocket.send_json({"type": "status", "state": self._state})
                await websocket.send_json({"type": "home", **self.home.snapshot()})
                for cid in list(self._cards):
                    await websocket.send_json(self._card_msg(cid))
                while True:
                    data = await websocket.receive_json()
                    self._touch()
                    if data.get("type") == "command":
                        enc = data.get("enc", "")
                        t   = self._decrypt(tok, enc) if enc else (data.get("text") or "").strip()
                        if t:
                            await self._command_queue.put(t)
                            if self._wake_callback:
                                self._wake_callback()
                    elif data.get("type") == "speaker":
                        if data.get("on") and websocket not in self._speakers:
                            self._speakers[websocket] = _Speaker(websocket)
                        elif not data.get("on"):
                            self._drop_speaker(websocket)
                    elif data.get("type") == "interrupt" and self._interrupt_callback:
                        self._interrupt_callback()
            except (WebSocketDisconnect, RuntimeError):
                pass                                 # the phone closed, or was signed out
            finally:
                self._clients.discard(websocket)
                self._drop_speaker(websocket)

        return app

    # ── start / stop ──────────────────────────────────────────────────────

    async def start(self) -> tuple[bool, str]:
        """Start both HTTPS listeners if they aren't running. Returns (ok, message).

        Port 8000 serves the QR link; 8001 is the same app for typing the address
        by hand (Chrome upgrades a bare IP:PORT to https, so it needs TLS too).
        """
        async with self._start_lock:
            if self.running:
                self._touch()
                return True, "already running"
            if not _DEPS_OK:
                return False, "fastapi/uvicorn not installed. Run: pip install fastapi \"uvicorn[standard]\" cryptography"

            self._ip = _local_ip()
            loop = asyncio.get_running_loop()
            if not await loop.run_in_executor(None, _ensure_cert, self._ip):
                return False, "could not create an HTTPS certificate, so the dashboard was not started"

            busy = [p for p in (PORT, PORT + 1) if not _port_free(p)]
            if busy:
                return False, f"port {busy[0]} is already in use by another program"

            for port in (PORT, PORT + 1):
                loop.run_in_executor(None, _ensure_network_access, port)
                cfg = uvicorn.Config(
                    self.app, host="0.0.0.0", port=port, log_level="warning",
                    ssl_keyfile=str(KEY_FILE), ssl_certfile=str(CERT_FILE),
                )
                server = uvicorn.Server(cfg)
                self._servers.append(server)
                self._server_tasks.append(asyncio.create_task(self._run_server(server)))

            # Wait (briefly) until both listeners are accepting connections.
            # A listener that fails removes itself from self._servers.
            def _all_up() -> bool:
                return len(self._servers) == 2 and all(s.started for s in self._servers)
            for _ in range(100):
                if _all_up() or len(self._servers) < 2:
                    break
                await asyncio.sleep(0.05)
            if not _all_up():
                await self.stop("failed to start")
                return False, "the HTTPS server did not start"

            self._touch()
            self._watchdog_task = asyncio.create_task(self._watchdog())
            self._log(f"Remote dashboard on — https://{self._ip}:{PORT} "
                      f"(stops after {IDLE_STOP_SECS // 60} min with no phone connected).")
            return True, "started"

    async def _run_server(self, server) -> None:
        try:
            await server.serve()
        except (SystemExit, Exception) as e:
            # uvicorn calls sys.exit() on startup errors; never let that end Raya.
            print(f"[Dashboard] Server stopped with an error: {e!r}")
        finally:
            if server in self._servers:
                self._servers.remove(server)

    async def stop(self, reason: str = "") -> None:
        """Stop the listeners and forget every session and paired phone."""
        servers, tasks = list(self._servers), list(self._server_tasks)
        self._servers.clear()
        self._server_tasks.clear()
        for s in servers:
            s.should_exit = True
        if self._private_server is None:             # phones on the Anywhere link stay signed in
            await self._sign_everyone_out()
        if tasks:
            await asyncio.wait(tasks, timeout=5)
        wd, self._watchdog_task = self._watchdog_task, None
        if wd and wd is not asyncio.current_task():
            wd.cancel()
        if servers:
            self._log(f"Remote dashboard off{f' ({reason})' if reason else ''}. "
                      "Press Remote Control to turn it on again.")

    async def _sign_everyone_out(self, code: int = 4002) -> None:
        # Revoke every credential first, so nothing is accepted while shutting down.
        self._tokens.clear()
        self._token_keys.clear()
        self._aes_cache.clear()
        self._device_sessions.clear()
        self._pending_keys.clear()
        await self._drop_clients(code)               # 4002: phone page shows "turned off on the computer"

    # ── "Always available": this computer only, carried by Tailscale ─────

    async def start_private(self, host: str, owner: str) -> tuple[bool, str]:
        """Listen on 127.0.0.1 for Tailscale. set_private_url() makes it official
        once Tailscale has the link up."""
        async with self._start_lock:
            if self._private_server is not None:
                return True, "already running"
            if not _DEPS_OK:
                return False, "fastapi/uvicorn not installed"
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as t:
                # Without this, a port we closed a moment ago still counts as taken.
                t.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    t.bind(("127.0.0.1", PRIVATE_PORT))
                except OSError:
                    return False, f"port {PRIVATE_PORT} is already in use by another program"
            # uvicorn takes the phone's address from X-Forwarded-For, but only from 127.0.0.1.
            server = uvicorn.Server(uvicorn.Config(PrivateGate(self.app, host, owner), host="127.0.0.1",
                                                   port=PRIVATE_PORT, log_level="warning"))
            self._private_server = server
            self._private_task = asyncio.create_task(self._run_private(server))
            for _ in range(100):
                if server.started or self._private_server is None:
                    break
                await asyncio.sleep(0.05)
            if not server.started:
                self._private_server = None
                server.should_exit = True
                return False, "the page did not start"
            self._device_sessions.update(self._saved_phones())
            self._private_purge = asyncio.create_task(self._purge_loop())
            return True, "started"

    def set_private_url(self, url: str) -> None:
        self._private_url = url

    async def _run_private(self, server) -> None:
        try:
            await server.serve()
        except (SystemExit, Exception) as e:
            print(f"[Dashboard] Always-available page stopped with an error: {e!r}")
        finally:
            if self._private_server is server:
                self._private_server, self._private_url = None, ""

    async def _purge_loop(self) -> None:
        while self._private_server is not None:
            await asyncio.sleep(60)
            self._purge_expired()

    async def stop_private(self) -> None:
        """Turn the Anywhere listener off. Remembered phones stay on file for next time."""
        server, task = self._private_server, self._private_task
        purge, self._private_purge = self._private_purge, None
        if purge:
            purge.cancel()
        if server is None:
            return
        self._private_server, self._private_url = None, ""
        server.should_exit = True
        await self._sign_everyone_out(1012)          # the phone keeps trying: Tailscale may be back in a moment
        if task:
            await asyncio.wait([task], timeout=5)

    async def _watchdog(self) -> None:
        """Expire old tokens and stop the server when nobody has used it for a while."""
        while self.running:
            await asyncio.sleep(30)
            self._purge_expired()
            if self._clients:
                self._touch()          # a phone is connected — keep running
                continue
            if time.time() - self._last_activity > IDLE_STOP_SECS:
                await self.stop(f"no phone connected for {IDLE_STOP_SECS // 60} minutes")
                return
