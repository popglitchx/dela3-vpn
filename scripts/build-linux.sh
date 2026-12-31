#!/usr/bin/env bash
# Builds Dela3 VPN for Linux (amd64 or arm64, this machine's processor by
# default, or set ARCH=arm64 to cross-compile the Go binaries) into dist/:
#
#   dist/dela3-vpn/                              the unpacked app folder
#   dist/Dela3-VPN-<version>-Linux-<arch>.tar.gz  versioned release file
#   dist/Dela3-VPN-Linux-<arch>.tar.gz            fixed name (updater, latest/download)
#
# The archive's top folder is dela3-vpn/: dela3-vpn (launcher), app.py and
# the other Python modules, style.css, flags/, icons/, sounds/, packaging/,
# and core/dela3-core + core/dela3-tun. The core's self-updater replaces the
# launcher's files with the next release's, so the layout must match
# core/internal/update/untar.go (app "dela3-vpn", core "core/dela3-core").
#
# Environment:
#   APP_VERSION                 release version (default: APP_VERSION in app.py)
#   ARCH                        amd64 or arm64 (default: this machine's processor arm64/amd64)
#   DELA3_VPN_SIGNING_KEY       base64 Ed25519 seed (CI secret) to embed the update key
#   DELA3_VPN_SIGNING_KEY_FILE  file holding that seed (default: ~/.config/dela3-vpn/update-signing.key when present)
#   SKIP_GO=1                   reuse bin/dela3-core and bin/dela3-tun
#
# Needs Go (go.mod's version), python3 and tar/gzip. The app itself runs on
# the user's Python 3 with python3-gi, gir1.2-gtk-4.0, gir1.2-adw-1 and
# python3-cairo.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"

version="${APP_VERSION:-$(sed -n 's/^APP_VERSION = "\(.*\)"/\1/p' app.py | head -1)}"
if [ -z "$version" ]; then
    echo "build-linux: could not read APP_VERSION from app.py" >&2
    exit 1
fi
if [ -n "${ARCH:-}" ]; then
    case "$ARCH" in
        x86_64 | amd64) arch=amd64 ;;
        aarch64 | arm64) arch=arm64 ;;
        *) echo "build-linux: unsupported ARCH=$ARCH (use amd64 or arm64)" >&2; exit 1 ;;
    esac
else
    case "$(uname -m)" in
        x86_64 | amd64) arch=amd64 ;;
        aarch64 | arm64) arch=arm64 ;;
        *) arch="$(uname -m)" ;;
    esac
fi

if [ -z "${DELA3_VPN_SIGNING_KEY:-}" ] && [ -z "${DELA3_VPN_SIGNING_KEY_FILE:-}" ] \
    && [ -f "$HOME/.config/dela3-vpn/update-signing.key" ]; then
    DELA3_VPN_SIGNING_KEY_FILE="$HOME/.config/dela3-vpn/update-signing.key"
    export DELA3_VPN_SIGNING_KEY_FILE
fi

mkdir -p dist
stage="dist/dela3-vpn"
rm -rf "$stage"
mkdir -p "$stage/core" "$stage/flags" "$stage/icons" "$stage/sounds" "$stage/packaging"

# ---- Go core and TUN service -------------------------------------------
ldflags="-s -w -X github.com/dela3/dela3-vpn/core/internal/version.Current=$version"
pub=""
if [ -n "${DELA3_VPN_SIGNING_KEY:-}" ] || [ -n "${DELA3_VPN_SIGNING_KEY_FILE:-}" ]; then
    pub="$(cd core && go run ./tools/sign -public)"
else
    echo "build-linux: warning: no update signing key; this build cannot install updates by itself" >&2
fi
if [ -n "$pub" ]; then
    ldflags="$ldflags -X github.com/dela3/dela3-vpn/core/internal/signing.Key=$pub"
fi
if [ "${SKIP_GO:-0}" = "1" ]; then
    cp bin/dela3-core bin/dela3-tun "$stage/core/"
else
    (cd core && GOOS=linux GOARCH="$arch" CGO_ENABLED=0 go build -trimpath -ldflags "$ldflags" -o "$root/$stage/core/dela3-core" ./cmd/dela3-core)
    (cd core && GOOS=linux GOARCH="$arch" CGO_ENABLED=0 go build -trimpath -ldflags "$ldflags" -o "$root/$stage/core/dela3-tun" ./cmd/dela3-tun)
fi

# ---- app files -----------------------------------------------------------
cp app.py api.py journey.py place.py sounds.py tray.py updater.py worldmap.py style.css "$stage/"
cp -r flags/. "$stage/flags/"
rm -rf "$stage/flags/__pycache__"
cp icons/*.png icons/*.svg "$stage/icons/"
cp sounds/connect.mp3 sounds/disconnect.mp3 sounds/connect.wav sounds/disconnect.wav sounds/CREDITS.md "$stage/sounds/" 2>/dev/null \
    || cp sounds/connect.mp3 sounds/disconnect.mp3 sounds/connect.wav sounds/disconnect.wav "$stage/sounds/"
cp packaging/io.github.dela3.Dela3Vpn.desktop "$stage/"
cp packaging/linux/dela3-vpn "$stage/dela3-vpn"
chmod 755 "$stage/dela3-vpn"
# The core's self-updater reads the versioned/fixed asset names; keep the
# TUN binary executable too.
chmod 755 "$stage/core/dela3-core" "$stage/core/dela3-tun"

# ---- archives ------------------------------------------------------------
versioned="Dela3-VPN-$version-Linux-$arch.tar.gz"
fixed="Dela3-VPN-Linux-$arch.tar.gz"
rm -f "dist/$versioned" "dist/$fixed"
tar -C dist -czf "dist/$versioned" dela3-vpn
cp "dist/$versioned" "dist/$fixed"

cat <<EOF
build-linux: built Dela3 VPN $version for Linux/$arch
  dist/$versioned
  dist/$fixed
  signing key: ${pub:-none}
EOF
