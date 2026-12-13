"""Every scope control by voice, the generator sync to scope EXT TRIG setup, and plugging the scope in."""
from decimal import Decimal
from types import SimpleNamespace
import unittest

from bench.captures import scope_png
from bench.desk import Desk
from bench.hotplug import HardwareWatch
from bench.instruments import Bench, Journal
from bench.intent import parse
from bench.learning import profile_role
from bench.routing import CANONICAL, selection


class ScopePhraseTests(unittest.TestCase):
    def assertParses(self, text, kind, target=None, value=None, channel=None, focus=None):
        intent = parse(text, focus)
        self.assertEqual((intent.kind, intent.target), (kind, target), text)
        if value is not None:
            self.assertEqual(intent.value, value, text)
        if channel is not None:
            self.assertEqual(intent.channel, channel, text)

    def test_trigger_phrases(self):
        self.assertParses("set the trigger level to 1.5 volts", "scope_set", "trigger_level", Decimal("1.5"))
        self.assertParses("trigger level 500 millivolts", "scope_set", "trigger_level", Decimal("0.5"))
        self.assertParses("trigger on channel 2", "scope_set", "trigger_source", "CHAN2")
        self.assertParses("use external trigger", "scope_set", "trigger_source", "EXT")
        self.assertParses("falling edge trigger", "scope_set", "trigger_slope", "NEG")
        self.assertParses("set trigger mode to normal", "scope_set", "trigger_sweep", "NORM")
        self.assertParses("set trigger mode to edge", "scope_set", "trigger_type", "EDGE")
        self.assertParses("turn on hf reject", "scope_set", "hf_reject", "1")
        self.assertParses("force trigger", "scope_action", "force")

    def test_channel_and_timebase_phrases(self):
        self.assertParses("set channel one scale to 200 millivolts per division", "scope_set", "scale", Decimal("0.2"), 1)
        self.assertParses("2 milliseconds per division", "scope_set", "timebase", Decimal("0.002"))
        self.assertParses("ac coupling on channel 1", "scope_set", "coupling", "AC", 1)
        self.assertParses("set channel 1 probe to 10x", "scope_set", "probe", Decimal(10), 1)
        self.assertParses("set channel 2 offset to minus 1 volt", "scope_set", "offset", Decimal(-1), 2, focus="scope")
        self.assertParses("turn on channel 2", "scope_set", "display", "1", 2, focus="scope")
        self.assertParses("show channel 4", "scope_set", "display", "1", 4)
        self.assertParses("enable bandwidth limit on channel 1", "scope_set", "bwlimit", "1", 1)

    def test_acquisition_math_and_actions(self):
        self.assertParses("turn on averaging", "scope_set", "acquire", "AVER")
        self.assertParses("set averages to 64", "scope_set", "averages", Decimal(64))
        self.assertParses("show the fft", "scope_set", "math", "FFT")
        self.assertParses("roll mode", "scope_set", "time_mode", "ROLL")
        self.assertParses("autoscale", "scope_action", "autoscale")
        self.assertParses("single shot", "scope_action", "single")
        self.assertParses("clear measurements", "scope_action", "clear_measurements")
        self.assertParses("stop", "scope_action", "stop", focus="scope")

    def test_measurements(self):
        self.assertParses("add rise time measurement on channel 2", "scope_measure_add", None, "rise", 2)
        self.assertParses("what is the peak to peak on channel 2", "scope", None, "vpp", 2)
        self.assertParses("measure frequency on channel 2", "scope", None, "frequency", 2)
        self.assertParses("what's the phase between channel 1 and channel 2", "scope", "2", "phase", 1)
        self.assertParses("scope settings", "scope_settings")

    def test_generator_phrases(self):
        self.assertParses("turn on the generator", "gen_on")
        self.assertParses("enable the waveform generator", "gen_on")
        self.assertParses("kill the generator", "gen_off")
        self.assertParses("turn on generator sync", "gen_sync", None, "ON")
        self.assertParses("trigger the scope from the generator", "ext_trigger_setup")
        self.assertParses("connect the generator to the scope external trigger", "ext_trigger_setup")

    def test_other_instruments_are_not_taken_by_the_scope(self):
        self.assertEqual(parse("read the multimeter").kind, "dmm")
        self.assertEqual(parse("turn on the supply").kind, "on")
        self.assertEqual(parse("set generator frequency to 1 khz").kind, "frequency")
        self.assertEqual(parse("turn on channel 2").kind, "help")
        self.assertEqual(parse("run").kind, "help")

    def test_router_commands_all_parse_and_scope_changes_are_selectable(self):
        self.assertFalse([line for line in CANONICAL.strip().splitlines() if parse(line).kind == "help"])
        chosen = selection({"command": "Set scope trigger level to 0.05 volts", "topics": []},
                           "drop the trigger to fifty millivolts", {})
        self.assertEqual(chosen, "Set scope trigger level to 0.05 volts")
        self.assertEqual(selection({"command": "Read scope settings", "topics": []}, "how's the scope set up", {}),
                         "Read scope settings")


class ScopeBenchTests(unittest.TestCase):
    def setUp(self):
        self.bench = Bench(Journal())
        self.desk = Desk(self.bench)
        self.scope = self.bench.resources["scope"]
        self.generator = self.bench.resources["generator"]

    def say(self, text):
        return self.desk.handle("owner", text, self.desk.token_for("owner"))

    def test_scope_changes_run_right_away_and_report_the_readback(self):
        self.assertEqual(self.say("set the trigger level to 1.5 volts").text, "Scope trigger level is 1.5 volts.")
        self.assertEqual(self.scope.values[":TRIG:EDGE:LEV"], "1.5")
        self.assertEqual(self.say("trigger on channel 2").text, "The scope triggers on channel 2.")
        self.assertEqual(self.say("falling edge trigger").text, "Scope trigger slope is falling.")
        self.assertEqual(self.say("turn on channel 3").text, "Channel 3 is on.")
        self.assertEqual(self.say("set channel 3 to ac coupling").text, "Channel 3 coupling is AC.")
        self.assertIn("100 microseconds per division", self.say("set the timebase to 100 microseconds").text)
        self.assertEqual(self.say("turn on averaging").text, "Scope acquisition mode is averaging.")
        self.assertEqual(self.say("stop").text, "The scope is stopped. The last capture stays on screen.")
        self.assertFalse(self.scope.running)

    def test_old_scope_errors_are_not_blamed_on_a_new_change(self):
        self.scope.errors += ['-113,"Undefined header"', '-420,"Query UNTERMINATED"']
        self.assertEqual(self.say("set the trigger level to 1 volt").text, "Scope trigger level is 1 volts.")

    def test_out_of_range_and_missing_channels(self):
        self.assertIn("Use a vertical scale", self.say("set channel 1 scale to 500 volts per division").text)
        self.bench.profiles["scope"]["channels"] = 2
        self.assertIn("channels 1 to 2", self.say("turn on channel 4").text)

    def test_measurements_read_and_add(self):
        self.say("set generator frequency to 2 kHz")
        self.say("yes")
        self.say("generator output on")
        self.say("yes")
        self.assertIn("2 kilohertz frequency on channel 1", self.say("measure frequency on channel 1").text)
        self.assertIn("50 percent duty cycle", self.say("what's the duty cycle").text)
        self.assertIn("rise time on channel 1", self.say("what's the rise time on channel 1").text)
        self.assertEqual(self.say("add rise time measurement").text, "The scope now shows rise time on channel 1.")
        self.assertEqual(self.scope.measurements, [("RIS", "CHAN1")])
        self.assertIn("can't measure frequency on channel 3", self.say("measure frequency on channel 3").text)

    def test_autoscale_and_default_setup_ask_first(self):
        proposal = self.say("autoscale")
        self.assertIsNotNone(proposal.token)
        self.assertIn("Autoscale the scope", proposal.text)
        self.assertEqual(self.say("yes").text, "Autoscale done.")
        self.scope.values[":TRIG:EDGE:LEV"] = "2"
        self.assertIsNotNone(self.say("default setup").token)
        self.say("yes")
        self.assertEqual(self.scope.values[":TRIG:EDGE:LEV"], "0")

    def test_generator_sync_drives_scope_external_trigger(self):
        proposal = self.say("trigger the scope from the generator")
        self.assertIsNotNone(proposal.token)
        self.assertIn("sync output", proposal.text)
        self.assertEqual(self.generator.values["OUTP:SYNC"], "0")
        done = self.say("yes").text
        self.assertIn("EXT TRIG", done)
        self.assertEqual(self.generator.values["OUTP:SYNC"], "1")
        self.assertEqual((self.scope.values[":TRIG:EDGE:SOUR"], self.scope.values[":TRIG:EDGE:SLOP"]), ("EXT", "POS"))
        self.assertEqual(self.say("set trigger mode to normal").text, "Scope trigger mode is normal.")
        self.say("generator output on")
        self.say("yes")
        self.assertIn("1 kilohertz frequency", self.say("measure frequency on channel 1").text)
        self.assertEqual(self.say("turn off generator sync").text, "Generator sync output is off.")
        self.assertIn("can't measure", self.say("measure frequency on channel 1").text)

    def test_scope_settings_summary(self):
        text = self.say("what are the scope settings").text
        self.assertIn("Timebase 1 millisecond", text)
        self.assertIn("Channel 1 on", text)

    def test_capabilities_list_scope_controls(self):
        self.assertIn("trigger source", self.say("what can you do with the oscilloscope").text)


class GeneratorEnableTests(unittest.TestCase):
    def test_voice_enable_allows_fast_signals_with_offset(self):
        bench = Bench(Journal())
        desk = Desk(bench)
        say = lambda text: desk.handle("owner", text, desk.token_for("owner"))
        for text in ("set generator frequency to 100 kHz", "set generator offset to 2.3 volts"):
            self.assertIsNotNone(say(text).token, text)
            say("yes")
        proposal = say("turn on the generator")
        self.assertIn("100 kilohertz", proposal.text)
        self.assertIn("Generator channel 1", say("yes").text)
        self.assertEqual(bench.resources["generator"].values["OUTP1"], "1")
        self.assertEqual(say("kill the generator").text, "Generator channel 1 output is off.")

    def test_profile_limits_still_apply(self):
        bench = Bench(Journal())
        bench.profiles["generator"]["max_output_peak_volts"] = 1
        bench.resources["generator"].values["SOUR1:VOLT:OFFS"] = "2"
        desk = Desk(bench)
        self.assertIn("allows plus or minus 1 volts", desk.handle("owner", "turn on the generator", None).text)
        bench.profiles["generator"]["allow_output"] = False
        self.assertIn("allow_output = true", desk.handle("owner", "turn on the generator", None).text)


class ScopeConnectionTests(unittest.TestCase):
    def test_infiniivision_identity_gets_the_scope_role(self):
        self.assertEqual(profile_role("KEYSIGHT TECHNOLOGIES,MSO-X 2014A,MY00000004,02.43.2018020635"), "scope")
        self.assertEqual(profile_role("AGILENT TECHNOLOGIES,DSO-X 3024A,MY1234,02.00"), "scope")
        self.assertEqual(profile_role("TEKTRONIX,TDS 340,0,CF:91.1CT"), "scope")

    def test_missing_scope_says_plug_it_in(self):
        watch = SimpleNamespace(bound={}, tools={})
        with self.assertRaisesRegex(Exception, "oscilloscope isn't connected"):
            HardwareWatch.verify(watch, "scope")

    def test_png_screenshot_turns_ink_saver_off_and_back_on(self):
        bench = Bench(Journal())
        png = bench.resources["scope"].screenshot()
        sent = []
        instrument = SimpleNamespace(timeout=5000, read_termination="\n",
                                     query_binary_values=lambda command, **kwargs: sent.append(command) or png)
        bench.hardware = True
        bench.resources["scope"] = instrument
        bench.write = lambda device, text, **kwargs: sent.append(text)
        bench.query = lambda device, text: "1"
        self.assertEqual(scope_png(bench), png)
        self.assertEqual(sent, [":HARD:INKS 0", ":DISP:DATA? PNG,COL", ":HARD:INKS 1"])
        self.assertEqual((instrument.timeout, instrument.read_termination), (5000, "\n"))


class UsbListingTests(unittest.TestCase):
    """Reading a USB serial opens the device; on macOS that cut off the generator every ~15 seconds."""

    def test_each_serial_is_read_once_per_plug_in(self):
        from unittest.mock import patch
        from bench import hotplug

        class Device:
            reads = 0

            def __init__(self, address, product, serial):
                self.bus, self.address, self.idVendor, self.idProduct, self._serial = 1, address, 2391, product, serial

            @property
            def serial_number(self):
                Device.reads += 1
                return self._serial

        generator, scope = Device(5, 11271, "MY00000002"), Device(6, 6040, "MY00000004")
        present = [generator, scope]
        interface = type("Interface", (), {"index": 0})()
        hotplug.USB_SERIALS.clear()
        with patch("pyvisa_py.protocols.usbtmc.find_tmc_devices", lambda: list(present)), \
                patch("pyvisa_py.protocols.usbutil.find_interfaces", lambda *a, **k: [interface]):
            first = hotplug.pyvisa_py_usb_resources()
            for _ in range(5):
                self.assertEqual(hotplug.pyvisa_py_usb_resources(), first)
            self.assertEqual(Device.reads, 2)
            self.assertIn("USB0::2391::11271::MY00000002::0::INSTR", first)
            present.remove(generator)          # unplugged
            self.assertEqual(hotplug.pyvisa_py_usb_resources(), ["USB0::2391::6040::MY00000004::0::INSTR"])
            present.append(Device(9, 11271, "MY00000002"))   # plugged back in at a new address
            self.assertEqual(len(hotplug.pyvisa_py_usb_resources()), 2)
            self.assertEqual(Device.reads, 3)
        hotplug.USB_SERIALS.clear()


if __name__ == "__main__":
    unittest.main()
