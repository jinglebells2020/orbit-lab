from decimal import Decimal
from io import BytesIO
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from PIL import Image

from bench.app import create_app
from bench.captures import generator_image, scope_bitmap
from bench.desk import Desk
from bench.instruments import Bench, Journal
from bench.routing import route


class WorkflowTests(unittest.TestCase):
    def test_browser_multi_instrument_workflow_and_captures(self):
        with TemporaryDirectory() as folder:
            journal = Path(folder) / "run.jsonl"
            with TestClient(create_app(None, journal)) as client, client.websocket_connect("/ws") as ws:
                ws.receive_json()

                def command(text):
                    ws.send_json({"type": "command", "text": text})
                    return ws.receive_json()["bench"]

                def proposal(text, expected):
                    state = command(text)
                    self.assertIn(expected, state["pending"]["prompt"])
                    return command("yes")

                proposal("set supply current limit to 20 milliamps", "20 milliamps")
                state = proposal("set 5 volts and turn on output", "20 milliamp limit")
                self.assertEqual(state["limit"], "0.020")
                proposal("set generator waveform to sine", "sine")
                proposal("set generator frequency to 2 kHz", "2 kilohertz")
                proposal("set generator amplitude to 1.5 Vpp", "1.5 volts peak to peak")
                proposal("generator output on", "1.5 volts peak to peak")
                state = command("set scope timebase to 2 milliseconds per division")
                self.assertIn("2 milliseconds per division", state["transcript"][-1]["text"])
                state = command("read scope channel one frequency")
                self.assertIn("2 kilohertz frequency on channel 1", state["transcript"][-1]["text"])
                command("set multimeter to DC voltage")
                command("yes")
                state = command("read multimeter")
                self.assertIn("5 volts DC", state["transcript"][-1]["text"])
                state = command("take a screenshot of the scope")
                capture = client.get(f"/api/captures/{state['captures'][0]['name']}")
                self.assertEqual(capture.headers["content-type"], "image/png")
                self.assertEqual(Image.open(BytesIO(capture.content)).size, (800, 480))
                state = command("take a generator screenshot")
                capture = client.get(f"/api/captures/{state['captures'][0]['name']}")
                self.assertEqual(capture.headers["content-type"], "image/png")
                self.assertEqual(Image.open(BytesIO(capture.content)).size, (640, 360))
                state = command("save bench snapshot")
                captured = client.get(f"/api/captures/{state['captures'][0]['name']}").json()
                self.assertEqual({"scope", "generator", "status", "current", "measured_voltage", "dmm"},
                                 set(captured["measurements"]))
                self.assertEqual(client.get("/api/captures/missing.bmp").status_code, 404)
                self.assertIn("resistance", command("tell me a joke")["transcript"][-1]["text"])

    def test_current_limit_is_not_increased_on_power_on(self):
        bench = Bench(Journal())
        desk = Desk(bench)
        bench.resources["supply"].limit = Decimal("0.009")
        state = desk.handle("owner", "set 5 volts and turn on output", None)
        self.assertIn("9 milliamp limit", state.text)
        desk.handle("owner", "yes", desk.token_for("owner"))
        self.assertEqual(bench.stage, (Decimal(5), Decimal("0.009"), True))
        self.assertIn("2.250 volts", bench.read("measured_voltage"))

    def test_generator_enable_checks_modulation_and_changed_setpoints(self):
        bench = Bench(Journal())
        desk = Desk(bench)
        generator = bench.resources["generator"]
        command = lambda text: desk.handle("owner", text, desk.token_for("owner"))

        command("generator output on")
        generator.values["SOUR1:VOLT:OFFS"] = "1"
        self.assertIn("settings changed", command("yes").text)
        self.assertEqual(generator.query("OUTP1?"), "0")
        original = generator.query
        generator.query = lambda query: "1" if query == "SOUR1:PWM:STAT?" else original(query)
        self.assertIn("modulation", command("generator output on").text)
        self.assertEqual(generator.query("OUTP1?"), "0")

    def test_unidentified_dmm_stays_read_only(self):
        bench = Bench(Journal())
        desk = Desk(bench)
        bench.profiles["dmm"] = {"unit": "V", "programming": False}
        proposed = desk.handle("owner", "set multimeter to DC current", None)
        self.assertIsNone(proposed.token)
        self.assertIn("verified DMM", proposed.text)
        self.assertIn("reads", desk.handle("owner", "read multimeter", None).text)
        self.assertFalse(any(row["text"].startswith("CONF") for row in bench.journal.rows))

    def test_scope_native_bitmap_reads_eoi_transport_and_restores_menu_settings(self):
        payload = bytearray(64)
        payload[:2] = b"BM"
        struct.pack_into("<I", payload, 2, len(payload))
        queue = BytesIO(payload)
        instrument = SimpleNamespace(timeout=3500, read_termination="\n", read_bytes=queue.read)
        bench = Bench(Journal())
        bench.hardware = True
        bench.profiles["scope"] = {"channel": 1, "channels": 2, "dialect": "tek", "resource": "GPIB0::7::INSTR"}
        bench.resources["scope"] = instrument
        sent = []
        bench.write = lambda device, text, **kwargs: sent.append(text)
        bench.query = lambda device, text: ":HARDCOPY:PORT CENTRONICS" if text.endswith("PORT?") else "TIFF"
        self.assertEqual(scope_bitmap(bench), bytes(payload))
        self.assertEqual(sent, ["HARDCOPY:PORT GPIB", "HARDCOPY:FORMAT BMP", "HARDCOPY START",
                                "HARDCOPY:PORT CENTRONICS", "HARDCOPY:FORMAT TIFF"])
        self.assertEqual(instrument.read_termination, "\n")
        self.assertEqual(instrument.timeout, 3500)

    def test_generator_native_screenshot_uses_documented_binary_block_query(self):
        bench = Bench(Journal())
        payload = bench.resources["generator"].screenshot()
        queries = []

        def query_binary(command, **kwargs):
            queries.append((command, kwargs))
            self.assertIsNone(instrument.read_termination)
            return payload

        instrument = SimpleNamespace(timeout=1800, read_termination="\n", query_binary_values=query_binary)
        bench.hardware = True
        bench.resources["generator"] = instrument
        bench.query = lambda device, command: "PNG" if command == "HCOP:SDUM:DATA:FORM?" else None
        self.assertEqual(generator_image(bench), ("png", payload))
        self.assertEqual(queries, [("HCOP:SDUM:DATA?", {"datatype": "B", "container": bytes, "expect_termination": False})])
        self.assertEqual(instrument.read_termination, "\n")
        self.assertEqual(instrument.timeout, 1800)


class LanguageRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_handles_natural_requests_but_cannot_generate_confirmation(self):
        def response(command):
            return SimpleNamespace(
                raise_for_status=lambda: None,
                json=lambda: {"output": [{"type": "message", "content": [{"type": "output_text",
                                                                         "text": json.dumps({"command": command})}]}]},
            )

        http = SimpleNamespace(post=AsyncMock(side_effect=[response("yes"),
                                                          response("Set generator offset to -0.5 volts")]))
        with patch.dict("os.environ", {"OPENAI_BENCH_ROUTER_MODEL": "gpt-5-mini"}):
            self.assertIsNone(await route(http, "Suppose I agreed earlier"))
            mapped = await route(http, "Give the function generator a half-volt negative bias.")
        bench = Bench(Journal())
        desk = Desk(bench)
        proposal = desk.handle("owner", "Give the function generator a half-volt negative bias.", None, True, mapped)
        self.assertIn("-500 millivolts", proposal.text)
        self.assertIsNone(desk.token_for("owner"))
        self.assertEqual(bench.resources["generator"].query("SOUR1:VOLT:OFFS?"), "0")
