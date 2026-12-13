"""Phrases heard on the Mac bench on 2026-12-10, plus close variants.

Each must reach the same typed request as the documented wording. A write still
needs the exact readback and a fresh confirmation, which other tests cover.
"""
from decimal import Decimal
import unittest

from bench.desk import Desk
from bench.instruments import Bench, Journal
from bench.intent import parse
from bench.live import VOCABULARY, clean_transcript
from bench.remote import spoken_reading
from bench.routing import selection


class SpokenPhraseTests(unittest.TestCase):
    def assertIntent(self, text, kind, value=None):
        intent = parse(text)
        self.assertEqual(intent.kind, kind, text)
        if value is not None:
            self.assertEqual(intent.value, Decimal(value), text)

    def test_setpoint_phrasings(self):
        for text in ["Put 5 volts.", "I'll put five volts.", "Put the supply at 5 volts", "Give me five volts.",
                     "Make it 5 volts", "Can you put on 5 volts?", "at 5 volts.", "Let's set the supply to 5 volts",
                     "Put it at 5 volts"]:
            self.assertIntent(text, "voltage", "5")

    def test_setpoint_with_output_on(self):
        for text in ["with five volts output.", "Power it up at 5 volts.", "I'll power up at five volts.",
                     "Okay, turn on the power supply at five volts", "Output on at 5 volts",
                     "Switch the supply on at 5 volts"]:
            self.assertIntent(text, "voltage_on", "5")

    def test_on_and_off(self):
        for text in ["Turn it on.", "Switch it on", "Power it up", "Could you turn on the power supply?"]:
            self.assertIntent(text, "on")
        for text in ["Switch the supply off", "Power it down", "Power off", "Turn it off", "Output off"]:
            self.assertIntent(text, "off")

    def test_narration_is_not_a_command(self):
        for text in ["I put the probe on the 5 volt rail", "Power supply.", "This is mine."]:
            self.assertNotIn(parse(text).kind, {"voltage", "voltage_on", "on", "off"}, text)

    def test_turn_on_at_zero_volts_asks_for_a_voltage(self):
        desk = Desk(Bench(Journal()))
        reply = desk.handle("owner", "Turn it on.", None, True)
        self.assertIsNone(reply.token)
        self.assertIn("0 volts", reply.text)
        reply = desk.handle("owner", "Turn on the supply at zero volts", None, True)
        self.assertIsNotNone(reply.token)

    def test_meter_reading_is_speakable(self):
        self.assertEqual(spoken_reading(Decimal("6.83176493E-05"), "volts DC"), "68.318 microvolts DC")
        self.assertEqual(spoken_reading(Decimal("1234.5678"), "ohms"), "1.2346 kilohms")
        self.assertEqual(spoken_reading(Decimal("9.9E+37"), "ohms"), "overload")
        self.assertEqual(spoken_reading(Decimal("0"), "volts DC"), "0 volts DC")


class LooserSessionTests(unittest.TestCase):
    """Enes's 20:05 session on 2026-12-10, line by line."""

    def setUp(self):
        self.bench = Bench(Journal())
        self.desk = Desk(self.bench)

    def say(self, text):
        reply = self.desk.handle("owner", text, None, True)
        self.desk.discard("owner")
        return reply.text

    def test_session_phrases(self):
        self.assertIn("0 volts", self.say("Power supply on."))  # asks for a voltage first
        self.assertEqual(self.say("Power supply, three volts."),
                         "3 volts, with a 50 milliamp limit, output on. Confirm?")
        for text in ["Power supply, three volts.", "put the supply output to three volts.", "Now set the voltage to 3.",
                     "three volts on the supply", "Set voltage to three volts."]:
            self.assertEqual(self.say(text), "Set channel 1 to 3.00 volts. Output is off. Confirm this change.", text)
        self.assertIn("multimeter reads", self.say("Can you read the gemm?"))
        self.assertIn("multimeter reads", self.say("Read the DMM"))

    def test_unknown_speech_does_not_stick_to_the_last_instrument(self):
        self.say("Set voltage to three volts.")
        self.assertTrue(self.say("Eit.").startswith("Sorry"))
        # Cut off mid-sentence: he waits for the rest instead of guessing at an instrument.
        self.assertEqual(self.say("No, I, so, I said the..."), "")

    def test_scope_questions_and_hold_phrases(self):
        self.assertEqual(parse("What is the skull saying?").kind, "scope")
        self.assertEqual(parse("what is the scope showing on channel 2").channel, 2)
        for text in ["don't turn the supply on yet", "wait", "hold on"]:
            self.assertEqual(self.say(text), "Okay. Nothing changed.")

    def test_naming_the_instrument_completes_the_earlier_question(self):
        self.assertTrue(self.say("Can you read the thing?").startswith("Sorry"))
        self.assertIn("multimeter reads", self.say("I said the DMM."))
        self.assertEqual(self.say("the power supply."), "What would you like to do with the power supply?")

    def test_live_supply_with_a_high_limit_is_read_back_not_refused(self):
        supply = self.bench.resources["supply"]
        supply.limit, supply.output = Decimal("1.03"), True
        reply = self.desk.handle("owner", "Set voltage to three volts.", None)
        self.assertEqual(reply.text, "Set channel 1 to 3.00 volts. Output is on with a 1030 milliamp current limit. "
                                     "Confirm this change.")
        self.assertIsNotNone(reply.token)

    def test_voltage_after_a_bare_turn_on_means_turn_on_at_that_voltage(self):
        self.assertIn("0 volts", self.say("Power supply on."))
        self.assertEqual(self.say("Three volts."), "3 volts, with a 50 milliamp limit, output on. Confirm?")
        self.assertEqual(self.say("Three volts."), "Set channel 1 to 3.00 volts. Output is off. Confirm this change.")

    def test_live_changes_allowed_below_12_volts_only(self):
        self.bench.max_volts = Decimal(35)
        supply = self.bench.resources["supply"]
        supply.volts, supply.output = Decimal(5), True
        live = self.desk.handle("owner", "set the supply to 9 volts", None)
        self.assertEqual(live.text, "Set channel 1 to 9.00 volts. Output is on. Confirm this change.")
        self.desk.discard("owner")
        refused = self.desk.handle("owner", "set the supply to 12 volts", None)
        self.assertIsNone(refused.token)
        self.assertIn("turn the output off first", refused.text)
        self.say("output off")
        self.assertIsNotNone(self.desk.handle("owner", "set the supply to 15 volts", None).token)
        self.desk.discard("owner")
        self.assertIsNone(self.desk.handle("owner", "set the supply to 36 volts", None).token)


class RouterSelectionTests(unittest.TestCase):
    def pick(self, command, text, history=()):
        return selection({"command": command, "topics": []}, text, {"devices": ["supply", "dmm"]}, list(history))

    def test_fragments_and_follow_ups_are_accepted(self):
        self.assertEqual(self.pick("Turn supply output on", "Power supply on."), "Turn supply output on")
        self.assertEqual(self.pick("Read multimeter", "I said the DMM.", ["Can you read the gemm?"]), "Read multimeter")
        self.assertEqual(self.pick("Set supply voltage to 3.00 volts", "the power supply.", ["Now set the voltage to 3."]),
                         "Set supply voltage to 3.00 volts")

    def test_negations_and_invented_values_are_refused(self):
        self.assertIsNone(self.pick("Turn supply output on", "Don't turn on the supply."))
        self.assertNotEqual(self.pick("Set supply voltage to 3.00 volts", "the power supply."),
                            "Set supply voltage to 3.00 volts")

    def test_prompt_echo_is_not_a_command(self):
        self.assertEqual(clean_transcript(VOCABULARY), "")
        self.assertEqual(clean_transcript("DMM, multimeter, scope, oscilloscope, power supply"), "")
        for text in [" Output off. ", "Multimeter.", "Output on.", "Volts."]:
            self.assertEqual(clean_transcript(text), text.strip())


if __name__ == "__main__":
    unittest.main()
