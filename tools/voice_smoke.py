"""Drive the real bridge like a browser microphone, with synthesized speech.

Usage: voice_loop.py PORT "utterance" ["utterance" ...]
A line starting with "!" is spoken only once the pending readback is armed.
"""
import array
import asyncio
import base64
import json
import math
import sys
import time

import websockets

from bench.live import Live, api_client, tls_context

FRAME = 960  # bytes: 20 ms of 24 kHz 16-bit mono
T0 = time.monotonic()


def log(*parts):
    print(f"{time.monotonic() - T0:6.2f}s", *parts, flush=True)


def rms(pcm):
    samples = array.array("h", pcm)
    return math.sqrt(sum(s * s for s in samples) / max(1, len(samples)))


async def synthesize(texts):
    async def unused(*args, **kwargs):
        return None
    live = Live(unused, unused, unused, unused, unused)
    live.http = api_client(tls_context())
    out = {}
    for text in texts:
        out[text] = await live.synthesize(text)
    return out


async def main(port, script):
    clips = await synthesize([line.lstrip("!") for line in script])
    for text, pcm in clips.items():
        log(f"clip {text!r}: {len(pcm) / 48000:.2f}s rms {rms(pcm):.0f}")
    queue = asyncio.Queue()
    state = {"bench": None, "acked": set(), "cleared": set(), "tags": {}}
    async with websockets.connect(f"ws://127.0.0.1:{port}/ws", max_size=None) as ws:
        ready = asyncio.Event()

        async def sender():
            silence = bytes(FRAME)
            next_at = time.monotonic()
            current = b""
            while True:
                if not current and not queue.empty():
                    current = queue.get_nowait()
                frame, current = (current[:FRAME], current[FRAME:]) if current else (silence, b"")
                frame = frame.ljust(FRAME, b"\0")
                if ready.is_set():
                    await ws.send(json.dumps({"type": "audio.input", "data": base64.b64encode(frame).decode()}))
                next_at += 0.02
                await asyncio.sleep(max(0, next_at - time.monotonic()))

        async def play(tag):
            info = state["tags"][tag]
            await info["ended"].wait()
            await asyncio.sleep(max(0, info["first"] + info["samples"] / 24000 + 0.15 - time.monotonic()))
            if tag not in state["cleared"]:
                await ws.send(json.dumps({"type": "audio.played", "tag": tag, "samples": info["samples"]}))
                log(f"played {tag[:6]} {info['samples'] / 24000:.2f}s")

        async def receiver():
            last = None
            async for raw in ws:
                message = json.loads(raw)
                kind = message["type"]
                if kind == "state":
                    bench = message["bench"]
                    state["bench"] = bench
                    pending = bench.get("pending")
                    summary = (bench.get("voice"), bench["transcript"][-1]["text"] if bench["transcript"] else None,
                               (pending["prompt"], pending["armed"]) if pending else None)
                    if summary != last:
                        last = summary
                        log("state", summary[0], "|", summary[1], "|", summary[2] or "")
                elif kind == "voice.ready":
                    log("voice.ready")
                    ready.set()
                elif kind == "audio.chunk":
                    tag = message["tag"]
                    if tag not in state["tags"]:
                        state["tags"][tag] = {"first": time.monotonic(), "samples": 0, "ended": asyncio.Event()}
                        asyncio.create_task(play(tag))
                    state["tags"][tag]["samples"] += len(base64.b64decode(message["data"])) // 2
                elif kind == "audio.end":
                    info = state["tags"].get(message["tag"])
                    if info:
                        info["samples"] = message.get("samples") or info["samples"]
                        info["ended"].set()
                elif kind == "audio.clear":
                    state["cleared"].add(message["tag"])
                    log("audio.clear", message["tag"][:6])
                elif kind in {"notice", "voice.closed"}:
                    log(kind, message.get("text", ""))

        tasks = [asyncio.create_task(receiver()), asyncio.create_task(sender())]
        await asyncio.sleep(0.3)
        await ws.send(json.dumps({"type": "voice.start", "source": "browser"}))
        await asyncio.wait_for(ready.wait(), 20)
        await asyncio.sleep(1.0)

        async def idle(seconds=25):
            # Wait until the bridge is listening again and all reply audio has played.
            end = time.monotonic() + seconds
            await asyncio.sleep(1.5)
            while time.monotonic() < end:
                bench = state["bench"]
                busy = any(not info["ended"].is_set() for info in state["tags"].values())
                if bench and bench.get("voice") == "listening" and not busy:
                    return
                await asyncio.sleep(0.2)
            log("idle timeout")

        for line in script:
            text = line.lstrip("!")
            if line.startswith("!"):
                end = time.monotonic() + 25
                while time.monotonic() < end and not ((state["bench"] or {}).get("pending") or {}).get("armed"):
                    await asyncio.sleep(0.1)
            log(f"SAY {text!r}")
            await queue.put(clips[text])
            await idle()
        await ws.send(json.dumps({"type": "voice.stop"}))
        await asyncio.sleep(1)
        for task in tasks:
            task.cancel()


asyncio.run(main(int(sys.argv[1]), sys.argv[2:]))
