import asyncio
import contextlib
from decimal import Decimal
import json
import os
import struct
import unittest
from unittest.mock import AsyncMock, patch

from bench.desk import Desk
from bench.instruments import Bench, Journal
from bench.live import CHUNK, Live, SAMPLE_RATE, Turn, encode


class DeskTests(unittest.TestCase):
    def setUp(self):
        self.bench = Bench(Journal())
        self.desk = Desk(self.bench)
        self.owner = "terminal"

    def command(self, text):
        return self.desk.handle(self.owner, text, self.desk.token_for(self.owner))

    def writes(self):
        return [row["text"] for row in self.bench.journal.rows if row["direction"] == "WRITE"]

    def test_filming_sequence_records_only_corrected_value(self):
        result = self.command("Set five volts and turn on output.")
        self.assertEqual(result.text, "5 volts, with a 50 milliamp limit, output on. Confirm?")
        self.assertEqual(self.writes(), [])
        self.command("yes")
        self.assertEqual(self.writes(), ["VOLT 5.00", "CURR 0.050", "OUTP ON"])

        result = self.command("Drop it to 3.3. Sorry, three volts.")
        self.assertIn("3.00 volts", result.text)
        self.assertEqual(self.bench.stage[0], Decimal(5))
        self.command("yes")
        self.assertEqual(self.writes()[-1], "VOLT 3.00")
        self.assertNotIn("VOLT 3.30", self.writes())
        self.assertIn("12.00 milliamps", self.command("What is the current?").text)

    def test_confirmation_cannot_be_reused_or_applied_after_change(self):
        initial = self.command("3 volts")
        new = self.command("4 volts")
        self.assertNotEqual(initial.token, new.token)
        self.desk.handle(self.owner, "yes", initial.token)
        self.assertEqual(self.writes(), [])
        self.command("4 volts")
        self.bench.resources["supply"].volts = Decimal(2)
        result = self.command("yes")
        self.assertIn("front-panel settings changed", result.text)
        self.command("yes")
        self.assertEqual(self.writes(), [])

    def test_setpoint_alone_does_not_enable_supply(self):
        self.command("five volts")
        self.command("yes")
        self.command("yes")
        self.assertFalse(self.bench.stage[2])
        self.assertEqual(self.writes(), ["VOLT 5.00"])

    def test_wrong_owner_expiration_and_bounds(self):
        proposal = self.command("3 volts")
        self.desk.handle("another browser", "yes", proposal.token)
        self.command("3 volts")
        self.desk.pending.deadline = 1
        self.command("yes")
        for value in ("9 volts", "set five volts and turn on output yes"):
            self.assertIsNone(self.command(value).token)
        # Extra decimals are rounded and read back, never applied silently.
        self.assertIn("3.00 volts", self.command("3.001 volts").text)
        self.assertEqual(self.writes(), [])

    def test_failed_readback_turns_output_off_and_locks_writes(self):
        self.command("set five volts and turn on output")
        self.command("yes")
        self.command("3 volts")
        supply = self.bench.resources["supply"]
        original_write = supply.write

        def wrong_voltage(command):
            original_write("VOLT 3.01" if command == "VOLT 3.00" else command)

        supply.write = wrong_voltage
        response = self.command("yes")
        self.assertIn("Output is off", response.text)
        self.assertFalse(supply.output)
        self.assertTrue(self.bench.fault)
        self.assertIsNone(self.command("2 volts").token)
        self.assertIn("is off", self.command("output off").text)


SPEECH = b"\xb8\x0b\x48\xf4" * 240  # 20 ms of a +/-3000 square wave


class FakeHTTP:
    def __init__(self, transcripts, speech=SPEECH):
        self.transcripts = iter(transcripts)
        self.speech = speech

    async def post(self, path, **fields):
        if path == "audio/transcriptions":
            assert fields["files"]["file"][1].startswith(b"RIFF")
            text = next(self.transcripts)
            response = AsyncMock()
            response.json = lambda: {"text": text}
        else:
            assert "3.00 volts" in fields["json"]["input"]
            response = AsyncMock()
            response.content = self.speech
        response.raise_for_status = lambda: None
        return response

    @contextlib.asynccontextmanager
    async def stream(self, method, path, **fields):
        # Speech synthesis streams PCM since the voice repair.
        assert method == "POST" and path == "audio/speech"
        assert fields["json"]["input"].strip()

        async def chunks(size=None):
            yield self.speech

        response = AsyncMock()
        response.raise_for_status = lambda: None
        response.aiter_bytes = chunks
        yield response


class LiveTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bench = Bench(Journal())
        self.desk = Desk(self.bench)
        self.owner = "browser"
        self.messages = []
        self.events = []

        async def client(message):
            self.messages.append(message)

        async def handle(text, token):
            return self.desk.handle(self.owner, text, token, True)

        async def capture(started_at=None):
            token = self.desk.token_for(self.owner, started_at)
            if not token:
                self.desk.discard(self.owner)
            return token

        async def transition(status, error=None):
            self.events.append(status)
            if error:
                self.desk.discard(self.owner)

        async def arm(token):
            self.desk.arm(self.owner, token)

        self.live = Live(client, handle, capture, transition, arm)
        self.live.send = AsyncMock()

    async def utterance(self):
        loud = struct.pack("<h", 3000) * (CHUNK // 2)
        for _ in range(5):
            await self.live.capture(loud)
        for _ in range(SAMPLE_RATE // (CHUNK // 2)):
            await self.live.capture(bytes(CHUNK))
        await self.live.processing

    async def test_uses_the_gpt_live_primary_websocket_protocol(self):
        connection = AsyncMock()
        connection.__aiter__.return_value = [json.dumps({"type": "session.started"})]
        self.live.send = Live.send.__get__(self.live)
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-credential"}):
            with patch("bench.live.websockets.connect", new=AsyncMock(return_value=connection)) as connect:
                await self.live.open()
                self.assertEqual(connect.await_args.args, ("wss://api.openai.com/v1/live/sessions",))
                start = json.loads(connection.send.await_args.args[0])
                self.assertEqual(start["type"], "session.start")
                self.assertEqual(start["session"]["model"], "gpt-live-1.1")
                self.assertEqual(start["session"]["delegation"]["type"], "client")
                await self.live.append(encode(bytes(CHUNK)))
                self.assertEqual(json.loads(connection.send.await_args.args[0])["type"], "session.input_audio.append")
                await self.live.finish_session()
                self.assertEqual(json.loads(connection.send.await_args.args[0])["type"], "session.close")
                await self.live.close()

    async def test_complete_readback_enables_a_fresh_yes(self):
        self.live.http = FakeHTTP(["Three point three volts, sorry, three volts.", "yes"])
        await self.utterance()
        self.assertIsNone(self.desk.token_for(self.owner))
        end = self.messages[-1]
        self.assertEqual(end["type"], "audio.end")
        await self.live.acknowledge("wrong-tag", end["samples"])
        self.assertIsNone(self.desk.token_for(self.owner))
        await self.live.acknowledge(end["tag"], end["samples"])
        self.assertIsNotNone(self.desk.token_for(self.owner))
        # Speech onset is back-dated by one audio chunk, so a "yes" must begin
        # after the readback ends. Leave the pause a person naturally would.
        await asyncio.sleep(CHUNK / 2 / SAMPLE_RATE + 0.02)
        await self.utterance()
        self.assertEqual(self.bench.stage[0], Decimal(3))

    def test_cut_off_live_caption_waits_for_full_transcription(self):
        def turn(text, voiced_seconds):
            item = Turn(None, bytearray(), start_ms=0, speech_end_ms=1000,
                        voiced_samples=round(voiced_seconds * SAMPLE_RATE))
            item.live_text, item.transcript_end_ms = text, 1000
            return item
        # Heard on the Mac bench: 1.34 s of speech captioned as three words.
        self.assertIsNone(Live.fast_text(turn(" What's the voltage", 1.34)))
        self.assertEqual(Live.fast_text(turn(" Read the current.", .76)), "Read the current.")
        self.assertEqual(Live.fast_text(turn(" Hello", .38)), "Hello")

    async def test_a_scripted_silence_speaks_nothing(self):
        self.live.http = FakeHTTP(["We've talked about this."])
        self.live.map_request = AsyncMock(return_value=None)    # the app's router skips scripted lines
        await self.utterance()
        self.assertNotIn("audio.chunk", [message["type"] for message in self.messages])
        self.assertEqual(self.events[-1], "listening")
        self.assertEqual(self.desk.expression, "awkward")

    async def test_silent_readback_cannot_arm_a_spoken_yes(self):
        self.live.http = FakeHTTP(["3 volts", "yes"], speech=bytes(960))
        await self.utterance()
        self.assertNotIn("audio.end", [message["type"] for message in self.messages])
        self.assertIsNone(self.desk.token_for(self.owner))
        await asyncio.sleep(CHUNK / 2 / SAMPLE_RATE + 0.02)
        await self.utterance()
        self.assertEqual(self.bench.stage[0], Decimal(0))

    async def test_noise_while_a_yes_is_awaited_keeps_the_change(self):
        self.live.http = FakeHTTP(["3 volts", "Going.", "Power.", "yes, do that"])
        await self.utterance()
        end = self.messages[-1]
        await self.live.acknowledge(end["tag"], end["samples"])
        token = self.desk.token_for(self.owner)
        self.assertIsNotNone(token)
        spoken = len([m for m in self.messages if m["type"] == "audio.end"])
        for _ in range(2):                       # two bursts of bench noise come through as words
            await asyncio.sleep(CHUNK / 2 / SAMPLE_RATE + 0.02)
            await self.utterance()
        self.assertEqual(self.desk.token_for(self.owner), token)          # still waiting, same change
        self.assertEqual(len([m for m in self.messages if m["type"] == "audio.end"]), spoken)   # not read again
        await asyncio.sleep(CHUNK / 2 / SAMPLE_RATE + 0.02)
        await self.utterance()
        self.assertEqual(self.bench.stage[0], Decimal(3))

    async def test_barge_in_clears_queued_audio_and_invalidates_unplayed_proposal(self):
        self.live.http = FakeHTTP(["3 volts", "what is the current"])
        await self.utterance()
        end = self.messages[-1]
        await self.utterance()
        self.assertIn({"type": "audio.clear", "tag": end["tag"]}, self.messages)
        await self.live.acknowledge(end["tag"], end["samples"])
        self.assertIsNone(self.desk.pending)
        self.assertEqual(self.bench.stage[0], Decimal(0))
        self.assertIn("0.00 milliamps", self.desk.transcript[-1]["text"])


if __name__ == "__main__":
    unittest.main()
