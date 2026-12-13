"""Conversation state and the one-use confirmation gate."""
from collections import deque
from dataclasses import dataclass, field, replace
from decimal import ROUND_HALF_UP, Decimal
import re
import os
import time
from uuid import uuid4

from . import discovery
from .banter import Banter
from .voice import voice as speaking_voice   # handle() has its own `voice` flag
from .expression import cue_score, safe_expression
from .instruments import BenchError
from .intent import DEVICE_WORDS, Intent, fragment, hush, parse, restated, tidy
from .lab import Lab, is_why, num_text, reading_value
from . import troubleshoot
from .remote import DMM_MODE_NAMES, GENERATOR_WRITES, SCOPE_WRITES, spoken_reading
from .planner import CONTROLS, Plan, build as build_plan, describe as describe_step, needs_yes, repair, result_key
from .planner import is_read, roles_of, watch
from .planner import prompt as plan_prompt
from .routing import ConversationReply
from .scope import confirmation_prompt, needs_confirmation

HELP = "Sorry, I didn't get that. Try “read the multimeter” or “set the supply to 3 volts.”"
UNHEARD = "Sorry, I didn't catch that."
HOLD = re.compile(r"\b(?:don'?t|do not|not yet|never ?mind|hold on|wait|leave it)\b")
# Words that pick the 33522B. Without them, frequency talk while the scope's WaveGen drives the LED ring means the WaveGen.
NAMED_GENERATOR = re.compile(r"\b(?:function generator|signal generator|33522\w*|generator channel|channel (?:one|two|1|2)|"
                             r"both channels|orb)\b")
RING_FIELDS = {"frequency": "frequency", "gen_amplitude": "amplitude"}
RING_WAVES = {"SIN": "SIN", "SQU": "SQU", "RAMP": "RAMP", "TRI": "RAMP", "PULS": "PULS", "NOIS": "NOIS"}
RESUME_SECONDS = 300            # "continue" picks up a long line cut off within the last five minutes
REPEAT_YES_SECONDS = 20         # a second "yes" this soon after a change went through is the same yes
# "I said the DMM", "no, the power supply", "use the generator": an answer that only names an instrument.
DEVICE_ONLY = re.compile(
    r"(?:(?:no|yeah|yes|ok(?:ay)?|sorry|i said|i mean|i meant|i'm talking about|use|on|for|with|it's|it is)[, ]+)*"
    r"(?:the |my |a )?(?P<device>.+?)(?: please)?")
READ_WORDS = re.compile(r"\b(?:read|measure|check|show|what(?:'s| is)?|tell me|value|reading)\b")

SUPPLY_WRITES = {"voltage", "voltage_on", "on", "current_limit"}
CONFIRM_WRITES = SUPPLY_WRITES | GENERATOR_WRITES | {"dmm_mode"}
ASIDES = {
    "voltage": "A rail with boundaries. How civilized.",
    "voltage_on": "The circuit is awake. I envy its energy.",
    "on": "The circuit is awake. I envy its energy.",
    "scope_capture": "One glamour shot of the waveform.",
    "gen_capture": "The generator sends its best side.",
    "snapshot": "The bench has submitted its paperwork.",
}
JOKES = (
    "I invited the multimeter to dinner. It asked whether there would be resistance.",
    "I asked the oscilloscope for a second opinion. It gave me two channels.",
    "My performance review said I work well under load. The power supply took that personally.",
)


@dataclass
class Pending:
    token: str
    owner: str
    intent: Intent
    snapshot: object
    prompt: str
    generation: dict
    deadline: float | None = None
    ready_at: float = 0
    proposed_at: float = field(default_factory=time.monotonic)
    retried: bool = False


@dataclass(frozen=True)
class Reply:
    text: str
    token: str | None = None
    expression: str = "neutral"
    aside_at: int | None = None
    expression_turn: int = 0
    beats: tuple = ()               # (character offset, expression): scripted mood changes mid-line

    def __post_init__(self):
        # Presentation follows the gate. An expression never creates or arms a token.
        object.__setattr__(self, "expression", "focused" if self.token else safe_expression(self.expression))

    @property
    def expression_cues(self):
        return cue_score(self.text, self.expression, self.aside_at, confirmation=bool(self.token), beats=self.beats)


@dataclass
class Conversation:
    device: str | None = None
    channel: int | None = None
    tool_id: str | None = None
    last_reply: Reply | None = None
    unresolved: str | None = None


class Desk:
    def __init__(self, bench):
        self.bench = bench
        self.pending = None
        self.transcript = deque(maxlen=30)
        self.conversations = {}
        self.audio_owner = None
        self.audio_device = None
        self.voice_status = "idle"
        self.dry = os.environ.get("BENCH_PERSONA", "dry") != "plain"
        self.banter = Banter(getattr(bench, "persona_name", None))
        self.used_asides = set()
        self.long_line = None           # (time, Reply): the last long line, for "continue" after an interruption
        self.last_confirmed = None      # (time, text): the last confirmed change's result, for a repeated yes
        self.heard = ""                 # the words of the request being handled
        self.next_joke = 0
        self.expression = "neutral"
        self.expression_turn = 0
        self.expression_cues = cue_score("", "neutral")
        path = bench.journal.path
        speaking_voice.load(os.path.join(os.path.dirname(os.path.abspath(path)), "voice.json") if path else None,
                   getattr(bench, "persona_voice", None))
        self.lab = Lab(os.path.join(os.path.dirname(os.path.abspath(path)), "labs") if path else None)
        self.seen_capture = bench.captures.recent[0]["name"] if bench.captures.recent else None
        self.seen_response = bench.last_response

    def discard(self, owner=None):
        if self.pending and (owner is None or self.pending.owner == owner):
            self.pending = None

    def forget(self, owner):
        self.discard(owner)
        self.conversations.pop(owner, None)

    def invalidate_devices(self, roles):
        """Discard approvals bound to an old connection, even on same-model reattachment."""
        pending = self.pending
        revoked = None
        if pending and roles_of(pending.intent) & set(roles):
            revoked = pending
            self.discard()
            conversation = self.conversations.get(pending.owner)
            if conversation and conversation.last_reply and conversation.last_reply.text == pending.prompt:
                conversation.last_reply = None
        for conversation in self.conversations.values():
            if conversation.device in roles:
                conversation.device = conversation.channel = None
                # Keep a specifically selected tool ID. A pronoun may refer to
                # its offline record, never automatically to a replacement.
        return revoked

    def pending_for(self, owner):
        pending = self.pending
        if pending and pending.owner == owner:
            moved = {role for role, generation in pending.generation.items()
                     if self.bench.device_generation(role) != generation}
            if moved:
                self.invalidate_devices(moved)
                return None
            expiry = pending.deadline or pending.proposed_at + 45
            if time.monotonic() < expiry:
                return pending
            self.discard(owner)
        return None

    def token_for(self, owner, started_at=None):
        pending = self.pending_for(owner)
        at = time.monotonic() if started_at is None else started_at
        if pending and pending.deadline and pending.ready_at <= at < pending.deadline:
            return pending.token
        return None

    def arm(self, owner, token, guard=0):
        pending = self.pending_for(owner)
        if not pending or pending.owner != owner or pending.token != token or pending.deadline is not None:
            return False
        if time.monotonic() - pending.proposed_at > 45:
            self.discard(owner)
            return False
        pending.ready_at = time.monotonic() + guard
        pending.deadline = pending.ready_at + 15
        return True

    def message(self, role, text):
        self.transcript.append({"role": role, "text": text})

    def record_reply(self, conversation, reply):
        self.expression = reply.expression
        self.expression_turn += 1
        reply = replace(reply, expression_turn=self.expression_turn)
        self.expression_cues = reply.expression_cues
        if reply.text:                    # a scripted silence shows the mood and leaves no line behind
            self.transcript.append({"role": "assistant", "text": reply.text, "expression": reply.expression})
        if len(reply.text.split()) >= 14 and not reply.token:
            self.long_line = (time.monotonic(), replace(reply, token=None))
        # A display or spoken repeat carries the delivery of the previous turn,
        # but a confirmation can be issued only by offer() after checking pending state.
        conversation.last_reply = replace(reply, token=None)
        return reply

    def state(self):
        pending = self.pending_for(self.pending.owner) if self.pending else None
        if pending:
            expiry = pending.deadline if pending.deadline else pending.proposed_at + 45
        state = self.bench.summary()
        state.update({
            "pending": {
                "token": pending.token, "prompt": pending.prompt, "armed": pending.deadline is not None,
                "deadline_ms": max(0, int((expiry - time.monotonic()) * 1000)),
            } if pending else None,
            "voice": self.voice_status,
            "expression": self.expression,
            "expression_turn": self.expression_turn,
            "expression_cues": self.expression_cues,
            "audio_device": self.audio_device,
            "transcript": list(self.transcript),
            "journal": list(self.bench.journal.rows),
            "journal_count": self.bench.journal.sequence,
            "lab": self.lab.summary(),
        })
        return state

    def handle(self, owner, text, allowed_token, voice=False, mapped=None):
        self.message("user", text)
        self.heard = text
        conversation = self.conversations.setdefault(owner, Conversation())
        intent = parse(text, conversation.device)
        if intent.kind == "scope_action" and self.dry and self.banter.scene and hush(text):
            intent = Intent("hush")         # mid-scene, "Stop." is for him, not the scope's capture
        if intent.kind == "help" and self.lab.plan and is_why(text) and not isinstance(mapped, Plan):
            # "Why is the output so small?" in the middle of a lab is a debugging question about this bench.
            intent, mapped = Intent("lab", "debug", target=text.strip()[:400]), None
        last = getattr(self.bench, "wavegen_last", None)
        if last and last.get("output"):
            self.banter.led_hz = last["frequency"]
        if intent.kind == "correction":
            intent = self.corrected(self.pending_for(owner), intent)
        # "Go on" and "carry on" mean yes when a change waits; with nothing waiting they're for him.
        scripted = (intent.kind == "help" or (self.banter.overrides(text) and not conversation.unresolved
                                              and not self.pending_for(owner))
                    or (intent.kind == "confirm" and not self.pending_for(owner)))
        beat = self.banter.match(text, self.recent()) if scripted and self.dry and not isinstance(mapped, Plan) else None
        if beat and beat.action == "repeat":
            # "What?": the last line again. A change waiting for its yes is read again by the usual path instead.
            last = next((row for row in reversed(self.transcript) if row["role"] == "assistant"), None)
            if last and not self.pending_for(owner):
                return self.record_reply(conversation, Reply(last["text"], expression=last.get("expression", "neutral")))
            beat = None
        if beat and beat.action == "resume":
            # "Continue", "you were saying?": the long line that was cut off, again.
            if self.long_line and time.monotonic() - self.long_line[0] < RESUME_SECONDS:
                return self.record_reply(conversation, self.long_line[1])
            return self.record_reply(conversation, Reply("That was all, sir.", expression="wry"))
        if beat:
            # A line from the script. A change waiting for its yes keeps waiting.
            if beat.action == "orb_appear":
                try:
                    self.bench.orb_show()          # [scope_orb] home = "cue": the orb blooms as he answers
                except BenchError as exc:
                    self.bench.journal.add("bridge", "ERROR", str(exc))
            if beat.action == "orb_return" and self.bench.orb_revealed:
                try:
                    self.bench.orb_return()
                except BenchError:
                    pass
            text = beat.text
            if beat.action == "next_voice":
                text = text.format(name=speaking_voice.next().capitalize())   # spoken in the new voice
            return self.record_reply(conversation, Reply(text, expression=beat.expression, beats=beat.beats))
        if intent.kind != "help":
            mapped = None
        elif isinstance(mapped, Plan):
            pass
        elif mapped:
            if isinstance(mapped, ConversationReply):
                self.discard(owner)
                conversation.unresolved = text if mapped.text.startswith("Which") else None
                return self.record_reply(conversation, Reply(mapped.text, expression=mapped.expression))
            candidate = parse(mapped, conversation.device)
            if candidate.kind not in {"help", "confirm", "cancel", "off", "gen_off"}:
                intent = candidate
            else:
                mapped = None
        if isinstance(mapped, Plan):
            ring = self.ring_plan(mapped.steps, text)
            if ring:
                intent, mapped = ring, None
        elif self.drives_ring(text):
            intent = self.ring_intent(intent) or intent
        said = restated(text)
        if intent.kind == "help" and not mapped and fragment(text):
            return self.record_reply(conversation, Reply("", expression="neutral"))   # the rest is still coming
        if intent.kind == "help" and not mapped and HOLD.search(tidy(said).replace("’", "'")):
            self.discard(owner)
            return self.record_reply(conversation, Reply("Okay. Nothing changed.", expression="neutral"))
        if intent.kind == "help" and not mapped:
            # An answer that only names an instrument completes the request that prompted the question.
            device = self.named_device(said)
            if device:
                earlier, conversation.unresolved = conversation.unresolved, None
                conversation.device, conversation.channel, conversation.tool_id = device, None, None
                if earlier and READ_WORDS.search(tidy(earlier)) and device in self.bench.resources:
                    intent = Intent(discovery.READ_KIND[device])
                else:
                    reply = Reply(f"What would you like to do with the {discovery.NAMES[device]}?", expression="curious")
                    return self.record_reply(conversation, reply)
        if intent.kind == "help" and not mapped and self.dry:
            line = self.banter.fallback(text, self.recent())          # off script in a scene: stay in character
            if line:
                return self.record_reply(conversation, Reply(line.text, expression=line.expression))
        ambiguous_supply = conversation.device in {"generator", "dmm", "scope"} or (conversation.tool_id and not conversation.device)
        if (ambiguous_supply and intent.kind in SUPPLY_WRITES and
                tidy(said).startswith(("turn it ", "set it ", "change it ", "drop it ", "raise it ", "bump it ", "crank it ",
                                        "dial it ", "make it ", "put it ", "bring it ", "push it ", "ramp it "))):
            intent = Intent("clarify_target")
        try:
            reply = self.resolve(owner, intent, allowed_token, voice, mapped)
        except (BenchError, OSError) as exc:
            self.discard()
            message = str(exc) if isinstance(exc, BenchError) else "The command journal is unavailable. Check the bridge."
            try:
                self.bench.journal.add("bridge", "ERROR", message)
            except OSError:
                pass
            reply = Reply(message, expression="concerned")
        unclear = reply.text == HELP or reply.text.startswith(("Which instrument", "Which setting",
                                                                 "The supply is set to 0 volts"))
        conversation.unresolved = text if unclear else None
        self.after_lab(text, intent, reply)
        return self.record_reply(conversation, reply)

    def recent(self):
        return [row["text"] for row in list(self.transcript)[-6:]]

    @staticmethod
    def corrected(pending, correction):
        """ "Sorry, one hertz" said on its own: the waiting change with the new number. Otherwise not understood."""
        if pending is None:
            return Intent("help")
        intent, value = pending.intent, correction.value
        if correction.target == "hertz":
            if intent.kind == "wavegen" and "frequency" in dict(intent.value or ()):
                return Intent("wavegen", tuple((key, value if key == "frequency" else old) for key, old in intent.value))
            if intent.kind == "frequency":
                return replace(intent, value=value)
        if correction.target == "volts" and intent.kind in {"voltage", "voltage_on"}:
            return replace(intent, value=value)
        return Intent("help")

    def scene_brief(self):
        """The director's notes for the router (Banter.brief), or None with the persona off."""
        if not self.dry:
            return None
        last = getattr(self.bench, "wavegen_last", None)
        hz = last["frequency"] if last and last.get("output") else None
        showing = ("channels 3 and 4, the drive and the current" if getattr(self.bench, "probe_view", False)
                   else "the orb" if getattr(self.bench, "orb_motion", None) is not None else "the last setup")
        return self.banter.brief(self.recent(), hz, showing)

    def drives_ring(self, text):
        """The scope's WaveGen drives the LED ring, and the 33522B is busy with the orb or beside the point.
        Then "set the frequency to 1 hertz" means the WaveGen, unless the 33522B is named."""
        last = getattr(self.bench, "wavegen_last", None)
        if not last or not last.get("output") or NAMED_GENERATOR.search(tidy(text)):
            return False
        return getattr(self.bench, "orb_motion", None) is not None or self.banter.scene == "led"

    @staticmethod
    def ring_intent(intent):
        """A 33522B request as what it means for the ring: a WaveGen setting, or the probe view. None if neither."""
        kind = intent.kind.removeprefix("focused_")
        if kind in RING_FIELDS and isinstance(intent.value, Decimal):
            return Intent("wavegen", ((RING_FIELDS[kind], intent.value),))
        if kind == "gen_wave" and intent.value in RING_WAVES:
            return Intent("wavegen", (("function", RING_WAVES[intent.value]),))
        if kind == "scope_fit":
            return Intent("scope_reveal")         # "show it on the scope": the ring's drive and current
        return None

    def ring_plan(self, steps, text):
        """A router plan that wraps a WaveGen change in 33522B output steps, as the one WaveGen change it is.
        None for a plan that does anything else."""
        from .wavegen import ORDER
        fields, off = {}, False
        named = NAMED_GENERATOR.search(tidy(text))
        drives = self.drives_ring(text)
        wavegen_step = False
        for step in steps:
            intent = parse(step)
            if intent.kind in {"gen_off", "gen_on"} and not named:
                continue
            if intent.kind == "wavegen_off":
                off = True
                continue
            if intent.kind == "wavegen":
                wavegen_step = True
                fields.update(dict(intent.value or ()))
                continue
            ring = self.ring_intent(intent) if drives else None
            if ring is None or ring.kind != "wavegen":
                return None
            fields.update(dict(ring.value))
        if not fields or not (drives or wavegen_step) or (off and not fields.get("output")):
            return None
        return Intent("wavegen", tuple((key, fields[key]) for key in ORDER if key in fields))

    @staticmethod
    def named_device(text):
        match = DEVICE_ONLY.fullmatch(tidy(text))
        if not match:
            return None
        return next((key for key, words in DEVICE_WORDS.items() if re.fullmatch(words, match["device"])), None)

    def resolve(self, owner, intent, allowed_token, voice, mapped=None):
        old_pending = self.pending_for(owner)
        active_token = self.token_for(owner)
        self.discard(owner)
        conversation = self.conversations[owner]
        if intent.kind == "hush":
            # "Stop." means stop talking. A change waiting for its yes is dropped; nothing is turned off.
            return Reply("Cancelled." if old_pending else "", expression="neutral")
        if isinstance(mapped, Plan):
            return self.propose_plan(owner, mapped, voice, conversation)
        if intent.kind == "lab":
            return self.lab_action(owner, intent, voice, conversation)
        if intent.kind == "device_changes":
            text, tool = discovery.connection_changes(self.bench, intent.value)
            conversation.device = tool.get("role") if tool and tool["online"] else None
            conversation.tool_id = tool["id"] if tool else None
            conversation.channel = None
            return Reply(text, expression="thoughtful")
        refers_to_tool = (conversation.tool_id and not intent.value and
                          intent.kind in {"capabilities", "settings", "read_focused", "waveforms"})
        if intent.kind in {"device_read", "device_capabilities", "device_learning"} or refers_to_tool:
            target = intent.target or "it"
            tool_id = conversation.tool_id
            if target == "it" and not tool_id and conversation.device:
                selected = next((tool for tool in self.bench.inventory_records() if tool["online"] and
                                 tool.get("role") == conversation.device), None)
                tool_id = selected["id"] if selected else None
            tool, issue = discovery.match_tool(self.bench, target, tool_id)
            if issue:
                conversation.tool_id = conversation.device = conversation.channel = None
                return Reply(issue, expression="curious")
            conversation.tool_id = tool["id"]
            conversation.device = tool.get("role") if tool["online"] else None
            conversation.channel = None
            if not tool["online"] or intent.kind in {"capabilities", "device_capabilities", "device_learning"}:
                return Reply(discovery.learned_capabilities(self.bench, tool, intent.kind == "device_learning"),
                             expression="thoughtful" if tool["online"] else "concerned")
            if intent.kind == "waveforms":
                if tool.get("role") == "generator":
                    return Reply(discovery.capabilities(self.bench, "generator", waveforms_only=True), expression="thoughtful")
                return Reply(f"I haven't verified waveform generation for the {tool['model']}.", expression="thoughtful")
            quantity = "settings" if intent.kind == "settings" else intent.value
            return Reply(discovery.learned_read(self.bench, tool, quantity), expression="focused")
        if intent.kind == "focused_gen_offset" and conversation.device == "scope":
            # "Set the offset to 1 volt" while talking about the scope means the scope channel's offset.
            intent = Intent("scope_set", intent.value, conversation.channel, "offset")
        if intent.kind.startswith("focused_"):
            kind = intent.kind.removeprefix("focused_")
            # Hertz, peak to peak, waveform and load can only mean the generator.
            if conversation.device != "generator" and "generator" not in self.bench.resources:
                return Reply("Which instrument do you mean? For the waveform generator, name the generator and the setting.", expression="curious")
            channel = conversation.channel if conversation.device == "generator" else None
            conversation.device, conversation.channel, conversation.tool_id = "generator", channel, None
            intent = Intent(kind, intent.value, channel)
        if intent.kind in {"wiring", "wiring_set", "wiring_forget"}:
            return Reply(self.bench.wiring.handle(intent), expression="thoughtful")
        if intent.kind == "inventory":
            conversation.device = conversation.channel = conversation.tool_id = None
            return Reply(discovery.inventory(self.bench),
                         expression="concerned" if self.bench.connection_errors else "thoughtful")
        if intent.kind in {"capabilities", "waveforms", "settings", "read_focused"}:
            device = intent.value or conversation.device
            if not device:
                return Reply(f"Which instrument do you mean? {discovery.inventory(self.bench)}", expression="curious")
            if device != conversation.device:
                conversation.channel = None
            conversation.device = device
            conversation.tool_id = None
            if intent.kind == "waveforms" and device != "generator":
                return Reply(f"The {discovery.NAMES[device]} is not a waveform generator. " +
                             discovery.capabilities(self.bench, "generator", waveforms_only=True), expression="thoughtful")
            if intent.kind in {"capabilities", "waveforms"} or device not in self.bench.resources:
                fault = (device in self.bench.connection_errors or device in self.bench.remote_faults or
                         (device == "supply" and self.bench.fault))
                return Reply(discovery.capabilities(self.bench, device, intent.kind == "waveforms"),
                             expression="concerned" if fault else "thoughtful")
            if intent.kind == "settings":
                return Reply(discovery.settings(self.bench, device, conversation.channel), expression="focused")
            intent = Intent(discovery.READ_KIND[device], channel=conversation.channel)
        device = discovery.instrument_for(intent.kind)
        if device:
            conversation.device, conversation.channel = device, intent.channel
            conversation.tool_id = None
        if intent.kind == "clarify_voltage":
            return Reply(f"I heard {intent.value} volts. If you want to change the supply, say “set the supply to {intent.value} volts.”", expression="curious")
        if intent.kind == "clarify_target":
            return Reply("Which instrument and setting do you mean? Please name both in the command.", expression="curious")
        if intent.kind == "confirm":
            if not active_token or active_token != allowed_token:
                if voice and old_pending:
                    self.message("system", "Spoken approval arrived before the readback was ready. Review the settings on screen or wait for the readback to finish.")
                    return self.offer(owner, old_pending.intent, old_pending.snapshot, old_pending.prompt, voice)
                if self.last_confirmed and time.monotonic() - self.last_confirmed[0] < REPEAT_YES_SECONDS:
                    # A second yes while the first was still working (the orb takes a few seconds to load) hears how
                    # it went. "OK" after the result is only an acknowledgement.
                    if not re.search(r"\b(?:yes|yeah|yep|yup|confirm(?:ed)?|do it)\b", tidy(self.heard)):
                        return Reply("", expression="pleased")
                    done = "Already done, sir." if self.dry else "That's already done."
                    return Reply(f"{done} {self.last_confirmed[1]}".strip(), expression="pleased")
                return Reply("There is no active confirmation. Repeat the command to get a fresh readback.", expression="focused")
            reply = self.confirmed(old_pending)
            self.last_confirmed = (time.monotonic(), reply.text)
            return reply
        if intent.kind == "cancel":
            return Reply("Cancelled." if old_pending or not self.dry else "", expression="neutral")
        if intent.kind == "off":
            self.discard()
            return Reply(self.bench.off(), expression="pleased")
        if intent.kind == "gen_off":
            return Reply(self.bench.generator_off(intent.channel), expression="pleased")
        if (intent.kind == "voltage" and conversation.unresolved and not mapped
                and parse(conversation.unresolved).kind == "on"):
            # "Power supply on." → "Say the voltage too" → "Three volts." means 3 V with output on.
            intent = replace(intent, kind="voltage_on")
        if intent.kind in {"voltage", "voltage_on"} and isinstance(intent.value, Decimal):
            # "3.333 volts" becomes 3.33. The readback states the rounded value.
            intent = replace(intent, value=intent.value.quantize(Decimal("0.01"), ROUND_HALF_UP))
        if intent.kind in CONFIRM_WRITES:
            self.bench.live_warnings = []
            steps = repair(self.bench, (intent,))
            if len(steps) > 1:
                # The generator is on: offer off, change, back on as one plan.
                plan = Intent("plan", steps)
                return self.offer(owner, plan, None, plan_prompt(self.bench, plan), voice)
            snapshot = self.bench.proposal(intent)
            if intent.kind in GENERATOR_WRITES:
                prompt = self.bench.generator_prompt(intent, snapshot)
            elif intent.kind == "dmm_mode":
                prompt = f"Set the multimeter to {DMM_MODE_NAMES[intent.value]}. Confirm this change."
            else:
                volts, limit, output = snapshot
                if intent.kind == "current_limit":
                    prompt = f"Set the supply current limit to {intent.value * 1000:.0f} milliamps. Output is {'on' if output else 'off'}. Confirm this change."
                else:
                    target = intent.value if intent.value is not None else volts
                    if intent.kind in {"on", "voltage_on"} and not output:
                        milliamps = min(limit, self.bench.limit) * 1000
                        volts_text = format(Decimal(str(target)).quantize(Decimal("0.01")).normalize(), "f")
                        prompt = (f"{volts_text} volts, with a {milliamps:.0f} milliamp limit, output on. Confirm?"
                                  if self.dry else
                                  f"Set {target:.2f} volts and enable output with a {milliamps:.0f} milliamp limit. Confirm this change.")
                    else:
                        state = "on" if output else "off"
                        if output and limit > self.bench.limit:
                            state += f" with a {limit * 1000:.0f} milliamp current limit"
                        prompt = f"Set channel 1 to {target:.2f} volts. Output is {state}. Confirm this change."
            return self.offer(owner, intent, snapshot, prompt, voice)
        if intent.kind in SCOPE_WRITES:
            return Reply(self.bench.scope_setting(intent), expression="pleased")
        if intent.kind == "scope_orb_return" and getattr(self.bench, "orb_motion", None) is None:
            try:
                playing = self.bench.orb_playing()
            except BenchError:
                playing = False
            if not playing:
                intent = Intent("scope_orb")        # "get back on the scope" after it was stopped: offer to load it
        if intent.kind == "scope_orb" and self.bench.orb_revealed:
            intent = Intent("scope_orb_return")     # the orb is loaded and only stepped back: no yes needed
        if intent.kind in CONTROLS:
            if needs_confirmation(intent):
                for role in roles_of(intent):
                    self.bench.require(role)
                if intent.kind == "wavegen":
                    prompt, unchanged = self.bench.wavegen_proposal(intent, short=self.dry)
                    if prompt is None:
                        fields = dict(intent.value or ())
                        if self.dry and set(fields) == {"frequency"}:
                            unchanged = f"Already at {spoken_reading(fields['frequency'], 'hertz')}, sir."
                        return Reply(unchanged, expression="focused")
                else:
                    prompt = (self.bench.response_proposal(intent) if intent.kind == "freq_response"
                              else self.bench.orb_proposal(intent) if intent.kind == "scope_orb"
                              else confirmation_prompt(intent))
                return self.offer(owner, intent, None, prompt, voice)
            if intent.kind == "scope_reveal":
                text = self.bench.control(intent)
                last = getattr(self.bench, "wavegen_last", None)
                hz = last["frequency"] if last and last.get("output") else None
                line = self.banter.reveal(self.recent(), hz) if self.dry and self.bench.probe_view else None
                return Reply(line.text, expression=line.expression) if line else Reply(text, expression="focused")
            return Reply(self.bench.control(intent), expression="pleased")
        if intent.kind in {"scope_capture", "gen_capture", "snapshot"}:
            return self.answer(self.bench.capture(intent.kind), intent.kind)
        if intent.kind == "hello":
            if self.dry:
                greeting = "Good to see you."
                return Reply(f"{greeting} The bench and I are on speaking terms.", expression="warm", aside_at=len(greeting) + 1)
            return Reply("Bench Partner is ready.", expression="warm")
        if intent.kind == "joke":
            joke = JOKES[self.next_joke]
            self.next_joke = (self.next_joke + 1) % len(JOKES)
            return Reply(joke, expression="wry")
        if intent.kind == "repeat":
            if old_pending:
                return self.offer(owner, old_pending.intent, old_pending.snapshot, old_pending.prompt, voice)
            return conversation.last_reply or Reply("Give me a bench command and I can repeat the result.", expression="curious")
        if intent.kind == "report":
            return Reply("I can save the readings for your lab report. Say save a bench snapshot.", expression="thoughtful")
        if intent.kind == "latency":
            return Reply("I listen for a pause before running a command. Power changes also get a readback before I can act.", expression="thoughtful")
        if intent.kind == "help":
            if voice and old_pending and not old_pending.retried:
                # Bench noise transcribed as words shouldn't throw away a change waiting for its yes. Read it again, once.
                reply = self.offer(owner, old_pending.intent, old_pending.snapshot, old_pending.prompt, voice)
                self.pending.retried = True
                return Reply(f"{UNHEARD} {reply.text}", reply.token)
            return Reply(HELP, expression="curious")
        return self.answer(self.bench.read(intent), intent.kind)

    def confirmed(self, pending):
        """Carry out the change the person just said yes to."""
        self.bench.journal.add("bridge", "ACTION", f"Confirmed: {pending.prompt}")
        if pending.intent.kind in SCOPE_WRITES:
            result = self.bench.scope_setting(pending.intent)
        elif pending.intent.kind in CONTROLS:
            result = self.bench.control(pending.intent)
            fields = dict(pending.intent.value or ()) if pending.intent.kind == "wavegen" else {}
            if self.dry and set(fields) == {"frequency"} and result.startswith("The wavegen is at"):
                result = f"{spoken_reading(self.bench.wavegen_last['frequency'], 'hertz')}, sir."
        elif pending.intent.kind == "plan":
            result, failed = self.run_plan(pending.intent.value)
            return Reply(result, expression="concerned" if failed else "pleased")
        else:
            result = self.bench.apply(pending.intent, pending.snapshot)
            result = " ".join([result, *watch(self.bench, roles_of(pending.intent))])
        return self.answer(result, pending.intent.kind, expression="pleased")

    def respond_on_screen(self, owner, token, approved):
        pending = self.pending_for(owner)
        if pending is None or pending.token != token:
            return None
        if approved:
            # The operator has the exact readback in front of them. The click
            # is explicit approval for the displayed proposal on this socket.
            self.arm(owner, token)
        return self.handle(owner, "Yes" if approved else "Cancel", token)

    def propose_plan(self, owner, plan, voice, conversation):
        """Several steps from one request. Changes to the supply, generator or meter share one readback and one yes."""
        intent = build_plan(self.bench, plan, conversation.device)
        steps = intent.value
        last = next((role for step in reversed(steps) for role in sorted(roles_of(step))), None)
        if last:
            conversation.device, conversation.channel, conversation.tool_id = last, None, None
        if not any(needs_yes(step) for step in steps):
            text, failed = self.run_plan(steps)
            return Reply(text, expression="concerned" if failed else "pleased")
        return self.offer(owner, intent, None, plan_prompt(self.bench, intent), voice)

    def run_plan(self, steps):
        """Run steps in order. Each one is checked and read back by its own driver; the first failure stops the rest."""
        results, failed = {}, False
        for index, step in enumerate(steps):
            key = result_key(step, index)
            try:
                result = self.run_step(step)
            except (BenchError, OSError) as exc:
                message = str(exc) if isinstance(exc, BenchError) else "The command journal is unavailable. Check the bridge."
                if is_read(step) and isinstance(exc, BenchError):
                    results[index] = message
                    continue
                left = len(steps) - index - 1
                tail = f" The last {left} steps did not run." if left > 1 else " The last step did not run." if left else ""
                results[index] = f"I couldn't {describe_step(step)}. {message}{tail}"
                failed, steps = True, steps[:index]
                break
            results.pop(key, None)  # the latest readback for an output replaces the earlier ones
            results[key] = result
        done = list(results.values())
        changed = [step for step in steps if needs_yes(step)]
        if changed:
            # A plan that also set up the scope was fitting the trace; don't second-guess it with a stale capture.
            fitted = any(step.kind in CONTROLS | SCOPE_WRITES and "scope" in roles_of(step) for step in steps)
            done += watch(self.bench, set().union(*(roles_of(step) for step in changed)), scope=not fitted)
        return " ".join(done), failed

    def run_step(self, step):
        kind = step.kind
        if kind in CONFIRM_WRITES:
            if kind in {"voltage", "voltage_on"}:
                step = replace(step, value=step.value.quantize(Decimal("0.01"), ROUND_HALF_UP))
            self.bench.live_warnings = []
            return self.bench.apply(step, self.bench.proposal(step))
        if kind in SCOPE_WRITES:
            return self.bench.scope_setting(step)
        if kind in CONTROLS:
            return self.bench.control(step)
        if kind == "off":
            return self.bench.off()
        if kind == "gen_off":
            return self.bench.generator_off(step.channel)
        if kind in {"scope_capture", "gen_capture", "snapshot"}:
            return self.bench.capture(kind)
        if kind == "settings":
            return discovery.settings(self.bench, step.value, step.channel)
        return self.bench.read(step)

    # Lab sessions ---------------------------------------------------------------------------------------------
    def lab_action(self, owner, intent, voice, conversation):
        lab, action = self.lab, intent.value
        if action == "start":
            text = lab.start()
            self.lab_wiring()
            return Reply(text, expression="warm")
        if action in {"next", "back", "goto"}:
            text = lab.next() if action == "next" else lab.back() if action == "back" else lab.goto(intent.channel - 1)
            self.lab_wiring()
            return Reply(text, expression="focused")
        if action == "current":
            return Reply(lab.step_text() if lab.active else lab.not_running(), expression="focused")
        if action == "wiring":
            return Reply(lab.wiring_text(), expression="thoughtful")
        if action == "expect":
            return Reply(lab.expect_text() if lab.active else lab.not_running(), expression="thoughtful")
        if action == "record":
            return Reply(lab.record(intent.target), expression="pleased")
        if action == "note":
            return Reply(lab.note(intent.target or ""), expression="neutral")
        if action == "debug":
            findings = troubleshoot.checks(self.bench, lab)
            lab.start_debug(intent.target, findings)
            return Reply(troubleshoot.spoken(findings), expression="thoughtful")
        if action == "fixes":
            fixes = (lab.debug or {}).get("fixes") or []
            if not fixes:
                return Reply("There are no fixes to apply. Say debug the bench first.", expression="curious")
            plan = build_plan(self.bench, Plan(tuple(fixes)), conversation.device)
            return self.offer(owner, plan, None, plan_prompt(self.bench, plan), voice)
        if action == "finish":
            return Reply(lab.finish(), expression="pleased")
        if not lab.active:
            return Reply(lab.not_running(), expression="curious")
        step = lab.step()
        if action == "setup":
            if not step["bench"]:
                return Reply(f"Step {lab.index + 1} has no instrument settings for me. Follow the steps on screen.", expression="focused")
            lab.log("setup", "Set up: " + "; ".join(step["bench"]))
            return self.propose_plan(owner, Plan(tuple(step["bench"])), voice, conversation)
        if action == "measure":
            return Reply(self.lab_measure(step), expression="focused")
        return Reply(HELP, expression="curious")

    def lab_measure(self, step):
        """Take every measurement this step lists that the bench can make, and record each one."""
        lab = self.lab
        rows = [row for row in step["measure"] if row["command"]]
        if not rows:
            return "This step has no measurements I can take. Type the values in the Lab tab."
        spoken = []
        for row in rows:
            try:
                text = self.run_step(parse(row["command"]))
            except BenchError as exc:
                spoken.append(f"I couldn't measure {row['name']}: {exc}")
                lab.log("reading", f"{row['name']}: {exc}")
                continue
            value = reading_value(text)
            reading = {"display": value[0] if value else text[:80], "value": num_text(value[1]) if value else None,
                       "unit": value[2] if value else None, "text": text}
            entry = lab.fill(row["name"], reading, source="bench")
            line = f"{row['name']} is {entry['display']}"
            if "error_pct" in entry:
                line += f", {abs(entry['error_pct']):.1f} percent {'above' if entry['error_pct'] > 0 else 'below'} the expected {row['expected']}"
            spoken.append(line)
            lab.last_reading = {**reading, "said": row["command"]}
        lab.save()
        return ". ".join(spoken) + "."

    def lab_wiring(self):
        """Tell the wiring memory what each scope input sees in this step, so fits and sweeps use the right channel."""
        if not self.lab.active:
            return
        for place, source in self.lab.wiring_memory().items():
            if self.bench.wiring.inputs.get(place) != source:
                self.bench.wiring.connect(source, place)

    def after_lab(self, text, intent, reply):
        """Keep the session record: every reading and change during a lab, plus its screenshots and sweeps."""
        lab = self.lab
        if not lab.active or intent is None or intent.kind == "lab":
            return
        try:
            lab.observe(text, intent, reply.text, is_read(intent) and intent.kind not in {"settings", "capabilities", "inventory"})
            newest = self.bench.captures.recent[0]["name"] if self.bench.captures.recent else None
            if newest and newest != self.seen_capture:
                lab.log("capture", f"Saved {newest}", file=newest)
            self.seen_capture = newest
            rows = self.bench.last_response
            if rows is not None and rows is not self.seen_response:
                lab.session.setdefault("responses", []).append(
                    {"step": lab.index + 1, "rows": [[None if v is None else str(v) for v in row] for row in rows]})
            self.seen_response = rows
            lab.save()
        except OSError:
            pass

    def offer(self, owner, intent, snapshot, prompt, voice):
        token = uuid4().hex
        generation = {role: self.bench.device_generation(role) for role in roles_of(intent)}
        self.pending = Pending(token, owner, intent, snapshot, prompt, generation)
        if not voice:
            self.arm(owner, token)
        return Reply(prompt, token)

    def answer(self, text, kind, expression="focused"):
        aside = ASIDES.get(kind) if self.dry else None
        if aside and aside not in self.used_asides:
            self.used_asides.add(aside)
            return Reply(f"{text} {aside}", expression="wry", aside_at=len(text) + 1)
        return Reply(text, expression=expression)
