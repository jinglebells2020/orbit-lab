"""Guided lab sessions: the plan, the session record, debugging, the diagram and the report."""
import asyncio
from copy import deepcopy
from decimal import Decimal
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from bench import labreport, troubleshoot
from bench.app import create_app
from bench.desk import Desk
from bench.diagram import wiring_svg
from bench.instruments import Bench, Journal
from bench.intent import parse
from bench.lab import Lab, LabError, ask, clean_plan, lab_phrases, offline_plan, parse_lab, reading_value, typed_value
from bench.routing import CANONICAL, step_selection

RAW = {
    "title": "RC low-pass filter",
    "objective": "Measure the cutoff frequency of an RC low-pass filter.",
    "summary": "Drive the filter with a sine and compare input and output.",
    "equipment": [{"item": "33522B generator", "role": "generator", "note": ""},
                  {"item": "Oscilloscope", "role": "scope", "note": ""},
                  {"item": "1 kΩ resistor", "role": "part", "note": "5 %"}],
    "nodes": ["Vin", "Vout", "GND"],
    "components": [{"ref": "R1", "value": "1 kΩ", "between": ["Vin", "Vout"], "note": ""},
                   {"ref": "C1", "value": "159 nF", "between": ["Vout", "GND"], "note": ""}],
    "connections": [
        {"from_device": "generator", "from_port": "Output 1", "to_device": "circuit", "to_port": "Vin", "ground": "GND",
         "cable": "BNC to clips", "note": "", "steps": []},
        {"from_device": "scope", "from_port": "channel 1", "to_device": "circuit", "to_port": "Vin", "ground": "GND",
         "cable": "1x probe", "note": "", "steps": []},
        {"from_device": "circuit", "from_port": "Vout", "to_device": "scope", "to_port": "2", "ground": "GND",
         "cable": "1x probe", "note": "", "steps": [2]},
        {"from_device": "generator", "from_port": "sync", "to_device": "scope", "to_port": "ext trig", "ground": None,
         "cable": "BNC to BNC", "note": "", "steps": []},
    ],
    "safety": ["Keep the generator below 5 Vpp."],
    "steps": [
        {"title": "Set the input", "goal": "", "do": ["Build the circuit.", "Connect the generator to Vin."],
         "bench": ["Set generator channel 1 frequency to 1000 hertz", "Set generator channel 1 amplitude to 1.0 Vpp",
                   "Generator channel 1 output on", "Flux capacitor to 88 mph"],
         "measure": [{"name": "Vin", "command": "Read scope channel 1 peak to peak", "expected": "1 Vpp",
                      "expected_value": 1.0, "unit": "V", "tolerance_pct": None}],
         "check": "A 1 kHz sine on channel 1."},
        {"title": "Measure the output", "goal": "", "do": ["Probe Vout with channel 2."], "bench": [],
         "measure": [{"name": "Frequency", "command": "Read scope channel 1 frequency", "expected": "1 kHz",
                      "expected_value": 1000, "unit": "Hz", "tolerance_pct": 5},
                     {"name": "Phase", "command": None, "expected": "-45°", "expected_value": -45, "unit": "deg",
                      "tolerance_pct": None}],
         "check": ""},
    ],
    "questions": ["What is the cutoff frequency?"],
    "report_sections": [],
    "warnings": [],
}


def plan():
    return clean_plan(deepcopy(RAW), ("supply", "generator", "scope", "dmm"))


class LabPlanTests(unittest.TestCase):
    def test_clean_plan_uses_bench_names_and_drops_bad_commands(self):
        cleaned = plan()
        cables = [(c["from_device"], c["from_port"], c["to_device"], c["to_port"]) for c in cleaned["connections"]]
        self.assertEqual(cables, [("generator", "CH1", "circuit", "Vin"), ("scope", "CH1", "circuit", "Vin"),
                                  ("scope", "CH2", "circuit", "Vout"), ("generator", "Sync", "scope", "EXT")])
        self.assertEqual(cleaned["nodes"], ["Vin", "Vout", "GND"])
        self.assertNotIn("Flux capacitor to 88 mph", cleaned["steps"][0]["bench"])
        self.assertIn("On the bench: Flux capacitor to 88 mph", cleaned["steps"][0]["do"])
        self.assertTrue(any("Flux capacitor" in w for w in cleaned["warnings"]))
        self.assertIsNone(cleaned["steps"][1]["measure"][1]["command"])

    def test_missing_instrument_is_a_warning(self):
        cleaned = clean_plan(deepcopy(RAW), ("generator",))
        self.assertIn("This lab uses the oscilloscope, but it isn't connected.", cleaned["warnings"])

    def test_no_steps_is_an_error(self):
        with self.assertRaises(LabError):
            clean_plan({**deepcopy(RAW), "steps": []})

    def test_offline_plan_reads_numbered_steps_and_commands(self):
        made = offline_plan("RC lab\n1. Build the filter. Set generator channel 1 frequency to 1000 hertz.\n"
                            "2. Read scope channel 2 peak to peak. Write it down.")
        self.assertEqual(made["title"], "RC lab")
        self.assertEqual(len(made["steps"]), 2)
        self.assertEqual(made["steps"][0]["bench"], ["Set generator channel 1 frequency to 1000 hertz."])
        self.assertEqual(made["steps"][1]["measure"][0]["command"], "Read scope channel 2 peak to peak.")

    def test_phrases_parse_and_reach_the_router(self):
        for line in lab_phrases().splitlines():
            self.assertIn(line, CANONICAL)
            self.assertEqual(parse(line).kind, "lab", line)
        self.assertEqual(parse("okay next step").value, "next")
        self.assertEqual(parse("go to step three").channel, 3)
        self.assertEqual(parse("record that as Vout").target, "Vout")
        self.assertEqual(parse("note: the resistor got warm").target, "the resistor got warm")
        self.assertEqual(parse("I can't see anything on channel 2").value, "debug")
        self.assertEqual(parse("how do I connect everything").value, "wiring")
        self.assertIsNone(parse_lab("stop the session"))
        self.assertEqual(step_selection("Next lab step", "ok what's next", {}, (), [], None), "Next lab step")
        self.assertIsNone(step_selection("Next lab step", "ok what's next", {}, (), [], None, in_plan=True))

    def test_reading_values(self):
        self.assertEqual(reading_value("The scope measures 353.55 millivolts RMS voltage on channel 1."),
                         ("353.55 millivolts RMS", Decimal("0.35355"), "V"))
        self.assertEqual(reading_value("The scope measures 1 kilohertz frequency on channel 1.")[1:], (Decimal(1000), "Hz"))
        self.assertEqual(reading_value("The gain measures minus 40 dB.")[1:], (Decimal(-40), "dB"))
        self.assertIsNone(reading_value("Generator channel 1 output is off."))
        self.assertEqual(typed_value("1.6 kHz"), (Decimal("1600.0"), "Hz"))
        self.assertEqual(typed_value("4.7kohm"), (Decimal("4700.0"), "ohm"))
        self.assertEqual(typed_value("-44 deg"), (Decimal(-44), "deg"))
        self.assertEqual(typed_value("12"), (Decimal(12), None))


class LabSessionTests(unittest.TestCase):
    def setUp(self):
        self.bench = Bench(Journal())
        self.desk = Desk(self.bench)
        self.generator = self.bench.resources["generator"]
        self.desk.lab.load(plan(), "handout")

    def say(self, text):
        return self.desk.handle("owner", text, self.desk.token_for("owner"))

    def test_a_whole_session(self):
        reply = self.say("start the lab")
        self.assertIn("Step 1 of 2: Set the input.", reply.text)
        self.assertIn("Safety first", reply.text)
        self.assertEqual(self.bench.wiring.state(), {"scope channel 1": "generator channel 1",
                                                     "scope EXT TRIG": "the generator sync output"})
        reply = self.say("set up this step")
        self.assertIsNotNone(reply.token)                                 # the generator change waits for a yes
        self.assertIn("1 kilohertz", reply.text)
        self.say("yes")
        self.assertEqual(self.generator.values["OUTP1"], "1")
        reply = self.say("take the measurements")
        self.assertIn("Vin is 1 volts peak to peak", reply.text)
        measured = self.desk.lab.session["steps"][0]["measured"]["Vin"]
        self.assertEqual((measured["error_pct"], measured["ok"]), (0.0, True))
        self.assertIn("Step 2 of 2", self.say("next step").text)
        self.assertEqual(self.bench.wiring.state()["scope channel 2"], "your circuit's output")
        self.say("read scope channel 1 frequency")                          # fills the matching slot by itself
        self.assertEqual(self.desk.lab.session["steps"][1]["measured"]["Frequency"]["display"], "1 kilohertz")
        self.desk.lab.manual(1, "Phase", "-44 deg")
        self.assertEqual(self.desk.lab.session["steps"][1]["measured"]["Phase"]["error_pct"], 2.22)   # -44 is above -45
        self.say("read scope channel 1 RMS")
        self.assertIn("Recorded RMS", self.say("record that as RMS").text)
        self.assertEqual(self.say("note the capacitor got warm").text, "Noted.")
        self.assertIn("last step", self.say("next step").text)
        self.assertIn("writing your report", self.say("finish the lab").text)
        self.assertEqual(self.desk.lab.jobs, [("report", None)])

        data = labreport.report_data(self.desk.lab, self.bench)
        html = labreport.render_html(data, None, self.bench, "No key.")
        for text in ("RC low-pass filter", "1 volts peak to peak", "-44 deg", "the capacitor got warm", "<svg", "R1"):
            self.assertIn(text, html)
        markdown = labreport.render_markdown(data, {"abstract": "We measured.", "procedure": "", "analysis": ["A."],
                                                    "error_sources": [], "answers": [{"question": "q", "answer": "About 1 kHz."}],
                                                    "conclusion": "Done."})
        self.assertIn("| Vin | 1 Vpp | 1 volts peak to peak | +0.0% |", markdown)
        self.assertIn("About 1 kHz.", markdown)

    def test_debug_finds_an_output_that_is_off_and_fixes_it(self):
        self.say("start the lab")
        self.generator.values["OUTP1"] = "0"
        reply = self.say("I can't see anything on the scope")
        self.assertIn("Generator channel 1 output is off", reply.text)
        self.assertIn("Generator channel 1 output on", self.desk.lab.debug["fixes"])
        self.assertEqual(self.desk.lab.jobs, [("debug", "I can't see anything on the scope")])
        reply = self.say("apply the fixes")
        self.assertIsNotNone(reply.token)
        self.say("yes")
        self.assertEqual(self.generator.values["OUTP1"], "1")

    def test_a_why_question_in_a_lab_is_a_bench_check(self):
        self.say("start the lab")
        self.say("why is the output so small")
        self.assertEqual(self.desk.lab.debug["question"], "why is the output so small")

    def test_probe_mismatch_is_named(self):
        self.say("start the lab")
        self.bench.seen_gain[1] = (Decimal(10), Decimal(1), Decimal("10.3"))
        findings = troubleshoot.checks(self.bench, self.desk.lab)
        self.assertTrue(any(f["fix"] == "Set channel 1 probe to 1" for f in findings))

    def test_commands_before_a_lab_are_explained(self):
        self.desk.lab.clear()
        self.assertIn("paste your instructions", self.say("next step").text)


class LabPersistenceTests(unittest.TestCase):
    def test_a_lab_survives_a_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            lab = Lab(folder)
            lab.load(plan(), "handout")
            lab.start()
            lab.note("kept")
            again = Lab(folder)
            self.assertEqual(again.plan["title"], "RC low-pass filter")
            self.assertEqual(again.session["steps"][0]["notes"][0]["text"], "kept")


class DiagramTests(unittest.TestCase):
    def test_diagram_draws_every_cable_and_part(self):
        svg = wiring_svg(plan(), step=1, models={"scope": "MSO-X 2014A"})
        self.assertTrue(svg.startswith("<svg"))
        for text in ("Vin", "Vout", "GND", "R1", "C1", "159 nF", "MSO-X 2014A", "Oscilloscope", "Waveform generator"):
            self.assertIn(text, svg)
        self.assertIn("faded cables aren't used in this step", svg)
        self.assertIn('opacity="0.22"', svg)                                # the step-2 probe is faded in step 1
        self.assertNotIn('opacity="0.22"', wiring_svg(plan(), step=2))
        self.assertIn("#ffffff", wiring_svg(plan(), theme="light"))


class FakeHttp:
    def __init__(self, answer, status=200):
        self.answer, self.status, self.sent = answer, status, None

    async def post(self, url, timeout=None, json=None):
        self.sent = json
        answer = self.answer

        class Response:
            status_code = self.status

            @staticmethod
            def json():
                return {"output": [{"type": "message", "content": [{"type": "output_text", "text": __import__("json").dumps(answer)}]}]}
        return Response()


class LabAITests(unittest.TestCase):
    def test_ask_sends_strict_json_and_reads_the_answer(self):
        http = FakeHttp({"ok": True})
        result = asyncio.run(ask(http, instructions="x", content=[{"type": "input_text", "text": "y"}], name="t",
                                 schema={"type": "object"}))
        self.assertEqual(result, {"ok": True})
        self.assertEqual(http.sent["text"]["format"]["type"], "json_schema")
        self.assertTrue(http.sent["text"]["format"]["strict"])
        self.assertFalse(http.sent["store"])

    def test_rejected_key_is_explained(self):
        with self.assertRaisesRegex(LabError, "key was rejected"):
            asyncio.run(ask(FakeHttp({}, 401), instructions="x", content=[], name="t", schema={}))
        with self.assertRaisesRegex(LabError, "no OpenAI key"):
            asyncio.run(ask(None, instructions="x", content=[], name="t", schema={}))

    def test_debug_drops_fixes_that_are_not_bench_commands(self):
        answer = {"summary": "The output is off.", "causes": [{"cause": "Output off", "why": "OUTP1 0", "check": "Look"}],
                  "fixes": ["Generator channel 1 output on", "rm -rf /"], "next_question": None}
        result = asyncio.run(troubleshoot.ai_debug(FakeHttp(answer), {}))
        self.assertEqual(result["fixes"], ["Generator channel 1 output on"])


class LabWebTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.journal = Path(self.folder.name) / "run.jsonl"

    def tearDown(self):
        self.folder.cleanup()

    def test_analyze_offline_then_drive_the_session_from_buttons(self):
        with TestClient(create_app(None, self.journal)) as client, client.websocket_connect("/ws") as ws:
            ws.receive_json()
            response = client.post("/api/lab/analyze", json={"text": "Filter\n1. Set generator channel 1 frequency to 2000 hertz.\n"
                                                                     "2. Read scope channel 1 frequency.", "offline": True})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(len(response.json()["plan"]["steps"]), 2)
            self.assertTrue((Path(self.folder.name) / "labs").is_dir())
            ws.send_json({"type": "lab.command", "text": "start the lab"})
            state = ws.receive_json()
            while state["bench"]["lab"]["step"] is None:
                state = ws.receive_json()
            self.assertEqual(state["bench"]["lab"]["step"], 1)
            response = client.post("/api/lab/action", json={"action": "manual", "step": 2, "name": "f", "value": "2 kHz"})
            self.assertEqual(response.json()["session"]["steps"][1]["extra"][0]["value"], "2000")
            self.assertEqual(client.get("/api/lab/diagram.svg?step=1").status_code, 200)
            self.assertEqual(client.post("/api/lab/action", json={"action": "clear"},
                                         headers={"origin": "https://evil.example"}).status_code, 403)

    def test_analyze_without_a_key_offers_the_offline_path(self):
        with mock.patch.dict("os.environ", {"OPENAI_API_KEY": ""}), TestClient(create_app(None, self.journal)) as client:
            response = client.post("/api/lab/analyze", json={"text": "1. Do a thing."})
            self.assertEqual(response.status_code, 502)
            self.assertTrue(response.json()["offline_possible"])
            self.assertIn("no OpenAI key", response.json()["error"])


if __name__ == "__main__":
    unittest.main()
