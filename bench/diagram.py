"""Wiring diagram for a lab plan: instruments, cables and the circuit, drawn as one SVG.

Sources sit on the left, measuring instruments on the right, the circuit in the middle. Circuit nodes are horizontal
rails; parts stand between the rails they connect. Cables use the instruments' own channel colours, and a step
highlights the cables it needs.
"""
from html import escape
import re

LEFT = ("supply", "generator")
RIGHT = ("scope", "dmm")
TITLES = {"supply": "DC power supply", "generator": "Waveform generator", "scope": "Oscilloscope", "dmm": "Multimeter"}
PORTS = {"supply": ("+", "-"), "generator": ("CH1", "CH2", "Sync"), "scope": ("CH1", "CH2", "CH3", "CH4", "EXT"),
         "dmm": ("HI", "LO", "I")}
THEMES = {
    "dark": {"bg": "#0c1011", "panel": "#131a1b", "line": "#2f393a", "text": "#eff4f1", "dim": "#98a5a4", "rail": "#5d6b69",
             "part": "#d9e2de", "badge": "#0c1011",
             "ports": {("scope", "CH1"): "#f2d64b", ("scope", "CH2"): "#5fe39a", ("scope", "CH3"): "#6aa8f0",
                       ("scope", "CH4"): "#f2788a", ("scope", "EXT"): "#c7c4bd", ("generator", "CH1"): "#f7c35c",
                       ("generator", "CH2"): "#7fe0b0", ("generator", "Sync"): "#d79be8", ("supply", "+"): "#ff7a6e",
                       ("supply", "-"): "#a5adb0", ("dmm", "HI"): "#ff7a6e", ("dmm", "LO"): "#a5adb0", ("dmm", "I"): "#ffad5c"}},
    "light": {"bg": "#ffffff", "panel": "#f5f5f5", "line": "#d6d6d6", "text": "#000000", "dim": "#5c5c5c", "rail": "#8c8c8c",
              "part": "#1a1a1a", "badge": "#ffffff",
              "ports": {("scope", "CH1"): "#b58b00", ("scope", "CH2"): "#18a058", ("scope", "CH3"): "#2f6fc4",
                        ("scope", "CH4"): "#d03a55", ("scope", "EXT"): "#6b6760", ("generator", "CH1"): "#c27c00",
                        ("generator", "CH2"): "#1f9d6b", ("generator", "Sync"): "#9440ad", ("supply", "+"): "#d6362b",
                        ("supply", "-"): "#555c60", ("dmm", "HI"): "#d6362b", ("dmm", "LO"): "#555c60", ("dmm", "I"): "#d9730d"}},
}
W = 1000
BOX_W = 200
HEAD = 38
ROW = 28
RAIL_GAP = 64
FONT = "SF Pro Text, -apple-system, BlinkMacSystemFont, Helvetica Neue, Segoe UI, system-ui, sans-serif"


def _t(x, y, text, size=13, fill=None, anchor="start", weight=400, extra=""):
    color = f' fill="{fill}"' if fill else ""
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" font-weight="{weight}" text-anchor="{anchor}"{color}{extra}>'
            f"{escape(str(text), quote=False)}</text>")


def _bezier(p0, p1, p2, p3, t):
    u = 1 - t
    return tuple(u ** 3 * a + 3 * u * u * t * b + 3 * u * t * t * c + t ** 3 * d for a, b, c, d in zip(p0, p1, p2, p3))


def kind_of(ref):
    ref = ref.upper()
    for prefix, kind in (("LED", "led"), ("POT", "res"), ("VR", "res"), ("R", "res"), ("C", "cap"), ("L", "ind"),
                         ("D", "diode"), ("Z", "diode"), ("Q", "box"), ("U", "box"), ("SW", "box")):
        if ref.startswith(prefix):
            return kind
    return "box"


def wiring_svg(plan, step=None, theme="dark", models=None):
    """The plan's wiring as SVG text. step (from 1) highlights that step's cables; None shows them all."""
    colors = THEMES[theme]
    models = models or {}
    cables = list(plan.get("connections") or [])
    nodes = list(plan.get("nodes") or [])
    parts = list(plan.get("components") or [])
    used = {c["from_device"] for c in cables} | {c["to_device"] for c in cables}
    for item in plan.get("equipment") or []:
        if item.get("role") in TITLES:
            used.add(item["role"])
    left = [d for d in LEFT if d in used]
    right = [d for d in RIGHT if d in used]
    has_circuit = bool(nodes)
    lanes_needed = sum(1 for c in cables if c["to_device"] != "circuit" and c["from_device"] != "circuit")

    top = 70 + lanes_needed * 14
    circuit_x0, circuit_x1 = 330, W - 330
    rail_y = {node: top + 46 + i * RAIL_GAP for i, node in enumerate(nodes)}
    circuit_h = (46 + (len(nodes) - 1) * RAIL_GAP + 40) if nodes else 0

    boxes = {}
    for column, devices, x in (("left", left, 24), ("right", right, W - 24 - BOX_W)):
        y = top
        for device in devices:
            height = HEAD + len(PORTS[device]) * ROW + 10
            boxes[device] = (x, y, height, column)
            y += height + 26
    bottom = max([top + circuit_h] + [b[1] + b[2] for b in boxes.values()] + [top + 60])

    def port_xy(device, port):
        x, y, _, column = boxes[device]
        index = PORTS[device].index(port) if port in PORTS[device] else 0
        py = y + HEAD + index * ROW + ROW / 2
        return (x + BOX_W, py) if column == "left" else (x, py)

    def pad_xy(node, side):
        y = rail_y.get(node, top + 30)
        return (circuit_x0, y) if side == "left" else (circuit_x1, y)

    active = [not c.get("steps") or step is None or step in c["steps"] for c in cables]
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {{H}}" width="{W}" height="{{H}}" '
           f'font-family="{FONT}" role="img" aria-label="Wiring diagram">',
           f'<rect width="{W}" height="{{H}}" rx="14" fill="{colors["bg"]}"/>']
    heading = f"Wiring for step {step}" if step else "Wiring for all steps"
    out.append(_t(24, 34, heading, 15, colors["text"], weight=600))
    if step and not all(active):
        out.append(_t(W - 24, 34, "faded cables aren't used in this step", 11, colors["dim"], "end"))

    # Circuit -------------------------------------------------------------------------------------------------
    if has_circuit:
        out.append(f'<rect x="{circuit_x0}" y="{top}" width="{circuit_x1 - circuit_x0}" height="{circuit_h}" rx="12" '
                   f'fill="{colors["panel"]}" stroke="{colors["line"]}"/>')
        out.append(_t(circuit_x0 + 14, top + 22, "Your circuit", 12, colors["dim"], weight=500))
        for node, y in rail_y.items():
            ground = bool(re.fullmatch(r"gnd|ground|0 ?v|com(?:mon)?", node.lower()))
            out.append(f'<line x1="{circuit_x0}" y1="{y}" x2="{circuit_x1}" y2="{y}" stroke="{colors["rail"]}" '
                       f'stroke-width="{2.4 if ground else 1.6}"/>')
            out.append(_t(circuit_x0 + 14, y - 7, node, 12, colors["text"], weight=600))
            for x in (circuit_x0, circuit_x1):
                out.append(f'<circle cx="{x}" cy="{y}" r="5" fill="{colors["bg"]}" stroke="{colors["rail"]}" stroke-width="2"/>')
        span = circuit_x1 - circuit_x0 - 150
        for index, part in enumerate(parts):
            pins = [rail_y[n] for n in part["between"] if n in rail_y]
            if len(pins) < 2:
                continue
            x = circuit_x0 + 110 + (span * (index + 0.5) / max(1, len(parts)))
            y0, y1 = min(pins), max(pins)
            mid = (y0 + y1) / 2
            kind = kind_of(part["ref"])
            # A halo in the panel colour lets a part pass over a rail it doesn't touch.
            out.append(f'<line x1="{x:.1f}" y1="{y0}" x2="{x:.1f}" y2="{y1}" stroke="{colors["panel"]}" stroke-width="7"/>')
            out.append(f'<line x1="{x:.1f}" y1="{y0}" x2="{x:.1f}" y2="{y1}" stroke="{colors["part"]}" stroke-width="1.6"/>')
            out.append(symbol(kind, x, mid, colors, len(pins) > 2, y0, y1))
            for y in pins:
                out.append(f'<circle cx="{x:.1f}" cy="{y}" r="3.6" fill="{colors["part"]}"/>')
            out.append(_t(x + 20, mid - 3, part["ref"], 12, colors["text"], weight=600))
            if part.get("value"):
                out.append(_t(x + 20, mid + 13, part["value"], 11, colors["dim"]))

    # Instruments ---------------------------------------------------------------------------------------------
    wired = {(c["from_device"], c["from_port"]) for c, on in zip(cables, active)} | \
            {(c["to_device"], c["to_port"]) for c, on in zip(cables, active)}
    for device, (x, y, height, column) in boxes.items():
        out.append(f'<rect x="{x}" y="{y}" width="{BOX_W}" height="{height}" rx="10" fill="{colors["panel"]}" stroke="{colors["line"]}"/>')
        out.append(_t(x + 14, y + 22, TITLES[device], 13, colors["text"], weight=600))
        if models.get(device):
            out.append(_t(x + BOX_W - 12, y + 22, models[device], 10, colors["dim"], "end"))
        for port in PORTS[device]:
            px, py = port_xy(device, port)
            color = colors["ports"].get((device, port), colors["text"])
            used_port = (device, port) in wired
            label_x = px - 14 if column == "left" else px + 14
            out.append(_t(label_x, py + 4, port, 12, color if used_port else colors["dim"], "end" if column == "left" else "start",
                          weight=600 if used_port else 400))
            out.append(f'<circle cx="{px}" cy="{py}" r="6" fill="{colors["bg"] if not used_port else color}" '
                       f'stroke="{color if used_port else colors["line"]}" stroke-width="2"/>')

    # Cables --------------------------------------------------------------------------------------------------
    badges, lane = [], 0
    order = sorted(range(len(cables)), key=lambda i: active[i])     # faded cables first, bright ones on top
    for i in order:
        cable, on = cables[i], active[i]
        a = (cable["from_device"], cable["from_port"])
        b = (cable["to_device"], cable["to_port"])
        if a[0] not in boxes:
            continue
        color = colors["ports"].get(a, colors["text"])
        if b[0] in boxes and a[0] in boxes and b[0] != "circuit":
            color = colors["ports"].get(a) or colors["ports"].get(b, colors["text"])
        width, opacity = (3.2, 1) if on else (1.6, .22)
        p0 = port_xy(*a)
        if b[0] == "circuit":
            side = boxes[a[0]][3]
            p3 = pad_xy(b[1], side)
            bend = 90 if side == "left" else -90
            c1, c2 = (p0[0] + bend, p0[1]), (p3[0] - bend, p3[1])
            out.append(f'<path d="M{p0[0]:.1f},{p0[1]:.1f} C{c1[0]:.1f},{c1[1]:.1f} {c2[0]:.1f},{c2[1]:.1f} {p3[0]:.1f},{p3[1]:.1f}" '
                       f'fill="none" stroke="{color}" stroke-width="{width}" stroke-linecap="round" opacity="{opacity}"/>')
            badge = _bezier(p0, c1, c2, p3, .5)
            if cable.get("ground") and cable["ground"] in rail_y:
                g0 = (p0[0], p0[1] + 7)
                g3 = pad_xy(cable["ground"], side)
                gc1, gc2 = (g0[0] + bend * .8, g0[1] + 10), (g3[0] - bend, g3[1])
                out.append(f'<path d="M{g0[0]:.1f},{g0[1]:.1f} C{gc1[0]:.1f},{gc1[1]:.1f} {gc2[0]:.1f},{gc2[1]:.1f} {g3[0]:.1f},{g3[1]:.1f}" '
                           f'fill="none" stroke="{colors["dim"]}" stroke-width="{1.6 if on else 1}" stroke-dasharray="5 4" opacity="{opacity}"/>')
        elif b[0] in boxes:
            p3 = port_xy(*b)
            if boxes[a[0]][3] != boxes[b[0]][3]:
                if boxes[a[0]][3] == "right":
                    p0, p3 = p3, p0
                y_lane = top - 18 - lane * 14
                x0 = p0[0] + 22 + lane * 8
                x1 = p3[0] - 22 - lane * 8
                lane += 1
                d = (f"M{p0[0]:.1f},{p0[1]:.1f} H{x0:.1f} V{y_lane:.1f} H{x1:.1f} V{p3[1]:.1f} H{p3[0]:.1f}")
                badge = ((x0 + x1) / 2, y_lane)
            else:
                bend = 60 if boxes[a[0]][3] == "left" else -60
                d = f"M{p0[0]:.1f},{p0[1]:.1f} C{p0[0] + bend:.1f},{p0[1]:.1f} {p3[0] + bend:.1f},{p3[1]:.1f} {p3[0]:.1f},{p3[1]:.1f}"
                badge = (p0[0] + bend * .75, (p0[1] + p3[1]) / 2)
            out.append(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{width}" stroke-linejoin="round" '
                       f'stroke-linecap="round" opacity="{opacity}"/>')
        else:
            continue
        badges.append((i + 1, badge, color, on))
    for number, (x, y), color, on in badges:
        out.append(f'<g opacity="{1 if on else .35}"><circle cx="{x:.1f}" cy="{y:.1f}" r="10" fill="{color}"/>'
                   + _t(x, y + 4.2, number, 11, colors["badge"], "middle", 700) + "</g>")

    # Legend --------------------------------------------------------------------------------------------------
    y = bottom + 40
    if cables:
        out.append(_t(24, y, "Cables", 13, colors["text"], weight=600))
        y += 8
        for i, cable in enumerate(cables):
            y += 22
            on = active[i]
            far = cable["to_port"] if cable["to_device"] == "circuit" else f"{TITLES[cable['to_device']].split()[-1].lower()} {cable['to_port']}"
            text = f"{TITLES.get(cable['from_device'], cable['from_device'])} {cable['from_port']} → {far}"
            details = [d for d in (cable.get("cable"), f"ground clip → {cable['ground']}" if cable.get("ground") else "",
                                   cable.get("note")) if d]
            color = colors["ports"].get((cable["from_device"], cable["from_port"]), colors["text"])
            out.append(f'<g opacity="{1 if on else .45}"><circle cx="34" cy="{y - 4}" r="8" fill="{color}"/>'
                       + _t(34, y, i + 1, 10, colors["badge"], "middle", 700)
                       + _t(52, y, text, 12.5, colors["text"], weight=600)
                       + _t(52 + len(text) * 7.1 + 10, y, " · ".join(details)[:110], 11.5, colors["dim"]) + "</g>")
    elif not has_circuit:
        out.append(_t(24, y, "No cables were listed for this lab.", 13, colors["dim"]))
    height = int(y + 30)
    return "\n".join(out).replace("{H}", str(height)) + "\n</svg>"


def symbol(kind, x, y, colors, multi=False, y0=0, y1=0):
    part, panel = colors["part"], colors["panel"]
    if kind == "res":
        return f'<rect x="{x - 7:.1f}" y="{y - 19:.1f}" width="14" height="38" rx="2" fill="{panel}" stroke="{part}" stroke-width="1.6"/>'
    if kind == "cap":
        return (f'<rect x="{x - 15:.1f}" y="{y - 5:.1f}" width="30" height="10" fill="{panel}"/>'
                f'<line x1="{x - 14:.1f}" y1="{y - 4:.1f}" x2="{x + 14:.1f}" y2="{y - 4:.1f}" stroke="{part}" stroke-width="2.2"/>'
                f'<line x1="{x - 14:.1f}" y1="{y + 4:.1f}" x2="{x + 14:.1f}" y2="{y + 4:.1f}" stroke="{part}" stroke-width="2.2"/>')
    if kind == "ind":
        arcs = "".join(f"a5,5 0 0 1 0,10 " for _ in range(4))
        return (f'<rect x="{x - 6:.1f}" y="{y - 20:.1f}" width="12" height="40" fill="{panel}"/>'
                f'<path d="M{x:.1f},{y - 20:.1f} {arcs}" fill="none" stroke="{part}" stroke-width="1.6"/>')
    if kind in {"diode", "led"}:
        glyph = (f'<rect x="{x - 10:.1f}" y="{y - 10:.1f}" width="20" height="20" fill="{panel}"/>'
                 f'<path d="M{x - 9:.1f},{y - 7:.1f} L{x + 9:.1f},{y - 7:.1f} L{x:.1f},{y + 7:.1f} Z" fill="{panel}" stroke="{part}" stroke-width="1.6"/>'
                 f'<line x1="{x - 9:.1f}" y1="{y + 7:.1f}" x2="{x + 9:.1f}" y2="{y + 7:.1f}" stroke="{part}" stroke-width="1.8"/>')
        if kind == "led":
            glyph += (f'<path d="M{x + 11:.1f},{y - 4:.1f} l7,-6 m-3,0 h3 v3 M{x + 11:.1f},{y + 3:.1f} l7,-6 m-3,0 h3 v3" '
                      f'fill="none" stroke="{part}" stroke-width="1.2"/>')
        return glyph
    height = max(40, (y1 - y0) - 16) if multi else 40
    return f'<rect x="{x - 15:.1f}" y="{y - height / 2:.1f}" width="30" height="{height:.1f}" rx="4" fill="{panel}" stroke="{part}" stroke-width="1.6"/>'
