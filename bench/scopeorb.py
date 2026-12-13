"""Bench Partner's orb, drawn on the oscilloscope in XY mode.

Generator channel 1 moves the scope's dot left and right, channel 2 moves it up and down. Both
play one looping arbitrary waveform that traces a wire sphere: a single closed spiral from the
top pole to the bottom and back up between its own turns, so the dot never has to jump. The
sphere turns and breathes like the orb on the console. Points on the far side are spaced wider,
so the scope, which shows how often each pixel is hit, draws the back of the sphere dimmer.
"""
from array import array
from decimal import Decimal
from functools import lru_cache
import json
import math
import random
import re
from contextlib import contextmanager
from threading import Event, Lock, Thread, current_thread, local
import time

from .intent import Intent
from .remote import plain, spoken_reading
from .scpi import BenchError, enabled

FPS = 30
FRAMES = 60                      # one loop is two seconds
FRAME_POINTS = 3000
REPEAT = 4                       # each frame is drawn 4 times, 4 times faster: the scope's XY screen shows whole spheres
TURNS = 9
FILL = 0.9                       # the drawing uses 90 % of the generator's range
AMPLITUDE = Decimal("0.8")       # volts peak to peak for full range, into high impedance; the voice swells it
SCALE = Decimal("0.125")         # scope volts per division: the sphere is about 7 divisions across
NAMES = ("ORBX", "ORBY")
TAU = 2 * math.pi
LIVE_HZ = 30                     # generator updates a second while the orb follows the voice
LIVE_PEAK = Decimal("0.7")       # while the orb moves, no output goes past plus or minus this many volts
LIVE_RANGE_VPP = Decimal("1.6")  # the held output range covers LIVE_PEAK both ways, so live changes never click a relay
START_VPP = Decimal("0.02")      # the outputs come on at a dot, and the orb grows out of it
MIN_VPP = .006

# The XY screen in divisions from its centre (10 across, 8 up), and the orb's sizes on it.
HALF = (5.0, 4.0)
EDGE = .3                        # kept clear at the screen's edge
REST_R = 1.65                    # resting radius: under half the screen high, with room to roam
MAX_R = float(AMPLITUDE) * FILL / 2 / float(SCALE)    # 2.88 divisions, the biggest it ever gets
MIN_R = .02
REVEAL_TIMEBASE = Decimal("0.0002")   # 200 µs a division: a button's contact bounce fills the screen
ORB_OWN = local()                     # set while the orb itself changes the scope, so it doesn't step aside for itself
# Commands that can't disturb the orb: screenshots, readings, the error queue, the scope's other channels.
HARMLESS = {"generator": ("SYST", "HCOP", "DISP", "MMEM", "*CLS", "*OPC", "*ESE", "*SRE", "*WAI"),
            "scope": (":HARD", ":DISP", ":MEAS", ":WAV", ":SYST:ERR", ":CHAN3", ":CHAN4", ":TRIG", ":RUN", ":ACQ",
                      ":WGEN", "*OPT", "*CLS", "*OPC", "*ESE", "*SRE", "*WAI")}

# How each feeling moves the orb on the scope. The console orb has colour; the scope has only motion.
# size: resting size. voice: divisions the voice adds at full level. roam: share of the free screen it
# travels while talking. pace: how fast it travels. squash: standing shape (+ wide, - tall). wobble: jelly
# while talking. lift: resting height in divisions. bounce: 0 calm to 1 springy. breath: breathing depth.
MOODS = {
    "neutral":     dict(size=1.00, voice=.95, roam=.6,  pace=.8,  squash=0,    wobble=0,   lift=0,    bounce=.45, breath=1),
    "warm":        dict(size=1.08, voice=1.0, roam=.65, pace=.7,  squash=.05,  wobble=0,   lift=.35,  bounce=.55, breath=1.2),
    "curious":     dict(size=.96,  voice=1.0, roam=.8,  pace=1.1, squash=-.10, wobble=0,   lift=.4,   bounce=.8,  breath=1),
    "focused":     dict(size=.86,  voice=.55, roam=.1,  pace=.5,  squash=0,    wobble=0,   lift=0,    bounce=.2,  breath=.6),
    "wry":         dict(size=1.02, voice=1.1, roam=.9,  pace=1.25, squash=.06, wobble=.17, lift=.2,   bounce=.9,  breath=1),
    "pleased":     dict(size=1.10, voice=1.2, roam=.75, pace=1.0, squash=.04,  wobble=0,   lift=.5,   bounce=1.0, breath=1.3),
    "concerned":   dict(size=.82,  voice=.6,  roam=.2,  pace=.5,  squash=.10,  wobble=0,   lift=-.6,  bounce=.3,  breath=.8),
    "thoughtful":  dict(size=.95,  voice=.7,  roam=.45, pace=.45, squash=0,    wobble=0,   lift=-.1,  bounce=.3,  breath=1),
    "awkward":     dict(size=.88,  voice=.6,  roam=.15, pace=.6,  squash=-.07, wobble=0,   lift=-.25, bounce=.5,  breath=.7),
    "unimpressed": dict(size=.97,  voice=.4,  roam=.7,  pace=.28, squash=.24,  wobble=0,   lift=-.4,  bounce=.1,  breath=1.4),
    "deadpan":     dict(size=.92,  voice=.1,  roam=0,   pace=.15, squash=0,    wobble=0,   lift=0,    bounce=0,   breath=.3),
}
GESTURES = MOODS                 # the old name

# How much of the mood each phase lets out. size and lift add to the mood's, voice and roam scale it.
# glide: how quickly it moves (Hz). breath: breathing depth (share of its size) and rate (Hz).
PHASES = {
    "ready":      dict(size=1.00, voice=0,   roam=.04, pace=.3, lift=0,   glide=.5,  breath=.025, breath_hz=.2),
    "listening":  dict(size=1.00, voice=0,   roam=.06, pace=.3, lift=0,   glide=.6,  breath=.03,  breath_hz=.22),
    "connecting": dict(size=.85,  voice=0,   roam=.03, pace=.4, lift=0,   glide=.6,  breath=.07,  breath_hz=.7),
    "offline":    dict(size=.70,  voice=0,   roam=0,   pace=.1, lift=-.4, glide=.4,  breath=.01,  breath_hz=.1),
    "hearing":    dict(size=1.05, voice=.25, roam=.08, pace=.5, lift=.25, glide=.9,  breath=.02,  breath_hz=.3),
    "thinking":   dict(size=.92,  voice=0,   roam=.3,  pace=.9, lift=.15, glide=.8,  breath=.03,  breath_hz=.45),
    "speaking":   dict(size=1.00, voice=1,   roam=1,   pace=1,  lift=0,   glide=1.4, breath=.02,  breath_hz=.3),
    "confirm":    dict(size=.95,  voice=0,   roam=0,   pace=0,  lift=0,   glide=.7,  breath=.17,  breath_hz=.28),
    "fault":      dict(size=.85,  voice=0,   roam=.05, pace=.3, lift=-.3, glide=.6,  breath=.03,  breath_hz=.3),
    "error":      dict(size=.85,  voice=0,   roam=.05, pace=.3, lift=-.3, glide=.6,  breath=.03,  breath_hz=.3),
}
TALKING = ("speaking", "listening")

SHOW = re.compile(
    r"(?:show|draw|put|display|render|bring up)(?: me)? (?:your ?self|you|(?:your|the|my|our)(?: agent's| bench partner's)? orb)"
    r"(?: (?:on|onto|on to) (?:the )?(?:scope|oscilloscope|scope screen))"
    r"|(?:orb|you) on (?:the )?(?:scope|oscilloscope)(?: please)?"
    r"|(?:go|get) (?:on|onto) (?:the )?(?:scope|oscilloscope)")
HIDE = re.compile(
    r"(?:stop|hide|remove|clear|end|turn off|switch off|take down)(?: the| your| my)? (?:scope )?orb(?: (?:on|from|off) (?:the )?(?:scope|oscilloscope))?"
    r"|take (?:the |your )?orb off(?: the)?(?: scope| oscilloscope)?"
    r"|(?:get|come) off (?:the )?(?:scope|oscilloscope)")
# "Wait. Show me. Zoom in on that." The orb shrinks to a point and the scope shows the probes.
REVEAL_WORDS = re.compile(r"\b(?:show me|zoom in|let me see|show us)\b")
REVEAL_REST = re.compile(r"\b(?:(?:don't|do not|dont) (?:tell|explain)(?: (?:me|it|us))?|instead|actually|"
                         r"wait|hold on|okay|ok|alright|so|now|please|just|then|and|on|in|at|to|into|that|it|this|"
                         r"the|signal|waveform|trace|bounce|bouncing|evidence|scope|closer|more|again|what happened)\b")
RETURN = re.compile(r"(?:bring|come|put|get)(?: the| your| my)? (?:orb |yourself |you )?back(?: the| your)?(?: orb)?"
                    r"(?: (?:on|onto|on to|to|in|into) (?:the )?(?:scope|oscilloscope))?"
                    r"|(?:go|jump|hop) back (?:on|onto|on to|to|in|into) (?:the )?(?:scope|oscilloscope)"
                    r"|(?:the |your )?orb back(?: (?:on|onto|on to|to) (?:the )?(?:scope|oscilloscope))?")


def parse_orb(text):
    text = text.strip(" .?!").replace("’", "'")
    if HIDE.fullmatch(text):
        return Intent("scope_orb_off")
    if SHOW.fullmatch(text):
        return Intent("scope_orb")
    if RETURN.fullmatch(text):
        return Intent("scope_orb_return")
    words = " ".join(re.sub(r"[^a-z' ]+", " ", text.lower()).split())
    if REVEAL_WORDS.search(words) and not REVEAL_REST.sub(" ", REVEAL_WORDS.sub(" ", words)).strip():
        return Intent("scope_reveal")
    return None


def orb_phrases():
    return "Show your orb on the scope\nShow me\nBring the orb back\nStop the orb"


def approach(value, goal, rate, dt):
    """Frame-rate independent smoothing, as in web/orb.js."""
    return value + (goal - value) * (1 - math.exp(-rate * dt))


def spring(position, velocity, goal, hz, damping, dt):
    """One step of a damped spring: lively moods overshoot and settle, calm ones glide."""
    w = TAU * hz
    velocity += (w * w * (goal - position) - 2 * damping * w * velocity) * dt
    return position + velocity * dt, velocity


class OrbMotion:
    """How the orb moves on the scope: size, shape and place, from what the console orb sees.

    feel() takes the browser orb's phase, feeling and voice level. step() returns the drawing's radii and
    centre in scope divisions. Silent, it rests near the middle and breathes. Talking, it roams the screen,
    swells with every syllable and moves the way its mood does: a hop when pleased, a jelly wobble when
    amused, a flinch when cut off, a slow flat drift when unimpressed, near stillness when deadpan.
    """

    def __init__(self, appear=True, seed=None):
        self.lock = Lock()
        self.rng = random.Random(seed)
        self.phase, self.feeling, self.accent = "ready", "neutral", .5
        self.level = self.onset_in = 0.0
        self.heard_at = -math.inf
        self.turn = None
        self.events = []                       # gestures for the next step
        self.mood, self.stage = dict(MOODS["neutral"]), dict(PHASES["ready"])
        self.energy = self.slow = self.attack = 0.0
        self.pulse = self.pulse_v = 0.0         # every syllable kicks a soft spring
        self.squash = self.squash_v = 0.0
        self.x = self.y = self.vx = self.vy = 0.0
        self.presence, self.presence_v, self.presence_goal = (0.0 if appear else 1.0), 0.0, 1.0
        self.contract = 1.0                    # snaps small when cut off, then relaxes back
        self.travel = self.rng.uniform(0, 50)  # where along its roaming path it starts
        self.shimmy_until = self.jitter_until = self.freeze_until = -math.inf
        self.clock = 0.0

    def feel(self, phase, feeling="neutral", level=0.0, attack=0.0, accent=.5, turn=None, now=None):
        now = time.monotonic() if now is None else now
        with self.lock:
            phase = phase if phase in PHASES else self.phase
            feeling = feeling if feeling in MOODS else "neutral"
            if self.phase == "speaking" and phase == "hearing":
                self.events.append("interrupt")     # cut off mid-sentence: flinch small
            if feeling != self.feeling and phase in TALKING:
                self.events.append(feeling)          # a new mood arrives with its own gesture
            if isinstance(turn, int) and turn != self.turn:
                if self.turn is not None and turn > self.turn:
                    self.events.append("nod")        # a new reply starts with a small nod
                self.turn = turn
            self.phase, self.feeling = phase, feeling
            self.level, self.onset_in, self.accent = level, attack, accent
            self.heard_at = now

    def dissolve(self):
        """Shrink to a point, so the waveform underneath can take the screen."""
        with self.lock:
            self.presence_goal = 0.0

    def appear(self):
        """Grow back out of the point with a little pop."""
        with self.lock:
            self.presence_goal = 1.0
            self.events.append("appear")

    def step(self, dt, now=None):
        now = time.monotonic() if now is None else now
        dt = max(0.0, min(dt, .25))
        steps = max(1, math.ceil(dt / .01))         # the springs stay stable at any update rate
        shape = None
        for k in range(steps):
            shape = self._advance(dt / steps, now - dt + dt * (k + 1) / steps)
        return shape or self._advance(0.0, now)

    def gesture(self, name, now):
        if name == "nod":
            self.vy -= 2.6
            self.pulse_v += 3
        elif name == "interrupt":
            self.contract = .42
            self.vx *= .1
            self.vy *= .1
            self.pulse = self.pulse_v = 0.0
            self.squash_v -= 2.5
        elif name == "appear":
            self.squash_v += 3.5
        elif name == "pleased":                     # a satisfied hop that lands with a squash
            self.vy += 9
            self.squash_v += 4.5
            self.pulse_v += 4
        elif name == "wry":                         # amused: a shimmy and a jelly wobble
            self.shimmy_until = now + 1.1
            self.squash_v += 3.5
        elif name == "awkward":                     # a quick stammer, then a frozen beat
            self.jitter_until = now + .35
            self.freeze_until = now + 1.0
        elif name == "unimpressed":                 # a slow sigh: sinks and flattens
            self.vy -= 2.4
            self.squash_v += 2.5
        elif name == "curious":                     # leans in toward the middle
            self.vx += -math.copysign(4, self.x) if self.x else 4
            self.vy += 2
        elif name == "concerned":
            self.contract = min(self.contract, .85)
        elif name == "warm":
            self.pulse_v += 3
        elif name == "deadpan":
            self.vx *= .2
            self.vy *= .2
            self.squash_v *= .2

    def _advance(self, dt, now):
        with self.lock:
            phase, feeling = self.phase, self.feeling
            fresh = now - self.heard_at < .6         # a quiet browser means silence, not a frozen shout
            level, onset_in = (self.level, self.onset_in) if fresh else (0.0, 0.0)
            if now - self.heard_at > 1.5:
                phase = "ready"                      # and after a while, rest
            events, self.events = self.events, []
            presence_goal = self.presence_goal
        for key, value in MOODS[feeling].items():   # moods and phases morph instead of jumping
            self.mood[key] = approach(self.mood[key], value, 5, dt)
        for key, value in PHASES[phase].items():
            self.stage[key] = approach(self.stage[key], value, 5, dt)
        m, p = self.mood, self.stage
        for event in events:
            self.gesture(event, now)
        self.clock += dt
        t = self.clock
        talk = p["voice"]
        syllable = talk * min(1.0, m["voice"])     # how much each syllable shows: barely at all when deadpan
        talking = phase in TALKING

        # The voice: a fast envelope, a slow one, and syllable onsets that kick a spring.
        if phase == "confirm":
            level = onset_in = 0.0
        self.energy = approach(self.energy, level, 14 if level > self.energy else 5, dt)
        self.slow = approach(self.slow, self.energy, 3, dt)
        onset = min(1.0, 2.2 * max(0.0, self.energy - self.slow) + onset_in)
        self.attack = approach(self.attack, onset, 12 if onset > self.attack else 5, dt)
        self.pulse, self.pulse_v = spring(self.pulse, self.pulse_v, self.attack * syllable, 4.5, .32, dt)

        # Size: resting size, breathing, the voice, and the flinch / dissolve multipliers.
        breath = p["breath"] * m["breath"] * math.sin(TAU * p["breath_hz"] * t)
        self.contract = approach(self.contract, 1.0, 1.6, dt)
        hz, damping = (1.2, .45) if presence_goal else (2.6, 1.0)
        self.presence, self.presence_v = spring(self.presence, self.presence_v, presence_goal, hz, damping, dt)
        r = REST_R * m["size"] * p["size"] * (1 + breath) + talk * m["voice"] * (.5 * self.energy + .45 * self.pulse)
        r *= max(0.0, self.presence) * self.contract

        # Shape: a standing squash per mood, an amused jelly wobble, and a stretch on every syllable.
        wobble = m["wobble"] * talk * (.35 + self.energy) * math.sin(TAU * 3.3 * t)
        goal = m["squash"] * (1 if talking else .5) + wobble - .22 * self.pulse - (.05 if phase == "hearing" else 0)
        self.squash, self.squash_v = spring(self.squash, self.squash_v, goal, 3.2, .28, dt)
        s = max(-.45, min(.45, self.squash))
        rx, ry = min(MAX_R, r * math.exp(s)), min(MAX_R, r * math.exp(-s))

        # Place: a smooth roaming path over the free screen while talking, home when silent.
        frozen = now < self.freeze_until
        if not frozen:
            self.travel += dt * 1.25 * m["pace"] * p["pace"] * (.6 + .9 * self.energy)
        u = self.travel
        room_x, room_y = max(0.0, HALF[0] - EDGE - rx), max(0.0, HALF[1] - EDGE - ry)
        reach = m["roam"] * p["roam"]
        tx = reach * room_x * (.62 * math.sin(u + .3) + .38 * math.sin(2.37 * u + 1.7))
        ty = reach * room_y * (.58 * math.sin(1.41 * u + 2.1) + .42 * math.sin(.63 * u + .4))
        ty += m["lift"] * (1 if talking else .5) + p["lift"] + .55 * self.pulse
        if now < self.shimmy_until:
            tx += .5 * math.sin(TAU * 2.6 * t) * min(1.0, (self.shimmy_until - now) / .3)
        if now < self.jitter_until:
            tx += .22 * math.sin(TAU * 11 * t)
            ty += .12 * math.sin(TAU * 8.5 * t + 1)
        hz, damping = p["glide"] * (.7 + .6 * m["bounce"]), .95 - .5 * m["bounce"]
        if frozen and now >= self.jitter_until:
            tx, ty, hz, damping = self.x, self.y, 3.0, 1.0
        self.x, self.vx = spring(self.x, self.vx, tx, hz, damping, dt)
        self.y, self.vy = spring(self.y, self.vy, ty, hz, damping, dt)
        if abs(self.x) > room_x:                    # the screen's edge is a soft wall
            self.x, self.vx = math.copysign(room_x, self.x), -.3 * self.vx
        if abs(self.y) > room_y:
            self.y, self.vy = math.copysign(room_y, self.y), -.3 * self.vy
        return {"rx": max(MIN_R, rx), "ry": max(MIN_R, ry), "cx": self.x, "cy": self.y}


def orb_volts(shape):
    """Radii and centre in divisions to amplitude and offset per channel, never past LIVE_PEAK."""
    peak, out = float(LIVE_PEAK) - .005, []
    for ch, radius, centre in ((1, shape["rx"], shape["cx"]), (2, shape["ry"], shape["cy"])):
        vpp = min(float(AMPLITUDE), max(MIN_VPP, 2 * radius * float(SCALE) / FILL))
        room = max(0.0, peak - vpp / 2)
        out.append((ch, vpp, min(room, max(-room, centre * float(SCALE)))))
    return out


def _big(text):
    try:
        return float(text) > 1e30
    except ValueError:
        return str(text).upper().startswith("INF")


def _smooth(edge0, edge1, value):
    f = min(1.0, max(0.0, (value - edge0) / (edge1 - edge0)))
    return f * f * (3 - 2 * f)


def frame(t, points=FRAME_POINTS, turns=TURNS):
    """One drawing of the sphere at loop phase t (0 to 2π). Returns x and y lists of `points` floats."""
    dense = points * 3
    spin = t
    tilt = 0.46 + 0.06 * math.sin(t)
    ct, st, cs, sn = math.cos(tilt), math.sin(tilt), math.cos(spin), math.sin(spin)
    breath = 1 + 0.025 * math.sin(2 * t)
    xs, ys, ws = [], [], []
    for i in range(dense):
        u = i / dense
        if u < 0.5:                           # down from the top pole...
            v = 2 * u
            theta, phi = math.pi * v, TAU * turns * v
        else:                                 # ...and back up, half a turn out, between the first spiral's turns
            v = 2 * u - 1
            theta, phi = math.pi * (1 - v), TAU * turns * (1 - v) + math.pi
        y, ring = math.cos(theta), math.sin(theta)
        x, z = ring * math.cos(phi), ring * math.sin(phi)
        # The same slow folds as the console orb. They fade to nothing at the poles, so the loop closes cleanly.
        r = breath * (1 + ring * (0.09 * math.sin(2 * phi + 3 * y + t) + 0.05 * math.sin(3 * phi - 4 * y - 2 * t)))
        x, y, z = x * r, y * r, z * r
        x, z = x * cs + z * sn, z * cs - x * sn                    # turn about the vertical axis
        y += 0.08 * math.sin(3.9 * x + 1.8 * y + t) * max(0.0, z)  # a soft drape on the near side
        y, z = y * ct - z * st, y * st + z * ct                    # lean the top toward the viewer
        xs.append(x)
        ys.append(y)
        ws.append(0.32 + 0.68 * _smooth(-0.2, 0.3, z))             # near side bright, far side dim
    # Even spacing along the drawn line, weighted by brightness: equal weight means equal brightness.
    marks = [0.0]
    for i in range(dense):
        j = (i + 1) % dense
        marks.append(marks[-1] + math.hypot(xs[j] - xs[i], ys[j] - ys[i]) * (ws[i] + ws[j]) / 2)
    total = marks[-1]
    out_x, out_y, seg = [], [], 0
    for k in range(points):
        target = total * k / points
        while marks[seg + 1] < target:
            seg += 1
        span = marks[seg + 1] - marks[seg]
        f = (target - marks[seg]) / span if span else 0.0
        j = (seg + 1) % dense
        out_x.append(xs[seg] + (xs[j] - xs[seg]) * f)
        out_y.append(ys[seg] + (ys[j] - ys[seg]) * f)
    return out_x, out_y


@lru_cache(maxsize=8)
def drawings(frames=FRAMES, points=FRAME_POINTS):
    """Every frame as two arrays of signed 16-bit DAC points, scaled together to FILL of the range."""
    drawn = [frame(TAU * n / frames, points) for n in range(frames)]
    peak = max(max(abs(v) for v in xs + ys) for xs, ys in drawn)
    gain = 32767 * FILL / peak
    return [(array("h", (round(v * gain) for v in xs)), array("h", (round(v * gain) for v in ys))) for xs, ys in drawn]


def loop(frames=FRAMES, points=FRAME_POINTS, repeat=1):
    """The whole animation, one array per channel, each frame drawn `repeat` times in a row."""
    x, y = array("h"), array("h")
    for xs, ys in drawings(frames, points):
        x.extend(xs * repeat)
        y.extend(ys * repeat)
    return x, y


def preview(path, frames=FRAMES, points=FRAME_POINTS, size=420):
    """An animated GIF of what the scope should show: a yellow trace, brighter where it's drawn more often."""
    from PIL import Image

    x, y = loop(frames, points)
    half, reach = size / 2, size * 0.42 / 32767
    images = []
    for n in range(frames):
        hits = [0.0] * (size * size)
        start = n * points
        for k in range(points):
            a, b = start + k, start + (k + 1) % points
            # Every sample lasts the same time, so a long step spreads that time thinner: dimmer, but unbroken.
            steps = max(1, math.ceil(math.hypot(x[b] - x[a], y[b] - y[a]) * reach))
            for step in range(steps):
                f = step / steps
                px = int(half + (x[a] + (x[b] - x[a]) * f) * reach)
                py = int(half - (y[a] + (y[b] - y[a]) * f) * reach)
                if 0 <= px < size and 0 <= py < size:
                    hits[py * size + px] += 1 / steps
        top = sorted(hits)[-max(1, len(hits) // 150)] or 1
        pixels = bytearray()
        for h in hits:
            level = min(1.0, h / top) ** 0.6 if h else 0.0
            pixels += bytes((int(12 + 233 * level), int(14 + 206 * level), int(12 + 8 * level)))
        images.append(Image.frombytes("RGB", (size, size), bytes(pixels)))
    images[0].save(path, save_all=True, append_images=images[1:], duration=round(1000 / FPS), loop=0)
    return path


class ScopeOrb:
    """Draw the orb on the scope, and take it off again. Mixed into Bench."""

    orb_before = None
    orb_motion = None                # OrbMotion while the orb follows the voice
    orb_thread = None
    orb_stop = None
    orb_aside = False                # the generator or scope went to other work; don't take them back on our own
    orb_home_enabled = False         # [scope_orb] home = true: the scope is the orb's home screen
    orb_cue = False                  # [scope_orb] home = "cue": loaded at startup, hidden until "You there?"
    orb_hidden = False               # loaded in the generator, both outputs off, waiting for its cue
    orb_cue_seen = False             # the cue came: from then on the orb comes back like home = true
    orb_revealed = False             # the orb shrank to a point and the scope shows the circuit's probes
    probe_view = False               # the scope shows the probes after "show me", with or without the orb
    orb_rate = 0.0                   # live updates a second, for the debug view

    @contextmanager
    def orb_own(self):
        ORB_OWN.on = True
        try:
            yield
        finally:
            ORB_OWN.on = False

    def orb_probes(self):
        """The scope channels that show the circuit: what the wiring notes put on 3 and 4, else both."""
        channels = self.profiles.get("scope", {}).get("channels", 4)
        spare = [ch for ch in (3, 4) if ch <= channels]
        wired = [ch for ch in spare if self.wiring.source_at(f"CHAN{ch}")]
        return wired or spare

    def scope_reveal(self, intent):
        """"Show me": the orb shrinks to a point, then the scope shows the circuit's probes, holding the last trigger."""
        self.require("scope")
        motion = self.orb_motion
        drive = self.wavegen_running()        # the LED ring's drive: trigger on it and fit two cycles
        had_orb = motion is not None or self.orb_revealed
        if not had_orb:
            had_orb = self.query("scope", ":TIM:MODE?").strip().upper() == "XY"
            if not had_orb and drive is None:
                return "The scope is already showing the signal."
        probes = self.orb_probes()
        if not probes:
            raise BenchError("This scope has no channel free next to the orb's two.")
        if motion is not None:
            motion.dissolve()
            time.sleep(.6)                    # let it shrink away before the screen changes
        with self.orb_own():
            self.put("time_mode", "MAIN")
            for ch in (1, 2):
                self.put("display", "0", ch)
            for ch in probes:
                self.put("display", "1", ch)
            if drive is not None:
                # The drive on top, the resistor below, both readable at 2 volts a division.
                for ch, centre in zip(probes, (Decimal(-3), Decimal(3))):
                    self.put("scale", Decimal(2), ch)
                    self.put("offset", centre if len(probes) > 1 else Decimal(0), ch)
                self.put("trigger_source", "WGEN")
                self.put("trigger_slope", "POS")
            else:
                self.put("timebase", REVEAL_TIMEBASE)
                self.put("trigger_source", f"CHAN{probes[0]}")
                self.put("trigger_slope", "EITH")
                if self.stage and self.stage[0]:
                    self.put("trigger_level", self.stage[0] / 2)    # half the supply: the middle of a logic swing
            self.put("trigger_sweep", "NORM")  # the last press stays on the screen until the next one
            self.write("scope", ":RUN")
        self.probe_view = True
        if drive is not None:
            self.wavegen_view(self.wavegen_last)               # fast: two cycles on screen; slow: roll
        self.orb_revealed = had_orb
        self.journal.add("bridge", "ACTION", f"The orb stepped back: scope channel {' and '.join(map(str, probes))} on screen")
        return f"Here is scope channel {' and '.join(map(str, probes))}."

    def orb_return(self, intent=None):
        """The orb comes back out of its point and the scope goes back to XY."""
        self.require("scope")
        if not self.orb_revealed and self.orb_motion is not None:
            return "My orb is already on the scope."
        if self.orb_motion is None and not self.orb_playing():
            raise BenchError("My orb isn't loaded. Say show your orb on the scope.")
        with self.orb_own():
            for ch in (1, 2):
                self.put("display", "1", ch)
            self.put("time_mode", "MAIN")
            self.put("timebase", Decimal(1) / (FPS * REPEAT) / 10)
            self.put("trigger_sweep", "AUTO")
            self.put("time_mode", "XY")
            self.write("scope", ":RUN")
        self.orb_revealed = self.probe_view = False
        if self.orb_motion is None:
            self.orb_live_start(appear=True)
        else:
            self.orb_motion.appear()
        self.journal.add("bridge", "ACTION", "The orb is back on the scope")
        return "My orb is back."

    def orb_playing(self):
        """True when the generator is still playing the orb on both outputs (after a bridge restart, say)."""
        if self.profiles.get("generator", {}).get("channels", 1) != 2 or "generator" not in self.resources:
            return False
        with self.quietly():
            for ch, name in zip((1, 2), NAMES):
                if not self.query("generator", f"SOUR{ch}:FUNC?").strip().upper().startswith("ARB"):
                    return False
                if name not in self.query("generator", f"SOUR{ch}:FUNC:ARB?").upper():
                    return False
                if not enabled(self.query("generator", f"OUTP{ch}?")):
                    return False
        return True

    def orb_wired(self):
        """Home mode only draws when the wiring notes put both generator outputs on scope channels 1 and 2."""
        return (self.wiring.place_of("generator 2") == "CHAN2"
                and self.wiring.place_of("generator 1") in {None, "CHAN1"})

    def orb_home(self):
        """At startup and when the generator or scope comes back: put the orb back on its screen.

        An orb the generator is still playing is picked up without reloading it. With home mode on and the
        wiring known, a missing orb is drawn. Never while the instruments are busy with other work.
        Returns a short line for the activity log, or None when nothing changed.
        """
        if self.orb_motion is not None or self.orb_aside or self.orb_hidden:
            return None
        if not {"generator", "scope"} <= set(self.resources):
            return None
        waiting = self.orb_cue and not self.orb_cue_seen
        try:
            if waiting and (self.orb_wired() or self.orb_playing()):
                # Not on screen yet: load it with the outputs off. "You there?" brings it up.
                return self.scope_orb(Intent("scope_orb"), home=True, hidden=True)
            if self.orb_playing():
                held = all(not enabled(self.query("generator", f"SOUR{ch}:VOLT:RANG:AUTO?")) for ch in (1, 2))
                if not held and not self.orb_home_enabled:
                    return None             # live changes could click the range relays; wait for "show your orb"
                if self.orb_before is None:
                    self.orb_before = self.orb_saved()
                if not held or self.orb_home_enabled and self.query("scope", ":TIM:MODE?").strip().upper() != "XY":
                    return self.scope_orb(Intent("scope_orb"), home=True)
                self.orb_live_start(appear=False)
                self.journal.add("bridge", "ACTION", "The orb was still on the scope; it follows the voice again")
                return "My orb is back on the scope."
            if self.orb_home_enabled and self.orb_wired():
                return self.scope_orb(Intent("scope_orb"), home=True)
        except (BenchError, ValueError, ArithmeticError) as exc:
            self.journal.add("bridge", "ERROR", f"The orb couldn't go back on the scope: {exc}")
        return None

    def orb_step_aside(self, device, command):
        """Another feature is changing the generator or scope: stop moving the orb so the two don't fight."""
        if (self.orb_hidden and device == "generator" and not getattr(ORB_OWN, "on", False)
                and not command.strip().upper().startswith(HARMLESS.get(device, ()))):
            self.orb_hidden = False           # the generator was set up for something else; the cue reloads it
        if self.orb_motion is None or getattr(ORB_OWN, "on", False):
            return
        if command.strip().upper().startswith(HARMLESS.get(device, ())):
            return
        self.orb_aside = True
        self.orb_live_stop()
        self.journal.add("bridge", "ACTION", f"The orb stepped aside for {device} work. Say show your orb to bring it back.")

    def orb_feel(self, message):
        """One sample of the browser orb's state. Ignored unless the orb is on the scope."""
        motion = self.orb_motion
        if motion is None or not isinstance(message, dict):
            return False
        numbers = [message.get(key, default) for key, default in (("level", 0), ("attack", 0), ("accent", .5))]
        if any(type(n) not in (int, float) or not 0 <= n <= 1 for n in numbers):
            return False
        phase, feeling, turn = message.get("phase"), message.get("feeling", "neutral"), message.get("turn")
        if phase not in PHASES or not isinstance(feeling, str):
            return False
        motion.feel(phase, feeling, *map(float, numbers), turn=turn if type(turn) is int else None)
        return True

    def orb_live_start(self, appear=False):
        self.orb_live_stop()
        motion, stop = OrbMotion(appear=appear), Event()
        thread = Thread(target=self.orb_live_loop, args=(motion, stop), daemon=True, name="scope-orb")
        self.orb_motion, self.orb_stop, self.orb_thread = motion, stop, thread
        thread.start()

    def orb_live_stop(self):
        stop, thread = self.orb_stop, self.orb_thread
        self.orb_motion = self.orb_stop = self.orb_thread = None
        if stop:
            stop.set()
        if thread and thread is not current_thread():
            thread.join(timeout=2)

    def orb_live_loop(self, motion, stop):
        """Size, shape and place follow the voice: four small writes at most, LIVE_HZ times a second, out of the journal."""
        period = 1 / LIVE_HZ
        sent, failures = {}, 0
        last = deadline = time.monotonic()
        self.orb_rate = 0.0
        while True:
            deadline += period
            wait = deadline - time.monotonic()
            if wait < -period:                   # fell behind: carry on from now instead of rushing to catch up
                deadline, wait = time.monotonic(), 0.0
            if stop.wait(max(0.0, wait)):
                return
            now = time.monotonic()
            shape = motion.step(now - last, now)
            self.orb_rate = .9 * self.orb_rate + .1 / max(1e-3, now - last)
            last = now
            try:
                for ch, vpp, offset in orb_volts(shape):
                    amp, off = f"SOUR{ch}:VOLT", f"SOUR{ch}:VOLT:OFFS"
                    # Whichever change lowers the peak goes first, so no moment between the two writes is higher.
                    order = ((off, offset, .002), (amp, vpp, .003)) if vpp > sent.get(amp, 0) else ((amp, vpp, .003), (off, offset, .002))
                    for header, value, step in order:
                        if stop.is_set():
                            return
                        if header not in sent or abs(value - sent[header]) >= step:
                            self.live_write("generator", f"{header} {value:.4f}")
                            sent[header] = value
                failures = 0
            except Exception as exc:
                failures += 1
                if failures >= 5:
                    self.journal.add("bridge", "ERROR", f"The orb stopped following the voice: {type(exc).__name__}")
                    if self.orb_motion is motion:
                        self.orb_motion = None
                    return

    def orb_notes(self):
        notes = []
        if self.wiring.place_of("generator 2") != "CHAN2":
            notes.append("Wire generator 2 to scope channel 2.")
        if self.wiring.place_of("generator 1") not in {None, "CHAN1"}:
            notes.append("Wire generator 1 to scope channel 1.")
        if self.wiring.place_of("generator sync") == "EXT":
            notes.append("Sync turns off.")
        return notes

    def orb_check(self):
        self.revalidate("generator")
        self.revalidate("scope")
        if self.profiles["generator"].get("channels", 1) != 2:
            raise BenchError("Drawing on the scope needs both generator channels, and this generator has one.")
        if not self.infiniivision():
            raise BenchError("Drawing on the scope needs XY mode, and this scope model doesn't have it here.")
        # The orb moves, so check its widest swing: the biggest drawing at the farthest offset still inside LIVE_PEAK.
        self.generator_enable_check({"offset": LIVE_PEAK - AMPLITUDE / 2, "amplitude": AMPLITUDE, "unit": "VPP",
                                     "waveform": "SIN", "frequency": Decimal(FPS)})

    def orb_proposal(self, intent):
        self.orb_check()
        # Kept short: a readback is spoken in full before its yes counts.
        text = (f"Put my orb on the scope. Both generator outputs turn on and stay within plus or minus "
                f"{spoken_reading(LIVE_PEAK, 'volts')}, high impedance, and the scope goes to XY mode.")
        notes = self.orb_notes()
        return f"{text} {' '.join(notes)} Confirm this change." if notes else f"{text} Confirm this change."

    def orb_snapshot(self):
        q = lambda command: self.query("generator", command).strip().strip('"')
        generator = {"sync": q("OUTP:SYNC?")}
        for ch in ("1", "2"):
            generator[ch] = {key: q(f"{header}?") for key, header in (
                ("load", f"OUTP{ch}:LOAD"), ("function", f"SOUR{ch}:FUNC"), ("frequency", f"SOUR{ch}:FREQ"),
                ("unit", f"SOUR{ch}:VOLT:UNIT"), ("amplitude", f"SOUR{ch}:VOLT"), ("offset", f"SOUR{ch}:VOLT:OFFS"),
                ("burst", f"SOUR{ch}:BURS:STAT"), ("sweep", f"SOUR{ch}:SWE:STAT"))}
        s = lambda command: self.query("scope", command).strip()
        scope = {"time_mode": s(":TIM:MODE?"), "timebase": s(":TIM:SCAL?"), "trigger_sweep": s(":TRIG:SWE?")}
        for ch in ("1", "2"):
            scope[ch] = {key: s(f":CHAN{ch}:{header}?") for key, header in (
                ("display", "DISP"), ("scale", "SCAL"), ("offset", "OFFS"), ("probe", "PROB"), ("coupling", "COUP"))}
        return {"generator": generator, "scope": scope}

    def scope_orb(self, intent, home=False, hidden=False):
        """Load the drawing into both generator channels, set the scope to XY, then turn both outputs on.

        hidden: load it and leave both outputs off and the scope in normal mode, for orb_show() to bring up on cue.
        """
        self.orb_aside = self.orb_revealed = self.probe_view = self.orb_hidden = False
        self.orb_check()
        before = self.orb_snapshot()
        if self.orb_before is None:
            # A second "show" keeps the settings from before the first, even across a bridge restart.
            self.orb_before = self.orb_saved() or before
            self.orb_keep(self.orb_before)
        g = lambda command: self.write("generator", command)
        frames = FRAMES
        self.orb_live_stop()                  # a second "show" reloads from scratch
        try:
            g("OUTP1 OFF")
            g("OUTP2 OFF")
            g("OUTP:SYNC OFF")
            g("FORM:BORD SWAP")
            for ch, name in zip((1, 2), NAMES):
                g(f"SOUR{ch}:BURS:STAT OFF")
                g(f"SOUR{ch}:SWE:STAT OFF")
                g(f"SOUR{ch}:FUNC SIN")       # step off any waveform held in the memory about to be cleared
                g(f"SOUR{ch}:DATA:VOL:CLE")
                free = int(float(self.query("generator", f"SOUR{ch}:DATA:VOL:FREE?")))
                while frames > 4 and frames * FRAME_POINTS * REPEAT > free:
                    frames //= 2              # a smaller memory gets a shorter loop
            x, y = loop(frames, FRAME_POINTS, REPEAT)
            for ch, name, points in zip((1, 2), NAMES, (x, y)):
                self.write_block("generator", f"SOUR{ch}:DATA:ARB:DAC {name},", points)
                self.verify_error_queue("generator")
                g(f"SOUR{ch}:FUNC:ARB {name}")
                g(f"SOUR{ch}:FUNC ARB")
                g(f"SOUR{ch}:FUNC:ARB:SRAT {FPS * FRAME_POINTS * REPEAT}")
                g(f"SOUR{ch}:FUNC:ARB:FILT NORM")
                g(f"OUTP{ch}:LOAD INF")
                g(f"SOUR{ch}:VOLT:UNIT VPP")
                g(f"SOUR{ch}:VOLT {plain(LIVE_RANGE_VPP)}")     # pick the range for the loudest swell...
                g(f"SOUR{ch}:VOLT:RANG:AUTO OFF")              # ...and hold it, so live changes never click a relay
                g(f"SOUR{ch}:VOLT {plain(START_VPP)}")        # a dot; the orb grows out of it
                g(f"SOUR{ch}:VOLT:OFFS 0")
                self.verify_error_queue("generator")
            g("SOUR1:FUNC:ARB:SYNC")          # both channels restart together, so x and y stay in step
            self.verify_error_queue("generator")
            for ch in (1, 2):
                self.put("probe", 1, ch)
                self.put("display", "1", ch)
                self.put("coupling", "DC", ch)
                self.put("scale", SCALE, ch)
                self.put("offset", 0, ch)
            if hidden:
                self.put("time_mode", "MAIN")    # an ordinary scope screen until the cue
                self.put("trigger_sweep", "AUTO")
                self.write("scope", ":RUN")
            else:
                self.orb_screen()
                g("OUTP1 ON")
                g("OUTP2 ON")
                self.verify_error_queue("generator")
                if not (enabled(self.query("generator", "OUTP1?")) and enabled(self.query("generator", "OUTP2?"))):
                    raise BenchError("The generator outputs didn't turn on.")
        except Exception as exc:
            self.orb_outputs_off()
            if isinstance(exc, BenchError):
                raise
            raise BenchError("The drawing didn't load. Both generator outputs are off.") from exc
        if hidden:
            self.orb_hidden = True
            self.journal.add("bridge", "ACTION", f"Orb loaded, outputs off: {frames} frames of {FRAME_POINTS} points. "
                                                 "It appears when you say you there")
            return "My orb is loaded and out of sight. It appears when you say you there."
        self.journal.add("bridge", "ACTION", f"Orb on the scope: {frames} frames of {FRAME_POINTS} points, "
                                             f"each drawn {REPEAT} times, {FPS} frames a second")
        self.orb_live_start(appear=True)
        shorter = f" This generator's memory fits a {plain(Decimal(frames) / FPS)} second loop." if frames != FRAMES else ""
        if home:
            self.journal.add("bridge", "ACTION", "The scope is the orb's home screen (scope_orb home = true)")
            return f"My orb is on the scope.{shorter}"
        return f"My orb is on the scope.{shorter} Say stop the orb to take it off."

    def orb_screen(self):
        """The scope as the orb's screen: XY at one drawing a screen."""
        self.put("time_mode", "MAIN")    # XY mode refuses timebase changes
        self.put("timebase", Decimal(1) / (FPS * REPEAT) / 10)    # one drawing a screen (XY mode then picks its own)
        self.put("trigger_sweep", "AUTO")
        self.put("time_mode", "XY")
        self.write("scope", ":RUN")

    def orb_show(self):
        """The cue ("You there?"): the orb grows out of a point on the scope. None when there is nothing to show.

        It was loaded at startup with both outputs off, so this is a few writes and no wait. If something else used
        the generator in between, it loads again first, which takes a few seconds.
        """
        if not self.orb_cue or self.orb_cue_seen or self.orb_motion is not None or self.orb_aside:
            return None
        self.orb_cue_seen = True
        if not self.orb_hidden:
            if not self.orb_wired():
                return None                   # the generator may be wired for something else
            return self.scope_orb(Intent("scope_orb"), home=True)
        self.orb_hidden = False
        try:
            with self.orb_own():
                for ch in (1, 2):
                    self.put("display", "1", ch)
                self.orb_screen()
                self.write("generator", "OUTP1 ON")
                self.write("generator", "OUTP2 ON")
            self.verify_error_queue("generator")
        except Exception as exc:
            self.orb_outputs_off()
            raise BenchError("My orb didn't come up. Both generator outputs are off.") from exc
        self.orb_live_start(appear=True)
        self.journal.add("bridge", "ACTION", "The orb appeared on its cue")
        return "My orb is on the scope."

    def orb_file(self):
        path = getattr(self.wiring, "path", None)
        return path.with_name("scope-orb.json") if path else None

    def orb_saved(self):
        path = self.orb_file()
        try:
            return json.loads(path.read_text(encoding="utf-8")) if path and path.exists() else None
        except (OSError, ValueError):
            return None

    def orb_keep(self, before):
        path = self.orb_file()
        if not path:
            return
        try:
            if before is None:
                path.unlink(missing_ok=True)
            else:
                path.write_text(json.dumps(before, indent=1), encoding="utf-8")
        except OSError:
            pass

    def orb_outputs_off(self):
        self.orb_live_stop()
        for ch in (1, 2):
            try:
                self.write("generator", f"OUTP{ch} OFF", emergency=True)
            except Exception:
                pass

    def scope_orb_off(self, intent):
        """Both outputs off first, then the settings from before the orb."""
        self.require("generator")
        self.orb_aside = True                 # stays off until "show your orb", even in home mode
        self.orb_revealed = self.probe_view = self.orb_hidden = False
        self.orb_outputs_off()
        if any(enabled(self.query("generator", f"OUTP{ch}?")) for ch in (1, 2)):
            raise BenchError("A generator output still reports on. Turn it off at the front panel.")
        before, self.orb_before = self.orb_before or self.orb_saved(), None
        self.orb_keep(None)
        missed = []
        if before:
            gen, scope = before["generator"], before["scope"]
            for ch in (1, 2):
                old = gen[str(ch)]
                function = old["function"].upper()
                load = "INF" if _big(old["load"]) else old["load"]
                steps = [f"SOUR{ch}:VOLT:RANG:AUTO ON", f"OUTP{ch}:LOAD {load}", f"SOUR{ch}:FUNC {function if not function.startswith('ARB') else 'SIN'}",
                         f"SOUR{ch}:FREQ {old['frequency']}", f"SOUR{ch}:VOLT:UNIT {old['unit']}",
                         f"SOUR{ch}:VOLT {old['amplitude']}", f"SOUR{ch}:VOLT:OFFS {old['offset']}",
                         f"SOUR{ch}:BURS:STAT {old['burst']}", f"SOUR{ch}:SWE:STAT {old['sweep']}"]
                for command in steps:
                    try:
                        self.write("generator", command)
                    except BenchError:
                        missed.append(command)
            try:
                self.write("generator", f"OUTP:SYNC {gen['sync']}")
            except BenchError:
                missed.append("sync")
            restore = [("time_mode", scope["time_mode"], None), ("timebase", scope["timebase"], None),
                       ("trigger_sweep", scope["trigger_sweep"], None)]
            for ch in (1, 2):
                old = scope[str(ch)]
                restore += [("probe", old["probe"], ch), ("coupling", old["coupling"], ch), ("scale", old["scale"], ch),
                            ("offset", old["offset"], ch), ("display", "1" if enabled(old["display"]) else "0", ch)]
            for key, value, ch in restore:
                try:
                    self.put(key, value, ch)
                except (BenchError, ValueError, ArithmeticError):
                    missed.append(key)
        else:
            try:
                self.put("time_mode", "MAIN")
            except BenchError:
                missed.append("time_mode")
        self.journal.add("bridge", "ACTION", "Orb off the scope")
        text = "The orb is off. Both generator outputs are off"
        if before:
            text += ", and the generator and scope settings are back to how they were."
        else:
            text += ", and the scope is back in normal mode."
        if missed:
            text += " A few settings didn't go back; check the front panels."
        return text
