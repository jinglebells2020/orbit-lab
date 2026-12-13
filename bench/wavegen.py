"""The scope's built-in WaveGen (InfiniiVision 2000/3000 X with the WAVEGEN license), by voice.

It is a generator, so every change except output off is read back first and waits for a yes, like the 33522B.
The LED ring demo runs on it: a 5 Vpp square wave drives the two halves of the ring in opposite directions,
so at 1 kHz all twelve look lit, and at 1 Hz you can see the halves take turns.

When the scope is showing the probes ("show me"), a change of WaveGen frequency keeps the trace readable:
a slow drive rolls across the screen, a fast one triggers on the WaveGen itself.
"""
from decimal import Decimal
import math
import re

from .intent import NUMBER, Intent, numeric
from .remote import plain, spoken_reading
from .scpi import BenchError, number

WORDS = (r"(?:the )?(?:(?:scope|oscilloscope)(?:'s)? )?(?:wave ?gen|built[- ]in (?:wave(?:form)? )?generator|"
         r"internal (?:wave(?:form)? )?generator|gen(?:erator)? out)|(?:the )?(?:scope|oscilloscope)(?:'s)? (?:wave(?:form)? )?(?:generator|gen)"
         r"|(?:the )?(?:internal )?wave(?:form)? generator (?:of|on|in|inside) (?:the )?(?:scope|oscilloscope)")
WAVEGEN = re.compile(rf"\b(?:{WORDS})\b")
FUNCTIONS = {"sine": "SIN", "sinusoid": "SIN", "square": "SQU", "ramp": "RAMP", "triangle": "RAMP", "pulse": "PULS",
             "noise": "NOIS", "dc": "DC"}
FUNCTION_NAMES = {"SIN": "sine", "SQU": "square", "RAMP": "ramp", "PULS": "pulse", "NOIS": "noise", "DC": "DC"}
LOADS = {"ONEM": "high impedance", "FIFT": "50 ohms"}
HERTZ = {"hz": 1, "hertz": 1, "khz": 1000, "kilohertz": 1000, "k": 1000, "mhz": 1000000, "megahertz": 1000000}
TOP_HZ = {"SIN": Decimal(20000000), "SQU": Decimal(10000000), "PULS": Decimal(10000000), "RAMP": Decimal(100000)}
SLOW_HZ = Decimal(5)            # below this the probe view rolls instead of triggering
ROLL_TIMEBASE = Decimal("0.5")  # 5 seconds across the screen: two and a half cycles at 1 Hz
# The LED ring: two groups of six, wired in opposite directions, on a 5 Vpp square wave.
LED_RING = (("function", "SQU"), ("frequency", Decimal(1000)), ("amplitude", Decimal(5)), ("offset", Decimal(0)),
            ("duty", Decimal(50)), ("load", "ONEM"), ("output", True))
NO_WAVEGEN = "This scope has no WaveGen output. It needs the WAVEGEN license."
ORDER = ("load", "function", "frequency", "duty", "amplitude", "offset", "output")

LED = r"(?:the )?(?:led ring|ring of leds|leds|led circle|led circuit|ring)"
ON_VERB = r"(?:turn on|switch on|light(?: up)?|start|drive|power(?: up)?|fire up)"
FREQ = rf"(?P<f>{NUMBER})\s*(?P<fu>hz|hertz|khz|kilohertz|mhz|megahertz)\b"


def hertz(match):
    return numeric(match["f"]) * HERTZ[match["fu"]]


def fields_in(spec):
    """'a 5 volt 1 kilohertz square wave with 0 offset' -> {'amplitude': 5, 'frequency': 1000, ...}, or None."""
    found, rest = {}, f" {spec} "

    def take(pattern, key, convert):
        nonlocal rest
        match = re.search(pattern, rest)
        if match:
            found[key] = convert(match)
            rest = rest[:match.start()] + " " + rest[match.end():]

    take(rf"(?:(?:an? |with (?:an? )?)?offset (?:of )?(?P<v>{NUMBER})\s*(?:volts?|v)?|(?P<v2>{NUMBER})\s*(?:volts?|v) offset)",
         "offset", lambda m: numeric(m["v"] or m["v2"]))
    take(FREQ, "frequency", hertz)
    take(rf"(?P<v>{NUMBER})\s*(?P<u>vpp|mvpp|volts? peak[- ]to[- ]peak|millivolts? peak[- ]to[- ]peak|volts?|v|millivolts?|mv)\b",
         "amplitude", lambda m: numeric(m["v"]) * (Decimal("0.001") if m["u"].startswith(("m",)) else 1))
    take(rf"(?P<v>{NUMBER})\s*(?:%|percent)(?: duty(?: cycle)?)?|duty(?: cycle)? (?:of )?(?P<v2>{NUMBER})\s*(?:%|percent)?",
         "duty", lambda m: numeric(m["v"] or m["v2"]))
    take(r"\b(?:high[- ]?(?:z|impedance)|hi[- ]?z|1 ?meg(?:ohm)?|one meg(?:ohm)?|50 ?ohms?|fifty ohms?)\b", "load",
         lambda m: "FIFT" if re.match(r"50|fifty", m.group(0)) else "ONEM")
    take(rf"\b(?P<w>{'|'.join(FUNCTIONS)})\b(?: wave(?:form)?)?", "function", lambda m: FUNCTIONS[m["w"]])
    take(r"\band (?:turn |switch )?(?:it |the output |its output )?on\b|\boutput on\b", "output", lambda m: True)
    leftover = re.sub(r"\b(?:a|an|the|to|at|of|with|and|wave|waveform|signal|output|load|frequency|amplitude|please|"
                      r"it|its|into|for|as|on)\b|[,.]", " ", rest).split()
    return found if found and not leftover else None


def parse_wavegen(text):
    """A WaveGen intent from a tidied sentence, or None. Never matches trigger settings ("trigger on the wavegen")."""
    if re.search(r"\btrigger", text):
        return None
    if re.fullmatch(rf"{ON_VERB} {LED}(?: up)?|{LED} on|(?:set up|setup) {LED}", text):
        return Intent("wavegen", LED_RING, target="led")
    said = " ".join(re.sub(r",|\blike\b", " ", text).split())     # "slow down to, like, 1 hertz"
    slow = re.fullmatch(rf"(?:(?:slow|speed|bring|turn|drop|take|put) (?:it|that|this|them|things|{LED}|{WORDS}|the drive)"
                        rf"(?: (?:down|up|back)){{0,2}}|(?:slow|speed) (?:down|up|back)(?: (?:down|up|back))?)"
                        rf"(?: (?:to|at))? {FREQ}", said)
    if slow:
        return Intent("wavegen", (("frequency", hertz(slow)),))
    if not WAVEGEN.search(text):
        return None
    words = " ".join(WAVEGEN.sub(" wavegen ", text).split())
    output = r"(?: output| signal)?"
    if re.fullmatch(rf"(?:(?:turn|switch|shut|flip) off|disable|stop|kill|cut) (?:the )?wavegen{output}"
                    rf"|(?:turn|switch|flip) (?:the )?wavegen{output} off|(?:the )?wavegen{output} off", words):
        return Intent("wavegen_off")
    if re.fullmatch(rf"(?:(?:turn|switch|flip) on|enable|start) (?:the )?wavegen{output}"
                    rf"|(?:turn|switch|flip) (?:the )?wavegen{output} on|(?:the )?wavegen{output} on", words):
        return Intent("wavegen", (("output", True),))
    if re.fullmatch(r"(?:(?:read|check|show me)(?: me)? (?:the )?wavegen(?: settings| status)?|what(?:'s| is) (?:the )?wavegen"
                    r"(?: doing| set to| putting out| settings)?|(?:the )?wavegen (?:settings|status))", words):
        return Intent("wavegen_read")
    match = re.fullmatch(r"(?:set|change|make|put|adjust|switch|turn|configure|program)(?: up)? (?:the )?wavegen(?:'s)?"
                         r"(?: (?P<field>frequency|amplitude|offset|duty cycle|duty|load|waveform|shape|function))?"
                         r"(?: (?:to|as|for|at|into))? (?P<spec>.+)", words)
    if match:
        found = fields_in(match["spec"])
        field = {"duty cycle": "duty", "waveform": "function", "shape": "function"}.get(match["field"], match["field"])
        if found and field and set(found) != {field}:
            if field == "amplitude" and set(found) == {"offset"}:       # "amplitude to 0 volts offset" is not a thing
                return None
            if field == "offset" and set(found) == {"amplitude"}:       # "offset to 1 volt"
                found = {"offset": found["amplitude"]}
            else:
                return None
        if found:
            return Intent("wavegen", tuple((key, found[key]) for key in ORDER if key in found))
    return None


def wavegen_phrases():
    """Router examples. Every line parses to a WaveGen intent."""
    return """\
Set the wavegen to 1 kilohertz
Set the wavegen to a 5 volt 1 kilohertz square wave
Set the wavegen amplitude to 5 volts
Set the wavegen offset to 0 volts
Set the wavegen duty cycle to 50 percent
Turn on the wavegen
Turn off the wavegen
Read the wavegen
Light the LED ring
Slow it down to 1 hertz"""


def nice_timebase(seconds):
    """The 1-2-5 timebase nearest to seconds per division."""
    seconds = float(seconds)
    exponent = math.floor(math.log10(seconds))
    best = min((m * 10 ** e for e in (exponent - 1, exponent, exponent + 1) for m in (1, 2, 5)),
               key=lambda value: abs(math.log10(value / seconds)))
    return Decimal(str(best)).normalize()


def change_words(fields, state=None):
    parts = []
    function = fields.get("function")
    if function:
        parts.append("DC" if function == "DC" else f"a {FUNCTION_NAMES[function]} wave")
    if "frequency" in fields:
        parts.append(spoken_reading(fields["frequency"], "hertz"))
    if "amplitude" in fields:
        parts.append(f"{plain(fields['amplitude'])} volts peak to peak")
    if "offset" in fields:
        parts.append(f"{plain(fields['offset'])} volt offset")
    if "duty" in fields:
        parts.append(f"{plain(fields['duty'])} percent duty cycle")
    if "load" in fields:
        parts.append(LOADS[fields["load"]])
    return parts


def describe_core(state):
    """'a 1 kilohertz square wave, 5 volts peak to peak, 0 volt offset, 50 percent duty, high impedance'"""
    name = FUNCTION_NAMES.get(state["function"], state["function"].lower())
    shape = "DC" if state["function"] == "DC" else f"a {spoken_reading(state['frequency'], 'hertz')} {name} wave"
    duty = f", {plain(state['duty'])} percent duty" if state["function"] == "SQU" and state.get("duty") is not None else ""
    return (f"{shape}, {plain(state['amplitude'])} volts peak to peak, {plain(state['offset'])} volt offset{duty}, "
            f"{LOADS.get(state['load'], state['load'])}")


def describe_state(state):
    return f"The wavegen is {describe_core(state)}, output {'on' if state['output'] else 'off'}."


def check(state):
    """The WaveGen's own limits, so a bad value is caught in the readback, not on the instrument."""
    high_z = state["load"] == "ONEM"
    top = TOP_HZ.get(state["function"])
    if top and not Decimal("0.1") <= state["frequency"] <= top:
        raise BenchError(f"Use a {FUNCTION_NAMES[state['function']]} frequency from 0.1 hertz to {spoken_reading(top, 'hertz')}.")
    low, high = (Decimal("0.02"), Decimal(10)) if high_z else (Decimal("0.01"), Decimal(5))
    if state["function"] != "DC" and not low <= state["amplitude"] <= high:
        raise BenchError(f"Use a wavegen amplitude from {plain(low * 1000)} millivolts to {plain(high)} volts peak to peak.")
    limit = Decimal(5) if high_z else Decimal("2.5")
    swing = abs(state["offset"]) + (0 if state["function"] == "DC" else state["amplitude"] / 2)
    if swing > limit:
        raise BenchError(f"The wavegen can swing only {plain(limit)} volts either side of zero at this load. "
                         f"Lower the amplitude or the offset.")
    if state["function"] == "SQU" and state.get("duty") is not None and not 20 <= state["duty"] <= 80:
        raise BenchError("Use a square-wave duty cycle from 20 to 80 percent.")


class WaveGenControls:
    """The scope's WaveGen, mixed into Bench. Callers confirm changes first; output off is instant."""

    def wavegen_available(self):
        generation = self.device_generation("scope")
        known = getattr(self, "_wavegen_license", None)
        if known and known[0] == generation:
            return known[1]
        found = False
        with self.quietly():
            try:
                options = self.query("scope", "*OPT?").upper()
                found = "WAVEGEN" in options or "WGEN" in options
                if not found:
                    reply = self.query("scope", ":WGEN:OUTP?").strip()
                    code = self.query("scope", ":SYST:ERR?").partition(",")[0].strip()
                    found = reply in {"0", "1"} and code in {"0", "+0"}
            except (BenchError, OSError):
                found = False
        self._wavegen_license = (generation, found)
        return found

    def wavegen_state(self):
        self.require("scope")
        if not self.wavegen_available():
            raise BenchError(NO_WAVEGEN)
        with self.quietly():
            q = lambda header: self.query("scope", header + "?").strip().strip('"')
            reply = q(":WGEN:FUNC").upper()
            function = next((token for token in FUNCTION_NAMES if reply.startswith(token)), reply)
            state = {"function": function, "frequency": number(q(":WGEN:FREQ")), "amplitude": number(q(":WGEN:VOLT")),
                     "offset": number(q(":WGEN:VOLT:OFFS")), "output": q(":WGEN:OUTP") in {"1", "ON"},
                     "load": "FIFT" if q(":WGEN:OUTP:LOAD").upper().startswith("FIFT") else "ONEM",
                     "duty": number(q(":WGEN:FUNC:SQU:DCYC")) if function == "SQU" else None}
        self.wavegen_last = state
        return state

    def wavegen_running(self):
        """The WaveGen frequency while its output is on, else None. Quiet, and never raises."""
        try:
            if "scope" not in self.resources or not self.wavegen_available():
                return None
            state = self.wavegen_state()
        except (BenchError, OSError):
            return None
        return state["frequency"] if state["output"] else None

    def wavegen_target(self, intent):
        state = self.wavegen_state()
        fields = dict(intent.value)
        target = {**state, **fields}
        if target["function"] == "SQU" and target.get("duty") is None:
            target["duty"] = Decimal(50)
        check(target)
        changed = {key: value for key, value in fields.items() if state.get(key) != value}
        return state, target, changed

    def wavegen_proposal(self, intent, short=False):
        """The readback before a yes, or (None, state text) when nothing would change."""
        state, target, changed = self.wavegen_target(intent)
        if not changed:
            return None, describe_state(state)
        output = "on" if target["output"] else "off"
        if intent.target == "led":
            if short:
                return f"LED ring drive: {describe_core(target)}, output on. Confirm?", None
            return f"Set the wavegen to {describe_core(target)}, and turn its output on. Confirm this change.", None
        parts = change_words(changed)
        if short:
            if set(changed) == {"frequency"}:
                return f"{parts[0][0].upper()}{parts[0][1:]}. Confirm?", None
            if set(changed) == {"output"}:
                return f"Wavegen on: {describe_core(target)}. Confirm?", None
            return f"Wavegen: {', '.join(parts)}, output {output}. Confirm?", None
        if set(changed) == {"output"}:
            return f"Turn the wavegen output on: {describe_core(target)}. Confirm this change.", None
        stays = "turns on" if changed.get("output") else f"stays {output}"
        return f"Set the wavegen to {', '.join(parts)}. Its output {stays}. Confirm this change.", None

    def wavegen_apply(self, intent):
        state, target, changed = self.wavegen_target(intent)
        self.scope_clear()
        for key in ORDER:
            if key not in changed and not (key == "duty" and "function" in changed and target["function"] == "SQU"):
                continue
            if key == "amplitude" and "offset" in changed and target["amplitude"] > state["amplitude"]:
                continue                                         # widen the swing after the offset has moved
            self.wavegen_write(key, target)
            if key == "offset" and "amplitude" in changed and target["amplitude"] > state["amplitude"]:
                self.wavegen_write("amplitude", target)
        self.scope_errors()
        actual = self.wavegen_state()
        self.journal.add("bridge", "ACTION", describe_state(actual))
        self.wavegen_view(actual)
        if set(changed) == {"frequency"}:
            text = f"The wavegen is at {spoken_reading(actual['frequency'], 'hertz')}."
        else:
            text = describe_state(actual)
        if "frequency" in changed and abs(actual["frequency"] - target["frequency"]) > target["frequency"] / 1000:
            text += " That's the closest frequency the wavegen allows."
        return text

    def wavegen_write(self, key, target):
        value = target[key]
        if key == "output":
            command = f":WGEN:OUTP {1 if value else 0}"
        elif key == "load":
            command = f":WGEN:OUTP:LOAD {'FIFTy' if value == 'FIFT' else 'ONEMeg'}"
        elif key == "function":
            command = f":WGEN:FUNC {value}"
        else:
            header = {"frequency": ":WGEN:FREQ", "duty": ":WGEN:FUNC:SQU:DCYC", "amplitude": ":WGEN:VOLT",
                      "offset": ":WGEN:VOLT:OFFS"}[key]
            command = f"{header} {plain(value)}"
        self.write("scope", command)

    def wavegen_off(self, intent=None):
        self.require("scope")
        self.write("scope", ":WGEN:OUTP 0")
        return "Wavegen output is off."

    def wavegen_read(self, intent=None):
        return describe_state(self.wavegen_state())

    def wavegen_view(self, state):
        """While the scope shows the probes, keep the drive readable: roll when it's slow, trigger on it when it's fast."""
        if not getattr(self, "probe_view", False) or not state["output"]:
            return
        with self.orb_own():
            if state["frequency"] < SLOW_HZ:
                self.put("timebase", ROLL_TIMEBASE)
                self.put("time_mode", "ROLL")
            else:
                self.put("time_mode", "MAIN")
                self.put("timebase", nice_timebase(Decimal("0.2") / state["frequency"]))
                self.put("trigger_source", "WGEN")
                self.put("trigger_sweep", "NORM")
            self.write("scope", ":RUN")
