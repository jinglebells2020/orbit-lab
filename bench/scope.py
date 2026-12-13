"""Keysight InfiniiVision oscilloscopes (MSO-X, DSO-X, EDUX): the front-panel controls, by voice.

Each control is one row: what people call it, the SCPI header, its limits, and how to say the readback.
Scope changes do not power anything, so most run right away and report the value the scope accepted.
Autoscale and Default Setup replace the whole setup, so they ask first.
"""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import re
import time

from .intent import NUMBER, Intent, numeric
from .remote import plain, spoken_reading
from .scpi import BenchError, number

INFINIIVISION = re.compile(r"(?:MSO|DSO|EDU)X\d{4}[A-Z]?")
NO_RESULT = Decimal("9.9e37")
SCOPE_CONTROLS = {"scope_set", "scope_action", "scope_measure_add"}
CONFIRMED_ACTIONS = {"autoscale", "default"}
# A 33500B sync pulse is a 3.3 V logic edge. The scope triggers halfway up it.
SYNC_TRIGGER_LEVEL = Decimal("1.4")
TRIGGER_WINDOW = 0.3          # seconds to listen for a trigger in normal mode before measuring
TRIGGER_FRESH = 1.0           # a trigger seen this recently counts, unless a write changed something since
WAITING = {
    "single": "The scope is armed for a single capture and still waiting for its trigger, so it can't measure yet. "
              "Say run scope to go live.",
    "no_trigger": "The scope is in normal trigger mode and no triggers are arriving, so it can't measure. "
                  "Check the trigger source and level, or say set trigger mode to auto.",
}


def same_token(reply, token):
    """SCPI replies use the short form; 'CHAN2' is not 'CHAN1', 'NORM' is 'NORMal'."""
    reply, token = reply.upper(), token.upper()
    return reply == token or reply.startswith(token) or (len(reply) >= 3 and token.startswith(reply))


def is_infiniivision(model):
    return bool(INFINIIVISION.fullmatch(re.sub(r"[^A-Z0-9]", "", model.upper())))


def channel_count(model):
    digits = re.sub(r"[^0-9]", "", model)
    return int(digits[-1]) if digits and digits[-1] in "24" else 4


@dataclass(frozen=True)
class Setting:
    key: str
    label: str
    header: str
    kind: str                 # number | choice | switch
    words: str                # spoken names, as a regular expression
    family: str = ""          # volts | seconds | times | count
    unit: str = ""            # spoken unit of a readback
    low: Decimal | None = None
    high: Decimal | None = None
    choices: tuple = ()       # (spoken pattern, SCPI token, spoken name)
    channel: bool = False


def _d(value):
    return Decimal(str(value))


CHANNEL_CHOICES = tuple((rf"(?:ch(?:annel)? ?)?(?:{n}|{w})", f"CHAN{n}", f"channel {n}")
                        for n, w in ((1, "one"), (2, "two"), (3, "three"), (4, "four")))
SETTINGS = {s.key: s for s in (
    Setting("timebase", "timebase", ":TIM:SCAL", "number",
            r"time ?base|time scale|horizontal scale|horizontal|time per div(?:ision)?|seconds per div(?:ision)?|sweep speed",
            "seconds", "seconds per division", _d("1e-9"), _d(50)),
    Setting("position", "horizontal position", ":TIM:POS", "number",
            r"horizontal (?:position|delay|offset)|time (?:position|delay|offset)|trigger (?:position|delay)|delay",
            "seconds", "seconds", _d(-500), _d(500)),
    Setting("time_mode", "time mode", ":TIM:MODE", "choice", r"time ?base mode|time mode|horizontal mode",
            choices=((r"main|normal|yt|y-t", "MAIN", "main"), (r"roll", "ROLL", "roll"), (r"x ?-?y", "XY", "XY"),
                     (r"zoom(?:ed)?|window", "WIND", "zoom"))),
    Setting("display", "display", ":CHAN{ch}:DISP", "switch", r"display|trace|channel", channel=True),
    Setting("scale", "vertical scale", ":CHAN{ch}:SCAL", "number",
            r"(?:vertical )?scale|volts per div(?:ision)?|sensitivity|gain|vertical|amplitude scale",
            "volts", "volts per division", _d("1e-4"), _d(100), channel=True),
    Setting("offset", "offset", ":CHAN{ch}:OFFS", "number", r"(?:vertical )?(?:offset|position)",
            "volts", "volts", _d(-500), _d(500), channel=True),
    Setting("coupling", "coupling", ":CHAN{ch}:COUP", "choice", r"(?:input )?coupling",
            choices=((r"ac", "AC", "AC"), (r"dc", "DC", "DC")), channel=True),
    Setting("probe", "probe attenuation", ":CHAN{ch}:PROB", "number",
            r"probe(?: attenuation| ratio| factor| setting)?|attenuation", "times", "to 1", _d("0.1"), _d(10000), channel=True),
    Setting("bwlimit", "bandwidth limit", ":CHAN{ch}:BWL", "switch", r"band ?width limit(?:er)?|bw limit|bandwidth filter",
            channel=True),
    Setting("invert", "invert", ":CHAN{ch}:INV", "switch", r"invert(?:ed)?|inversion", channel=True),
    Setting("trigger_level", "trigger level", ":TRIG:EDGE:LEV", "number", r"trigger(?: level| threshold| point| voltage)?",
            "volts", "volts", _d(-100), _d(100)),
    Setting("trigger_source", "trigger source", ":TRIG:EDGE:SOUR", "choice",
            r"trigger (?:source|channel|input)|source",
            choices=CHANNEL_CHOICES + (
                (r"ext(?:ernal)?(?: trig(?:ger)?)?(?: input)?|the generator(?:'s)?(?: sync)?|generator(?: sync)?|sync(?: output)?",
                 "EXT", "the external input"),
                (r"(?:ac )?line|mains|power line", "LINE", "the AC line"),
                (r"wave ?gen|built[- ]in generator|internal generator", "WGEN", "the built-in wavegen"))),
    Setting("trigger_slope", "trigger slope", ":TRIG:EDGE:SLOP", "choice", r"trigger (?:slope|edge|polarity)|slope|edge",
            choices=((r"ris(?:e|ing)(?: edge)?|positive(?: edge)?|up(?:ward)?|leading", "POS", "rising"),
                     (r"fall(?:ing)?(?: edge)?|negative(?: edge)?|down(?:ward)?|trailing", "NEG", "falling"),
                     (r"either|both|any", "EITH", "either edge"),
                     (r"alternat(?:e|ing)", "ALT", "alternating"))),
    Setting("trigger_sweep", "trigger mode", ":TRIG:SWE", "choice", r"trigger (?:mode|sweep)|sweep(?: mode)?|trigger",
            choices=((r"auto(?:matic)?", "AUTO", "auto"), (r"normal|norm|triggered", "NORM", "normal"))),
    Setting("trigger_type", "trigger type", ":TRIG:MODE", "choice", r"trigger (?:type|mode)|trigger",
            choices=((r"edge", "EDGE", "edge"), (r"glitch|pulse(?: width)?", "GLIT", "pulse width"),
                     (r"pattern", "PATT", "pattern"), (r"tv|video", "TV", "video"))),
    Setting("trigger_coupling", "trigger coupling", ":TRIG:EDGE:COUP", "choice", r"trigger coupling",
            choices=((r"ac", "AC", "AC"), (r"dc", "DC", "DC"),
                     (r"lf ?reject|low[- ]frequency reject(?:ion)?", "LFR", "low frequency reject"))),
    Setting("hf_reject", "high frequency reject", ":TRIG:HFR", "switch",
            r"(?:trigger )?(?:hf|high[- ]frequency) reject(?:ion)?"),
    Setting("noise_reject", "noise reject", ":TRIG:NREJ", "switch", r"(?:trigger )?noise (?:reject(?:ion)?|filter)"),
    Setting("holdoff", "trigger holdoff", ":TRIG:HOLD", "number", r"(?:trigger )?hold ?-?off",
            "seconds", "seconds", _d("40e-9"), _d(10)),
    Setting("acquire", "acquisition mode", ":ACQ:TYPE", "choice", r"acqui(?:re|sition)(?: mode| type)?",
            choices=((r"normal", "NORM", "normal"), (r"averag(?:e|ing)|avg", "AVER", "averaging"),
                     (r"high[- ]?res(?:olution)?|hi[- ]?res", "HRES", "high resolution"),
                     (r"peak(?: detect(?:ion)?)?", "PEAK", "peak detect"))),
    Setting("averages", "average count", ":ACQ:COUN", "number", r"averag(?:e|es|ing)(?: count)?|number of averages",
            "count", "averages", _d(2), _d(65536)),
    Setting("math_display", "math display", ":FUNC:DISP", "switch", r"math(?: function| channel| trace| display)?"),
    Setting("math", "math function", ":FUNC:OPER", "choice", r"math(?: function| operation| mode)?",
            choices=((r"add(?:ition)?|sum|plus|one plus two|1 ?\+ ?2", "ADD", "add"),
                     (r"subtract(?:ion)?|minus|difference|one minus two|1 ?- ?2", "SUBT", "subtract"),
                     (r"multipl(?:y|ication)|times|product", "MULT", "multiply"),
                     (r"fft|spectrum|fourier(?: transform)?|frequency domain", "FFT", "FFT"))),
)}


@dataclass(frozen=True)
class Action:
    key: str
    header: str
    pattern: str
    reply: str


ACTIONS = {a.key: a for a in (
    Action("run", ":RUN", r"(?:run|start|resume|unfreeze|continue)(?: the)? (?:scope|acquisition|capture)|"
           r"(?:scope|acquisition) (?:run|start)|(?:start )?(?:acquiring|capturing)|run",
           "The scope is running."),
    Action("stop", ":STOP", r"(?:stop|freeze|pause|hold)(?: the)? (?:scope|display|screen|waveform|trace|acquisition|capture)|"
           r"scope (?:stop|freeze)", "The scope is stopped. The last capture stays on screen."),
    Action("single", ":SING", r"(?:take |do |arm |capture )?(?:an? |one )?single(?: shot| capture| acquisition| trigger| sweep)?|"
           r"one shot|arm(?: the)? trigger", "The scope is armed for one capture."),
    Action("force", ":TRIG:FORC", r"force(?: an?| the)? trigger|trigger (?:it )?now", "Trigger forced."),
    Action("autoscale", ":AUT", r"(?:do |run |press |hit )?(?:an? )?auto ?(?:scale|set)(?: it)?", "Autoscale done."),
    Action("default", ":SYST:PRES", r"(?:do |load |restore |go back to )?(?:an? |the )?(?:default setup|default settings|"
           r"factory defaults?|defaults)|reset(?: the)?(?: scope| settings)?(?: to defaults?)?",
           "The scope is back to its default setup."),
    Action("clear_display", ":DISP:CLE", r"clear(?: the)? (?:display|screen|persistence|traces?)", "Display cleared."),
    Action("clear_measurements", ":MEAS:CLE", r"(?:clear|remove|delete)(?: all)?(?: the)? measurements?",
           "Measurements cleared from the screen."),
)}


@dataclass(frozen=True)
class Measurement:
    key: str
    item: str
    label: str
    unit: str
    words: str
    pair: bool = False


MEASUREMENTS = {m.key: m for m in (
    Measurement("frequency", "FREQ", "frequency", "hertz", r"frequency|freq"),
    Measurement("period", "PER", "period", "seconds", r"period"),
    Measurement("vpp", "VPP", "peak to peak voltage", "volts", r"peak[- ]to[- ]peak(?: voltage)?|pk ?-?pk|p ?-?p|vpp|v p p"),
    Measurement("vmax", "VMAX", "maximum voltage", "volts", r"max(?:imum)?(?: voltage)?|v ?max|highest voltage"),
    Measurement("vmin", "VMIN", "minimum voltage", "volts", r"min(?:imum)?(?: voltage)?|v ?min|lowest voltage"),
    Measurement("vavg", "VAV", "average voltage", "volts", r"average(?: voltage)?|mean(?: voltage)?|dc (?:level|value|voltage)|v ?avg"),
    Measurement("vrms", "VRMS", "RMS voltage", "volts", r"rms(?: voltage)?|r m s|root mean square"),
    Measurement("vamp", "VAMP", "amplitude", "volts", r"amplitude"),
    Measurement("vtop", "VTOP", "top voltage", "volts", r"top(?: voltage| level)?"),
    Measurement("vbase", "VBAS", "base voltage", "volts", r"base(?: voltage| level)?"),
    Measurement("rise", "RIS", "rise time", "seconds", r"rise ?time|rising time|rise"),
    Measurement("fall", "FALL", "fall time", "seconds", r"fall ?time|falling time|fall"),
    Measurement("duty", "DUTY", "duty cycle", "percent", r"duty(?: cycle)?"),
    Measurement("pwidth", "PWID", "positive pulse width", "seconds", r"(?:positive )?pulse width|positive width|high time"),
    Measurement("nwidth", "NWID", "negative pulse width", "seconds", r"negative (?:pulse )?width|low time"),
    Measurement("overshoot", "OVER", "overshoot", "percent", r"overshoot"),
    Measurement("preshoot", "PRES", "preshoot", "percent", r"preshoot"),
    Measurement("phase", "PHAS", "phase", "degrees", r"phase(?: shift| difference| angle)?", pair=True),
    Measurement("delay", "DEL", "delay", "seconds", r"(?:time )?delay|skew", pair=True),
)}
# Older canonical commands name measurements by the TDS 340 keywords.
LEGACY_MEASUREMENTS = {"FREQUENCY": "frequency", "PK2PK": "vpp", "PERIOD": "period", "CRMS": "vrms", "MEAN": "vavg"}

UNITS = {
    "volts": r"(?P<prefix>m|milli|u|µ|micro|k|kilo)?(?:v|volts?)",
    "seconds": r"(?P<prefix>m|milli|u|µ|micro|n|nano)?(?:s|secs?|seconds?)",
}
PREFIX = {"m": Decimal("1e-3"), "milli": Decimal("1e-3"), "u": Decimal("1e-6"), "µ": Decimal("1e-6"),
          "micro": Decimal("1e-6"), "n": Decimal("1e-9"), "nano": Decimal("1e-9"), "k": Decimal(1000), "kilo": Decimal(1000)}
PER_DIV = r"(?:\s*(?:/\s*div(?:ision)?|per div(?:ision)?|a division))?"
NUM = rf"(?P<number>{NUMBER}|half|a quarter)"
CHANNEL = r"(?:ch(?:annel)?|c h|trace|input) ?(?P<ch>[1-4]|one|two|three|four)"
CHANNEL_NUMBERS = {"1": 1, "one": 1, "2": 2, "two": 2, "3": 3, "three": 3, "4": 4, "four": 4}
SCOPE_WORD = r"(?:the )?(?:scope|oscilloscope|o-scope|skull|scoop)(?:'s)?"
GEN_WORD = r"(?:waveform|wave|function|signal) generator|generator|awg"
# Words that only make sense on a scope, so they need no "scope" in the sentence.
STRONG = re.compile(r"\b(?:trigger\w*|time ?base|horizontal|vertical|volts per div\w*|per div\w*|coupl\w*|probe|bandwidth limit\w*|"
                    r"invert\w*|acqui\w*|averag\w*|hold ?-?off|math|fft|auto ?scale|auto ?set|single|default setup|persistence|"
                    r"measurements?|channel (?:3|4|three|four)|rise time|fall time|duty|overshoot|preshoot|pulse width|"
                    r"\w+ reject\w*|peak detect\w*|hi(?:gh)?[- ]?res\w*|roll mode|x ?-?y mode|zoom (?:in|out|mode)|"
                    r"(?:rising|falling) edge|freeze|clear (?:the )?(?:display|screen))\b")
TURN_ON = r"(?:turn|switch|set|put|flip) on|enable|show|display|activate|engage"
TURN_OFF = r"(?:turn|switch|set|put|flip) off|disable|hide|remove|deactivate|disengage"


def amount(text):
    text = text.strip()
    if text == "half":
        return Decimal("0.5")
    if text == "a quarter":
        return Decimal("0.25")
    return numeric(text)


def quantity(text, family):
    """'200 millivolts per division' -> 0.2. A bare number counts only where the unit is not in doubt."""
    text = text.strip().removeprefix("to ").removeprefix("at ").strip()
    text = re.sub(r"^(?:minus|negative) (?=\d)", "-", text)
    text = re.sub(r"^plus (?=\d)", "", text)
    if family in UNITS:
        match = re.fullmatch(rf"{NUM}\s*{UNITS[family]}{PER_DIV}", text)
        if match:
            return amount(match["number"]) * PREFIX.get(match["prefix"] or "", Decimal(1))
        match = re.fullmatch(rf"{NUM}{PER_DIV}", text)
        if match and family == "volts":
            return amount(match["number"])
        return None
    if family == "times":
        match = (re.fullmatch(rf"{NUM}\s*(?:x|times|to (?:1|one)|:1|by one)?", text)
                 or re.fullmatch(rf"(?:x|times) ?{NUM}", text))
        return amount(match["number"]) if match else None
    match = re.fullmatch(rf"{NUM}(?: averages?)?", text)
    return amount(match["number"]) if match else None


def switch_value(text):
    text = text.strip()
    if re.fullmatch(r"on|enabled?|true|yes|active", text):
        return "1"
    if re.fullmatch(r"off|disabled?|false|no|inactive", text):
        return "0"
    return None


def choice_value(setting, text):
    text = text.strip().removesuffix(" mode").removesuffix(" coupling").removesuffix(" trigger")
    return next((token for pattern, token, _ in setting.choices if re.fullmatch(pattern, text)), None)


def parse_value(setting, text):
    text = re.sub(r"^(?:to|at|on|into|=) ", "", text.strip())
    if setting.kind == "number":
        return quantity(text, setting.family)
    if setting.kind == "choice":
        return choice_value(setting, text)
    return switch_value(text)


def resolve(words, value, channel):
    """Pick the setting these words name that accepts this value. 'trigger mode normal' is the sweep, 'trigger mode edge' the type."""
    for setting in SETTINGS.values():
        if re.fullmatch(setting.words, words):
            parsed = parse_value(setting, value)
            if parsed is not None:
                return Intent("scope_set", parsed, channel if setting.channel else None, setting.key)
    return None


VERB = r"(?:set|change|make|put|adjust|switch|move|bring|turn|go|drop|raise|increase|decrease|lower|use)"
# Common ways of saying a whole setting at once.
SLOPES = r"(?P<slope>rising|falling|positive|negative|either|both)"
IDIOMS = (
    (r"(?:use|set|switch to|go to)?(?: an?| the)? ?(?:external|ext) trigger(?:ing)?(?: input)?", "trigger_source", "EXT"),
    (r"(?:(?:trigger|use|set|switch to|go to)(?: on)?(?: an?| the)? )?(?:rising|positive)(?: edge)?(?: trigger)?|rising edge trigger", "trigger_slope", "POS"),
    (r"(?:(?:trigger|use|set|switch to|go to)(?: on)?(?: an?| the)? )?(?:falling|negative)(?: edge)?(?: trigger)?", "trigger_slope", "NEG"),
    (r"(?:(?:trigger|use|set|switch to|go to)(?: on)?(?: an?| the)? )?(?:either|both|any) edges?(?: trigger)?", "trigger_slope", "EITH"),
    (rf"(?:{{on}}|use|switch to|go to|go into|enter|start)(?: the)? averag(?:e|ing)(?: mode)?", "acquire", "AVER"),
    (rf"(?:{{off}}|stop|exit|leave)(?: the)? averag(?:e|ing)(?: mode)?", "acquire", "NORM"),
    (rf"(?:(?:{{on}}|use|switch to|go to)(?: the)? )?(?:peak detect(?:ion)?|peak mode)(?: mode)?", "acquire", "PEAK"),
    (rf"(?:(?:{{on}}|use|switch to|go to)(?: the)? )?(?:high[- ]?res(?:olution)?|hi[- ]?res)(?: mode)?", "acquire", "HRES"),
    (rf"(?:{{on}}|use|switch to|go to|show|open|do)(?: an?| the)? (?:fft|spectrum|fourier transform)", "math", "FFT"),
    (rf"(?:{{off}}|close)(?: the)? (?:fft|spectrum|math)", "math_display", "0"),
    (rf"(?:(?:{{on}}|use|switch to|go to|go into|enter)(?: the)? )?roll(?: mode)?", "time_mode", "ROLL"),
    (rf"(?:(?:{{on}}|use|switch to|go to|go into|enter)(?: the)? )?x ?-?y mode", "time_mode", "XY"),
    (rf"(?:{{on}}|use|switch to|go to|go into|enter)(?: the)? zoom(?: mode)?|zoom in(?: on the trigger)?", "time_mode", "WIND"),
    (rf"(?:(?:{{off}}|exit|leave)(?: the)? (?:roll|x ?-?y|zoom)(?: mode)?|zoom out|back to (?:main|normal) (?:mode|view))", "time_mode", "MAIN"),
)


def by_setting(rest, channel):
    """Try every control's spoken name against the sentence; keep the first whose value parses."""
    for setting in SETTINGS.values():
        if setting.key == "display":
            continue
        words = setting.words
        for form in (rf"{VERB}(?: the)? (?:{words})(?: to| at| on| into| =)? (?P<v>.+)",
                     rf"(?:the )?(?:{words})(?: to| at| on| of| =| is| should be)? (?P<v>.+)",
                     rf"(?:(?:set|use|switch to|go to|make it|i want|give me|put it (?:on|in))(?: an?| the)? )?(?P<v>.+?) (?:{words})"):
            match = re.fullmatch(form, rest)
            if match:
                parsed = parse_value(setting, match["v"])
                if parsed is not None:
                    return Intent("scope_set", parsed, channel if setting.channel else None, setting.key)
    return None


def channel_of(text):
    match = re.search(rf"\b(?:(?<!turn )(?<!switch )(?<!flip )on |for |of |to |in )?(?:the )?{CHANNEL}(?:'s)?\b", text)
    if not match:
        return text, None
    rest = (text[:match.start()] + " " + text[match.end():]).strip()
    return " ".join(rest.split()), CHANNEL_NUMBERS[match["ch"]]


def ext_trigger_request(text):
    tail = r"(?: (?:on |for |from )?(?:ch(?:annel)? ?)?(?P<ch>[12]|one|two))?"
    match = re.fullmatch(
        rf"(?:(?:set ?up|use|do|configure|make|i want)(?: an?| the)? )?(?:(?:external|ext) trigger(?:ing)?|trigger(?:ing)?|sync(?:hroni[sz]e)?)"
        rf"(?: the)?(?: scope)? (?:from|off|on|with|to|using|by)(?: the)? (?:{GEN_WORD})(?:'s)?(?: sync(?: output)?)?{tail}", text) or re.fullmatch(
        rf"(?:connect|hook up|wire|link)(?: the)? (?:{GEN_WORD})(?: sync(?: output)?)? to(?: the)?(?: scope'?s?)?"
        rf" (?:external|ext)(?: trigger| trig| input)+{tail}", text) or re.fullmatch(
        rf"(?:use|set)(?: the)? (?:{GEN_WORD})(?:'s)?(?: sync(?: output)?)? (?:as|for)(?: the)?(?: scope'?s?)? (?:external |ext )?trigger(?: source)?{tail}",
        text)
    if match:
        return Intent("ext_trigger_setup", channel=CHANNEL_NUMBERS.get(match["ch"] or ""))
    return None


def parse_scope(text, assume_scope=False):
    """Return a scope intent for a tidied sentence, or None if the sentence is not about the scope."""
    text = text.strip(" .?!").replace("’", "'")
    combo = ext_trigger_request(text)
    if combo:
        return combo
    if re.search(rf"\b(?:{GEN_WORD})\b", text) and not re.search(r"\b(?:scope|oscilloscope|trigger)\b", text):
        return None
    has_scope = bool(re.search(rf"\b{SCOPE_WORD}\b", text))
    core = re.sub(rf"\b(?:on |of |in |for |from |at )?{SCOPE_WORD}\b", " ", text)
    core = " ".join(core.split())
    measurement_words = "|".join(f"(?:{m.words})" for m in MEASUREMENTS.values())
    reading = re.search(rf"\b(?:{measurement_words})\b.*\b(?:on|between) (?:the )?(?:ch(?:annel)?|c h) ?(?:[1-4]|one|two|three|four)\b", core)
    if not (has_scope or assume_scope or STRONG.search(core) or reading):
        return None
    if (has_scope or assume_scope) and core in {"stop", "freeze", "pause", "hold", "halt"}:
        return Intent("scope_action", target="stop")
    if (has_scope or assume_scope) and core in {"start", "resume", "go", "unfreeze", "restart"}:
        return Intent("scope_action", target="run")
    for action in ACTIONS.values():
        if re.fullmatch(rf"(?:please )?(?:{action.pattern})(?: please)?", core):
            if action.key == "run" and core == "run" and not (has_scope or assume_scope):
                return None
            return Intent("scope_action", target=action.key)
    if (has_scope or assume_scope) and re.fullmatch(
            r"(?:(?:what(?:'s| is| are)|read|show|tell me|give me|check|report|how is)(?: me)?(?: the| all)?(?: current)? )?"
            r"(?:settings?|setup|configuration|state|status)", core):
        return Intent("scope_settings")
    pair = re.search(r"\bbetween (?:the )?(?:ch(?:annel)? ?)(?P<a>[1-4]|one|two|three|four) and (?:the )?(?:ch(?:annel)? ?)?"
                     r"(?P<b>[1-4]|one|two|three|four)\b", core)
    if pair:
        channel, other = CHANNEL_NUMBERS[pair["a"]], CHANNEL_NUMBERS[pair["b"]]
        rest = " ".join((core[:pair.start()] + " " + core[pair.end():]).split())
    else:
        (rest, channel), other = channel_of(core), None
    match = re.fullmatch(rf"(?:add|put|show|display|turn on|install)(?: an?| the)? (?P<m>{measurement_words})(?: measurement)?"
                         rf"(?: (?:to|on) (?:the )?(?:screen|display))?", rest) or re.fullmatch(
        rf"(?:add|put|show|display|install)(?: an?| the)? measurements? (?:of |for )?(?:the )?(?P<m>{measurement_words})"
        rf"(?: (?:to|on) (?:the )?(?:screen|display))?", rest)
    if match:
        key = next(m.key for m in MEASUREMENTS.values() if re.fullmatch(m.words, match["m"]))
        return Intent("scope_measure_add", key, channel, str(other) if other else None)
    match = re.fullmatch(
        rf"(?:(?:what(?:'s| is)|read|measure|check|get|tell me|give me|show me|how (?:big|long|fast) is)(?: me)?(?: the)? )?"
        rf"(?P<m>{measurement_words})(?: measurement| reading| value)?(?: (?:right )?now)?", rest)
    if match and (has_scope or assume_scope or channel or pair or STRONG.search(rest)):
        key = next(m.key for m in MEASUREMENTS.values() if re.fullmatch(m.words, match["m"]))
        return Intent("scope", key, channel, str(other) if other else None)
    # "trigger on channel 2", "trigger off the generator", "trigger from external".
    match = re.fullmatch(r"(?:set |change |move |make )?(?:the )?trigger(?: source)? (?:on|from|off|to|with|at|=)(?: the)? (?P<v>.+)", core)
    if match:
        found = resolve("trigger source", match["v"], None)
        if found:
            return found
    if channel and re.fullmatch(rf"(?:{TURN_ON})|(?:turn|switch)?(?: it)? on|bring (?:it )?(?:up|back)", rest):
        return Intent("scope_set", "1", channel, "display")
    if channel and re.fullmatch(rf"(?:{TURN_OFF})|(?:turn|switch)?(?: it)? off|get rid of(?: it)?", rest):
        return Intent("scope_set", "0", channel, "display")
    for pattern, key, value in IDIOMS:
        if re.fullmatch(pattern.format(on=TURN_ON, off=TURN_OFF), rest):
            return Intent("scope_set", value, None, key)
    switch_words = "|".join(f"(?:{s.words})" for s in SETTINGS.values() if s.kind == "switch" and s.key != "display")
    match = (re.fullmatch(rf"(?P<state>{TURN_ON}|{TURN_OFF})(?: the)? (?P<w>{switch_words})", rest)
             or re.fullmatch(rf"(?:turn|switch|set|put)(?: the)? (?P<w>{switch_words}) (?P<state>on|off)", rest)
             or re.fullmatch(rf"(?:the )?(?P<w>{switch_words}) (?P<state>on|off|enabled|disabled)", rest))
    if match:
        state = "on" if re.match(rf"(?:{TURN_ON}|on\b|enabled)", match["state"]) else "off"
        found = resolve(match["w"], state, channel)
        if found:
            return found
    if re.fullmatch(r"invert(?: it)?", rest) and channel:
        return Intent("scope_set", "1", channel, "invert")
    found = by_setting(rest, channel)
    if found:
        return found
    value = re.sub(r"^(?:set|make it|go to|use)(?: it)?(?: to)? ", "", rest)
    if re.search(r"per div|/ ?div|a division", value) or (channel and quantity(value, "volts") is not None):
        seconds = quantity(value, "seconds")
        if seconds is not None:
            return Intent("scope_set", seconds, None, "timebase")
        volts = quantity(value, "volts")
        if volts is not None:
            return Intent("scope_set", volts, channel, "scale")
    return None


def scope_phrases():
    """Router examples. Every line parses to a scope intent."""
    return """\
Set scope trigger level to 1.2 volts
Set scope trigger source to external
Set scope trigger slope to falling
Set scope trigger mode to normal
Set scope trigger coupling to AC
Set scope trigger holdoff to 1 millisecond
Set scope channel 2 coupling to AC
Set scope channel 1 probe to 10
Set scope channel 1 offset to 0.2 volts
Set scope horizontal position to 1 millisecond
Set scope time mode to roll
Set scope acquisition mode to averaging
Set scope average count to 16
Set scope math function to FFT
Turn scope channel 3 on
Turn scope channel 2 off
Turn scope channel 1 bandwidth limit on
Turn scope noise reject on
Single scope capture
Force scope trigger
Autoscale the scope
Default setup on the scope
Clear scope measurements
Clear scope display
Add scope rise time measurement on channel 1
Read scope channel 1 duty cycle
Read scope phase between channel 1 and channel 2
Read scope settings
Trigger the scope from the generator"""


class ScopeControls:
    """InfiniiVision driver methods, mixed into Bench."""

    def scope_profile(self):
        self.require("scope")
        return self.profiles["scope"]

    def infiniivision(self):
        return self.profiles.get("scope", {}).get("dialect") == "infiniivision"

    def scope_channel(self, channel):
        profile = self.scope_profile()
        channel = channel or profile.get("channel", 1)
        count = profile.get("channels", 4)
        if not 1 <= channel <= count:
            raise BenchError(f"This scope has channels 1 to {count}.")
        return channel

    def scope_clear(self):
        """Old errors (from front-panel use or a probe) must not be blamed on the next change."""
        self.write("scope", "*CLS")

    def scope_errors(self):
        """Drain the error queue and say what the scope objected to."""
        problems = []
        for _ in range(8):
            reply = self.query("scope", ":SYST:ERR?")
            code, _, message = reply.partition(",")
            if code.strip() in {"0", "+0", ""}:
                break
            problems.append(message.strip().strip('"') or code.strip())
        if problems:
            raise BenchError(f"The scope rejected that: {problems[0].lower()}.")

    def scope_read_setting(self, setting, channel=None):
        reply = self.query("scope", setting.header.format(ch=channel) + "?").strip().strip('"')
        if setting.kind == "number":
            return number(reply)
        if setting.kind == "switch":
            return reply in {"1", "ON"}
        return reply.upper()

    def describe_setting(self, setting, value, channel=None):
        where = f"Channel {channel} " if setting.channel else "Scope "
        if setting.key == "display":
            return f"Channel {channel} is {'on' if value else 'off'}."
        if setting.kind == "switch":
            return f"{where}{setting.label} is {'on' if value else 'off'}."
        if setting.kind == "choice":
            name = next((spoken for _, token, spoken in setting.choices if same_token(value, token)), value.lower())
            if setting.key == "trigger_source":
                return f"The scope triggers on {name}."
            return f"{where}{setting.label} is {name}."
        if setting.family == "times":
            return f"{where}probe is {plain(value)} to 1."
        if setting.family == "count":
            return f"The scope averages {plain(value)} captures."
        return f"{where}{setting.label} is {spoken_reading(value, setting.unit)}."

    def scope_set(self, intent):
        setting = SETTINGS[intent.target]
        channel = self.scope_channel(intent.channel) if setting.channel else None
        value = intent.value
        if setting.kind == "number":
            if not setting.low <= value <= setting.high:
                low, high = (spoken_reading(v, setting.unit) if setting.unit and setting.family not in {"times", "count"}
                             else plain(v) for v in (setting.low, setting.high))
                raise BenchError(f"Use a {setting.label} from {low} to {high}.")
            argument = format(value.normalize(), "E") if value and abs(value) < Decimal("0.001") else plain(value)
        else:
            argument = value
        header = setting.header.format(ch=channel)
        self.scope_clear()
        self.write("scope", f"{header} {argument}")
        if setting.key == "math":
            self.write("scope", ":FUNC:DISP 1")
        if setting.key == "averages":
            self.write("scope", ":ACQ:TYPE AVER")
        self.scope_errors()
        actual = self.scope_read_setting(setting, channel)
        text = self.describe_setting(setting, actual, channel)
        if setting.kind == "number" and abs(actual - value) > max(abs(value) / 1000, Decimal("1e-12")):
            text += " That's the closest setting the scope allows."
        elif setting.kind == "switch" and actual != (value == "1"):
            raise BenchError(f"The scope did not change its {setting.label}.")
        elif setting.kind == "choice" and not same_token(actual, value):
            raise BenchError(f"The scope reports {actual.lower()} for {setting.label}.")
        return text

    def scope_action(self, intent):
        action = ACTIONS[intent.target]
        self.scope_profile()
        instrument = self.resources["scope"]
        slow = action.key in {"autoscale", "default"}
        old_timeout = getattr(instrument, "timeout", None)
        try:
            if slow and old_timeout is not None:
                instrument.timeout = 15000
            self.scope_clear()
            self.write("scope", action.header)
            if slow:
                self.query("scope", "*OPC?")
            self.scope_errors()
            self.scope_single = action.key == "single"
        finally:
            if slow and old_timeout is not None:
                instrument.timeout = old_timeout
        return action.reply

    def scope_waiting(self):
        """Why a measurement would hang right now, or None.

        On the MSO-X 2014A a measurement query waits for a fresh capture. With no trigger coming (a single capture
        still armed, or normal trigger mode with nothing arriving) it blocks until the USB timeout, and on macOS that
        kills the session. So callers skip measuring when this says so. The firmware has no run-state query: the
        run bit stays set while a single capture waits, and :TER? latches when a trigger arrives.
        """
        if not self.infiniivision():
            return None
        if not int(number(self.query("scope", ":OPER:COND?"))) & 8:
            self.scope_single = False
            return None                      # stopped: measurements use the last capture and answer at once
        if getattr(self, "scope_single", False):
            return "single"
        if not self.query("scope", ":TRIG:SWE?").strip().upper().startswith("NORM"):
            return None                      # auto mode triggers by itself
        seen = getattr(self, "trigger_seen", None)
        if seen and time.monotonic() - seen < TRIGGER_FRESH:
            return None
        self.query("scope", ":TER?")         # reading clears the latch
        if self.hardware:
            time.sleep(TRIGGER_WINDOW)
        if int(number(self.query("scope", ":TER?"))):
            self.trigger_seen = time.monotonic()
            return None
        return "no_trigger"

    def scope_sources(self, intent):
        first = self.scope_channel(intent.channel)
        measurement = MEASUREMENTS[intent.value]
        if not measurement.pair:
            source = f"CHAN{first}"
            if measurement.key == "vavg":
                return f"DISP,{source}", first, None
            if measurement.key == "vrms":
                return f"DISP,DC,{source}", first, None
            return source, first, None
        second = self.scope_channel(int(intent.target) if intent.target else (2 if first == 1 else 1))
        return f"CHAN{first},CHAN{second}", first, second

    def scope_measurement(self, intent):
        key = LEGACY_MEASUREMENTS.get(intent.value, intent.value or "frequency")
        intent = Intent("scope", key, intent.channel, intent.target)
        measurement = MEASUREMENTS[key]
        sources, first, second = self.scope_sources(intent)
        waiting = self.scope_waiting()
        if waiting:
            raise BenchError(WAITING[waiting])
        where = f"between channel {first} and channel {second}" if second else f"on channel {first}"
        reply = self.query("scope", f":MEAS:{measurement.item}? {sources}")
        try:
            value = number(reply)
        except BenchError:
            value = NO_RESULT
        if abs(value) >= NO_RESULT:
            raise BenchError(f"The scope can't measure {measurement.label} {where} right now. "
                             "Check that the signal is on screen and triggered.")
        if measurement.unit in {"percent", "degrees"}:
            spoken = f"{plain(value.quantize(Decimal('0.1')))} {measurement.unit}"
        else:
            spoken = spoken_reading(value, measurement.unit)
        return f"The scope measures {spoken} {measurement.label} {where}."

    def scope_measure_add(self, intent):
        measurement = MEASUREMENTS[intent.value]
        sources, first, second = self.scope_sources(intent)
        self.scope_clear()
        self.write("scope", f":MEAS:{measurement.item} {sources}")
        self.scope_errors()
        where = f"between channels {first} and {second}" if second else f"on channel {first}"
        return f"The scope now shows {measurement.label} {where}."

    def scope_settings(self):
        self.scope_profile()
        read = self.scope_read_setting
        parts = [f"Timebase {spoken_reading(read(SETTINGS['timebase']), 'seconds per division')}."]
        source = read(SETTINGS["trigger_source"])
        source_name = next((spoken for _, token, spoken in SETTINGS["trigger_source"].choices if same_token(source, token)),
                           source.lower())
        slope_token = read(SETTINGS["trigger_slope"])
        slope = next((spoken for _, token, spoken in SETTINGS["trigger_slope"].choices if same_token(slope_token, token)), "")
        sweep = read(SETTINGS["trigger_sweep"])
        parts.append(f"Trigger on {source_name}, {slope}, at {spoken_reading(read(SETTINGS['trigger_level']), 'volts')}, "
                     f"{'auto' if sweep.startswith('AUTO') else 'normal'} mode.")
        for channel in range(1, self.scope_profile().get("channels", 4) + 1):
            if not read(SETTINGS["display"], channel):
                continue
            scale = spoken_reading(read(SETTINGS["scale"], channel), "volts per division")
            coupling = read(SETTINGS["coupling"], channel)
            parts.append(f"Channel {channel} on at {scale}, {coupling} coupled.")
        if len(parts) == 2:
            parts.append("All channels are off.")
        return " ".join(parts)

    def gen_sync(self, intent):
        channel = self.generator_channel(intent.channel)
        state = intent.value == "ON"
        try:
            if state:
                self.write("generator", f"OUTP:SYNC:SOUR CH{channel}")
            self.write("generator", f"OUTP:SYNC {'ON' if state else 'OFF'}")
            self.verify_error_queue("generator")
            actual = self.query("generator", "OUTP:SYNC?").strip() in {"1", "ON"}
        except BenchError as exc:
            raise BenchError("The generator did not confirm its sync output. Check its front panel.") from exc
        if actual != state:
            raise BenchError("The generator still reports the old sync output state.")
        if not state:
            return "Generator sync output is off."
        return f"Generator sync output is on and follows channel {channel}."

    def ext_trigger_setup(self, intent):
        """Generator Sync connector -> scope EXT TRIG input, rising edge, halfway up the sync pulse."""
        sync = self.gen_sync(Intent("gen_sync", "ON", intent.channel))
        # The Sync connector drives EXT TRIG through a plain BNC cable, so the external input is 1 to 1.
        self.scope_clear()
        self.write("scope", ":EXT:PROB 1")
        try:
            self.scope_errors()
        except BenchError:
            pass                        # older firmware without the setting: the level below still works at 1 to 1
        for setting, value in (("trigger_type", "EDGE"), ("trigger_source", "EXT"), ("trigger_slope", "POS"),
                               ("trigger_level", SYNC_TRIGGER_LEVEL)):
            self.scope_set(Intent("scope_set", value, None, setting))
        text = (f"{sync} The scope triggers on its external input, rising edge, at "
                f"{spoken_reading(SYNC_TRIGGER_LEVEL, 'volts')}.")
        if self.wiring.place_of("generator sync") != "EXT":
            text += " Connect the generator's Sync connector to the scope's EXT TRIG input."
        return text

    def control(self, intent):
        """Run one scope control or generator sync change. Callers confirm first where the desk requires it."""
        if intent.kind in {"scope_set", "scope_action", "scope_measure_add", "ext_trigger_setup", "wavegen", "wavegen_read"}:
            self.revalidate("scope")
            if not self.infiniivision():
                raise BenchError("This scope model supports only timebase, scale, coupling, trigger level and run or stop.")
        if intent.kind in {"gen_sync", "ext_trigger_setup", "gen_trigger"}:
            self.revalidate("generator")
        handler = {"scope_set": self.scope_set, "scope_action": self.scope_action,
                   "scope_measure_add": self.scope_measure_add, "gen_sync": self.gen_sync,
                   "ext_trigger_setup": self.ext_trigger_setup, "gen_trigger": self.gen_trigger,
                   "scope_fit": self.scope_fit, "burst_capture": self.burst_capture,
                   "freq_response": self.freq_response, "scope_orb": self.scope_orb,
                   "scope_orb_off": self.scope_orb_off, "scope_reveal": self.scope_reveal,
                   "scope_orb_return": self.orb_return, "wavegen": self.wavegen_apply,
                   "wavegen_off": self.wavegen_off, "wavegen_read": self.wavegen_read}[intent.kind]
        return handler(intent)


def needs_confirmation(intent):
    if intent.kind == "scope_action":
        return intent.target in CONFIRMED_ACTIONS
    if intent.kind == "gen_sync":
        return intent.value == "ON"
    return intent.kind in {"ext_trigger_setup", "freq_response", "scope_orb", "wavegen"}


def confirmation_prompt(intent):
    if intent.kind == "ext_trigger_setup":
        channel = intent.channel or 1
        return (f"Turn on generator sync output for channel {channel}, and trigger the scope from its external input, "
                f"rising edge at {spoken_reading(SYNC_TRIGGER_LEVEL, 'volts')}. Confirm this change.")
    if intent.kind == "gen_sync":
        return f"Turn on generator sync output for channel {intent.channel or 1}. Confirm this change."
    if intent.target == "autoscale":
        return "Autoscale the scope. This replaces the current scales and trigger. Confirm this change."
    return "Load the scope's default setup. This clears every setting. Confirm this change."


def legacy(intent):
    """Old TDS 340 intents in the new vocabulary."""
    mapping = {"scope_timebase": "timebase", "scope_scale": "scale", "scope_trigger": "trigger_level", "scope_coupling": "coupling"}
    if intent.kind == "scope_run":
        return Intent("scope_action", target="run" if intent.value == "RUN" else "stop")
    if intent.kind == "scope_coupling" and intent.value == "GND":
        raise BenchError("This scope has AC and DC coupling. Ground coupling isn't available.")
    return Intent("scope_set", intent.value, intent.channel, mapping[intent.kind])


def safe_decimal(text):
    try:
        return Decimal(text)
    except InvalidOperation:
        return None
