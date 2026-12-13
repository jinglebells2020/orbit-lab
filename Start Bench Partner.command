#!/bin/bash
set -e
bench_app=$(cd "$(dirname "$0")" && pwd -P)
cd "$bench_app"
. ./mac_python.sh
if [ ! -x .venv/bin/python ]; then
    if [ -e .venv ]; then
        echo "This folder contains an incomplete .venv. Move it aside, then open the launcher again."
        exit 1
    fi
    bench_python=$(bench_select_python)
    "$bench_python" -m venv .venv
fi
bench_python="$bench_app/.venv/bin/python"
if ! "$bench_python" -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    echo "This copy's .venv needs Python 3.11 or newer. Move the old .venv aside and open the launcher again."
    exit 1
fi
"$bench_python" -m pip install --disable-pip-version-check -q -r requirements-mac.txt
export PYTHONSAFEPATH=1
export PYTHONPATH="$bench_app"
"$bench_python" - <<'PY'
from pathlib import Path
import tomllib
profile = Path("bench.usb.toml")
try:
    config = tomllib.loads(profile.read_text()) if profile.exists() else {"discovery": {"backend": "@py"}}
except (OSError, UnicodeError, tomllib.TOMLDecodeError):
    config = {}  # The bridge reports the config error at startup.
if any(isinstance(config.get(role), dict) and config[role].get("backend") == "@py"
       for role in ("discovery", "supply", "generator", "dmm", "scope")):
    try:
        from usb.backend import libusb1
        available = libusb1.get_backend() is not None
    except (ImportError, OSError):
        available = False
    if not available:
        print("USB discovery needs libusb. With Homebrew, run 'brew install libusb', then restart Bench Partner.")
PY
SSL_CERT_FILE=$("$bench_python" -m certifi)
export SSL_CERT_FILE
echo "Once the bridge starts, open http://127.0.0.1:3000 and tap the orb to enable your Mac microphone."
echo "To use the M5Stack CoreS3 instead, leave this window open and open Start CoreS3 Relay.command."
exec "$bench_python" -m bench serve --usb --ask-api-key
