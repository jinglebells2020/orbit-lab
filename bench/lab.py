"""Guided lab sessions.

The AI reads the handout into a plan for this bench. The session walks the plan with the person: one step at a time,
bench settings through the usual readback and yes, readings recorded as they happen, and a report at the end.
Numbers in the record only ever come from the instruments or from the person, never from the AI.
"""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import re
import time

import httpx

from .intent import Intent, parse, tidy

LAB_MODEL_DEFAULT = "gpt-6.1-terra"
MAX_TEXT = 60_000
MAX_FILE_BYTES = 12_000_000
DEVICES = ("supply", "generator", "scope", "dmm", "circuit")
PORTS = {
    "supply": ("+", "-"),
    "generator": ("CH1", "CH2", "Sync"),
    "scope": ("CH1", "CH2", "CH3", "CH4", "EXT"),
    "dmm": ("HI", "LO", "I"),
}
PORT_ALIASES = {
    "supply": {"+": r"\+|pos(?:itive)?|red|v\+|out\+|output \+|vout|out", "-": r"-|neg(?:ative)?|black|com|gnd|ground|0v|out-"},
    "generator": {"CH1": r"(?:ch|channel|output|out) ?1|ch1|output|out|main", "CH2": r"(?:ch|channel|output|out) ?2|ch2",
                  "Sync": r"sync(?: out(?:put)?)?|trig(?:ger)? out"},
    "scope": {"CH1": r"(?:ch|channel|chan) ?1|1", "CH2": r"(?:ch|channel|chan) ?2|2", "CH3": r"(?:ch|channel|chan) ?3|3",
              "CH4": r"(?:ch|channel|chan) ?4|4", "EXT": r"ext(?:ernal)?(?: trig(?:ger)?)?(?: in(?:put)?)?"},
    "dmm": {"HI": r"hi|high|v|v/?ω|v ?ohm|volts?|red|\+", "LO": r"lo|low|com|common|black|-|gnd", "I": r"i|a|amps?|current|ma|10 ?a"},
}
SI_UNITS = {"V", "A", "ohm", "Hz", "s", "dB", "deg", "W", "F", "H", "%"}
UNIT_WORDS = {"hertz": "Hz", "volt": "V", "volts": "V", "amp": "A", "amps": "A", "ampere": "A", "amperes": "A",
              "ohm": "ohm", "ohms": "ohm", "second": "s", "seconds": "s", "degree": "deg", "degrees": "deg",
              "decibel": "dB", "decibels": "dB", "db": "dB", "watt": "W", "watts": "W", "percent": "%"}
PREFIXES = {"giga": Decimal("1e9"), "mega": Decimal("1e6"), "kilo": Decimal("1e3"), "milli": Decimal("1e-3"),
            "micro": Decimal("1e-6"), "nano": Decimal("1e-9"), "": Decimal(1)}
READING = re.compile(
    r"\b(?:measures|reads|is at|measured)\s+(?P<minus>minus\s+)?(?P<number>-?\d+(?:\.\d+)?(?:e[-+]?\d+)?)\s+"
    r"(?P<prefix>giga|mega|kilo|milli|micro|nano)?(?P<unit>hertz|volts?|amps?|amperes?|ohms?|seconds?|degrees?|decibels?|db|watts?|percent)"
    r"(?P<rest>(?:\s+(?!on\b|between\b|at\b)[a-z]+){0,4})", re.I)

NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
           "eleven": 11, "twelve": 12, "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6,
           "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10}
STEP_NUMBER = r"(?P<n>\d{1,2}|" + "|".join(NUMBERS) + r")"
LAB = r"(?:lab|lab session|experiment|session|lab exercise)"
LAB_PHRASES = [
    ("start", re.compile(rf"^(?:ok(?:ay)? |alright |so )?(?:let'?s )?(?:start|begin|kick off|launch|run)(?: the| my| our| this)? {LAB}(?: now)?$")),
    ("next", re.compile(r"^(?:(?:ok(?:ay)?|alright|done|finished|got it|that'?s done)[, ]*)*(?:go |move |on )?(?:to |on to )?"
                        r"(?:the )?next(?: lab)? step(?: please)?$|^(?:what'?s|what is) next$|^next$|^(?:i'?m |we'?re )?done with (?:this|the) step$")),
    ("back", re.compile(r"^(?:go )?back(?: one| a)?(?: lab)?(?: step)?$|^(?:the )?previous(?: lab)? step$|^go to the previous step$")),
    ("goto", re.compile(rf"^(?:go to|jump to|skip to|move to|show(?: me)?|open)? ?(?:lab )?step {STEP_NUMBER}$")),
    ("current", re.compile(r"^(?:what(?:'s| is) (?:this|the current|the) (?:lab )?step|repeat (?:this |the )?(?:lab )?step|"
                           r"what do i do(?: now| next| here)?|read (?:me )?(?:this |the )?(?:lab )?step|where are we|lab status|"
                           r"what step are we on|which step are we on)$")),
    ("wiring", re.compile(r"^(?:show (?:me )?(?:the )?(?:lab )?(?:wiring|connections|wiring diagram|diagram|setup)|"
                          r"how do i (?:connect|wire|hook up|set up)(?: everything| this| it| the circuit| the bench)?|"
                          r"what (?:do i|should i) connect|how (?:is|should) (?:it|everything|this) (?:be )?(?:connected|wired))$")),
    ("expect", re.compile(r"^what should i (?:see|get|measure|expect)(?: here| now)?|^what(?:'s| is| are) (?:the )?expected(?: values?| results?)?$")),
    ("setup", re.compile(r"^(?:please )?(?:set up|setup|configure|prepare)(?: the bench for)? (?:this|the|the current)(?: lab)? step"
                         r"(?: on the bench)?$|^(?:run|do) (?:the bench (?:part|settings) (?:of|for) )?(?:this|the) (?:lab )?step$|"
                         r"^set up the instruments(?: for this step)?$|^do the bench part$")),
    ("measure", re.compile(r"^(?:take|do|make|run) (?:the |this step'?s |all the )?measurements?(?: for this step| now)?$|"
                           r"^measure (?:this|the) step$|^take this step'?s measurements$")),
    ("record", re.compile(r"^(?:record|save|log|keep|store) (?:that|this|it)(?: reading| measurement| value| result)?"
                          r"(?: (?:as|for|under) (?P<name>.+))?$")),
    ("note", re.compile(r"^(?:add (?:a )?(?:lab )?note|lab note|note|write down|take a note)[:,]? (?:that )?(?P<text>.+)$")),
    ("fixes", re.compile(r"^(?:apply|do|make|run) (?:the |those |these |your )?(?:suggested )?fix(?:es)?$|^fix it(?: for me)?$")),
    ("debug", re.compile(r"\b(?:debug|troubleshoot|diagnose)\b|\bsomething(?:'s| is) (?:wrong|off|weird)\b|"
                         r"\b(?:it'?s|this is|that'?s|nothing'?s?) not working\b|\bi (?:don'?t|can'?t|cannot) see\b|\bno signal\b|"
                         r"\bwhat'?s wrong\b|\bhelp me (?:fix|find)\b")),
    ("finish", re.compile(rf"^(?:finish|end|complete|wrap up)(?: the| my| our| this)? {LAB}(?: and (?:write|make|generate) (?:the |my )?report)?$|"
                          r"^(?:write|generate|make|create|build)(?: me)? (?:the |my |a |our )?(?:lab )?report$|^(?:we'?re|i'?m) (?:all )?done(?: with the lab)?$|"
                          r"^wrap (?:it|this) up$")),
]
WHY = re.compile(r"^(?:why|how come)\b|\bwhy (?:is|isn'?t|am|are|aren'?t|does|doesn'?t|do|don'?t|can'?t|won'?t)\b", re.I)


class LabError(Exception):
    pass


def lab_phrases():
    """Canonical lab commands for the router. Each one parses to a lab intent."""
    return "\n".join([
        "Start the lab", "Next lab step", "Previous lab step", "Go to lab step 3", "What is this lab step",
        "Show the lab wiring", "What should I see", "Set up this lab step", "Take this step's measurements",
        "Record that reading", "Record that reading as Vout", "Add lab note: the resistor got warm",
        "Debug the bench", "Apply the fixes", "Finish the lab and write the report",
    ])


def parse_lab(text):
    """A lab command, or None. Plain words only: the router maps everything else."""
    words = tidy(text)
    if not words:
        return None
    for action, pattern in LAB_PHRASES:
        match = pattern.search(words) if action == "debug" else pattern.fullmatch(words)
        if not match:
            continue
        if action == "goto":
            n = match["n"]
            return Intent("lab", "goto", int(n) if n.isdigit() else NUMBERS[n])
        if action == "record":
            original = re.search(r"\b(?:as|for|under)\s+(.+?)[.?!]*$", text.strip(), re.I) if match["name"] else None
            name = (original.group(1) if original else match["name"] or "").strip() or None
            return Intent("lab", "record", target=name)
        if action == "note":
            original = re.search(r"(?:note|down)[:,]?\s+(?:that\s+)?(.+)$", text.strip(), re.I)
            return Intent("lab", "note", target=(original.group(1) if original else match["text"]).strip())
        if action == "debug":
            return Intent("lab", "debug", target=text.strip()[:400])
        return Intent("lab", action)
    return None


def is_why(text):
    return bool(WHY.search(text.strip()))


# ---------------------------------------------------------------------------------------------------------------
# Readings


def reading_value(text):
    """The first instrument reading in a reply: (display text, SI value or None, SI unit or None)."""
    match = READING.search(text or "")
    if not match:
        return None
    try:
        number = Decimal(match["number"])
    except InvalidOperation:
        return None
    if match["minus"]:
        number = -number
    unit = UNIT_WORDS.get(match["unit"].lower(), match["unit"])
    prefix = (match["prefix"] or "").lower()
    rest = re.sub(r"\s+(?:voltage|frequency|current)$", "", match["rest"] or "", flags=re.I)
    display = f"{'-' if match['minus'] else ''}{match['number']} {prefix}{match['unit'].lower()}{rest}".strip()
    return display, number * PREFIXES[prefix], unit


def num_text(value):
    """A Decimal as plain digits: 2E+3 -> '2000'."""
    return None if value is None else format(Decimal(value), "f")


def same_reading(a, b):
    if a is None or b is None or a.kind != b.kind:
        return False
    return (a.value or None) == (b.value or None) and (a.channel or 1) == (b.channel or 1) and (a.target or None) == (b.target or None)


def format_si(value, unit):
    if value is None:
        return "—"
    value = Decimal(str(value))
    if unit in {"dB", "deg", "%"} or value == 0:
        return f"{float(value):.4g} {unit or ''}".strip()
    symbol = {"ohm": "Ω"}.get(unit, unit or "")
    for scale, prefix in ((Decimal("1e9"), "G"), (Decimal("1e6"), "M"), (Decimal("1e3"), "k"), (Decimal(1), ""),
                          (Decimal("1e-3"), "m"), (Decimal("1e-6"), "µ"), (Decimal("1e-9"), "n")):
        if abs(value) >= scale:
            return f"{float(value / scale):.4g} {prefix}{symbol}".strip()
    return f"{float(value):.3g} {symbol}".strip()


# ---------------------------------------------------------------------------------------------------------------
# The plan


def _nullable(kind):
    return {"type": [kind, "null"]}


PLAN_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["title", "objective", "summary", "equipment", "nodes", "components", "connections", "safety", "steps",
                 "questions", "report_sections", "warnings"],
    "properties": {
        "title": {"type": "string"},
        "objective": {"type": "string"},
        "summary": {"type": "string"},
        "equipment": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["item", "role", "note"],
            "properties": {"item": {"type": "string"}, "role": {"type": "string", "enum": [*DEVICES[:4], "part", "other"]},
                           "note": {"type": "string"}}}},
        "nodes": {"type": "array", "items": {"type": "string"}},
        "components": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["ref", "value", "between", "note"],
            "properties": {"ref": {"type": "string"}, "value": {"type": "string"},
                           "between": {"type": "array", "items": {"type": "string"}}, "note": {"type": "string"}}}},
        "connections": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["from_device", "from_port", "to_device", "to_port", "ground", "cable", "note", "steps"],
            "properties": {"from_device": {"type": "string", "enum": list(DEVICES)}, "from_port": {"type": "string"},
                           "to_device": {"type": "string", "enum": list(DEVICES)}, "to_port": {"type": "string"},
                           "ground": _nullable("string"), "cable": {"type": "string"}, "note": {"type": "string"},
                           "steps": {"type": "array", "items": {"type": "integer"}}}}},
        "safety": {"type": "array", "items": {"type": "string"}},
        "steps": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["title", "goal", "do", "bench", "measure", "check"],
            "properties": {
                "title": {"type": "string"}, "goal": {"type": "string"},
                "do": {"type": "array", "items": {"type": "string"}},
                "bench": {"type": "array", "items": {"type": "string"}},
                "measure": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False,
                    "required": ["name", "command", "expected", "expected_value", "unit", "tolerance_pct"],
                    "properties": {"name": {"type": "string"}, "command": _nullable("string"), "expected": {"type": "string"},
                                   "expected_value": _nullable("number"), "unit": _nullable("string"),
                                   "tolerance_pct": _nullable("number")}}},
                "check": {"type": "string"}}}},
        "questions": {"type": "array", "items": {"type": "string"}},
        "report_sections": {"type": "array", "items": {"type": "string"}},
        "warnings": {"type": "array", "items": {"type": "string"}},
    },
}

ANALYZE = """You are the lab partner for an electronics student. Their bench is run by voice: a computer controls the
instruments listed in "bench". Read the lab handout and turn it into a session plan for THIS bench.

Rules:
- Keep the handout's order, parts and numbers. Never invent a value the handout doesn't give or imply. If something
  needed is missing, add a warning and leave it out.
- steps: one per thing the student does at the bench, usually 3 to 10. Skip pure reading or pre-lab theory, but put
  theory values the student will compare against into "expected".
- do: short imperative lines a student can follow, one action each (build, wire, adjust, observe). Mention which cable
  goes where when the step changes the wiring.
- bench: settings the bench computer makes for the student in that step, written ONLY in the canonical command forms
  listed under "commands", with the handout's numbers (for example "Set generator channel 1 frequency to 1000 hertz").
  Put instrument settings here, never wiring. Include "Turn supply output on" or "Generator channel 1 output on" only
  when the step powers or drives the circuit. The bench reads every change back and waits for the student's yes.
- measure: values the student must record in that step. "command" is one canonical read command that measures it
  ("Read scope channel 2 peak to peak", "Read multimeter", "Read the current", "Read supply voltage"), or null when
  the bench can't measure it (the student types it in). "expected": the handout's or theory's value as short text with
  the formula if you computed it (for example "1.59 kHz (1/(2πRC))"). "expected_value": that number in SI base units
  (V, A, ohm, Hz, s, dB, deg) or null. "unit": that SI unit or null. "tolerance_pct": the handout's tolerance or null.
- check: one sentence on what the student should see if the step went right.
- nodes: the circuit's named nodes top to bottom, with ground last, named "GND" (for example ["Vin", "Vout", "GND"]).
  Use [] when there is no circuit.
- components: the circuit's parts. "between" lists the nodes each pin connects to (two for a resistor or capacitor).
- connections: every cable between an instrument and the circuit or another instrument. Ports: supply "+" and "-";
  generator "CH1", "CH2", "Sync"; scope "CH1" to "CH4" and "EXT"; dmm "HI", "LO", "I"; circuit: a node name.
  For a BNC lead or scope probe, put the node its ground clip goes to in "ground", else null. "cable": "BNC to clips",
  "BNC to BNC", "10x probe", "1x probe", "banana leads", "jumper"... "steps": the step numbers (from 1) that need
  the cable, or [] when every step does. Prefer the connected instruments; if the handout needs one that isn't
  connected, add a warning and suggest a substitute.
- safety: short and specific to this lab (current limit, capacitor polarity, max voltage). [] when nothing applies.
- questions: questions the handout asks the student to answer in the report.
- report_sections: the sections the handout asks for, else ["Objective", "Equipment", "Procedure", "Results",
  "Analysis", "Conclusion"].
- summary: two plain sentences on what the student will do and find.
- Write for a student: plain words, short sentences."""


def plan_request(text, bench_info, commands, file=None):
    """The request content for the plan: the handout text, an optional PDF or image, and what this bench has."""
    content = [{"type": "input_text", "text": json.dumps({"bench": bench_info, "commands": commands.strip().splitlines()})},
               {"type": "input_text", "text": "Lab handout:\n" + (text or "(see the attached file)")}]
    if file:
        name, media, data = file.get("name") or "handout", file.get("type") or "", file.get("data") or ""
        if media == "application/pdf":
            content.append({"type": "input_file", "filename": name, "file_data": f"data:application/pdf;base64,{data}"})
        elif media.startswith("image/"):
            content.append({"type": "input_image", "image_url": f"data:{media};base64,{data}"})
    return content


def lab_model():
    return (os.environ.get("OPENAI_BENCH_LAB_MODEL") or os.environ.get("OPENAI_BENCH_ROUTER_MODEL") or LAB_MODEL_DEFAULT).strip()


async def ask(http, *, instructions, content, name, schema, effort="medium", max_tokens=8000, timeout=120):
    """One structured answer from the Responses API. Raises LabError with a plain reason."""
    model = lab_model()
    if http is None or not model or model.lower() == "off":
        raise LabError("The AI isn't available: the bridge has no OpenAI key.")
    try:
        response = await http.post("responses", timeout=timeout, json={
            "model": model, "store": False, "reasoning": {"effort": effort},
            "instructions": instructions, "input": [{"role": "user", "content": content}],
            "text": {"format": {"type": "json_schema", "name": name, "strict": True, "schema": schema}},
            "max_output_tokens": max_tokens,
        })
    except httpx.TimeoutException as exc:
        raise LabError("The AI took too long to answer. Try again.") from exc
    except httpx.HTTPError as exc:
        raise LabError(f"Couldn't reach the AI ({type(exc).__name__}). Check the internet connection.") from exc
    if response.status_code == 401:
        raise LabError("The OpenAI key was rejected. Restart the bridge and paste a working key.")
    if response.status_code >= 400:
        try:
            detail = response.json().get("error", {}).get("message", "")[:200]
        except ValueError:
            detail = ""
        raise LabError(f"The AI refused the request ({response.status_code}). {detail}".strip())
    try:
        body = response.json()
        for message in body.get("output", []):
            if message.get("type") == "message":
                for part in message.get("content", []):
                    if part.get("type") == "output_text":
                        return json.loads(part["text"])
                    if part.get("type") == "refusal":
                        raise LabError("The AI declined to read that handout.")
    except (ValueError, TypeError, AttributeError) as exc:
        raise LabError("The AI's answer wasn't readable. Try again.") from exc
    if body.get("status") == "incomplete":
        raise LabError("The AI ran out of room before finishing. Try a shorter handout.")
    raise LabError("The AI returned no answer. Try again.")


def norm_port(device, port):
    """A port name in the bench's words: 'Output 1' -> 'CH1', 'COM' -> 'LO'. Circuit nodes keep their names."""
    port = str(port or "").strip()
    if device not in PORTS:
        return port[:40] or "?"
    words = port.lower()
    for name in PORTS[device]:
        if words == name.lower() or re.fullmatch(PORT_ALIASES[device][name], words):
            return name
    return PORTS[device][0]


def offline_plan(text):
    """A plan without the AI: numbered lines become steps, bench commands are recognised where they parse."""
    lines = [line.strip(" \t-•*") for line in (text or "").splitlines()]
    lines = [line for line in lines if line]
    title = next((line for line in lines if not re.match(r"^\d+[.)]", line)), "Lab session")[:80]
    numbered_lines = [line for line in lines if re.match(r"^(?:step\s*)?\d+[.):]\s*\S", line, re.I)]
    intro = []
    steps, current = [], None
    for line in lines:
        numbered = re.match(r"^(?:step\s*)?(\d+)[.):]\s*(.+)$", line, re.I)
        if numbered_lines and current is None and not numbered:
            intro.append(line)               # the title and introduction before step 1
            continue
        if numbered or current is None:
            current = {"title": _short(numbered.group(2) if numbered else line), "goal": "", "do": [], "bench": [],
                       "measure": [], "check": ""}
            steps.append(current)
            body = numbered.group(2) if numbered else line
        else:
            body = line
        for sentence in re.split(r"(?<=[.;])\s+", body):
            sentence = sentence.strip()
            if not sentence:
                continue
            intent = parse(sentence)
            if intent.kind != "help" and intent.kind not in {"lab", "hello", "joke", "confirm", "cancel", "repeat"}:
                (current["measure"] if _is_read(intent) else current["bench"]).append(
                    {"name": _reading_name(sentence), "command": sentence, "expected": "", "expected_value": None, "unit": None,
                     "tolerance_pct": None} if _is_read(intent) else sentence)
            else:
                current["do"].append(sentence)
    return {"title": title, "objective": " ".join(intro[1:])[:600], "summary": "Steps taken from your instructions without the AI.",
            "equipment": [], "nodes": [], "components": [], "connections": [], "safety": [], "steps": steps[:20],
            "questions": [], "report_sections": [], "warnings": ["The AI wasn't used, so there is no wiring diagram or expected values."]}


def _short(text, limit=80):
    """A step title: the first sentence, cut at a word if it's still long."""
    first = re.split(r"(?<=[.;])\s+", text.strip())[0].rstrip(".;")
    if len(first) <= limit:
        return first
    return first[:limit].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def _reading_name(sentence):
    """'Measure scope channel 2 amplitude.' -> 'Scope channel 2 amplitude'."""
    name = re.sub(r"^(?:measure|read|record|find|check)\s+(?:the\s+)?", "", sentence.strip().rstrip("."), flags=re.I)
    name = _short(name or sentence, 40)
    return name[:1].upper() + name[1:]


def _is_read(intent):
    from .planner import is_read
    return intent.kind not in {"settings", "capabilities", "inventory", "wiring"} and is_read(intent)


def clean_plan(raw, devices=()):
    """Check the AI's plan against the bench. Commands that don't parse become manual steps; ports get bench names."""
    plan = {key: raw.get(key) for key in PLAN_SCHEMA["properties"]}
    text = lambda value, limit=600: str(value or "").strip()[:limit]
    plan["title"] = text(plan["title"], 120) or "Lab session"
    plan["objective"], plan["summary"] = text(plan["objective"], 1200), text(plan["summary"], 1200)
    warnings = [text(w, 300) for w in plan.get("warnings") or [] if text(w)]
    plan["equipment"] = [{"item": text(e.get("item"), 120), "role": e.get("role") if e.get("role") in (*DEVICES[:4], "part", "other") else "other",
                          "note": text(e.get("note"), 200)} for e in plan.get("equipment") or [] if isinstance(e, dict)][:30]
    nodes = []
    for node in plan.get("nodes") or []:
        node = text(node, 24)
        if node and node not in nodes:
            nodes.append(node)
    plan["components"] = []
    for part in raw.get("components") or []:
        if not isinstance(part, dict):
            continue
        between = [text(n, 24) for n in part.get("between") or [] if text(n)]
        for node in between:
            if node not in nodes:
                nodes.append(node)
        plan["components"].append({"ref": text(part.get("ref"), 12) or "?", "value": text(part.get("value"), 24),
                                   "between": between[:4], "note": text(part.get("note"), 160)})
    plan["components"] = plan["components"][:24]
    steps = []
    for index, step in enumerate(raw.get("steps") or [], 1):
        if not isinstance(step, dict):
            continue
        do = [text(line, 300) for line in step.get("do") or [] if text(line)]
        bench = []
        for command in step.get("bench") or []:
            command = text(command, 160)
            intent = parse(command)
            if intent.kind == "help" or intent.kind == "lab":
                if command:
                    do.append(f"On the bench: {command}")
                    warnings.append(f"Step {index}: I can't do “{command}” by voice, so it's a manual step.")
            else:
                bench.append(command)
        measure = []
        for row in step.get("measure") or []:
            if not isinstance(row, dict):
                continue
            command = text(row.get("command"), 160) or None
            if command and not _is_read(parse(command)):
                command = None
            try:
                expected_value = float(row["expected_value"]) if row.get("expected_value") is not None else None
            except (TypeError, ValueError):
                expected_value = None
            unit = row.get("unit") if row.get("unit") in SI_UNITS else ({"Ω": "ohm", "ohms": "ohm", "°": "deg"}.get(row.get("unit")))
            try:
                tolerance = float(row["tolerance_pct"]) if row.get("tolerance_pct") is not None else None
            except (TypeError, ValueError):
                tolerance = None
            measure.append({"name": text(row.get("name"), 60) or f"Value {len(measure) + 1}", "command": command,
                            "expected": text(row.get("expected"), 120), "expected_value": expected_value, "unit": unit,
                            "tolerance_pct": tolerance})
        steps.append({"title": text(step.get("title"), 90) or f"Step {index}", "goal": text(step.get("goal"), 300),
                      "do": do[:14], "bench": bench[:6], "measure": measure[:10], "check": text(step.get("check"), 300)})
    if not steps:
        raise LabError("I couldn't find any steps in those instructions.")
    plan["steps"] = steps[:20]
    connections = []
    for cable in raw.get("connections") or []:
        if not isinstance(cable, dict):
            continue
        ends = []
        for side in ("from", "to"):
            device = cable.get(f"{side}_device") if cable.get(f"{side}_device") in DEVICES else "circuit"
            port = norm_port(device, cable.get(f"{side}_port"))
            if device == "circuit" and port not in nodes:
                nodes.append(port)
            ends.append((device, port))
        if ends[0][0] == "circuit" and ends[1][0] != "circuit":
            ends.reverse()                   # instrument first
        ground = text(cable.get("ground"), 24) or None
        if ground and ground not in nodes:
            nodes.append(ground)
        step_numbers = sorted({n for n in cable.get("steps") or [] if isinstance(n, int) and 1 <= n <= len(steps)})
        connections.append({"from_device": ends[0][0], "from_port": ends[0][1], "to_device": ends[1][0],
                            "to_port": ends[1][1], "ground": ground, "cable": text(cable.get("cable"), 40),
                            "note": text(cable.get("note"), 200), "steps": step_numbers})
    plan["connections"] = connections[:24]
    grounds = [n for n in nodes if re.fullmatch(r"gnd|ground|0 ?v|com(?:mon)?", n.lower())]
    plan["nodes"] = [n for n in nodes if n not in grounds] + grounds
    plan["safety"] = [text(s, 300) for s in plan.get("safety") or [] if text(s)][:10]
    plan["questions"] = [text(q, 600) for q in plan.get("questions") or [] if text(q)][:20]
    plan["report_sections"] = [text(s, 60) for s in plan.get("report_sections") or [] if text(s)][:12] or \
        ["Objective", "Equipment", "Procedure", "Results", "Analysis", "Conclusion"]
    needed = {e["role"] for e in plan["equipment"] if e["role"] in DEVICES[:4]}
    needed |= {c[f"{side}_device"] for c in connections for side in ("from", "to")} - {"circuit"}
    names = {"supply": "power supply", "generator": "waveform generator", "scope": "oscilloscope", "dmm": "multimeter"}
    for role in sorted(needed - set(devices)):
        warnings.append(f"This lab uses the {names[role]}, but it isn't connected.")
    plan["warnings"] = list(dict.fromkeys(warnings))[:20]
    return plan


async def analyze(http, text, bench_info, commands, file=None):
    if len(text or "") > MAX_TEXT:
        raise LabError(f"That handout is too long. Paste up to {MAX_TEXT // 1000} thousand characters.")
    if not (text or "").strip() and not file:
        raise LabError("Paste your lab instructions first.")
    raw = await ask(http, instructions=ANALYZE, content=plan_request(text, bench_info, commands, file),
                    name="lab_plan", schema=PLAN_SCHEMA, effort=os.environ.get("OPENAI_BENCH_LAB_EFFORT", "medium"))
    return clean_plan(raw, bench_info.get("connected", ()))


# ---------------------------------------------------------------------------------------------------------------
# The session


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "lab"


class Lab:
    """The current lab: its plan, the session record, debug and report status. Saved after every change."""

    def __init__(self, root=None):
        self.root = Path(root) if root else None
        self.id = None
        self.plan = None
        self.instructions = ""
        self.session = None
        self.debug = None
        self.report = None
        self.version = 0
        self.focus = 0
        self.jobs = []
        self.last_reading = None
        self.analyzing = False
        self.report_html = None          # the report when there is no folder to save it in
        self.load_latest()

    # persistence ---------------------------------------------------------------------------------------------
    @property
    def folder(self):
        return self.root / self.id if self.root and self.id else None

    def save(self):
        self.version += 1
        if self.folder is None:
            return
        self.folder.mkdir(parents=True, exist_ok=True)
        data = {"id": self.id, "plan": self.plan, "instructions": self.instructions, "session": self.session,
                "debug": self.debug, "report": self.report}
        temporary = self.folder / "lab.json.tmp"
        temporary.write_text(json.dumps(data, indent=1, ensure_ascii=False, default=str))
        temporary.replace(self.folder / "lab.json")

    def load_latest(self):
        if not self.root or not self.root.is_dir():
            return
        files = sorted(self.root.glob("*/lab.json"), key=lambda path: path.stat().st_mtime, reverse=True)
        for path in files[:1]:
            try:
                data = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            self.id, self.plan, self.instructions = data.get("id") or path.parent.name, data.get("plan"), data.get("instructions", "")
            self.session, self.debug, self.report = data.get("session"), data.get("debug"), data.get("report")
            if self.report and self.report.get("status") == "writing":
                self.report = {"status": "failed", "error": "The bridge restarted while the report was being written. Say write the report."}
            if self.debug and self.debug.get("status") == "thinking":
                self.debug["status"] = "done"

    # plan ---------------------------------------------------------------------------------------------------
    def load(self, plan, instructions=""):
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.id = f"{stamp}-{slug(plan['title'])}"
        self.plan, self.instructions = plan, instructions[:MAX_TEXT]
        self.session = self.debug = self.report = self.report_html = None
        self.last_reading = None
        self.save()

    def clear(self):
        self.id = self.plan = self.session = self.debug = self.report = self.report_html = None
        self.instructions = ""
        self.version += 1

    @property
    def active(self):
        return bool(self.session and not self.session.get("finished_at"))

    @property
    def index(self):
        return self.session["step"] if self.session else 0

    def step(self, index=None):
        index = self.index if index is None else index
        return self.plan["steps"][index] if self.plan and 0 <= index < len(self.plan["steps"]) else None

    def log(self, kind, text, **fields):
        if not self.session:
            return
        self.session["log"].append({"at": now(), "step": self.index + 1, "kind": kind, "text": str(text)[:600], **fields})
        del self.session["log"][:-400]

    # session ------------------------------------------------------------------------------------------------
    def start(self):
        if not self.plan:
            return "There's no lab loaded. Open the Lab tab and paste your instructions first."
        if self.active:
            return "The lab is already running. " + self.step_text()
        count = len(self.plan["steps"])
        self.session = {"started_at": now(), "finished_at": None, "step": 0, "log": [], "notes": [],
                        "steps": [{"status": "todo", "measured": {}, "extra": [], "notes": []} for _ in range(count)]}
        self.session["steps"][0]["status"] = "active"
        self.report = None
        self.log("lab", "Lab started")
        self.save()
        safety = f" Safety first: {self.plan['safety'][0]}" if self.plan.get("safety") else ""
        return f"Lab started: {self.plan['title']}, {count} steps.{safety} {self.step_text()}"

    def goto(self, index):
        if not self.active:
            return self.not_running()
        count = len(self.plan["steps"])
        if not 0 <= index < count:
            return f"There are {count} steps. Pick a step from 1 to {count}."
        old = self.session["steps"][self.index]
        if index > self.index and old["status"] == "active":
            old["status"] = "done"
        elif old["status"] == "active":
            old["status"] = "todo"
        self.session["step"] = index
        if self.session["steps"][index]["status"] != "done":
            self.session["steps"][index]["status"] = "active"
        self.log("lab", f"Moved to step {index + 1}")
        self.save()
        return self.step_text()

    def next(self):
        if not self.active:
            return self.not_running()
        if self.index + 1 >= len(self.plan["steps"]):
            self.session["steps"][self.index]["status"] = "done"
            self.save()
            missing = self.missing()
            gap = f" {missing} still {'has' if missing.startswith('1 ') else 'have'} no value." if missing else ""
            return f"That was the last step.{gap} Say finish the lab when you want the report."
        return self.goto(self.index + 1)

    def back(self):
        if not self.active:
            return self.not_running()
        if self.index == 0:
            return "This is the first step. " + self.step_text()
        return self.goto(self.index - 1)

    def not_running(self):
        if not self.plan:
            return "There's no lab loaded. Open the Lab tab and paste your instructions."
        if self.session and self.session.get("finished_at"):
            return "The lab is finished. The report is in the Lab tab. Say start the lab to run it again."
        return f"The lab “{self.plan['title']}” is ready. Say start the lab when you're set."

    def step_text(self, index=None, full=True):
        index = self.index if index is None else index
        step = self.step(index)
        if step is None:
            return self.not_running()
        count = len(self.plan["steps"])
        parts = [f"Step {index + 1} of {count}: {step['title']}."]
        if full:
            parts += [line if line.endswith((".", "!", "?")) else line + "." for line in step["do"][:3]]
            if len(step["do"]) > 3:
                parts.append(f"And {len(step['do']) - 3} more on screen.")
            if self.connections(index, new_only=True):
                parts.append("This step changes the wiring. Say show me the wiring to see it.")
            if step["bench"]:
                parts.append("Say set up this step and I'll set the instruments.")
            if any(row["command"] for row in step["measure"]):
                parts.append("Then say take the measurements.")
        return " ".join(parts)

    def connections(self, index=None, new_only=False):
        if not self.plan:
            return []
        index = self.index if index is None else index
        number = index + 1
        cables = [c for c in self.plan["connections"] if not c["steps"] or number in c["steps"]]
        if new_only:
            earlier = [c for c in self.plan["connections"] if not c["steps"] or (number - 1) in c["steps"]]
            cables = [c for c in cables if c["steps"] and c not in earlier] if index else cables
        return cables

    def wiring_text(self, index=None):
        if not self.plan:
            return self.not_running()
        cables = self.connections(index)
        self.focus += 1
        self.version += 1
        if not cables:
            return "This lab has no cables listed. The diagram is on screen in the Lab tab."
        names = {"supply": "supply", "generator": "generator", "scope": "scope", "dmm": "meter", "circuit": "circuit"}
        parts = []
        for cable in cables[:6]:
            far = cable["to_port"] if cable["to_device"] == "circuit" else f"{names[cable['to_device']]} {cable['to_port']}"
            line = f"{names[cable['from_device']]} {cable['from_port']} to {far}"
            if cable["ground"]:
                line += f", ground clip on {cable['ground']}"
            parts.append(line)
        extra = f" and {len(cables) - 6} more" if len(cables) > 6 else ""
        return "Wiring for this step: " + "; ".join(parts) + extra + ". The diagram is on screen."

    def expect_text(self):
        step = self.step()
        if step is None:
            return self.not_running()
        rows = [f"{row['name']} about {row['expected']}" for row in step["measure"] if row["expected"]]
        parts = [step["check"]] if step["check"] else []
        if rows:
            parts.append("Expected: " + "; ".join(rows[:4]) + ".")
        return " ".join(parts) or "The handout doesn't say what to expect for this step."

    def wiring_memory(self):
        """What each scope input sees in this step, in the wiring memory's words."""
        found = {}
        cables = self.connections()
        drives = {}
        for cable in cables:
            if cable["from_device"] == "generator" and cable["to_device"] == "circuit":
                drives[cable["to_port"]] = {"CH1": "generator 1", "CH2": "generator 2"}.get(cable["from_port"])
        for cable in cables:
            if cable["from_device"] == "scope" or cable["to_device"] == "scope":
                scope_end, other = ((cable["from_port"], (cable["to_device"], cable["to_port"])) if cable["from_device"] == "scope"
                                    else (cable["to_port"], (cable["from_device"], cable["from_port"])))
                place = "EXT" if scope_end == "EXT" else f"CHAN{scope_end[-1]}"
                if other[0] == "generator":
                    source = {"CH1": "generator 1", "CH2": "generator 2", "Sync": "generator sync"}[other[1]]
                elif other[0] == "supply":
                    source = "supply"
                elif other[0] == "circuit":
                    source = drives.get(other[1]) or "circuit output"
                else:
                    continue
                found[place] = source
        return found

    # readings ----------------------------------------------------------------------------------------------
    def observe(self, said, intent, reply_text, is_read):
        """Called after every bench reply during a session. Reads are logged and fill a matching slot."""
        if not self.active:
            return
        if intent is not None and intent.kind == "lab":
            return
        value = reading_value(reply_text) if is_read else None
        if value:
            self.last_reading = {"said": said, "text": reply_text, "display": value[0], "value": num_text(value[1]),
                                 "unit": value[2], "intent": [intent.kind, str(intent.value) if intent.value is not None else None,
                                                              intent.channel, intent.target] if intent else None}
            slot = self.matching_slot(intent)
            if slot is not None:
                self.fill(slot, self.last_reading, source="bench")
            self.log("reading", reply_text, said=said)
        else:
            self.log("bench", reply_text, said=said)
        self.save()

    def matching_slot(self, intent):
        step = self.step()
        if step is None or intent is None:
            return None
        matches = [row["name"] for row in step["measure"] if row["command"] and same_reading(parse(row["command"]), intent)]
        measured = self.session["steps"][self.index]["measured"]
        empty = [name for name in matches if name not in measured]
        # A second reading of the same quantity replaces the first; the log keeps both.
        return (empty or matches or [None])[0]

    def fill(self, name, reading, source="bench"):
        step = self.step()
        record = self.session["steps"][self.index]["measured"]
        row = next((r for r in step["measure"] if r["name"] == name), None)
        entry = {"display": reading["display"], "value": reading.get("value"), "unit": reading.get("unit"),
                 "source": source, "at": now(), "text": reading.get("text", "")}
        if row is not None and entry["value"] is not None and row["expected_value"] not in (None, 0) and \
                (row["unit"] is None or row["unit"] == entry["unit"]):
            error = (float(entry["value"]) - row["expected_value"]) / abs(row["expected_value"]) * 100
            entry["error_pct"] = round(error, 2)
            entry["ok"] = abs(error) <= (row["tolerance_pct"] if row["tolerance_pct"] is not None else 10)
        if row is None:
            self.session["steps"][self.index]["extra"].append({"name": name, **entry})
        else:
            record[name] = entry
        self.log("recorded", f"{name}: {entry['display']}")
        return entry

    def record(self, name=None):
        if not self.active:
            return self.not_running()
        if not self.last_reading:
            return "There's no reading to record yet. Ask for a measurement first."
        step = self.step()
        rows = [row["name"] for row in step["measure"]]
        target = None
        if name:
            wanted = tidy(name)
            target = next((r for r in rows if tidy(r) == wanted), None) or \
                next((r for r in rows if wanted in tidy(r) or tidy(r) in wanted), None) or name.strip()[:60]
        else:
            target = next((r for r in rows if r not in self.session["steps"][self.index]["measured"]), None) or \
                f"Reading {len(self.session['steps'][self.index]['extra']) + 1}"
        entry = self.fill(target, self.last_reading, source="voice")
        self.save()
        comparison = ""
        if "error_pct" in entry:
            comparison = f", {abs(entry['error_pct']):.1f} percent {'above' if entry['error_pct'] > 0 else 'below'} expected"
        return f"Recorded {target}: {entry['display']}{comparison}."

    def manual(self, step_index, name, text):
        """A value the person typed in. Units are read if present ('4.7 kohm', '1.6 kHz')."""
        if not self.session:
            raise LabError("Start the lab first.")
        old = self.session["step"]
        self.session["step"] = step_index
        try:
            value = typed_value(text)
            reading = {"display": text.strip()[:40], "value": num_text(value[0]) if value else None,
                       "unit": value[1] if value else None, "text": text}
            entry = self.fill(name, reading, source="typed")
        finally:
            self.session["step"] = old
        self.save()
        return entry

    def note(self, text):
        if not self.session:
            return "Start the lab first, then I'll keep your notes with each step."
        self.session["steps"][self.index]["notes"].append({"at": now(), "text": text[:600]})
        self.log("note", text)
        self.save()
        return "Noted."

    def missing(self):
        if not self.session:
            return ""
        gaps = [f"{row['name']} in step {i + 1}" for i, step in enumerate(self.plan["steps"]) for row in step["measure"]
                if row["name"] not in self.session["steps"][i]["measured"]]
        if not gaps:
            return ""
        return gaps[0] if len(gaps) == 1 else f"{len(gaps)} values, like {gaps[0]},"

    def finish(self):
        if not self.plan:
            return self.not_running()
        if not self.session:
            return "The lab hasn't started, so there's nothing to report yet. Say start the lab."
        if not self.session.get("finished_at"):
            self.session["finished_at"] = now()
            if self.session["steps"][self.index]["status"] == "active":
                self.session["steps"][self.index]["status"] = "done"
            self.log("lab", "Lab finished")
        self.report = {"status": "writing", "started_at": now()}
        self.jobs.append(("report", None))
        self.save()
        missing = self.missing()
        gap = f" Note: {missing} {'was' if missing and not missing[0].isdigit() else 'were'} never measured." if missing else ""
        return f"Lab finished. I'm writing your report now; it'll appear in the Lab tab in under a minute.{gap}"

    # debug -------------------------------------------------------------------------------------------------
    def start_debug(self, question, findings):
        self.debug = {"question": question, "at": now(), "status": "thinking", "findings": findings,
                      "summary": None, "causes": [], "fixes": [f["fix"] for f in findings if f.get("fix")], "error": None}
        self.jobs.append(("debug", question))
        if self.session:
            self.log("debug", question or "Debug requested")
        self.save()

    def finish_debug(self, result=None, error=None):
        if not self.debug:
            return
        self.debug["status"] = "done" if result else "failed"
        if result:
            self.debug["summary"], self.debug["causes"] = result["summary"], result["causes"]
            fixes = list(dict.fromkeys([*self.debug["fixes"], *result["fixes"]]))
            self.debug["fixes"] = fixes[:6]
            self.debug["next_question"] = result.get("next_question")
        self.debug["error"] = error
        self.save()

    # state -------------------------------------------------------------------------------------------------
    def summary(self):
        step = self.step() if self.plan else None
        return {"version": self.version, "loaded": bool(self.plan), "active": self.active, "analyzing": self.analyzing,
                "finished": bool(self.session and self.session.get("finished_at")),
                "title": self.plan["title"] if self.plan else None,
                "step": self.index + 1 if self.session else None,
                "steps": len(self.plan["steps"]) if self.plan else 0,
                "step_title": step["title"] if step and self.session else None,
                "report": (self.report or {}).get("status"), "debug": (self.debug or {}).get("status"),
                "focus": self.focus}

    def full(self):
        return {"id": self.id, "plan": self.plan, "session": self.session, "debug": self.debug, "report": self.report,
                "summary": self.summary(), "instructions": self.instructions}


def typed_value(text):
    match = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?(?:e[-+]?\d+)?)\s*([a-zA-Zµμ°%Ω/]*)\s*", text or "")
    if not match:
        return None
    number, unit = Decimal(match.group(1)), match.group(2)
    if not unit:
        return number, None
    symbols = {"V": "V", "A": "A", "Hz": "Hz", "s": "s", "dB": "dB", "deg": "deg", "°": "deg", "%": "%", "Ω": "ohm",
               "ohm": "ohm", "ohms": "ohm", "W": "W", "F": "F", "H": "H"}
    scales = {"G": Decimal("1e9"), "M": Decimal("1e6"), "k": Decimal("1e3"), "K": Decimal("1e3"), "m": Decimal("1e-3"),
              "u": Decimal("1e-6"), "µ": Decimal("1e-6"), "μ": Decimal("1e-6"), "n": Decimal("1e-9"), "p": Decimal("1e-12")}
    if unit in symbols:
        return number, symbols[unit]
    if unit[0] in scales and unit[1:] in symbols:
        return number * scales[unit[0]], symbols[unit[1:]]
    if unit.lower() in {"kohm", "kohms"}:
        return number * 1000, "ohm"
    return number, None
