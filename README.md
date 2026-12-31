<div align="center">

<img src="icons/io.github.dela3.Dela3Vpn.svg" alt="" width="112">

# Dela3 VPN

A native VPN client for Linux and Windows.

[![Latest release](https://img.shields.io/github/v/release/popglitchx/dela3-vpn?style=flat-square&label=release)](https://github.com/popglitchx/dela3-vpn/releases/latest)
[![Build](https://img.shields.io/github/actions/workflow/status/popglitchx/dela3-vpn/release.yml?style=flat-square)](https://github.com/popglitchx/dela3-vpn/actions/workflows/release.yml)
[![License](https://img.shields.io/badge/license-GPL--3.0-blue?style=flat-square)](LICENSE)
![Platforms](https://img.shields.io/badge/platform-Linux%20%7C%20Windows-lightgrey?style=flat-square)

[Installation](#installation) · [Usage](#usage) · [Building](docs/BUILDING.md) · [Changelog](CHANGELOG.md)

<img src="docs/screenshots/locations.png" alt="Locations page with countries sorted by ping" width="720">

</div>

Dela3 VPN is a GTK 4 / libadwaita app built on the Dela3 VPN core. It signs in with your Firefox Account and can run as a local proxy or route all system traffic.

> [!IMPORTANT]
> This is an unofficial project, not made, sponsored or endorsed by Mozilla. Mozilla's terms, quotas and availability apply to your account.

## Features

- Connect to a specific country, or let the app choose automatically
- Sort locations by latency or name
- Live map, session traffic, speed graph and ping
- Multiple Firefox Accounts with automatic rotation
- System-wide VPN through TUN mode
- System tray controls
- Automatic updates with signature verification

## Installation

### Linux

```bash
curl -fsSL https://raw.githubusercontent.com/popglitchx/dela3-vpn/main/install.sh | bash
```

This installs the latest release to `~/.local/opt/dela3-vpn`, with a desktop entry and a `dela3-vpn` command in `~/.local/bin`. Run it again to update.

Requires Python 3.11+, PyGObject, pycairo, GTK 4.10+ and libadwaita 1.4+. System-wide mode also requires systemd and `pkexec`.

```bash
# Debian / Ubuntu
sudo apt install python3 python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 python3-cairo

# Fedora
sudo dnf install python3 python3-gobject gtk4 libadwaita python3-cairo

# Arch Linux
sudo pacman -S python python-gobject gtk4 libadwaita python-cairo
```

<details>
<summary>Manual installation</summary>

Prebuilt archives are available for `amd64` and `arm64`. For example:

```bash
mkdir -p ~/.local/opt ~/.local/bin ~/.local/share/applications
tar -xzf Dela3-VPN-1.0.0-Linux-amd64.tar.gz -C ~/.local/opt
ln -sfn ~/.local/opt/dela3-vpn/dela3-vpn ~/.local/bin/dela3-vpn
cp ~/.local/opt/dela3-vpn/io.github.dela3.Dela3Vpn.desktop ~/.local/share/applications/
```

</details>

### Windows

1. Download the Windows x64 zip from the [latest release](https://github.com/popglitchx/dela3-vpn/releases/latest).
2. Extract it to a writable folder.
3. Run `dela3-vpn.exe`.

Python and GTK are bundled. System-wide mode asks for administrator rights.

> [!NOTE]
> The executables are not code-signed, so SmartScreen may warn on first launch. Verify your download, then choose **More info** → **Run anyway**.

### Verifying downloads

Each release includes `SHA256SUMS.txt` and an Ed25519 signature, `SHA256SUMS.txt.sig`. To check file integrity on Linux:

```bash
sha256sum -c SHA256SUMS.txt --ignore-missing
```

The built-in updater also verifies the signature before installing.

### Uninstalling

```bash
# Keep accounts and settings
curl -fsSL https://raw.githubusercontent.com/popglitchx/dela3-vpn/main/install.sh | bash -s remove

# Remove everything
curl -fsSL https://raw.githubusercontent.com/popglitchx/dela3-vpn/main/install.sh | PURGE=1 bash -s remove
```

On Windows, quit the app and delete its folder. This also deletes your accounts and settings.

## Usage

1. Open **Accounts** and add your Firefox Account.
2. Choose a country on **Home**, or press **Quick Connect**.
3. Point your apps to the local proxy at `127.0.0.1:10810` (SOCKS5 or HTTP), or enable **Whole-computer VPN** in **Settings**.

To compare latency, open **Locations** and press **Test delays**.

## Updates

The app checks GitHub for new releases every six hours, or on demand from **About** → **Check for updates**. Select **Restart & install** to apply an update. Accounts and settings are preserved.

Builds made without the release signing key link to the download page instead.

## Data and privacy

| Platform | Data location |
| --- | --- |
| Linux | `~/.local/share/dela3-vpn` |
| Windows | `user-data` next to `dela3-vpn.exe` |

Use `--data-dir <path>` to choose another location. This folder holds account credentials and the local API token, so keep it private.

## Contributing

See [AGENTS.md](AGENTS.md) for guidelines and [docs/BUILDING.md](docs/BUILDING.md) for build instructions.

## Credits

- Flags: [flag-icons](https://github.com/lipis/flag-icons) (MIT)
- Sounds: [Kenney Interface Sounds](sounds/CREDITS.md) (CC0)
- Map data: Natural Earth (public domain)

## License

[GPL-3.0](LICENSE). Third-party components in `core/` keep their own notices.
