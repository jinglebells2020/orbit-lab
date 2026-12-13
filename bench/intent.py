"""Translate the supported bench vocabulary into typed, bounded requests."""
from dataclasses import dataclass
from decimal import Decimal
import re

DIGIT_WORDS = "zero one two three four five six seven eight nine".split()
DIGITS = {word: str(index) for index, word in enumerate(DIGIT_WORDS)}
TEENS = "ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
WORD_VALUES = {word: int(value) for word, value in DIGITS.items()}
WORD_VALUES.update({word: value for value, word in enumerate(TEENS, 10)})
WORD_VALUES.update({word: value * 10 for value, word in enumerate(TENS, 2)})
DIGIT = "(?:" + "|".join(DIGIT_WORDS) + ")"
NONZERO_DIGIT = "(?:" + "|".join(DIGIT_WORDS[1:]) + ")"
UNDER_HUNDRED = rf"(?:{DIGIT}|{'|'.join(TEENS)}|(?:{'|'.join(TENS)})(?:[- ]{NONZERO_DIGIT})?)"
UNDER_THOUSAND = rf"(?:{NONZERO_DIGIT} hundred(?: (?:and )?{UNDER_HUNDRED})?|{UNDER_HUNDRED})"
WORDS = rf"(?:{NONZERO_DIGIT} thousand(?: (?:and )?{UNDER_THOUSAND})?|{UNDER_THOUSAND})"
NUMBER = rf"(?:[+-]?\d{{1,9}}(?:\.\d{{1,9}})?|(?:minus |negative )?{WORDS}(?: point {DIGIT}(?: {DIGIT}){{0,8}})?)"
SUPPLY = r"(?:(?:dc )?(?:power )?supply(?: output)?|psu|output)"
VOLTAGE_PREFIX = (
    r"(?:(?:set|change|adjust)(?: (?:it|(?:the )?(?:(?:power )?supply(?: output| voltage)?|output|voltage)))?(?: to| at)? |"
    r"(?:drop|raise)(?: it)?(?: to)? |"
    r"(?:put|bring|take)(?: (?:it|the (?:power )?supply(?: output)?|the output|the voltage))?(?: (?:at|on|to|up to|down to))? |"
    r"(?:give (?:me|us)|gimme)(?: an?)? |make it |go to |"
    r"(?:crank|bump|turn|dial|push|ramp)(?: (?:it|the (?:power )?supply(?: output)?|the output|the voltage))?(?: (?:up|down))?(?: to)? )"
)
VOLTAGE = rf"{VOLTAGE_PREFIX}?(?P<value>{NUMBER})(?: volts?| ?v)?"
POWER_ON = (rf"(?:(?:turn|switch) (?:the )?{SUPPLY} on|(?:turn|switch) on (?:the )?{SUPPLY}|enable (?:the )?{SUPPLY}|(?:the )?{SUPPLY} on|"
            rf"(?:turn|switch) it on|power (?:it |the {SUPPLY} )?up|power on (?:the )?{SUPPLY})")
POWER_OFF = (rf"(?:(?:turn|switch) (?:the )?{SUPPLY} off|(?:turn|switch) off (?:the )?{SUPPLY}|disable (?:the )?{SUPPLY}|"
             rf"(?:kill|cut|stop|shut (?:off|down)) (?:the )?{SUPPLY}|(?:the )?{SUPPLY} off|"
             rf"(?:turn|switch) it off|power (?:it |the {SUPPLY} )?(?:off|down)|output off|stop output)")
POWER_AT = rf"(?:i(?:'ll| will| want to|'d like to) )?{POWER_ON} (?:at|on|for|to|with|at a setting of) (?P<value>{NUMBER})\s*(?:v|volts?)"
GEN = r"(?:(?:waveform|wave|function|signal) generator|generator|awg)"
# Speech recognition often mishears instrument names. These spellings come from real sessions.
SCOPE = r"(?:scope|oscilloscope|o-scope|skull|scoop)"
DMM = r"(?:dmm|d\.? ?m\.? ?m\.?|dmn|gemm|the mm|multi-?meter|multimeter|volt ?meter|meter)"
CH = r"(?:ch(?:annel)?\s*)?(?P<channel>1|2|one|two)"
SET = r"(?:set|change|adjust)"
READ = r"(?:read|measure|check)"
HERTZ = r"(?P<unit>hz|hertz|khz|kilohertz|mhz|megahertz|uhz|µhz|microhertz)"
VOLTS = r"(?P<unit>v|volts?|mv|millivolts?)"
VPP = r"(?P<unit>vpp|volts? peak[- ]to[- ]peak|mvpp|millivolts? peak[- ]to[- ]peak)"
TIME = r"(?P<unit>s|seconds?|ms|milliseconds?|us|µs|microseconds?|ns|nanoseconds?)"
AMPS = r"(?P<unit>ma|milliamps?|a|amps?|amperes?)"
DIV = r"(?:\s*(?:/\s*div(?:ision)?|per division))?"
FACTOR = {
    **dict.fromkeys(("khz", "kilohertz"), Decimal(1000)),
    **dict.fromkeys(("mhz", "megahertz"), Decimal(1000000)),
    **dict.fromkeys(("mv", "millivolt", "millivolts", "mvpp", "millivolt peak to peak",
                     "millivolts peak to peak", "ma", "milliamp", "milliamps", "ms",
                     "millisecond", "milliseconds"), Decimal("0.001")),
    **dict.fromkeys(("us", "µs", "microsecond", "microseconds", "uhz", "µhz", "microhertz"), Decimal("0.000001")),
    **dict.fromkeys(("ns", "nanosecond", "nanoseconds"), Decimal("0.000000001")),
}
WAVES = {"sine": "SIN", "square": "SQU", "triangle": "TRI", "ramp": "RAMP", "pulse": "PULS", "noise": "NOIS"}
MODES = {
    "dc voltage": "VOLT:DC", "ac voltage": "VOLT:AC", "resistance": "RES",
    "frequency": "FREQ", "dc current": "CURR:DC", "ac current": "CURR:AC",
}
MEASUREMENTS = {"frequency": "FREQUENCY", "peak to peak": "PK2PK", "peak-to-peak": "PK2PK",
                "period": "PERIOD", "rms": "CRMS", "mean": "MEAN"}


@dataclass(frozen=True)
class Intent:
    kind: str
    value: Decimal | str | None = None
    channel: int | None = None
    target: str | None = None


def tidy(text: str) -> str:
    text = text.lower().strip().rstrip(".?!").replace("’", "'")
    text = re.sub(r"^(?:(?:hey bench(?: partner)?|(?:could|can|would) you|please|ok(?:ay)?|so|now|alright|"
                  r"i(?:'ll| will| want to|'d like to)|let'?s)[, ]+)+", "", text)
    text = re.sub(r"[, ]+please$", "", text)
    return " ".join(text.split())


DEVICE_WORDS = {
    "generator": GEN, "scope": SCOPE, "dmm": r"(?:digital )?" + DMM,
    "supply": r"(?:(?:dc )?power supply|supply|psu)",
}
DEVICE = r"(?:the |a |an |my |our |your |this )?(?P<device>" + "|".join(DEVICE_WORDS.values()) + r"|it|that|this one)"
EQUIPMENT = r"(?:instruments?|equipment|devices?|tools?)"
NEW_DEVICE = r"(?:new|newly (?:connected|attached)|latest) (?:tool|instrument|device|meter|multimeter|generator|scope|supply)"
MODEL = (r"(?:(?:keysight(?: technologies)?|agilent|tektronix|rigol|siglent|fluke|keithley) )?(?:model )?"
         rf"(?:(?:[a-z]{{1,12}}[ -]?)?[0-9][a-z0-9/-]{{1,20}}(?: [a-z]{{1,3}})?|"
         rf"(?:(?:[a-z] ){{1,4}})?{DIGIT}(?: {DIGIT}){{1,12}}(?: [a-z])?)")
TARGET = (rf"(?:(?:the|my|our|that|this) )?(?P<target>(?:{NEW_DEVICE}|{MODEL})"
          r"(?: (?:with )?serial(?: number)? [a-z0-9][a-z0-9-]{0,39})?)")
# A noun phrase is matched against this particular device's learned labels in
# discovery.learned_read. It is never forwarded to the instrument as a command.
MEASURE = r"(?P<quantity>[a-z0-9][a-z0-9' -]{0,80})"


def device_question(words):
    if re.fullmatch(r"what(?:'s| is) (?:new|different)|what (?:has )?(?:just )?changed(?: (?:on|at) (?:my|the|this) bench)?", words):
        return Intent("device_changes")
    if re.fullmatch(r"what (?:did i (?:just )?(?:plug in|connect|attach)|(?:was|got) (?:just )?(?:connected|plugged in|attached))", words):
        return Intent("device_changes", "connected")
    if re.fullmatch(r"what (?:did i (?:just )?(?:unplug|disconnect|remove)|(?:was|got) (?:just )?(?:disconnected|unplugged|removed))", words):
        return Intent("device_changes", "disconnected")
    for pattern in (rf"what did {TARGET} teach you", rf"what (?:did you learn|have you learned) (?:from|about) {TARGET}"):
        match = re.fullmatch(pattern, words)
        if match:
            return Intent("device_learning", target=match["target"])
    if words in {"what did it teach you", "what did you learn about it", "what have you learned about it"}:
        return Intent("device_learning", target="it")
    for pattern in (rf"what (?:else )?can {TARGET} do", rf"what (?:can|could) you do with {TARGET}",
                    rf"(?:tell me about|what about|can you use|can you see|identify) {TARGET}",
                    rf"what (?:can|does) {TARGET} (?:measure|support)", rf"what (?:is|was) {TARGET}"):
        match = re.fullmatch(pattern, words)
        if match:
            return Intent("device_capabilities", target=match["target"])
    for pattern in (rf"(?:read|check|measure) {TARGET}(?:'s (?:current )?{MEASURE})?",
                    rf"(?:read|check|measure|get|take) (?:a |the )?{MEASURE} (?:from|on|with|using) {TARGET}",
                    rf"what (?:is|does) {TARGET} (?:read|reading|measure)"):
        match = re.fullmatch(pattern, words)
        if match:
            return Intent("device_read", match.groupdict().get("quantity"), target=match["target"])
    match = re.fullmatch(rf"(?:read|check|measure) (?:its |(?:the )?){MEASURE} (?:with|from|on|using) it", words)
    if match:
        return Intent("device_read", match["quantity"], target="it")
    return None


def discovery(text):
    """Match questions about the bench without interpreting any embedded phrase as a command."""
    words = " ".join(re.sub(r"[,?!\.;:—–]+", " ", text.lower().replace("’", "'")).split())
    words = re.sub(r"^(?:(?:now|well|so|okay|ok|hey bench(?: partner)?|please|um|uh) )+", "", words)
    words = re.sub(r" please$", "", words)
    words = re.sub(r"^(?:can|could|would) you (?:please )?(?=tell me |show me |list |name |identify |read |check )", "", words)
    words = re.sub(r"^(?:tell me |show me )(?=what|which)", "", words)
    device = device_question(words)
    if device:
        return device
    if re.fullmatch(
        rf"(?:(?:what|which)(?: kinds? of)? {EQUIPMENT} (?:(?:do|can) you (?:see|use|access|control|have)|"
        r"(?:are|is) (?:connected|available|here|on (?:the|your) bench)|are you connected to)|"
        rf"(?:list|show me|name|identify) (?:all )?(?:the |your )?(?:connected |available |bench )?{EQUIPMENT}|"
        r"what(?:'s| is) (?:connected|available|on (?:the|your) bench)|"
        r"what can you do(?: on (?:this|the) bench)?)"
        r"(?: (?:connected|right now|now|here|to (?:the|your) bench|on (?:the|your|this) bench))?", words
    ):
        return Intent("inventory")

    # Speech often contains a restart. Only a fully matched informational
    # question can follow these prefixes. Commands never receive this rewrite.
    question = re.sub(r"^(?:what about )?(?:(?:can|could) you generate )?(?=(?:can|could) you )", "", words)
    for kind, pattern in (
        ("capabilities",
         rf"(?:(?:(?:can|could|do) you|are you able to) (?:please )?(?:use|access|control|operate|see|have|work with)|"
         rf"what (?:else )?(?:can|could) you do with|(?:tell me|what|how) about|how (?:do i|can i) use|does this bench have) {DEVICE}"),
        ("capabilities", rf"what can {DEVICE} do"),
        ("capabilities", rf"is {DEVICE} (?:connected|available|supported)"),
        ("waveforms", rf"(?:can|could) {DEVICE} (?:make|generate|produce) (?:a |an )?(?:sine|square|triangle|ramp) wave"),
        ("waveforms", rf"(?:what|which)(?: kinds? of)? (?:waveforms|waves|shapes)(?: can| does) {DEVICE} (?:make|generate|produce|support)"),
        ("settings", rf"(?:read|check|show me|tell me) (?:the )?(?:settings (?:of|on|for)) {DEVICE}"),
        ("settings", rf"(?:read|check|show me|what are) {DEVICE}(?:'s)? (?:current )?settings"),
        ("settings", rf"what(?:'s| is) {DEVICE} set to"),
    ):
        match = re.fullmatch(pattern, question)
        if match:
            device = next((key for key, name in DEVICE_WORDS.items() if re.fullmatch(name, match["device"])), None)
            return Intent(kind, device)
    if re.fullmatch(r"(?:what|which)(?: kinds? of)? (?:waveforms|waves|shapes) can you (?:make|generate|produce)|"
                    r"(?:can|could) you (?:make|generate|produce) (?:a |an )?(?:sine|square|triangle|ramp) wave", question):
        return Intent("waveforms", "generator")
    if re.fullmatch(r"what(?:'s| is) the (?:(?:power )?supply(?:'s)? )?(?:voltage )?set ?point(?: now| right now)?|"
                    r"what(?: voltage)? is (?:it|the (?:power )?supply) set (?:to|at)(?: now| right now)?|"
                    r"what voltage is (?:it|the (?:power )?supply) at(?: now| right now)?", question):
        return Intent("settings", "supply")
    if question in {"what are its settings", "what are its current settings", "read its settings",
                    "show me its settings", "what are the settings"}:
        return Intent("settings")
    if question in {"read it", "check it", "can you read it", "could you read it"}:
        return Intent("read_focused")
    return None


# A yes or no in the words people actually use: "confirm", "I said yes, do it", "go ahead", "no, cancel that".
# The whole utterance must be assent (or refusal) plus filler. "Yes, set it to 5 volts" is a new command.
YES_PHRASES = (r"\b(?:do (?:it|that|this)|go ahead|go for it|go on|carry on|apply it|make it so|that'?s (?:right|correct)|"
               r"sounds good|send it|let'?s (?:go|do (?:it|that|this))|please do|of course|all right|uh huh|mm hmm)\b")
YES_WORDS = r"\b(?:yes|yeah|yep|yup|ya|sure|correct|affirmative|confirm(?:ed)?|approved?|ok(?:ay)?|alright|proceed|absolutely|definitely)\b"
NO_PHRASES = r"\b(?:never ?mind|forget (?:it|that|about it)|scratch that|don'?t(?: do (?:it|that))?|do not(?: do (?:it|that))?|not now)\b"
NO_WORDS = r"\b(?:no|nope|nah|cancel(?:led)?|abort)\b"
FILLER = r"\b(?:i said|i say|i|said|ok(?:ay)?|please|now|then|and|so|just|it|that|this|the|change|plan|thanks|thank you|bench(?: partner)?)\b"
# "No, I said the supply" is a correction, not a cancel, so a no takes fewer filler words.
NO_FILLER = r"\b(?:please|thanks|thank you|that|it|this|the change|the plan|just|bench(?: partner)?)\b"


def _only(words, strong, phrases, filler=FILLER):
    if not re.search(phrases, words) and not re.search(strong, words):
        return False
    rest = re.sub(filler, " ", re.sub(strong, " ", re.sub(phrases, " ", words)))
    return not rest.strip()


def _words(text):
    return " ".join(re.sub(r"[^a-z']+", " ", text.lower().replace("’", "'")).split())


def assent(text):
    words = _words(text)
    if re.search(rf"{NO_WORDS}|{NO_PHRASES}|\b(?:not|wait|hold|stop)\b", words):
        return False
    return _only(words, YES_WORDS, YES_PHRASES)


def dissent(text):
    return _only(_words(text), NO_WORDS, NO_PHRASES, NO_FILLER)


def numeric(text: str) -> Decimal:
    negative = text.startswith(("minus ", "negative "))
    text = text.removeprefix("minus ").removeprefix("negative ")
    whole, _, fraction = text.partition(" point ")
    if whole[0].isalpha():
        thousands = subtotal = 0
        for word in whole.replace("-", " ").split():
            if word == "hundred":
                subtotal *= 100
            elif word == "thousand":
                thousands = subtotal * 1000
                subtotal = 0
            elif word != "and":
                subtotal += WORD_VALUES[word]
        whole = str(thousands + subtotal)
    if fraction:
        whole += "." + "".join(DIGITS[word] for word in fraction.split())
    value = Decimal(whole)
    return value.copy_negate() if negative else value


def channel_number(token):
    return {"1": 1, "one": 1, "2": 2, "two": 2}.get(token)


# A first sentence that is only talk ("Okay, let's see how smart you are.") may come before a command in one breath.
# A sentence with a number, a unit or an instrument in it is never dropped: it may be a command of its own.
CORRECTED_UNIT = r" volts?| ?v\b|\s*(?:hz|hertz|khz|kilohertz)\b"
SPOKEN_COMMAND = re.compile(r"\d|\b(?:supply|psu|generator|scope|oscilloscope|meter|multimeter|dmm|volts?|amps?|milliamps?|"
                            r"hertz|channel|output|probe|trigger|timebase)\b")


# What people put in front of a request when they repeat or correct it: "No, get back to the scope",
# "I don't know, I said, get the orb back". The request is what follows.
RESTATED = re.compile(r"^(?:(?:no|nah|nope|like|okay|ok|so|um|uh|well|i mean|i don'?t know|i dunno|listen|look)[,.!]? +)*"
                      r"(?:i (?:just |literally )?said[,.]? +|what i said (?:was|is)[,.]? +)?", re.I)
STUTTER = re.compile(r"^([a-z][\w']*(?: [a-z][\w']*){0,3})[,.]? +(?=\1\b)", re.I)
# "Stop." on its own means stop talking. It never turns anything off: "stop the orb" and "output off" do that.
HUSH = re.compile(r"(?:(?:ok|okay|no|hey|alright|wait|please)[, ]+)*(?:stop(?: (?:talking|there|please|for a (?:sec|second|moment)))?"
                  r"|shush|sh+|hush|quiet|be quiet|enough|that'?s enough)")


def hush(text: str) -> bool:
    """ "Stop.", "okay, stop", "shush": stop talking."""
    return bool(HUSH.fullmatch(" ".join(restated(text).lower().strip(" .!?…").replace("’", "'").split())))


def restated(text: str) -> str:
    """The request without the lead-in, when there is more after it. "No." stays "No."."""
    rest = RESTATED.sub("", text.strip(), count=1)
    rest = STUTTER.sub("", rest, count=1)                   # "get back, get back to the scope"
    return rest if rest.strip(" ,.!?…") else text


def fragment(text: str) -> bool:
    """A sentence cut off mid-way ("Set...", "So, can you make me see…"). The rest is still coming."""
    return text.rstrip().endswith(("...", "…")) and parse(text).kind == "help"


def parse(text: str, focus: str | None = None) -> Intent:
    """Turn what was said into an intent. focus names the instrument the conversation is about."""
    text = restated(text)
    if focus != "scope" and hush(text):       # talking about the scope, "stop" stops its capture
        return Intent("hush")
    intent = parse_sentence(text, focus)
    if intent.kind == "help":
        sentences = re.split(r"(?<=[.!?])\s+(?=\S)", text.strip())
        for k in range(1, len(sentences)):
            if SPOKEN_COMMAND.search(tidy(sentences[k - 1])):
                break
            later = parse_sentence(" ".join(sentences[k:]), focus)
            if later.kind != "help":
                return later
    return intent


def parse_sentence(text: str, focus: str | None = None) -> Intent:
    """Turn one sentence into an intent."""
    from .wiring import parse_wiring
    wiring = parse_wiring(tidy(text))     # "the sync goes to ext trig" is a note, never a command
    if wiring:
        return wiring
    from .lab import parse_lab
    lab = parse_lab(text)                 # "next step", "record that as Vout", "show me the wiring"
    if lab:
        return lab
    intent = _parse(text, focus)
    on_channel = intent.kind == "device_read" and re.fullmatch(r"ch(?:annel)? ?(?:[1-4]|one|two|three|four)", intent.target or "")
    if intent.kind == "help" or on_channel:
        from .generator import parse_generator
        from .recipes import parse_recipe
        from .scope import parse_scope
        words = tidy(text)
        recipe = parse_recipe(words)
        if recipe:
            return recipe
        # A sentence that names the generator is about the generator first; anything else, the scope first.
        found = None
        if re.search(rf"\b{GEN}\b", words):
            found = parse_generator(words, focus) or parse_scope(words, assume_scope=focus == "scope")
        else:
            found = parse_scope(words, assume_scope=focus == "scope") or parse_generator(words, focus)
        if found:
            return found
    return intent


def _parse(text: str, focus: str | None = None) -> Intent:
    question = discovery(text)
    if question:
        return question
    text = tidy(text)
    if assent(text):
        return Intent("confirm")
    if dissent(text):
        return Intent("cancel")
    if text == "please":
        return Intent("repeat")
    unclear_voltage = re.fullmatch(rf"roll (?:it (?:to )?)?(?P<value>{NUMBER})\s*(?:v|volts?)", text)
    if unclear_voltage:
        return Intent("clarify_voltage", numeric(unclear_voltage["value"]))
    if re.fullmatch(POWER_OFF, text):
        return Intent("off")
    if re.fullmatch(POWER_ON, text):
        return Intent("on")
    match = re.fullmatch(POWER_AT, text)
    if match:
        return Intent("voltage_on", numeric(match["value"]))
    led_by_correction = bool(re.match(r"(?:actually|sorry|i mean|correction)[, ]+", text))
    text = re.sub(r"^(?:actually|sorry|i mean|correction)[, ]+", "", text)
    pieces = re.split(r"[,.;… —–-]+(?:sorry|actually|i mean|correction)[,.;… —–-]+", text)
    if len(pieces) > 1 and all(re.fullmatch(VOLTAGE, part.strip(" ,.;")) for part in pieces[:-1]):
        text = pieces[-1]
    elif len(pieces) > 1 and re.fullmatch(rf"{NUMBER}(?:{CORRECTED_UNIT})?", pieces[-1].strip(" ,.;…")):
        # "Turn on the supply at three point three, sorry, three volts": the correction replaces the last number.
        # "Slow it down to ten hertz… sorry, one hertz" works the same way.
        head = " ".join(pieces[:-1]).strip(" ,.;…")
        numbers = list(re.finditer(rf"(?<![\w.]){NUMBER}(?![\w.])(?:{CORRECTED_UNIT})?", head))
        if numbers:
            text = head[:numbers[-1].start()] + pieces[-1].strip(" ,.;…") + head[numbers[-1].end():]
    text = text.strip(" ,.;…")
    # A correction on its own, after the readback started: "I just— sorry, to one hertz".
    alone = re.fullmatch(rf"(?:.*\b)?(?:sorry|i mean|i meant|correction|actually)[,.… ]+(?:to |at )?"
                         rf"(?P<value>{NUMBER})\s*(?P<unit>hz|hertz|khz|kilohertz|v|volts?)", text)
    if not alone and led_by_correction:      # "Sorry, to one hertz": the lead-in was taken off above
        alone = re.fullmatch(rf"(?:to |at )?(?P<value>{NUMBER})\s*(?P<unit>hz|hertz|khz|kilohertz)", text)
    if alone:
        scale = Decimal(1000) if alone["unit"] in {"khz", "kilohertz"} else Decimal(1)
        unit = "volts" if alone["unit"].startswith("v") else "hertz"
        return Intent("correction", numeric(alone["value"]) * scale, target=unit)
    from .wavegen import parse_wavegen
    wavegen = parse_wavegen(text)        # the scope's own generator: "light the LED ring", "slow it down to 1 hertz"
    if wavegen:
        return wavegen
    named = re.fullmatch(r"(?:on |for |to )?(?:the )?(?:dc )?(?:power )?supply(?: output)?[,:]? (?P<rest>.+)", text)
    if named and re.search(r"\d|volts?\b|\bv\b|\bon\b|\boff\b", named["rest"]):
        text = named["rest"]
    text = re.sub(r"(?: (?:on|for|of) (?:the )?(?:dc )?(?:power )?supply(?: output)?)$", "", text)
    if re.fullmatch(POWER_OFF, text):
        return Intent("off")
    if re.fullmatch(POWER_ON, text):
        return Intent("on")
    match = re.fullmatch(POWER_AT, text)
    if match:
        return Intent("voltage_on", numeric(match["value"]))
    match = (re.fullmatch(rf"(?:with )?(?P<value>{NUMBER})\s*(?:volts?|v) (?:on (?:the )?)?output(?: on)?", text) or
             re.fullmatch(rf"output on (?:at|to|with) (?P<value>{NUMBER})\s*(?:volts?|v)", text))
    if match:
        return Intent("voltage_on", numeric(match["value"]))
    match = re.fullmatch(rf"at (?P<value>{NUMBER})\s*(?:volts?|v)", text)
    if match:
        return Intent("voltage", numeric(match["value"]))
    match = re.fullmatch(rf"{VOLTAGE}(?P<enable> and {POWER_ON})?", text)
    if match:
        return Intent("voltage_on" if match["enable"] else "voltage", numeric(match["value"]))

    # An omitted instrument name is resolved against the same controller's
    # recent conversation. Keep the unit/shape grammar and bounds identical
    # to the fully named generator command.
    followup = re.fullmatch(
        rf"{SET} (?:(?:its |the )?(?P<parameter>frequency|amplitude|offset|load|waveform|shape)(?: to)? |"
        rf"it to )(?P<value>.+)", text
    )
    if followup:
        parameter, value = followup["parameter"], followup["value"]
        if parameter is None:
            if re.fullmatch(rf"{NUMBER}\s*{HERTZ}", value):
                parameter = "frequency"
            elif re.fullmatch(rf"{NUMBER}\s*{VPP}", value):
                parameter = "amplitude"
            elif re.fullmatch(rf"(?:a )?(?:{'|'.join(WAVES)})(?: wave)?", value):
                parameter, value = "waveform", value.removeprefix("a ")
        if parameter:
            command = _parse(f"set generator {parameter} to {value}")
            if command.kind in {"frequency", "gen_amplitude", "gen_offset", "gen_wave", "gen_load"}:
                return Intent(f"focused_{command.kind}", command.value)

    for kind, pattern in (
        ("current_limit", rf"{SET} (?:the )?(?:supply )?current limit (?:to )?(?P<value>{NUMBER})\s*{AMPS}"),
        ("frequency", rf"{SET} (?:the )?{GEN}(?: {CH})?(?: frequency)? (?:to )?(?P<value>{NUMBER})\s*{HERTZ}"),
        ("gen_amplitude", rf"{SET} (?:the )?{GEN}(?: {CH})? amplitude (?:to )?(?P<value>{NUMBER})\s*{VPP}"),
        ("gen_offset", rf"{SET} (?:the )?{GEN}(?: {CH})? offset (?:to )?(?P<value>{NUMBER})\s*{VOLTS}"),
        ("scope_timebase", rf"{SET} (?:the )?{SCOPE} (?:timebase|time base|time scale) (?:to )?(?P<value>{NUMBER})\s*{TIME}{DIV}"),
        ("scope_scale", rf"{SET} (?:the )?{SCOPE} {CH} (?:scale|vertical scale) (?:to )?(?P<value>{NUMBER})\s*{VOLTS}{DIV}"),
        ("scope_trigger", rf"{SET} (?:the )?{SCOPE} trigger level (?:to )?(?P<value>{NUMBER})\s*{VOLTS}"),
    ):
        match = re.fullmatch(pattern, text)
        if match:
            fields = match.groupdict()
            units = fields["unit"].replace("-", " ")
            return Intent(kind, numeric(fields["value"]) * FACTOR.get(units, 1), channel_number(fields.get("channel")))

    match = re.fullmatch(rf"{SET} (?:the )?{GEN}(?: {CH})? (?:waveform|shape) (?:to )?({'|'.join(WAVES)})(?: wave)?", text)
    if match:
        return Intent("gen_wave", WAVES[match[2]], channel_number(match["channel"]))
    match = re.fullmatch(rf"{SET} (?:the )?{GEN}(?: {CH})? load (?:to )?(high impedance|high z|50 ohms)", text)
    if match:
        return Intent("gen_load", "50" if match[2] == "50 ohms" else "INF", channel_number(match["channel"]))
    match = re.fullmatch(rf"(?:turn (?:the )?)?{GEN}(?: {CH})? output (on|off)", text)
    if match:
        return Intent(f"gen_{match[2]}", channel=channel_number(match["channel"]))
    # Sync output first: "turn on the generator sync" is not "turn on the generator".
    sync = r"(?:sync|synch|sync output|sync out|trigger out(?:put)?)"
    for state, verbs in (("ON", r"(?:turn|switch) on|enable|start"), ("OFF", r"(?:turn|switch) off|disable|stop|kill")):
        match = (re.fullmatch(rf"(?:{verbs})(?: the)?(?: {GEN}(?:'s)?)? {sync}(?: (?:on|for|from) {CH})?", text)
                 or re.fullmatch(rf"(?:turn|switch)(?: the)?(?: {GEN}(?:'s)?)? {sync} {state.lower()}(?: (?:on|for|from) {CH})?", text)
                 or re.fullmatch(rf"(?:the )?(?:{GEN}(?:'s)? )?{sync} {state.lower()}", text))
        if match:
            return Intent("gen_sync", state, channel_number(match.groupdict().get("channel")))
    output = r"(?: output| signal)?"
    for kind, verbs, word in (("gen_on", r"(?:turn|switch|flip) on|enable|start|activate|fire up", "on"),
                              ("gen_off", r"(?:turn|switch|flip|shut) off|disable|stop|kill|cut|shut down|deactivate", "off")):
        match = (re.fullmatch(rf"(?:{verbs})(?: the)? {GEN}(?: {CH})?{output}", text)
                 or re.fullmatch(rf"(?:{verbs})(?: the)? {GEN}{output} on {CH}", text)
                 or re.fullmatch(rf"(?:turn|switch|flip)(?: the)? {GEN}(?: {CH})?{output} {word}", text)
                 or re.fullmatch(rf"(?:the )?{GEN}(?: {CH})?{output} {word}", text)
                 or re.fullmatch(rf"(?:{verbs})(?: the)? (?:output|signal) (?:on|of) the {GEN}(?: {CH})?", text))
        if match:
            return Intent(kind, channel=channel_number(match.groupdict().get("channel")))
    match = re.fullmatch(rf"{SET} (?:the )?{SCOPE} {CH} coupling (?:to )?(ac|dc|ground|gnd)", text)
    if match:
        return Intent("scope_coupling", "GND" if match[2] == "ground" else match[2].upper(), channel_number(match["channel"]))
    match = re.fullmatch(rf"(run|stop|pause|resume) (?:the )?{SCOPE}", text)
    if match:
        return Intent("scope_run", "RUN" if match[1] in {"run", "resume"} else "STOP")
    match = re.fullmatch(rf"{READ} (?:the )?{SCOPE}(?: {CH})?(?: ({'|'.join(MEASUREMENTS)}))?", text) or re.fullmatch(
        rf"what(?:'s| is) (?:the )?{SCOPE} (?:saying|showing|seeing|reading|measuring|displaying)(?: on {CH})?(?: (?:right )?now)?()",
        text)
    if match:
        return Intent("scope", MEASUREMENTS[match[2] or "frequency"], channel_number(match["channel"]))
    match = re.fullmatch(rf"{SET} (?:the )?{DMM}(?: mode)? (?:to )?({'|'.join(MODES)})", text)
    if match:
        return Intent("dmm_mode", MODES[match[1]])
    match = re.fullmatch(rf"{READ} (?:the )?{GEN}(?: {CH})?(?: frequency| settings)?", text)
    if match:
        return Intent("generator", channel=channel_number(match["channel"]))
    for kind, pattern in {
        "current": r"(?:(?:what(?:'s| is) (?:the )?current|(?:read|measure|check|tell me) (?:the )?(?:supply )?current|current)(?: draw)?|how much current (?:is it|is the circuit|are we) drawing)(?: now)?",
        "measured_voltage": rf"(?:{READ} (?:(?:the|actual|measured) )?(?:supply )?voltage|what(?:'s| is) (?:the )?(?:supply )?voltage)(?: now)?",
        "dmm": rf"{READ} (?:the )?{DMM}",
        "scope_identity": rf"(?:identify (?:the )?{SCOPE}|check (?:the )?{SCOPE} identity)",
        "status": (rf"(?:status|bench status|(?:{READ} )?(?:the )?(?:power )?supply status|{READ} (?:the )?supply|"
                   rf"is (?:the )?(?:(?:power )?supply|output|supply output|it) (?:on|off|running|live)|"
                   rf"what(?:'s| is) (?:the )?(?:power )?supply doing|how(?:'s| is) (?:the )?(?:power )?supply)"),
        "scope_capture": rf"(?:(?:take |save |capture )(?:a |the )?{SCOPE} (?:screenshot|screen)|(?:take |save )?(?:a )?screenshot (?:of )?(?:the )?{SCOPE})",
        "gen_capture": rf"(?:(?:take |save |capture )(?:a |the )?{GEN} (?:screenshot|screen)|(?:take |save )?(?:a )?screenshot (?:of )?(?:the )?{GEN})",
        "snapshot": r"(?:(?:take |save |capture )(?:a |the )?(?:bench )?snapshot|snapshot|bench check|check all instruments)",
        "joke": r"(?:tell me a joke|say something funny|make me laugh|joke)",
        "hello": r"(?:hello|hi|hey|good morning|good evening)(?: bench partner)?",
        "repeat": r"(?:(?:so[, ]+)?what did you (?:just )?say|(?:say|play|do) it again|(?:repeat|say) (?:that|the last (?:thing|reply|message))(?: again)?)(?: please)?",
        "report": r"(?:i(?:'m| am) (?:working on|writing) (?:this|a|my|the) lab report|help me (?:with|write) (?:this|a|my|the) lab report)",
        "latency": r"(?:why are you (?:replying|responding|talking) so slow(?:ly)?|why are you so slow|why is the voice so slow)",
    }.items():
        if re.fullmatch(pattern, text):
            return Intent(kind)
    # Some instruments advertise an all-letter model (for example FLEXDCA).
    # Named questions are matched after the normal instrument vocabulary so
    # "read the current" and ordinary electronics definitions keep their roles.
    name = r"(?:(?:the|my|our) )?(?P<target>[a-z][a-z0-9-]*(?: [a-z0-9-]+){0,3})"
    match = re.fullmatch(rf"what can {name} do", text)
    if match:
        return Intent("device_capabilities", target=match["target"])
    match = re.fullmatch(rf"(?:read|measure|check) (?:the )?{MEASURE} (?:from|on|using|with) {name}", text)
    if match:
        return Intent("device_read", match["quantity"], target=match["target"])
    return Intent("help")
