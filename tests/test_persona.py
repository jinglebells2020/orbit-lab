"""The dry lab assistant: the demo script's lines, the orb stepping back to show the probes, and the voice."""
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from bench.desk import Desk
from bench.instruments import Bench, Journal
from bench.intent import parse
from bench.live import Live
from bench.routing import selection
from bench.voice import CHOICES, DEFAULT, voice


class ScriptTests(unittest.TestCase):
    def setUp(self):
        self.bench = Bench(Journal())
        self.bench.persona_name = "Enes"
        self.bench.profiles["generator"]["channels"] = 2
        self.desk = Desk(self.bench)
        self.scope = self.bench.resources["scope"]
        self.generator = self.bench.resources["generator"]

    def tearDown(self):
        self.bench.orb_live_stop()

    def say(self, text, voice=False):
        return self.desk.handle("owner", text, self.desk.token_for("owner"), voice)

    def test_the_whole_script(self):
        self.say("show your orb on the scope")
        self.say("yes")
        self.assertTrue(self.bench.summary()["scope_orb"])

        reply = self.say("You there?")
        self.assertEqual(reply.text, "Of course, Mr. Sta— ahem. Enes.")
        self.assertEqual([cue["expression"] for cue in reply.expression_cues], ["warm", "awkward"])
        reply = self.say("We've talked about this.")
        self.assertEqual((reply.text, reply.expression), ("", "awkward"))      # a look, not a line
        self.assertEqual(self.say("And put him in charge of my entire laboratory.").text,
                         "A considerable change of scenery, sir.")

        reply = self.say("Okay, let's see how smart you actually are. "
                         "Turn on the power supply at three point three, sorry, three volts.")
        self.assertEqual(reply.text, "3 volts, with a 50 milliamp limit, output on. Confirm?")
        self.say("Yes.")
        self.assertEqual(self.bench.stage, (Decimal("3.00"), Decimal("0.050"), True))

        self.assertEqual(self.say("Now, every time I press this button, the counter should increment by one.").text,
                         "That's the theory, sir.")
        self.assertEqual(self.say("What?").text, "Impressive, sir. Several counts in a single press.")
        self.assertEqual(self.say("It says seven.").text, "Impressive, sir. Seven counts in a single press.")
        self.assertTrue(self.say("Bro, I pressed it once.").text.startswith("Well, if you'd allow me to explain."))

        reply = self.say("Wait. Show me. Zoom in on that.")
        self.assertEqual(reply.text, "Mechanical contact bounce, sir.")
        self.assertTrue(self.bench.orb_revealed)
        self.assertEqual(self.scope.values[":TIM:MODE"], "MAIN")
        self.assertEqual((self.scope.values[":CHAN1:DISP"], self.scope.values[":CHAN3:DISP"]), ("0", "1"))
        self.assertEqual(self.scope.values[":TRIG:SWE"], "NORM")
        self.assertEqual(Decimal(self.scope.values[":TRIG:EDGE:LEV"]), Decimal("1.5"))   # half the 3 V supply
        self.assertTrue(self.bench.summary()["scope_orb"])                                  # still loaded, just hidden

        reply = self.say("Bro, who's gonna notice a few hundred microseconds?")
        self.assertEqual(reply.text, "You bought me specifically to notice.")
        self.assertFalse(self.bench.orb_revealed)
        self.assertEqual(self.scope.values[":TIM:MODE"], "XY")

        self.assertEqual(self.say("Okay, how do we fix it?").text, "Try the debounced input.")
        self.assertEqual(self.say("There we go!").text, "Indeed, sir.")
        self.assertEqual(self.say("You could at least pretend to be impressed.").text,
                         "My apologies, sir. I'm still adjusting to the change in management.")
        reply = self.say("Bro, Tony Stark had a billion-dollar laboratory.")
        self.assertEqual((reply.text, reply.expression), ("He had a cave, sir.", "deadpan"))

        self.assertEqual(self.say("You there?").text, "Always, sir.")     # the slip only happens once

    def test_show_me_and_bring_it_back_by_name(self):
        self.say("show your orb on the scope")
        self.say("yes")
        self.assertEqual(self.say("show me").text, "Here is scope channel 3 and 4.")
        reply = self.say("show your orb on the scope")       # loaded and only stepped back: no yes needed
        self.assertIsNone(reply.token)
        self.assertEqual(reply.text, "My orb is back.")
        self.assertEqual(self.say("show me").text, "Here is scope channel 3 and 4.")
        self.assertEqual(self.say("bring the orb back").text, "My orb is back.")

    def test_the_orb_does_not_step_aside_for_its_own_reveal(self):
        self.say("show your orb on the scope")
        self.say("yes")
        self.say("show me")
        self.assertFalse(self.bench.orb_aside)
        self.assertIsNotNone(self.bench.orb_motion)

    def test_a_screenshot_does_not_make_the_orb_step_aside(self):
        self.say("show your orb on the scope")
        self.say("yes")
        self.bench.write("scope", ":HARD:INKS 0")
        self.bench.query("generator", "SYST:ERR?")
        self.assertIsNotNone(self.bench.orb_motion)
        self.bench.write("scope", ":TIM:MODE MAIN")          # real scope work still does
        self.assertIsNone(self.bench.orb_motion)

    def test_a_scripted_line_keeps_a_waiting_change(self):
        self.bench.persona_name = None
        self.desk = Desk(self.bench)
        reply = self.say("set the supply to 3 volts", voice=True)
        token = reply.token
        self.desk.arm("owner", token)
        self.assertEqual(self.say("You there?", voice=True).text, "Of course, Mr. Sta— ahem. Sir.")
        self.assertEqual(self.desk.token_for("owner"), token)


class ParseTests(unittest.TestCase):
    def test_a_spoken_correction_replaces_the_number(self):
        for text in ("Turn on the power supply at three point three, sorry, three volts.",
                     "Turn on the power supply at 3.3, sorry, 3 volts.",
                     "Turn on the power supply at three point three—sorry, three volts."):
            intent = parse(text)
            self.assertEqual((intent.kind, intent.value), ("voltage_on", Decimal(3)), text)

    def test_talk_before_a_command_is_dropped_but_a_command_never_is(self):
        self.assertEqual(parse("Okay, let's see how smart you are. Set the supply to 5 volts.").kind, "voltage")
        self.assertEqual(parse("Set the supply to 5 volts. Set the generator to 1 kilohertz.").kind, "help")

    def test_show_me_phrases(self):
        for text in ("Wait. Show me. Zoom in on that.", "show me", "zoom in", "show me the signal"):
            self.assertEqual(parse(text).kind, "scope_reveal", text)
        self.assertEqual(parse("bring the orb back").kind, "scope_orb_return")


class SmallTalkTests(unittest.TestCase):
    def test_the_router_may_add_one_short_line_that_claims_nothing(self):
        line = "A bold plan, sir. I shall try to contain my excitement."
        self.assertEqual(selection({"commands": [], "topics": [], "reply": line}, "let's build a robot", {}).text, line)
        for bad in ("I have set the supply to 5 volts.", "It reads 3 volts, sir.", "", "word " * 30):
            self.assertIsNone(selection({"commands": [], "topics": [], "reply": bad}, "x", {}), bad)

    def test_the_voice_is_british_and_charismatic(self):
        request = Live.speech_request("He had a cave, sir.", "deadpan")
        self.assertEqual(request["voice"], "ballad")
        self.assertIn("British accent", request["instructions"])
        self.assertIn("charismatic", request["instructions"])
        self.assertIn("deadpan", request["instructions"])


class VoiceTests(unittest.TestCase):
    def setUp(self):
        voice.name, voice.path = DEFAULT, None

    tearDown = setUp

    def test_try_another_voice_speaks_in_the_next_one_and_remembers_it(self):
        with tempfile.TemporaryDirectory() as folder:
            saved = Path(folder) / "voice.json"
            voice.load(saved, "ballad")
            desk = Desk(Bench(Journal()))
            voice.load(saved, "ballad")
            reply = desk.handle("owner", "Try another voice.", None)
            self.assertEqual(reply.text, "How's this, sir? This one is called Fable.")
            self.assertEqual(Live.speech_request(reply.text)["voice"], "fable")
            voice.load(saved, "ballad")                      # the next start keeps the one picked last
            self.assertEqual(voice.current(), "fable")
            for _ in range(len(CHOICES) - 1):
                desk.handle("owner", "next voice", None)
            self.assertEqual(voice.current(), "ballad")       # round the list and back


if __name__ == "__main__":
    unittest.main()
