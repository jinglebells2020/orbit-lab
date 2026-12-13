"""The lab report: the record from the session, laid out as a document, with the AI writing only the prose.

Tables, values, screenshots and plots come straight from the session record. The AI gets that record and writes the
abstract, the analysis, the answers and the conclusion. If the AI is unavailable the report still has every number.
"""
import base64
from datetime import datetime
from html import escape
import io
import json
import math
from pathlib import Path

from .diagram import wiring_svg
from .lab import LabError, ask, format_si

PROSE_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["abstract", "procedure", "analysis", "error_sources", "answers", "conclusion"],
    "properties": {
        "abstract": {"type": "string"},
        "procedure": {"type": "string"},
        "analysis": {"type": "array", "items": {"type": "string"}},
        "error_sources": {"type": "array", "items": {"type": "string"}},
        "answers": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["question", "answer"],
            "properties": {"question": {"type": "string"}, "answer": {"type": "string"}}}},
        "conclusion": {"type": "string"},
    },
}

PROSE = """Write the prose parts of a student's electronics lab report from the session record below.

- Use only the numbers in the record. When a value wasn't measured, say it wasn't measured. Never make one up.
- Compare measured with expected values and explain the differences with physical reasons that fit the data
  (part tolerance, loading, the generator's 50 ohm setting, probe settings, measurement resolution, noise).
- abstract: three or four sentences: what was done, the key results with numbers, the main conclusion.
- procedure: one paragraph in the past tense, from the steps and the log.
- analysis: two to four paragraphs.
- error_sources: up to five short items that fit this lab and its data.
- answers: one per question in "questions", in the same order, answered from the data and theory.
- conclusion: two or three sentences.
- Plain academic English, first person plural ("we measured")."""


def response_rows(rows):
    """Frequency response rows as plain floats: (Hz, Vin, Vout, gain dB, phase deg)."""
    clean = []
    for row in rows or []:
        try:
            clean.append(tuple(None if value is None else float(value) for value in row[:5]))
        except (TypeError, ValueError):
            continue
    return [row for row in clean if row[0] and row[3] is not None]


def report_data(lab, bench):
    """The full session record for the report. Reads files only; no instrument traffic."""
    plan, session = lab.plan, lab.session or {}
    records = session.get("steps") or [{} for _ in plan["steps"]]
    steps = []
    for index, step in enumerate(plan["steps"]):
        record = records[index] if index < len(records) else {}
        measured = record.get("measured", {})
        rows = []
        for row in step["measure"]:
            entry = measured.get(row["name"])
            rows.append({"name": row["name"], "expected": row["expected"], "expected_value": row["expected_value"],
                         "unit": row["unit"], "measured": entry["display"] if entry else None,
                         "value": entry.get("value") if entry else None, "error_pct": entry.get("error_pct") if entry else None,
                         "ok": entry.get("ok") if entry else None, "source": entry.get("source") if entry else None})
        for extra in record.get("extra", []):
            rows.append({"name": extra["name"], "expected": "", "expected_value": None, "unit": extra.get("unit"),
                         "measured": extra["display"], "value": extra.get("value"), "error_pct": None, "ok": None,
                         "source": extra.get("source")})
        log = [entry for entry in session.get("log", []) if entry.get("step") == index + 1]
        steps.append({"number": index + 1, "title": step["title"], "goal": step["goal"], "do": step["do"],
                      "bench": step["bench"], "check": step["check"], "status": record.get("status", "todo"),
                      "measurements": rows, "notes": [n["text"] for n in record.get("notes", [])],
                      "settings": [entry["text"] for entry in log if entry["kind"] == "bench"][-8:],
                      "captures": [entry["file"] for entry in log if entry["kind"] == "capture" and entry.get("file")]})
    instruments = [{"role": tool.get("role"), "model": tool.get("model"), "vendor": tool.get("vendor"),
                    "serial": tool.get("serial")} for tool in bench.inventory_records() if tool.get("role")]
    return {"title": plan["title"], "objective": plan["objective"], "summary": plan["summary"],
            "started_at": session.get("started_at"), "finished_at": session.get("finished_at"),
            "equipment": plan["equipment"], "instruments": instruments, "components": plan["components"],
            "nodes": plan["nodes"], "connections": plan["connections"], "safety": plan["safety"],
            "questions": plan["questions"], "sections": plan["report_sections"], "warnings": plan["warnings"],
            "steps": steps, "responses": [{"step": r.get("step"), "rows": response_rows(r.get("rows"))}
                                          for r in session.get("responses", [])],
            "log": session.get("log", [])[-150:],
            "models": {tool["role"]: tool["model"] for tool in instruments if tool.get("model")}}


def prose_input(data):
    """The record the AI writes from: no images, no SVG, numbers as text."""
    keep = {key: data[key] for key in ("title", "objective", "summary", "started_at", "finished_at", "equipment",
                                       "instruments", "components", "connections", "safety", "questions", "warnings")}
    keep["steps"] = [{key: step[key] for key in ("number", "title", "goal", "do", "bench", "check", "status",
                                                 "measurements", "notes", "settings")} for step in data["steps"]]
    keep["frequency_response"] = [{"step": r["step"], "rows_hz_vin_vout_gain_db_phase_deg": r["rows"]} for r in data["responses"]]
    keep["log"] = [f"{entry['at']} step {entry['step']} {entry['kind']}: {entry['text']}" for entry in data["log"][-60:]]
    return keep


async def write_prose(http, data):
    answer = await ask(http, instructions=PROSE, content=[{"type": "input_text", "text": json.dumps(prose_input(data), default=str)}],
                       name="lab_report", schema=PROSE_SCHEMA, effort="medium", max_tokens=6000, timeout=150)
    clean = lambda value, limit: str(value or "").strip()[:limit]
    return {"abstract": clean(answer.get("abstract"), 2000), "procedure": clean(answer.get("procedure"), 3000),
            "analysis": [clean(p, 3000) for p in answer.get("analysis", []) if clean(p, 10)][:6],
            "error_sources": [clean(e, 300) for e in answer.get("error_sources", []) if clean(e, 3)][:6],
            "answers": [{"question": clean(a.get("question"), 600), "answer": clean(a.get("answer"), 3000)}
                        for a in answer.get("answers", []) if isinstance(a, dict)][:20],
            "conclusion": clean(answer.get("conclusion"), 1500)}


def bode_svg(rows):
    """Gain and phase against log frequency, two stacked plots."""
    if len(rows) < 2:
        return ""
    width, height, pad_l, pad_r, pad_t = 760, 200, 64, 20, 18
    f = [math.log10(r[0]) for r in rows]
    f0, f1 = math.floor(min(f)), math.ceil(max(f))
    if f1 == f0:
        f1 += 1
    x = lambda value: pad_l + (math.log10(value) - f0) / (f1 - f0) * (width - pad_l - pad_r)
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {2 * height + 40}" width="{width}" '
             f'font-family="system-ui, sans-serif" font-size="11">']
    series = [("Gain (dB)", [r[3] for r in rows], "#2f6fc4", 0)]
    if any(r[4] is not None for r in rows):
        series.append(("Phase (°)", [r[4] for r in rows], "#d03a55", height + 30))
    for label, values, color, top in series:
        points = [(r[0], v) for r, v in zip(rows, values) if v is not None]
        if not points:
            continue
        lo, hi = min(v for _, v in points), max(v for _, v in points)
        step = 10 if label.startswith("Gain") else 45
        lo, hi = math.floor(lo / step) * step, math.ceil(hi / step) * step
        if hi == lo:
            hi += step
        y = lambda value, lo=lo, hi=hi, top=top: top + pad_t + (hi - value) / (hi - lo) * (height - pad_t - 26)
        parts.append(f'<text x="8" y="{top + 12}" fill="#333" font-weight="600">{label}</text>')
        for decade in range(f0, f1 + 1):
            gx = x(10 ** decade)
            parts.append(f'<line x1="{gx:.1f}" y1="{top + pad_t}" x2="{gx:.1f}" y2="{top + height - 26}" stroke="#ddd"/>')
            name = {0: "1 Hz", 1: "10 Hz", 2: "100 Hz", 3: "1 kHz", 4: "10 kHz", 5: "100 kHz", 6: "1 MHz", 7: "10 MHz"}.get(decade, f"1e{decade}")
            parts.append(f'<text x="{gx:.1f}" y="{top + height - 10}" text-anchor="middle" fill="#555">{name}</text>')
        value = lo
        while value <= hi + 1e-9:
            gy = y(value)
            parts.append(f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{width - pad_r}" y2="{gy:.1f}" stroke="#eee"/>')
            parts.append(f'<text x="{pad_l - 6}" y="{gy + 4:.1f}" text-anchor="end" fill="#555">{value:g}</text>')
            value += step if (hi - lo) / step <= 8 else step * 2
        path = " ".join(f"{'M' if i == 0 else 'L'}{x(fr):.1f},{y(v):.1f}" for i, (fr, v) in enumerate(points))
        parts.append(f'<path d="{path}" fill="none" stroke="{color}" stroke-width="2"/>')
        parts += [f'<circle cx="{x(fr):.1f}" cy="{y(v):.1f}" r="2.6" fill="{color}"/>' for fr, v in points]
    parts.append("</svg>")
    return "\n".join(parts)


def image_data(bench, name):
    """A capture as a small PNG data URL, or None."""
    path = bench.captures.files.get(name) if bench else None
    if not path or not Path(path).exists():
        return None
    raw = Path(path).read_bytes()
    if Path(path).suffix.lower() == ".bmp":
        try:
            from PIL import Image
            with Image.open(io.BytesIO(raw)) as picture:
                buffer = io.BytesIO()
                picture.convert("RGB").save(buffer, "PNG", optimize=True)
                raw = buffer.getvalue()
        except Exception:
            return None
    elif Path(path).suffix.lower() != ".png":
        return None
    return "data:image/png;base64," + base64.b64encode(raw).decode()


def when(text):
    try:
        return datetime.fromisoformat(text).astimezone().strftime("%d %b %Y, %H:%M")
    except (TypeError, ValueError):
        return "—"


def duration(start, end):
    try:
        minutes = int((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() // 60)
    except (TypeError, ValueError):
        return ""
    return f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{minutes} min"


CSS = """
:root{--ink:#000;--soft:#5c5c5c;--line:#e3e3e3;--wash:#f5f5f5;--lime:#e4ff84}
body{font:16px/1.6 "SF Pro Text",-apple-system,BlinkMacSystemFont,"Helvetica Neue","Segoe UI",system-ui,sans-serif;color:var(--ink);
max-width:880px;margin:56px auto;padding:0 32px;-webkit-font-smoothing:antialiased}
h1,h2,h3{font-weight:400;font-family:"SF Pro Display",-apple-system,BlinkMacSystemFont,"Helvetica Neue",system-ui,sans-serif}
h1{font-size:48px;line-height:1.05;letter-spacing:-.03em;margin:0 0 12px}
h2{font-size:28px;letter-spacing:-.02em;margin:52px 0 14px}h3{font-size:19px;margin:30px 0 8px}
.meta{color:var(--soft);font-size:14px;margin:0}.muted{color:var(--soft)}
table{border-collapse:collapse;width:100%;margin:12px 0 18px;font-size:14px;font-variant-numeric:tabular-nums}
th,td{border-bottom:1px solid var(--line);padding:9px 10px;text-align:left;vertical-align:top}
th{font-weight:400;color:var(--soft);font-size:13px}td.num{white-space:nowrap}
.ok{color:#2e9e48}.off{color:#d4382c}
.figure{margin:18px 0;text-align:center}.figure svg,.figure img{max-width:100%;height:auto;border:1px solid var(--line);border-radius:20px}
.caption{font-size:13px;color:var(--soft);margin-top:6px}
.note{background:var(--lime);border-radius:14px;padding:10px 16px;margin:8px 0;font-size:14.5px}
.ai{padding-left:18px;border-left:3px solid var(--lime)}.qa dt{font-weight:500;margin-top:16px}.qa dd{margin:4px 0 0 0}
.log{font-size:12.5px;color:var(--soft)}
@media print{body{margin:0;max-width:none}h2{break-after:avoid}.figure,table{break-inside:avoid}.noprint{display:none}}
"""


def render_html(data, prose, bench=None, error=None):
    e = lambda text: escape(str(text or ""))
    out = [f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>{e(data['title'])} · Lab report</title>"
           f"<meta name='viewport' content='width=device-width,initial-scale=1'><style>{CSS}</style></head><body>"]
    out.append(f"<h1>{e(data['title'])}</h1><p class='meta'>Lab report · {when(data['started_at'])}"
               f"{' · ' + duration(data['started_at'], data['finished_at']) if data['finished_at'] else ''} · recorded with Bench Partner</p>")
    if error:
        out.append(f"<p class='note noprint'>The AI-written parts are missing: {e(error)} The tables below are complete.</p>")
    if prose and prose.get("abstract"):
        out.append(f"<h2>Abstract</h2><div class='ai'><p>{e(prose['abstract'])}</p></div>")
    out.append(f"<h2>Objective</h2><p>{e(data['objective'] or data['summary'])}</p>")

    out.append("<h2>Equipment</h2><table><tr><th>Instrument</th><th>Model</th><th>Serial</th></tr>")
    names = {"supply": "DC power supply", "generator": "Waveform generator", "scope": "Oscilloscope", "dmm": "Multimeter"}
    for tool in data["instruments"]:
        out.append(f"<tr><td>{e(names.get(tool['role'], tool['role']))}</td><td>{e(tool['vendor'])} {e(tool['model'])}</td>"
                   f"<td>{e(tool['serial']) or '—'}</td></tr>")
    for item in data["equipment"]:
        if item["role"] in {"part", "other"}:
            out.append(f"<tr><td>{e(item['item'])}</td><td colspan='2' class='muted'>{e(item['note'])}</td></tr>")
    out.append("</table>")
    if data["components"]:
        out.append("<table><tr><th>Part</th><th>Value</th><th>Connects</th><th>Note</th></tr>")
        for part in data["components"]:
            out.append(f"<tr><td>{e(part['ref'])}</td><td>{e(part['value'])}</td><td>{e(' – '.join(part['between']))}</td>"
                       f"<td class='muted'>{e(part['note'])}</td></tr>")
        out.append("</table>")

    out.append("<h2>Setup</h2>")
    if data["connections"] or data["nodes"]:
        plan = {key: data[key] for key in ("connections", "nodes", "components", "equipment")}
        out.append(f"<div class='figure'>{wiring_svg(plan, None, 'light', data['models'])}"
                   "<div class='caption'>Figure 1. Wiring between the instruments and the circuit.</div></div>")
    for line in data["safety"]:
        out.append(f"<p class='note'>Safety: {e(line)}</p>")

    out.append("<h2>Procedure</h2>")
    if prose and prose.get("procedure"):
        out.append(f"<div class='ai'><p>{e(prose['procedure'])}</p></div>")
    figure = 2
    for step in data["steps"]:
        status = {"done": "", "active": " (in progress when the lab ended)", "todo": " (not done)"}.get(step["status"], "")
        out.append(f"<h3>Step {step['number']}: {e(step['title'])}{e(status)}</h3>")
        if step["goal"]:
            out.append(f"<p class='muted'>{e(step['goal'])}</p>")
        if step["do"]:
            out.append("<ol>" + "".join(f"<li>{e(line)}</li>" for line in step["do"]) + "</ol>")
        if step["settings"]:
            out.append("<p class='muted'>Bench settings applied:</p><ul class='log'>" +
                       "".join(f"<li>{e(line)}</li>" for line in step["settings"]) + "</ul>")
        if step["measurements"]:
            out.append(measurement_table(step["measurements"]))
        for note in step["notes"]:
            out.append(f"<p class='note'>Note: {e(note)}</p>")
        for name in step["captures"]:
            url = image_data(bench, name)
            if url:
                out.append(f"<div class='figure'><img src='{url}' alt='Screenshot for step {step['number']}'>"
                           f"<div class='caption'>Figure {figure}. Step {step['number']} screenshot.</div></div>")
                figure += 1

    out.append("<h2>Results</h2>")
    all_rows = [(step["number"], row) for step in data["steps"] for row in step["measurements"]]
    if all_rows:
        out.append("<table><tr><th>Step</th><th>Quantity</th><th>Expected</th><th>Measured</th><th>Error</th></tr>")
        for number, row in all_rows:
            out.append(f"<tr><td>{number}</td><td>{e(row['name'])}</td><td>{e(row['expected']) or '—'}</td>"
                       f"<td class='num'>{e(row['measured']) if row['measured'] else '<span class=muted>not measured</span>'}</td>"
                       f"<td class='num'>{error_cell(row)}</td></tr>")
        out.append("</table>")
    else:
        out.append("<p class='muted'>No measurements were recorded.</p>")
    for response in data["responses"]:
        rows = response["rows"]
        if not rows:
            continue
        out.append(f"<div class='figure'>{bode_svg(rows)}<div class='caption'>Figure {figure}. Frequency response"
                   f"{' measured in step ' + str(response['step']) if response.get('step') else ''}.</div></div>")
        figure += 1
        out.append("<table><tr><th>Frequency</th><th>Vin</th><th>Vout</th><th>Gain</th><th>Phase</th></tr>" + "".join(
            f"<tr><td class='num'>{format_si(r[0], 'Hz')}</td><td class='num'>{format_si(r[1], 'V')}</td>"
            f"<td class='num'>{format_si(r[2], 'V')}</td><td class='num'>{r[3]:.2f} dB</td>"
            f"<td class='num'>{'—' if r[4] is None else f'{r[4]:.1f}°'}</td></tr>" for r in rows) + "</table>")

    if prose and prose.get("analysis"):
        out.append("<h2>Analysis</h2><div class='ai'>" + "".join(f"<p>{e(p)}</p>" for p in prose["analysis"]) + "</div>")
        if prose.get("error_sources"):
            out.append("<h3>Sources of error</h3><ul>" + "".join(f"<li>{e(item)}</li>" for item in prose["error_sources"]) + "</ul>")
    if data["questions"]:
        out.append("<h2>Questions</h2><dl class='qa'>")
        answers = (prose or {}).get("answers", [])
        for index, question in enumerate(data["questions"]):
            answer = answers[index]["answer"] if index < len(answers) else ""
            out.append(f"<dt>{index + 1}. {e(question)}</dt><dd class='ai'>{e(answer) or '<span class=muted>Not answered.</span>'}</dd>")
        out.append("</dl>")
    if prose and prose.get("conclusion"):
        out.append(f"<h2>Conclusion</h2><div class='ai'><p>{e(prose['conclusion'])}</p></div>")

    out.append("<h2>Appendix: session log</h2><table class='log'><tr><th>Time</th><th>Step</th><th>Event</th></tr>")
    for entry in data["log"]:
        time = entry["at"][11:19] if len(entry.get("at", "")) > 18 else entry.get("at", "")
        out.append(f"<tr><td>{e(time)}</td><td>{entry.get('step', '')}</td><td>{e(entry['text'])}</td></tr>")
    out.append("</table><p class='meta'>Values in the tables come from the instruments or were typed by the student. "
               "Highlighted paragraphs were drafted by AI from that record; check them before you hand this in.</p></body></html>")
    return "\n".join(out)


def error_cell(row):
    if row.get("error_pct") is None:
        return "—"
    mark = "ok" if row.get("ok") else "off"
    return f"<span class='{mark}'>{row['error_pct']:+.1f}%</span>"


def measurement_table(rows):
    lines = ["<table><tr><th>Quantity</th><th>Expected</th><th>Measured</th><th>Error</th><th>Source</th></tr>"]
    for row in rows:
        lines.append(f"<tr><td>{escape(row['name'])}</td><td>{escape(row['expected'] or '—')}</td>"
                     f"<td class='num'>{escape(row['measured'] or '—')}</td><td class='num'>{error_cell(row)}</td>"
                     f"<td class='muted'>{escape({'bench': 'instrument', 'voice': 'instrument', 'typed': 'typed'}.get(row['source'] or '', '—'))}</td></tr>")
    lines.append("</table>")
    return "".join(lines)


def pct(row):
    return "—" if row.get("error_pct") is None else f"{row['error_pct']:+.1f}%"


def render_markdown(data, prose, error=None):
    lines = [f"# {data['title']}", "", f"Lab report · {when(data['started_at'])}", ""]
    if error:
        lines += [f"> The AI-written parts are missing: {error}", ""]
    if prose and prose.get("abstract"):
        lines += ["## Abstract", "", prose["abstract"], ""]
    lines += ["## Objective", "", data["objective"] or data["summary"], "", "## Equipment", ""]
    lines += [f"- {tool['vendor']} {tool['model']} ({tool['role']})" for tool in data["instruments"]]
    lines += [f"- {part['ref']} {part['value']}" for part in data["components"]]
    lines += ["", "## Setup", ""]
    for cable in data["connections"]:
        lines.append(f"- {cable['from_device']} {cable['from_port']} → {cable['to_device']} {cable['to_port']}"
                     f"{' (ground clip ' + cable['ground'] + ')' if cable.get('ground') else ''} {cable.get('cable', '')}".rstrip())
    lines += ["", "## Procedure", ""]
    if prose and prose.get("procedure"):
        lines += [prose["procedure"], ""]
    for step in data["steps"]:
        lines += [f"### Step {step['number']}: {step['title']}", ""]
        lines += [f"{i}. {line}" for i, line in enumerate(step["do"], 1)]
        if step["measurements"]:
            lines += ["", "| Quantity | Expected | Measured | Error |", "|---|---|---|---|"]
            lines += [f"| {r['name']} | {r['expected'] or '—'} | {r['measured'] or 'not measured'} | {pct(r)} |"
                      for r in step["measurements"]]
        lines += [f"> Note: {note}" for note in step["notes"]]
        lines.append("")
    if prose and prose.get("analysis"):
        lines += ["## Analysis", "", *[p + "\n" for p in prose["analysis"]]]
    if data["questions"]:
        lines += ["## Questions", ""]
        answers = (prose or {}).get("answers", [])
        for index, question in enumerate(data["questions"]):
            lines += [f"**{index + 1}. {question}**", "", answers[index]["answer"] if index < len(answers) else "Not answered.", ""]
    if prose and prose.get("conclusion"):
        lines += ["## Conclusion", "", prose["conclusion"], ""]
    return "\n".join(lines)


def save(folder, data, prose, bench=None, error=None):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    html = render_html(data, prose, bench, error)
    (folder / "report.html").write_text(html)
    (folder / "report.md").write_text(render_markdown(data, prose, error))
    return folder / "report.html"
