"""The voice the bench speaks in: British and charismatic by default.

Every spoken line goes through the speech model with STYLE in its instructions, so any voice below is
steered to the same accent and manner. "Try another voice" steps through CHOICES out loud, and the one
picked last is remembered in logs/voice.json. OPENAI_READBACK_VOICE, if set, wins over everything.
"""
import json
import os
from pathlib import Path

CHOICES = ("ballad", "fable", "onyx", "ash", "echo", "cedar")
DEFAULT = "ballad"
STYLE = ("Speak with a refined British accent, Received Pronunciation. You are a charismatic, impeccably polite male "
         "lab assistant who lives inside an oscilloscope: a warm, velvety baritone, effortlessly confident and charming, "
         "with a twinkle of amusement and a smile you can hear. Crisp consonants. Dry wit with theatrical timing: a "
         "small knowing pause before a punchline, then let it land. Never loud, never rushed, never robotic.")


class Voice:
    def __init__(self):
        self.name, self.path = DEFAULT, None

    def load(self, path=None, configured=None):
        """At startup: the voice picked out loud last time, else the one in bench.usb.toml, else DEFAULT."""
        self.path = Path(path) if path else None
        saved = None
        try:
            if self.path and self.path.exists():
                saved = json.loads(self.path.read_text(encoding="utf-8")).get("voice")
        except (OSError, ValueError, AttributeError):
            saved = None
        for name in (saved, configured, DEFAULT):
            if isinstance(name, str) and name.strip():
                self.name = name.strip().lower()
                break

    def current(self):
        return os.environ.get("OPENAI_READBACK_VOICE") or self.name

    def next(self):
        """The next voice in CHOICES, remembered for the next start."""
        index = CHOICES.index(self.name) if self.name in CHOICES else -1
        self.name = CHOICES[(index + 1) % len(CHOICES)]
        if self.path:
            try:
                self.path.write_text(json.dumps({"voice": self.name}), encoding="utf-8")
            except OSError:
                pass
        return self.name

    def style(self):
        return os.environ.get("OPENAI_READBACK_STYLE") or STYLE


voice = Voice()
