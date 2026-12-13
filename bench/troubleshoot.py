"""What's wrong at the bench: instant checks on the live settings, then an AI read of the whole picture.

The checks are plain rules, so the first answer comes back in a moment and never depends on the network. The AI then
reads the same live state with the lab step, the expected values and the recent conversation, and ranks the likely
causes. Every fix it suggests must parse as a bench command and still goes through the readback and yes.
"""
from .intent import parse
from .lab import LabError, ask, format_si
from .planner import bench_state, roles_of

NAMES = {"supply": "power supply", "generator": "waveform generator", "scope": "oscilloscope", "dmm": "multimeter"}
DMM_FOR_UNIT = {"V": "Set multimeter to DC voltage", "A": "Set multimeter to DC current", "ohm": "Set multimeter to resistance",
                "Hz": "Set multimeter to frequency"}
DMM_MODE_FOR_UNIT = {"V": "DC voltage", "A": "DC current", "ohm": "resistance", "Hz": "frequency"}


def valid(command):
    return bool(command) and parse(command).kind not in {"help", "lab", "joke", "hello"}


def checks(bench, lab, state=None):
    """Findings: [{level: problem|warning|info|ok, text, fix}]. Reads only."""
    state = bench_state(bench) if state is None else state
    findings = []

    def add(level, text, fix=None):
        findings.append({"level": level, "text": text, "fix": fix if valid(fix) else None})

    step = lab.step() if lab.plan and lab.session else (lab.plan["steps"][0] if lab.plan else None)
    cables = lab.connections() if lab.plan else []
    ends = [(c["from_device"], c["from_port"]) for c in cables] + [(c["to_device"], c["to_port"]) for c in cables]
    needed = {device for device, _ in ends} - {"circuit"}
    for command in (step or {}).get("bench", []) + [row["command"] for row in (step or {}).get("measure", []) if row["command"]]:
        needed |= roles_of(parse(command))
    for role in sorted(needed):
        if role not in bench.resources:
            error = bench.connection_errors.get(role)
            add("problem", f"The {NAMES[role]} isn't connected{f' ({error})' if error else ''}, and this step needs it.")

    supply = state.get("supply")
    powered = any(device == "supply" for device, _ in ends) or \
        any(parse(c).kind in {"on", "voltage_on"} for c in (step or {}).get("bench", []))
    if isinstance(supply, dict):
        if supply.get("at_current_limit"):
            add("problem", f"The supply is at its {supply['current_limit_ma']:g} milliamp current limit. Something may be shorted, "
                           "a part may be in backwards, or the limit is too low for this circuit.")
        if powered and not supply.get("output_on"):
            add("warning", "The supply output is off, but this step powers the circuit.", "Turn supply output on")
        elif powered and supply.get("output_on") and not supply.get("setpoint_volts"):
            add("warning", "The supply is on but set to 0 volts.")

    generator = state.get("generator")
    if isinstance(generator, dict):
        for channel, info in generator.get("channels", {}).items():
            port = f"CH{channel}"
            if ("generator", port) not in ends:
                continue
            if not info.get("output_on"):
                add("problem", f"Generator channel {channel} output is off, so nothing reaches the circuit.",
                    f"Generator channel {channel} output on")
            if info.get("load") == "50 ohms":
                add("info", f"Generator channel {channel} is set for a 50 ohm load. Into the circuit or the scope's 1 megohm input "
                            "the real amplitude is twice the setting.", f"Set generator channel {channel} load to high impedance")
        if ("generator", "Sync") in ends and not generator.get("sync_output_on"):
            add("problem", "Generator sync output is off, but the plan uses the sync cable.", "Turn generator sync output on")

    scope = state.get("scope")
    if isinstance(scope, dict):
        channels = scope.get("channels", {})
        wired = sorted({int(port[-1]) for device, port in ends if device == "scope" and port.startswith("CH")})
        for number in wired:
            entry = channels.get(str(number))
            if entry is None:
                add("problem", f"Scope channel {number} is off, but it's wired in this step.", f"Turn scope channel {number} on")
                continue
            if entry.get("off_screen"):
                add("warning", f"The channel {number} trace runs off the top or bottom of the screen, so peak readings are wrong.",
                    "Show the generator on the scope" if ("generator", "CH1") in ends else None)
            seen = getattr(bench, "seen_gain", {}).get(number)
            if seen:
                ratio = seen[2]
                if 8 <= ratio <= 12:
                    add("problem", f"Channel {number} reads about 10 times too big. Its probe setting is 10 to 1, but the cable is 1 to 1.",
                        f"Set channel {number} probe to 1")
                elif 0.08 <= ratio <= 0.12:
                    add("problem", f"Channel {number} reads about 10 times too small. A 10x probe is set as 1 to 1.",
                        f"Set channel {number} probe to 10")
            if entry.get("coupling") == "ac" and any(row["command"] and "mean" in row["command"].lower()
                                                     for row in (step or {}).get("measure", [])):
                add("warning", f"Channel {number} is AC coupled, which hides the DC level this step measures.",
                    f"Set scope channel {number} coupling to DC")
        waiting = scope.get("waiting_for_trigger")
        if waiting:
            add("problem", f"The scope is waiting for a trigger that isn't coming ({waiting}).",
                "Set trigger mode to auto" if "normal" in waiting else "Run scope")
        elif not scope.get("running"):
            add("info", "The scope is stopped, so the screen shows an old capture.", "Run scope")
        source = str(scope.get("trigger", {}).get("source", ""))
        if source.startswith("chan") and wired and int(source[-1]) not in wired:
            add("warning", f"The scope triggers on channel {source[-1]}, which isn't wired in this step.",
                f"Set scope trigger source to channel {wired[0]}")
        if source in {"ext", "external"} and ("scope", "EXT") not in ends:
            add("warning", "The scope triggers from EXT TRIG, but this step doesn't use that input.", "Set scope trigger source to channel 1")

    meter = state.get("multimeter")
    if isinstance(meter, dict) and step:
        for row in step.get("measure", []):
            if row["command"] and parse(row["command"]).kind == "dmm" and row.get("unit") in DMM_MODE_FOR_UNIT:
                if meter.get("mode") and DMM_MODE_FOR_UNIT[row["unit"]] not in meter["mode"].lower().replace("ac ", "dc ") \
                        and not (row["unit"] == "V" and "voltage" in meter["mode"].lower()):
                    add("problem", f"The multimeter is on {meter['mode']}, but {row['name']} needs {DMM_MODE_FOR_UNIT[row['unit']]}.",
                        DMM_FOR_UNIT[row["unit"]])
                break

    if lab.session and step:
        measured = lab.session["steps"][lab.index]["measured"]
        for row in step.get("measure", []):
            entry = measured.get(row["name"])
            if not entry or entry.get("value") is None or not row.get("expected_value"):
                continue
            ratio = float(entry["value"]) / row["expected_value"]
            if 1.8 <= ratio <= 2.2:
                add("warning", f"{row['name']} is about twice the expected value. A 50 ohm load setting on the generator does exactly that.")
            elif 8 <= abs(ratio) <= 12 or 0.08 <= abs(ratio) <= 0.12:
                add("warning", f"{row['name']} is off by a factor of 10. Check the probe setting against the probe or cable you use.")
            elif not entry.get("ok", True):
                add("info", f"{row['name']} is {format_si(entry['value'], entry.get('unit'))}, "
                            f"{abs(entry.get('error_pct', 0)):.0f} percent from the expected {row['expected']}.")

    if not findings:
        add("ok", "The live settings match this step. If it still looks wrong, check the wiring and the parts.")
    order = {"problem": 0, "warning": 1, "info": 2, "ok": 3}
    findings.sort(key=lambda finding: order[finding["level"]])
    return findings


def spoken(findings):
    """A short spoken answer from the quick checks."""
    serious = [f for f in findings if f["level"] in {"problem", "warning"}]
    if not serious:
        return findings[0]["text"] + " I'm also asking the AI to look at everything; its answer will show in the Lab tab."
    lines = [f["text"] for f in serious[:2]]
    more = f" And {len(serious) - 2} more on screen." if len(serious) > 2 else ""
    fixes = " Say apply the fixes and I'll read them back first." if any(f["fix"] for f in serious) else ""
    return " ".join(lines) + more + fixes


DEBUG_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["summary", "causes", "fixes", "next_question"],
    "properties": {
        "summary": {"type": "string"},
        "causes": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["cause", "why", "check"],
            "properties": {"cause": {"type": "string"}, "why": {"type": "string"}, "check": {"type": "string"}}}},
        "fixes": {"type": "array", "items": {"type": "string"}},
        "next_question": {"type": ["string", "null"]},
    },
}

DEBUG = """You help an electronics student find what's wrong at their bench, in the middle of a lab. You get their
question, the current lab step (what to do, the cables, expected values, what was measured), quick-check findings from
the bench computer, a live read of every instrument's settings and measurements, and the recent conversation.

Find the most likely causes, most likely first. Be concrete: name the channel, the setting, the cable, the part.
Use the evidence in the data (a reading twice the expected value points to a 50 ohm setting; ten times to a probe
setting; a supply at its current limit to a short or a reversed part; a flat trace to a missing ground or an output
that is off). Don't invent readings.

- summary: at most three short sentences, spoken aloud. Most likely cause first, then what to do.
- causes: up to four. "why": the evidence. "check": one thing the student can look at or do.
- fixes: bench commands that fix settings, ONLY in the canonical forms listed under "commands". [] when the problem is
  wiring or parts. Never turn a supply output on unless the step powers the circuit.
- next_question: one question for the student when the data can't decide (for example "Is the probe's ground clip on
  GND?"), else null."""


def debug_context(bench, lab, question, findings, transcript, commands):
    """Everything the AI sees for a debug request. Reads only."""
    step = lab.step() if lab.plan and lab.session else None
    record = lab.session["steps"][lab.index] if step else {}
    return {
        "question": question or "Something isn't right. What should I check?",
        "lab": lab.plan["title"] if lab.plan else None,
        "step": ({"number": lab.index + 1, "title": step["title"], "do": step["do"], "check": step["check"],
                  "measure": [{**row, "measured": record.get("measured", {}).get(row["name"])} for row in step["measure"]],
                  "notes": record.get("notes", [])} if step else None),
        "cables": lab.connections() if lab.plan else [],
        "circuit": {"nodes": lab.plan["nodes"], "parts": lab.plan["components"]} if lab.plan else None,
        "quick_checks": findings,
        "bench_state": bench_state(bench),
        "instruments": {role: bench.profiles.get(role, {}).get("model") for role in bench.resources},
        "recent_conversation": transcript[-10:],
        "lab_log": (lab.session or {}).get("log", [])[-12:],
        "commands": commands.strip().splitlines(),
    }


async def ai_debug(http, context):
    import json
    answer = await ask(http, instructions=DEBUG, content=[{"type": "input_text", "text": json.dumps(context, default=str)}],
                       name="bench_debug", schema=DEBUG_SCHEMA, effort="low", max_tokens=2500, timeout=60)
    causes = [{key: str(cause.get(key, ""))[:400] for key in ("cause", "why", "check")}
              for cause in answer.get("causes", []) if isinstance(cause, dict)][:4]
    fixes = [str(fix)[:160] for fix in answer.get("fixes", []) if valid(str(fix))][:5]
    summary = str(answer.get("summary") or "").strip()[:600]
    if not summary:
        raise LabError("The AI didn't find anything to say.")
    question = answer.get("next_question")
    return {"summary": summary, "causes": causes, "fixes": fixes,
            "next_question": str(question)[:300] if question else None}
