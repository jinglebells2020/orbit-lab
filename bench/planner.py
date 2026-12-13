"""Multi-step requests: the live bench state the planner sees, and how a plan is checked and described.

The language model only proposes canonical command lines. Each line is parsed by the same grammar as
a spoken command, and each step is checked again by its own driver when it runs. A plan that changes
the supply, the generator or the meter mode is read back as a whole and waits for one yes.
"""
from dataclasses import dataclass
from decimal import Decimal
import time

from . import discovery
from .intent import Intent, parse
from .remote import DMM_MODE_NAMES, GENERATOR_WRITES, SCOPE_WRITES, WAVE_NAMES, load_name, plain, spoken_reading
from .scope import ACTIONS, MEASUREMENTS, NO_RESULT, SETTINGS, confirmation_prompt, legacy, needs_confirmation
from .scpi import BenchError, enabled, number

MAX_STEPS = 6
SETTLE_SECONDS = 0.3
SUPPLY_WRITES = {"voltage", "voltage_on", "current_limit", "on"}
CONFIRM_WRITES = SUPPLY_WRITES | GENERATOR_WRITES | {"dmm_mode"}
CONTROLS = {"scope_set", "scope_action", "scope_measure_add", "ext_trigger_setup", "gen_sync", "gen_trigger",
            "scope_fit", "burst_capture", "freq_response", "scope_orb", "scope_orb_off",
            "scope_reveal", "scope_orb_return", "wavegen", "wavegen_off", "wavegen_read"}
# Combos that use the scope and the generator together.
BOTH = {"ext_trigger_setup", "scope_fit", "burst_capture", "freq_response", "scope_orb", "scope_orb_off",
        "scope_reveal", "scope_orb_return"}
GENERATOR_FIELDS = {"frequency": "frequency", "gen_wave": "waveform", "gen_amplitude": "amplitude",
                    "gen_offset": "offset", "gen_load": "load"}


@dataclass(frozen=True)
class Plan:
    """Canonical command lines from the planner, in order."""
    steps: tuple


def roles_of(intent):
    """Instruments an intent touches. A plan touches every instrument its steps touch."""
    if intent.kind == "plan":
        return set().union(*(roles_of(step) for step in intent.value))
    if intent.kind in BOTH:
        return {"generator", "scope"}
    role = discovery.instrument_for(intent.kind)
    return {role} if role else set()


def needs_yes(intent):
    return intent.kind in CONFIRM_WRITES or (intent.kind in CONTROLS and needs_confirmation(intent))


def _number(value):
    """Plain numbers for the model: 0.0002, not Decimal('2.0E-4')."""
    value = Decimal(value)
    return float(value) if abs(value) < NO_RESULT else None


def bench_state(bench):
    """A compact live view of the bench for the planner. Reads only; nothing here changes an instrument."""
    state = {}
    with bench.quietly():
        if "supply" in bench.resources:
            try:
                volts, limit, output = bench.refresh()
                supply = {"setpoint_volts": _number(volts), "current_limit_ma": _number(limit * 1000), "output_on": output,
                          "max_volts": _number(bench.max_volts), "change_with_output_on_below_volts": _number(bench.live_change_volts)}
                if output:
                    supply["measured_volts"] = _number(number(bench.query("supply", "MEAS:VOLT?")))
                    current = number(bench.query("supply", "MEAS:CURR?"))
                    supply["measured_ma"] = _number(current * 1000)
                    supply["at_current_limit"] = current >= limit * Decimal("0.95")
                state["supply"] = supply
            except Exception:
                state["supply"] = "connected, state unreadable"
        if "generator" in bench.resources:
            try:
                profile = bench.profiles.get("generator", {})
                channels = {}
                for channel in range(1, profile.get("channels", 1) + 1):
                    snapshot = bench.generator_snapshot(channel)
                    channels[str(channel)] = {
                        "output_on": snapshot["output"], "waveform": WAVE_NAMES.get(snapshot["waveform"], snapshot["waveform"].lower()),
                        "frequency_hz": _number(snapshot["frequency"]), "amplitude_vpp": _number(snapshot["amplitude"]),
                        "offset_volts": _number(snapshot["offset"]), "load": load_name(snapshot["load"]),
                    }
                generator = {"channels": channels, "voice_enable_allowed": bool(profile.get("allow_output"))}
                try:
                    generator["sync_output_on"] = enabled(bench.query("generator", "OUTP:SYNC?"))
                except BenchError:
                    pass
                state["generator"] = generator
            except Exception:
                state["generator"] = "connected, state unreadable"
        if "scope" in bench.resources:
            try:
                state["scope"] = scope_state(bench) if bench.infiniivision() else "connected (Tektronix TDS 340)"
            except Exception:
                state["scope"] = "connected, state unreadable"
            last = getattr(bench, "wavegen_last", None)
            if last:
                from .wavegen import describe_core
                state["wavegen"] = {"on": bool(last.get("output")), "settings": describe_core(last)}
            if getattr(bench, "orb_motion", None) is not None:
                state["orb"] = "the generator is drawing the orb on the scope (both channels, arbitrary waveform)"
        state["wiring"] = bench.wiring.state() or "unknown: ask before assuming which scope channel sees what"
        if "dmm" in bench.resources:
            try:
                mode = bench.dmm_configuration()
                state["multimeter"] = {"mode": DMM_MODE_NAMES.get(mode, mode) if mode else "unknown"}
            except Exception:
                state["multimeter"] = "connected, state unreadable"
    return state


def scope_state(bench):
    read = bench.scope_read_setting
    count = bench.profiles["scope"].get("channels", 4)
    state = {
        "timebase_s_per_div": _number(read(SETTINGS["timebase"])),
        "trigger": {"source": read(SETTINGS["trigger_source"]).lower(), "level_volts": _number(read(SETTINGS["trigger_level"])),
                    "slope": read(SETTINGS["trigger_slope"]).lower(), "mode": read(SETTINGS["trigger_sweep"]).lower()},
        "acquisition": read(SETTINGS["acquire"]).lower(),
        "running": bool(int(number(bench.query("scope", ":OPER:COND?"))) & 8),
        "channels": {},
    }
    waiting = bench.scope_waiting()
    if waiting:
        state["waiting_for_trigger"] = "single capture armed" if waiting == "single" else "normal mode, no triggers arriving"
    for channel in range(1, count + 1):
        if not read(SETTINGS["display"], channel):
            continue
        scale = read(SETTINGS["scale"], channel)
        offset = read(SETTINGS["offset"], channel)
        entry = {"volts_per_div": _number(scale), "offset_volts": _number(offset),
                 "coupling": read(SETTINGS["coupling"], channel).lower(), "probe": _number(read(SETTINGS["probe"], channel))}
        for key, item in (("frequency_hz", "FREQ"), ("max_volts", "VMAX"), ("min_volts", "VMIN")):
            try:
                entry[key] = None if waiting else _number(number(bench.query("scope", f":MEAS:{item}? CHAN{channel}")))
            except BenchError:
                entry[key] = None
        entry["off_screen"] = off_screen(scale, offset, entry["max_volts"], entry["min_volts"])
        state["channels"][str(channel)] = entry
    return state


def off_screen(scale, offset, high, low):
    """True when the trace reaches the top or bottom edge of the 8 vertical divisions."""
    if high is None or low is None:
        return None
    margin = float(scale) / 10
    return high >= float(offset + 4 * scale) - margin or low <= float(offset - 4 * scale) + margin


def watch(bench, roles, scope=True):
    """Quick checks after a change: is the supply at its current limit, does a scope trace run off the screen.

    Reads only. Each note is a heads-up added to the reply; nothing here changes an instrument.
    scope=False skips the screen check, for changes that just set up the scope itself.
    """
    notes = []
    scope = scope and bool(roles & {"supply", "generator"}) and "scope" in bench.resources
    if not ("supply" in roles or scope):
        return notes
    if bench.hardware:
        time.sleep(SETTLE_SECONDS)  # let the output settle and the scope take a fresh capture
    with bench.quietly():
        if "supply" in roles and "supply" in bench.resources:
            try:
                _, limit, output = bench.refresh()
                if output and limit > 0 and number(bench.query("supply", "MEAS:CURR?")) >= limit * Decimal("0.95"):
                    notes.append(f"Heads up: the supply is at its {limit * 1000:.0f} milliamp current limit, "
                                 "so its voltage may be dropping.")
            except Exception:
                pass
        if scope:
            try:
                if bench.infiniivision() and not bench.scope_waiting():
                    for channel in range(1, bench.profiles["scope"].get("channels", 4) + 1):
                        if not bench.scope_read_setting(SETTINGS["display"], channel):
                            continue
                        scale = bench.scope_read_setting(SETTINGS["scale"], channel)
                        offset = bench.scope_read_setting(SETTINGS["offset"], channel)
                        high, low = (_number(number(bench.query("scope", f":MEAS:{item}? CHAN{channel}")))
                                     for item in ("VMAX", "VMIN"))
                        if off_screen(scale, offset, high, low):
                            notes.append(f"Heads up: channel {channel} runs off the scope screen.")
            except Exception:
                pass
    return notes


def describe(intent):
    """One step in plain words, from the parsed intent, never from the model's text."""
    kind, value, channel = intent.kind, intent.value, intent.channel
    gen = f"generator channel {channel or 1}"
    if kind == "voltage":
        return f"set the supply to {value:.2f} volts"
    if kind == "voltage_on":
        return f"set the supply to {value:.2f} volts and turn its output on"
    if kind == "on":
        return "turn the supply output on"
    if kind == "off":
        return "turn the supply output off"
    if kind == "current_limit":
        return f"set the supply current limit to {value * 1000:.0f} milliamps"
    if kind == "frequency":
        return f"set {gen} to {spoken_reading(value, 'hertz')}"
    if kind == "gen_wave":
        return f"make {gen} a {WAVE_NAMES.get(value, value.lower())} wave"
    if kind == "gen_amplitude":
        return f"set {gen} amplitude to {plain(value)} volts peak to peak"
    if kind == "gen_offset":
        return f"set {gen} offset to {plain(value)} volts"
    if kind == "gen_load":
        return f"set {gen} load to {load_name(value)}"
    if kind == "gen_on":
        return f"turn {gen} output on"
    if kind == "gen_set":
        from .generator import describe_gen_setting
        return f"set {gen} {describe_gen_setting(intent)}"
    if kind == "gen_trigger":
        return f"trigger {gen} once"
    if kind == "scope_fit":
        return f"fit the scope to {gen}"
    if kind == "burst_capture":
        return "capture one burst on the scope"
    if kind == "scope_orb":
        return "draw my orb on the scope"
    if kind == "scope_orb_off":
        return "take my orb off the scope"
    if kind == "scope_reveal":
        return "show the circuit's probes on the scope"
    if kind == "scope_orb_return":
        return "bring my orb back on the scope"
    if kind in {"wavegen", "wavegen_off", "wavegen_read"}:
        from .wavegen import change_words
        if kind == "wavegen_off":
            return "turn the wavegen output off"
        if kind == "wavegen_read":
            return "read the wavegen"
        fields = dict(value)
        words = change_words(fields)
        tail = " and turn its output on" if fields.get("output") else ""
        return f"set the wavegen to {', '.join(words)}{tail}" if words else "turn the wavegen output on"
    if kind == "freq_response":
        from .recipes import response_plan
        start, stop, count = response_plan(intent)
        return f"measure the frequency response from {spoken_reading(start, 'hertz')} to {spoken_reading(stop, 'hertz')} in {count} points"
    if kind == "gen_off":
        return f"turn {gen} output off"
    if kind == "gen_sync":
        return f"turn generator sync output {value.lower()}"
    if kind == "ext_trigger_setup":
        return "trigger the scope from the generator's sync output at 1.4 volts"
    if kind == "dmm_mode":
        return f"set the multimeter to {DMM_MODE_NAMES[value]}"
    if kind == "scope_set":
        return describe_scope_change(intent)
    if kind == "scope_action":
        return {"run": "run the scope", "stop": "stop the scope", "single": "arm a single capture",
                "force": "force a trigger", "autoscale": "autoscale the scope", "default": "load the scope's default setup",
                "clear_display": "clear the scope display", "clear_measurements": "clear the scope measurements"}[intent.target]
    if kind == "scope_measure_add":
        return f"show {MEASUREMENTS[value].label} on scope channel {channel or 1}"
    if kind == "scope":
        key = {"FREQUENCY": "frequency", "PK2PK": "vpp", "PERIOD": "period", "CRMS": "vrms", "MEAN": "vavg"}.get(value, value)
        label = MEASUREMENTS[key].label if key in MEASUREMENTS else "frequency"
        return f"read the scope {label} on channel {channel or 1}"
    return {"current": "read the supply current", "measured_voltage": "read the supply voltage", "status": "check the supply",
            "generator": "read the generator settings", "dmm": "read the multimeter", "scope_settings": "read the scope settings",
            "settings": f"read the {discovery.NAMES.get(value, 'instrument')} settings", "scope_capture": "take a scope screenshot",
            "gen_capture": "take a generator screenshot", "snapshot": "save a bench snapshot",
            "scope_identity": "identify the scope"}.get(kind, kind.replace("_", " "))


def describe_scope_change(intent):
    setting = SETTINGS[intent.target]
    where = f"channel {intent.channel or 1} " if setting.channel else ""
    if setting.key == "display":
        return f"turn scope channel {intent.channel or 1} {'on' if intent.value == '1' else 'off'}"
    if setting.kind == "switch":
        return f"turn scope {where}{setting.label} {'on' if intent.value == '1' else 'off'}"
    if setting.kind == "choice":
        name = next((spoken for _, token, spoken in setting.choices if token == intent.value), intent.value.lower())
        return f"set scope {where}{setting.label} to {name}"
    if setting.family == "times":
        return f"set scope {where}probe to {plain(intent.value)} to 1"
    if setting.family == "count":
        return f"average {plain(intent.value)} scope captures"
    return f"set scope {where}{setting.label} to {spoken_reading(intent.value, setting.unit)}"


def is_read(step):
    """Steps that only look. A failed read doesn't stop the rest of a plan."""
    return not needs_yes(step) and step.kind not in CONTROLS | SCOPE_WRITES | {"off", "gen_off"}


def result_key(step, index):
    """Steps on the same output report one final readback, not one per step."""
    if step.kind == "gen_set":
        return "generator", step.channel or 1, step.target     # each extra setting keeps its own readback
    if step.kind in GENERATOR_WRITES or step.kind == "gen_off":
        return "generator", step.channel or 1
    if step.kind in SUPPLY_WRITES or step.kind == "off":
        return ("supply",)
    return index


def spoken_steps(texts):
    texts = list(texts)
    if len(texts) == 1:
        return texts[0]
    return ", ".join(texts[:-1]) + ", then " + texts[-1]


def repair(bench, steps):
    """Generator settings change only with its outputs off. If one is on, turn it off first and back on at the end."""
    changes = [index for index, step in enumerate(steps) if step.kind in GENERATOR_FIELDS or step.kind == "gen_set"]
    if not changes or "generator" not in bench.resources:
        return tuple(steps)
    count = bench.profiles["generator"].get("channels", 1)
    output = {channel: enabled(bench.query("generator", f"OUTP{channel}?")) for channel in range(1, count + 1)}
    for step in steps[:changes[0]]:
        if step.kind in {"gen_on", "gen_off"}:
            output[step.channel or 1] = step.kind == "gen_on"
    live = [channel for channel, on in output.items() if on]
    if not live:
        return tuple(steps)
    first, last = changes[0], changes[-1] + 1
    later = steps[last:]
    restore = [Intent("gen_on", None, channel) for channel in live
               if not any(step.kind in {"gen_on", "gen_off"} and (step.channel or 1) == channel for step in later)]
    # Back on right after the last change, so later steps (reads, scope setup) see the signal.
    return (*steps[:first], *(Intent("gen_off", None, channel) for channel in live), *steps[first:last], *restore, *later)


def build(bench, plan, focus=None):
    """Parse a plan into intents and check what can be checked before anything runs."""
    steps = []
    for line in plan.steps[:MAX_STEPS]:
        intent = parse(line, focus)
        if intent.kind == "help":
            raise BenchError("I couldn't turn that into bench steps. Try one instrument at a time.")
        if intent.kind in SCOPE_WRITES and bench.infiniivision():
            intent = legacy(intent)
        steps.append(intent)
    for intent in steps:
        for role in roles_of(intent):
            bench.require(role)
        if intent.kind in {"voltage", "voltage_on"} and not 0 <= intent.value <= bench.max_volts:
            raise BenchError(f"The supply goes from 0 to {plain(bench.max_volts)} volts on this bench.")
        if intent.kind == "scope_set":
            setting = SETTINGS[intent.target]
            if setting.kind == "number" and not setting.low <= intent.value <= setting.high:
                raise BenchError(f"The plan asks for a scope {setting.label} the scope can't do.")
    return Intent("plan", repair(bench, steps))


def projected_generator(bench, steps):
    """The signal each generator channel will put out once the plan has run, checked before the yes."""
    channels = {intent.channel or 1 for intent in steps if intent.kind == "gen_on"}
    notes = []
    for channel in sorted(channels):
        state = bench.generator_snapshot(channel)
        output = state["output"]
        for intent in steps:
            if (intent.channel or 1) != channel:
                continue
            if intent.kind == "gen_off":
                output = False
            elif intent.kind == "gen_on":
                output = True
            elif intent.kind in GENERATOR_FIELDS or intent.kind == "gen_set":
                if output:
                    raise BenchError(f"Generator channel {channel} output is on. The plan has to turn it off before changing settings.")
                if intent.kind in GENERATOR_FIELDS:
                    state[GENERATOR_FIELDS[intent.kind]] = intent.value
                elif intent.target in {"high", "low"}:
                    # Levels move amplitude and offset; the peak check below has to see that.
                    high = state["offset"] + state["amplitude"] / 2
                    low = state["offset"] - state["amplitude"] / 2
                    high, low = (intent.value, low) if intent.target == "high" else (high, intent.value)
                    state["amplitude"], state["offset"] = high - low, (high + low) / 2
        bench.generator_enable_check(state)
        notes.append(f"Generator channel {channel} will put out a {WAVE_NAMES[state['waveform']]} wave at "
                     f"{spoken_reading(state['frequency'], 'hertz')}, {plain(state['amplitude'])} volts peak to peak, "
                     f"{plain(state['offset'])} volts offset, into {load_name(state['load'])}.")
    return " ".join(notes)


def prompt(bench, intent):
    steps = intent.value
    text = f"Here's the plan: {spoken_steps(describe(step) for step in steps)}."
    extra = projected_generator(bench, steps)
    if extra:
        text += f" {extra}"
    big = [step for step in steps if step.kind in CONTROLS and needs_confirmation(step) and step.kind == "scope_action"]
    if big:
        text += " " + confirmation_prompt(big[0]).removesuffix(" Confirm this change.").split(". ", 1)[-1]
    return text + " Confirm this plan."
