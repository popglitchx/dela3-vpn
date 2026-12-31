# Dela3 VPN

A fast VPN app for Linux and Windows. It signs in with your Firefox Account,
keeps a local proxy at `127.0.0.1:10810`, and can protect the whole computer.

## Install on Linux

```bash
curl -fsSL https://raw.githubusercontent.com/popglitchx/dela3-vpn/main/install.sh | bash
```

That is it. It downloads the latest release, puts the app in
`~/.local/opt/dela3-vpn`, adds the `dela3-vpn` command and the desktop icon.
Run it again to update. To remove it: `~/.local/opt/dela3-vpn` and the
`dela3-vpn` launcher (or run the installer with `remove`).

Needs Python 3 with GTK 4 and libadwaita:

```bash
# Ubuntu / Debian
sudo apt install python3 python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 python3-cairo
```

## Install on Windows

1. Download `Dela3-VPN-Windows-x64.zip` from
   [Releases](https://github.com/popglitchx/dela3-vpn/releases/latest).
2. Extract the `dela3-vpn` folder anywhere you like.
3. Run `dela3-vpn.exe`.

Nothing else to install. Accounts and settings stay in `user-data` beside
the exe.

## Use

1. Open **Accounts** and add your Firefox Account.
2. Press **Quick Connect** on **Home**.
3. Apps can use the proxy at `127.0.0.1:10810`, or turn on
   **Whole-computer VPN** in Settings.

Closing the window keeps Dela3 VPN in the tray. Use the tray menu to show
it, connect, disconnect, open Settings or quit.

## Updates

Dela3 VPN checks GitHub for new releases by itself. When one is out, the
banner offers **Restart & install**. You can also check in **About**.

## Build from source

```bash
./scripts/build-linux.sh      # Linux -> dist/Dela3-VPN-*-Linux-*.tar.gz
./scripts/build-windows.sh    # inside MSYS2 UCRT64 -> dist/Dela3-VPN-*-Windows-x64.zip
```

Run from source with `python3 app.py`. Pushing a `v*` tag runs the release
workflow in `.github/workflows/release.yml`.

## Notes

- Unofficial project, not affiliated with Mozilla. You use your own
  Firefox Account and Mozilla's terms apply.
- `user-data` holds your account credentials. Keep it private.
- License: GPL-3.0 (see [LICENSE](LICENSE)). Changes are listed in
  [CHANGELOG.md](CHANGELOG.md).
