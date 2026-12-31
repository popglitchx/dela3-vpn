#!/usr/bin/env bash
# Installs or updates Dela3 VPN for the current user on Linux from GitHub
# releases (no sudo needed):
#
#   curl -fsSL https://raw.githubusercontent.com/popglitchx/dela3-vpn/main/install.sh | bash
#
#   ./install.sh            install or update the desktop app
#   ./install.sh remove     remove the app (accounts and settings stay)
#   PURGE=1 ./install.sh remove   also remove accounts and settings
#
# What it does:
#   - downloads Dela3-VPN-<version>-Linux-<arch>.tar.gz (or
#     VERSION=v1.2.3) from the newest release on GitHub;
#   - unpacks it to ~/.local/opt/dela3-vpn (dela3-vpn launcher, app files,
#     core/dela3-core and core/dela3-tun);
#   - links ~/.local/bin/dela3-vpn and adds the desktop entry and icons;
#   - keeps accounts and settings in ~/.local/share/dela3-vpn (they are
#     never deleted by an update, and the app updates itself from then on).
#
# Environment: VERSION (a tag, default "latest"), BASE_URL (mirror serving
# the release files), APP_DIR, BIN_DIR, DATA_HOME.
set -euo pipefail

REPO="popglitchx/dela3-vpn"
VERSION="${VERSION:-latest}"
if [ "$VERSION" = "latest" ]; then
    BASE_URL="${BASE_URL:-https://github.com/$REPO/releases/latest/download}"
else
    case "$VERSION" in v*) ;; *) VERSION="v$VERSION" ;; esac
    BASE_URL="${BASE_URL:-https://github.com/$REPO/releases/download/$VERSION}"
fi

case "$(uname -m)" in
    x86_64 | amd64) ARCH=amd64 ;;
    aarch64 | arm64) ARCH=arm64 ;;
    *) echo "Dela3 VPN: unsupported processor $(uname -m) (Linux amd64 and arm64 are built)" >&2; exit 1 ;;
esac

DATA_HOME="${DATA_HOME:-${XDG_DATA_HOME:-$HOME/.local/share}}"
APP_DIR="${APP_DIR:-$HOME/.local/opt/dela3-vpn}"
BIN_DIR="${BIN_DIR:-$HOME/.local/bin}"
DATA_DIR="$DATA_HOME/dela3-vpn"
DESKTOP="$DATA_HOME/applications/io.github.dela3.Dela3Vpn.desktop"
ICON_BASE="$DATA_HOME/icons/hicolor"
COMMAND="${1:-install}"

say() { printf '  %s\n' "$*"; }

remove_app() {
    say "Removing $APP_DIR"
    rm -rf "$APP_DIR"
    rm -f "$BIN_DIR/dela3-vpn" "$DESKTOP"
    rm -f "$ICON_BASE/scalable/apps/io.github.dela3.Dela3Vpn"*.svg \
          "$ICON_BASE/256x256/apps/io.github.dela3.Dela3Vpn"*.png
    if [ "${PURGE:-0}" = "1" ]; then
        say "Removing accounts and settings in $DATA_DIR"
        rm -rf "$DATA_DIR"
        rm -rf "${XDG_CONFIG_HOME:-$HOME/.config}/dela3-vpn"
    else
        say "Kept accounts and settings in $DATA_DIR (PURGE=1 removes them too)"
    fi
    command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q "$DATA_HOME/applications" || true
    command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -q -t "$ICON_BASE" || true
    echo "Dela3 VPN removed."
}

if [ "$COMMAND" = "remove" ] || [ "$COMMAND" = "uninstall" ]; then
    remove_app
    exit 0
fi
if [ "$COMMAND" != "install" ]; then
    echo "Usage: $0 [install|remove]" >&2
    exit 2
fi

for tool in curl tar; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        echo "Dela3 VPN: $tool is required" >&2
        exit 1
    fi
done

archive="Dela3-VPN-$ARCH.tar.gz"
tmp="$(mktemp -d "${TMPDIR:-/tmp}/dela3-vpn-install.XXXXXX")"
trap 'rm -rf "$tmp"' EXIT
say "Downloading $BASE_URL/Dela3-VPN-Linux-$ARCH.tar.gz"
curl -fsSL --retry 3 -o "$tmp/$archive" "$BASE_URL/Dela3-VPN-Linux-$ARCH.tar.gz"
tar -xzf "$tmp/$archive" -C "$tmp"
if [ ! -x "$tmp/dela3-vpn/dela3-vpn" ] || [ ! -x "$tmp/dela3-vpn/core/dela3-core" ]; then
    echo "Dela3 VPN: the downloaded archive does not look like a Dela3 VPN release" >&2
    exit 1
fi

rm -rf "$APP_DIR"
mkdir -p "$(dirname "$APP_DIR")"
mv "$tmp/dela3-vpn" "$APP_DIR"
mkdir -p "$BIN_DIR" "$DATA_HOME/applications"
ln -sfn "$APP_DIR/dela3-vpn" "$BIN_DIR/dela3-vpn"

# Desktop entry with the absolute launcher path, so it works even when
# ~/.local/bin is not on the desktop session's PATH.
mkdir -p "$DATA_HOME/applications"
sed "s|^Exec=dela3-vpn|Exec=$APP_DIR/dela3-vpn|" "$APP_DIR/io.github.dela3.Dela3Vpn.desktop" > "$DESKTOP"
if [ -d "$ICON_BASE" ] || mkdir -p "$ICON_BASE/scalable/apps" "$ICON_BASE/256x256/apps"; then
    mkdir -p "$ICON_BASE/scalable/apps" "$ICON_BASE/256x256/apps"
    cp "$APP_DIR"/icons/io.github.dela3.Dela3Vpn*.svg "$ICON_BASE/scalable/apps/"
    cp "$APP_DIR"/icons/io.github.dela3.Dela3Vpn*.png "$ICON_BASE/256x256/apps/"
fi
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q "$DATA_HOME/applications" || true
command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -q -t "$ICON_BASE" || true

# Runtime dependencies: tell the user what to install if they are missing.
missing=""
for mod in "gi" "cairo"; do
    python3 -c "import $mod" >/dev/null 2>&1 || missing="$missing $mod"
done
if [ -z "$missing" ]; then
    python3 - <<'PY' >/dev/null 2>&1 || missing="gtk4/adwaita typelibs"
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw
PY
fi
if [ -n "$missing" ]; then
    echo "Dela3 VPN is installed at $APP_DIR, but Python needs:$missing"
    echo "  Debian/Ubuntu: sudo apt install python3 python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 python3-cairo"
    echo "  Fedora:        sudo dnf install python3-gobject gtk4 libadwaita python3-cairo"
    echo "  Arch:          sudo pacman -S python-gobject gtk4 libadwaita python-cairo"
fi

case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *) say "Note: $BIN_DIR is not in PATH; use $APP_DIR/dela3-vpn or the desktop entry." ;;
esac
echo "Dela3 VPN installed: $APP_DIR/dela3-vpn"
echo "Accounts and settings live in $DATA_DIR; updates are downloaded from GitHub and verified by the core."
