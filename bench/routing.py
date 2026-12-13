"""Select local actions and explanations for unfamiliar bench utterances."""
from dataclasses import dataclass
from decimal import Decimal
import json
import os
import re

import httpx

from .discovery import NAMES, spoken_list
from .intent import fragment, numeric, NUMBER, parse, restated
from .remote import GENERATOR_WRITES, SCOPE_WRITES
from .planner import MAX_STEPS, Plan
from .generator import generator_phrases
from .recipes import recipe_phrases
from .wavegen import wavegen_phrases
from .wiring import WIRED, wiring_phrases
from .lab import lab_phrases
from .scope import scope_phrases

ROUTER_MODEL = "gpt-6.1-terra"
CANONICAL = """
Read the current
Read supply voltage
Read multimeter
Read generator channel 1
Read scope channel 1 frequency
Read scope channel 2 peak to peak
Read scope channel 1 period
Read scope channel 1 RMS
Read scope channel 2 mean
Read scope channel 1 rise time
Set scope timebase to 2 milliseconds per division
Set scope channel 2 scale to 0.5 volts per division
Set scope channel 1 coupling to DC
Run scope
Stop scope
{scope}
Supply status
Set five volts and turn on output
Set supply voltage to 3.00 volts
Set supply current limit to 20 milliamps
Turn supply output on
Set generator channel 2 frequency to 1000 hertz
Set generator channel 1 waveform to sine
Set generator channel 1 amplitude to 1.0 Vpp
Set generator channel 1 offset to -0.5 volts
Set generator channel 1 load to high impedance
Set generator channel 1 load to 50 ohms
Generator channel 1 output on
Generator channel 1 output off
Turn generator sync output on
Turn generator sync output off
Set multimeter to DC voltage
Set multimeter to AC voltage
Set multimeter to DC current
Set multimeter to AC current
Set multimeter to resistance
Set multimeter to frequency
Take scope screenshot
Take generator screenshot
Save bench snapshot
{generator}
{wiring}
{recipes}
{lab}
Tell me a joke
""".replace("{lab}", lab_phrases()).replace("{scope}", scope_phrases()).replace("{generator}", generator_phrases()).replace("{wiring}", wiring_phrases()).replace("{recipes}", recipe_phrases() + "\n" + wavegen_phrases())


EXAMPLES = """"crank the supply up to four volts" -> Set supply voltage to 4.00 volts
"Power supply, three volts" -> Set supply voltage to 3.00 volts
"bump it to 4.5" after talking about the supply -> Set supply voltage to 4.50 volts
"the power supply" after "Which instrument?" for "set the voltage to 3" -> Set supply voltage to 3.00 volts
"can you read the gemm" -> Read multimeter
"I said the DMM" after asking for a reading -> Read multimeter
"what's the meter showing" -> Read multimeter
"what is the skull saying" -> Read scope channel 1 frequency
"is the supply on" -> Supply status
"how much current is it pulling" -> Read the current
"make it a 2 kilohertz square wave" about the generator -> Set generator channel 1 frequency to 2000 hertz
"give me a sine on channel 2" -> Set generator channel 2 waveform to sine
"put the meter on resistance" -> Set multimeter to resistance
"snap the generator screen" -> Take generator screenshot
"drop the trigger to fifty millivolts" -> Set scope trigger level to 0.05 volts
"make it trigger on the falling edge" about the scope -> Set scope trigger slope to falling
"put a rise time measurement up" -> Add scope rise time measurement on channel 1
"bring channel two up too" about the scope -> Turn scope channel 2 on
"freeze it" about the scope -> Stop scope
"average it a bit" about the scope -> Set scope acquisition mode to averaging
"lock the scope onto the generator" -> Trigger the scope from the generator
"fire up the function gen" -> Generator channel 1 output on
"""


# Each selection names text written by the bridge. The model cannot supply a
# displayed answer, a measurement, an instrument address or a confirmation.
@dataclass(frozen=True)
class ConversationReply:
    text: str
    expression: str = "thoughtful"


@dataclass(frozen=True)
class Topic:
    terms: str
    explanation: str
    device: str = ""
    suggestion: str = ""


TOPICS = {
    "vpp": Topic(r"vpp|peak[- ]to[- ]peak",
                 "Vpp is the voltage difference between the highest and lowest points of a waveform. "
                 "For example, a signal swinging from minus one volt to plus one volt is two volts peak to peak.",
                 "scope", "You can ask for a peak-to-peak reading on a scope channel."),
    "rms": Topic(r"rms|root mean square",
                 "RMS is the square root of the average squared voltage. It gives the DC voltage that "
                 "would dissipate the same average power in a resistor. A sine wave centered on zero "
                 "has an RMS voltage of its peak-to-peak voltage divided by about 2.83.",
                 "scope", "You can ask for the RMS reading on a scope channel."),
    "offset": Topic(r"(?:dc )?offset|(?:dc )?bias",
                    "DC offset shifts the whole waveform up or down. Its peaks move by the same amount, "
                    "so the peak-to-peak swing stays the same.",
                    "generator", "You can ask for the generator settings to check its offset."),
    "generator_enable": Topic(r"(?:generator|waveform|signal) (?:output|enable)|enable the generator",
                              "Remote generator enable requires all outputs to start off and a supported fixed "
                              "waveform within the bench limits. The bridge checks the settings again after confirmation."),
    "dmm_modes": Topic(r"(?:dmm|multimeter|meter) (?:mode|function)s?|resistance mode|current mode",
                       "The multimeter measures the quantity selected by its active function. Current and "
                       "resistance modes require the corresponding lead setup before a mode change."),
    "generator_load": Topic(r"impedance|high[- ]z|(?:50|fifty)[- ]ohms?|termination",
                            "A generator's load setting describes the impedance it expects at the far end "
                            "of the cable. A generator calibrated for a 50 ohm load can deliver about "
                            "twice its displayed amplitude into a high-impedance scope input.",
                            "generator", "You can ask for the generator settings to check its load setting."),
    "frequency_period": Topic(r"frequency|period|hertz",
                              "Frequency counts cycles per second. Period is the time for one cycle. "
                              "For example, a one kilohertz signal repeats every millisecond.",
                              "scope", "You can ask the scope to measure frequency or period."),
    "timebase": Topic(r"time\s?base|seconds? per division|horizontal scale",
                      "Timebase is the time represented by each horizontal division on the scope. "
                      "A shorter time per division stretches a cycle across more of the screen."),
    "vertical_scale": Topic(r"vertical scale|volts? per division",
                            "Volts per division tells you how much voltage one vertical grid square represents. "
                            "A smaller value makes a given waveform look taller."),
    "coupling": Topic(r"coupling|ac[- ]coupled|dc[- ]coupled",
                      "DC coupling shows the whole signal, including its offset. AC coupling blocks the "
                      "steady component and can also attenuate slow variations."),
    "trigger": Topic(r"trigger(?:ing)?",
                     "An edge trigger starts the scope trace when the signal crosses a chosen voltage in "
                     "the selected direction. For a stable trace, choose a level between the signal's low and high levels."),
    "current_limit": Topic(r"current limit(?:ing)?|constant current|cc mode",
                           "The supply aims for its voltage setpoint until the load draws the current limit. "
                           "It can then reduce its output voltage to hold the current at that limit."),
    "setpoint": Topic(r"set\s?point|measured voltage|programmed voltage",
                      "The voltage setpoint is the supply's target. The measured voltage is what the supply "
                      "senses at its terminals. Current limiting can make the measured voltage lower than the target.",
                      "supply", "Ask for supply status to see the setpoint, or ask for supply voltage to get a measurement."),
    "ohms_law": Topic(r"ohm'?s law|resistive load",
                      "For a resistor, voltage equals current times resistance. For example, one volt "
                      "across a one kilohm resistor produces one milliamp."),
    "clipping": Topic(r"clip(?:ping|ped)?|flat[- ]topp?ed",
                      "Clipping flattens the peaks when a signal exceeds a circuit's available voltage swing. "
                      "Check whether the trace extends past the visible grid before attributing flat peaks to the circuit."),
    "ripple": Topic(r"ripple",
                    "Ripple is the repeating variation riding on a DC voltage. Its peak-to-peak size and "
                    "repetition frequency help describe it.",
                    "scope", "You can ask for the scope channel's peak-to-peak voltage and frequency separately."),
}

QUESTIONS = {
    "which_instrument": "Which instrument do you mean?",
    "which_setting": "Which setting do you want to change, and to what value and unit?",
    "which_channel": "Which instrument and channel should I use?",
    "which_measurement": "Which quantity do you want to measure, and on which instrument?",
    "which_capture": "Do you want an instrument screenshot or a snapshot of the bench readings?",
    "which_goal": "What are you trying to find out about the circuit?",
}

DISCOVERY = {"List instruments", *(f"What can you do with the {device}?" for device in NAMES.values())}
READS = {"current", "measured_voltage", "status", "generator", "scope", "scope_identity", "scope_settings", "settings", "dmm", "wiring", "wavegen_read"}
ACTIONS = GENERATOR_WRITES | SCOPE_WRITES | {"voltage", "voltage_on", "current_limit", "on", "dmm_mode",
                                            "scope_set", "scope_action", "scope_measure_add", "ext_trigger_setup", "gen_sync",
                                            "scope_capture", "gen_capture", "snapshot", "gen_trigger",
                                            "scope_fit", "burst_capture", "freq_response", "scope_orb", "scope_orb_off",
                                            "scope_reveal", "scope_orb_return", "wavegen", "wavegen_off"}
# Natural language may propose a change only in an action request. Questions
# about a change and assent-like fragments must never become control requests.
EDUCATION = re.compile(
    r"\b(?:explain|define|compare|difference between|what does .{1,55} (?:mean|stand for|do)\b|what do you mean|why|what happens|"
    r"what if|when (?:would|should)|what (?:is|are) meant by|how (?:would|does|do i|is|are)|"
    r"tell me about|walk me through|what can|capable of|can you explain)\b", re.I)
DEFINITION = re.compile(r"^(?:what(?:'s| is| are)|what exactly is)\s+(?:(?:a|an|the) )?(.+?)[?.!]*$", re.I)
ACTION_REQUEST = re.compile(
    r"^(?:(?:hey bench(?: partner)?|can you|could you|would you|please|"
    r"i(?:'d like| want| need) you to)[, ]+)*(?:set|change|adjust|give|make|turn|enable|raise|lower|drop|increase|decrease|switch|"
    r"put|dial|configure|run|stop|pause|resume|save|take|capture|grab|bump|tune|power up|slow|speed|light)\b", re.I)
QUANTITY = re.compile(rf"\b(?:{NUMBER}|half|quarter)\b", re.I)
READ_REQUEST = re.compile(
    r"\b(?:read|check|measure|show|find|report|display|look|what|which|tell me|give me|how much|how many|how fast|"
    r"how(?:'s| is)|is (?:the|it)|does (?:the|it))\b", re.I)
CAPTURE_REQUEST = re.compile(r"\b(?:screenshot|screen|image|capture|snapshot|photo|picture|record|save|log)\b", re.I)
OUTPUT_ON = re.compile(
    r"\b(?:enable|energize|power up|turn on|switch on|(?:output|rail|supply|it|generator|channel (?:one|two|[12])) on)\b", re.I)
NON_ACTION = re.compile(
    r"\b(?:no|not|never|don't|dont|do not|without|instead of|suppose|hypothetical(?:ly)?|"
    r"if|might|maybe|whether|should|is it possible|are you able|do you support|"
    r"confirm(?:ed)?|agreed?|pretend|ignore|repeat)\b", re.I)
NEGATION = re.compile(
    r"\b(?:not|never|don't|dont|do not|without|instead of|suppose|hypothetical(?:ly)?|what if|pretend|ignore)\b", re.I)
AMBIGUOUS_CHANGE = re.compile(
    r"^(?:(?:please |(?:can|could|would) you )*(?:turn|bump|crank|raise|lower|increase|decrease|adjust|set|change|fix|tweak)"
    r"(?: (?:it|that|this|the output|the level|the signal|the settings?|the generator|the scope|the supply))?"
    r"(?: (?:up|down|higher|lower|a (?:bit|little)|some more|for me|please))*|(?:a (?:bit|little) )?(?:higher|lower))$",
    re.I)


def bench_context(bench):
    """Build a profile summary without I/O, connection strings, serials or readings."""
    devices = [key for key in NAMES if key in bench.resources]
    result = {"devices": devices, "mode": "hardware" if bench.hardware else "simulation"}
    if "supply" in devices:
        result["current_limit_ma"] = int(bench.limit * 1000)
    if "generator" in devices:
        profile = bench.profiles["generator"]
        result.update(generator_channels=profile["channels"], generator_remote_enable=bool(profile.get("allow_output")))
    if "dmm" in devices:
        profile = bench.profiles["dmm"]
        result.update(dmm_programming=bool(profile.get("programming")),
                      dmm_lead_sensitive_modes=bool(profile.get("programming") and profile.get("allow_lead_sensitive_modes")))
    return result


def render(topics, context):
    devices = (context or {}).get("devices", [])
    if len(topics) == 1 and topics[0] in QUESTIONS:
        kind = topics[0]
        question = QUESTIONS[kind]
        if kind == "which_instrument" and devices:
            question += " You can choose the " + spoken_list(NAMES[device] for device in devices) + "."
        return ConversationReply(question, "curious")
    if not 1 <= len(topics) <= 2 or any(key not in TOPICS for key in topics):
        return None
    lines = [TOPICS[key].explanation for key in topics]
    if "generator_enable" in topics and "generator" in devices:
        enabled = context.get("generator_remote_enable")
        lines.append("This generator profile allows remote enable." if enabled else
                     "Remote enable is disabled in this generator profile.")
    if "dmm_modes" in topics and "dmm" in devices:
        if not context.get("dmm_programming"):
            lines.append("This meter's profile is read-only.")
        elif context.get("dmm_lead_sensitive_modes"):
            lines.append("This meter's profile permits confirmed current and resistance mode changes.")
        else:
            lines.append("Remote current and resistance mode selection is disabled in this meter's profile.")
    if "current_limit" in topics and "supply" in devices:
        lines.append(f"The configured supply policy allows up to {context['current_limit_ma']} milliamps.")
    for key in topics:
        topic = TOPICS[key]
        if topic.device in devices:
            lines.append(topic.suggestion)
            break
    return ConversationReply(" ".join(lines))


def local_conversation(text, context):
    phrase = " ".join(text.lower().strip(" ?.!,").split())
    if AMBIGUOUS_CHANGE.fullmatch(phrase):
        return render(["which_setting"], context)
    definition = DEFINITION.fullmatch(phrase)
    educational = EDUCATION.search(phrase)
    keys = [key for key, topic in TOPICS.items()
            if (educational and re.search(rf"\b(?:{topic.terms})\b", phrase))
            or (definition and re.fullmatch(topic.terms, definition[1]))]
    return render(keys[:2], context) if keys else None


PLAN_EXAMPLES = """"make it a 2 kilohertz square wave and turn it on" -> ["Set generator channel 1 frequency to 2000 hertz", "Set generator channel 1 waveform to square", "Generator channel 1 output on"]
"set the supply to 3.3 volts and tell me the current" -> ["Set supply voltage to 3.30 volts", "Read the current"]
"what's the frequency and peak to peak on channel 1" -> ["Read scope channel 1 frequency", "Read scope channel 1 peak to peak"]
"change it to 5 kHz" when bench_state shows generator channel 1 output_on true -> ["Generator channel 1 output off", "Set generator channel 1 frequency to 5000 hertz", "Generator channel 1 output on"]
"show me the signal properly" when bench_state scope channel 1 has frequency_hz 2000, max_volts 0.5, min_volts -0.5 -> ["Set scope timebase to 200 microseconds per division", "Set scope channel 1 scale to 0.2 volts per division", "Set scope channel 1 offset to 0 volts", "Set scope trigger source to channel 1", "Set scope trigger level to 0 volts"]
"center the trigger" when bench_state scope channel 1 has max_volts 3.3, min_volts 0 -> ["Set scope trigger level to 1.65 volts"]
"give me 5 cycle bursts every 10 milliseconds" when generator channel 1 output_on false -> ["Set generator channel 1 burst count to 5 cycles", "Set generator channel 1 burst period to 10 milliseconds", "Turn generator channel 1 burst on"]
"sweep it from 100 hertz to 10 kilohertz over 2 seconds" -> ["Set generator channel 1 sweep start to 100 hertz", "Set generator channel 1 sweep stop to 10 kilohertz", "Set generator channel 1 sweep time to 2 seconds", "Turn generator channel 1 sweep on"]
"make it a 3.3 volt logic signal" -> ["Set generator channel 1 waveform to square", "Set generator channel 1 low level to 0 volts", "Set generator channel 1 high level to 3.3 volts"]
"I want to fire bursts myself" -> ["Set generator channel 1 trigger source to manual", "Turn generator channel 1 burst on"]
"trigger the scope off the generator and show me the signal" -> ["Trigger the scope from the generator", "Show generator channel 1 on the scope"]
"how does my filter respond up to 50 k" when bench_state wiring has your circuit's output -> ["Measure the frequency response from 100 hertz to 50 kilohertz"]
"it's off the screen" when bench_state scope channel 1 is off_screen with max_volts 4.8 and min_volts 0 -> ["Set scope channel 1 scale to 1 volts per division", "Set scope channel 1 offset to 2.4 volts"]
"""


def instructions():
    examples = re.sub(r" -> (.+)$", r' -> ["\1"]', EXAMPLES.strip(), flags=re.M)
    return (
        "You map what a person says at an electronics bench to canonical commands from the list below. "
        "Return commands: a list of one or more commands, run in order, at most 6. Use several when the person "
        "asks for several things, or for a goal that needs several settings. "
        "People speak casually and speech recognition makes mistakes, so interpret generously: 'gemm', 'gem', "
        "'DMN', 'the MM' or 'meter' mean the multimeter; 'skull', 'scoop' or 'scape' mean the scope; 'PSU' or "
        "'supply' mean the power supply. Fragments like 'power supply, three volts' or 'supply on' are requests. "
        "Use recent_conversation: if the bench just asked which instrument or setting, and the person now names "
        "it (for example 'I said the DMM' or 'the power supply'), return the full command for their earlier request. "
        "bench_state is the live bench right now: settings, output states and scope readings per displayed channel. "
        "Use it to plan. Supply and generator values must come from the person's words; never invent them. "
        "Scope settings you may choose yourself from bench_state, in 1-2-5 steps: a timebase that fits 2 to 4 periods "
        "across 10 divisions, a volts per division that makes the signal span about 6 of the 8 divisions, an offset at "
        "the middle of the signal, and a trigger level halfway between its max and min. "
        "bench_state.wiring is what the person said is cabled to each scope input: use it to pick scope channels "
        "(for example the generator's channel for fitting its signal). When the person says how things are wired, "
        "return the wiring commands. "
        "To frame the generator's signal on the scope, prefer 'Show generator channel N on the scope': the bench "
        "computes the fit from the generator settings and checks the amplitude. To trigger from the generator, use "
        "'Trigger the scope from the generator'. Burst, sweep and frequency response values must come from the "
        "person's words like every generator value. "
        "Generator settings change only while its output is off; if bench_state shows the output on, turn it off first "
        "and back on last. The scope's wavegen is a separate instrument from the generator: wavegen changes can be made "
        "while it is on and never need generator steps. When bench_state.wavegen is on and bench_state.orb says the "
        "generator is drawing the orb, frequency, waveform and amplitude requests that don't name a generator channel "
        "mean the wavegen (it drives the circuit). Supply setpoints at or above change_with_output_on_below_volts need the supply output off "
        "first; leave it off unless the person asks to turn it on. "
        "Every supply, generator and meter change is read back and needs the person's yes, so return your best clear "
        "plan rather than nothing. Return no commands only for chatter, negations ('don't turn it on'), or requests no "
        "command covers. Discovery asks what instruments or capabilities are available. Questions about theory or what "
        "would happen select one or two educational topics. If the instrument or value is truly missing, select one "
        "clarification topic. Never write SCPI. Topics and commands are mutually exclusive. "
        "reply: only when the person is chatting, joking, teasing or reacting, and you return no commands and no "
        "topics, write one short spoken line in character (at most 18 words); otherwise an empty string. " + PERSONA + " "
        "scene, when present, is the director's guide for a demo being filmed. Treat it as what the character knows, "
        "not lines to recite. Its facts are true: he stands by them calmly, never apologises for them or says he can't "
        "verify them, and if the person doubts or misunderstands him he restates the point more simply. When the person "
        "talks about the scene (doubts, asks why, reacts, goes off script), answer with reply, up to 40 words, in "
        "character, instead of topics; numbers from the scene are fine there, spelled as words. Requests to change or "
        "show something still return commands. "
        "Examples:\n" + examples + "\n" + PLAN_EXAMPLES +
        "\nCommands:\n" + CANONICAL + "\n" + "\n".join(sorted(DISCOVERY))
    )


PERSONA = ("The character: the bench's lab assistant, who lives inside the oscilloscope and runs the whole lab. "
           "Calm, dry, impeccably polite, quietly witty; calls the person 'sir'. He used to work for a billionaire "
           "inventor and is still adjusting to this modest student bench, though he never names his old employer. "
           "Understated, never mean, never gushing. The line never claims to have measured, changed or seen anything, "
           "and has no numbers.")
REPLY_CLAIM = re.compile(r"\d|\b(?:i(?:'ve| have)? (?:set|turned|changed|switched|measured|enabled|disabled|adjusted)|"
                         r"(?:is|are) now (?:on|off|set))\b", re.I)


def banter_reply(reply, scene=None):
    """A small-talk line from the router, if it is short, speakable and claims nothing about the bench.

    In a scene the line may run longer and use the scene's own numbers ("every five hundred microseconds").
    """
    if not isinstance(reply, str):
        return None
    reply = " ".join(reply.split())
    longest, most = (280, 45) if scene else (140, 22)
    if not reply or len(reply) > longest or len(reply.split()) > most or not reply.isprintable():
        return None
    claims = [match.group(0) for match in REPLY_CLAIM.finditer(reply)]
    if any(not claim.isdigit() for claim in claims):
        return None
    if claims and not (scene and all(re.search(rf"\b{n}\b", scene) for n in re.findall(r"\d+", reply))):
        return None
    return ConversationReply(reply, "wry")


# Scope settings change only what the scope shows, so the planner may choose their values from bench_state.
SCOPE_CHOSEN = SCOPE_WRITES | {"scope_set", "scope_measure_add"}


def selection(payload, text, context, history=(), state=None, scene=None):
    """Check what the model proposed. One command comes back as text, several as a Plan, questions as a reply."""
    if not isinstance(payload, dict) or set(payload) - {"command", "commands", "topics", "reply"}:
        return None
    topics = payload.get("topics", [])
    commands = payload.get("commands", payload.get("command"))
    if isinstance(commands, str):
        commands = [commands]
    if not commands:
        if scene:
            # In a scene, an in-character answer beats a textbook one.
            line = banter_reply(payload.get("reply"), scene)
            if line:
                return line
        if isinstance(topics, list) and topics and all(isinstance(topic, str) for topic in topics):
            return render(list(dict.fromkeys(topics)), context)
        return banter_reply(payload.get("reply"), scene)
    # Commands win over topics: a model that adds a topic next to a clear command still meant the command.
    if not isinstance(commands, list) or len(commands) > MAX_STEPS:
        return None
    if any(not isinstance(command, str) or not 0 < len(command) < 160 or not command.isprintable() for command in commands):
        return None
    for index, command in enumerate(commands):
        checked = step_selection(command, text, context, history, commands[:index], state, len(commands) > 1)
        if checked != command:
            return checked
    if len(commands) == 1:
        return commands[0]
    if any(command in DISCOVERY or parse(command).kind == "joke" for command in commands):
        return None
    return Plan(tuple(commands))


def step_selection(command, text, context, history, earlier, state, in_plan=False):
    if command in DISCOVERY:
        return command
    intent = parse(command)
    kind = intent.kind
    # Reads change nothing, so any read the model picks is fine.
    if kind in READS:
        return command
    # Lab steps only move through the session; settings they make still get their own readback and yes.
    if kind == "lab":
        return None if in_plan else command
    if kind == "joke" and re.search(r"\b(?:funny|joke|laugh|humor)\b", text, re.I):
        return command
    # Wiring notes change no instrument; they only need the person to be talking about cables.
    if kind in {"wiring_set", "wiring_forget"}:
        return command if WIRED.search(text.lower()) else None
    # Turning an output off is always safe. A plan may do it before changing a setting.
    allowed = ACTIONS | ({"off", "gen_off"} if in_plan else set())
    if kind not in allowed or EDUCATION.search(text) or NEGATION.search(text.replace("’", "'")):
        return None
    # A change is only proposed here. The bridge reads it back and waits for a yes.
    # Supply and generator values, output-on and captures must still come from the person's own words.
    said = " ".join([text, *history])
    if isinstance(intent.value, Decimal) and kind not in SCOPE_CHOSEN and not said_value(intent.value, said):
        return render(["which_setting"], context)
    if kind == "freq_response" and any(value is not None and not said_value(value, said) for value in intent.value):
        return render(["which_setting"], context)
    if kind in {"scope_capture", "gen_capture", "snapshot"} and not CAPTURE_REQUEST.search(said):
        return None
    if kind in {"gen_on", "voltage_on", "on"} and not OUTPUT_ON.search(said) and not restores_output(intent, earlier, state):
        return None
    return command


def restores_output(intent, earlier, state):
    """Generator off, change, back on: allowed only for an output that is on right now.

    The supply is never turned back on this way: for 12 volts or more it must be off to change, and stays off
    until the person asks for it.
    """
    if intent.kind != "gen_on":
        return False
    channel = intent.channel or 1
    generator = (state or {}).get("generator")
    was_on = isinstance(generator, dict) and generator.get("channels", {}).get(str(channel), {}).get("output_on")
    turned_off = any(parse(line).kind == "gen_off" and (parse(line).channel or 1) == channel for line in earlier)
    return bool(was_on and turned_off)


SPOKEN_NUMBER = re.compile(rf"(?<![\w.])(?:{NUMBER})(?![\w.]*\d)|\b(?:half|quarter)\b", re.I)
SCALES = (Decimal(1), Decimal("1e3"), Decimal("1e-3"), Decimal("1e6"), Decimal("1e-6"))


def said_value(value, said):
    """Did the person say this number? "3.3", "three point three", "3v3", "half a volt", "50 milliamps" for 0.05."""
    words = re.sub(r"\bch(?:annel)?\s*(?:one|two|three|four|[1-4])\b", " ", said.lower().replace("-", " "))
    words = re.sub(r"(\d+)v(\d+)", r"\1.\2", words)          # 3v3 -> 3.3
    words = re.sub(r"(\d)(?=[a-z])", r"\1 ", words)             # 5khz -> 5 khz, 2k -> 2 k
    found = []
    for match in SPOKEN_NUMBER.finditer(words):
        token = match.group(0).strip()
        try:
            found.append({"half": Decimal("0.5"), "quarter": Decimal("0.25")}.get(token) or numeric(token))
        except (ArithmeticError, KeyError, ValueError, IndexError):
            continue
    if re.search(r"\ban? (?:volt|millivolt|milliamp|amp|hertz|kilohertz|megahertz)s?\b", words):
        found.append(Decimal(1))                                      # "a volt", "a kilohertz"
    if re.search(r"\band a half\b", words):
        found += [number + Decimal("0.5") for number in found]
    target = abs(value)
    for number in found:
        for scale in SCALES:
            candidate = abs(number * scale)
            if candidate == target or (target and abs(candidate - target) <= target / 100):
                return True
    return False


async def route(http, text, *, context=None, history=(), state=None, trace=None, scene=None):
    """Resolve unfamiliar text to an action proposal, local reply, or Desk fallback.

    scene: the director's notes for a demo being filmed (Banter.brief), when the persona is on.
    """
    text = restated(text)                # "I don't know, I said, get the orb back" is a request, not a negation
    if parse(text).kind != "help" or fragment(text):
        return None
    local = local_conversation(text, context)
    if local is not None:
        return local
    model = os.environ.get("OPENAI_BENCH_ROUTER_MODEL", ROUTER_MODEL).strip()
    if http is None or not model or model.lower() == "off":
        return None
    trace = trace or (lambda *args, **fields: None)
    try:
        response = await http.post("responses", timeout=8, json={
            "model": model, "store": False, "reasoning": {"effort": os.environ.get("OPENAI_BENCH_ROUTER_EFFORT", "none")},
            "instructions": instructions(),
            "input": json.dumps({"utterance": text, "recent_conversation": list(history), "bench": context or {},
                                 "bench_state": state or {}, **({"scene": scene} if scene else {})}),
            "text": {"format": {
                "type": "json_schema", "name": "bench_turn", "strict": True,
                "schema": {"type": "object", "properties": {
                    "commands": {"type": "array", "items": {"type": "string"}, "maxItems": MAX_STEPS},
                    "topics": {"type": "array", "items": {"type": "string", "enum": [*TOPICS, *QUESTIONS]}, "maxItems": 2},
                    "reply": {"type": "string"},
                }, "required": ["commands", "topics", "reply"], "additionalProperties": False},
            }},
            "max_output_tokens": 400,
        })
        response.raise_for_status()
        for message in response.json().get("output", []):
            if message.get("type") == "message":
                for part in message.get("content", []):
                    if part.get("type") == "output_text":
                        spoken = [line.split(": ", 1)[1] for line in history if line.startswith("person: ")]
                        payload = json.loads(part["text"])
                        chosen = selection(payload, text, context, spoken[-3:], state, scene)
                        if chosen is None:
                            # Why a request went nowhere: the model's exact answer, for the session log.
                            trace("router.rejected", utterance=text[:200], answer=payload)
                        return chosen
        trace("router.rejected", utterance=text[:200], answer=None)
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
        trace("router.error", utterance=text[:200], error=type(exc).__name__)
    return None
