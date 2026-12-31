#!/usr/bin/env bash
# Builds the Windows package of Dela3 VPN inside MSYS2 (UCRT64 environment):
#
#   C:\msys64\ucrt64.exe -c "cd /c/path/to/dela3-vpn && ./scripts/build-windows.sh"
#
# or in CI through msys2/setup-msys2 (msystem: UCRT64). It writes:
#
#   dist/Dela3-VPN-<version>-Windows-x64.zip   versioned release file
#   dist/Dela3-VPN-Windows-x64.zip             fixed name (updater, latest/download)
#
# Each zip has a top folder dela3-vpn/ holding dela3-vpn.exe (PyInstaller
# onedir build), its _internal/ runtime (Python, PyGObject, GTK 4,
# libadwaita, pystray), and core/dela3-core.exe + core/dela3-tun.exe. The
# app keeps its data in user-data beside the exe, which the core's
# self-updater requires on Windows (core/internal/update/process_windows.go).
#
# MSYS2 packages needed (pacman -S --needed):
#   mingw-w64-ucrt-x86_64-gtk4 mingw-w64-ucrt-x86_64-libadwaita
#   mingw-w64-ucrt-x86_64-python-gobject mingw-w64-ucrt-x86_64-python-cairo
#   mingw-w64-ucrt-x86_64-python-pillow mingw-w64-ucrt-x86_64-pyinstaller
#   mingw-w64-ucrt-x86_64-python-pystray (or pip install pystray) zip
#
# Environment: APP_VERSION, DELA3_VPN_SIGNING_KEY,
# DELA3_VPN_SIGNING_KEY_FILE, SKIP_GO=1 (see build-linux.sh).
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"

version="${APP_VERSION:-$(sed -n 's/^APP_VERSION = "\(.*\)"/\1/p' app.py | head -1)}"
if [ -z "$version" ]; then
    echo "build-windows: could not read APP_VERSION from app.py" >&2
    exit 1
fi

if [ -z "${DELA3_VPN_SIGNING_KEY:-}" ] && [ -z "${DELA3_VPN_SIGNING_KEY_FILE:-}" ] \
    && [ -f "$HOME/.config/dela3-vpn/update-signing.key" ]; then
    DELA3_VPN_SIGNING_KEY_FILE="$HOME/.config/dela3-vpn/update-signing.key"
    export DELA3_VPN_SIGNING_KEY_FILE
fi

work="dist/.win"
stage="dist/.win/stage/dela3-vpn"
rm -rf "$work"
mkdir -p "$stage/core"

# ---- Go core and TUN service (.exe) --------------------------------------
ldflags="-s -w -X github.com/dela3/dela3-vpn/core/internal/version.Current=$version"
pub=""
if [ -n "${DELA3_VPN_SIGNING_KEY:-}" ] || [ -n "${DELA3_VPN_SIGNING_KEY_FILE:-}" ]; then
    pub="$(cd core && go run ./tools/sign -public)"
else
    echo "build-windows: warning: no update signing key; this build cannot install updates by itself" >&2
fi
if [ -n "$pub" ]; then
    ldflags="$ldflags -X github.com/dela3/dela3-vpn/core/internal/signing.Key=$pub"
fi
if [ "${SKIP_GO:-0}" = "1" ]; then
    cp bin/dela3-core.exe bin/dela3-tun.exe "$stage/core/"
else
    (cd core && go build -trimpath -ldflags "$ldflags" -o "$root/$stage/core/dela3-core.exe" ./cmd/dela3-core)
    (cd core && go build -trimpath -ldflags "$ldflags" -o "$root/$stage/core/dela3-tun.exe" ./cmd/dela3-tun)
fi

# ---- Python app (PyInstaller onedir) -------------------------------------
# PyInstaller resolves --add-data and --icon relative to the spec folder
# (--specpath), not the current folder, and MSYS2's native Python wants
# Windows-style drive paths. cygpath -m gives D:/... on Windows; on a plain
# Linux test run it is missing and the absolute POSIX path is used as is.
winpath() {
    if command -v cygpath >/dev/null 2>&1; then
        cygpath -m "$1"
    else
        printf '%s\n' "$1"
    fi
}
wroot="$(winpath "$root")"
wwork="$(winpath "$work")"
pyi_args=(
    --noconfirm --clean --windowed
    --name dela3-vpn
    --icon "$wroot/icons/io.github.dela3.Dela3Vpn.ico"
    --distpath "$wwork/dist"
    --workpath "$wwork/build"
    --specpath "$wwork"
    --paths "$wroot"
    --add-data "$wroot/style.css;."
    --add-data "$wroot/flags;flags"
    --add-data "$wroot/icons;icons"
    --add-data "$wroot/sounds;sounds"
    --hidden-import pystray._win32
    --collect-submodules pystray
    --exclude-module tkinter
    --exclude-module numpy
    "$wroot/app.py"
)
python -m PyInstaller "${pyi_args[@]}"

built="$work/dist/dela3-vpn"
if [ ! -f "$built/dela3-vpn.exe" ]; then
    echo "build-windows: PyInstaller did not produce dela3-vpn.exe" >&2
    exit 1
fi
cp -r "$built/." "$stage/"

# ---- zip -----------------------------------------------------------------
versioned="Dela3-VPN-$version-Windows-x64.zip"
fixed="Dela3-VPN-Windows-x64.zip"
rm -f "dist/$versioned" "dist/$fixed"
python - "$work/stage" "dist/$versioned" <<'PY'
import os
import sys
import zipfile

base, out = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
    for root, dirs, files in os.walk(base):
        dirs.sort()
        for name in sorted(files):
            full = os.path.join(root, name)
            rel = os.path.relpath(full, base).replace(os.sep, "/")
            zf.write(full, rel)
print("zip:", out)
PY
cp "dist/$versioned" "dist/$fixed"

cat <<EOF
build-windows: built Dela3 VPN $version for Windows x64
  dist/$versioned
  dist/$fixed
  signing key: ${pub:-none}
EOF
