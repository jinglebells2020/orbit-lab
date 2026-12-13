"""Simulated instruments respond to the same instrument commands as the USB drivers."""
from decimal import Decimal
import io
import math

from .scpi import BenchError

NO_ERROR = '0,"No error"'


class SimGenerator:
    def __init__(self):
        self.values = {"OUTP1": "0", "SOUR1:FREQ": "1000", "SOUR1:FUNC": "SIN",
                       "SOUR1:VOLT:UNIT": "VPP", "SOUR1:VOLT": "1",
                       "SOUR1:VOLT:OFFS": "0", "OUTP1:LOAD": "INF",
                       "OUTP:SYNC": "0", "OUTP:SYNC:SOUR": "CH1",
                       "SOUR1:FUNC:SQU:DCYC": "50", "SOUR1:FUNC:PULS:WIDT": "0.0001", "SOUR1:FUNC:RAMP:SYMM": "100",
                       "SOUR1:PHAS": "0", "OUTP1:POL": "NORM", "SOUR1:BURS:STAT": "0", "SOUR1:BURS:NCYC": "1",
                       "SOUR1:BURS:INT:PER": "0.01", "SOUR1:BURS:MODE": "TRIG", "SOUR1:SWE:STAT": "0",
                       "SOUR1:FREQ:STAR": "100", "SOUR1:FREQ:STOP": "1000", "SOUR1:SWE:TIME": "1", "SOUR1:SWE:SPAC": "LIN",
                       "TRIG1:SOUR": "IMM", "FORM:BORD": "NORM"}
        for key, value in list(self.values.items()):
            if key.startswith(("SOUR1:", "OUTP1")):
                self.values[key.replace("SOUR1:", "SOUR2:").replace("OUTP1", "OUTP2")] = value
        for ch in (1, 2):
            self.values.update({f"SOUR{ch}:FUNC:ARB": "", f"SOUR{ch}:FUNC:ARB:SRAT": "40000", f"SOUR{ch}:FUNC:ARB:FILT": "NORM",
                                f"SOUR{ch}:VOLT:RANG:AUTO": "1"})
        self.arbs = {1: {}, 2: {}}
        self.memory = 1_000_000
        self.synced = 0
        self.triggers = 0

    def query(self, command):
        if command == "SYST:ERR?":
            return NO_ERROR
        if command == "*OPC?":
            return "1"
        if command == "SOUR1:FREQ:MODE?":
            return "SWE" if self.values["SOUR1:SWE:STAT"] == "1" else "CW"
        key = command.removesuffix("?")
        if key in {"SOUR1:VOLT:HIGH", "SOUR1:VOLT:LOW"}:
            amplitude, offset = Decimal(self.values["SOUR1:VOLT"]), Decimal(self.values["SOUR1:VOLT:OFFS"])
            return str(offset + amplitude / 2 if key.endswith("HIGH") else offset - amplitude / 2)
        if command.endswith(":STAT?") and key not in self.values:
            return "0"
        if key.endswith(":DATA:VOL:FREE"):
            ch = int(key[4])
            return str(self.memory - sum(len(points) for points in self.arbs[ch].values()))
        return self.values[key]

    def write_binary_values(self, header, values, datatype="h", is_big_endian=False):
        key, name = header.rstrip(",").split()
        if datatype != "h" or not key.endswith(":DATA:ARB:DAC") or self.values["FORM:BORD"] != "SWAP" and not is_big_endian:
            raise BenchError("Unexpected simulated waveform upload.")
        if len(values) > self.memory or any(not -32767 <= v <= 32767 for v in values):
            raise BenchError("Simulated waveform out of range.")
        self.arbs[int(key[4])][name] = list(values)

    def write(self, command):
        if command == "*CLS":
            return
        if command == "TRIG1":
            self.triggers += 1
            return
        if command.endswith(":DATA:VOL:CLE"):
            self.arbs[int(command[4])] = {}
            return
        if command == "SOUR1:FUNC:ARB:SYNC":
            self.synced += 1
            return
        key, value = command.split()
        if key.endswith(":FUNC:ARB") and value not in self.arbs[int(key[4])]:
            raise BenchError("No such simulated waveform.")
        if key in {"SOUR1:VOLT:HIGH", "SOUR1:VOLT:LOW"}:
            amplitude, offset = Decimal(self.values["SOUR1:VOLT"]), Decimal(self.values["SOUR1:VOLT:OFFS"])
            high, low = offset + amplitude / 2, offset - amplitude / 2
            high, low = (Decimal(value), low) if key.endswith("HIGH") else (high, Decimal(value))
            self.values["SOUR1:VOLT"], self.values["SOUR1:VOLT:OFFS"] = str(high - low), str((high + low) / 2)
            return
        if key not in self.values:
            raise BenchError("Unknown simulated generator command.")
        self.values[key] = {"ON": "1", "OFF": "0"}.get(value, value)

    def screenshot(self):
        from PIL import Image, ImageDraw

        image = Image.new("RGB", (640, 360), "#151a15")
        draw = ImageDraw.Draw(image)
        draw.text((28, 22), "33500B / SIMULATED FRONT PANEL", fill="#d1f579", font_size=18)
        draw.text((28, 80), f"CH1 {self.values['SOUR1:FUNC']}  {'OUTPUT ON' if self.values['OUTP1'] == '1' else 'OUTPUT OFF'}",
                  fill="white", font_size=22)
        for y, (label, setting, unit) in enumerate((
            ("Frequency", "SOUR1:FREQ", "Hz"), ("Amplitude", "SOUR1:VOLT", "Vpp"),
            ("Offset", "SOUR1:VOLT:OFFS", "V"), ("Load", "OUTP1:LOAD", ""),
        ), 1):
            draw.text((28, 80 + y * 48), f"{label}:  {self.values[setting]} {unit}", fill="#e1ecd6", font_size=19)
        output = io.BytesIO()
        image.save(output, "PNG")
        return output.getvalue()


class SimDMM:
    def __init__(self, supply):
        self.supply = supply
        self.mode = "VOLT:DC"

    def query(self, command):
        if command == "CONF?":
            return f'"{self.mode} +1E+1,+1E-6"'
        if command == "SYST:ERR?":
            return NO_ERROR
        value = {
            "VOLT:DC": self.supply.query("MEAS:VOLT?"), "VOLT:AC": "0",
            "RES": "250", "FREQ": "0", "CURR:DC": self.supply.query("MEAS:CURR?"), "CURR:AC": "0",
        }
        return value[self.mode]

    def write(self, command):
        self.mode = command.removeprefix("CONF:")


class SimTekScope:
    def __init__(self, generator, supply):
        self.generator = generator
        self.supply = supply
        self.values = {"HORIZONTAL:MAIN:SCALE": "0.001", "TRIGGER:MAIN:LEVEL": "0",
                       "CH1:SCALE": "0.5", "CH2:SCALE": "1", "CH1:COUPLING": "DC", "CH2:COUPLING": "DC",
                       "ACQUIRE:STATE": "RUN", "MEASUREMENT:IMMED:SOURCE": "CH1", "MEASUREMENT:IMMED:TYPE": "FREQUENCY",
                       "HARDCOPY:PORT": "GPIB", "HARDCOPY:FORMAT": "BMP"}

    def query(self, command):
        if command == "*IDN?":
            return "TEKTRONIX,TDS340,0,SIM"
        if command == "MEASUREMENT:IMMED:VALUE?":
            return self.measure()
        return self.values[command.removesuffix("?")]

    def write(self, command):
        key, value = command.split()
        if key not in self.values:
            raise BenchError("Unknown simulated scope command.")
        self.values[key] = value

    def measure(self):
        setting = self.values["MEASUREMENT:IMMED:TYPE"]
        if self.values["MEASUREMENT:IMMED:SOURCE"] == "CH2":
            if setting in {"MEAN", "CRMS"}:
                return self.supply.query("MEAS:VOLT?")
            return "0" if setting == "PK2PK" else "9.9E37"
        if self.generator.query("OUTP1?") != "1":
            return "9.9E37"
        amplitude = Decimal(self.generator.query("SOUR1:VOLT?"))
        frequency = Decimal(self.generator.query("SOUR1:FREQ?"))
        offset = Decimal(self.generator.query("SOUR1:VOLT:OFFS?"))
        return str({"FREQUENCY": frequency, "PERIOD": 1 / frequency, "PK2PK": amplitude,
                    "CRMS": amplitude / Decimal("2.828427"), "MEAN": offset}[setting])

    def screenshot(self):
        from PIL import Image, ImageDraw

        image = Image.new("RGB", (640, 400), "#121912")
        draw = ImageDraw.Draw(image)
        draw.text((24, 19), "TDS 340 / SIMULATED HARD COPY", fill="#c4ef78")
        for x in range(30, 611, 58):
            draw.line((x, 56, x, 342), fill="#364336")
        for y in range(56, 343, 36):
            draw.line((30, y, 610, y), fill="#364336")
        active = self.generator.query("OUTP1?") == "1"
        amplitude = min(130, float(self.generator.query("SOUR1:VOLT?")) * 52) if active else 0
        cycles = 10 * float(self.values["HORIZONTAL:MAIN:SCALE"]) * float(self.generator.query("SOUR1:FREQ?"))
        wave = self.generator.query("SOUR1:FUNC?")
        points = []
        for x in range(30, 611):
            phase = (x - 30) / 580 * cycles % 1
            height = {"SIN": math.sin(2 * math.pi * phase), "SQU": 1 if phase < .5 else -1,
                      "RAMP": 2 * phase - 1, "TRI": 1 - 4 * abs(phase - .5)}[wave]
            points.append((x, 199 - amplitude * height))
        draw.line(points, fill="#cef873", width=2)
        draw.text((30, 365), f"CH1  {self.values['CH1:SCALE']} V/div   TIME  {self.values['HORIZONTAL:MAIN:SCALE']} s/div",
                  fill="#bcceaf")
        result = io.BytesIO()
        image.save(result, "BMP")
        return result.getvalue()


def scientific(value):
    return f"{float(value):+.5E}"


class SimScope:
    """An MSO-X 2014A that answers the InfiniiVision commands Bench Partner sends.

    Channel 1 sees generator output 1. Channel 2 sees the supply output. The EXT TRIG input sees the generator Sync connector.
    With dut_cutoff set, channel 3 sees generator output 1 through an RC low-pass filter with that corner frequency.
    Every input is a 1 megohm input on a plain 1x cable, so a 50 ohm generator setting doubles and the probe setting scales.
    """

    MODEL = "MSO-X 2014A"
    CHOICES = {":TIM:MODE": {"MAIN", "ROLL", "XY", "WIND"}, ":TRIG:EDGE:SOUR": {"CHAN1", "CHAN2", "CHAN3", "CHAN4", "EXT", "LINE", "WGEN"},
               ":TRIG:EDGE:SLOP": {"POS", "NEG", "EITH", "ALT"}, ":TRIG:SWE": {"AUTO", "NORM"},
               ":TRIG:MODE": {"EDGE", "GLIT", "PATT", "TV"}, ":TRIG:EDGE:COUP": {"AC", "DC", "LFR"},
               ":ACQ:TYPE": {"NORM", "AVER", "HRES", "PEAK"}, ":FUNC:OPER": {"ADD", "SUBT", "MULT", "FFT"},
               ":WGEN:FUNC": {"SIN", "SQU", "RAMP", "PULS", "NOIS", "DC"}, ":WGEN:OUTP:LOAD": {"ONEM", "FIFT"}}
    NUMBERS = {":TIM:SCAL": ("1e-9", "50"), ":TIM:POS": ("-500", "500"), ":TRIG:EDGE:LEV": ("-100", "100"),
               ":TRIG:HOLD": ("40e-9", "10"), ":ACQ:COUN": ("2", "65536"),
               ":WGEN:FREQ": ("0.1", "20e6"), ":WGEN:VOLT": ("0.02", "10"), ":WGEN:VOLT:OFFS": ("-5", "5"),
               ":WGEN:FUNC:SQU:DCYC": ("20", "80")}

    def __init__(self, generator, supply):
        self.generator = generator
        self.supply = supply
        self.errors = []
        self.measurements = []
        self.running = True
        self.dut_cutoff = None
        self.ext_cable = True          # False: nothing reaches EXT TRIG
        self.wavegen = True            # False: a scope without the WAVEGEN license
        self.preset()

    def preset(self):
        self.values = {":TIM:SCAL": "1e-3", ":TIM:POS": "0", ":TIM:MODE": "MAIN",
                       ":TRIG:EDGE:SOUR": "CHAN1", ":TRIG:EDGE:LEV": "0", ":TRIG:EDGE:SLOP": "POS", ":TRIG:SWE": "AUTO",
                       ":TRIG:MODE": "EDGE", ":TRIG:EDGE:COUP": "DC", ":TRIG:HFR": "0", ":TRIG:NREJ": "0", ":TRIG:HOLD": "40e-9",
                       ":ACQ:TYPE": "NORM", ":ACQ:COUN": "8", ":FUNC:DISP": "0", ":FUNC:OPER": "ADD", ":HARD:INKS": "1",
                       ":EXT:PROB": "10", ":WGEN:FUNC": "SIN", ":WGEN:FREQ": "1000", ":WGEN:VOLT": "0.5",
                       ":WGEN:VOLT:OFFS": "0", ":WGEN:FUNC:SQU:DCYC": "50", ":WGEN:OUTP": "0", ":WGEN:OUTP:LOAD": "ONEM"}
        for channel in range(1, 5):
            self.values.update({f":CHAN{channel}:DISP": "1" if channel == 1 else "0", f":CHAN{channel}:SCAL": "1",
                                f":CHAN{channel}:OFFS": "0", f":CHAN{channel}:COUP": "DC", f":CHAN{channel}:PROB": "1",
                                f":CHAN{channel}:BWL": "0", f":CHAN{channel}:INV": "0"})
        self.measurements = []
        self.running = True

    def query(self, command):
        if command == "*IDN?":
            return f"KEYSIGHT TECHNOLOGIES,{self.MODEL},MY00000SIM,02.50.2019022736"
        if command == "*OPC?":
            return "1"
        if command == "*OPT?":
            return "0,0,0,0,0,0,0,0,0,0,MSO,0,0,0" + (",WAVEGEN" if self.wavegen else ",0")
        if command.startswith(":WGEN") and not self.wavegen:
            self.errors.append('-113,"Undefined header"')
            return "0"
        if command == ":SYST:ERR?":
            return self.errors.pop(0) if self.errors else '+0,"No error"'
        if command == ":OPER:COND?":
            return "+8" if self.running else "+0"
        if command == ":TER?":
            return "+1" if self.triggered() else "+0"
        if command.startswith(":MEAS:"):
            item, _, sources = command.removeprefix(":MEAS:").partition("? ")
            return scientific(self.measure(item, sources.split(",")))
        key = command.removesuffix("?")
        if key not in self.values:
            self.errors.append('-113,"Undefined header"')
            return "0"
        value = self.values[key]
        if key in self.CHOICES or not value.lstrip("+-").replace(".", "", 1).replace("e-", "", 1).isdigit():
            return value
        if value in {"0", "1"} and (key.endswith((":DISP", ":BWL", ":INV", ":HFR", ":NREJ", ":INKS", ":WGEN:OUTP"))):
            return value
        return scientific(value)

    def write(self, command):
        header, _, argument = command.partition(" ")
        actions = {":RUN": lambda: setattr(self, "running", True), ":STOP": lambda: setattr(self, "running", False),
                   ":SING": lambda: setattr(self, "running", not self.triggered()), ":TRIG:FORC": lambda: None, ":AUT": self.autoscale,
                   ":SYST:PRES": self.preset, ":DISP:CLE": lambda: None, ":MEAS:CLE": self.measurements.clear,
                   "*CLS": self.errors.clear}
        if header in actions and not argument:
            actions[header]()
            return
        if header.startswith(":MEAS:") and argument:
            self.measurements = (self.measurements + [(header.removeprefix(":MEAS:"), argument)])[-4:]
            return
        if header not in self.values or (header.startswith(":WGEN") and not self.wavegen):
            self.errors.append('-113,"Undefined header"')
            return
        if header in self.CHOICES:
            token = argument.upper()
            match = token if token in self.CHOICES[header] else next(
                (choice for choice in self.CHOICES[header] if len(token) >= 3 and choice.startswith(token[:4])), None)
            if match is None:
                self.errors.append('-224,"Illegal parameter value"')
                return
            self.values[header] = match
            return
        if header.endswith((":DISP", ":BWL", ":INV", ":HFR", ":NREJ", ":INKS", ":WGEN:OUTP")):
            self.values[header] = "1" if argument.upper() in {"1", "ON"} else "0"
            return
        if header.endswith(":COUP"):
            if argument.upper() not in {"AC", "DC"}:
                self.errors.append('-224,"Illegal parameter value"')
                return
            self.values[header] = argument.upper()
            return
        try:
            value = Decimal(argument)
        except Exception:
            self.errors.append('-224,"Illegal parameter value"')
            return
        low, high = self.NUMBERS.get(header, ("-1e6", "1e6"))
        if header.endswith(":SCAL") and header.startswith(":CHAN"):
            low, high = "1e-3", "5"
        if header.endswith(":PROB"):
            low, high = "0.1", "10000"
        value = min(max(value, Decimal(low)), Decimal(high))
        self.values[header] = str(value)

    def autoscale(self):
        self.values[":CHAN1:DISP"] = "1"
        if self.generator.query("OUTP1?") == "1":
            frequency = Decimal(self.generator.query("SOUR1:FREQ?"))
            self.values[":TIM:SCAL"] = str((1 / frequency / 4).normalize())
            self.values[":CHAN1:SCAL"] = str(max(Decimal("0.001"), Decimal(self.generator.query("SOUR1:VOLT?")) / 6))
        self.values[":TRIG:EDGE:SOUR"] = "CHAN1"
        self.running = True

    def signal(self, channel):
        """(shape, frequency, amplitude, offset) seen at a channel, or None for no signal."""
        if channel in {"CHAN1", "CHAN3"} and self.generator.query("OUTP1?") == "1":
            if channel == "CHAN3" and not self.dut_cutoff:
                return None
            double = Decimal(2) if self.generator.query("OUTP1:LOAD?") != "INF" else Decimal(1)
            frequency = Decimal(self.generator.query("SOUR1:FREQ?"))
            amplitude = Decimal(self.generator.query("SOUR1:VOLT?")) * double
            if channel == "CHAN3":
                amplitude /= (1 + (frequency / Decimal(self.dut_cutoff)) ** 2).sqrt()
            return (self.generator.query("SOUR1:FUNC?"), frequency, amplitude,
                    Decimal(self.generator.query("SOUR1:VOLT:OFFS?")) * double)
        if channel == "CHAN2":
            return ("DC", Decimal(0), Decimal(0), Decimal(self.supply.query("MEAS:VOLT?")))
        return None

    def triggered(self):
        source, sweep = self.values[":TRIG:EDGE:SOUR"], self.values[":TRIG:SWE"]
        if source == "EXT":
            edges = self.ext_cable and self.generator.query("OUTP:SYNC?") == "1" and self.generator.query("OUTP1?") == "1"
            return edges and Decimal(self.values[":TRIG:EDGE:LEV"]) < Decimal("3.3") or sweep == "AUTO"
        return True

    def measure(self, item, sources):
        channels = [source for source in sources if source.startswith("CHAN")]
        if not channels or not self.triggered():
            return NO_RESULT
        first = self.signal(channels[0])
        if first is None or self.values.get(f":{channels[0]}:DISP") != "1" and item not in {"PHAS", "DEL"}:
            return NO_RESULT
        shape, frequency, amplitude, offset = first
        if item in {"PHAS", "DEL"}:
            second = self.signal(channels[1]) if len(channels) > 1 else None
            if second is None or shape == "DC" or second[0] == "DC":
                return NO_RESULT
            degrees = lambda name: (-math.degrees(math.atan(float(frequency) / float(self.dut_cutoff)))
                                    if name == "CHAN3" and self.dut_cutoff else 0.0)
            return Decimal(f"{degrees(channels[0]) - degrees(channels[1]):.3f}") if item == "PHAS" else Decimal(0)
        if item in {"FREQ", "PER", "DUTY", "PWID", "NWID"} and Decimal(self.values[":TIM:SCAL"]) * 10 < 1 / frequency:
            return NO_RESULT           # less than one period on screen: the real scope can't time it either
        probe = Decimal(self.values.get(f":{channels[0]}:PROB", "1"))
        amplitude, offset = amplitude * probe, offset * probe
        # The screen holds 8 divisions; a trace far beyond them reads as clipped.
        scale = Decimal(self.values.get(f":{channels[0]}:SCAL", "1"))
        if item in {"VPP", "VAMP"} and amplitude > scale * 10:
            return NO_RESULT
        if shape == "DC":
            return {"VAV": offset, "VRMS": abs(offset), "VMAX": offset, "VMIN": offset, "VTOP": offset, "VBAS": offset,
                    "VPP": Decimal(0), "VAMP": Decimal(0)}.get(item, NO_RESULT)
        half = amplitude / 2
        peak_rms = {"SIN": half / Decimal(2).sqrt(), "SQU": half, "RAMP": half / Decimal(3).sqrt(), "TRI": half / Decimal(3).sqrt()}
        rise = {"SIN": Decimal("0.2952") / frequency, "SQU": Decimal("8.4e-9")}.get(shape, Decimal("0.4") / frequency)
        return {
            "FREQ": frequency, "PER": 1 / frequency, "VPP": amplitude, "VAMP": amplitude, "VMAX": offset + half,
            "VMIN": offset - half, "VTOP": offset + half, "VBAS": offset - half, "VAV": offset,
            "VRMS": (offset ** 2 + peak_rms.get(shape, half) ** 2).sqrt(), "RIS": rise, "FALL": rise,
            "DUTY": Decimal(50), "PWID": 1 / frequency / 2, "NWID": 1 / frequency / 2,
            "OVER": Decimal(0), "PRES": Decimal(0),
        }.get(item, NO_RESULT)

    def screenshot(self):
        from PIL import Image, ImageDraw

        width, height, left, top, grid_w, grid_h = 800, 480, 40, 40, 700, 400
        image = Image.new("RGB", (width, height), "#0b0d0c")
        draw = ImageDraw.Draw(image)
        draw.text((left, 12), f"{self.MODEL} / SIMULATED SCREEN", fill="#f2c94c", font_size=16)
        for column in range(11):
            x = left + column * grid_w // 10
            draw.line((x, top, x, top + grid_h), fill="#2b302d")
        for row in range(9):
            y = top + row * grid_h // 8
            draw.line((left, y, left + grid_w, y), fill="#2b302d")
        middle = top + grid_h / 2
        timebase = float(self.values[":TIM:SCAL"])
        colors = {"CHAN1": "#f5e663", "CHAN2": "#5fd068"}
        for channel, color in colors.items():
            number = channel[-1]
            signal = self.signal(channel)
            if self.values[f":CHAN{number}:DISP"] != "1" or signal is None:
                continue
            shape, frequency, amplitude, offset = signal
            scale = float(self.values[f":CHAN{number}:SCAL"]) or 1
            division = grid_h / 8
            points = []
            for x in range(left, left + grid_w + 1):
                phase = ((x - left) / grid_w * 10 * timebase * float(frequency)) % 1 if shape != "DC" else 0
                level = {"SIN": math.sin(2 * math.pi * phase), "SQU": 1 if phase < .5 else -1, "RAMP": 2 * phase - 1,
                         "TRI": 1 - 4 * abs(phase - .5)}.get(shape, 0) * float(amplitude) / 2 + float(offset)
                points.append((x, max(top, min(top + grid_h, middle - level / scale * division))))
            draw.line(points, fill=color, width=2)
        trigger = self.values[":TRIG:EDGE:SOUR"].replace("CHAN", "CH")
        status = "Run" if self.running else "Stop"
        draw.text((left, top + grid_h + 12),
                  f"1  {float(self.values[':CHAN1:SCAL']):g} V/   2  {float(self.values[':CHAN2:SCAL']):g} V/   "
                  f"{timebase:g} s/   {status}   Trig {trigger} {float(self.values[':TRIG:EDGE:LEV']):g} V",
                  fill="#d9dfda", font_size=15)
        result = io.BytesIO()
        image.save(result, "PNG")
        return result.getvalue()


NO_RESULT = Decimal("9.9E37")
