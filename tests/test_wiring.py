"""Wiring notes: what the person says is cabled to each scope input."""
from pathlib import Path
import tempfile
import unittest

from bench.desk import Desk
from bench.instruments import Bench, Journal
from bench.intent import parse
from bench.planner import bench_state
from bench.routing import CANONICAL, step_selection
from bench.wiring import Wiring, wiring_phrases


class WiringPhraseTests(unittest.TestCase):
    def test_statements(self):
        for text, place, source in (
            ("the supply is on channel 2", "CHAN2", "supply"),
            ("I connected the sync to the external trigger", "EXT", "generator sync"),
            ("sync is wired to ext trig", "EXT", "generator sync"),
            ("the generator goes to channel 1", "CHAN1", "generator 1"),
            ("I hooked the generator up to channel 2 of the scope", "CHAN2", "generator 1"),
            ("channel 2 is my filter output", "CHAN2", "circuit output"),
            ("the filter input is on channel 1", "CHAN1", "circuit input"),
        ):
            self.assertEqual(parse(text), parse(text).__class__("wiring_set", place, None, source), text)

    def test_questions_and_resets(self):
        self.assertEqual(parse("how is the bench wired").kind, "wiring")
        self.assertEqual(parse("forget the wiring").kind, "wiring_forget")
        self.assertEqual(parse("I unplugged the supply").target, "supply")
        self.assertEqual(parse("channel 3 is empty").value, "CHAN3")

    def test_commands_are_not_wiring(self):
        for text in ("turn the supply on", "turn on channel 2", "set channel 2 scale to 1 volt", "generator sync on"):
            self.assertNotIn(parse(text).kind, {"wiring", "wiring_set", "wiring_forget"}, text)

    def test_router_phrases_parse_and_need_cable_words(self):
        for line in wiring_phrases().splitlines():
            self.assertIn(line, CANONICAL)
            self.assertTrue(parse(line).kind.startswith("wiring"), line)
        command = "Supply is wired to scope channel 2"
        self.assertEqual(step_selection(command, "the supply's hooked to two on the scope", {}, (), [], None), command)
        self.assertIsNone(step_selection(command, "supply two", {}, (), [], None))


class WiringMemoryTests(unittest.TestCase):
    def test_one_source_per_input_and_saved_across_restarts(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "wiring.json"
            wiring = Wiring(path)
            self.assertIn("goes to scope channel 1", wiring.connect("generator 1", "CHAN1"))
            wiring.connect("supply", "CHAN2")
            text = wiring.connect("circuit output", "CHAN2")
            self.assertIn("forgot the supply output", text)
            wiring.connect("generator 1", "CHAN3")            # moving a cable frees the old input
            again = Wiring(path)
            self.assertEqual(again.inputs, {"CHAN2": "circuit output", "CHAN3": "generator 1"})
            self.assertEqual(again.generator_channel_on_scope(), 3)
            self.assertIn("usually wired to EXT TRIG", again.connect("generator sync", "CHAN4"))

    def test_desk_answers_and_bench_state_shows_it(self):
        desk = Desk(Bench(Journal()))
        say = lambda text: desk.handle("owner", text, desk.token_for("owner"))
        self.assertIn("don't know the wiring", say("what's wired where").text)
        reply = say("the sync goes to ext trig")
        self.assertIsNone(reply.token)
        self.assertIn("scope EXT TRIG", reply.text)
        say("channel 2 is my filter output")
        self.assertEqual(bench_state(desk.bench)["wiring"],
                         {"scope EXT TRIG": "the generator sync output", "scope channel 2": "your circuit's output"})
        self.assertIn("forgot the wiring", say("forget the wiring").text)


if __name__ == "__main__":
    unittest.main()
