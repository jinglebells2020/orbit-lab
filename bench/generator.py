"""More of the 33500B generator: duty cycle, pulse width, phase, levels, polarity, burst, sweep and trigger.

Every setting here is a generator write. Like frequency and amplitude, it is read back, waits for a yes,
and changes only while the outputs are off (the planner turns a live output off and back on around it).
"""
from dataclasses import dataclass
from decimal import Decimal
import re

from .intent import FACTOR, GEN, Intent, channel_number
from .remote import plain, spoken_reading
from .scope import NUM, amount, quantity
from .scpi import BenchError, enabled, number


@dataclass(frozen=True)
class GenSetting:
    key: str
    label: str
    header: str               # {ch} is the channel number
    kind: str                 # number | choice | switch
    words: str                # spoken names, as a regular expression
    family: str = ""          # percent | degrees | seconds | volts | hertz | count
    unit: str = ""            # spoken unit of a readback
    low: Decimal | None = None
    high: Decimal | None = None
    choices: tuple = ()       # (spoken pattern, SCPI token, spoken name)


def _d(value):
    return Decimal(str(value))


GEN_SETTINGS = {s.key: s for s in (
    GenSetting("duty", "duty cycle", "SOUR{ch}:FUNC:SQU:DCYC", "number", r"(?:square )?duty(?: cycle)?",
               "percent", "percent", _d("0.01"), _d("99.99")),
    GenSetting("pulse_width", "pulse width", "SOUR{ch}:FUNC:PULS:WIDT", "number", r"pulse width|pulse length|width",
               "seconds", "seconds", _d("16e-9"), _d(1000000)),
    GenSetting("symmetry", "ramp symmetry", "SOUR{ch}:FUNC:RAMP:SYMM", "number", r"(?:ramp )?symmetry",
               "percent", "percent", _d(0), _d(100)),
    GenSetting("phase", "phase", "SOUR{ch}:PHAS", "number", r"phase(?: offset| shift)?", "degrees", "degrees", _d(-360), _d(360)),
    GenSetting("high", "high level", "SOUR{ch}:VOLT:HIGH", "number", r"high(?: level| voltage)?|top level",
               "volts", "volts", _d(-10), _d(10)),
    GenSetting("low", "low level", "SOUR{ch}:VOLT:LOW", "number", r"low(?: level| voltage)?|bottom level",
               "volts", "volts", _d(-10), _d(10)),
    GenSetting("polarity", "output polarity", "OUTP{ch}:POL", "choice", r"(?:output )?polarity",
               choices=((r"normal|non[- ]?inverted|positive", "NORM", "normal"), (r"invert(?:ed)?|negative|reversed?", "INV", "inverted"))),
    GenSetting("burst", "burst", "SOUR{ch}:BURS:STAT", "switch", r"burst(?: mode)?"),
    GenSetting("burst_cycles", "burst count", "SOUR{ch}:BURS:NCYC", "number",
               r"burst (?:count|cycles|length|size)|(?:number of )?cycles(?: per burst)?", "count", "cycles", _d(1), _d(100000000)),
    GenSetting("burst_period", "burst period", "SOUR{ch}:BURS:INT:PER", "number", r"burst (?:period|interval|rate)",
               "seconds", "seconds", _d("1e-6"), _d(8000)),
    GenSetting("burst_mode", "burst mode", "SOUR{ch}:BURS:MODE", "choice", r"burst (?:mode|type)",
               choices=((r"trigger(?:ed)?|n[- ]?cycle", "TRIG", "triggered"), (r"gated?", "GAT", "gated"))),
    GenSetting("sweep", "sweep", "SOUR{ch}:SWE:STAT", "switch", r"(?:frequency )?sweep(?: mode)?"),
    GenSetting("sweep_start", "sweep start frequency", "SOUR{ch}:FREQ:STAR", "number",
               r"(?:sweep )?start(?: frequency)?|start of the sweep", "hertz", "hertz", _d("0.000001"), _d(30000000)),
    GenSetting("sweep_stop", "sweep stop frequency", "SOUR{ch}:FREQ:STOP", "number",
               r"(?:sweep )?(?:stop|end)(?: frequency)?|end of the sweep", "hertz", "hertz", _d("0.000001"), _d(30000000)),
    GenSetting("sweep_time", "sweep time", "SOUR{ch}:SWE:TIME", "number", r"sweep (?:time|duration|length|speed)",
               "seconds", "seconds", _d("0.001"), _d(250000)),
    GenSetting("sweep_spacing", "sweep spacing", "SOUR{ch}:SWE:SPAC", "choice", r"sweep (?:spacing|type|scale)|spacing",
               choices=((r"lin(?:ear)?", "LIN", "linear"), (r"log(?:arithmic)?", "LOG", "logarithmic"))),
    GenSetting("trigger_source", "trigger source", "TRIG{ch}:SOUR", "choice", r"trigger(?: source| input)?",
               choices=((r"imm(?:ediate)?|internal|continuous|free[- ]?run(?:ning)?|auto(?:matic)?", "IMM", "immediate"),
                        (r"ext(?:ernal)?(?: input)?", "EXT", "the external input"),
                        (r"tim(?:er)?|internal timer", "TIM", "the timer"),
                        (r"bus|manual(?:ly)?|software|voice|me|my command", "BUS", "manual"))),
)}
# Settings that only the generator has, so "set the duty cycle to 25 percent" needs no instrument name.
GENERATOR_ONLY = {"duty", "symmetry", "burst", "burst_cycles", "burst_period", "burst_mode", "sweep", "sweep_start",
                  "sweep_stop", "sweep_time", "sweep_spacing", "polarity"}
HERTZ = r"(?P<unit>hz|hertz|khz|kilohertz|mhz|megahertz|k)"


def gen_words(group="channel"):
    """'the generator', 'the function generator's channel 2', with the channel captured under this name."""
    return rf"(?:the )?{GEN}(?:'s)?(?: (?:ch(?:annel)?\s*)?(?P<{group}>1|2|one|two))?(?:'s)?"


def channel_of(match):
    fields = match.groupdict()
    return channel_number(fields.get("channel") or fields.get("channel2"))


def gen_value(setting, text):
    """The setting's value from spoken words, or None if these words don't fit it."""
    text = re.sub(r"^(?:to|at|on|into|=) ", "", text.strip())
    if setting.kind == "switch":
        return {"on": "1", "enabled": "1", "off": "0", "disabled": "0"}.get(text)
    if setting.kind == "choice":
        text = text.removesuffix(" mode").removesuffix(" spacing")
        return next((token for pattern, token, _ in setting.choices if re.fullmatch(pattern, text)), None)
    family = setting.family
    if family in {"seconds", "volts"}:
        return quantity(text, family)
    if family == "hertz":
        match = re.fullmatch(rf"{NUM}\s*{HERTZ}", text)
        if not match:
            return None
        unit = "khz" if match["unit"] == "k" else match["unit"]
        return amount(match["number"]) * FACTOR.get(unit, 1)
    suffix = {"percent": r"\s*(?:%|percent|per ?cent)?", "degrees": r"\s*(?:°|degrees?|deg)?",
              "count": r"(?: (?:cycles?|pulses?|periods?|waves?))?"}[family]
    match = re.fullmatch(rf"{NUM}{suffix}", text)
    return amount(match["number"]) if match else None


def parse_generator(text, focus=None):
    """A generator setting, switch or trigger from a tidied sentence, or None."""
    text = text.strip(" .?!").replace("’", "'")
    gen, gen2 = gen_words(), gen_words("channel2")
    # Fire one burst (or one sweep) now.
    match = (re.fullmatch(rf"(?:trigger|fire)(?: the)? {gen}(?: now)?", text)
             or re.fullmatch(rf"(?:send|fire|trigger|give me|do)(?: a| one)? (?:burst|sweep)(?: now)?"
                             rf"(?: (?:on|from|with) {gen})?", text))
    if match:
        return Intent("gen_trigger", channel=channel_of(match))
    named = re.search(rf"\b{GEN}\b", text)
    for state, verbs in (("1", r"(?:turn|switch) on|enable|start|activate"), ("0", r"(?:turn|switch) off|disable|stop|deactivate")):
        word = "on" if state == "1" else "off"
        for key in ("burst", "sweep"):
            words = GEN_SETTINGS[key].words
            match = (re.fullmatch(rf"(?:{verbs})(?: the)?(?: {gen})? (?:{words})(?: (?:on|for) {gen2})?", text)
                     or re.fullmatch(rf"(?:turn|switch|set)(?: the)?(?: {gen})? (?:{words}) (?:to )?{word}", text)
                     or re.fullmatch(rf"(?:the )?(?:{gen} )?(?:{words}) {word}", text))
            if match and (named or focus == "generator" or key in GENERATOR_ONLY):
                return Intent("gen_set", state, channel_of(match), key)
    verb = r"(?:set|change|adjust|make|put|use|give it|give me)"
    for setting in GEN_SETTINGS.values():
        words = setting.words
        for form in (rf"{verb}(?: the)? {gen} (?:{words})(?: to| at| =)? (?P<v>.+)",
                     rf"{verb}(?: the)? (?:{words}) (?:on|of|for) {gen}(?: to| at| =)? (?P<v>.+)",
                     rf"{verb}(?: the)? (?:{words})(?: to| at| =)? (?P<v>.+?)(?: (?:on|for) {gen})?",
                     rf"(?:the )?{gen} (?:{words})(?: to| at| =| is)? (?P<v>.+)"):
            match = re.fullmatch(form, text)
            if not match:
                continue
            value = gen_value(setting, match["v"])
            if value is None:
                continue
            channel = channel_of(match)
            if named or focus == "generator" or setting.key in GENERATOR_ONLY:
                return Intent("gen_set", value, channel, setting.key)
    # "Sweep from 100 hertz to 10 kilohertz" is two settings and a switch; the planner chains those.
    return None


def describe_gen_setting(intent):
    """One generator setting in plain words: 'duty cycle to 25 percent'."""
    setting = GEN_SETTINGS[intent.target]
    if setting.kind == "switch":
        return f"{setting.label} {'on' if intent.value == '1' else 'off'}"
    if setting.kind == "choice":
        name = next((spoken for _, token, spoken in setting.choices if token == intent.value), str(intent.value).lower())
        return f"{setting.label} to {name}"
    return f"{setting.label} to {spoken_value(setting, intent.value)}"


def spoken_value(setting, value):
    if setting.family in {"percent", "degrees"}:
        return f"{plain(value)} {setting.unit}"
    if setting.family == "count":
        return f"{plain(value)} cycle{'s' if value != 1 else ''}"
    return spoken_reading(value, setting.unit)


def same_choice(actual, token):
    actual = actual.strip().upper()
    return actual == token or (len(actual) >= 3 and token.startswith(actual[:4])) or actual.startswith(token)


class GeneratorControls:
    """33500B driver methods for GEN_SETTINGS, mixed into Bench."""

    def gen_setting_value(self, setting, channel):
        reply = self.query("generator", setting.header.format(ch=channel) + "?").strip().strip('"')
        if setting.kind == "number":
            return number(reply)
        if setting.kind == "switch":
            return "1" if enabled(reply) else "0"
        return reply.upper()

    def gen_set_check(self, intent, current):
        """Bounds that can be checked before the yes. current is the generator snapshot."""
        setting = GEN_SETTINGS[intent.target]
        value = intent.value
        if setting.kind == "number":
            low, high = setting.low, setting.high
            if setting.family == "hertz":
                high = min(high, self.profiles["generator"].get("max_hz", high))
            if setting.family == "volts":
                limit = Decimal(10 if current["load"] == "INF" else 5)
                low, high = -limit, limit
            if not low <= value <= high:
                raise BenchError(f"Use a generator {setting.label} from {spoken_value(setting, low)} to {spoken_value(setting, high)}.")
            if setting.key == "duty" and current["waveform"] != "SQU":
                raise BenchError("Duty cycle applies to a square wave. Set the generator waveform to square first.")
            if setting.key == "pulse_width" and current["waveform"] != "PULS":
                raise BenchError("Pulse width applies to the pulse waveform. Set the generator waveform to pulse first.")
            if setting.key == "pulse_width" and value >= 1 / current["frequency"]:
                raise BenchError(f"A pulse width must be shorter than one period, {spoken_reading(1 / current['frequency'], 'seconds')}.")
            if setting.key == "symmetry" and current["waveform"] != "RAMP":
                raise BenchError("Symmetry applies to a ramp. Set the generator waveform to ramp first.")
            if setting.key in {"high", "low"}:
                high_now = current["offset"] + current["amplitude"] / 2
                low_now = current["offset"] - current["amplitude"] / 2
                high_new, low_new = (value, low_now) if setting.key == "high" else (high_now, value)
                if high_new <= low_new:
                    raise BenchError(f"The high level has to stay above the low level, now {plain(low_now)} to {plain(high_now)} volts.")
        current["setting"] = (setting.key, self.gen_setting_value(setting, current["channel"]))
        return current

    def gen_set_apply(self, intent, current):
        """Write one GEN_SETTINGS value and read it back. Called by generator_apply after the snapshot check."""
        setting = GEN_SETTINGS[intent.target]
        channel = current["channel"]
        header = setting.header.format(ch=channel)
        argument = plain(intent.value) if setting.kind == "number" else {"1": "ON", "0": "OFF"}.get(intent.value, intent.value)
        self.write("generator", f"{header} {argument}")
        self.verify_error_queue("generator")
        actual = self.gen_setting_value(setting, channel)
        state = self.generator_snapshot(channel)
        if state["output"]:
            raise BenchError("The generator output turned on during a settings change.")
        if setting.kind == "number":
            if abs(actual - intent.value) > max(abs(intent.value) / 1000, Decimal("1e-12")):
                return (f"Generator channel {channel} {setting.label} is {spoken_value(setting, actual)}. "
                        "That's the closest the generator allows here.")
        elif setting.kind == "switch":
            if actual != intent.value:
                raise BenchError(f"The generator did not change its {setting.label}.")
        elif not same_choice(actual, intent.value):
            raise BenchError(f"The generator reports {actual.lower()} for {setting.label}.")
        return f"Generator channel {channel} {describe_gen_setting(Intent('gen_set', intent.value if setting.kind != 'number' else actual, channel, setting.key)).replace(' to ', ' is ', 1)}."

    def gen_trigger(self, intent):
        """One burst or sweep now. Only an output that is already on (after its own yes) puts anything out."""
        channel = self.generator_channel(intent.channel)
        source = self.query("generator", f"TRIG{channel}:SOUR?").strip().upper()
        if not source.startswith("BUS"):
            raise BenchError(f"Generator channel {channel} triggers from {source.lower()}. "
                             "Set its trigger source to manual first, then ask for a trigger.")
        self.write("generator", f"TRIG{channel}")
        self.verify_error_queue("generator")
        output = enabled(self.query("generator", f"OUTP{channel}?"))
        return f"Generator channel {channel} triggered." + ("" if output else " Its output is off, so nothing went out.")


def generator_phrases():
    """Router examples. Every line parses to a generator intent."""
    return """\
Set generator channel 1 waveform to pulse
Set generator channel 1 duty cycle to 25 percent
Set generator channel 1 pulse width to 10 microseconds
Set generator channel 1 symmetry to 50 percent
Set generator channel 2 phase to 90 degrees
Set generator channel 1 high level to 3.3 volts
Set generator channel 1 low level to 0 volts
Set generator channel 1 polarity to inverted
Turn generator channel 1 burst on
Turn generator channel 1 burst off
Set generator channel 1 burst count to 5 cycles
Set generator channel 1 burst period to 10 milliseconds
Set generator channel 1 burst mode to gated
Turn generator channel 1 sweep on
Turn generator channel 1 sweep off
Set generator channel 1 sweep start to 100 hertz
Set generator channel 1 sweep stop to 10 kilohertz
Set generator channel 1 sweep time to 1 second
Set generator channel 1 sweep spacing to logarithmic
Set generator channel 1 trigger source to manual
Set generator channel 1 trigger source to immediate
Set generator channel 1 trigger source to external
Trigger generator channel 1"""
