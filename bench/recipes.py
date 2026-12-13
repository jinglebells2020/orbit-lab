"""Scope and generator working together: fit the scope to the generator, capture a burst, sweep a frequency response.

Scope settings change only what the scope shows, so fitting runs right away. A frequency response drives the
generator output, so it is read back and waits for a yes like every generator change.
"""
from decimal import Decimal
import math
import re
import time

from .generator import HERTZ
from .intent import FACTOR, GEN, Intent
from .remote import plain, spoken_reading
from .scope import NO_RESULT, NUM, SETTINGS, amount
from .scpi import BenchError, enabled, number
from .scopeorb import orb_phrases, parse_orb

STEPS = (Decimal(1), Decimal(2), Decimal(5))
SETTLE = 0.35                 # seconds for the scope to take a fresh capture after a change (hardware only)
MAX_POINTS = 31
SCOPE_INPUT_OHMS = "1 megohm"


def nice_up(value):
    """The smallest 1-2-5 step at or above value: 0.13 -> 0.2, 3 -> 5, 7 -> 10."""
    value = Decimal(value)
    if value <= 0:
        return Decimal(1)
    exponent = math.floor(math.log10(float(value)))
    for decade in (exponent, exponent + 1):
        for step in STEPS:
            candidate = step * Decimal(10) ** decade
            if candidate >= value * Decimal("0.999"):
                return candidate.normalize()
    return (Decimal(10) ** (exponent + 1)).normalize()


def log_points(start, stop, count):
    if count < 2 or start == stop:
        return [start]
    ratio = (float(stop) / float(start)) ** (1 / (count - 1))
    return [Decimal(f"{float(start) * ratio ** index:.4g}") for index in range(count)]


def _hertz(text):
    match = re.fullmatch(rf"{NUM}\s*{HERTZ}", text.strip())
    if not match:
        return None
    unit = "khz" if match["unit"] == "k" else match["unit"]
    return amount(match["number"]) * FACTOR.get(unit, 1)


GEN_WORDS = rf"(?:the )?(?:{GEN})(?:'s)?(?: (?:channel |ch ?)?(?P<ch>1|2|one|two))?(?: output| signal| waveform)?"
SHOW = r"(?:show(?: me)?|fit|display|put|get|frame|set ?up(?: the scope for)?|scope|look at|zoom (?:in )?on)"


def parse_recipe(text):
    """A scope + generator recipe from a tidied sentence, or None."""
    text = text.strip(" .?!").replace("’", "'")
    orb = parse_orb(text)
    if orb:
        return orb
    channel = lambda match: {"1": 1, "one": 1, "2": 2, "two": 2}.get(match["ch"] or "")
    match = (re.fullmatch(rf"{SHOW} {GEN_WORDS}(?: (?:properly|nicely|on (?:the )?(?:scope|screen)|on screen))*", text)
             or re.fullmatch(rf"(?:fit|set ?up|adjust|match|tune) (?:the )?scope (?:to|for|on) {GEN_WORDS}", text)
             or re.fullmatch(rf"(?:make|get) {GEN_WORDS} (?:fit|show up) on (?:the )?(?:scope|screen)", text))
    if match:
        return Intent("scope_fit", channel=channel(match))
    match = (re.fullmatch(rf"(?:capture|catch|grab|show me|freeze)(?: a| one| the)? (?:single )?burst(?: on (?:the )?scope)?(?: (?:from|on) {GEN_WORDS})?", text)
             or re.fullmatch(rf"(?:fire|send|trigger)(?: a| one)? burst and (?:capture|catch|grab|freeze) it", text))
    if match:
        return Intent("burst_capture", channel=channel(match) if "ch" in match.re.groupindex else None)
    response = (r"(?:(?:measure|sweep|run|do|take|get|plot|show me|characteri[sz]e)(?: the| a| an| me a)? )?"
                r"(?:frequency response|bode(?: plot)?|response curve|gain (?:vs|versus) frequency|filter response|"
                r"(?:my |the )?(?:filter|amplifier|amp|circuit)(?:'s)?(?: frequency)? response)")
    match = re.fullmatch(rf"{response}(?: of (?:my |the )?(?:filter|amplifier|amp|circuit))?"
                         r"(?: (?:from|between) (?P<start>.+?) (?:to|and) (?P<stop>.+?))?(?: (?:with|in|using) (?P<n>\d+) (?:points|steps))?", text)
    if not match:
        match = re.fullmatch(r"(?:sweep|characteri[sz]e) (?:my |the )?(?:filter|amplifier|amp|circuit)"
                             r"(?: (?:from|between) (?P<start>.+?) (?:to|and) (?P<stop>.+?))?(?: (?:with|in|using) (?P<n>\d+) (?:points|steps))?", text)
    if match:
        start = _hertz(match["start"]) if match["start"] else None
        stop = _hertz(match["stop"]) if match["stop"] else None
        if match["start"] and (start is None or stop is None):
            return None
        points = Decimal(match["n"]) if match["n"] else None
        return Intent("freq_response", (start, stop, points), None, None)
    return None


def recipe_phrases():
    """Router examples. Every line parses to a recipe intent."""
    return """\
Show generator channel 1 on the scope
Capture a burst
Measure the frequency response from 100 hertz to 100 kilohertz
Measure the frequency response from 1 kilohertz to 1 megahertz with 21 points
""" + orb_phrases()


def response_plan(intent):
    start, stop, points = intent.value
    start, stop = start or Decimal(100), stop or Decimal(100000)
    if start > stop:
        start, stop = stop, start
    decades = max(math.log10(float(stop / start)), 0.1)
    count = int(points) if points else min(MAX_POINTS, max(5, round(decades * 5) + 1))
    return start, stop, max(2, min(count, MAX_POINTS))


class Recipes:
    """Bench methods that use the scope and the generator together. Mixed into Bench."""

    def settle(self):
        if self.hardware:
            time.sleep(SETTLE)

    def scope_number(self, item, sources):
        if self.scope_waiting():
            return None
        try:
            value = number(self.query("scope", f":MEAS:{item}? {sources}"))
        except BenchError:
            return None
        return None if abs(value) >= NO_RESULT else value

    def put(self, key, value, channel=None):
        """One scope setting, clamped to what the scope takes. Returns the value set."""
        setting = SETTINGS[key]
        if setting.kind == "number":
            value = min(max(Decimal(value), setting.low), setting.high)
        self.scope_set(Intent("scope_set", value, channel, key))
        return value

    def generator_levels(self, channel):
        """(high, low) volts the generator puts out into its load setting."""
        q = lambda command: number(self.query("generator", f"SOUR{channel}:{command}?"))
        return q("VOLT:HIGH"), q("VOLT:LOW")

    def generator_mode(self, channel):
        q = lambda command: self.query("generator", f"SOUR{channel}:{command}?")
        burst = enabled(q("BURS:STAT"))
        sweep = enabled(q("SWE:STAT"))
        return {
            "burst": burst, "sweep": sweep,
            "cycles": number(q("BURS:NCYC")) if burst else None,
            "burst_period": number(q("BURS:INT:PER")) if burst else None,
            "sweep_time": number(q("SWE:TIME")) if sweep else None,
            "sweep_start": number(q("FREQ:STAR")) if sweep else None,
        }

    def find_generator_on_scope(self, channel, state):
        """(scope channel, how we know). Wiring first; then a displayed channel at the generator's frequency."""
        wired = self.wiring.generator_channel_on_scope(channel)
        if wired:
            return wired, "wiring"
        if state["output"] and state["waveform"] != "NOIS":
            for candidate in range(1, self.scope_profile().get("channels", 4) + 1):
                if not self.scope_read_setting(SETTINGS["display"], candidate):
                    continue
                seen = self.scope_number("FREQ", f"CHAN{candidate}")
                if seen and abs(seen - state["frequency"]) <= state["frequency"] / 50:
                    self.wiring.connect(f"generator {channel}", f"CHAN{candidate}")
                    return candidate, "found"
        return self.scope_profile().get("channel", 1), "assumed"

    def scope_fit(self, intent):
        """Fit the scope to the generator signal: timebase, volts per division, offset and trigger."""
        self.revalidate("scope")
        self.revalidate("generator")
        if not self.infiniivision():
            raise BenchError("Fitting needs the InfiniiVision scope.")
        generator = self.generator_channel(intent.channel)
        state = self.generator_snapshot(generator)
        mode = self.generator_mode(generator)
        scope, how = self.find_generator_on_scope(generator, state)
        high, low = self.generator_levels(generator)
        factor = Decimal(2) if state["load"] != "INF" else Decimal(1)   # a 50 ohm setting into the scope's 1 megohm doubles
        high, low = high * factor, low * factor
        span = high - low
        probe = self.scope_read_setting(SETTINGS["probe"], scope)
        frequency = state["frequency"]

        self.scope_clear()
        if self.scope_single or not int(number(self.query("scope", ":OPER:COND?"))) & 8:
            self.scope_action(Intent("scope_action", target="run"))   # a fit means a live view, not a frozen capture
        self.put("display", "1", scope)
        if self.scope_read_setting(SETTINGS["time_mode"]).upper() != "MAIN":
            self.put("time_mode", "MAIN")       # XY (the orb) or roll mode refuses a fitted timebase
        if mode["sweep"]:
            timebase = nice_up(mode["sweep_time"] / 10)
        elif mode["burst"] and mode["cycles"]:
            timebase = nice_up(mode["cycles"] / frequency * Decimal("1.3") / 10)
        elif state["waveform"] == "NOIS":
            timebase = self.scope_read_setting(SETTINGS["timebase"])
        else:
            timebase = nice_up(Decimal(3) / frequency / 10)
        timebase = self.put("timebase", timebase)
        expected = span
        known = self.seen_gain.get(scope)
        corrected = bool(known and known[:2] == (probe, factor))
        if corrected:
            # The last fit on this channel saw a different size (say a 10:1 probe setting on a cable). Until the probe
            # or load setting changes, frame what the scope will really show.
            high, low, span = high * known[2], low * known[2], span * known[2]
        scale = nice_up(span / 6) if span > 0 else nice_up(max(abs(high), Decimal("0.01")) / 3)
        scale = min(max(scale, Decimal("0.001") * probe), Decimal(5) * probe)
        scale = self.put("scale", scale, scope)
        middle = (high + low) / 2
        self.put("offset", middle, scope)

        trigger_now = self.scope_read_setting(SETTINGS["trigger_source"])
        sync_on = enabled(self.query("generator", "OUTP:SYNC?"))
        external = trigger_now.startswith("EXT") and sync_on
        if external:
            trigger_text = "the generator sync on EXT TRIG"
        else:
            self.put("trigger_source", f"CHAN{scope}")
            self.put("trigger_level", middle)
            self.put("trigger_slope", "POS")
            trigger_text = f"channel {scope} at {spoken_reading(middle, 'volts')}"
        if mode["burst"] or mode["sweep"]:
            self.put("trigger_sweep", "NORM")    # wait for each burst or sweep instead of free running

        live = state["output"] and state["waveform"] != "NOIS" and not (mode["burst"] or mode["sweep"])
        if how == "assumed" and live:
            # Now that the timebase fits, the frequency tells whether the guess was right.
            self.settle()
            seen = self.scope_number("FREQ", f"CHAN{scope}")
            if seen and abs(seen - frequency) <= frequency / 50:
                self.wiring.connect(f"generator {generator}", f"CHAN{scope}")
                how = "found"
        where = {"wiring": "", "found": f" I found the generator on channel {scope} and I'll remember that.",
                 "assumed": f" I assumed the generator is on channel {scope}; if not, tell me which channel it's wired to."}[how]
        text = (f"Scope fit to generator channel {generator}: {spoken_reading(timebase, 'seconds per division')}, "
                f"{spoken_reading(scale, 'volts per division')} on channel {scope}, trigger on {trigger_text}.{where}")
        notes = []
        if factor == 2:
            notes.append(f"The generator is set for a 50 ohm load. Into the scope's {SCOPE_INPUT_OHMS} input it doubles, "
                         f"so I fit {spoken_reading(span, 'volts peak to peak')}.")
        if corrected and not live:
            notes.append(f"Channel {scope} showed {plain(known[2].quantize(Decimal('0.1')))} times the expected size last time, "
                         "so I framed it for that.")
        if live and expected > 0:
            notes.append(self.check_amplitude(scope, expected, probe, factor))
        elif not state["output"]:
            notes.append("The generator output is off, so the screen stays flat until you turn it on.")
        return " ".join([text, *filter(None, notes)])

    def check_amplitude(self, scope, expected, probe, factor):
        """Compare what the scope sees with what the generator is set to, and name the likely cause of a mismatch."""
        self.settle()
        seen = self.scope_number("VPP", f"CHAN{scope}")
        if seen is None:
            # Clipped or missing: zoom out once and look again.
            scale = self.scope_read_setting(SETTINGS["scale"], scope)
            self.put("scale", nice_up(scale * 5), scope)
            self.settle()
            seen = self.scope_number("VPP", f"CHAN{scope}")
        if seen is None:
            return (f"I can't see the generator signal on channel {scope}. Check the cable, "
                    "or tell me which channel the generator is wired to.")
        ratio = seen / expected
        spoken = spoken_reading(seen, "volts peak to peak")
        if Decimal("0.85") <= ratio <= Decimal("1.15"):
            self.seen_gain.pop(scope, None)
            return f"The scope sees {spoken}, as expected."
        self.seen_gain[scope] = (probe, factor, ratio)
        # Refit the screen to what is really there, then explain.
        refit = self.put("scale", min(max(nice_up(seen / 6), Decimal("0.001") * probe), Decimal(5) * probe), scope)
        spoken += f", so I set {spoken_reading(refit, 'volts per division')} to keep it on screen"
        cause = None
        if Decimal("8") <= ratio <= Decimal("12"):
            cause = (f"channel {scope} probe is set to {plain(probe)} to 1. With a BNC cable or a 1x probe, "
                     f"say set channel {scope} probe to 1.") if probe >= 10 else None
        elif Decimal("0.08") <= ratio <= Decimal("0.12"):
            cause = f"that looks like a 10x probe with channel {scope} set to {plain(probe)} to 1. Say set channel {scope} probe to 10."
        elif Decimal("0.4") <= ratio <= Decimal("0.6") and factor == 1:
            cause = ("something loads the generator with 50 ohms, like a terminator or a 50 ohm input. "
                     "If that's right, say set generator load to 50 ohms.")
        elif Decimal("1.7") <= ratio <= Decimal("2.3") and factor == 1:
            cause = "check the probe setting and the generator load setting."
        text = f"I expected {spoken_reading(expected, 'volts peak to peak')}, but the scope sees {spoken}."
        return f"{text} Likely {cause}" if cause else f"{text} Check the wiring, the probe setting and what the circuit does to the signal."

    def captured(self, seconds):
        """Wait up to seconds for an armed single capture to complete (the run bit clears)."""
        deadline = time.monotonic() + (seconds if self.hardware else 0)
        while True:
            if not int(number(self.query("scope", ":OPER:COND?"))) & 8:
                self.scope_single = False
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.1)

    def fire_single(self, generator, fire, wait):
        """Arm one capture, fire one burst if we trigger the generator, and wait for it."""
        self.scope_action(Intent("scope_action", target="single"))
        if fire:
            self.settle()
            self.write("generator", f"TRIG{generator}")
            self.verify_error_queue("generator")
        return self.captured(wait)

    def burst_capture(self, intent):
        """Arm a single capture, fire one burst if the generator waits for a manual trigger, and report it."""
        self.revalidate("scope")
        self.revalidate("generator")
        generator = self.generator_channel(intent.channel)
        mode = self.generator_mode(generator)
        if not mode["burst"]:
            raise BenchError(f"Generator channel {generator} burst is off. Say turn on burst first.")
        state = self.generator_snapshot(generator)
        if not state["output"]:
            raise BenchError(f"Generator channel {generator} output is off, so there's no burst to catch. Turn it on first.")
        scope, _ = self.find_generator_on_scope(generator, state)
        self.scope_fit(Intent("scope_fit", channel=generator))
        source = self.query("generator", f"TRIG{generator}:SOUR?").strip().upper()
        fire = source.startswith("BUS")
        burst_length = float(mode["cycles"] / state["frequency"]) if mode["cycles"] else 0.0
        wait = min(burst_length + SETTLE + (0 if fire else float(mode["burst_period"] or 0) * 2), 3.0)
        external = self.scope_read_setting(SETTINGS["trigger_source"]).startswith("EXT")
        caught = self.fire_single(generator, fire, wait)
        how = ""
        if not caught and external:
            # Nothing on EXT TRIG: trigger on the burst itself, a quarter of the way up, and try once more.
            high, low = self.generator_levels(generator)
            factor = Decimal(2) if state["load"] != "INF" else Decimal(1)
            level = ((high + low) / 2 + (high - low) / 4) * factor
            self.put("trigger_source", f"CHAN{scope}")
            self.put("trigger_level", level)
            caught = self.fire_single(generator, fire, wait)
            how = (f" Nothing arrived on EXT TRIG, so I triggered on channel {scope} instead. "
                   "Check the cable from the generator's Sync connector to EXT TRIG.")
        cycles = f"{plain(mode['cycles'])} cycle" + ("s" if mode["cycles"] != 1 else "")
        if not caught:
            # A scope left armed blocks every measurement until it triggers, so don't leave it waiting.
            self.scope_action(Intent("scope_action", target="stop"))
            hint = ("The generator waits for a signal on its own trigger input." if source.startswith("EXT")
                    else "Check the scope trigger level and the wiring.")
            return f"The scope didn't catch a burst on channel {scope}, so I stopped it. {hint}"
        return (f"Captured one burst on channel {scope}: {cycles} at {spoken_reading(state['frequency'], 'hertz')}"
                f"{', fired by me' if fire else ''}.{how} The scope is stopped; say run scope to go live again.")

    def response_channels(self):
        output = self.wiring.channel_of("circuit output")
        if not output:
            raise BenchError("Which scope channel sees your circuit's output? Say, for example: channel 2 is my filter output.")
        reference = self.wiring.channel_of("circuit input") or self.wiring.channel_of("generator 1")
        if reference == output:
            reference = None
        return reference, output

    def response_proposal(self, intent):
        """Checks before the yes. Returns the readback text."""
        self.revalidate("generator")
        self.revalidate("scope")
        start, stop, count = response_plan(intent)
        reference, output = self.response_channels()
        state = self.generator_snapshot(1)
        if self.profiles["generator"].get("channels", 1) == 2 and enabled(self.query("generator", "OUTP2?")):
            raise BenchError("Turn generator channel 2 off first; the sweep drives channel 1 alone.")
        mode = self.generator_mode(1)
        if mode["burst"] or mode["sweep"]:
            raise BenchError("Turn generator burst and sweep off first; the response sweep steps the frequency itself.")
        if state["waveform"] != "SIN":
            raise BenchError("A frequency response needs a sine wave. Set the generator waveform to sine first.")
        self.generator_enable_check({**state, "frequency": stop})
        seconds = round(count * (1.2 if self.hardware else 0))
        reference_text = f"channel {reference} as the input" if reference else "the generator setting as the input"
        return (f"Measure the frequency response from {spoken_reading(start, 'hertz')} to {spoken_reading(stop, 'hertz')}, "
                f"{count} points, at {spoken_reading(state['amplitude'], 'volts peak to peak')}. Generator channel 1 output "
                f"is on during the sweep, then goes back {'on' if state['output'] else 'off'} at "
                f"{spoken_reading(state['frequency'], 'hertz')}. The scope reads {reference_text} and channel {output} as the output"
                f"{f', about {seconds} seconds' if seconds else ''}. Confirm this change.")

    def freq_response(self, intent):
        """Step the generator frequency, read the scope at each point, save a CSV and summarize the curve."""
        self.revalidate("generator")
        self.revalidate("scope")
        start, stop, count = response_plan(intent)
        reference, output = self.response_channels()
        before = self.generator_snapshot(1)
        self.generator_enable_check({**before, "frequency": stop})
        factor = Decimal(2) if before["load"] != "INF" else Decimal(1)
        source_vpp = before["amplitude"] * factor
        rows = []
        self.scope_clear()
        for channel in filter(None, (reference, output)):
            self.put("display", "1", channel)
            self.put("offset", before["offset"] * factor, channel)
        if reference:
            self.put("scale", nice_up(source_vpp / 6), reference)
        out_scale = self.put("scale", nice_up(source_vpp / 6), output)
        self.put("trigger_source", f"CHAN{reference}" if reference else f"CHAN{output}")
        self.put("trigger_level", before["offset"] * factor)
        self.put("trigger_sweep", "AUTO")
        self.write("generator", "*CLS")
        try:
            if not before["output"]:
                self.write("generator", "OUTP1 ON")
            for frequency in log_points(start, stop, count):
                self.write("generator", f"SOUR1:FREQ {plain(frequency)}")
                self.put("timebase", nice_up(Decimal(3) / frequency / 10))
                self.settle()
                vin = self.scope_number("VPP", f"CHAN{reference}") if reference else source_vpp
                vout = None
                for _ in range(3):
                    vout = self.scope_number("VPP", f"CHAN{output}")
                    if vout is None:                                   # clipped or lost: zoom out
                        out_scale = self.put("scale", nice_up(out_scale * 5), output)
                    elif vout < out_scale * 2 and out_scale > Decimal("0.001"):   # tiny: zoom in
                        out_scale = self.put("scale", nice_up(vout / 6), output)
                    else:
                        break
                    self.settle()
                phase = self.scope_number("PHAS", f"CHAN{output},CHAN{reference}") if reference else None
                gain = (Decimal(20) * Decimal(math.log10(float(vout / vin)))) if vout and vin else None
                rows.append((frequency, vin, vout, gain, phase))
        finally:
            self.write("generator", f"SOUR1:FREQ {plain(before['frequency'])}")
            self.write("generator", f"OUTP1 {'ON' if before['output'] else 'OFF'}")
            self.verify_error_queue("generator")
        csv = "frequency_hz,input_vpp,output_vpp,gain_db,phase_deg\n" + "".join(
            ",".join("" if value is None else f"{float(value):.6g}" for value in row) + "\n" for row in rows)
        name = self.captures.save("frequency-response", "csv", csv.encode())
        self.journal.add("bridge", "ACTION", f"Frequency response saved: {name}")
        self.last_response = rows
        return summarize_response(rows, name if self.captures.folder else None)


def signed(value, unit, digits=1):
    """Spoken signed number: -40.0 -> 'minus 40 dB', 0.04 -> '0 dB'."""
    value = round(float(value), digits)
    value = 0.0 if value == 0 else value
    return f"{'minus ' if value < 0 else ''}{abs(value):g} {unit}"


def summarize_response(rows, name=None):
    points = [(float(f), float(g)) for f, _, _, g, _ in rows if g is not None]
    if not points:
        return "I couldn't read the output at any frequency. Check the wiring and that the circuit is powered."
    first_f, first_g = points[0]
    last_f, last_g = points[-1]
    parts = [f"Gain is {signed(first_g, 'dB')} at {spoken_reading(Decimal(f'{first_f:.4g}'), 'hertz')} "
             f"and {signed(last_g, 'dB')} at {spoken_reading(Decimal(f'{last_f:.4g}'), 'hertz')}."]
    peak_f, peak_g = max(points, key=lambda point: point[1])
    if peak_g > first_g + 1 and peak_f != last_f:
        parts.append(f"It peaks at {signed(peak_g, 'dB')} near {spoken_reading(Decimal(f'{peak_f:.3g}'), 'hertz')}.")
    reference = max(first_g, peak_g) if peak_f == first_f else first_g
    for (f1, g1), (f2, g2) in zip(points, points[1:]):
        if g1 >= reference - 3 > g2 or g1 <= reference - 3 < g2:
            corner = 10 ** (math.log10(f1) + (reference - 3 - g1) / (g2 - g1) * (math.log10(f2) - math.log10(f1)))
            kind = "falls" if g2 < g1 else "rises"
            parts.append(f"It {kind} through minus 3 dB near {spoken_reading(Decimal(f'{corner:.3g}'), 'hertz')}.")
            break
    tail = [point for point in points if point[0] >= last_f / 10]
    if len(tail) >= 2 and tail[-1][0] > tail[0][0]:
        slope = (tail[-1][1] - tail[0][1]) / math.log10(tail[-1][0] / tail[0][0])
        if abs(slope) >= 6:
            parts.append(f"The last decade slopes about {signed(slope, 'dB', 0)} per decade.")
    phases = [float(p) for *_, p in rows if p is not None]
    if phases:
        parts.append(f"Phase goes from {signed(phases[0], 'degrees', 0)} to {signed(phases[-1], 'degrees', 0)}.")
    if name:
        parts.append(f"Saved {name}.")
    return " ".join(parts)
