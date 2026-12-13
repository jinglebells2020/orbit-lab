"""Duty cycle, pulse width, phase, levels, polarity, burst, sweep and trigger on the 33500B, by voice."""
from decimal import Decimal
import unittest

from bench.desk import Desk
from bench.generator import generator_phrases
from bench.instruments import Bench, Journal
from bench.intent import parse
from bench.planner import Plan
from bench.routing import CANONICAL


class GeneratorPhraseTests(unittest.TestCase):
    def assertParses(self, text, kind, target=None, value=None, channel=None, focus=None):
        intent = parse(text, focus)
        self.assertEqual((intent.kind, intent.target), (kind, target), text)
        if value is not None:
            self.assertEqual(intent.value, value, text)
        if channel is not None:
            self.assertEqual(intent.channel, channel, text)

    def test_shape_and_level_phrases(self):
        self.assertParses("set the generator duty cycle to 25 percent", "gen_set", "duty", Decimal(25))
        self.assertParses("set duty cycle to 25%", "gen_set", "duty", Decimal(25))
        self.assertParses("set the generator pulse width to 10 microseconds", "gen_set", "pulse_width", Decimal("0.00001"))
        self.assertParses("set the generator channel 2 phase to 90 degrees", "gen_set", "phase", Decimal(90), 2)
        self.assertParses("set the generator high level to 3.3 volts", "gen_set", "high", Decimal("3.3"))
        self.assertParses("set generator polarity to inverted", "gen_set", "polarity", "INV")
        self.assertParses("set generator channel 1 waveform to pulse", "gen_wave", None, "PULS", 1)

    def test_burst_sweep_and_trigger_phrases(self):
        self.assertParses("turn on burst", "gen_set", "burst", "1")
        self.assertParses("turn the generator burst off", "gen_set", "burst", "0")
        self.assertParses("turn on burst for generator channel 2", "gen_set", "burst", "1", 2)
        self.assertParses("set burst count to 5 cycles", "gen_set", "burst_cycles", Decimal(5))
        self.assertParses("set the burst period to 10 milliseconds", "gen_set", "burst_period", Decimal("0.01"))
        self.assertParses("set sweep start to 100 hertz", "gen_set", "sweep_start", Decimal(100))
        self.assertParses("set the sweep stop to 10 kilohertz", "gen_set", "sweep_stop", Decimal(10000))
        self.assertParses("set sweep spacing to logarithmic", "gen_set", "sweep_spacing", "LOG")
        self.assertParses("set the generator trigger source to manual", "gen_set", "trigger_source", "BUS")
        self.assertParses("trigger the generator", "gen_trigger")
        self.assertParses("fire a burst", "gen_trigger")

    def test_scope_words_still_go_to_the_scope(self):
        self.assertParses("set the trigger source to external", "scope_set", "trigger_source", "EXT")
        self.assertParses("read the duty cycle on channel 1", "scope", None, "duty", 1)

    def test_every_router_phrase_parses(self):
        for line in generator_phrases().splitlines():
            self.assertIn(line, CANONICAL)
            self.assertIn(parse(line).kind, {"gen_set", "gen_trigger", "gen_wave"}, line)


class GeneratorControlTests(unittest.TestCase):
    def setUp(self):
        self.bench = Bench(Journal())
        self.desk = Desk(self.bench)
        self.generator = self.bench.resources["generator"]

    def say(self, text, plan=None):
        return self.desk.handle("owner", text, self.desk.token_for("owner"), False, plan)

    def change(self, text):
        proposal = self.say(text)
        self.assertIsNotNone(proposal.token, proposal.text)
        return proposal.text, self.say("yes").text

    def test_duty_cycle_needs_a_square_wave_and_a_yes(self):
        self.assertIn("square wave", self.say("set duty cycle to 25 percent").text)
        self.change("set generator waveform to square")
        prompt, done = self.change("set duty cycle to 25 percent")
        self.assertEqual(prompt, "Set generator channel 1 duty cycle to 25 percent with output off. Confirm this change.")
        self.assertEqual(done, "Generator channel 1 duty cycle is 25 percent.")
        self.assertEqual(self.generator.values["SOUR1:FUNC:SQU:DCYC"], "25")

    def test_levels_move_amplitude_and_offset(self):
        self.change("set the generator low level to 0 volts")
        self.assertEqual(Decimal(self.generator.values["SOUR1:VOLT:OFFS"]), Decimal("0.25"))
        prompt, done = self.change("set the generator high level to 3.3 volts")
        self.assertIn("high level to 3.3 volts", prompt)
        self.assertEqual(done, "Generator channel 1 high level is 3.3 volts.")
        self.assertEqual(Decimal(self.generator.values["SOUR1:VOLT"]), Decimal("3.3"))
        self.assertIn("above the low level", self.say("set the generator high level to -1 volt").text)

    def test_burst_while_the_output_is_on_turns_it_off_and_back_on(self):
        self.generator.values["OUTP1"] = "1"
        plan = Plan(("Generator channel 1 output off", "Set generator channel 1 burst count to 5 cycles",
                     "Turn generator channel 1 burst on", "Generator channel 1 output on"))
        proposal = self.say("give me 5 cycle bursts", plan)
        self.assertIsNotNone(proposal.token)
        self.assertIn("burst count to 5 cycles", proposal.text)
        done = self.say("yes").text
        self.assertIn("burst on", done)
        self.assertEqual((self.generator.values["SOUR1:BURS:NCYC"], self.generator.values["SOUR1:BURS:STAT"],
                          self.generator.values["OUTP1"]), ("5", "1", "1"))

    def test_sweep_can_be_enabled_and_is_checked_at_its_top_frequency(self):
        self.change("set sweep stop to 10 kilohertz")
        self.change("turn on the sweep")
        prompt, done = self.change("generator output on")
        self.assertIn("output on", done)
        self.assertEqual(self.generator.values["OUTP1"], "1")

    def test_manual_trigger_needs_the_bus_source(self):
        self.assertIn("trigger source to manual", self.say("fire a burst").text)
        self.change("set the generator trigger source to manual")
        self.assertEqual(self.generator.values["TRIG1:SOUR"], "BUS")
        reply = self.say("fire a burst")
        self.assertIsNone(reply.token)
        self.assertEqual(reply.text, "Generator channel 1 triggered. Its output is off, so nothing went out.")
        self.assertEqual(self.generator.triggers, 1)

    def test_out_of_range_values_are_refused_before_the_yes(self):
        self.assertIn("from 1 cycle", self.say("set burst count to 0 cycles").text)
        self.assertIn("degrees", self.say("set the generator phase to 400 degrees").text)


if __name__ == "__main__":
    unittest.main()
