#!/bin/bash
# Optional: use the M5Stack CoreS3 as the bench microphone, speaker and touchscreen.
# Start Bench Partner first and stop the browser microphone. Control+C stops the relay.
set -e
bench_app=$(cd "$(dirname "$0")" && pwd -P)
cd "$bench_app"
if [ ! -x .venv/bin/python ]; then
    echo "Open Start Bench Partner.command first. It sets up this folder's .venv."
    exit 1
fi

port=${PORT:-}
if [ -z "$port" ]; then
    ports=(/dev/cu.usbmodem*)
    if [ ! -e "${ports[0]}" ]; then
        echo "No CoreS3 found. Plug it into this Mac with a USB-C data cable."
        echo "If the screen is blank or says nothing about Bench Partner, open Flash CoreS3.command first."
        exit 1
    fi
    if [ "${#ports[@]}" -eq 1 ]; then
        port=${ports[0]}
    else
        echo "Several USB serial devices are connected. Pick the CoreS3:"
        select port in "${ports[@]}"; do [ -n "$port" ] && break; done
    fi
fi

export PYTHONSAFEPATH=1
export PYTHONPATH="$bench_app"
echo "CoreS3 on $port"
exec .venv/bin/python -m bench.m5 --port "$port"
