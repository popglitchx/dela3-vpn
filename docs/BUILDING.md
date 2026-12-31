# Building Dela3 VPN

## Requirements

- Go (version in `core/go.mod`)
- Python 3.11+
- `tar` and `gzip`
- Windows: MSYS2 UCRT64 with GTK 4, libadwaita, `python-gobject`, `python-cairo`, `python-pillow`, `python-pystray` and `pyinstaller`

## Build and run

```bash
./scripts/build-linux.sh     # dist/Dela3-VPN-*-Linux-<arch>.tar.gz
./scripts/build-windows.sh   # dist/Dela3-VPN-*-Windows-x64.zip (in MSYS2 UCRT64)

python3 app.py               # run from a checkout
```

## Release signing

Self-updates require signed releases. CI reads the key from the `DELA3_VPN_SIGNING_KEY` secret. The build scripts also accept `DELA3_VPN_SIGNING_KEY_FILE`, and embed the public key into `dela3-core` and `dela3-tun`.

```bash
cd core
go run ./tools/sign -keygen ~/.config/dela3-vpn/update-signing.key   # prints the public key
go run ./tools/sign ../dist/SHA256SUMS.txt
```

`SHA256SUMS.txt` must contain the line `# Dela3 VPN version: <version>`.

## Publishing a release

1. Update `APP_VERSION` in `app.py` and the top section of `CHANGELOG.md`.
2. Commit with `./scripts/commit.sh`.
3. Tag and push:

```bash
git tag v1.0.1 && git push origin v1.0.1
```

The [release workflow](../.github/workflows/release.yml) builds both platforms, signs the checksums and publishes the GitHub release.
