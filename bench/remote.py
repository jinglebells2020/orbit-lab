"""Allowlisted SCPI operations beyond the primary DC supply."""
from decimal import Decimal
import re

from .scpi import BenchError, enabled, number

GENERATOR_WRITES = {"frequency", "gen_wave", "gen_amplitude", "gen_offset", "gen_load", "gen_on", "gen_set"}
SCOPE_WRITES = {"scope_timebase", "scope_scale", "scope_trigger", "scope_coupling", "scope_run"}
DMM_MODELS = {"34460A", "34461A", "34465A", "34470A"}
DMM_UNITS = {"VOLT:DC": "volts DC", "VOLT:AC": "volts AC", "RES": "ohms", "FREQ": "hertz",
             "CURR:DC": "amps DC", "CURR:AC": "amps AC"}
DMM_MODE_NAMES = {"VOLT:DC": "DC voltage", "VOLT:AC": "AC voltage", "RES": "resistance", "FREQ": "frequency",
                  "CURR:DC": "DC current", "CURR:AC": "AC current"}
WAVE_NAMES = {"SIN": "sine", "SQU": "square", "TRI": "triangle", "RAMP": "ramp", "PULS": "pulse", "NOIS": "noise"}
SCOPE_MEASUREMENTS = {"FREQUENCY": ("frequency", "hertz"), "PK2PK": ("peak to peak", "volts"),
                      "PERIOD": ("period", "seconds"), "CRMS": ("RMS", "volts"), "MEAN": ("mean", "volts")}
# Default remote-enable limits. A profile can narrow them with max_output_peak_volts and max_output_hz.
MAX_GENERATOR_PEAK = Decimal(10)
TWO_CHANNEL_MODELS = {"33510B", "33512B", "33520B", "33522B"}
# Modulation the voice cannot set up. Burst and sweep it can, so those are allowed at enable.
GEN_MODE_QUERIES = ("AM", "FM", "PM", "FSK", "BPSK", "PWM", "SUM")


def scalar(reply):
    """Tektronix can return either a bare value or a SCPI header and value."""
    reply = reply.strip()
    if reply.startswith(":"):
        return reply.partition(" ")[2].strip()
    return reply


def plain(value):
    return format(value.normalize(), "f") if isinstance(value, Decimal) else str(value)


SI_PREFIXES = ((Decimal("1e6"), "mega"), (Decimal("1e3"), "kilo"), (Decimal(1), ""),
               (Decimal("1e-3"), "milli"), (Decimal("1e-6"), "micro"), (Decimal("1e-9"), "nano"))
OVERLOAD = Decimal("9.9e37")


def spoken_reading(value, unit, digits=5):
    """A measured value for speech and display, never for SCPI: 68.318 microvolts DC.

    A 34460A returns up to 12 digits. Reading all of them aloud hides the value.
    """
    if abs(value) >= OVERLOAD:
        return "overload"
    if value == 0:
        return f"0 {unit}"
    base, _, rest = unit.partition(" ")
    magnitude = abs(value)
    scale, prefix = next(((s, p) for s, p in SI_PREFIXES if magnitude >= s), SI_PREFIXES[-1])
    scaled = value / scale
    scaled = scaled.quantize(Decimal(1).scaleb(scaled.adjusted() - digits + 1))
    word = {"kiloohms": "kilohms", "megaohms": "megohms"}.get(prefix + base, prefix + base)
    return f"{plain(scaled)} {word}" + (f" {rest}" if rest else "")


def generator_load(reply):
    reply = reply.upper()
    if reply in {"INF", "INFINITY", "INFINITE"} or re.fullmatch(r"\+?9\.9[0-9]*E\+?3[78]", reply):
        return "INF"
    load = number(reply)
    if load >= Decimal("1e6"):
        return "INF"
    return plain(load)


def load_name(value):
    return "high impedance" if value == "INF" else f"{value} ohms"


class RemoteInstruments:
    def require(self, device):
        if device not in self.resources:
            raise BenchError(f"The {device} instrument is not configured.")

    def generator_channel(self, channel):
        self.require("generator")
        channels = self.profiles["generator"]["channels"]
        channel = channel or 1
        if not 1 <= channel <= channels:
            raise BenchError(f"The generator has {channels} available channel{'s' if channels != 1 else ''}.")
        return channel

    def generator_snapshot(self, channel=1):
        source = f"SOUR{channel}"
        output = f"OUTP{channel}"
        q = lambda command: self.query("generator", command)
        return {
            "channel": channel, "output": enabled(q(f"{output}?")),
            "frequency": number(q(f"{source}:FREQ?")), "waveform": q(f"{source}:FUNC?").upper(),
            "unit": q(f"{source}:VOLT:UNIT?").upper(), "amplitude": number(q(f"{source}:VOLT?")),
            "offset": number(q(f"{source}:VOLT:OFFS?")), "load": generator_load(q(f"{output}:LOAD?")),
        }

    def generator_proposal(self, intent):
        channel = self.generator_channel(intent.channel)
        if "generator" in self.remote_faults:
            raise BenchError("Generator writes are locked. Check the front panel and restart the bridge.")
        current = self.generator_snapshot(channel)
        profile = self.profiles["generator"]
        if profile["channels"] == 2:
            current["other_output"] = enabled(self.query("generator", f"OUTP{3 - channel}?"))
        if current["output"] or current.get("other_output"):
            raise BenchError("Turn all generator outputs off before changing settings. Channels may be coupled.")
        max_hz = profile.get("max_hz", Decimal(20_000_000))
        if intent.kind == "frequency" and not Decimal("0.000001") <= intent.value <= max_hz:
            raise BenchError(f"The generator accepts settings from 1 microhertz to {max_hz / 1000000:.0f} megahertz. Waveforms may have lower limits.")
        max_vpp = Decimal(20 if current["load"] == "INF" else 10)
        if intent.kind == "gen_amplitude" and not Decimal("0.001") <= intent.value <= max_vpp:
            raise BenchError(f"Use a generator amplitude from 0.001 to {max_vpp:.0f} volts peak to peak.")
        if intent.kind == "gen_offset" and abs(intent.value) > max_vpp / 2:
            raise BenchError(f"Use an offset within plus or minus {max_vpp / 2:.0f} volts for the selected load.")
        if intent.kind in {"gen_amplitude", "gen_offset"} and current["unit"] != "VPP":
            raise BenchError("Select Vpp amplitude units at the generator first.")
        if intent.kind == "gen_set":
            return self.gen_set_check(intent, current)
        if intent.kind != "gen_on":
            return current
        self.generator_enable_check(current)
        if any(enabled(self.query("generator", f"SOUR{channel}:{mode}:STAT?")) for mode in GEN_MODE_QUERIES):
            raise BenchError("Turn off modulation on the generator before remote enable.")
        mode = self.query("generator", f"SOUR{channel}:FREQ:MODE?").upper()
        if mode.startswith("SWE"):
            top = max(number(self.query("generator", f"SOUR{channel}:FREQ:{end}?")) for end in ("STAR", "STOP"))
            self.generator_enable_check({**current, "frequency": top})
        elif mode not in {"CW", "FIX", "FIXED"}:
            raise BenchError("Select fixed frequency or a sweep on the generator before remote enable.")
        if profile["channels"] == 2 and (
            self.query("generator", "TRAC?").upper() not in {"0", "OFF"} or
            self.query("generator", f"SOUR{channel}:COMB:FEED?").upper() != "NONE"
        ):
            raise BenchError("Disable tracking and channel combining before remote enable.")
        return current

    def generator_enable_check(self, current):
        """Can this signal be turned on by voice? current is a generator snapshot, real or planned."""
        profile = self.profiles["generator"]
        max_hz = profile.get("max_hz", Decimal(20_000_000))
        if not profile.get("allow_output"):
            raise BenchError("Turning the generator on by voice is switched off for this bench. "
                             "Set allow_output = true under [generator] in bench.usb.toml, or use the front panel.")
        peak_limit = Decimal(str(profile.get("max_output_peak_volts", MAX_GENERATOR_PEAK)))
        hz_limit = Decimal(str(profile.get("max_output_hz", max_hz)))
        peak = abs(current["offset"]) + current["amplitude"] / 2
        if current["unit"] != "VPP":
            raise BenchError("Select Vpp amplitude units at the generator first.")
        if current["waveform"] not in WAVE_NAMES:
            raise BenchError(f"I can turn on sine, square, triangle, ramp, pulse or noise. The generator is set to {current['waveform'].lower()}.")
        if current["frequency"] > hz_limit:
            raise BenchError(f"The generator is set to {spoken_reading(current['frequency'], 'hertz')}. This bench allows up to "
                             f"{spoken_reading(hz_limit, 'hertz')} by voice.")
        if peak > peak_limit:
            raise BenchError(f"That signal would reach {plain(peak)} volts. This bench allows plus or minus "
                             f"{plain(peak_limit)} volts by voice. Lower the amplitude or offset first.")

    def generator_prompt(self, intent, current):
        channel = current["channel"]
        if intent.kind == "gen_set":
            from .generator import describe_gen_setting
            return f"Set generator channel {channel} {describe_gen_setting(intent)} with output off. Confirm this change."
        if intent.kind == "gen_on":
            return (
                f"Enable generator channel {channel}, {WAVE_NAMES[current['waveform']]} at "
                f"{spoken_reading(current['frequency'], 'hertz')}, {spoken_reading(current['amplitude'], 'volts peak to peak')}, "
                f"and {spoken_reading(current['offset'], 'volts')} offset into {load_name(current['load'])}. Confirm this change."
            )
        fields = {
            "frequency": ("frequency", lambda value: spoken_reading(value, "hertz")),
            "gen_wave": ("waveform", WAVE_NAMES.get),
            "gen_amplitude": ("amplitude", lambda value: spoken_reading(value, "volts peak to peak")),
            "gen_offset": ("offset", lambda value: spoken_reading(value, "volts")),
            "gen_load": ("load", load_name),
        }
        label, spoken = fields[intent.kind]
        return f"Set generator channel {channel} {label} to {spoken(intent.value)} with output off. Confirm this change."

    def generator_apply(self, intent, expected):
        current = self.generator_proposal(intent)
        if current != expected:
            raise BenchError("The generator settings changed. Repeat the command for a fresh confirmation.")
        channel = current["channel"]
        source = f"SOUR{channel}"
        output = f"OUTP{channel}"
        commands = {
            "frequency": (f"{source}:FREQ", "frequency", intent.value),
            "gen_wave": (f"{source}:FUNC", "waveform", intent.value),
            "gen_amplitude": (f"{source}:VOLT", "amplitude", intent.value),
            "gen_offset": (f"{source}:VOLT:OFFS", "offset", intent.value),
            "gen_load": (f"{output}:LOAD", "load", intent.value),
            "gen_on": (output, "output", True),
        }
        command, field, target = commands.get(intent.kind, (None, None, None))
        # Old errors (front panel, an interrupted query) must not be blamed on this change.
        self.write("generator", "*CLS")
        try:
            if intent.kind == "gen_set":
                return self.gen_set_apply(intent, current)
            self.write("generator", f"{command} {'ON' if field == 'output' else plain(target)}")
            self.verify_error_queue("generator")
            actual = self.generator_snapshot(channel)
            if "other_output" in current and enabled(self.query("generator", f"OUTP{3 - channel}?")):
                self.generator_off(3 - channel)
                raise BenchError("The other generator output unexpectedly turned on.")
            if "other_output" in current:
                actual["other_output"] = False
            if actual[field] != target or actual["output"] != (intent.kind == "gen_on"):
                raise BenchError("The generator readback differed from the requested setting.")
            if intent.kind == "gen_on" and actual != {**current, "output": True}:
                raise BenchError("The enabled generator settings differed from the confirmed values.")
        except Exception as exc:
            self.remote_faults.add("generator")
            try:
                self.generator_off(channel)
            except BenchError:
                raise BenchError("Generator state could not be verified. Turn it off at the front panel.") from exc
            raise BenchError("Generator setting could not be verified. Output is off and generator writes are locked.") from exc
        return self.generator_description(actual)

    def generator_description(self, state):
        wave = WAVE_NAMES.get(state["waveform"], state["waveform"].lower())
        load = load_name(state["load"])
        output = "on" if state["output"] else "off"
        unit = {"VPP": "volts peak to peak", "VRMS": "volts RMS", "DBM": "dBm"}.get(state["unit"], state["unit"])
        amplitude = (spoken_reading(state["amplitude"], unit) if state["unit"] in {"VPP", "VRMS"}
                     else f"{plain(state['amplitude'])} {unit}")
        return (
            f"Generator channel {state['channel']} is {wave} at {spoken_reading(state['frequency'], 'hertz')}, "
            f"{amplitude}, {spoken_reading(state['offset'], 'volts')} offset, "
            f"{load}, output {output}."
        )

    def generator_off(self, channel):
        channel = self.generator_channel(channel)
        try:
            self.write("generator", f"OUTP{channel} OFF", emergency=True)
            if enabled(self.query("generator", f"OUTP{channel}?")):
                raise BenchError("The generator still reports output on.")
        except Exception as exc:
            self.remote_faults.add("generator")
            raise BenchError("Generator output is unverified. Check the front panel.") from exc
        return f"Generator channel {channel} output is off."

    def scope_setting(self, intent):
        self.revalidate("scope")
        self.require("scope")
        if self.infiniivision():
            from .scope import legacy
            return self.control(legacy(intent))
        channel = intent.channel or self.profiles["scope"].get("channel", 1)
        value = intent.value
        commands = {
            "scope_timebase": ("HORIZONTAL:MAIN:SCALE", "timebase", "seconds per division"),
            "scope_scale": (f"CH{channel}:SCALE", f"channel {channel} scale", "volts per division"),
            "scope_trigger": ("TRIGGER:MAIN:LEVEL", "trigger level", "volts"),
            "scope_coupling": (f"CH{channel}:COUPLING", f"channel {channel} coupling", ""),
            "scope_run": ("ACQUIRE:STATE", "acquisition", ""),
        }
        setting, label, unit = commands[intent.kind]
        limits = {"scope_timebase": (Decimal("5e-9"), Decimal(5)), "scope_scale": (Decimal("0.002"), Decimal(10)),
                  "scope_trigger": (Decimal(-10), Decimal(10))}
        if intent.kind in limits:
            low, high = limits[intent.kind]
            if not low <= value <= high:
                raise BenchError(f"Use a scope {label} from {plain(low)} to {plain(high)} {unit}.")
        self.write("scope", f"{setting} {plain(value)}")
        actual = scalar(self.query("scope", f"{setting}?")).upper()
        if isinstance(value, Decimal):
            reading = number(actual)
            actual = plain(reading)
            if abs(value - reading) > max(abs(value) / 100000, Decimal("1e-12")):
                return f"Scope {label} is {actual} {unit}. The instrument selected a nearby supported setting."
        elif intent.kind == "scope_run":
            running = enabled({"RUN": "ON", "STOP": "OFF"}.get(actual, actual))
            if running != (value == "RUN"):
                raise BenchError("The scope acquisition state did not match. Check trigger and stop-after settings.")
            return f"Scope acquisition is {'running' if running else 'stopped'}."
        elif actual != value:
            raise BenchError(f"The scope reports {actual} for {label}.")
        return f"Scope {label} is {actual}{' ' + unit if unit else ''}."

    def scope_measure(self, intent):
        self.revalidate("scope")
        self.require("scope")
        if self.infiniivision():
            return self.scope_measurement(intent)
        channel = intent.channel or self.profiles["scope"].get("channel", 1)
        setting = intent.value or "FREQUENCY"
        label, unit = SCOPE_MEASUREMENTS[setting]
        self.write("scope", f"MEASUREMENT:IMMED:SOURCE CH{channel}")
        self.write("scope", f"MEASUREMENT:IMMED:TYPE {setting}")
        reply = scalar(self.query("scope", "MEASUREMENT:IMMED:VALUE?"))
        try:
            value = number(reply)
            if setting in {"FREQUENCY", "PERIOD"} and value <= 0:
                raise BenchError("Invalid scope measurement.")
        except BenchError as exc:
            raise BenchError(f"The scope did not get a valid {label} on channel {channel}.") from exc
        return f"The scope measures {plain(value)} {unit} {label} on channel {channel}."

    def dmm_configuration(self):
        self.require("dmm")
        if not self.profiles["dmm"].get("programming"):
            return None
        response = self.query("dmm", "CONF?").strip('"').upper()
        name = response.split(maxsplit=1)[0] if response else ""
        return {"VOLT": "VOLT:DC", "CURR": "CURR:DC", "FREQUENCY": "FREQ"}.get(name, name)

    def dmm_proposal(self, intent):
        current = self.dmm_configuration()
        if current is None:
            raise BenchError("Changing modes requires a verified DMM programming profile and model.")
        if "dmm" in self.remote_faults:
            raise BenchError("Multimeter mode changes are locked. Check the meter and restart the bridge.")
        if intent.value in {"RES", "CURR:AC", "CURR:DC"} and not self.profiles["dmm"].get("allow_lead_sensitive_modes"):
            raise BenchError("Resistance and current modes require the lead-sensitive profile setting and correctly connected leads.")
        return current

    def dmm_apply(self, intent, expected):
        if self.dmm_proposal(intent) != expected:
            raise BenchError("The multimeter mode changed. Repeat the command for a fresh confirmation.")
        self.verify_error_queue("dmm")
        try:
            self.write("dmm", f"CONF:{intent.value}")
            self.verify_error_queue("dmm")
            actual = self.dmm_configuration()
            if actual != intent.value:
                raise BenchError("The multimeter mode readback differed.")
        except Exception as exc:
            self.remote_faults.add("dmm")
            raise BenchError("Multimeter mode could not be verified. Check the dial and leads.") from exc
        return f"Multimeter set to {DMM_MODE_NAMES[actual]}."

    def read_dmm(self):
        mode = self.dmm_configuration()
        if mode is None:
            unit = {"V": "volts", "A": "amps", "ohms": "ohms", "Hz": "hertz"}[self.profiles["dmm"]["unit"]]
        else:
            unit = DMM_UNITS.get(mode)
            if unit is None:
                raise BenchError("The meter is in an unsupported function. Check its display before taking a reading.")
        value = number(self.query("dmm", "READ?"))
        return f"The multimeter reads {spoken_reading(value, unit)}."
