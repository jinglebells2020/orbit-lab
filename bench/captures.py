"""Export a native Tektronix hardcopy or a chronological bench settings snapshot."""
from collections import deque
from datetime import datetime, timezone
import json
from pathlib import Path
import struct
from uuid import uuid4

from .remote import scalar
from .scpi import BenchError

MAX_BITMAP_BYTES = 2_000_000


class Captures:
    def __init__(self, journal_path):
        self.folder = Path(journal_path).with_suffix(".captures") if journal_path else None
        self.files = {}
        self.recent = deque(maxlen=20)

    def save(self, label, suffix, data):
        if self.folder is None:
            return label
        timestamp = datetime.now(timezone.utc)
        name = f"{label}-{timestamp:%Y%m%dT%H%M%S}-{uuid4().hex[:6]}.{suffix}"
        self.folder.mkdir(mode=0o700, exist_ok=True)
        path = self.folder / name
        # Only present completed files in the console.
        with path.open("xb") as stream:
            stream.write(data)
        self.files[name] = path
        self.recent.appendleft({"name": name, "kind": suffix, "at": timestamp.isoformat()})
        return name


def scope_bitmap(bench):
    bench.require("scope")
    instrument = bench.resources["scope"]
    if not bench.hardware:
        bench.journal.add("scope", "CAPTURE", "Simulated hardcopy")
        return instrument.screenshot()
    if not bench.can_capture_scope():
        raise BenchError("Native scope hardcopy requires its GPIB connection.")
    old_port = scalar(bench.query("scope", "HARDCOPY:PORT?")).upper()
    old_format = scalar(bench.query("scope", "HARDCOPY:FORMAT?")).upper()
    if old_port not in {"GPIB", "CEN", "CENTRONICS", "RS232", "FILE"} or old_format not in {
        "BMP", "DESKJET", "DPU411", "DPU412", "EPSIMAGE", "EPSON", "INTERLEAF", "LASERJET", "PCX", "THINKJET", "TIFF",
    }:
        raise BenchError("The scope hardcopy setup returned unfamiliar settings.")
    old_termination = instrument.read_termination
    old_timeout = instrument.timeout
    started = False
    try:
        bench.write("scope", "HARDCOPY:PORT GPIB")
        bench.write("scope", "HARDCOPY:FORMAT BMP")
        instrument.read_termination = None
        instrument.timeout = 8000
        bench.write("scope", "HARDCOPY START")
        started = True
        header = instrument.read_bytes(14)
        size = struct.unpack_from("<I", header, 2)[0]
        if header[:2] != b"BM" or not 54 <= size <= MAX_BITMAP_BYTES:
            raise BenchError("The scope did not return a valid BMP header.")
        pixels = instrument.read_bytes(size - len(header))
        if len(pixels) != size - len(header):
            raise BenchError("The scope hardcopy was incomplete.")
        bench.journal.add("scope", "RX", "HARDCOPY START", f"BMP, {size} bytes")
        return header + pixels
    except Exception as exc:
        if started:
            try:
                bench.write("scope", "HARDCOPY ABORT", emergency=True)
                instrument.clear()
            except Exception as abort_error:
                bench.journal.add("scope", "ERROR", "HARDCOPY ABORT", type(abort_error).__name__)
        raise BenchError("Scope hardcopy failed. Check GPIB, Option 14, and the scope display.") from exc
    finally:
        instrument.read_termination = old_termination
        instrument.timeout = old_timeout
        bench.write("scope", f"HARDCOPY:PORT {old_port}")
        bench.write("scope", f"HARDCOPY:FORMAT {old_format}")


def scope_png(bench):
    """InfiniiVision screen as PNG, colours as on screen."""
    bench.require("scope")
    instrument = bench.resources["scope"]
    if not bench.hardware:
        bench.journal.add("scope", "CAPTURE", "Simulated screen")
        return instrument.screenshot()
    command = ":DISP:DATA? PNG,COL"
    ink_saver = bench.query("scope", ":HARD:INKS?").strip() in {"1", "ON"}
    old_termination = instrument.read_termination
    old_timeout = instrument.timeout
    try:
        if ink_saver:
            bench.write("scope", ":HARD:INKS 0")
        instrument.read_termination = None
        instrument.timeout = 10000
        bench.journal.add("scope", "TX", command)
        payload = instrument.query_binary_values(command, datatype="B", container=bytes, expect_termination=False)
        if not payload.startswith(b"\x89PNG\r\n\x1a\n") or len(payload) > MAX_BITMAP_BYTES:
            raise BenchError("The scope did not return a PNG image.")
    except Exception as exc:
        bench.journal.add("scope", "ERROR", command, type(exc).__name__)
        try:
            instrument.clear()
        except Exception:
            pass
        raise BenchError("Scope screenshot failed. Check its USB connection.") from exc
    finally:
        instrument.read_termination = old_termination
        instrument.timeout = old_timeout
        if ink_saver:
            bench.write("scope", ":HARD:INKS 1")
    bench.journal.add("scope", "RX", command, f"PNG, {len(payload)} bytes")
    return payload


def generator_image(bench):
    bench.require("generator")
    instrument = bench.resources["generator"]
    if not bench.hardware:
        return "png", instrument.screenshot()

    image_format = bench.query("generator", "HCOP:SDUM:DATA:FORM?").lower()
    signatures = {"png": b"\x89PNG\r\n\x1a\n", "bmp": b"BM"}
    if image_format not in signatures:
        raise BenchError("The generator returned an unfamiliar hardcopy format.")
    command = "HCOP:SDUM:DATA?"
    old_termination = instrument.read_termination
    old_timeout = instrument.timeout
    try:
        instrument.read_termination = None
        instrument.timeout = 8000
        bench.journal.add("generator", "TX", command)
        payload = instrument.query_binary_values(command, datatype="B", container=bytes, expect_termination=False)
        if not payload.startswith(signatures[image_format]) or len(payload) > MAX_BITMAP_BYTES:
            raise BenchError("The generator did not return a valid screen image.")
    except Exception as exc:
        bench.journal.add("generator", "ERROR", command, type(exc).__name__)
        raise BenchError("Generator screen capture failed. Check its VISA connection and display.") from exc
    finally:
        instrument.read_termination = old_termination
        instrument.timeout = old_timeout
    bench.journal.add("generator", "RX", command, f"{image_format.upper()}, {len(payload)} bytes")
    return image_format, payload


def snapshot_bytes(results, hardware):
    return (json.dumps({
        "captured_at": datetime.now(timezone.utc).isoformat(), "hardware": hardware,
        "measurements": results,
    }, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
