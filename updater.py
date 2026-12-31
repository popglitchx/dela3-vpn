"""Update discovery and installation helpers for Dela3 VPN.

The app finds a newer release on GitHub (releases/latest) and asks the Go
core to download and install it: the core verifies the release's signed
SHA256SUMS.txt (Ed25519, key built into the core) and swaps the app's files
through its own updater (POST /api/update/download, /api/update/install).
This module only does the GitHub lookup and version comparison, plus the
download link for builds whose core cannot install updates by itself.
"""
from __future__ import annotations

import json
import re
import sys
import urllib.error
import urllib.request

REPO = "popglitchx/dela3-vpn"
RELEASES_PAGE = f"https://github.com/{REPO}/releases"
API_LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
USER_AGENT = "Dela3-VPN"


class UpdaterError(Exception):
    pass


def parse_version(value) -> tuple[int, int, int] | None:
    """Parse "1.2.3" or "v1.2.3" (ignoring a -suffix) into a tuple."""
    if not isinstance(value, str):
        return None
    m = re.match(r"^\s*v?(\d+)\.(\d+)\.(\d+)", value)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def is_newer(candidate, current) -> bool:
    c, cur = parse_version(candidate), parse_version(current)
    if c is None or cur is None:
        return False
    return c > cur


def release_url(version: str) -> str:
    return f"https://github.com/{REPO}/releases/tag/v{version}"


def download_url(version: str) -> str:
    """The release page, where every platform's file is listed."""
    return f"https://github.com/{REPO}/releases/download/v{version}/"


def _openers(proxy: str | None):
    """urllib openers to try in turn: direct, then through the local proxy."""
    out = [urllib.request.build_opener()]
    if proxy:
        host = proxy if proxy.startswith("http://") or proxy.startswith("https://") else f"http://{proxy}"
        out.insert(0, urllib.request.build_opener(urllib.request.ProxyHandler({"http": host, "https": host})))
    return out


def fetch_latest(current: str, proxy: str | None = None, timeout: float = 8.0) -> dict | None:
    """Return the newest published release if it is newer than current.

    Returns None when the latest release is not newer. Raises UpdaterError
    when no release could be fetched.
    """
    req = urllib.request.Request(API_LATEST, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": f"{USER_AGENT}/{current}",
    })
    last_error: Exception | None = None
    for opener in _openers(proxy):
        try:
            with opener.open(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            break
        except urllib.error.HTTPError as exc:
            last_error = exc
            if exc.code == 404:
                raise UpdaterError(f"No releases published yet ({RELEASES_PAGE})") from exc
        except Exception as exc:  # noqa: BLE001
            last_error = exc
    else:
        raise UpdaterError(_friendly_error(last_error))
    if not isinstance(data, dict):
        raise UpdaterError("Unexpected answer from GitHub")
    tag = str(data.get("tag_name") or "").strip()
    version = parse_version(tag)
    if version is None:
        raise UpdaterError("The latest release has no version tag")
    if not is_newer(".".join(map(str, version)), current):
        return None
    assets = []
    for asset in data.get("assets") or []:
        if isinstance(asset, dict) and asset.get("name"):
            assets.append(str(asset["name"]))
    vtext = ".".join(map(str, version))
    return {
        "version": vtext,
        "tag": tag,
        "url": str(data.get("html_url") or release_url(vtext)),
        "page": str(data.get("html_url") or release_url(vtext)),
        "notes": str(data.get("body") or ""),
        "published": str(data.get("published_at") or ""),
        "assets": assets,
    }


def _friendly_error(exc: Exception | None) -> str:
    if isinstance(exc, urllib.error.URLError):
        reason = exc.reason
        if isinstance(reason, TimeoutError) or "timed out" in str(reason):
            return "GitHub did not answer in time"
        return f"GitHub could not be reached ({reason})"
    if exc is None:
        return "GitHub could not be reached"
    return f"Update check failed ({exc})"


def release_download_url(info: dict) -> str:
    """Where a manual download of this release's files starts.

    Builds whose core cannot self-update open this in the browser, so point
    at the release page (which lists every asset), never at a bare folder URL.
    """
    info = info or {}
    for key in ("url", "page"):
        if info.get(key):
            return str(info[key])
    v = info.get("version") or ""
    return release_url(v) if v else RELEASES_PAGE


def platform_asset_names(version: str) -> list[str]:
    """Candidate release asset names for this computer."""
    v = version
    if sys.platform.startswith("win"):
        return [f"Dela3-VPN-{v}-Windows-x64.zip", "Dela3-VPN-Windows-x64.zip"]
    if sys.platform == "darwin":
        return [f"Dela3-VPN-{v}-macOS.tar.gz", "Dela3-VPN-macOS.tar.gz"]
    import platform
    arch = platform.machine().lower()
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(arch, arch)
    return [f"Dela3-VPN-{v}-Linux-{arch}.tar.gz", f"Dela3-VPN-Linux-{arch}.tar.gz"]
