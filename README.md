# TailscaleDummy for Android

**Point at a folder. Get a public HTTPS URL.**

Share files from your phone over a public HTTPS link — no cloud upload, no account required for the free tunnel backends. Anyone with the URL can browse and download through a clean dark UI.

> Sibling of the Windows app: [ar-fullsend/TailscaleDummy](https://github.com/ar-fullsend/TailscaleDummy). This repo is **Android-only** and does not contain the Windows release.

## Features

| Feature | Notes |
|---|---|
| Folder pick | Native picker + common shortcuts (Downloads, Documents, …) |
| In-process file server | Pure Python `ThreadingHTTPServer` (no subprocess) |
| Remote browser UI | Dark listing + download UI |
| Optional share password | HTTP Basic auth on the public URL |
| Share path token | URL includes `/t/<token>/` for obscurity |
| Reverse HTTPS tunnel | Pure-Python SSH via paramiko (no native tunnel binaries) |
| Tunnel providers | **Pinggy** (port 443, best on mobile), **Serveo**, **LAN only** |

## Download

When releases are published, grab the latest `.apk` from the [Releases](https://github.com/ar-fullsend/TailscaleDummy-Android/releases) page and sideload it.

## Build the APK

**Requirements:** Linux, macOS, or Windows · Python 3.10+ · JDK 17 and Android SDK (Flet installs these on first build if missing).

```bash
git clone https://github.com/ar-fullsend/TailscaleDummy-Android.git
cd TailscaleDummy-Android

python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt flet-cli==0.86.2

# Split APKs per CPU arch (smaller sideload files)
./build.sh

# Or: universal APK
./build.sh fat

# Or: Play Store App Bundle
./build.sh aab
```

Output is under `build/apk/` (or `build/aab/`). Install:

```bash
adb install -r build/apk/*.apk
```

## Run without packaging (smoke test)

```bash
pip install -r requirements.txt
flet run main.py
```

## Usage on phone

1. Install the APK.
2. Grant storage / “All files” permission if you need folders outside the app sandbox.
3. Tap **Browse** or a shortcut and select a folder.
4. Optionally set a **share password** (recommended for public links).
5. Choose tunnel (**Pinggy** recommended on mobile data / restricted Wi‑Fi).
6. Tap **Deploy** → wait for **Live** → **Copy** the URL.
7. Tap **Stop** when finished. The URL stops working immediately.

## Security notes

- Files are served from the phone through an encrypted public tunnel (HTTPS at the edge). Free tunnel providers see connection metadata; this is not a private mesh.
- Anyone with the URL can list and download files while Deploy is active — use a share password for anything non-public.
- Stop the share when done.
- Path traversal outside the chosen folder is blocked by the file server.

## Project layout

```
main.py           # App UI + server + tunnels
pyproject.toml    # Flet / Android package config
requirements.txt
build.sh          # APK / AAB helper
README.md
```

## License

MIT
