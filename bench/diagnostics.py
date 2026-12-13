"""Local, exportable event trace for one bridge run."""
from contextlib import suppress
from datetime import datetime, timezone
from io import BytesIO
import json
from pathlib import Path
import re
from threading import Lock
from zipfile import ZIP_DEFLATED, ZipFile


KEY = re.compile(r"\bsk-[\w-]{12,}\b")


class Diagnostics:
    def __init__(self, journal_path):
        self.commands = Path(journal_path)
        self.events = self.commands.with_suffix(".voice.jsonl")
        self._guard = Lock()

    def record(self, event, **data):
        scrubbed = {key: KEY.sub("[redacted]", value) if isinstance(value, str) else value for key, value in data.items()}
        entry = {"at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "event": event, **scrubbed}
        with self._guard, suppress(OSError):
            with self.events.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def archive(self, hardware, model, command_snapshot):
        out = BytesIO()
        with ZipFile(out, "w", ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", json.dumps({
                "exported_at": datetime.now(timezone.utc).isoformat(),
                "mode": "hardware" if hardware else "simulation",
                "live_model": model,
                "scope": "Current bridge run",
                "microphone_audio_included": False,
            }, indent=2))
            archive.writestr("commands.jsonl", command_snapshot())
            with self._guard:
                archive.writestr("voice-events.jsonl", self.events.read_bytes() if self.events.exists() else b"")
        return out.getvalue()
