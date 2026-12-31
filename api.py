"""HTTP client and core process control for the Dela3 VPN engine.

The GTK app is a frontend for the Dela3 core: it talks to the core's
local control API (127.0.0.1:10820 by default) and authenticates with the
X-Local-Token from the core's data folder when one exists.
"""
from __future__ import annotations

import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 10820
IS_WINDOWS = os.name == "nt"
IS_MACOS = sys.platform == "darwin"
FROZEN = bool(getattr(sys, "frozen", False))


def app_root() -> Path:
    """The app's own folder: where its launcher/executable and core/ live.

    This is the folder the core's updater calls AppDir: on Windows and Linux
    it holds the app executable and a core/ folder.
    """
    if FROZEN:
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resource_dir() -> Path:
    """Folder with the bundled data files (style.css, flags, icons, sounds).

    In a PyInstaller build those are unpacked under sys._MEIPASS; in a source
    checkout or the Linux release folder they sit beside this module.
    """
    if FROZEN:
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parent


def no_window_kwargs() -> dict:
    """Popen keyword arguments that keep helper processes quiet."""
    if IS_WINDOWS:
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {"start_new_session": True}


class ApiError(Exception):
    def __init__(self, message: str, status: int | None = None, code: str = ""):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


class ApiClient:
    def __init__(self, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, token: str = ""):
        self.host = host
        self.port = port
        self.token = token

    def request(self, method: str, path: str, body=None, timeout: float = 20.0):
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if self.token:
            headers["X-Local-Token"] = self.token
        conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        try:
            conn.request(method, path, body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            status = resp.status
            ctype = resp.getheader("Content-Type", "") or ""
        except (OSError, http.client.HTTPException) as exc:
            raise ApiError(f"The VPN service is not reachable at {self.host}:{self.port} ({exc})", None, "unreachable") from exc
        finally:
            conn.close()
        if status >= 400:
            message = f"HTTP {status}"
            code = ""
            try:
                parsed = json.loads(raw.decode("utf-8", "replace"))
                if isinstance(parsed, dict):
                    message = parsed.get("error") or parsed.get("message") or message
                    code = str(parsed.get("code") or "")
            except Exception:
                text = raw.decode("utf-8", "replace").strip()
                if text:
                    message = text[:300]
            raise ApiError(message, status, code)
        if not raw:
            return None
        if "json" in ctype or path.split("?")[0] in ("/api/backup",):
            try:
                return json.loads(raw.decode("utf-8"))
            except Exception:
                pass
        return raw

    def get(self, path: str, timeout: float = 20.0):
        return self.request("GET", path, timeout=timeout)

    def get_bytes(self, path: str, timeout: float = 20.0):
        """GET raw bytes (e.g. an avatar image). Returns (content_type, bytes)."""
        headers = {"Accept": "image/*,*/*;q=0.8"}
        if self.token:
            headers["X-Local-Token"] = self.token
        conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        try:
            conn.request("GET", path, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            status = resp.status
            ctype = resp.getheader("Content-Type", "") or ""
        except (OSError, http.client.HTTPException) as exc:
            raise ApiError(f"The VPN service is not reachable at {self.host}:{self.port} ({exc})", None,
                           "unreachable") from exc
        finally:
            conn.close()
        if status != 200:
            message = f"HTTP {status}"
            code = ""
            try:
                parsed = json.loads(raw.decode("utf-8", "replace"))
                if isinstance(parsed, dict):
                    message = parsed.get("error") or parsed.get("message") or message
                    code = str(parsed.get("code") or "")
            except Exception:
                text = raw.decode("utf-8", "replace").strip()
                if text:
                    message = text[:300]
            raise ApiError(message, status, code)
        return ctype, raw

    def post(self, path: str, body=None, timeout: float = 20.0):
        return self.request("POST", path, body if body is not None else {}, timeout=timeout)

    def put(self, path: str, body=None, timeout: float = 20.0):
        return self.request("PUT", path, body if body is not None else {}, timeout=timeout)

    def delete(self, path: str, timeout: float = 20.0):
        return self.request("DELETE", path, timeout=timeout)

    # -- convenience API ----------------------------------------------
    def get_status(self):
        return self.get("/api/status")


def _read_token(data_dir: Path) -> str:
    try:
        return (data_dir / "local-api.token").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _port_open(host: str, port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


class CoreController:
    """Finds a running core (or starts one) and exposes a ready ApiClient."""

    def __init__(self, data_dir: str | None = None, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT,
                 allow_launch: bool = True):
        self.host = host
        self.port = port
        self.allow_launch = allow_launch
        self.explicit_dir = Path(data_dir).expanduser() if data_dir else None
        self.data_dir: Path | None = None
        self.api = ApiClient(host, port, "")
        self.launched = False
        self.process: subprocess.Popen | None = None
        self.error = ""

    # -- discovery -----------------------------------------------------
    def _probe(self, timeout: float = 2.0):
        client = ApiClient(self.host, self.port, "")
        try:
            status = client.get("/api/status", timeout=timeout)
            if isinstance(status, dict):
                return status
        except ApiError:
            return None
        return None

    def _apply_dir(self, data_dir: Path, status=None):
        self.data_dir = data_dir.resolve()
        self.api.token = _read_token(self.data_dir)
        return status

    @staticmethod
    def _exe(name: str) -> str:
        return name + ".exe" if os.name == "nt" else name

    @classmethod
    def data_home(cls) -> Path:
        """The app's default data folder, matching the core's DefaultDataDir.

        On Windows the app keeps user-data beside itself; on Linux and macOS
        it lives in the user's data folder, so updates can rename files
        between the app and its data.
        """
        if IS_WINDOWS:
            return cls.app_dir() / "user-data"
        if IS_MACOS:
            return Path.home() / "Library" / "Application Support" / "Dela3 VPN"
        base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
        return base / "dela3-vpn"

    @classmethod
    def app_dir(cls) -> Path:
        root = app_root()
        # A source checkout on Windows/Linux keeps its core in bin/ instead
        # of core/; the app's own folder is still the checkout root.
        return root

    def _candidate_dirs(self) -> list[Path]:
        here = app_root()
        cands: list[Path] = []
        env = os.environ.get("DELA3_VPN_DATA")
        if env:
            cands.append(Path(env).expanduser())
        if IS_WINDOWS:
            # The core's updater requires <appDir>/user-data on Windows.
            cands.append(here / "user-data")
            cands.append(self.data_home())
        else:
            portable = here / "user-data"
            if (here / "portable").is_file() or (portable / "accounts").is_dir():
                cands.append(portable)
            cands.append(self.data_home())
            cands.append(self.data_home() / "data")
        return cands

    def _find_core_binary(self) -> str | None:
        here = app_root()
        env = os.environ.get("DELA3_VPN_CORE")
        name = self._exe("dela3-core")
        options: list[Path] = []
        if env:
            options.append(Path(env).expanduser())
        options += [
            here / "core" / name,
            here / "bin" / name,
            here.parent / "bin" / name,
            Path.home() / ".local" / "bin" / name,
            Path("/usr/local/bin") / name,
        ]
        for opt in options:
            if opt.is_file() and os.access(opt, os.X_OK):
                return str(opt)
        return shutil.which("dela3-core")

    def find_tun_binary(self) -> str | None:
        """The TUN service program, normally beside the VPN service program."""
        env = os.environ.get("DELA3_VPN_TUN")
        name = self._exe("dela3-tun")
        options: list[Path] = []
        if env:
            options.append(Path(env).expanduser())
        core = self._find_core_binary()
        if core:
            options.append(Path(core).with_name(name))
        here = app_root()
        options.append(here / "core" / name)
        options.append(here / "bin" / name)
        for opt in options:
            if opt.is_file() and os.access(opt, os.X_OK):
                return str(opt)
        return shutil.which("dela3-tun")

    def shutdown(self):
        """Stop a VPN service this app started (closing its stdin ends it)."""
        proc, self.process = self.process, None
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=6)
        except Exception:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                pass

    def connect(self):
        """Resolve the data folder and make sure a core answers. Raises ApiError."""
        # 1. An already running core on this port wins; use its data folder.
        status = self._probe()
        if status is not None:
            found = status.get("data_dir")
            if self.explicit_dir is not None and found and Path(found) != self.explicit_dir.resolve():
                # Asked for a specific folder while another core runs: use the
                # requested folder for the token, keep talking to this port.
                self.data_dir = self.explicit_dir.resolve()
            elif found:
                self.data_dir = Path(found).resolve()
            else:
                self.data_dir = self.explicit_dir or self._candidate_dirs()[0]
            self.api.token = _read_token(self.data_dir)
            return status

        # 2. No core answers: choose a folder and launch the core binary.
        data_dir = self.explicit_dir
        if data_dir is None:
            cands = self._candidate_dirs()
            for cand in cands:
                if (cand / "accounts").is_dir() and any((cand / "accounts").iterdir()):
                    data_dir = cand
                    break
            if data_dir is None:
                data_dir = cands[0]
        data_dir = data_dir.expanduser().resolve()
        self.data_dir = data_dir
        self.api.token = _read_token(data_dir)
        if not self.allow_launch:
            raise ApiError(f"The VPN service is not running at {self.host}:{self.port}", None, "unreachable")
        binary = self._find_core_binary()
        if not binary:
            raise ApiError("The VPN service is not running and its program was not found "
                           "(set DELA3_VPN_CORE or put it in ./bin)", None, "no_core")
        if not data_dir.exists():
            data_dir.mkdir(parents=True, exist_ok=True)
        logs = data_dir / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        out = open(logs / "dela3-core.log", "ab")
        try:
            # -app mode hosts the whole-computer (TUN) session and follows this
            # app's lifetime: the service stops when the stdin pipe closes.
            kwargs = no_window_kwargs()
            proc = subprocess.Popen([binary, "-data-dir", str(data_dir), "-app"],
                                    stdin=subprocess.PIPE, stdout=out, stderr=out,
                                    close_fds=True, **kwargs)
            self.process = proc
        except OSError as exc:
            raise ApiError(f"Could not start the VPN service: {exc}", None, "no_core") from exc
        finally:
            out.close()
        self.launched = True
        deadline = time.time() + 15
        while time.time() < deadline:
            status = self._probe(timeout=1.0)
            if status is not None:
                self.api.token = _read_token(data_dir)
                return status
            if proc.poll() is not None:
                break
            time.sleep(0.25)
        self.shutdown()
        raise ApiError(f"The VPN service did not answer on {self.host}:{self.port} after starting it "
                       f"(see {logs / 'dela3-core.log'})", None, "no_core")

    # -- convenience API ----------------------------------------------
    def status(self):
        return self.api.get("/api/status")

    def get_status(self):
        return self.api.get("/api/status")

    def refresh_token(self):
        if self.data_dir:
            tok = _read_token(self.data_dir)
            if tok:
                self.api.token = tok


# -- small formatting helpers ------------------------------------------
def fmt_bytes(n) -> str:
    try:
        n = float(n or 0)
    except (TypeError, ValueError):
        return "0 B"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1000 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1000.0
    return "0 B"


def fmt_rate(n) -> str:
    return fmt_bytes(n) + "/s"


def fmt_duration(seconds) -> str:
    try:
        seconds = int(max(0, seconds))
    except (TypeError, ValueError):
        return "0s"
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h {m:02d}m"
    if m:
        return f"{m}m {s:02d}s"
    return f"{s}s"
