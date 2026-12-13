"""Relay the CoreS3 USB CDC protocol to the locally running bench console."""
import argparse
import asyncio
import contextlib
import json
import re
import time

import websockets

# The CoreS3 fonts are ASCII. Spell out the typography the bridge uses in readbacks.
ASCII = str.maketrans({
    "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-",
    "\u2026": "...", "\u00a0": " ", "\u00b5": "u", "\u03bc": "u", "\u03a9": " ohm", "\u2126": " ohm",
    "\u00b0": " deg", "\u00b1": "+/-", "\u00d7": "x",
})


def screen_text(text, limit=None):
    text = " ".join(str(text).translate(ASCII).split())
    return text[:limit] if limit else text


class TerminalError(Exception):
    pass


def terminal_message(raw):
    parts = raw.split(" ", 2)
    if len(parts) == 2 and parts[0] == "A":
        return {"type": "audio.input", "data": parts[1]}
    if len(parts) == 3 and parts[0] == "P" and parts[2].isdecimal():
        return {"type": "audio.played", "tag": parts[1], "samples": int(parts[2])}
    if len(parts) == 2 and parts[0] in {"Y", "D"} and re.fullmatch(r"[0-9a-f]{32}", parts[1]):
        return {"type": "confirmation.respond", "token": parts[1], "approved": parts[0] == "Y"}
    if raw == "I":
        return {"type": "audio.interrupt"}
    if raw == "O":
        return {"type": "output.off"}
    return None


def reading(value, scale=1):
    return "-" if value is None else f"{float(value) * scale:.2f}"


def screen_state(bench):
    mode = "usb" if bench["hardware"] else "sim"
    output = {None: "?", True: "1", False: "0"}[bench.get("output")]
    telemetry = f"B {mode} {reading(bench.get('volts'))} {reading(bench.get('current'), 1000)} {output}"
    pending = bench.get("pending")
    if not pending or not pending.get("token"):
        return telemetry, ("V -",)
    prompt = screen_text(pending["prompt"])
    key = pending["token"], pending["armed"], prompt
    return telemetry, key


async def relay(port, bridge):
    async with websockets.connect(bridge, open_timeout=3, close_timeout=2) as ws:
        serial_lock = asyncio.Lock()
        ready = False
        closed = asyncio.Event()

        async def write(line):
            async with serial_lock:
                await asyncio.to_thread(port.write, (line + "\n").encode("ascii", errors="replace"))

        async def heartbeat():
            while not closed.is_set():
                await write("K")
                await asyncio.sleep(0.5)

        async def from_terminal():
            partial = bytearray()
            while not closed.is_set():
                count = max(1, min(port.in_waiting, 8192))
                partial.extend(await asyncio.to_thread(port.read, count))
                frames = partial.split(b"\n")
                partial = frames.pop()
                for raw in frames:
                    if len(raw) > 1500:
                        continue
                    message = terminal_message(raw.decode("ascii", errors="ignore").strip())
                    if ready and message:
                        await ws.send(json.dumps(message))
                if len(partial) > 1500:
                    partial.clear()

        async def from_bridge():
            nonlocal ready
            previous_status = None
            previous_telemetry = None
            previous_pending = None
            started = False
            async for raw in ws:
                message = json.loads(raw)
                kind = message["type"]
                if kind == "voice.ready":
                    ready = True
                    await write("R")
                elif kind == "voice.closed":
                    return
                elif kind == "notice":
                    if not ready:
                        raise TerminalError(message["text"])
                    await write(f"N {screen_text(message['text'], 90)}")
                elif kind == "state":
                    bench = message["bench"]
                    if bench["audio_device"] == "M5Stack CoreS3" and bench["voice"] == "connecting":
                        started = True
                    if started and bench["voice"] == "error" and bench["transcript"]:
                        raise TerminalError(bench["transcript"][-1]["text"])
                    status = bench["voice"]
                    if status != previous_status:
                        await write(f"S {status}")
                        previous_status = status
                    telemetry, pending_key = screen_state(bench)
                    if telemetry != previous_telemetry:
                        await write(telemetry)
                        previous_telemetry = telemetry
                    if pending_key != previous_pending:
                        if len(pending_key) == 1:
                            await write("V -")
                        else:
                            token, armed, prompt = pending_key
                            deadline = bench["pending"]["deadline_ms"]
                            await write(f"V {token} {int(armed)} {deadline} {prompt}")
                        previous_pending = pending_key
                elif kind == "audio.chunk":
                    await write(f"C {message['tag']} {message['data']}")
                elif kind == "audio.end":
                    await write(f"E {message['tag']} {message['samples']}")
                elif kind == "audio.clear":
                    await write(f"X {message['tag']}")

        await ws.send(json.dumps({"type": "voice.start", "source": "m5"}))
        tasks = [asyncio.create_task(coro()) for coro in (from_bridge, from_terminal, heartbeat)]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            closed.set()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            with contextlib.suppress(Exception):
                await write("Q")
                await ws.send(json.dumps({"type": "voice.stop"}))


def main():
    import serial
    from serial.tools import list_ports

    parser = argparse.ArgumentParser()
    parser.add_argument("--port", help="CoreS3 serial device, such as /dev/ttyACM0 or COM5")
    parser.add_argument("--bridge-port", type=int, default=3000)
    parser.add_argument("--list", action="store_true", help="List host serial devices")
    args = parser.parse_args()
    if args.list:
        for port in list_ports.comports():
            print(f"{port.device}  {port.description}")
        return
    if not args.port:
        parser.error("Use --list to find the CoreS3 serial port, then pass --port.")
    try:
        with serial.Serial(args.port, 921600, timeout=0.12, write_timeout=1.0) as port:
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                port.write(b"HELLO 1\n")
                if port.read_until(b"\n", 1500).strip() == b"H BENCH_CORES3 1":
                    break
            else:
                raise TerminalError("CoreS3 handshake failed. Check the sketch, USB CDC settings, cable, and board display.")
            print("CoreS3 connected. Starting GPT-Live session.", flush=True)
            asyncio.run(relay(port, f"ws://127.0.0.1:{args.bridge_port}/ws"))
    except KeyboardInterrupt:
        print("CoreS3 relay stopped.")
    except ConnectionRefusedError:
        parser.exit(1, f"Terminal: Bench Partner is not running on port {args.bridge_port}. "
                       "Start the bridge first, then run the relay again.\n")
    except (OSError, TerminalError, websockets.WebSocketException) as exc:
        hint = " Stop the browser microphone, then run the relay again." if "Another device" in str(exc) else ""
        parser.exit(1, f"Terminal: {exc}{hint}\n")


if __name__ == "__main__":
    main()
