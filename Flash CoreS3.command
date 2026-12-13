#!/bin/bash
# Flash the Bench Partner terminal onto a USB-connected M5Stack CoreS3.
# Close Start CoreS3 Relay first: it holds the serial port.
bench_app=$(cd "$(dirname "$0")" && pwd -P)
"$bench_app/firmware/flash-cores3.sh" "$@"
status=$?
echo
read -n 1 -s -r -p "Press any key to close this window."
exit $status
