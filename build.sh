#!/usr/bin/env bash
# Build the Android APK. Does not touch apps/flet-desktop (Windows product).
set -euo pipefail
cd "$(dirname "$0")"

echo "==> TailscaleDummy Android build"
echo "    Working dir: $(pwd)"

if ! command -v flet >/dev/null 2>&1; then
  echo "Installing flet-cli…"
  python3 -m pip install -q "flet-cli==0.86.2" "flet==0.86.2" "paramiko>=3.4,<4"
fi

MODE="${1:-apk}"
case "$MODE" in
  apk)
    echo "==> flet build apk --split-per-abi"
    flet build apk --split-per-abi -v
    echo "APK(s) under: $(pwd)/build/apk/"
    ;;
  aab)
    echo "==> flet build aab"
    flet build aab -v
    echo "AAB under: $(pwd)/build/aab/"
    ;;
  fat)
    echo "==> flet build apk (universal)"
    flet build apk -v
    echo "APK under: $(pwd)/build/apk/"
    ;;
  *)
    echo "Usage: $0 [apk|aab|fat]"
    exit 1
    ;;
esac
