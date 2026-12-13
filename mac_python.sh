# Shared with the clipboard installer, which runs this check before unpacking.
bench_select_python() {
    for bench_candidate in ./.venv/bin/python python3 python3.14 python3.13 python3.12 python3.11 \
        /opt/homebrew/bin/python3 /usr/local/bin/python3 \
        /opt/homebrew/opt/python@3.13/bin/python3.13 /usr/local/opt/python@3.13/bin/python3.13 \
        /Library/Frameworks/Python.framework/Versions/Current/bin/python3 /usr/bin/python3
    do
        if command -v "$bench_candidate" >/dev/null 2>&1 &&
            "$bench_candidate" -c 'import sys; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1
        then
            command -v "$bench_candidate"
            return 0
        fi
    done
    echo "Install Python 3.11 or newer. With Homebrew, run: brew install python@3.13 libusb" >&2
    return 1
}
