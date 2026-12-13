"""What is cabled to which scope input, as the person said it. Changes no instrument.

"The sync is wired to ext trig", "channel 2 is my filter output", "the supply is on channel 3".
The planner and the recipes use it to pick scope channels; it is saved next to the journal so it survives a restart.
"""
import json
import os
from pathlib import Path
import re
import tempfile

from .intent import GEN, SCOPE, Intent

SOURCES = {
    "generator 1": "generator channel 1", "generator 2": "generator channel 2", "generator sync": "the generator sync output",
    "supply": "the supply output", "circuit input": "your circuit's input", "circuit output": "your circuit's output",
}
INPUTS = {"CHAN1": "scope channel 1", "CHAN2": "scope channel 2", "CHAN3": "scope channel 3", "CHAN4": "scope channel 4",
          "EXT": "scope EXT TRIG"}
NUMBERS = {"1": "1", "one": "1", "2": "2", "two": "2", "3": "3", "three": "3", "4": "4", "four": "4"}

CIRCUIT = r"(?:circuit|dut|device under test|filter|amplifier|amp|op ?amp|board|breadboard|load|sensor)"
SOURCE = (
    r"(?:the |my |our )?(?:"
    rf"(?P<sync>(?:(?:function |waveform |signal )?generator(?:'s)? )?sync(?: output| out| signal)?)"
    rf"|(?P<gen>{GEN})(?:'s)?(?: (?:channel|ch|output) ?(?P<g>1|2|one|two))?(?: output| out| signal)?"
    r"|(?P<supply>(?:dc )?(?:power )?supply|psu)(?:'s)?(?: output| rail| voltage)?"
    rf"|(?:{CIRCUIT}(?:'s)? (?P<io>input|output|in|out))"
    rf"|(?:(?P<io2>input|output) of (?:the |my |our )?{CIRCUIT})"
    r")"
)
PLACE = (
    rf"(?:(?:the )?(?:{SCOPE}(?:'s)? )?(?:"
    r"(?:channel|ch|input) ?(?P<n>[1-4]|one|two|three|four)"
    r"|(?P<ext>ext(?:ernal)?(?: trig(?:ger)?)?(?: input)?|trigger input|ext trig)"
    rf")(?: (?:of|on) (?:the )?{SCOPE})?)"
)
LINK = (r"(?:is |are |'s )?(?:now |also )?(?:connected|wired|hooked(?: up)?|plugged(?: in)?|patched|attached|going|goes|go|"
        r"runs|run|feeds|feed|is|are|'s)(?: in)?(?: (?:to|on|into|onto|at))?")
WIRED = re.compile(r"\b(?:wired|wiring|connected|connect|hooked|plugged|patched|attached|cable|probe|probing|goes|going|"
                   r"runs|feeds|unplugged|disconnected|is on|are on|sees)\b")


def _source(match):
    if match["sync"]:
        return "generator sync"
    if match["gen"]:
        return f"generator {NUMBERS[match['g']] if match['g'] else '1'}"
    if match["supply"]:
        return "supply"
    io = match["io"] or match["io2"]
    return "circuit input" if io in {"input", "in"} else "circuit output"


def _place(match):
    return f"CHAN{NUMBERS[match['n']]}" if match["n"] else "EXT"


def parse_wiring(text):
    """A wiring statement, question or reset from a tidied sentence, or None."""
    text = text.strip(" .?!").replace("’", "'")
    text = re.sub(r"^(?:just so you know|fyi|note that|heads up)[, ]+", "", text)
    if re.fullmatch(r"(?:what(?:'s| is)|show(?: me)?|tell me|read(?: back)?|how(?:'s| is))(?: the)? (?:wiring|wired(?: where)?|connected where|"
                    r"hooked up)(?: (?:on|to) the (?:bench|scope))?|what(?:'s| is) (?:wired|connected|plugged in|hooked up)(?: (?:to )?where| to the scope)?|"
                    r"how(?: is| are)(?: the bench| everything| things| the cables)? (?:wired|connected|hooked up)|(?:the )?wiring", text):
        return Intent("wiring")
    if re.fullmatch(r"(?:forget|clear|reset|erase|wipe)(?: all)?(?: the| my)? (?:wiring|connections|cables)|"
                    r"(?:nothing is|nothing's) (?:wired|connected|plugged in)(?: anymore)?|i (?:unplugged|disconnected) everything", text):
        return Intent("wiring_forget")
    for form in (rf"{SOURCE} (?:is |are )?(?:now )?(?:unplugged|disconnected|not connected|off the scope)",
                 rf"i (?:unplugged|disconnected|removed) {SOURCE}(?: from (?:the )?{SCOPE})?"):
        match = re.fullmatch(form, text)
        if match:
            return Intent("wiring_forget", target=_source(match))
    for form in (rf"nothing(?:'s| is) (?:on|connected to|plugged into) {PLACE}",
                 rf"{PLACE} is (?:empty|free|unplugged|disconnected|not connected)"):
        match = re.fullmatch(form, text)
        if match:
            return Intent("wiring_forget", _place(match))
    for form in (rf"{SOURCE} {LINK} {PLACE}",
                 rf"i(?:'ve)? (?:connected|wired|hooked(?: up)?|plugged|patched|put|attached|ran) {SOURCE}(?: up)?(?: in)? (?:to|on|into|onto|at) {PLACE}",
                 rf"{PLACE} (?:is|'s) (?:on |connected to |wired to |hooked to |probing |measuring |watching |seeing )?{SOURCE}",
                 rf"{PLACE} (?:sees|probes|measures|watches) {SOURCE}"):
        match = re.fullmatch(form, text)
        if match:
            return Intent("wiring_set", _place(match), target=_source(match))
    return None


def wiring_phrases():
    """Router examples. Every line parses to a wiring intent."""
    return """\
Generator channel 1 is wired to scope channel 1
Generator sync is wired to scope external trigger
Supply is wired to scope channel 2
Circuit output is wired to scope channel 2
Circuit input is wired to scope channel 1
Scope channel 3 is unplugged
Show the wiring
Forget the wiring"""


class Wiring:
    """Scope input -> what the person said is on it."""

    def __init__(self, path=None):
        self.path = Path(path) if path else None
        self.inputs = {}
        if self.path and self.path.exists():
            try:
                saved = json.loads(self.path.read_text(encoding="utf-8"))
                self.inputs = {place: source for place, source in saved.items() if place in INPUTS and source in SOURCES}
            except (OSError, ValueError, AttributeError):
                self.inputs = {}

    def save(self):
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", dir=self.path.parent, delete=False, encoding="utf-8") as stream:
            json.dump(self.inputs, stream, indent=1)
        os.replace(stream.name, self.path)

    def place_of(self, source):
        return next((place for place, wired in self.inputs.items() if wired == source), None)

    def channel_of(self, source):
        """The scope channel number that sees this source, or None."""
        place = self.place_of(source)
        return int(place[-1]) if place and place.startswith("CHAN") else None

    def source_at(self, place):
        return self.inputs.get(place)

    def generator_channel_on_scope(self, generator_channel=1):
        """Where the generator's signal shows up: its own output, or the circuit input it drives."""
        return self.channel_of(f"generator {generator_channel}") or (
            self.channel_of("circuit input") if generator_channel == 1 else None)

    def connect(self, source, place):
        before = self.inputs.get(place)
        self.inputs = {wired_at: wired for wired_at, wired in self.inputs.items() if wired != source and wired_at != place}
        self.inputs[place] = source
        self.save()
        text = f"Got it: {SOURCES[source]} goes to {INPUTS[place]}."
        if before and before != source:
            text += f" I forgot {SOURCES[before]} there."
        if source == "generator sync" and place != "EXT":
            text += " The sync is a 0 to 3 volt square; it's usually wired to EXT TRIG."
        elif place == "EXT" and source != "generator sync":
            text += " To trigger the scope from the generator, say trigger the scope from the generator."
        return text

    def forget(self, source=None, place=None):
        if source:
            place = self.place_of(source)
            if not place:
                return f"I didn't have {SOURCES[source]} on the scope."
        if place:
            gone = self.inputs.pop(place, None)
            self.save()
            return f"OK, nothing on {INPUTS[place]}." if not gone else f"OK, {SOURCES[gone]} is off {INPUTS[place]}."
        self.inputs = {}
        self.save()
        return "OK, I forgot the wiring. Tell me what's on each scope input when you hook things up."

    def describe(self):
        if not self.inputs:
            return ("I don't know the wiring yet. Tell me, for example: the generator goes to channel 1, "
                    "the sync goes to ext trig.")
        parts = [f"{SOURCES[source]} goes to {INPUTS[place]}" for place, source in sorted(self.inputs.items())]
        text = "; ".join(parts)
        return text[0].upper() + text[1:] + "."

    def state(self):
        return {INPUTS[place]: SOURCES[source] for place, source in sorted(self.inputs.items())}

    def handle(self, intent):
        if intent.kind == "wiring_set":
            return self.connect(intent.target, intent.value)
        if intent.kind == "wiring_forget":
            return self.forget(intent.target, intent.value)
        return self.describe()
