<div align="center">

# Dela3 VPN

**A fast, native desktop VPN client for Linux and Windows.**

[![Latest release](https://img.shields.io/github/v/release/popglitchx/dela3-vpn?style=flat-square&label=release)](https://github.com/popglitchx/dela3-vpn/releases/latest)
[![Release workflow](https://github.com/popglitchx/dela3-vpn/actions/workflows/release.yml/badge.svg)](https://github.com/popglitchx/dela3-vpn/actions/workflows/release.yml)
[![License](https://img.shields.io/badge/license-GPL--3.0-blue?style=flat-square)](LICENSE)
![Platforms](https://img.shields.io/badge/platforms-Linux%20%7C%20Windows-2f353d?style=flat-square)

</div>

Dela3 VPN is a GTK 4 / libadwaita desktop app for the Dela3 VPN core. It signs
in with your own Firefox Account, keeps a local proxy at `127.0.0.1:10810`,
and can route your whole computer through the VPN with TUN mode.

- **One-click connect** with Automatic (Recommended) or any country.
- **Locations** sorted by ping (lowest first), with a small sort menu for
  Lowest ping, Name (A-Z) or Default order.
- **Live map** with country borders, home and destination markers, a dashed
  violet route while connected, and hover preview from the country list.
- **Live stats**: session traffic, a smooth speed graph and a Ping row.
- **Multiple accounts**: add several Firefox Accounts; the core rotates them.
- **Whole-computer VPN** through the TUN service, one switch in Settings.
- **System tray**: Show, Connect, Disconnect, Settings and Quit. Closing the
  window keeps Dela3 VPN in the tray.
- **Signed auto-updates** from GitHub releases, verified by the core.

<p align="center">
  <img src="docs/screenshots/locations.png" alt="Dela3 VPN Locations page with countries sorted by ping" width="720">
</p>

## Installation

### Linux

```bash
curl -fsSL https://raw.githubusercontent.com/popglitchx/dela3-vpn/main/install.sh | bash
```

The installer downloads the latest release, unpacks it to
`~/.local/opt/dela3-vpn`, adds `~/.local/bin/dela3-vpn`, and installs the
desktop entry and icons. Run the same command again to update.

| Task | Command |
| --- | --- |
| Run | `dela3-vpn` or the **Dela3 VPN** desktop icon |
| Update | re-run the installer, or use **Restart & install** in the app |
| Remove (keep accounts and settings) | `curl -fsSL https://raw.githubusercontent.com/popglitchx/dela3-vpn/main/install.sh \| bash -s remove` |
| Remove everything, including data | `PURGE=1 ./install.sh remove` from a checkout |

Requirements: Python 3.11+ with PyGObject, GTK 4.10+, libadwaita 1.4+ and
pycairo.

```bash
# Debian / Ubuntu
sudo apt install python3 python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 python3-cairo
# Fedora
sudo dnf install python3 python3-gobject gtk4 libadwaita python3-cairo
# Arch Linux
sudo pacman -S python python-gobject gtk4 libadwaita python-cairo
```

Sound cues use the first available player: `pw-play`, `paplay`, `ffplay`,
`mpv` or `aplay`. Whole-computer VPN mode also needs systemd and `pkexec`.

Manual install from a release archive:

```bash
mkdir -p ~/.local/opt ~/.local/bin
tar -xzf Dela3-VPN-1.0.0-Linux-amd64.tar.gz -C ~/.local/opt
ln -sfn ~/.local/opt/dela3-vpn/dela3-vpn ~/.local/bin/dela3-vpn
cp ~/.local/opt/dela3-vpn/io.github.dela3.Dela3Vpn.desktop ~/.local/share/applications/
dela3-vpn
```

Prebuilt archives are available for Linux `amd64` and `arm64`.

### Windows

1. Download `Dela3-VPN-1.0.0-Windows-x64.zip` from
   [Releases](https://github.com/popglitchx/dela3-vpn/releases/latest).
2. Extract the `dela3-vpn` folder anywhere writable, for example
   `C:\Users\<you>\AppData\Local\Programs\dela3-vpn`.
3. Run `dela3-vpn.exe`.

No Python or GTK installation is needed; the folder ships its own runtime.
The app keeps accounts and settings in `user-data` beside `dela3-vpn.exe`.
Closing the window keeps it in the notification area; use the tray menu to
show it, connect, disconnect, open Settings or quit. Whole-computer VPN mode
asks for administrator rights the first time it is turned on.

> [!NOTE]
> The executables are not code-signed, so Windows SmartScreen may warn on
> first launch. Choose **More info** -> **Run anyway**. Release downloads
> are still verified with the signed checksums described below.

### Download verification

Every release publishes `SHA256SUMS.txt`, its Ed25519 signature
`SHA256SUMS.txt.sig`, versioned archives and fixed-name archives for the
built-in updater. The signing public key is embedded in the core binaries.

```bash
sha256sum -c SHA256SUMS.txt --ignore-missing
```

## Usage

1. Open **Accounts** and add your Firefox Account. Email codes,
   authenticator prompts, unblock codes or CAPTCHA challenges appear when
   Mozilla asks for them.
2. Pick a country on **Home**, or press **Quick Connect** to use Automatic.
3. Point apps at `127.0.0.1:10810` (SOCKS5 and HTTP), or turn on
   **Whole-computer VPN** in **Settings** to route everything.

On **Locations**, press **Test delays** to measure every country. The list
then shows the lowest ping on top; use the icon beside the search box to
switch between Lowest ping, Name (A-Z) and Default order. Automatic
(Recommended) stays pinned first.

## Auto-updates

Dela3 VPN updates itself from this repository's GitHub releases:

1. Every six hours (and on demand in **About** -> **Check for updates**), the
   app reads the latest release from the GitHub API, falling back to the
   core proxy when connected.
2. When the release is newer, the home banner and **About** offer the update.
   The core downloads the fixed-name archive in the background (through the
   VPN while connected).
3. The core verifies `SHA256SUMS.txt` against `SHA256SUMS.txt.sig` with the
   Ed25519 key built into the binary, confirms the signed version, swaps
   the app files and launches the new version.
4. **Restart & install** finishes the update. Accounts, settings and
   `user-data` are never touched.

Builds made without the release signing key cannot install updates
themselves; they offer a download link to the GitHub release instead.

## Build from source

Requirements: Go matching `core/go.mod`, Python 3.11+ to run the app,
`tar` and `gzip`. Windows packages are built in MSYS2 UCRT64 with GTK 4,
libadwaita, `python-gobject`, `python-cairo`, `python-pillow`,
`python-pystray` and `pyinstaller`.

```bash
# Linux (amd64 or arm64 of this machine)
./scripts/build-linux.sh        # -> dist/Dela3-VPN-*-Linux-<arch>.tar.gz

# Windows (inside MSYS2 UCRT64)
./scripts/build-windows.sh      # -> dist/Dela3-VPN-*-Windows-x64.zip

# Run from a checkout
python3 app.py                  # default data folder
python3 app.py --data-dir ./user-data
```

Release signing (needed for self-updates; CI gets it from the
`DELA3_VPN_SIGNING_KEY` secret):

```bash
cd core
go run ./tools/sign -keygen ~/.config/dela3-vpn/update-signing.key   # prints the public key
go run ./tools/sign ../dist/SHA256SUMS.txt                          # signs SHA256SUMS.txt
```

The checksum file must start with or contain a
`# Dela3 VPN version: <version>` line so the signed version is bound to the
files. `scripts/build-linux.sh` and `scripts/build-windows.sh` read
`DELA3_VPN_SIGNING_KEY` or `DELA3_VPN_SIGNING_KEY_FILE` and embed the
matching public key into `dela3-core` and `dela3-tun`.

### Continuous integration and releases

[`.github/workflows/release.yml`](.github/workflows/release.yml) runs on
every `v*` tag (and manually through `workflow_dispatch` without publishing):

1. **linux** builds the Linux release archives on `ubuntu-24.04`.
2. **windows** builds the Windows zip on `windows-latest` in MSYS2 UCRT64.
3. **release** writes `SHA256SUMS.txt`, signs it, generates release notes
   from the matching section of [CHANGELOG.md](CHANGELOG.md) plus install
   instructions, creates the GitHub Release and uploads the archives,
   `SHA256SUMS.txt` and `SHA256SUMS.txt.sig`.

To publish a version: update `APP_VERSION` in `app.py` and the top section
of `CHANGELOG.md`, commit with `./scripts/commit.sh`, then push a tag:

```bash
git tag v1.0.1 && git push origin v1.0.1
```

## Repository layout

| Path | Contents |
| --- | --- |
| `app.py`, `api.py`, `journey.py`, `place.py`, `sounds.py`, `tray.py`, `updater.py`, `worldmap.py` | Desktop app (Python, GTK 4, libadwaita) |
| `style.css` | App theme |
| `flags/` | 263 country flags (4x3 PNG) |
| `icons/` | App icons (PNG, SVG, ICO) |
| `sounds/` | Connect and disconnect chimes (MP3 + WAV) |
| `core/` | Go VPN core, TUN service, signing tool |
| `packaging/` | Desktop entry and Linux launcher |
| `scripts/` | Build scripts and `commit.sh` |
| `install.sh` | Linux user installer (`install`, `remove`, `PURGE=1`) |
| `.github/workflows/` | CI and release pipeline |
| `CHANGELOG.md` | Release notes shown on GitHub Releases |

## Data folders

| Platform | App | Data (accounts, config, logs, update cache) |
| --- | --- | --- |
| Linux | `~/.local/opt/dela3-vpn` | `~/.local/share/dela3-vpn` |
| Windows | folder containing `dela3-vpn.exe` | `user-data` beside `dela3-vpn.exe` |

Pass `--data-dir <path>` to use another folder. The local API token is
`local-api.token` inside the data folder.

## Contributing

Read [AGENTS.md](AGENTS.md). Commits go through `./scripts/commit.sh` so each
one records its type, what changed and the files touched:

```bash
./scripts/commit.sh -t fix -s locations -m "pin Recommended above ping-sorted countries" \
  -b "Keep Automatic (Recommended) first in both country lists" \
  -b "Hide its delay badge, which was misleading"
```

## Credits and license

- Flags: [lipis/flag-icons](https://github.com/lipis/flag-icons) (MIT).
- Sounds: Kenney Interface Sounds (CC0), see [sounds/CREDITS.md](sounds/CREDITS.md).
- Map geometry: Natural Earth 1:50m Admin 0 countries (public domain).
- License: [GPL-3.0](LICENSE). Third-party components in `core/` keep their
  own notices.

Dela3 VPN is an unofficial project. It is not made, owned, sponsored or
endorsed by Mozilla. It signs in with your own Firefox Account; Mozilla's
terms, quota and availability apply. The `user-data` folder holds account
credentials, so keep it private. The bundled web dashboard was removed;
only the local `/api/*` control API remains and it requires the
`X-Local-Token` header.
