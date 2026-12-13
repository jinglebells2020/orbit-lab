"""Shared expression IDs and corresponding delivery cues for exact-script speech."""
import re

PROSODY = {
    "neutral": "Use an easy, even conversational tone.",
    "warm": "Sound welcoming, with a gentle lift in pitch.",
    "curious": "Sound interested and inviting. Give the question room to land.",
    "focused": "Use an even, matter-of-fact cadence. Articulate settings, units and output states precisely.",
    "wry": "State any bench result plainly. Give the punchline a small pause and dry, understated timing.",
    "pleased": "Sound quietly satisfied. Keep the result and its units clear.",
    "concerned": "Sound attentive and calm. Give the fault and recovery instructions deliberate emphasis.",
    "thoughtful": "Use a measured, explanatory cadence and a brief pause between ideas.",
    "awkward": "Polite, with a flicker of embarrassment: a tiny hesitation where he corrects himself, then smooth again.",
    "unimpressed": "Politely unimpressed. Slow, dry and understated, as if surveying a very modest room.",
    "deadpan": "Completely deadpan. Calm, flat and unhurried, with no emphasis at all. Let the line land by itself.",
}


def safe_expression(value):
    return value if isinstance(value, str) and value in PROSODY else "neutral"


ACCENT = {"neutral": .22, "warm": .50, "curious": .66, "focused": .34, "wry": .76,
          "pleased": .58, "concerned": .40, "thoughtful": .43, "awkward": .45, "unimpressed": .30, "deadpan": .05}
SENTENCE_END = re.compile(r"[.!?][”’\x22']?\s+(?=\S)")
SPOKEN_TOKEN = re.compile(r"[+−-]?\d+(?:\.\d+)?|[^\W\d_]+(?:['’][^\W\d_]+)*|[,.!?;:]", re.UNICODE)


def speech_seconds(text):
    """Estimate relative delivery time, including spoken decimals and punctuation pauses."""
    seconds = 0.0
    for token in SPOKEN_TOKEN.findall(text):
        if token in (".", "!", "?"):
            seconds += .20
        elif token in (",", ";", ":"):
            seconds += .11
        elif token[0].isdigit() or token[0] in "+−-":
            integer, dot, fraction = token.lstrip("+−-").partition(".")
            # 3.30 is spoken as "three point three zero".
            words = 1 + (len(integer) - 1) * .42 + (1 + len(fraction) if dot else 0)
            seconds += .32 * (words + (token[0] in "+−-"))
        elif token.isupper() and 2 <= len(token) <= 4:
            seconds += .22 * len(token)
        else:
            seconds += .24 + .024 * min(len(token), 12)
    return seconds


def cue_score(text, expression, aside_at=None, confirmation=False, beats=None):
    """Position semantic beats in the delivered script; decimal points aren't sentence boundaries."""
    expression = safe_expression(expression)
    first = {"at": 0.0, "expression": expression, "accent": ACCENT[expression]}
    if confirmation or expression == "concerned" or not text:
        return [first]
    boundaries = [match.end() for match in SENTENCE_END.finditer(text)]
    scripted, beats = beats, []
    if scripted:
        beats = [(offset, safe_expression(mood), ACCENT[safe_expression(mood)]) for offset, mood in scripted]
    elif aside_at is not None:
        first["expression"] = "warm" if expression == "warm" else "focused"
        first["accent"] = ACCENT[first["expression"]]
        beats.append((aside_at, "wry", .82))
    elif expression == "wry" and boundaries:
        first.update(expression="warm", accent=.43)
        beats.append((boundaries[0], "wry", .87))
    elif expression == "curious":
        if text.startswith("I heard ") and boundaries:
            first.update(expression="focused", accent=.34)
            beats.append((boundaries[0], "curious", .63))
        elif boundaries:
            beats.append((boundaries[0], "thoughtful", .40))
        elif text.endswith("?"):
            tail = re.search(r"\b\w+\W*\?$", text)
            if tail and tail.start() > 0:
                beats.append((tail.start(), "curious", .80))
    elif expression == "thoughtful":
        for offset in boundaries:
            line = text[offset:]
            if line.startswith(("Ask ", "You can ask", "Say ", "To choose ")):
                beats.append((offset, "warm", .58))
            elif line.startswith(("For example", "With output off", "Use ", "Check ", "This profile")):
                beats.append((offset, "focused", .56))
    elif expression == "focused" and re.match(r"(?:The )?(?:supply|scope|multimeter) (?:measures|reads) ", text, re.I):
        value = re.search(r"[-+]?\d", text)
        if value:
            beats.append((value.start(), "focused", .54))
    elif expression == "pleased" and boundaries:
        first.update(expression="focused", accent=.34)
        beats.append((boundaries[-1], "pleased", .60))

    score = [first]
    duration = max(speech_seconds(text), .01)
    for offset, mood, accent in beats[:2]:
        position = round(speech_seconds(text[:offset]) / duration, 3)
        if score[-1]["at"] < position < 1:
            score.append({"at": position, "expression": mood, "accent": accent})
    return score


def cue_direction(cues):
    """Only fixed, local delivery directions can enter the TTS instructions."""
    if not cues or len(cues) < 2:
        return ""
    if any(cue["expression"] == "awkward" for cue in cues[1:]):
        return " Stumble briefly at the self-correction, with a small embarrassed pause, then recover politely."
    start, end = cues[0]["expression"], cues[-1]["expression"]
    if end == "wry":
        if start == "focused":
            return " Keep the result precise. Let the dry aside begin only after the factual readback."
        return " Give the setup an easy warmth, then let the punchline land lightly."
    if start == "curious":
        return " Give the question a slight lift, then ease back."
    if end == "curious":
        return " Speak the value plainly, then invite clarification gently."
    if end == "warm":
        return " Give the final invitation a warmer lilt."
    if start == "focused" and end == "focused":
        return " Place a light emphasis on the measured value."
    if end == "pleased":
        return " Let the final verified result sound quietly satisfied."
    return " Give the practical detail a little emphasis."
