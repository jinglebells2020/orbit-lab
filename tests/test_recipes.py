"""Scope and generator together: fit the scope, catch a burst, sweep a frequency response."""
from decimal import Decimal
import unittest

from bench.desk import Desk
from bench.instruments import Bench, Journal
from bench.intent import parse
from bench.recipes import log_points, nice_up, recipe_phrases, summarize_response
from bench.routing import CANONICAL, step_selection
from bench.scopeorb import (AMPLITUDE, FILL, FRAME_POINTS, FRAMES, HALF, LIVE_PEAK, MIN_VPP, REPEAT, OrbMotion, frame,
                            loop, orb_volts)
import math
import time


class RecipeMathTests(unittest.TestCase):
    def test_one_two_five_steps(self):
        self.assertEqual([nice_up(Decimal(v)) for v in ("0.13", "0.2", "3", "7", "0.0003")],
                         [Decimal("0.2"), Decimal("0.2"), Decimal(5), Decimal(10), Decimal("0.0005")])

    def test_log_points_cover_the_range(self):
        points = log_points(Decimal(100), Decimal(100000), 4)
        self.assertEqual(points, [Decimal(100), Decimal(1000), Decimal(10000), Decimal(100000)])

    def test_summary_finds_the_corner(self):
        rows = [(Decimal(f), Decimal(1), None, Decimal(g), None) for f, g in ((100, 0), (1000, -3.0), (10000, -20), (100000, -40))]
        text = summarize_response(rows)
        self.assertIn("minus 3 dB near 1 kilohertz", text)
        self.assertIn("minus 20 dB per decade", text)


class RecipePhraseTests(unittest.TestCase):
    def test_phrases(self):
        self.assertEqual(parse("show the generator on the scope").kind, "scope_fit")
        self.assertEqual(parse("fit the scope to the generator").kind, "scope_fit")
        self.assertEqual(parse("capture a burst").kind, "burst_capture")
        intent = parse("measure the frequency response from 100 hertz to 100 kilohertz")
        self.assertEqual((intent.kind, intent.value), ("freq_response", (Decimal(100), Decimal(100000), None)))
        self.assertEqual(parse("sweep my filter from 1 khz to 1 mhz with 21 points").value,
                         (Decimal(1000), Decimal(1000000), Decimal(21)))
        for line in recipe_phrases().splitlines():
            self.assertIn(line, CANONICAL)
            self.assertIn(parse(line).kind, {"scope_fit", "burst_capture", "freq_response", "scope_orb", "scope_orb_off",
                                             "scope_reveal", "scope_orb_return"}, line)

    def test_router_may_not_invent_a_sweep_range(self):
        command = "Measure the frequency response from 100 hertz to 100 kilohertz"
        self.assertEqual(step_selection(command, "sweep my filter from 100 hz to 100 khz", {}, (), [], None), command)
        self.assertNotEqual(step_selection(command, "sweep my filter", {}, (), [], None), command)


class RecipeBenchTests(unittest.TestCase):
    def setUp(self):
        self.bench = Bench(Journal())
        self.desk = Desk(self.bench)
        self.generator = self.bench.resources["generator"]
        self.scope = self.bench.resources["scope"]

    def say(self, text):
        return self.desk.handle("owner", text, self.desk.token_for("owner"))

    def test_fit_finds_the_generator_and_remembers_it(self):
        self.generator.values["OUTP1"] = "1"
        reply = self.say("show the generator on the scope")
        self.assertIsNone(reply.token)
        self.assertIn("500 microseconds per division, 200 millivolts per division on channel 1", reply.text)
        self.assertIn("I found the generator on channel 1", reply.text)
        self.assertIn("as expected", reply.text)
        self.assertEqual(self.bench.wiring.channel_of("generator 1"), 1)
        self.assertEqual(self.scope.values[":TIM:SCAL"], "0.0005")

    def test_fit_explains_a_50_ohm_setting_and_a_probe_mismatch(self):
        self.generator.values.update({"OUTP1": "1", "OUTP1:LOAD": "50"})
        text = self.say("show the generator on the scope").text
        self.assertIn("doubles", text)
        self.assertIn("as expected", text)
        self.generator.values["OUTP1:LOAD"] = "INF"
        self.scope.values[":CHAN1:PROB"] = "10"
        text = self.say("fit the scope to the generator").text
        self.assertIn("probe is set to 10 to 1", text)
        self.assertIn("set channel 1 probe to 1", text)

    def test_fit_with_the_output_off_says_so_and_assumes_channel_1(self):
        text = self.say("show the generator on the scope").text
        self.assertIn("I assumed the generator is on channel 1", text)
        self.assertIn("output is off", text)

    def test_external_trigger_then_fit_keeps_the_sync_trigger(self):
        self.say("the sync goes to ext trig")
        proposal = self.say("trigger the scope from the generator")
        done = self.say("yes").text
        self.assertNotIn("Connect the generator's Sync", done)
        self.assertEqual(self.scope.values[":EXT:PROB"], "1")
        self.generator.values["OUTP1"] = "1"
        self.assertIn("trigger on the generator sync on EXT TRIG", self.say("show the generator on the scope").text)
        self.assertEqual(self.scope.values[":TRIG:EDGE:SOUR"], "EXT")

    def test_burst_capture_fires_a_manual_burst(self):
        self.assertIn("burst is off", self.say("capture a burst").text)
        self.generator.values.update({"SOUR1:BURS:STAT": "1", "SOUR1:BURS:NCYC": "5", "TRIG1:SOUR": "BUS", "OUTP1": "1"})
        text = self.say("capture a burst").text
        self.assertIn("Captured one burst on channel 1: 5 cycles at 1 kilohertz, fired by me", text)
        self.assertEqual(self.generator.triggers, 1)
        self.assertEqual(self.scope.values[":TRIG:SWE"], "NORM")
        self.assertFalse(self.scope.running)
        self.say("show the generator on the scope")
        self.assertTrue(self.scope.running)

    def test_fit_confirms_a_guessed_channel_once_the_timebase_fits(self):
        self.generator.values["OUTP1"] = "1"
        self.scope.values[":TIM:SCAL"] = "5e-6"          # the real bench was at 5 microseconds: no frequency yet
        text = self.say("show the generator on the scope").text
        self.assertIn("I found the generator on channel 1", text)
        self.assertEqual(self.bench.wiring.channel_of("generator 1"), 1)

    def test_burst_capture_falls_back_to_the_signal_when_ext_trig_is_silent(self):
        self.say("the generator goes to channel 1")
        self.generator.values.update({"SOUR1:BURS:STAT": "1", "SOUR1:BURS:NCYC": "5", "TRIG1:SOUR": "BUS", "OUTP1": "1",
                                      "OUTP:SYNC": "1"})
        self.scope.values[":TRIG:EDGE:SOUR"] = "EXT"
        self.scope.ext_cable = False
        text = self.say("capture a burst").text
        self.assertIn("Captured one burst on channel 1", text)
        self.assertIn("Nothing arrived on EXT TRIG, so I triggered on channel 1 instead", text)
        self.assertEqual(self.generator.triggers, 2)
        self.assertFalse(self.bench.scope_single)

    def test_no_measurement_while_a_single_capture_waits(self):
        self.generator.values.update({"OUTP:SYNC": "1"})          # output off: no edges reach EXT TRIG
        self.say("set the trigger source to external")
        self.say("set trigger mode to normal")
        self.say("single shot")
        self.assertTrue(self.bench.scope_single)
        self.assertIn("still waiting for its trigger", self.say("measure frequency on channel 1").text)
        self.say("run scope")
        self.assertFalse(self.bench.scope_single)

    def test_no_measurement_in_normal_mode_without_triggers(self):
        self.generator.values["OUTP1"] = "1"                       # sync is off: nothing reaches EXT TRIG
        self.say("set the trigger source to external")
        self.say("set trigger mode to normal")
        self.assertIn("no triggers are arriving", self.say("measure frequency on channel 1").text)
        self.assertEqual(self.say("turn off generator sync").text, "Generator sync output is off.")   # watch stays quiet
        self.say("set trigger mode to auto")
        self.assertIn("1 kilohertz frequency", self.say("measure frequency on channel 1").text)

    def test_a_found_probe_mismatch_carries_into_the_burst_fit(self):
        self.generator.values["OUTP1"] = "1"
        self.scope.values[":CHAN1:PROB"] = "10"
        self.assertIn("probe is set to 10 to 1", self.say("show the generator on the scope").text)
        self.generator.values.update({"SOUR1:BURS:STAT": "1", "SOUR1:BURS:NCYC": "5", "TRIG1:SOUR": "BUS"})
        self.assertIn("Captured one burst", self.say("capture a burst").text)
        self.assertIn("10 volts peak to peak", self.say("what's the peak to peak on channel 1").text)
        self.say("set channel 1 probe to 1")
        self.generator.values["SOUR1:BURS:STAT"] = "0"
        self.say("run scope")
        self.assertIn("as expected", self.say("show the generator on the scope").text)

    def test_frequency_response_needs_the_output_channel_then_one_yes(self):
        self.assertIn("Which scope channel sees your circuit's output", self.say("measure the frequency response").text)
        self.scope.dut_cutoff = 1000
        self.say("the generator goes to channel 1")
        self.say("channel 3 is my filter output")
        proposal = self.say("measure the frequency response from 100 hertz to 100 kilohertz")
        self.assertIsNotNone(proposal.token)
        self.assertIn("from 100 hertz to 100 kilohertz, 16 points", proposal.text)
        self.assertIn("goes back off at 1 kilohertz", proposal.text)
        done = self.say("yes").text
        self.assertRegex(done, r"Gain is 0 dB at 100 hertz and minus 40 dB at 100 kilohertz")
        self.assertRegex(done, r"minus 3 dB near 1(\.0\d)? kilohertz")
        self.assertIn("minus 20 dB per decade", done)
        self.assertIn("Phase goes from minus 6 degrees to minus 89 degrees", done)
        self.assertEqual(len(self.bench.last_response), 16)
        self.assertEqual((self.generator.values["OUTP1"], self.generator.values["SOUR1:FREQ"]), ("0", "1000"))

    def test_frequency_response_wants_a_sine(self):
        self.say("channel 3 is my filter output")
        self.generator.values["SOUR1:FUNC"] = "SQU"
        self.assertIn("needs a sine wave", self.say("do a bode plot").text)


if __name__ == "__main__":
    unittest.main()


class ScopeOrbTests(unittest.TestCase):
    """The orb drawn on the scope in XY mode from both generator channels."""

    def setUp(self):
        self.bench = Bench(Journal())
        self.bench.profiles["generator"]["channels"] = 2
        self.desk = Desk(self.bench)
        self.generator = self.bench.resources["generator"]
        self.scope = self.bench.resources["scope"]

    def say(self, text):
        return self.desk.handle("owner", text, self.desk.token_for("owner"))

    def test_phrases(self):
        for line in ("show your orb on the scope", "draw yourself on the scope", "put the orb on the oscilloscope",
                     "orb on the scope please"):
            self.assertEqual(parse(line).kind, "scope_orb", line)
        for line in ("stop the orb", "take your orb off the scope", "hide the orb", "get off the scope"):
            self.assertEqual(parse(line).kind, "scope_orb_off", line)

    def test_the_drawing_is_one_closed_line_in_range(self):
        x, y = loop()
        self.assertEqual(len(x), FRAMES * FRAME_POINTS)
        self.assertEqual(len(y), FRAMES * FRAME_POINTS)
        self.assertLessEqual(max(map(abs, list(x) + list(y))), round(32767 * FILL) + 1)
        xs, ys = frame(0.0)
        step = max(abs(xs[i + 1] - xs[i]) + abs(ys[i + 1] - ys[i]) for i in range(len(xs) - 1))
        self.assertLess(abs(xs[-1] - xs[0]) + abs(ys[-1] - ys[0]), 3 * step)   # no jump back to the start

    def test_show_needs_a_yes_then_draws_and_stop_puts_everything_back(self):
        self.generator.values.update({"SOUR1:FREQ": "2000", "OUTP1:LOAD": "50"})
        self.scope.values[":CHAN2:PROB"] = "10"
        proposal = self.say("show your orb on the scope")
        self.assertIsNotNone(proposal.token)
        self.assertIn("XY mode", proposal.text)
        self.assertIn("Wire generator 2 to scope channel 2", proposal.text)
        self.assertEqual(self.generator.values["SOUR1:FUNC"], "SIN")         # nothing written before the yes
        done = self.say("yes").text
        self.assertIn("My orb is on the scope", done)
        g = self.generator.values
        self.assertEqual((g["SOUR1:FUNC"], g["SOUR1:FUNC:ARB"], g["SOUR2:FUNC"], g["SOUR2:FUNC:ARB"]), ("ARB", "ORBX", "ARB", "ORBY"))
        self.assertEqual((g["OUTP1"], g["OUTP2"], g["OUTP:SYNC"], g["OUTP1:LOAD"]), ("1", "1", "0", "INF"))
        self.assertEqual(len(self.generator.arbs[1]["ORBX"]), FRAMES * FRAME_POINTS * REPEAT)
        self.assertEqual(self.generator.synced, 1)
        self.assertEqual((self.scope.values[":TIM:MODE"], self.scope.values[":CHAN2:PROB"]), ("XY", "1"))
        stopped = self.say("stop the orb")
        self.assertIsNone(stopped.token)
        self.assertIn("back to how they were", stopped.text)
        self.assertEqual((g["OUTP1"], g["OUTP2"], g["SOUR1:FUNC"], g["SOUR1:FREQ"], g["OUTP1:LOAD"]), ("0", "0", "SIN", "2000", "50"))
        self.assertEqual((self.scope.values[":TIM:MODE"], self.scope.values[":CHAN2:PROB"]), ("MAIN", "10"))

    def test_a_small_memory_gets_a_shorter_loop(self):
        self.generator.memory = 400_000
        self.say("draw yourself on the scope")
        self.assertIn("fits a 1 second loop", self.say("yes").text)
        self.assertEqual(len(self.generator.arbs[2]["ORBY"]), 30 * FRAME_POINTS * REPEAT)

    def test_a_one_channel_generator_says_why(self):
        self.bench.profiles["generator"]["channels"] = 1
        self.assertIn("needs both generator channels", self.say("show your orb on the scope").text)


def talk(t, rate=4.5):
    """A voice level that rises and falls like speech."""
    level = (.5 + .5 * math.sin(math.tau * rate * t)) * (.6 + .4 * math.sin(math.tau * .9 * t + 1))
    return min(1.0, level * 1.1), max(0.0, math.sin(math.tau * rate * t)) * .6


class OrbMotionTests(unittest.TestCase):
    def play(self, motion, seconds, start=0.0, phase=None, feeling="neutral", voiced=False, turn=1):
        shapes, now = [], start
        while now < start + seconds - 1e-9:
            now += .05
            if phase:
                level, attack = talk(now) if voiced else (0.0, 0.0)
                motion.feel(phase, feeling, level, attack, turn=turn, now=now)
            shapes.append(motion.step(.05, now))
        return shapes, now

    def spread(self, shapes, key):
        values = [shape[key] for shape in shapes]
        return max(values) - min(values)

    def test_silent_it_rests_near_the_middle_and_talking_it_roams_and_swells(self):
        motion = OrbMotion(appear=False, seed=1)
        quiet, now = self.play(motion, 4)
        self.assertLess(max(abs(s["cx"]) + abs(s["cy"]) for s in quiet), .2)       # steady
        self.assertLess(self.spread(quiet, "ry"), .15)
        talking, now = self.play(motion, 6, now, "speaking", "wry", voiced=True)
        self.assertGreater(self.spread(talking, "cx"), 2)                           # travels the screen
        self.assertGreater(max(s["ry"] for s in talking), quiet[-1]["ry"] * 1.2)    # swells with the voice
        settled, _ = self.play(motion, 5, now)                                       # the level goes stale: silence
        self.assertLess(abs(settled[-1]["cx"]) + abs(settled[-1]["cy"]), .3)

    def test_it_never_leaves_the_screen_or_the_safe_output_range(self):
        motion = OrbMotion(seed=4)
        now = 0.0
        for feeling in ("pleased", "wry", "curious", "warm", "unimpressed"):
            shapes, now = self.play(motion, 3, now, "speaking", feeling, voiced=True)
            for shape in shapes:
                self.assertLessEqual(abs(shape["cx"]) + shape["rx"], HALF[0] + 1e-6)
                self.assertLessEqual(abs(shape["cy"]) + shape["ry"], HALF[1] + 1e-6)
                for _, vpp, offset in orb_volts(shape):
                    self.assertLessEqual(abs(offset) + vpp / 2, float(LIVE_PEAK))
                    self.assertTrue(MIN_VPP <= vpp <= float(AMPLITUDE))

    def test_deadpan_is_almost_still_and_unimpressed_is_flat(self):
        motion = OrbMotion(appear=False, seed=2)
        shapes, now = self.play(motion, 4, 0, "speaking", "deadpan", voiced=True)
        self.assertLess(self.spread(shapes[20:], "cx"), .3)
        self.assertLess(self.spread(shapes[20:], "ry"), .3)
        shapes, _ = self.play(motion, 3, now, "speaking", "unimpressed", voiced=True)
        self.assertGreater(shapes[-1]["rx"], shapes[-1]["ry"])

    def test_cut_off_mid_sentence_it_flinches_small(self):
        motion = OrbMotion(appear=False, seed=3)
        talking, now = self.play(motion, 2, 0, "speaking", "neutral", voiced=True)
        flinch, _ = self.play(motion, .3, now, "hearing", "neutral", voiced=True)
        self.assertLess(flinch[-1]["ry"], talking[-1]["ry"] * .7)

    def test_confirm_breathes_in_place(self):
        motion = OrbMotion(appear=False, seed=5)
        shapes, _ = self.play(motion, 6, 0, "confirm", "focused", voiced=True)
        self.assertLess(self.spread(shapes[40:], "cx"), .05)
        self.assertGreater(self.spread(shapes[40:], "ry"), .2)     # slow, deep breathing

    def test_it_shrinks_to_a_point_and_grows_back(self):
        motion = OrbMotion(appear=True, seed=6)
        first, now = self.play(motion, .05)
        self.assertLess(first[0]["ry"], .2)                          # a fresh orb grows out of a dot
        grown, now = self.play(motion, 2, now)
        self.assertGreater(grown[-1]["ry"], 1.4)
        motion.dissolve()
        gone, now = self.play(motion, .8, now)
        self.assertLess(gone[-1]["ry"], .1)
        motion.appear()
        back, _ = self.play(motion, 2, now)
        self.assertGreater(back[-1]["ry"], 1.4)


class ScopeOrbLiveTests(unittest.TestCase):
    def setUp(self):
        self.bench = Bench(Journal())
        self.bench.profiles["generator"]["channels"] = 2
        self.desk = Desk(self.bench)
        self.generator = self.bench.resources["generator"]

    def tearDown(self):
        self.bench.orb_live_stop()

    def say(self, text):
        return self.desk.handle("owner", text, self.desk.token_for("owner"))

    def test_the_orb_follows_the_voice_until_it_is_stopped(self):
        self.assertFalse(self.bench.summary()["scope_orb"])
        self.assertFalse(self.bench.orb_feel({"phase": "speaking", "level": .9}))
        self.say("show your orb on the scope")
        self.say("yes")
        self.assertTrue(self.bench.summary()["scope_orb"])
        self.assertEqual(self.generator.values["SOUR1:VOLT:RANG:AUTO"], "0")
        rows = len(self.bench.journal.rows)
        sizes = set()
        deadline = time.monotonic() + 1.2
        while time.monotonic() < deadline:
            self.assertTrue(self.bench.orb_feel({"phase": "speaking", "feeling": "warm", "level": .9, "attack": .6, "turn": 3}))
            sizes.add(self.generator.values["SOUR2:VOLT"])
            time.sleep(.05)
        self.assertGreater(len(sizes), 3)
        self.assertTrue(all(MIN_VPP <= float(v) <= float(AMPLITUDE) for v in sizes))
        self.assertLessEqual(len(self.bench.journal.rows) - rows, 2)   # live writes stay out of the activity log
        self.assertFalse(self.bench.orb_feel({"phase": "speaking", "level": 2}))
        self.say("stop the orb")
        self.assertFalse(self.bench.summary()["scope_orb"])
        settled = dict(self.generator.values)
        time.sleep(.2)
        self.assertEqual(settled["SOUR1:VOLT"], self.generator.values["SOUR1:VOLT"])
        self.assertEqual((self.generator.values["OUTP1"], self.generator.values["SOUR1:VOLT:RANG:AUTO"]), ("0", "1"))


class ScopeOrbHomeTests(unittest.TestCase):
    """The scope as the orb's home screen: drawn at startup, picked up after a restart, out of the way of other work."""

    def setUp(self):
        self.bench = Bench(Journal())
        self.bench.profiles["generator"]["channels"] = 2
        self.desk = Desk(self.bench)
        self.generator = self.bench.resources["generator"]
        self.scope = self.bench.resources["scope"]

    def tearDown(self):
        self.bench.orb_live_stop()

    def say(self, text):
        return self.desk.handle("owner", text, self.desk.token_for("owner"))

    def wire_both(self):
        self.say("generator channel 1 goes to scope channel 1")
        self.say("generator channel 2 goes to scope channel 2")
        self.assertTrue(self.bench.orb_wired())

    def test_home_mode_draws_the_orb_without_asking_only_when_wired(self):
        self.bench.orb_home_enabled = True
        self.assertIsNone(self.bench.orb_home())                       # wiring unknown: nothing happens
        self.assertEqual(self.generator.values["OUTP1"], "0")
        self.wire_both()
        self.assertIn("My orb is on the scope", self.bench.orb_home())
        self.assertTrue(self.bench.summary()["scope_orb"])
        self.assertEqual((self.generator.values["OUTP1"], self.generator.values["OUTP2"]), ("1", "1"))
        self.assertEqual(self.scope.values[":TIM:MODE"], "XY")

    def test_cue_mode_loads_it_out_of_sight_and_you_there_brings_it_up(self):
        self.bench.orb_home_enabled = self.bench.orb_cue = True
        self.wire_both()
        self.assertIn("appears when you say you there", self.bench.orb_home())
        self.assertTrue(self.bench.orb_hidden)
        self.assertFalse(self.bench.summary()["scope_orb"])
        self.assertEqual((self.generator.values["OUTP1"], self.generator.values["OUTP2"]), ("0", "0"))
        self.assertEqual(self.generator.values["SOUR1:FUNC"], "ARB")             # the drawing is already loaded
        self.assertNotEqual(self.scope.values[":TIM:MODE"], "XY")
        self.assertIsNone(self.bench.orb_home())                                  # a rescan doesn't reload it
        reply = self.say("You there?")
        self.assertTrue(reply.text.startswith("Of course, Mr. Sta— ahem."))
        self.assertTrue(self.bench.summary()["scope_orb"])
        self.assertEqual((self.generator.values["OUTP1"], self.generator.values["OUTP2"]), ("1", "1"))
        self.assertEqual(self.scope.values[":TIM:MODE"], "XY")
        self.bench.orb_live_stop()                                                # restart: home again from now on
        self.assertEqual(self.bench.orb_home(), "My orb is back on the scope.")

    def test_cue_after_other_generator_work_loads_it_again(self):
        self.bench.orb_home_enabled = self.bench.orb_cue = True
        self.wire_both()
        self.bench.orb_home()
        self.say("set generator channel 1 frequency to 2 kilohertz")
        self.say("yes")
        self.assertFalse(self.bench.orb_hidden)
        self.say("You there?")
        self.assertTrue(self.bench.summary()["scope_orb"])
        self.assertEqual(self.generator.values["SOUR1:FUNC"], "ARB")
        self.assertEqual((self.generator.values["OUTP1"], self.generator.values["OUTP2"]), ("1", "1"))

    def test_without_cue_mode_you_there_changes_nothing(self):
        self.wire_both()
        self.say("You there?")
        self.assertFalse(self.bench.summary()["scope_orb"])
        self.assertEqual(self.generator.values["OUTP1"], "0")

    def test_a_restarted_bridge_picks_up_the_orb_the_generator_still_plays(self):
        self.say("show your orb on the scope")
        self.say("yes")
        self.bench.orb_live_stop()                                     # the bridge restarts; the generator plays on
        self.assertFalse(self.bench.summary()["scope_orb"])
        self.assertEqual(self.bench.orb_home(), "My orb is back on the scope.")
        self.assertTrue(self.bench.summary()["scope_orb"])

    def test_other_generator_or_scope_work_makes_it_step_aside_until_asked_back(self):
        self.bench.orb_home_enabled = True
        self.wire_both()
        self.bench.orb_home()
        self.say("set scope channel 2 offset to 0.1 volts")
        self.assertFalse(self.bench.summary()["scope_orb"])
        self.assertIn("stepped aside", self.bench.journal.rows[-1]["text"] + " ".join(r["text"] for r in self.bench.journal.rows))
        self.assertIsNone(self.bench.orb_home())                       # the instruments are busy: no taking them back
        self.say("show your orb on the scope")
        self.say("yes")
        self.assertTrue(self.bench.summary()["scope_orb"])
        self.say("stop the orb")
        self.assertIsNone(self.bench.orb_home())                       # stopped on purpose stays stopped
