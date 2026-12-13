"""Describe only the instruments and controls available in this bench session."""
import re

from .intent import DEVICE_WORDS, DIGITS, NEW_DEVICE, Intent
from .remote import DMM_MODE_NAMES, GENERATOR_WRITES, SCOPE_WRITES, WAVE_NAMES, plain, scalar
from .scpi import number

NAMES = {"supply": "power supply", "generator": "waveform generator", "scope": "oscilloscope", "dmm": "multimeter"}
READ_KIND = {"supply": "status", "generator": "generator", "scope": "scope", "dmm": "dmm"}
DEVICE_INTENTS = {
    "supply": {"status", "current", "measured_voltage", "current_limit", "voltage", "voltage_on", "on", "off"},
    "generator": GENERATOR_WRITES | {"generator", "gen_off", "gen_capture", "gen_sync", "ext_trigger_setup", "gen_trigger",
                                  "freq_response", "burst_capture", "scope_orb", "scope_orb_off",
                                  "scope_reveal", "scope_orb_return"},
    "scope": SCOPE_WRITES | {"scope", "scope_capture", "scope_identity", "scope_set", "scope_action",
                             "scope_measure_add", "scope_settings", "wavegen", "wavegen_off", "wavegen_read"},
    "dmm": {"dmm", "dmm_mode"},
}


def instrument_for(kind):
    return next((device for device, kinds in DEVICE_INTENTS.items() if kind in kinds), None)


def spoken_list(items):
    items = list(items)
    if len(items) < 3:
        return " and ".join(items)
    return ", ".join(items[:-1]) + ", and " + items[-1]


def instrument_name(bench, device):
    model = bench.profiles.get(device, {}).get("model")
    if device == "supply" and bench.hardware:
        model = "E36104A"  # The supply driver checks this exact model at startup.
    return f"{model} {NAMES[device]}" if model else NAMES[device]


def inventory(bench):
    records = bench.inventory_records()
    names = [instrument_name(bench, device) for device in NAMES if device in bench.resources]
    names.extend(tool["model"] for tool in records if tool["online"] and not tool.get("role"))
    names = spoken_list(names)
    if bench.hardware:
        response = f"The bridge connected to the {names}." if names else "The bridge has no connected instruments."
    else:
        response = f"This simulated bench has a {names}." if names else "This simulated bench has no instruments."
    offline = [NAMES[device] for device in bench.connection_errors if device in NAMES]
    if offline:
        response += f" The connection check failed for the {spoken_list(offline)}."
    disconnected = [tool["model"] for tool in records if not tool["online"] and tool.get("role") not in bench.connection_errors]
    if disconnected:
        response += f" Previously seen and now disconnected: {spoken_list(disconnected)}."
    return response


def connection_changes(bench, kind=None):
    events = [event for event in bench.tool_events if not kind or event["kind"] == kind]
    if not events:
        name = {"connected": "connections", "disconnected": "disconnections"}.get(kind, "instrument changes")
        return f"I haven't recorded any {name} in this session.", None
    last = events[-1]
    if kind:
        response = f"The most recent instrument I saw {kind} was the {last['model']}."
    else:
        recent = [f"{event['model']} {event['kind']}" for event in events[-3:]]
        response = "The latest changes were " + spoken_list(recent) + "."
    record = next((item for item in bench.inventory_records() if item["id"] == last["id"]), None)
    if record and kind == "connected" and not record["online"]:
        response += " It has since disconnected."
    if record and kind == "disconnected" and record["online"]:
        response += " It has since reconnected."
    if not bench.hardware:
        response = "On this simulated bench, " + response[:1].lower() + response[1:]
    return response, record


def model_key(text):
    words = (DIGITS.get(word, word) for word in text.casefold().split() if word != "model")
    return re.sub(r"[^a-z0-9]+", "", "".join(words))


def match_tool(bench, target, focused_id):
    """Resolve a spoken target to one physical identity before choosing its driver."""
    records = bench.inventory_records()
    if target == "it":
        matches = [tool for tool in records if tool["id"] == focused_id]
    elif re.fullmatch(NEW_DEVICE, target):
        role = {"meter": "dmm", "multimeter": "dmm", "generator": "generator",
                "scope": "scope", "supply": "supply"}.get(target.split()[-1])
        latest = next((event for event in reversed(bench.tool_events) if event["kind"] == "connected" and
                       (not role or event.get("role") == role)), None)
        matches = [tool for tool in records if latest and tool["id"] == latest["id"]]
    else:
        model, *serial = re.split(r" (?:with )?serial(?: number)? ", target, maxsplit=1)
        requested = model_key(model)
        matches = []
        for tool in records:
            vendor = tool.get("vendor") or ""
            model = tool["model"]
            names = [model, f"{vendor} {model}"]
            if vendor.split():
                names.append(f"{vendor.split()[0]} {model}")
            role = tool.get("role")
            role_matches = role in DEVICE_WORDS and bool(re.fullmatch(DEVICE_WORDS[role], target))
            if (requested in {model_key(name) for name in names} or role_matches) and (
                not serial or model_key(tool.get("serial") or "") == model_key(serial[0])
            ):
                matches.append(tool)
        if any(tool["online"] for tool in matches):
            matches = [tool for tool in matches if tool["online"]]
    if len(matches) == 1:
        return matches[0], None
    if matches:
        if all(tool.get("serial") and tool["serial"] != "0" for tool in matches):
            choices = spoken_list(f"{tool['model']} serial {tool['serial']}" for tool in matches)
            return None, f"Which unit do you mean? I found {choices}."
        return None, "More than one instrument matches that model. I need a unique identity to select a reading."
    if target == "it" or re.fullmatch(NEW_DEVICE, target):
        return None, "Which instrument do you mean? I don't have a matching connection to refer to."
    return None, f"I haven't identified a matching {target.upper()} in this session."


def learned_capabilities(bench, tool, explain_source=False):
    if not tool["online"]:
        return f"The {tool['model']} was identified earlier and is now disconnected."
    role = tool.get("role")
    if role in NAMES and not explain_source:
        description = capabilities(bench, role)
    else:
        prefix = "On this simulated bench, I identified" if not bench.hardware else "I identified"
        description = f"{prefix} the {tool['model']}."
    labels = [cap["label"] for cap in tool["capabilities"] if cap["id"] != "identity"]
    if labels:
        if len(labels) <= 4:
            description += f" Its read-only queries cover {spoken_list(labels)}."
        else:
            description += f" It has {len(labels)} read-only queries, including {spoken_list(labels[:3])}."
    elif role not in NAMES or explain_source:
        description += " I have its identity. No measurement has been verified yet."
    if explain_source and labels:
        sources = {cap["source"] for cap in tool["capabilities"] if cap["id"] != "identity"}
        names = []
        if any(source.endswith("driver profile") for source in sources):
            names.append("the model's driver profile")
        if sources.intersection({"instrument catalog", "instrument command catalog"}):
            names.append("the instrument's command catalog")
        if "local model catalog" in sources:
            names.append("the local catalog for this model")
        if names:
            description += f" I matched those queries using {spoken_list(names)}."
    return description


def learned_read(bench, tool, quantity):
    if not tool["online"]:
        return learned_capabilities(bench, tool)
    if quantity == "identity":
        return f"The bridge identified {tool['vendor']} {tool['model']}."
    quantity = {"volts": "voltage", "volt": "voltage", "amps": "current", "amp": "current",
                "reading": None, "measurement": None}.get(quantity, quantity)
    role = tool.get("role")
    caps = [cap for cap in tool["capabilities"] if cap["id"] not in {"identity", "idn"}]
    if quantity:
        wanted = set(quantity.split())
        exact = [cap for cap in caps if quantity in {cap["label"].lower(), cap["id"].replace("_", " ")}]
        matches = exact or [cap for cap in caps if wanted <= set(re.findall(r"[a-z]+|\d+", (cap["id"] + " " + cap["label"]).lower()))]
        if role == "supply" and quantity in {"voltage", "current"}:
            matches = [cap for cap in matches if cap["id"] == "measured_" + quantity]
    elif role in NAMES:
        matches = []
    else:
        matches = [cap for cap in caps if cap["id"] == "last_reading"] or caps
    if len(matches) == 1:
        return bench.read_learned(tool["id"], matches[0]["id"])
    if len(matches) > 1:
        choices = spoken_list(cap["label"] for cap in matches[:4])
        return f"Which reading from the {tool['model']} do you want? Options include {choices}."
    if role in NAMES:
        if quantity is None:
            return bench.read(Intent(READ_KIND[role]))
        if quantity == "settings":
            return settings(bench, role, None)
        if role == "supply" and quantity in {"voltage", "dc voltage", "current", "dc current"}:
            return bench.read("measured_voltage" if "voltage" in quantity else "current")
        if role == "scope" and quantity in {"frequency", "period"}:
            return bench.read(Intent("scope", quantity.upper()))
        if role == "generator" and quantity == "frequency":
            return bench.read("generator")
        if role == "dmm":
            mode = bench.dmm_configuration()
            actual = DMM_MODE_NAMES.get(mode, "").casefold()
            if actual and quantity in {actual, actual.removeprefix("dc ").removeprefix("ac ")}:
                return bench.read("dmm")
    if quantity:
        return f"I have no verified query for that reading on the {tool['model']}."
    return learned_capabilities(bench, tool)


def capabilities(bench, device, waveforms_only=False):
    name = instrument_name(bench, device)
    if device not in bench.resources:
        if device in bench.connection_errors:
            return f"The {name} was configured, but its connection check failed. The bridge can't use it in this session."
        return f"No {NAMES[device]} is configured for this session."
    profile = bench.profiles.get(device, {})
    prefix = f"On this simulated bench, the {name}" if not bench.hardware else f"The {name}"
    if device == "generator":
        waves = spoken_list(WAVE_NAMES.values())
        if "generator" in bench.remote_faults:
            return f"{prefix} is available for settings readback. Generator changes are locked after an instrument error."
        if waveforms_only:
            return f"{prefix} supports {waves} waves. To choose a shape, say “set generator waveform to sine.”"
        channels = profile["channels"]
        enable = "I can also enable output after a settings check and confirmation." if profile.get("allow_output") else "Use the front panel to enable output with this profile."
        return (f"{prefix} has {channels} {'channel' if channels == 1 else 'channels'}. I can read its settings. "
                f"With output off, I can change frequency, waveform, amplitude, offset, load, duty cycle, pulse width, "
                f"symmetry, phase, high and low levels, polarity, burst, sweep and trigger source after confirmation. {enable} "
                "Together with the scope I can trigger it from the sync output, fit the scope to the signal, catch a burst, "
                "and measure a frequency response.")
    if device == "supply":
        if bench.fault:
            return f"{prefix} can report voltage and current. Supply changes are locked after an instrument error."
        return (f"{prefix} can report voltage and current. I can set 0 to {plain(bench.max_volts)} volts and a current limit of up to "
                f"{bench.limit * 1000:.0f} milliamps after confirmation. Say “read supply voltage” for a measurement.")
    if device == "scope" and bench.infiniivision():
        return (f"{prefix} does what its front panel does, by voice. Timebase, channel scale, offset, coupling, probe, "
                "bandwidth limit, trigger source, level, slope and mode, acquisition and averaging, math and FFT, "
                "run, stop, single, autoscale, and on-screen measurements like frequency, peak to peak, rise time, "
                "duty cycle and phase. It can trigger from the generator's sync output, fit itself to the generator, "
                "catch a single burst, and read a frequency response, and I can take a screenshot. With the WaveGen "
                "license I can set its built-in generator too, after a readback. Tell me what's wired to each input "
                "and I'll use it.")
    if device == "scope":
        capture = " I can also take a screenshot." if bench.can_capture_scope() else ""
        return (f"{prefix} can measure frequency, period, mean, RMS and peak-to-peak voltage. "
                f"I can adjust the timebase, channel scale, coupling and trigger level.{capture}")
    if not profile.get("programming") or "dmm" in bench.remote_faults:
        return f"{prefix} is available for readings. This session allows read-only access. Say “read multimeter.”"
    modes = ["AC or DC voltage", "frequency"]
    if profile.get("allow_lead_sensitive_modes"):
        modes.extend(["resistance", "AC or DC current"])
    return f"{prefix} can report a reading and switch to {spoken_list(modes)} mode after confirmation."


def settings(bench, device, channel):
    if device not in bench.resources:
        return capabilities(bench, device)
    if device == "scope" and bench.infiniivision():
        return bench.scope_settings()
    if device == "scope":
        channel = channel or bench.profiles["scope"].get("channel", 1)
        timebase = plain(number(scalar(bench.query("scope", "HORIZONTAL:MAIN:SCALE?"))))
        scale = plain(number(scalar(bench.query("scope", f"CH{channel}:SCALE?"))))
        return f"The scope timebase is {timebase} seconds per division. Channel {channel} is set to {scale} volts per division."
    if device == "dmm":
        mode = bench.dmm_configuration()
        if mode in DMM_MODE_NAMES:
            return f"The multimeter is set to {DMM_MODE_NAMES[mode]}."
        return "The multimeter's current mode is unavailable. Check the mode on its front panel."
    return bench.read(Intent(READ_KIND[device], channel=channel))
