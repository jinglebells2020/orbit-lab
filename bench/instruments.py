"""Bounded instrument drivers and a simulated bench using the same SCPI paths."""
from array import array
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import sys
from threading import Lock, RLock, local
import tomllib

from .captures import Captures, generator_image, scope_bitmap, scope_png, snapshot_bytes
from .intent import Intent
from .generator import GeneratorControls
from .recipes import Recipes
from .scopeorb import ScopeOrb
from .wavegen import WaveGenControls
from .wiring import Wiring
from .remote import DMM_MODELS, GENERATOR_WRITES, TWO_CHANNEL_MODELS, RemoteInstruments
from .scpi import BenchError, enabled, number
from .scope import ScopeControls, channel_count, is_infiniivision
from .sim import SimDMM, SimGenerator, SimScope

MAX_VOLTS = Decimal("5.00")
MAX_CURRENT = Decimal("0.05")
VOLT_STEP = Decimal("0.01")
# Below this setpoint the supply may change while its output is on. At or above it, output must be off.
LIVE_CHANGE_VOLTS = Decimal("12")


class Journal:
    def __init__(self, path=None):
        self.path = path
        self.rows = deque(maxlen=250)
        self.sequence = 0
        self.lock = Lock()

    def add(self, device, direction, text, reply=None):
        with self.lock:
            self.sequence += 1
            row = {
                "seq": self.sequence,
                "at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                "device": device, "direction": direction, "text": text, "reply": reply,
            }
            if self.path:
                with open(self.path, "a", encoding="utf-8") as stream:
                    stream.write(json.dumps(row, ensure_ascii=False) + "\n")
                    if direction in {"TX", "ACTION", "ERROR"}:
                        stream.flush()
                        os.fsync(stream.fileno())
            self.rows.append(row)

    def contents(self):
        with self.lock:
            return Path(self.path).read_bytes() if self.path and Path(self.path).exists() else b""


class SimSupply:
    def __init__(self):
        self.volts = Decimal("0")
        self.limit = MAX_CURRENT
        self.output = False

    def query(self, command):
        measured = min(self.volts, self.limit * 250) if self.output else Decimal(0)
        return {
            "*IDN?": "Keysight Technologies,E36104A,SIM,1.0",
            "VOLT?": str(self.volts),
            "CURR?": str(self.limit),
            "OUTP?": str(int(self.output)),
            "MEAS:CURR?": str(measured / 250),
            "MEAS:VOLT?": str(measured),
            "SYST:ERR?": '0,"No error"',
        }[command]

    def write(self, command):
        keyword, argument = command.split()
        if keyword == "VOLT":
            self.volts = Decimal(argument)
        elif keyword == "CURR":
            self.limit = Decimal(argument)
        elif keyword == "OUTP":
            self.output = argument == "ON"
        else:
            raise BenchError("Unknown simulated supply command.")



def usbtmc_link(handle):
    """pyvisa-py's USBTMC link under a VISA resource, or None for any other backend (and the simulator)."""
    try:
        link = handle.visalib.sessions[handle.session].interface
    except (AttributeError, KeyError, TypeError):
        return None
    return link if hasattr(link, "usb_send_ep") and hasattr(link, "_btag") else None


class Bench(ScopeControls, GeneratorControls, Recipes, ScopeOrb, WaveGenControls, RemoteInstruments):
    def __init__(self, journal, config=None):
        self.journal = journal
        self.quiet = local()
        persona = (config or {}).get("persona", {})
        self.persona_name = persona.get("name") if isinstance(persona, dict) else None
        self.persona_voice = persona.get("voice") if isinstance(persona, dict) else None
        orb = (config or {}).get("scope_orb", {})
        home = orb.get("home", False) if isinstance(orb, dict) else False
        self.orb_home_enabled = bool(home)              # true, or "cue": the scope is the orb's home screen
        self.orb_cue = home == "cue"                    # "cue": loaded at startup, shown when you say "You there?"
        self.hardware = config is not None
        self.resources = {}
        self.managers = {}
        self.profiles = {}
        self.watch = None
        self.tool_events = deque(maxlen=32)
        self.fault = False
        self.remote_faults = set()
        self.connection_errors = {}
        self.captures = Captures(journal.path)
        self.last_response = None
        self.seen_gain = {}            # scope channel -> (probe setting, load factor, seen/expected) from the last fit
        self.scope_single = False      # we armed a single capture that may still be waiting for its trigger
        self.wiring = Wiring(Path(journal.path).parent / "wiring.json" if journal.path else None)
        self.current = None
        self.current_at = None
        self.measured_voltage = None
        self.stage = None
        if config is None:
            supply = SimSupply()
            generator = SimGenerator()
            self.resources = {"supply": supply, "generator": generator, "dmm": SimDMM(supply),
                              "scope": SimScope(generator, supply)}
            self.profiles = {"dmm": {"unit": "V", "programming": True},
                             "generator": {"channels": 1, "allow_output": True},
                             "scope": {"channel": 1, "channels": 4, "dialect": "infiniivision", "model": SimScope.MODEL}}
            self.limit = MAX_CURRENT
            self.max_volts, self.live_change_volts = MAX_VOLTS, LIVE_CHANGE_VOLTS
        else:
            self.max_volts = number(str(config.get("max_volts", MAX_VOLTS)))
            self.live_change_volts = number(str(config.get("live_change_max_volts", LIVE_CHANGE_VOLTS)))
            if not 0 < self.max_volts <= 100 or not 0 < self.live_change_volts:
                raise BenchError("max_volts must be above 0 and at most 100, and live_change_max_volts above 0.")
            self.limit = number(str(config.get("current_limit", MAX_CURRENT)))
            if not Decimal("0.001") <= self.limit <= MAX_CURRENT or self.limit.quantize(Decimal("0.001")) != self.limit:
                raise BenchError("current_limit must be 0.001 to 0.050 A in 0.001 A increments.")
            try:
                self.open_hardware(config)
            except Exception:
                self.close()
                raise
        if not self.hardware:
            self.refresh()
            for record in self.inventory_records():
                self.tool_events.append({"kind": "connected", "at": datetime.now(timezone.utc).isoformat(),
                                         "id": record["id"], "model": record["model"], "role": record["role"]})

    def open_hardware(self, config):
        try:
            import pyvisa
        except ImportError as exc:
            raise BenchError("Could not load PyVISA. Run this command in the bridge environment.\n"
                             "python -m pip install -r requirements-hardware.txt") from exc
        from .hotplug import HardwareWatch

        discovery = config.get("discovery", {})
        backends = {config[role].get("backend", "") for role in ("supply", "generator", "scope", "dmm") if role in config}
        if "backend" in discovery or not backends:
            backends.add(discovery.get("backend", ""))
        for backend in sorted(backends):
            try:
                self.managers[backend] = pyvisa.ResourceManager(backend)
            except Exception as exc:
                raise BenchError(f"VISA backend {backend or 'default'} could not start ({type(exc).__name__}).") from exc
        self.watch = HardwareWatch(self, config, pyvisa)
        self.tool_events = self.watch.events
        self.watch.apply(self.watch.prepare())

    def inventory_records(self):
        if self.watch is not None:
            return self.watch.records()
        names = {"supply": "E36104A", "generator": "Waveform generator",
                 "dmm": "Multimeter", "scope": SimScope.MODEL}
        return [{"id": "sim-" + role, "model": self.profiles.get(role, {}).get("model") or names[role],
                 "vendor": "Simulation", "serial": "", "role": role, "online": True, "driver": "profile",
                 "capabilities": [{"id": "identity", "label": "Instrument identity", "unit": "", "source": "simulator"}]}
                for role in self.resources if role in names]

    def read_learned(self, tool_id, capability_id):
        if self.watch is not None:
            return self.watch.read(tool_id, capability_id)
        for record in self.inventory_records():
            if record["id"] == tool_id and capability_id == "identity":
                return f"This is the simulated {record['model']}."
        raise BenchError("That reading is unavailable for this instrument.")

    def device_generation(self, role):
        return self.watch.version(role) if self.watch and role else 0

    def revalidate(self, role):
        if self.watch is not None:
            self.watch.verify(role)

    def open_device(self, device, resource, profile, pyvisa):
        serial = str(profile.get("serial", "")).strip()
        model = "E36104A" if device == "supply" else str(profile.get("model", "")).strip().upper()
        if not model or (device != "scope" and not serial):
            raise BenchError(f"Configure the expected {device} identity.")
        if device == "generator":
            if not re.fullmatch(r"335(?:09|10|11|12|19|20|21|22)B", model):
                raise BenchError("Use the exact Keysight 33500B generator model.")
            profile["channels"] = 2 if model in TWO_CHANNEL_MODELS else 1
            profile["max_hz"] = Decimal(20_000_000 if model in {"33509B", "33510B", "33511B", "33512B"} else 30_000_000)
        if device == "scope":
            if is_infiniivision(model):
                profile["dialect"] = "infiniivision"
                profile["channels"] = channel_count(model)
            elif self.identity_key(model) in {"TDS340", "TDS340A"}:
                profile["dialect"], profile["channels"] = "tek", 2
            else:
                raise BenchError("Bench Partner drives Keysight InfiniiVision scopes and the Tektronix TDS 340.")
            if type(profile.get("channel", 1)) is not int or not 1 <= profile.get("channel", 1) <= profile["channels"]:
                raise BenchError(f"The scope channel must be 1 to {profile['channels']}.")
        if device == "dmm":
            profile["programming"] = model in DMM_MODELS and profile.get("programming", True) is True
            if not profile["programming"] and profile.get("unit") not in {"V", "A", "ohms", "Hz"}:
                raise BenchError("Set the multimeter unit to V, A, ohms or Hz.")
        backend = profile.get("backend", "")
        if backend not in self.managers:
            self.managers[backend] = pyvisa.ResourceManager(backend)
        instrument = self.managers[backend].open_resource(resource)
        self.resources[device] = instrument
        instrument.timeout = 1800 if device in {"supply", "generator"} else 5000
        instrument.write_termination = "\n"
        instrument.read_termination = "\n"
        if device == "scope" and resource.upper().startswith("ASRL"):
            from pyvisa import constants

            instrument.baud_rate = profile.get("baud_rate", 9600)
            instrument.flow_control = constants.ControlFlow.rts_cts if profile.get("hardware_flow_control", True) else constants.ControlFlow.none
        parts = self.query(device, "*IDN?").split(",")
        if len(parts) < 3 or self.identity_key(parts[1]) != self.identity_key(model):
            raise BenchError(f"The {device} returned an unexpected model.")
        vendor = parts[0].strip().upper()
        if (device in {"supply", "generator"} or profile.get("programming")) and not vendor.startswith(("KEYSIGHT", "AGILENT")):
            raise BenchError(f"The {device} returned an unexpected manufacturer.")
        expected_vendor = ("KEYSIGHT", "AGILENT") if profile.get("dialect") == "infiniivision" else ("TEKTRONIX",)
        if device == "scope" and not vendor.startswith(expected_vendor):
            raise BenchError("The scope returned an unexpected manufacturer.")
        physical_serial = parts[2].strip().removeprefix("SN:")
        if serial and physical_serial.casefold() != serial.casefold():
            raise BenchError(f"The {device} serial does not match its profile.")
        if "allow_output" in profile:
            profile["allow_output"] = profile["allow_output"] is True
        if "allow_lead_sensitive_modes" in profile:
            profile["allow_lead_sensitive_modes"] = profile["allow_lead_sensitive_modes"] is True
        profile["model"] = parts[1].strip()
        self.profiles[device] = profile

    @staticmethod
    def identity_key(value):
        return re.sub(r"[^A-Z0-9]", "", value.upper())

    def close(self):
        for handle in [*self.resources.values(), *self.managers.values()]:
            if callable(getattr(handle, "close", None)):
                try:
                    handle.close()
                except Exception:
                    pass

    def require(self, device):
        if device not in self.resources:
            name = {"dmm": "multimeter", "generator": "waveform generator", "scope": "oscilloscope",
                    "supply": "power supply"}.get(device, device)
            raise BenchError(f"The {name} isn't connected. Plug it in and I'll pick it up within a few seconds.")

    def io_lock(self, device):
        """One lock per instrument: the orb's live loop writes from its own thread."""
        return self.__dict__.setdefault("io_locks", {}).setdefault(device, RLock())

    def live_write(self, device, command):
        """A write the journal doesn't record, for the orb's many small changes a second."""
        with self.io_lock(device):
            self.resources[device].write(command)

    def query(self, device, command):
        self.require(device)
        with self.io_lock(device):
            return self._query(device, command)

    def _query(self, device, command):
        log = not getattr(self.quiet, "on", False)
        if log:
            self.journal.add(device, "TX", command)
        try:
            reply = self.resources[device].query(command).strip()
        except Exception as exc:
            self.journal.add(device, "ERROR", command, type(exc).__name__)
            if not dead_session(exc):
                self.flush(device)     # a late reply must not become the answer to the next question
            if not (dead_session(exc) and self.reopen(device)):
                raise BenchError(f"The {device} did not answer {command}.") from exc
            try:
                reply = self.resources[device].query(command).strip()
            except Exception as again:
                self.journal.add(device, "ERROR", command, type(again).__name__)
                raise BenchError(f"The {device} did not answer {command}.") from again
        if log:
            self.journal.add(device, "RX", command, reply)
        return reply

    def flush(self, device):
        """USBTMC device clear after a timeout: drops the instrument's pending reply and input."""
        clear = getattr(self.resources.get(device), "clear", None)
        if not callable(clear):
            return
        try:
            clear()
            self.journal.add(device, "DEVICE", "cleared after a timeout")
        except Exception:
            pass

    def reopen(self, device):
        """Open a fresh USB session to the same instrument after its session died.

        On macOS a USBTMC session sometimes dies (ValueError, USBError) while the instrument stays
        plugged in. Reopening it, after checking it is still the same serial number, is
        what keeps a conversation going instead of dropping the instrument for a few seconds.
        Settings are re-read before any change runs, so nothing confirmed earlier is applied blind.
        """
        def attribute(handle, name):
            try:
                return getattr(handle, name, None)
            except Exception:       # a closed pyvisa session raises on any attribute
                return None

        old = self.resources.get(device)
        profile = self.profiles.get(device, {})
        resource = str(profile.get("resource") or attribute(old, "resource_name") or "")
        manager = self.managers.get(profile.get("backend", ""))
        if not self.hardware or old is None or manager is None or not resource.upper().startswith("USB"):
            return False
        timeout = attribute(old, "timeout") or (1800 if device in {"supply", "generator"} else 5000)
        try:
            old.close()
        except Exception:
            pass
        handle = None
        try:
            handle = manager.open_resource(resource)
            handle.timeout = timeout
            handle.write_termination = handle.read_termination = "\n"
            try:
                handle.clear()      # device clear aborts a query the instrument is still stuck on
            except Exception:
                pass
            parts = handle.query("*IDN?").split(",")
            serial = str(profile.get("serial", "")).strip()
            same = (len(parts) >= 3 and self.identity_key(parts[1]) == self.identity_key(str(profile.get("model", parts[1])))
                    and (not serial or parts[2].strip().removeprefix("SN:").casefold() == serial.casefold()))
            if not same:
                raise BenchError("A different instrument answered.")
            handle.write("*CLS")    # the dead session can leave a "query interrupted" error behind
        except Exception:
            if handle is not None:
                try:
                    handle.close()
                except Exception:
                    pass
            return False             # really gone: the hot-plug watcher marks it offline
        self.resources[device] = handle
        self.journal.add(device, "DEVICE", "session reopened", f"{profile.get('model', device)}")
        return True

    @contextmanager
    def quietly(self):
        """Background state reads for the planner stay out of the command journal."""
        self.quiet.on = True
        try:
            yield
        finally:
            self.quiet.on = False

    def write(self, device, command, emergency=False):
        if device in {"generator", "scope"} and (self.orb_motion is not None or self.orb_hidden):
            self.orb_step_aside(device, command)     # before the lock: the orb's loop may be waiting on it
        with self.io_lock(device):
            self._write(device, command, emergency)

    def _write(self, device, command, emergency=False):
        self.trigger_seen = None             # any change may stop or start the scope's triggers
        try:
            self.journal.add(device, "TX", command)
        except OSError:
            if not emergency:
                raise
        try:
            self.resources[device].write(command)
        except Exception as exc:
            if not (dead_session(exc) and self.reopen(device)):
                raise BenchError(f"The {device} did not accept {command}.") from exc
            try:
                self.resources[device].write(command)
            except Exception as again:
                raise BenchError(f"The {device} did not accept {command}.") from again
        try:
            self.journal.add(device, "WRITE", command)
        except OSError:
            if not emergency:
                raise

    def write_block(self, device, header, values):
        """One IEEE 488.2 binary block of signed 16-bit points, low byte first (send FORM:BORD SWAP before it).

        Over pyvisa-py's USB the block goes out as one USBTMC message. pyvisa-py normally cuts a long
        write into 512-byte messages, and the 33522B never finishes reading a waveform sent that way.
        """
        self.trigger_seen = None
        label = f"{header}<{len(values)} points>"
        self.journal.add(device, "TX", label)
        with self.io_lock(device):
            self._write_block(device, label, header, values)
        self.journal.add(device, "WRITE", label)

    def _write_block(self, device, label, header, values):
        handle = self.resources[device]
        timeout = getattr(handle, "timeout", None)
        try:
            link = usbtmc_link(handle)
            if link is not None:
                from pyvisa_py.protocols.usbtmc import BulkOutMessage
                raw = array("h", values)
                if sys.byteorder != "little":
                    raw.byteswap()
                raw = raw.tobytes()
                size = str(len(raw))
                message = f"{header}#{len(size)}{size}".encode("ascii") + raw + b"\n"
                link._btag = (link._btag % 255) + 1
                link.usb_send_ep.write(BulkOutMessage.build_array(link._btag, True, message), 30000)
            else:
                handle.write_binary_values(header, values, datatype="h", is_big_endian=False)
            if timeout is not None:
                handle.timeout = 30000            # storing a long waveform can take a few seconds
            handle.query("*OPC?")                 # answers once the waveform is stored
        except Exception as exc:
            self.journal.add(device, "ERROR", label, type(exc).__name__)
            raise BenchError(f"The {device} did not accept the waveform.") from exc
        finally:
            if timeout is not None:
                handle.timeout = timeout

    def refresh(self):
        try:
            volts = number(self.query("supply", "VOLT?"))
            limit = number(self.query("supply", "CURR?"))
            output = enabled(self.query("supply", "OUTP?"))
        except Exception:
            self.stage = None
            self.invalidate_measurements()
            raise
        values = (volts, limit, output)
        if self.stage != values:
            self.invalidate_measurements()
        self.stage = values
        return values

    def invalidate_measurements(self):
        self.current = None
        self.current_at = None
        self.measured_voltage = None

    def summary(self):
        volts, limit, output = self.stage or (None, None, None)
        return {
            "hardware": self.hardware,
            "volts": str(volts) if volts is not None else None,
            "limit": str(limit) if limit is not None else None,
            "output": output,
            "configured_limit": str(self.limit),
            "current": str(self.current) if self.current is not None else None,
            "current_at": self.current_at,
            "measured_voltage": str(self.measured_voltage) if self.measured_voltage is not None else None,
            "fault": self.fault,
            "devices": list(self.resources),
            "tools": self.inventory_records(),
            "tool_events": list(self.tool_events),
            "device_models": {device: profile["model"] for device, profile in self.profiles.items()
                              if device in self.resources and profile.get("model")},
            "dmm_programming": bool(self.profiles.get("dmm", {}).get("programming")),
            "scope_screenshot": self.can_capture_scope(),
            "device_errors": dict(self.connection_errors),
            "locked_devices": sorted(self.remote_faults),
            "captures": list(self.captures.recent),
            "scope_orb": self.orb_motion is not None,
        }

    def can_capture_scope(self):
        resource = str(self.profiles.get("scope", {}).get("resource", ""))
        return "scope" in self.resources and (not self.hardware or self.infiniivision() or resource.upper().startswith("GPIB"))

    def proposal(self, intent):
        if intent.kind in GENERATOR_WRITES:
            return self.generator_proposal(intent)
        if intent.kind == "dmm_mode":
            return self.dmm_proposal(intent)
        if self.fault:
            raise BenchError("Supply writes are locked after an instrument error. Check the front panel and restart the bridge.")
        if intent.kind == "current_limit":
            if not Decimal("0.001") <= intent.value <= self.limit or intent.value.quantize(Decimal("0.001")) != intent.value:
                raise BenchError(f"Use whole milliamps from 1 to {self.limit * 1000:.0f}.")
            return self.refresh()
        if intent.value is not None and (
            not 0 <= intent.value <= self.max_volts or intent.value.quantize(VOLT_STEP) != intent.value
        ):
            raise BenchError(f"Use a supply voltage from 0 to {self.max_volts:.2f} volts.")
        snapshot = self.refresh()
        volts, limit, output = snapshot
        if output and intent.kind in {"voltage", "voltage_on"} and intent.value >= self.live_change_volts:
            raise BenchError(f"For {self.live_change_volts:f} volts or more, turn the output off first. "
                             "Say “output off”, then set the voltage.")
        if output:
            issues = []
            if not 0 <= volts <= self.max_volts:
                issues.append(f"The setpoint is {volts.normalize():f} volts and this profile allows 0 to {self.max_volts:.2f} volts.")
            if not 0 < limit <= self.limit:
                current_ma = (limit * 1000).normalize()
                issues.append(f"The current limit is {current_ma:f} milliamps and this profile requires a positive limit up to {self.limit * 1000:.0f} milliamps.")
            # A live rail outside this profile is no longer a hard stop. The
            # readback names the limit and the operator decides.
            self.live_warnings = issues
        if intent.kind in {"on", "voltage_on"}:
            if intent.kind == "on" and not 0 <= volts <= self.max_volts:
                raise BenchError(f"Set a voltage from 0 to {self.max_volts:.2f} volts before enabling output.")
            if intent.kind == "on" and volts == 0 and not output:
                # Enabling a 0 V rail is almost never what "turn it on" means.
                raise BenchError("The supply is set to 0 volts. Say the voltage too, "
                                 "for example “turn on the supply at five volts.”")
            desired_limit = min(limit, self.limit)
            if desired_limit < Decimal("0.001") or desired_limit.quantize(Decimal("0.001")) != desired_limit:
                raise BenchError("Set a current limit in whole milliamps before enabling output.")
        return snapshot

    def verify_error_queue(self, device):
        if self.query(device, "SYST:ERR?").split(",")[0].strip() not in {"0", "+0"}:
            raise BenchError(f"The {device} reported a SCPI error.")

    def off(self):
        self.invalidate_measurements()
        try:
            self.write("supply", "OUTP OFF", emergency=True)
            _, _, output = self.refresh()
            if output:
                raise BenchError("The supply still reports output on.")
        except Exception as exc:
            self.stage = None
            self.fault = True
            raise BenchError("Output state could not be verified. Check the supply and turn it off at the front panel.") from exc
        return "Supply output is off."

    def apply(self, intent, expected):
        role = "generator" if intent.kind in GENERATOR_WRITES else "dmm" if intent.kind == "dmm_mode" else "supply"
        self.revalidate(role)
        if intent.kind in GENERATOR_WRITES:
            return self.generator_apply(intent, expected)
        if intent.kind == "dmm_mode":
            return self.dmm_apply(intent, expected)
        snapshot = self.proposal(intent)
        if snapshot != expected:
            raise BenchError("The front-panel settings changed. Repeat the command to confirm the new settings.")
        self.verify_error_queue("supply")
        volts, limit, output = snapshot
        enable = intent.kind in {"on", "voltage_on"}
        target = intent.value if intent.kind in {"voltage", "voltage_on"} else volts
        # Preserve a lower front-panel current limit when turning on.
        intended_limit = intent.value if intent.kind == "current_limit" else min(limit, self.limit) if enable else limit
        if enable and intended_limit <= 0:
            raise BenchError("Set a positive current limit before enabling output.")
        self.invalidate_measurements()
        try:
            if intent.kind in {"voltage", "voltage_on"}:
                self.write("supply", f"VOLT {target:.2f}")
                self.verify_error_queue("supply")
                if number(self.query("supply", "VOLT?")) != target:
                    raise BenchError("Voltage readback differed from the confirmed setpoint.")
            if intent.kind == "current_limit" or (enable and not output):
                self.write("supply", f"CURR {intended_limit:.3f}")
                self.verify_error_queue("supply")
                if self.refresh() != (target, intended_limit, output):
                    raise BenchError("The voltage, current limit or output readback differed.")
            if enable and not output:
                self.write("supply", "OUTP ON")
                self.verify_error_queue("supply")
            if self.refresh() != (target, intended_limit, output or enable):
                raise BenchError("Supply readback differed from the confirmed settings.")
        except Exception as exc:
            self.fault = True
            try:
                self.off()
            except BenchError:
                raise BenchError("Supply write could not be verified. Turn output off at the front panel.") from exc
            raise BenchError("Supply write could not be verified. Output is off and writes are locked.") from exc
        if intent.kind == "current_limit":
            return f"Supply current limit is {intended_limit * 1000:.0f} milliamps."
        return f"Supply set to {target:.2f} volts. Output is {'on' if output or enable else 'off'}."

    def read(self, request):
        intent = Intent(request) if isinstance(request, str) else request
        kind = intent.kind
        if kind == "status":
            volts, limit, output = self.refresh()
            return f"Supply set to {volts:.2f} volts, current limit {limit * 1000:.0f} milliamps, output {'on' if output else 'off'}."
        if kind == "current":
            self.refresh()
            self.current = None
            self.current_at = None
            self.current = number(self.query("supply", "MEAS:CURR?"))
            self.current_at = datetime.now(timezone.utc).isoformat()
            return f"The supply measures {self.current * 1000:.2f} milliamps."
        if kind == "measured_voltage":
            self.refresh()
            self.measured_voltage = None
            self.measured_voltage = number(self.query("supply", "MEAS:VOLT?"))
            return f"The supply measures {self.measured_voltage:.3f} volts."
        if kind == "generator":
            return self.generator_description(self.generator_snapshot(self.generator_channel(intent.channel)))
        if kind == "dmm":
            return self.read_dmm()
        if kind == "scope_identity":
            self.require("scope")
            identity = self.query("scope", "*IDN?").split(",")
            if len(identity) < 2:
                raise BenchError("The scope did not return a model.")
            return f"The scope identifies as {identity[1].strip()}."
        if kind == "scope":
            return self.scope_measure(intent)
        if kind == "scope_settings":
            self.revalidate("scope")
            if self.infiniivision():
                return self.scope_settings()
            from .discovery import settings
            return settings(self, "scope", intent.channel)
        raise BenchError("Unknown measurement.")

    def capture(self, kind):
        if kind == "gen_capture":
            image_format, data = generator_image(self)
            filename = self.captures.save("generator", image_format, data)
            self.journal.add("generator", "CAPTURE", filename)
            return "Generator screenshot saved in Captures."
        if kind == "scope_capture":
            self.revalidate("scope")
            if self.infiniivision():
                filename = self.captures.save("scope", "png", scope_png(self))
            else:
                filename = self.captures.save("scope", "bmp", scope_bitmap(self))
            self.journal.add("scope", "CAPTURE", filename)
            return "Scope screenshot saved in Captures."
        results = {}
        sources = (("status", "supply"), ("current", "supply"), ("measured_voltage", "supply"),
                   ("generator", "generator"), ("scope", "scope"), ("dmm", "dmm"))
        for measurement, device in sources:
            if device not in self.resources:
                continue
            try:
                results[measurement] = {"reading": self.read(measurement)}
            except (BenchError, OSError) as exc:
                results[measurement] = {"error": str(exc)}
        filename = self.captures.save("bench", "json", snapshot_bytes(results, self.hardware))
        self.journal.add("bridge", "CAPTURE", filename)
        failures = sum("error" in entry for entry in results.values())
        if failures:
            return f"Bench snapshot saved with {failures} unavailable readings. Details are in Captures."
        return "Bench snapshot saved in Captures."


def dead_session(exc):
    """A session that is gone (USB error, closed handle), as opposed to an instrument that is just slow."""
    text = f"{type(exc).__name__} {exc}".lower()
    return not any(word in text for word in ("timeout", "timed out", "tmo"))


def read_config(path):
    with open(path, "rb") as stream:
        config = tomllib.load(stream)
    for entry in config.get("catalog_references", []):
        if not isinstance(entry, dict) or not all(isinstance(entry.get(k), str) and entry[k].strip()
                                                  for k in ("manufacturer", "model", "path")):
            raise BenchError("Each catalog reference needs a manufacturer, model and local path.")
        entry["path"] = str((Path(path).resolve().parent / Path(entry["path"]).expanduser()).resolve())
    return config
