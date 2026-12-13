"""End-to-end check of the CoreS3 relay against the real bridge.

The bridge runs in simulator mode with GPT-Live replaced by a scripted fake.
`python -m bench.m5` runs as a separate process, exactly as on the bench, and
talks to a fake CoreS3 on a pseudo-terminal that speaks the firmware protocol.

Run from either project folder with its virtual environment:
    ./.venv/bin/python -m unittest tests.test_m5_relay -v
"""
import asyncio
import base64
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from uuid import uuid4

import uvicorn

import bench.app as bench_app

PROJECT = Path(bench_app.__file__).resolve().parents[1]
TOKEN = re.compile(r"^V ([0-9a-f]{32}) ([01]) (\d+) (.+)$")

# Runs `python -m bench.m5` unchanged. macOS pseudo-terminals reject the custom
# 921600 baud ioctl, which a USB CDC port accepts and then ignores, so only that
# call is skipped for the fake serial port.
RELAY_ON_PTY = """
import runpy, sys
import serial, serial.serialposix
class PtySerial(serial.serialposix.Serial):
    def _set_special_baudrate(self, baudrate):
        pass
serial.Serial = PtySerial
sys.argv[0] = "bench.m5"
runpy.run_module("bench.m5", run_name="__main__", alter_sys=True)
"""


class FakeLive:
    """Stands in for bench.live.Live. Speech is scripted through say()."""

    instances = []

    def __init__(self, client, handle, capture_token, transition, arm, trace=None, map_request=None):
        self.client, self.handle, self.capture_token = client, handle, capture_token
        self.transition, self.arm_token = transition, arm
        self.ready, self.ws, self.readback = False, None, None
        self.appended, self.acks, self.interrupts = 0, [], 0
        self.loop = asyncio.get_running_loop()
        self.done = asyncio.Event()
        FakeLive.instances.append(self)

    @classmethod
    def settings(cls):
        return "fake-live", False

    async def open(self):
        self.ready, self.ws = True, object()

    async def run(self):
        await self.done.wait()

    async def close(self):
        self.done.set()

    async def finish_session(self):
        self.done.set()

    async def append(self, data):
        if base64.b64decode(data):
            self.appended += 1

    async def acknowledge(self, tag, samples):
        self.acks.append((tag, samples))
        if self.readback and self.readback[0] == tag:
            _, token, expected = self.readback
            self.readback = None
            if token and samples == expected:
                await self.arm_token(token)
            await self.transition("listening")

    async def interrupt(self):
        self.interrupts += 1

    async def dismiss_readback(self, token):
        pass

    def can_announce(self):
        return False

    async def say(self, text, samples=2400):
        await self.transition("hearing")
        await self.transition("thinking")
        token = await self.capture_token(time.monotonic())
        reply = await self.handle(text, token)
        await self.transition("speaking")
        tag = uuid4().hex
        self.readback = tag, reply.token, samples
        pcm = (b"\x40\x01" * samples)
        for start in range(0, len(pcm), 960):  # the firmware decodes at most 480 samples a line
            await self.client({"type": "audio.chunk", "tag": tag, "data": base64.b64encode(pcm[start:start + 960]).decode()})
        await self.client({"type": "audio.end", "tag": tag, "samples": samples})
        return reply


class FakeCoreS3(threading.Thread):
    """Answers the relay like BenchTerminal.ino does and records every line it receives."""

    def __init__(self, fd):
        super().__init__(daemon=True)
        self.fd, self.lines, self.audio = fd, [], {}
        self.lock = threading.Condition()
        self.stop = False

    def send(self, line):
        os.write(self.fd, (line + "\n").encode("ascii"))

    def run(self):
        partial = b""
        while not self.stop:
            try:
                chunk = os.read(self.fd, 4096)
            except OSError:
                return
            partial += chunk
            *frames, partial = partial.split(b"\n")
            for raw in frames:
                line = raw.decode("ascii").strip()
                if line == "HELLO 1":
                    self.send("H BENCH_CORES3 1")
                    continue
                if line.startswith("C "):
                    _, tag, data = line.split(" ", 2)
                    self.audio[tag] = self.audio.get(tag, 0) + len(base64.b64decode(data)) // 2
                elif line.startswith("E "):
                    _, tag, samples = line.split(" ")
                    played = self.audio.get(tag, 0)
                    self.send(f"P {tag} {played if played == int(samples) else 0}")
                with self.lock:
                    self.lines.append(line)
                    self.lock.notify_all()

    def wait_for(self, predicate, timeout=6, after=0):
        deadline = time.monotonic() + timeout
        with self.lock:
            while True:
                for index in range(after, len(self.lines)):
                    if predicate(self.lines[index]):
                        return index, self.lines[index]
                left = deadline - time.monotonic()
                if left <= 0:
                    raise AssertionError(f"Timed out. Last lines: {self.lines[-12:]}")
                self.lock.wait(left)

    def mark(self):
        with self.lock:
            return len(self.lines)


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class RelayTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.original_live = bench_app.Live
        bench_app.Live = FakeLive
        cls.journal = Path(tempfile.mkdtemp(prefix="bench-m5-test-")) / "journal.jsonl"
        cls.journal.touch()
        cls.port = free_port()
        app = bench_app.create_app(None, cls.journal)
        cls.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=cls.port, log_level="warning",
                                                   ws_max_size=12000))
        cls.thread = threading.Thread(target=cls.server.run, daemon=True)
        cls.thread.start()
        deadline = time.monotonic() + 10
        while not cls.server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("bridge did not start")
            time.sleep(0.05)

        master, slave = os.openpty()
        cls.firmware = FakeCoreS3(master)
        cls.firmware.start()
        env = dict(os.environ, PYTHONPATH=str(PROJECT))
        env.pop("OPENAI_API_KEY", None)
        cls.relay = subprocess.Popen(
            [sys.executable, "-c", RELAY_ON_PTY, "--port", os.ttyname(slave), "--bridge-port", str(cls.port)],
            cwd=PROJECT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        cls.firmware.wait_for(lambda line: line == "R", timeout=12)
        cls.live = FakeLive.instances[-1]

    @classmethod
    def tearDownClass(cls):
        cls.relay.terminate()
        try:
            cls.relay.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            cls.relay.kill()
        cls.server.should_exit = True
        cls.thread.join(timeout=5)
        cls.firmware.stop = True
        bench_app.Live = cls.original_live

    def say(self, text):
        future = asyncio.run_coroutine_threadsafe(self.live.say(text), self.live.loop)
        return future.result(timeout=10)

    def test_1_session_starts_with_status_and_telemetry(self):
        self.firmware.wait_for(lambda line: line == "S listening")
        self.firmware.wait_for(lambda line: line.startswith("B sim "))

    def test_2_microphone_reaches_bridge(self):
        before = self.live.appended
        pcm = base64.b64encode(b"\x10\x00" * 240).decode()
        for _ in range(5):
            self.firmware.send(f"A {pcm}")
        deadline = time.monotonic() + 5
        while self.live.appended < before + 5 and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertGreaterEqual(self.live.appended, before + 5)

    def test_3_confirm_on_screen_applies_exact_change(self):
        mark = self.firmware.mark()
        reply = self.say("set five volts and turn on output")
        self.assertTrue(reply.token, reply.text)
        _, line = self.firmware.wait_for(lambda l: l.startswith(f"V {reply.token} "), after=mark)
        token, armed, deadline, prompt = TOKEN.match(line).groups()
        self.assertGreater(int(deadline), 1000)
        self.assertIn("5 volts", prompt)
        self.assertTrue(prompt.isascii())
        # The readback plays, the playback receipt arms the proposal, then the screen updates.
        self.firmware.wait_for(lambda l: l.startswith(f"V {token} 1 "), after=mark)
        self.assertTrue(self.live.acks and self.live.acks[-1][1] == 2400)
        mark = self.firmware.mark()
        self.firmware.send(f"Y {token}")
        self.firmware.wait_for(lambda l: l == "V -", after=mark)
        self.firmware.wait_for(lambda l: re.fullmatch(r"B sim 5\.00 \S+ 1", l) is not None, after=mark)

    def test_4_cancel_on_screen_leaves_setpoint(self):
        mark = self.firmware.mark()
        reply = self.say("set the supply to three volts")
        self.assertTrue(reply.token, reply.text)
        self.firmware.wait_for(lambda l: l.startswith(f"V {reply.token} "), after=mark)
        mark = self.firmware.mark()
        self.firmware.send(f"D {reply.token}")
        self.firmware.wait_for(lambda l: l == "V -", after=mark)
        time.sleep(0.4)
        telemetry = [l for l in self.firmware.lines[mark:] if l.startswith("B ")]
        self.assertFalse(any(" 3.00 " in l for l in telemetry), telemetry)

    def test_5_stale_token_is_refused_with_notice(self):
        mark = self.firmware.mark()
        self.firmware.send("Y " + "0" * 32)
        _, line = self.firmware.wait_for(lambda l: l.startswith("N "), after=mark)
        self.assertTrue(line.isascii())

    def test_6_output_off_button(self):
        mark = self.firmware.mark()
        self.firmware.send("O")
        self.firmware.wait_for(lambda l: re.fullmatch(r"B sim \S+ \S+ 0", l) is not None, after=mark)

    def test_7_interrupt_button(self):
        before = self.live.interrupts
        self.firmware.send("I")
        deadline = time.monotonic() + 5
        while self.live.interrupts == before and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.live.interrupts, before + 1)


if __name__ == "__main__":
    unittest.main()
