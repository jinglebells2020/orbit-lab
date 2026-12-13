"""GPT-Live primary WebSocket and one-shot audio for exact bench confirmations."""
import asyncio
import base64
from contextlib import suppress
import io
from dataclasses import dataclass, field
import json
import os
import re
import socket
import ssl
import struct
import time
from uuid import uuid4
import wave

import certifi
import httpx
import websockets

from .expression import PROSODY, cue_direction, safe_expression, speech_seconds
from .planner import Plan
from .routing import ConversationReply, route
from .voice import voice
from .intent import parse

SAMPLE_RATE = 24000
DEFAULT_MODEL = "gpt-live-1.1"
CHUNK = 960
MAX_TURN_BYTES = SAMPLE_RATE * 2 * 12
MAX_READBACK_BYTES = SAMPLE_RATE * 2 * 40    # a six-step plan read slowly still fits
MAX_ANSWER_BYTES = SAMPLE_RATE * 2 * 60
SILENT_RMS = 60
SPEECH_ONSET = SAMPLE_RATE * 40 // 1000
MIN_VOICED = SAMPLE_RATE * 80 // 1000
READ_PAUSE = SAMPLE_RATE * 360 // 1000
COMMAND_PAUSE = SAMPLE_RATE * 720 // 1000
FAST_INTENTS = {"current", "measured_voltage", "status", "scope_identity", "generator", "dmm",
                "hello", "joke", "report", "latency", "inventory", "capabilities"}
VOICE = "cedar"                  # the live session's own voice, never played: every spoken line comes from speech_request
INSTRUCTIONS = (
    "You are the voice of a local electronics bench controller. Delegate requests for instrument settings, "
    "measurements, corrections, and yes/no replies to the client. The client checks permissions. "
    "The client has a separate speaker for the verified bench response. Do not speak or paraphrase a second copy. "
    "Only delegate tasks that the user actually requests."
)


def slip_direction(text):
    """ "Of course, Mr. Sta— ahem. Enes.": he nearly says his old employer's name and catches himself."""
    if "Sta— ahem" not in text:
        return ""
    return (" Break off sharply at 'Sta—', mid-word, as if catching a slip. Say 'ahem' as a quick, slightly embarrassed "
            "throat-clear, not as a word. Then a short beat, and say the name evenly, recovering his composure.")


class VoiceError(Exception):
    pass


def tls_context():
    context = ssl.create_default_context()
    if not (os.environ.get("SSL_CERT_FILE") or os.environ.get("SSL_CERT_DIR")):
        # Some macOS Python installs have no system CA file. Keep hostname
        # checks and add the same public CA bundle used by HTTPX.
        context.load_verify_locations(cafile=certifi.where())
    return context


def api_client(tls=None):
    return httpx.AsyncClient(
        base_url=os.environ.get("OPENAI_AUDIO_BASE_URL", "https://api.openai.com/v1").rstrip("/") + "/",
        headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
        timeout=18, verify=tls or tls_context(),
    )


def connection_error(exc):
    errors = []
    error = exc
    while error is not None and error not in errors:
        errors.append(error)
        error = error.__cause__ or error.__context__
    if any(isinstance(error, ssl.SSLCertVerificationError) for error in errors):
        return "GPT-Live TLS certificate verification failed. Check the CA settings for Python or your network proxy."
    if any(isinstance(error, socket.gaierror) for error in errors):
        return "The bridge could not resolve the GPT-Live or proxy hostname. Check the computer's DNS and network connection."
    if isinstance(exc, websockets.InvalidProxyStatus):
        return f"The configured proxy rejected the GPT-Live WebSocket (HTTP {exc.response.status_code})."
    if isinstance(exc, websockets.ProxyError):
        return f"The configured proxy could not open the GPT-Live WebSocket ({type(exc).__name__})."
    if isinstance(exc, TimeoutError):
        return "The GPT-Live WebSocket timed out. Check whether the computer's network or proxy allows WebSockets to api.openai.com."
    if isinstance(exc, websockets.InvalidStatus):
        status = exc.response.status_code
        detail = {
            401: "Check the API key in your local prompt.",
            403: "Check project access to GPT-Live.",
            429: "Check API billing and rate limits.",
        }.get(status, "Check the GPT-Live endpoint and project access.")
        return f"GPT-Live rejected the WebSocket connection (HTTP {status}). {detail}"
    return f"The GPT-Live WebSocket could not connect ({type(exc).__name__})."


@dataclass
class Turn:
    token: str | None
    audio: bytearray = field(default_factory=bytearray)
    quiet_samples: int = 0
    delegation_id: str | None = None
    # Text of the readback that was playing when this turn began. Noise or the speaker's own
    # echo must not cut a readback short, so the readback keeps playing until real words arrive.
    over_text: str | None = None
    over_confirm: bool = False
    start_ms: int = 0
    speech_end_ms: int = 0
    live_text: str = ""
    transcript_end_ms: int = 0
    voiced_samples: int = 0
    id: str = field(default_factory=lambda: uuid4().hex)


@dataclass
class Readback:
    tag: str
    token: str | None
    turn_id: str | None = None
    samples: int = 0
    sent: bool = False
    expression_turn: int = 0
    estimated_samples: int = 0
    text: str = ""


ECHO_WORD = re.compile(r"[a-z0-9]+")


def echo_of(heard, spoken):
    """Did the microphone just pick up our own readback? Most of the heard words appear in what we're saying."""
    words = ECHO_WORD.findall(heard.lower())
    said = set(ECHO_WORD.findall(spoken.lower()))
    if not words or not said:
        return False
    if parse(heard).kind in {"off", "gen_off", "cancel"}:
        return False        # "output off" and "cancel" always count, even when the readback used those words
    return sum(word in said for word in words) >= max(1, round(.6 * len(words)))


def encode(pcm):
    return base64.b64encode(pcm).decode("ascii")


def audible(pcm, threshold):
    count = len(pcm) // 2
    return count > 0 and sum(sample * sample for (sample,) in struct.iter_unpack("<h", pcm)) > count * threshold**2


# A short word list steers recognition toward bench terms ("scope", not "skull"; "DMM", not "gemm").
VOCABULARY = ("Bench words: DMM, multimeter, scope, oscilloscope, power supply, waveform generator, "
              "output on, output off, volts, millivolts, milliamps, hertz, kilohertz.")
LATIN = re.compile(r"[A-Za-z0-9]")


def clean_transcript(text):
    text = text.strip()
    folded = text.casefold().strip(" .")
    # With no speech, a recognizer can return its prompt. That is not a command.
    # Short real commands like "output off" also appear in the word list, so only longer runs count.
    echoed = len(folded.split()) >= 5 and folded in VOCABULARY.casefold()
    if not folded or echoed or folded.startswith("bench words"):
        return ""
    if "include every spoken number" in folded and "use literal wording" in folded:
        return ""
    return text


def wav_bytes(pcm):
    target = io.BytesIO()
    with wave.open(target, "wb") as writer:
        writer.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        writer.writeframes(pcm)
    return target.getvalue()


class Live:
    def __init__(self, client, handle, capture_token, transition, arm, trace=None, map_request=None):
        self.client = client
        self.handle = handle
        self.capture_token = capture_token
        self.transition = transition
        self.arm = arm
        self.record = trace or (lambda *args, **fields: None)
        self.map_request = map_request
        self.ws = None
        self.http = None
        self.ready = False
        self.turn = None
        self.processing = None
        self.thinking_turn = None
        self.preroll = bytearray()
        self.voiced_samples = 0
        self.voice_started_at = 0.0
        self.session_started_at = time.monotonic()
        self.readback = None
        self.speech_timing_scale = 1.0
        self.dismissed_token = None
        self.threshold = int(os.environ.get("BENCH_VAD_RMS", "600"))

    @classmethod
    def settings(cls):
        return os.environ.get("OPENAI_LIVE_MODEL", DEFAULT_MODEL), bool(os.environ.get("OPENAI_API_KEY"))

    async def send(self, message):
        await self.ws.send(json.dumps(message))

    async def open(self):
        model, configured = self.settings()
        if not configured:
            raise VoiceError("Set OPENAI_API_KEY on the bridge computer to start voice.")
        url = os.environ.get("OPENAI_LIVE_URL", "wss://api.openai.com/v1/live/sessions")
        if not url.startswith("wss://"):
            raise VoiceError("OPENAI_LIVE_URL must use a secure WebSocket.")
        headers = {"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"}
        safety_id = os.environ.get("OPENAI_SAFETY_IDENTIFIER")
        if safety_id:
            headers["OpenAI-Safety-Identifier"] = safety_id
        try:
            tls = tls_context()
        except OSError as exc:
            raise VoiceError(f"Python could not load its trusted CA certificates ({type(exc).__name__}). Check SSL_CERT_FILE and SSL_CERT_DIR.") from exc
        self.http = api_client(tls)
        try:
            self.ws = await websockets.connect(url, additional_headers=headers, ssl=tls, open_timeout=10, close_timeout=2)
        except (OSError, TimeoutError, websockets.WebSocketException) as exc:
            raise VoiceError(connection_error(exc)) from exc
        await self.send({
            "type": "session.start", "event_id": uuid4().hex,
            "session": {
                "model": model,
                "instructions": INSTRUCTIONS,
                "audio": {
                    "format": {"type": "audio/pcm", "rate": SAMPLE_RATE},
                    "output": {"voice": os.environ.get("OPENAI_LIVE_VOICE", VOICE)},
                },
                "delegation": {"type": "client", "acknowledgement_delay_ms": 800},
            },
        })
        try:
            async with asyncio.timeout(12):
                async for raw in self.ws:
                    event = json.loads(raw)
                    if event["type"] == "session.started":
                        self.session_started_at = time.monotonic()
                        self.ready = True
                        self.record("live.connected", model=model, vad_rms=self.threshold)
                        return
                    if event["type"] == "error":
                        raise VoiceError(self.error_message(event))
        except TimeoutError as exc:
            raise VoiceError("GPT-Live did not finish starting the session.") from exc
        raise VoiceError("GPT-Live closed before the session was ready.")

    @staticmethod
    def error_message(event):
        code = event.get("error", {}).get("code", "unknown error")
        return f"GPT-Live rejected a request ({code}). Check model access and session settings."

    async def close(self):
        self.ready = False
        tasks = []
        if self.processing and not self.processing.done():
            self.processing.cancel()
            tasks.append(self.processing)
        await asyncio.gather(*tasks, return_exceptions=True)
        if self.ws:
            await self.ws.close()
        if self.http:
            await self.http.aclose()

    async def finish_session(self):
        if not self.ready:
            return
        self.ready = False
        if self.processing and not self.processing.done():
            self.processing.cancel()
        await self.send({"type": "session.close", "event_id": uuid4().hex})

    async def append(self, data):
        if not self.ready or not isinstance(data, str) or len(data) > 8192:
            return
        try:
            pcm = base64.b64decode(data, validate=True)
        except ValueError:
            return
        if not pcm or len(pcm) % 2:
            return
        # Continue sending both speech and silence so the model can listen while it speaks.
        await self.capture(pcm)
        await self.send({"type": "session.input_audio.append", "audio": data})

    async def capture(self, pcm):
        samples = len(pcm) // 2
        loud = audible(pcm, self.threshold)
        now = time.monotonic()
        session_ms = self.session_ms(now)
        if self.turn is None:
            self.preroll.extend(pcm)
            del self.preroll[:-CHUNK * 8]
            if loud and self.voiced_samples == 0:
                self.voice_started_at = now - samples / SAMPLE_RATE
            self.voiced_samples = self.voiced_samples + samples if loud else 0
            onset = MIN_VOICED if self.readback and self.readback.token else SPEECH_ONSET
            if self.voiced_samples < onset:
                return
            # Sound during a readback doesn't stop it yet: bench noise and our own speaker echo are loud too.
            # The readback stops once this turn turns out to hold real words (see process).
            playing = self.readback
            # Associate a confirmation with a new utterance that starts after readback.
            token = await self.capture_token(self.voice_started_at)
            self.turn = Turn(token, self.preroll, start_ms=self.session_ms(self.voice_started_at),
                             speech_end_ms=session_ms, voiced_samples=self.voiced_samples,
                             over_text=playing.text if playing else None,
                             over_confirm=bool(playing and playing.token))
            self.record("voice.onset", turn=self.turn.id, spoken_confirmation_ready=bool(token),
                        over_readback=bool(playing))
            self.preroll = bytearray()
            self.voiced_samples = 0
            if playing:
                return
            # A newer utterance supersedes an uncommitted transcription.
            previous = self.processing
            if previous and not previous.done():
                previous.cancel()
                with suppress(asyncio.CancelledError):
                    await previous
            await self.transition("hearing")
            return
        turn = self.turn
        turn.audio.extend(pcm)
        turn.quiet_samples = 0 if loud else turn.quiet_samples + samples
        if loud:
            turn.speech_end_ms = session_ms
            turn.voiced_samples += samples
        if len(turn.audio) > MAX_TURN_BYTES:
            self.turn = None
            if turn.over_text is not None:
                self.record("voice.noise_dropped", turn=turn.id)    # long noise over a readback: keep the readback
                return
            await self.transition("listening", "That command was too long. Try a short bench command.")
            return
        live_text = self.fast_text(turn) if turn.quiet_samples >= READ_PAUSE else None
        if live_text or turn.quiet_samples >= COMMAND_PAUSE:
            self.turn = None
            if turn.voiced_samples < MIN_VOICED:
                self.record("voice.short_noise", turn=turn.id, voiced_ms=turn.voiced_samples * 1000 // SAMPLE_RATE)
                if not self.readback:
                    await self.transition("listening")
                return
            self.thinking_turn = turn
            self.processing = asyncio.create_task(self.process(turn, live_text))

    def session_ms(self, now):
        return int((now - self.session_started_at) * 1000)

    @staticmethod
    def fast_text(turn):
        text = turn.live_text.strip()
        # Live captions can stop mid-sentence ("What's the voltage" for
        # "What's the voltage setpoint now?"). If the person spoke for longer
        # than the caption takes to say, wait for the full transcription.
        if turn.voiced_samples / SAMPLE_RATE > .9 * speech_seconds(text) + .15:
            return None
        if turn.transcript_end_ms >= turn.speech_end_ms - 250 and parse(text).kind in FAST_INTENTS:
            return text
        return None

    async def context(self, channel, content, delegation_id):
        await self.send({
            "type": f"session.{channel}.append", "event_id": uuid4().hex,
            "delegation_id": delegation_id, "content": content,
        })

    async def process(self, turn, live_text=None):
        try:
            if turn.over_text is None:
                await self.transition("thinking")
            trim = 2 * max(0, turn.quiet_samples - SAMPLE_RATE * 120 // 1000)
            audio = turn.audio[:-trim] if trim else turn.audio
            text = live_text or await self.transcribe(audio)
            self.record("voice.transcribed", turn=turn.id, source="gpt-live" if live_text else "audio-transcription",
                        text=text[:500], streamed_candidate=turn.live_text[:500],
                        voiced_ms=turn.voiced_samples * 1000 // SAMPLE_RATE,
                        since_speech_ms=self.session_ms(time.monotonic()) - turn.speech_end_ms)
            if turn.over_text is not None:
                # While the bench asks for a yes, only a yes, a no or a real bench command counts.
                # Mumbles the recognizer turns into words ("the negative points") are noise.
                unknown = bool(text) and turn.over_confirm and parse(text).kind == "help"
                if not text or unknown or echo_of(text, turn.over_text):
                    # Noise or our own voice. The readback plays on, and its yes can still arm.
                    self.record("voice.ignored_over_readback", turn=turn.id, text=text[:200], echo=bool(text))
                    if not self.readback:
                        await self.transition("listening")
                    return
                await self.stop()    # real words: the person is talking over the readback
                await self.transition("thinking")
            if not text:
                await self.transition("listening")
                return
            if turn.token and parse(text).kind == "help" and len(text.split()) <= 3:
                # A change is waiting for its yes. "Going." or "Power." from bench noise is not an answer,
                # and it mustn't throw the change away or read it all again.
                self.record("voice.ignored_while_confirming", turn=turn.id, text=text[:120])
                await self.transition("listening")
                return
            text = text[:500]
            mapped = None
            if not live_text and parse(text).kind == "help":
                mapped = await self.map_request(text) if self.map_request else await route(self.http, text)
                self.record("voice.routed", turn=turn.id,
                            command=mapped if isinstance(mapped, str) else None,
                            plan=list(mapped.steps) if isinstance(mapped, Plan) else None,
                            conversational=isinstance(mapped, ConversationReply))
            # Live transcript fragments are accepted only for non-actuating
            # requests. They never have a confirmation token or a model route.
            token = None if live_text else turn.token
            if mapped:
                reply = await self.handle(text, token, mapped)
            else:
                reply = await self.handle(text, token)
            if reply is None:
                return
            if not reply.text:
                # A scripted silence: the orb already shows the mood. Nothing to say.
                await self.transition("listening")
                return
            # Use the text already shown by the console as the sole speech
            # source. An independent phrasing pass can alter bench readings.
            if turn.delegation_id:
                await self.context("thinking", f"The bridge's speaker will play: {reply.text}", turn.delegation_id)
            await self.play_readback(reply, turn)
        except (httpx.HTTPError, ValueError, VoiceError, websockets.WebSocketException) as exc:
            status = f" (HTTP {exc.response.status_code})" if isinstance(exc, httpx.HTTPStatusError) else ""
            self.record("voice.error", turn=turn.id, error=type(exc).__name__, status=status.strip())
            await self.transition("listening", f"Voice command or readback failed{status}. Repeat the command.")
        finally:
            if self.thinking_turn is turn:
                self.thinking_turn = None

    async def transcribe(self, pcm):
        models = [os.environ.get("OPENAI_TRANSCRIPTION_MODEL", "gpt-4o-mini-transcribe"),
                  os.environ.get("OPENAI_TRANSCRIPTION_FALLBACK_MODEL", "gpt-4o-transcribe")]
        text = ""
        for model in dict.fromkeys(filter(None, models)):
            recognition = await self.http.post(
                "audio/transcriptions",
                files={"file": ("command.wav", wav_bytes(pcm), "audio/wav")},
                data={"model": model, "language": "en", "prompt": VOCABULARY},
            )
            recognition.raise_for_status()
            text = clean_transcript(recognition.json().get("text", ""))
            # "アウトロフ" for "output off": English speech heard in another script. Ask the larger model.
            if not text or LATIN.search(text):
                return text
            self.record("voice.unreadable", model=model, text=text[:80])
        return ""

    async def play_readback(self, reply, turn=None):
        if reply.token and reply.token == self.dismissed_token:
            return
        # This estimate drives visual timing while audio streams. Only the
        # actual PCM sample count is used by the playback acknowledgement.
        base_samples = max(SAMPLE_RATE // 2, round(SAMPLE_RATE * (.16 + speech_seconds(reply.text))))
        readback = Readback(uuid4().hex, reply.token, turn.id if turn else None,
                            expression_turn=reply.expression_turn, text=reply.text,
                            estimated_samples=round(base_samples * self.speech_timing_scale))
        self.readback = readback
        byte_limit = MAX_READBACK_BYTES if reply.token else MAX_ANSWER_BYTES
        self.record("speech.request", turn=readback.turn_id, text=reply.text, expression=reply.expression,
                    confirmation_required=bool(readback.token))
        energy = 0
        try:
            cues = reply.expression_cues
            request = self.speech_request(reply.text, reply.expression, cues)
            async with self.http.stream("POST", "audio/speech", json=request) as response:
                response.raise_for_status()
                async for pcm in response.aiter_bytes(CHUNK):
                    if self.readback is not readback:
                        return
                    if len(pcm) % 2 or readback.samples * 2 + len(pcm) > byte_limit:
                        raise VoiceError("The speech response exceeded the supported audio frame or duration.")
                    first_chunk = not readback.samples
                    if first_chunk:
                        first_audio_delay = self.session_ms(time.monotonic()) - turn.speech_end_ms if turn else None
                        self.record("speech.first_audio", turn=readback.turn_id, since_speech_ms=first_audio_delay)
                        await self.transition("speaking")
                    readback.samples += len(pcm) // 2
                    energy += sum(sample * sample for (sample,) in struct.iter_unpack("<h", pcm))
                    if self.readback is readback:
                        chunk = {"type": "audio.chunk", "tag": readback.tag, "data": encode(pcm)}
                        if first_chunk:
                            chunk.update(expression=reply.expression, expression_cues=cues,
                                         expression_turn=readback.expression_turn,
                                         estimated_samples=readback.estimated_samples)
                        await self.client(chunk)
        except (httpx.HTTPError, VoiceError):
            if self.readback is readback:
                await self.stop()
            raise
        if self.readback is readback:
            if not readback.samples:
                await self.stop()
                raise VoiceError("The speech response was empty.")
            if energy <= readback.samples * SILENT_RMS ** 2:
                # The operator heard nothing, so this readback must not arm a spoken yes.
                self.record("speech.silent", turn=readback.turn_id, samples=readback.samples)
                await self.stop()
                raise VoiceError("The speech response was silent.")
            readback.sent = True
            ratio = readback.samples / base_samples
            if .55 <= ratio <= 1.7:
                self.speech_timing_scale = .75 * self.speech_timing_scale + .25 * ratio
            self.record("speech.queued", turn=readback.turn_id, samples=readback.samples)
            await self.client({"type": "audio.end", "tag": readback.tag, "samples": readback.samples})

    @staticmethod
    def speech_request(text, expression="neutral", cues=None):
        return {
            "model": os.environ.get("OPENAI_SPEECH_MODEL", "gpt-4o-mini-tts"),
            "voice": voice.current(),
            "input": text,
            "instructions": ("Read the input verbatim, including every number and unit. Add no words or sound effects. " +
                             voice.style() + " " +
                             PROSODY[safe_expression(expression)] + cue_direction(cues) + slip_direction(text)),
            "response_format": "pcm",
        }

    async def synthesize(self, text):
        # The speech service has returned all-silent audio for short phrases.
        # A readback the operator cannot hear must never arm a confirmation.
        for _ in range(2):
            response = await self.http.post("audio/speech", json=self.speech_request(text))
            response.raise_for_status()
            pcm = response.content
            if not pcm or len(pcm) % 2 or len(pcm) > MAX_READBACK_BYTES:
                raise VoiceError("The exact readback could not be played.")
            if audible(pcm, SILENT_RMS):
                return pcm
            self.record("speech.silent", characters=len(text))
        raise VoiceError("The speech service returned silence. Repeat the command.")

    async def acknowledge(self, tag, played_samples):
        readback = self.readback
        if not readback or readback.tag != tag or not readback.sent:
            return
        self.readback = None
        complete = type(played_samples) is int and played_samples == readback.samples
        self.record("speech.played", turn=readback.turn_id, complete=complete, expected_samples=readback.samples,
                    played_samples=played_samples if type(played_samples) is int else None)
        if complete:
            if readback.token:
                await self.arm(readback.token)
            await self.transition("listening")
        else:
            await self.transition("listening", "Readback playback was incomplete. Repeat the command.")

    async def stop(self):
        pending = self.readback
        self.readback = None
        if pending:
            self.record("speech.interrupted", turn=pending.turn_id, queued_samples=pending.samples)
            await self.client({"type": "audio.clear", "tag": pending.tag})

    def can_announce(self):
        return (self.ready and self.turn is None and self.voiced_samples == 0 and self.readback is None
                and (self.processing is None or self.processing.done()))

    def announce(self, reply):
        async def play_notice():
            try:
                await self.play_readback(reply)
            except (httpx.HTTPError, VoiceError, OSError, websockets.WebSocketException) as exc:
                self.record("speech.announcement_failed", error=type(exc).__name__)
                await self.transition("listening")

        self.processing = asyncio.create_task(play_notice())

    async def dismiss_readback(self, token):
        self.dismissed_token = token
        if self.readback and self.readback.token == token:
            await self.stop()
            if self.processing and not self.processing.done():
                self.processing.cancel()
            await self.transition("listening")

    async def interrupt(self):
        if self.processing and not self.processing.done():
            self.processing.cancel()
            with suppress(asyncio.CancelledError):
                await self.processing
        self.turn = None
        self.preroll.clear()
        self.voiced_samples = 0
        await self.stop()
        await self.transition("listening")

    async def handle_event(self, event):
        kind = event["type"]
        if kind == "session.input_transcript.delta":
            turn = self.turn
            start, end, delta = event.get("start_ms"), event.get("end_ms"), event.get("delta")
            if (turn and isinstance(start, int) and isinstance(end, int) and isinstance(delta, str)
                    and turn.start_ms - 250 <= start < end
                    and end >= max(turn.start_ms, turn.transcript_end_ms)
                    and end <= self.session_ms(time.monotonic()) + 250):
                turn.live_text += delta
                turn.transcript_end_ms = end
        elif kind == "session.delegation.created":
            delegation = event["delegation"]
            if delegation.get("target") == "client":
                active_turn = self.turn or self.thinking_turn
                if active_turn and active_turn.delegation_id is None:
                    active_turn.delegation_id = delegation["id"]
                    await self.context("thinking", "The bench controller is checking this request.", delegation["id"])
        elif kind == "error":
            raise VoiceError(self.error_message(event))

    async def run(self):
        async for raw in self.ws:
            event = json.loads(raw)
            if event["type"] == "session.closed":
                return
            await self.handle_event(event)
        if self.ready:
            raise VoiceError("GPT-Live disconnected.")
