# Changelog

All notable changes to Dela3 VPN are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project
uses [Semantic Versioning](https://semver.org/).

## [1.0.0] - 2026-12-31

First public Dela3 VPN release: a GTK 4 / libadwaita desktop client for the
Dela3 VPN core (Mozilla Firefox VPN sign-in, local SOCKS5/HTTP proxy and
whole-PC TUN mode).

### Added

- Dela3 VPN desktop app (`io.github.dela3.Dela3Vpn`) with Home, Locations,
  Accounts, Settings, Logs and About pages, written in Python with GTK 4 and
  libadwaita.
- Whole-computer VPN mode through the core TUN service, one-click Quick
  Connect, location picker with country flags (263 flags) and per-country
  ping.
- Interactive world map: Natural Earth geometry, drag to pan, zoom buttons
  and wheel zoom, horizontal world wrap, highlighted destination, home and
  destination markers, a dashed glowing violet route while connected, and a
  hover preview that glides to countries in the list.
- Live speed area chart and session traffic footer, plus a "Ping" row
  refreshed every few seconds while connected.
- Connect and disconnect sound cues, with a mute switch in Settings.
- System tray icon with a Show / Connect / Disconnect / Settings / Quit
  menu and no hover popup. Closing the window keeps the app in the tray.
- Desktop entry with Quick Connect, Disconnect and Settings actions.
- Automatic updates from this GitHub repository: the app checks the latest
  release, asks the core to download it in the background (through the VPN
  when connected), verifies the release's Ed25519-signed `SHA256SUMS.txt`
  and installs it with a "Restart & install" button in the banner and the
  About page.
- Windows support: portable zip with a bundled Python/GTK runtime, Windows
  notification-area icon, `winsound` chimes, data kept in `user-data` next
  to the executable.
- Linux support: release tarball, `install.sh` user installer with desktop
  entry and icons, and a self-updating layout for the signed updater.
- GitHub Actions release workflow that builds Linux (amd64/arm64) and
  Windows (x64) packages, signs the checksums and publishes a release on
  every `v*` tag.

### Changed

- Rebranded the app, icons, desktop entry, core module and binaries to
  Dela3 VPN (`io.github.dela3.Dela3Vpn`, `dela3-vpn`, `dela3-core`,
  `dela3-tun`).
- The map opens in a larger window (1100x740 by default, 900x620 minimum)
  at a closer zoom, so countries appear larger and land borders are drawn
  at a higher raster resolution.
- Removed the exit IP block from the connection card.
- Removed the bundled web dashboard; only the local `/api/*` control API
  remains (it still requires the local token).

### Fixed

- Tray context menu not opening: the DBusMenu root layout is now built
  correctly and answers `GetLayout` immediately.
