"""The Mac browser console works without a key: typed commands, on-screen approval, output off."""
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from fastapi.testclient import TestClient

from bench.app import create_app


class MacConsoleTests(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.client = TestClient(create_app(None, Path(self.folder.name) / "run.jsonl")).__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.folder.cleanup()

    def test_page_has_typed_and_touch_controls_and_is_always_revalidated(self):
        page = self.client.get("/")
        for control in ('id="composer"', 'id="confirm-change"', 'id="cancel-change"', 'id="off"'):
            self.assertIn(control, page.text)
        for path in ("/", "/console.js", "/style.css"):
            self.assertEqual(self.client.get(path).headers["cache-control"], "no-cache", path)

    def test_on_screen_confirm_cancel_and_output_off(self):
        with self.client.websocket_connect("/ws") as ws:
            ws.receive_json()

            def send(message):
                ws.send_json(message)
                return ws.receive_json()["bench"]

            state = send({"type": "command", "text": "set the supply to 3.3 volts"})
            pending = state["pending"]
            self.assertEqual(pending["prompt"], "Set channel 1 to 3.30 volts. Output is off. Confirm this change.")
            self.assertTrue(pending["armed"])
            state = send({"type": "confirmation.respond", "token": pending["token"], "approved": False})
            self.assertIsNone(state["pending"])
            self.assertEqual(Decimal(state["volts"]), 0)

            token = send({"type": "command", "text": "set the supply to 3.3 volts"})["pending"]["token"]
            state = send({"type": "confirmation.respond", "token": token, "approved": True})
            self.assertEqual(Decimal(state["volts"]), Decimal("3.3"))
            self.assertFalse(state["output"])

            # A stale token is refused with a notice, not applied.
            ws.send_json({"type": "confirmation.respond", "token": token, "approved": True})
            replies = [ws.receive_json(), ws.receive_json()]
            self.assertEqual([reply["type"] for reply in replies], ["state", "notice"])
            self.assertEqual(Decimal(replies[0]["bench"]["volts"]), Decimal("3.3"))

            state = send({"type": "command", "text": "turn on the supply at 2 volts"})
            state = send({"type": "confirmation.respond", "token": state["pending"]["token"], "approved": True})
            self.assertTrue(state["output"])
            self.assertFalse(send({"type": "output.off"})["output"])

    def test_other_screens_cannot_approve(self):
        with self.client.websocket_connect("/ws") as first, self.client.websocket_connect("/ws") as second:
            first.receive_json()
            second.receive_json()
            first.send_json({"type": "command", "text": "set the supply to 4 volts"})
            self.assertTrue(first.receive_json()["bench"]["pending"]["token"])
            self.assertIsNone(second.receive_json()["bench"]["pending"]["token"])


if __name__ == "__main__":
    unittest.main()
