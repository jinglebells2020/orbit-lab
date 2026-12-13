"""The LED ring scene: the scope's WaveGen by voice, "Six, sir", and the reveal that slows the ring to 1 hertz."""
from decimal import Decimal
import unittest

from bench.desk import Desk
from bench.instruments import Bench, Journal
from bench.intent import Intent, parse
from bench.scpi import BenchError
from bench.wavegen import LED_RING, NO_WAVEGEN, nice_timebase


class Scene(unittest.TestCase):
    def setUp(self):
        self.bench = Bench(Journal())
        self.bench.persona_name = "Enes"
        self.bench.profiles["generator"]["channels"] = 2
        self.desk = Desk(self.bench)
        self.scope = self.bench.resources["scope"]

    def tearDown(self):
        self.bench.orb_live_stop()

    def say(self, text):
        return self.desk.handle("owner", text, self.desk.token_for("owner"))

    def setup_scene(self):
        self.assertTrue(self.say("Light the LED ring").token)
        self.say("yes")
        self.say("show your orb on the scope")
        self.say("yes")


class ScriptTests(Scene):
    def test_the_whole_script(self):
        self.setup_scene()
        self.assertEqual(self.say("You there?").text, "Of course, Mr. Sta— ahem. Enes.")
        silent = ["We've talked about this.",
                  "So I teamed up with OpenAI and used their new GPT-Live-1.1 API to build myself a lab partner.",
                  "And gave him control over my entire laboratory."]
        for line in silent:
            self.assertEqual(self.say(line).text, "", line)
        self.assertEqual(self.say("At least this one actually shows up to lab sessions.").text,
                         "And occasionally does all the work.")
        self.assertEqual(self.say("Fair enough.").text, "")
        self.assertEqual(self.say("Okay, let's see how smart you actually are.").text, "")

        self.assertEqual(self.say("How many of these LEDs are currently on?").text, "Six, sir.")
        self.assertEqual(self.say("Six?").text, "Correct.")
        self.assertEqual(self.bench.stage[0], Decimal(0))                       # not 6 volts on the supply
        self.assertEqual(self.say("Bro, I can literally see twelve.").text,
                         "There are twelve LEDs. Only six are illuminated at any given moment.")
        self.assertEqual(self.say("Are you seriously questioning my ability to count?").text,
                         "Your ability to perceive individual milliseconds, actually.")
        self.assertTrue(self.say("Okay, explain.").text.startswith("Well, the current flowing through the circuit"))

        reply = self.say("Wait, don't tell me. Show me.")
        self.assertEqual(reply.text, "The current reverses direction every 500 microseconds.")
        self.assertTrue(self.bench.orb_revealed)
        v = self.scope.values
        self.assertEqual((v[":TIM:MODE"], Decimal(v[":TIM:SCAL"]), v[":TRIG:EDGE:SOUR"]), ("MAIN", Decimal("0.0002"), "WGEN"))
        self.assertEqual((v[":CHAN1:DISP"], v[":CHAN3:DISP"], v[":CHAN4:DISP"]), ("0", "1", "1"))

        reply = self.say("Okay, slow it down to ten hertz… sorry, one hertz.")
        self.assertEqual(reply.text, "1 hertz. Confirm?")
        self.assertIsNotNone(reply.token)
        self.assertEqual(self.say("Yes.").text, "1 hertz, sir.")
        self.assertEqual(Decimal(v[":WGEN:FREQ"]), 1)
        self.assertEqual((v[":TIM:MODE"], Decimal(v[":TIM:SCAL"])), ("ROLL", Decimal("0.5")))   # the halves take turns on screen

        self.assertEqual(self.say("Oh.").text, "")
        self.assertFalse(self.bench.orb_revealed)
        self.assertEqual(v[":TIM:MODE"], "XY")                                   # the orb is back
        self.assertEqual(self.say("Pretty impressive though. Kinda looks like an arc reactor.").text, "It's twelve LEDs, sir.")
        self.assertEqual(self.say("Oh, so NOW it's twelve?").text, "")
        self.assertEqual(self.say("You could at least pretend to be impressed.").text,
                         "My apologies, sir. I'm still adjusting to the change in management.")
        self.assertEqual(self.say("Bro, Tony Stark had a billion-dollar laboratory.").text, "He had a cave, sir.")
        self.assertTrue(self.bench.summary()["scope_orb"])

    def test_a_silence_leaves_no_line_in_the_transcript(self):
        before = len(self.desk.transcript)
        reply = self.say("We've talked about this.")
        self.assertEqual(reply.text, "")
        self.assertEqual([row["role"] for row in list(self.desk.transcript)[before:]], ["user"])
        self.assertEqual(self.desk.expression, "awkward")

    def test_six_outside_the_scene_is_still_a_number(self):
        self.assertNotEqual(self.say("Six?").text, "Correct.")

    def test_a_named_count_sets_the_ring(self):
        self.assertEqual(self.say("Are all ten LEDs on?").text, "Five, sir.")
        self.assertEqual(self.say("Kinda looks like an arc reactor.").text, "It's ten LEDs, sir.")

    def test_the_explanation_follows_the_wavegen(self):
        self.setup_scene()
        self.say("set the wavegen to 2 kilohertz")
        self.say("yes")
        self.say("How many of these LEDs are on?")
        self.assertIn("2000 times a second", self.say("explain").text)
        self.assertEqual(self.say("show me").text, "The current reverses direction every 250 microseconds.")
        self.assertEqual(Decimal(self.scope.values[":TIM:SCAL"]), Decimal("0.0001"))

    def test_show_me_without_the_orb_still_shows_the_ring(self):
        self.say("Light the LED ring")
        self.say("yes")
        self.say("How many of these LEDs are on?")
        self.assertEqual(self.say("show me").text, "The current reverses direction every 500 microseconds.")
        self.assertFalse(self.bench.orb_revealed)
        self.assertEqual(self.scope.values[":TRIG:EDGE:SOUR"], "WGEN")

    def test_the_button_scene_still_finds_its_bounce(self):
        self.say("show your orb on the scope")
        self.say("yes")
        self.say("Now, every time I press this button, the counter should increment by one.")
        self.assertEqual(self.say("Wait. Show me. Zoom in on that.").text, "Mechanical contact bounce, sir.")
        self.assertNotEqual(self.scope.values[":TRIG:EDGE:SOUR"], "WGEN")      # wavegen off: trigger on the probe


class WaveGenTests(Scene):
    def test_led_ring_readback_and_settings(self):
        reply = self.say("Light the LED ring")
        self.assertEqual(reply.text, "LED ring drive: a 1 kilohertz square wave, 5 volts peak to peak, 0 volt offset, "
                                     "50 percent duty, high impedance, output on. Confirm?")
        self.assertEqual(self.scope.values[":WGEN:OUTP"], "0")                   # nothing changes before the yes
        self.say("yes")
        v = self.scope.values
        self.assertEqual((v[":WGEN:FUNC"], Decimal(v[":WGEN:FREQ"]), Decimal(v[":WGEN:VOLT"]), v[":WGEN:OUTP"],
                          v[":WGEN:OUTP:LOAD"]), ("SQU", 1000, 5, "1", "ONEM"))

    def test_plain_wording_without_the_persona(self):
        desk = Desk(self.bench)
        desk.dry = False
        reply = desk.handle("owner", "set the wavegen to 1 hertz", None)
        self.assertEqual(reply.text, "Set the wavegen to 1 hertz. Its output stays off. Confirm this change.")

    def test_output_off_is_instant_and_on_asks(self):
        self.say("Light the LED ring")
        self.say("yes")
        reply = self.say("turn off the wavegen")
        self.assertIsNone(reply.token)
        self.assertEqual(self.scope.values[":WGEN:OUTP"], "0")
        reply = self.say("turn on the wavegen")
        self.assertTrue(reply.text.startswith("Wavegen on: a 1 kilohertz square wave"))
        self.assertIsNotNone(reply.token)

    def test_nothing_to_change_needs_no_yes(self):
        self.say("Light the LED ring")
        self.say("yes")
        reply = self.say("set the wavegen to 1 kilohertz")
        self.assertIsNone(reply.token)
        self.assertEqual(reply.text, "Already at 1 kilohertz, sir.")
        reply = self.say("set the wavegen to a square wave at 1 kilohertz")
        self.assertIsNone(reply.token)
        self.assertTrue(reply.text.startswith("The wavegen is a 1 kilohertz square wave"))

    def test_limits_are_caught_in_the_readback(self):
        self.assertEqual(self.say("set the wavegen amplitude to 12 volts").text,
                         "Use a wavegen amplitude from 20 millivolts to 10 volts peak to peak.")
        self.say("set the wavegen amplitude to 8 volts")
        self.say("yes")
        self.assertIn("swing only 5 volts", self.say("set the wavegen offset to 2 volts").text)
        self.assertIn("20 to 80 percent", self.say("set the wavegen to a square wave with 90 percent duty cycle").text)

    def test_a_scope_without_the_license(self):
        self.scope.wavegen = False
        self.assertEqual(self.say("Light the LED ring").text, NO_WAVEGEN)

    def test_wavegen_changes_leave_the_orb_running(self):
        self.say("show your orb on the scope")
        self.say("yes")
        self.say("Light the LED ring")
        self.say("yes")
        self.assertIsNotNone(self.bench.orb_motion)
        self.assertEqual(self.scope.values[":TIM:MODE"], "XY")                   # no probe view: the scope is left alone

    def test_a_fast_drive_after_a_slow_one_triggers_again(self):
        self.setup_scene()
        self.say("show me")
        self.say("slow it down to 1 hertz")
        self.say("yes")
        self.assertEqual(self.scope.values[":TIM:MODE"], "ROLL")
        self.say("speed it back up to 1 kilohertz")
        self.say("yes")
        v = self.scope.values
        self.assertEqual((v[":TIM:MODE"], Decimal(v[":TIM:SCAL"]), v[":TRIG:EDGE:SOUR"]), ("MAIN", Decimal("0.0002"), "WGEN"))

    def test_bigger_swing_moves_the_offset_first(self):
        self.say("set the wavegen to 8 volts with 0 volt offset")
        self.say("yes")
        self.bench.journal.rows.clear()
        self.bench.wavegen_apply(Intent("wavegen", (("amplitude", Decimal(2)), ("offset", Decimal(3)))))
        sent = [row["text"] for row in self.bench.journal.rows if row["direction"] == "TX" and "WGEN:VOLT" in row["text"]]
        self.assertEqual(sent[:2], [":WGEN:VOLT 2", ":WGEN:VOLT:OFFS 3"])        # 8 V at 3 V offset would clip: shrink first
        self.bench.journal.rows.clear()
        self.bench.wavegen_apply(Intent("wavegen", (("amplitude", Decimal(4)), ("offset", Decimal(0)))))
        sent = [row["text"] for row in self.bench.journal.rows if row["direction"] == "TX" and "WGEN:VOLT" in row["text"]]
        self.assertEqual(sent[:2], [":WGEN:VOLT:OFFS 0", ":WGEN:VOLT 4"])        # growing: move the offset first


class ParseTests(unittest.TestCase):
    def test_phrases(self):
        cases = {
            "Light the LED ring": LED_RING,
            "turn on the leds": LED_RING,
            "Okay, slow it down to ten hertz… sorry, one hertz.": (("frequency", Decimal(1)),),
            "Okay, slow it down to 10 Hz. Sorry, 1 Hz.": (("frequency", Decimal(1)),),
            "set the wavegen to a 5 volt 1 kilohertz square wave": (("function", "SQU"), ("frequency", Decimal(1000)),
                                                                   ("amplitude", Decimal(5))),
            "set the scope's generator to 1 kilohertz": (("frequency", Decimal(1000)),),
            "set the wavegen duty cycle to 50 percent": (("duty", Decimal(50)),),
            "set the wavegen offset to 1 volt": (("offset", Decimal(1)),),
            "wavegen on": (("output", True),),
        }
        for text, value in cases.items():
            intent = parse(text)
            self.assertEqual((intent.kind, intent.value), ("wavegen", value), text)
        self.assertEqual(parse("turn off the wavegen").kind, "wavegen_off")
        self.assertEqual(parse("read the wavegen").kind, "wavegen_read")
        self.assertEqual(parse("trigger on the wavegen").target, "trigger_source")
        self.assertEqual(parse("set the generator to 1 kilohertz").kind, "frequency")         # the 33522B keeps its words
        self.assertEqual(parse("Wait, don't tell me. Show me.").kind, "scope_reveal")
        self.assertEqual(parse("Turn on the power supply at three point three, sorry, three volts.").value, Decimal(3))

    def test_nice_timebase(self):
        self.assertEqual(nice_timebase(Decimal("0.0002")), Decimal("0.0002"))
        self.assertEqual(nice_timebase(Decimal("0.00031")), Decimal("0.0002"))
        self.assertEqual(nice_timebase(Decimal("0.0004")), Decimal("0.0005"))


if __name__ == "__main__":
    unittest.main()


class OffScriptTests(Scene):
    """Lines from a real take (logs of 2026-12-12) where Enes went off script."""

    def test_doubt_why_and_continue_stay_in_character(self):
        self.setup_scene()
        self.assertEqual(self.say("How many of these LEDs are currently on?").text, "Six, sir.")
        # No router here, so the desk's own fallback answers. He doesn't cave.
        self.assertTrue(self.say("That is not true.").text.startswith("Quite sure, sir."))
        self.assertTrue(self.say("Why?").text.startswith("Well, the current flowing"))
        self.assertTrue(self.say("I said, why is that? Because I can see clearly that there are like 12 LEDs light up.")
                        .text.startswith("Well, the current flowing"))
        self.assertEqual(self.say("Right now I see all of them light up.").text,
                         "There are twelve LEDs. Only six are illuminated at any given moment.")
        # Cut off, then "continue": the explanation again, not a lesson on frequency.
        self.assertTrue(self.say("No, no, continue.").text.startswith("Well, the current flowing"))
        self.assertTrue(self.say("You were saying?").text.startswith("Well, the current flowing"))

    def test_cut_off_lines_and_stop_are_quiet(self):
        self.setup_scene()
        self.say("How many of these LEDs are currently on?")
        self.assertEqual(self.say("Set...").text, "")
        self.assertEqual(self.say("So, can you make me see...").text, "")
        self.assertEqual(self.say("Stop.").text, "")                 # stop talking, not stop the orb
        self.assertTrue(self.bench.summary()["scope_orb"])
        self.say("Show me.")
        rows = len(self.bench.journal.rows)
        self.assertEqual(self.say("Okay, stop.").text, "")           # mid-scene, not the scope's capture either
        self.assertFalse(any(row["text"] == ":STOP" for row in list(self.bench.journal.rows)[rows:]))
        self.assertEqual(self.say("Nah.").text, "")                  # nothing to cancel

    def test_frequency_means_the_wavegen_while_the_orb_draws(self):
        self.setup_scene()
        reply = self.say("Set the frequency to 1 Hz.")
        self.assertEqual(reply.text, "1 hertz. Confirm?")
        self.assertEqual(self.say("yes").text, "1 hertz, sir.")
        self.assertEqual(Decimal(self.scope.values[":WGEN:FREQ"]), 1)
        self.assertTrue(self.bench.summary()["scope_orb"])           # the generator kept drawing the orb
        self.assertEqual(self.say("Okay, change the frequency to 1 kHz.").text, "1 kilohertz. Confirm?")
        # Naming the 33522B still means the 33522B.
        self.assertNotIn("wavegen", self.say("set generator channel 1 frequency to 2 kHz").text.lower())

    def test_a_router_plan_around_the_wavegen_is_one_change(self):
        from bench.planner import Plan
        self.setup_scene()
        self.say("Set the frequency to 1 Hz.")
        self.say("yes")
        plan = Plan(("Generator channel 1 output off", "Set the wavegen to 1 kilohertz", "Generator channel 1 output on"))
        reply = self.desk.handle("owner", "Can you return it back to 1 kHz?", self.desk.token_for("owner"), mapped=plan)
        self.assertEqual(reply.text, "1 kilohertz. Confirm?")
        self.assertEqual(self.say("yes").text, "1 kilohertz, sir.")
        self.assertTrue(self.bench.summary()["scope_orb"])

    def test_show_it_on_the_scope_shows_the_ring(self):
        self.setup_scene()
        self.say("How many of these LEDs are currently on?")
        reply = self.desk.handle("owner", "Can you show it on the scope?", self.desk.token_for("owner"),
                                 mapped="Show generator channel 1 on the scope")
        self.assertEqual(reply.text, "The current reverses direction every 500 microseconds.")
        self.assertEqual((self.scope.values[":CHAN3:DISP"], self.scope.values[":TIM:MODE"]), ("1", "MAIN"))

    def test_orb_back_after_it_was_stopped(self):
        self.setup_scene()
        self.say("stop the orb")
        self.assertFalse(self.bench.summary()["scope_orb"])
        for line in ["Get back on the scope.", "No, get back, get back to the scope.",
                     "I don't know, I said, get the orb back to the scope."]:
            reply = self.say(line)
            self.assertTrue(reply.text.startswith("Put my orb on the scope."), line)
            self.assertIsNotNone(reply.token)
        first = self.say("Yes.").text
        self.assertTrue(first.startswith("My orb is on the scope"))
        # The orb takes a few seconds to load; a second yes in that time hears how it went.
        self.assertEqual(self.say("Yes.").text, f"Already done, sir. {first}")

    def test_the_router_gets_the_manual(self):
        from bench.routing import ConversationReply, selection
        self.setup_scene()
        self.say("How many of these LEDs are currently on?")
        brief = self.desk.scene_brief()
        for part in ["guide to tone, not lines to recite", "never caves", "500 microseconds", "Only six are illuminated",
                     "Funny? I live inside the scope"]:
            self.assertIn(part, brief)
        # In a scene an in-character answer wins over a textbook topic, and may use the scene's numbers.
        answer = {"commands": [], "topics": ["vpp"], "reply": "Quite sure, sir. It flips every 500 microseconds."}
        self.assertEqual(selection(answer, "Why?", {}, scene=brief),
                         ConversationReply("Quite sure, sir. It flips every 500 microseconds.", "wry"))
        invented = {"commands": [], "topics": [], "reply": "I measured 700 flips."}
        self.assertIsNone(selection(invented, "Why?", {}, scene=brief))


    def test_small_reactions(self):
        self.setup_scene()
        self.assertEqual(self.say("OK.").text, "")                    # after a change: an acknowledgement, not a yes
        self.assertTrue(self.say("Yes.").text.startswith("Already done, sir. My orb is on the scope"))
        self.assertEqual(self.say("Okay, very good.").text, "")
        self.assertEqual(self.say("Thanks.").text, "My pleasure, sir.")
        self.assertEqual(self.say("What?").text, "My pleasure, sir.")   # the last line again
        self.say("How many of these LEDs are currently on?")
        self.say("Okay, explain.")
        for line in ["go on", "Carry on."]:                           # yes words, but nothing is waiting
            self.assertTrue(self.say(line).text.startswith("Well, the current flowing"), line)

    def test_loose_slow_down_and_a_correction_on_its_own(self):
        self.setup_scene()
        self.assertEqual(self.say("Can you slow down to, like, 1 hertz?").text, "1 hertz. Confirm?")
        self.say("no")
        self.assertEqual(self.say("Okay, now slow down to 10 Hz.").text, "10 hertz. Confirm?")
        reply = self.say("I just sorry to one hertz.")                # said over the readback
        self.assertEqual(reply.text, "1 hertz. Confirm?")
        self.assertIsNotNone(reply.token)
        self.assertEqual(self.say("yes").text, "1 hertz, sir.")
        self.assertEqual(self.say("Set the frequency to 1 Hz.").text, "Already at 1 hertz, sir.")
        self.assertEqual(parse("sorry, to one hertz").kind, "correction")
        self.assertEqual(parse("Make it 5 volts").kind, "voltage")


class OpeningTests(Scene):
    def test_the_new_opening(self):
        silent = ["I put an AI inside of my scope to help me with my lab sessions.",
                  "Apparently, you can use the same Arduino Uno wires to connect and control your lab equipment.",
                  "And I was like, why not give an AI access to them through voice?",
                  "So I partnered with OpenAI and used their new GPT-Live-1.1 API to build myself a lab partner.",
                  "I gave him control over my lab, and it's actually insane."]
        self.assertEqual(self.say(silent[0]).text, "")
        reply = self.say("You there?")
        self.assertEqual(reply.text, "Of course, Mr. Sta— ahem. Enes.")
        self.assertEqual(reply.beats, ((reply.text.index("ahem"), "awkward"),))
        self.assertEqual(self.say("Yeah, it's also a bit funny.").text,
                         "Funny? I live inside the scope. I don't find that particularly funny, sir.")
        for line in silent[1:]:
            self.assertEqual(self.say(line).text, "", line)
        self.assertEqual(self.say("You there?").text, "Always, sir.")

    def test_the_slip_is_spoken_as_a_catch(self):
        from bench.live import Live
        request = Live.speech_request("Of course, Mr. Sta— ahem. Enes.", "warm")
        self.assertIn("throat-clear", request["instructions"])
        self.assertNotIn("throat-clear", Live.speech_request("Six, sir.", "focused")["instructions"])
