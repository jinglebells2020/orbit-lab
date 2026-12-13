"""The planner: live bench state for the model, multi-step plans, one readback and one yes."""
from decimal import Decimal
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from bench.desk import Desk
from bench.instruments import Bench, Journal
from bench.planner import Plan, bench_state, watch
from bench.routing import ConversationReply, route, selection


def model_reply(commands):
    return SimpleNamespace(
        raise_for_status=lambda: None,
        json=lambda: {"output": [{"type": "message", "content": [{"type": "output_text",
                                                                 "text": json.dumps({"commands": commands, "topics": []})}]}]},
    )


class BenchStateTests(unittest.TestCase):
    def test_state_covers_every_instrument_without_journal_rows(self):
        bench = Bench(Journal())
        before = bench.journal.sequence
        state = bench_state(bench)
        self.assertEqual(bench.journal.sequence, before)
        self.assertEqual(state["supply"]["output_on"], False)
        self.assertEqual(state["generator"]["channels"]["1"]["waveform"], "sine")
        self.assertEqual(state["generator"]["sync_output_on"], False)
        self.assertEqual(state["scope"]["timebase_s_per_div"], 0.001)
        self.assertIn("1", state["scope"]["channels"])
        self.assertIsNone(state["scope"]["channels"]["1"]["frequency_hz"])
        self.assertEqual(state["multimeter"]["mode"], "DC voltage")
        json.dumps(state)

    def test_scope_readings_and_off_screen_flag(self):
        bench = Bench(Journal())
        generator = bench.resources["generator"]
        generator.values.update({"OUTP1": "1", "SOUR1:VOLT": "4", "SOUR1:FREQ": "2000"})
        bench.resources["scope"].values[":CHAN1:SCAL"] = "0.2"
        channel = bench_state(bench)["scope"]["channels"]["1"]
        self.assertEqual((channel["frequency_hz"], channel["max_volts"], channel["min_volts"]), (2000.0, 2.0, -2.0))
        self.assertTrue(channel["off_screen"])


class PlanSelectionTests(unittest.TestCase):
    def test_several_commands_become_a_plan(self):
        commands = ["Set generator channel 1 frequency to 2000 hertz", "Set generator channel 1 waveform to square",
                    "Generator channel 1 output on"]
        chosen = selection({"commands": commands, "topics": []}, "make it a 2 kilohertz square wave and turn it on", {})
        self.assertEqual(chosen, Plan(tuple(commands)))
        single = selection({"commands": ["Read multimeter"], "topics": []}, "what's the meter showing", {})
        self.assertEqual(single, "Read multimeter")

    def test_output_on_needs_the_persons_words_or_a_restore(self):
        commands = ["Generator channel 1 output off", "Set generator channel 1 frequency to 5000 hertz",
                    "Generator channel 1 output on"]
        on_now = {"generator": {"channels": {"1": {"output_on": True}}}}
        off_now = {"generator": {"channels": {"1": {"output_on": False}}}}
        self.assertEqual(selection({"commands": commands, "topics": []}, "change it to 5 kHz", {}, (), on_now),
                         Plan(tuple(commands)))
        self.assertIsNone(selection({"commands": commands, "topics": []}, "change it to 5 kHz", {}, (), off_now))
        self.assertIsNone(selection({"commands": ["Set generator channel 1 frequency to 5000 hertz",
                                                  "Generator channel 1 output on"], "topics": []},
                                    "change it to 5 kHz", {}))

    def test_planner_may_choose_scope_values_but_not_supply_values(self):
        scope = ["Set scope timebase to 200 microseconds per division", "Set scope trigger level to 0 volts"]
        self.assertEqual(selection({"commands": scope, "topics": []}, "show me the signal properly", {}), Plan(tuple(scope)))
        invented = selection({"commands": ["Set supply voltage to 3.30 volts"], "topics": []}, "give it some juice", {})
        self.assertIsInstance(invented, ConversationReply)
        self.assertIsNone(selection({"commands": ["Stop scope", "Run scope"], "topics": []}, "don't touch the scope", {}))

    def test_values_must_be_ones_the_person_said(self):
        juice = selection({"commands": ["Set supply voltage to 3.30 volts"], "topics": []}, "give it some juice", {},
                          ("change it to 5 kHz",))
        self.assertIsInstance(juice, ConversationReply)
        for text in ("make it 3v3", "three point three volts", "set the supply to 3.3"):
            self.assertEqual(selection({"commands": ["Set supply voltage to 3.30 volts"], "topics": []}, text, {}),
                             "Set supply voltage to 3.30 volts")
        self.assertEqual(selection({"commands": ["Set supply current limit to 50 milliamps"], "topics": []},
                                   "limit it to fifty milliamps", {}), "Set supply current limit to 50 milliamps")

    def test_supply_is_never_turned_back_on_without_the_persons_words(self):
        commands = ["Supply output off", "Set supply voltage to 15.00 volts", "Supply output on"]
        state = {"supply": {"output_on": True}}
        self.assertIsNone(selection({"commands": commands, "topics": []}, "set the supply to 15 volts", {}, (), state))
        self.assertEqual(selection({"commands": commands[:2], "topics": []}, "set the supply to 15 volts", {}, (), state),
                         Plan(tuple(commands[:2])))

    def test_too_many_or_mixed_commands_are_refused(self):
        self.assertIsNone(selection({"commands": ["Read multimeter"] * 7, "topics": []}, "read it a lot", {}))
        self.assertIsNone(selection({"commands": ["Read multimeter", "List instruments"], "topics": []}, "what's here", {}))


class PlanDeskTests(unittest.TestCase):
    def setUp(self):
        self.bench = Bench(Journal())
        self.desk = Desk(self.bench)
        self.generator = self.bench.resources["generator"]
        self.scope = self.bench.resources["scope"]

    def handle(self, text, plan=None):
        return self.desk.handle("owner", text, self.desk.token_for("owner"), False, plan)

    def test_one_readback_and_one_yes_for_a_generator_plan(self):
        plan = Plan(("Set generator channel 1 frequency to 2000 hertz", "Set generator channel 1 waveform to square",
                     "Generator channel 1 output on", "Set scope timebase to 200 microseconds per division"))
        proposal = self.handle("make it a 2 kilohertz square wave, turn it on and show it", plan)
        self.assertIsNotNone(proposal.token)
        self.assertIn("Here's the plan: set generator channel 1 to 2 kilohertz, make generator channel 1 a square wave, "
                      "turn generator channel 1 output on, then set scope timebase to 200 microseconds per division.",
                      proposal.text)
        self.assertIn("will put out a square wave at 2 kilohertz", proposal.text)
        self.assertEqual(self.generator.values["SOUR1:FREQ"], "1000")
        done = self.handle("yes")
        self.assertIn("output on", done.text)
        self.assertIn("200 microseconds per division", done.text)
        self.assertEqual((self.generator.values["SOUR1:FREQ"], self.generator.values["SOUR1:FUNC"],
                          self.generator.values["OUTP1"]), ("2000", "SQU", "1"))

    def test_scope_only_plans_run_right_away(self):
        plan = Plan(("Set scope trigger source to channel 2", "Set scope trigger level to 0.5 volts", "Stop scope"))
        reply = self.handle("lock onto channel 2 and freeze it", plan)
        self.assertIsNone(reply.token)
        self.assertIn("The scope triggers on channel 2.", reply.text)
        self.assertIn("The scope is stopped.", reply.text)
        self.assertEqual(self.scope.values[":TRIG:EDGE:LEV"], "0.5")

    def test_a_failing_step_stops_the_rest_and_says_so(self):
        plan = Plan(("Set scope trigger level to 0.5 volts", "Set generator channel 1 frequency to 5000 hertz",
                     "Set generator channel 1 waveform to square", "Read scope channel 1 frequency"))
        self.handle("change it to 5 kHz square and check it", plan)
        self.generator.values["OUTP1"] = "1"  # someone turns it on at the front panel before the yes
        reply = self.handle("yes")
        self.assertIn("Scope trigger level is 500 millivolts.", reply.text)
        self.assertIn("I couldn't set generator channel 1 to 5 kilohertz. Turn all generator outputs off", reply.text)
        self.assertIn("The last 2 steps did not run.", reply.text)
        self.assertEqual(self.generator.values["SOUR1:FREQ"], "1000")

    def test_a_failed_read_does_not_stop_the_plan(self):
        plan = Plan(("Read scope channel 1 frequency", "Set scope trigger level to 0.5 volts"))
        reply = self.handle("check the frequency and trigger at half a volt", plan)
        self.assertIn("The scope can't measure frequency on channel 1 right now.", reply.text)
        self.assertIn("Scope trigger level is 500 millivolts.", reply.text)

    def test_generator_that_is_on_goes_off_for_the_change_and_back_on(self):
        self.generator.values["OUTP1"] = "1"
        plan = Plan(("Set generator channel 1 frequency to 5000 hertz", "Read scope channel 1 frequency"))
        proposal = self.handle("make it 5 kHz and check it", plan)
        self.assertIn("Here's the plan: turn generator channel 1 output off, set generator channel 1 to 5 kilohertz, "
                      "turn generator channel 1 output on, then read the scope frequency on channel 1.", proposal.text)
        reply = self.handle("yes")
        self.assertEqual(reply.text, "Generator channel 1 is sine at 5 kilohertz, 1 volts peak to peak, 0 volts offset, "
                                     "high impedance, output on. The scope measures 5 kilohertz frequency on channel 1.")
        self.assertEqual(self.generator.values["OUTP1"], "1")

    def test_single_generator_change_while_on_becomes_a_plan(self):
        self.generator.values["OUTP1"] = "1"
        self.handle("read the scope settings")
        proposal = self.handle("change it to 5 kHz")
        self.assertIn("Here's the plan: turn generator channel 1 output off, set generator channel 1 to 5 kilohertz, "
                      "then turn generator channel 1 output on.", proposal.text)
        self.assertIsNotNone(proposal.token)
        self.handle("yes")
        self.assertEqual((self.generator.values["SOUR1:FREQ"], self.generator.values["OUTP1"]), ("5000", "1"))

    def test_scope_offset_follows_the_conversation(self):
        self.handle("read the scope settings")
        reply = self.handle("set the offset to 0.5 volts")
        self.assertIsNone(reply.token)
        self.assertEqual(self.scope.values[":CHAN1:OFFS"], "0.5")

    def test_plan_problems_show_up_before_the_yes(self):
        self.bench.profiles["generator"]["max_output_peak_volts"] = 1
        reply = self.handle("make it 5 kHz with 3 volts amplitude and turn it on",
                            Plan(("Set generator channel 1 amplitude to 3 Vpp", "Generator channel 1 output on")))
        self.assertIn("would reach 1.5 volts", reply.text)
        reply = self.handle("set the supply to 50 volts and read it",
                            Plan(("Set supply voltage to 50.00 volts", "Read supply voltage")))
        self.assertIn("goes from 0 to 5 volts", reply.text)

    def test_a_reconnect_cancels_a_pending_plan(self):
        plan = Plan(("Set generator channel 1 frequency to 2000 hertz", "Set scope trigger level to 1 volts"))
        self.handle("2 kHz and trigger at 1 volt", plan)
        self.assertIsNotNone(self.desk.pending)
        revoked = self.desk.invalidate_devices({"scope"})
        self.assertIsNotNone(revoked)
        self.assertIsNone(self.desk.pending)


class WatcherTests(unittest.TestCase):
    def setUp(self):
        self.bench = Bench(Journal())
        self.desk = Desk(self.bench)
        self.supply = self.bench.resources["supply"]
        self.generator = self.bench.resources["generator"]
        self.scope = self.bench.resources["scope"]

    def handle(self, text, plan=None):
        return self.desk.handle("owner", text, self.desk.token_for("owner"), False, plan)

    def test_quiet_when_nothing_is_wrong(self):
        self.assertEqual(watch(self.bench, {"supply", "generator"}), [])
        self.assertEqual(watch(self.bench, {"dmm"}), [])

    def test_supply_at_its_current_limit(self):
        self.supply.volts, self.supply.limit, self.supply.output = Decimal("5"), Decimal("0.01"), True
        self.assertIn("Heads up: the supply is at its 10 milliamp current limit, so its voltage may be dropping.",
                      watch(self.bench, {"supply"}))

    def test_trace_off_the_screen_after_turning_the_generator_on(self):
        self.generator.values.update({"SOUR1:VOLT": "4"})
        self.scope.values[":CHAN1:SCAL"] = "0.2"
        self.handle("turn on the generator")
        reply = self.handle("yes")
        self.assertIn("output on", reply.text)
        self.assertIn("Heads up: channel 1 runs off the scope screen.", reply.text)
        self.assertFalse(any(row["text"].startswith(":MEAS:VMAX") for row in self.bench.journal.rows))

    def test_a_plan_that_fits_the_scope_is_not_second_guessed(self):
        self.generator.values.update({"SOUR1:VOLT": "4"})
        self.scope.values[":CHAN1:SCAL"] = "0.2"
        plan = Plan(("Generator channel 1 output on", "Set scope channel 1 scale to 1 volts per division"))
        self.handle("turn the generator on and fit it on the scope", plan)
        reply = self.handle("yes")
        self.assertNotIn("Heads up", reply.text)


class PlanRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_router_sends_state_and_returns_a_plan(self):
        commands = ["Read scope channel 1 frequency", "Read scope channel 1 peak to peak"]
        http = SimpleNamespace(post=AsyncMock(return_value=model_reply(commands)))
        state = {"scope": {"channels": {"1": {"frequency_hz": 1000.0}}}}
        with patch.dict("os.environ", {"OPENAI_BENCH_ROUTER_MODEL": "test-model"}):
            mapped = await route(http, "frequency and peak to peak on channel one please mate", state=state)
        self.assertEqual(mapped, Plan(tuple(commands)))
        sent = http.post.call_args.kwargs["json"]
        self.assertEqual(json.loads(sent["input"])["bench_state"], state)
        self.assertIn("commands", sent["text"]["format"]["schema"]["required"])


if __name__ == "__main__":
    unittest.main()
