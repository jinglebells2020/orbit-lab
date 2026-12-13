#!/bin/bash
# Flash the Bench Partner terminal onto an M5Stack CoreS3 from macOS.
#
#   firmware/flash-cores3.sh           flash firmware/prebuilt/BenchTerminal.cores3.bin
#   firmware/flash-cores3.sh --build   compile BenchTerminal first, then flash that build
#
# Set PORT=/dev/cu.usbmodemXXXX if more than one board is plugged in. Stop the
# bench.m5 relay first: it holds the serial port. The build keeps its own copies
# of M5Unified and M5GFX 0.3.1 in firmware/.libs, so other sketches keep theirs.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd -P)
fqbn=esp32:esp32:m5stack_cores3
image="$here/prebuilt/BenchTerminal.cores3.bin"

if [ "${1:-}" = "--build" ]; then
    command -v arduino-cli >/dev/null || { echo "Install arduino-cli first: brew install arduino-cli"; exit 1; }
    arduino-cli core list | grep -q '^esp32:esp32 ' || arduino-cli core install esp32:esp32
    libs="$here/.libs"
    mkdir -p "$libs"
    for lib in M5Unified M5GFX; do
        if [ ! -d "$libs/$lib-0.3.1" ]; then
            arduino-cli lib download "$lib@0.3.1" >/dev/null
            staging=$(arduino-cli config get directories.data)/staging/libraries
            unzip -qo "$staging/$lib-0.3.1.zip" -d "$libs"
        fi
    done
    arduino-cli compile -b "$fqbn" \
        --library "$libs/M5Unified-0.3.1" --library "$libs/M5GFX-0.3.1" \
        --build-path "$here/BenchTerminal/build" "$here/BenchTerminal"
    image="$here/BenchTerminal/build/BenchTerminal.ino.merged.bin"
fi

port=${PORT:-}
if [ -z "$port" ]; then
    ports=(/dev/cu.usbmodem*)
    if [ ! -e "${ports[0]}" ]; then
        echo "No CoreS3 found. Plug it in with a USB-C data cable (charge-only cables show nothing)."
        echo "If it still does not appear, hold the reset button for 3 s until the green LED blinks (download mode)."
        exit 1
    fi
    if [ "${#ports[@]}" -gt 1 ]; then
        echo "Several USB serial devices: ${ports[*]}"
        echo "Run again with PORT=/dev/cu.usbmodemXXXX"
        exit 1
    fi
    port=${ports[0]}
fi

esptool=$(ls -d "$HOME"/Library/Arduino15/packages/esp32/tools/esptool_py/*/esptool 2>/dev/null | sort -V | tail -1 || true)
if [ -z "$esptool" ]; then
    command -v esptool >/dev/null || { echo "esptool not found. Install the ESP32 core: arduino-cli core install esp32:esp32"; exit 1; }
    esptool=esptool
fi

echo "Flashing $(basename "$image") to $port"
"$esptool" --chip esp32s3 --port "$port" --baud 921600 write_flash 0x0 "$image"
echo "Done. The CoreS3 should show \"Connect USB bridge\". Next: python -m bench.m5 --port $port"
