"""Observe USBTMC arrivals without opening arbitrary serial, network, or GPIB addresses."""
from collections import deque
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import sys
import time

from . import learning
from .scpi import BenchError


ROLES = ("supply", "generator", "scope", "dmm")
PROBE_TIMEOUT_MS = 500
RETRY_SECONDS = 6
HEALTH_SECONDS = 10


@dataclass(frozen=True, order=True)
class Address:
    backend: str
    resource: str

    @property
    def usb(self):
        name = self.resource.upper()
        return name.startswith("USB") and name.endswith("::INSTR")


@dataclass(frozen=True)
class Tool:
    address: Address
    identity: str
    id: str
    vendor: str
    model: str
    serial: str
    suggested_role: str | None
    capabilities: tuple
    online: bool = True
    role: str | None = None


@dataclass(frozen=True)
class Scan:
    generation: int
    enumerated: frozenset
    listed: frozenset
    arrivals: tuple
    failures: tuple


def close(handle):
    if handle is not None:
        with suppress(Exception):
            handle.close()


@contextmanager
def bounded_timeout(handle):
    previous = handle.timeout
    try:
        handle.timeout = PROBE_TIMEOUT_MS
        yield
    finally:
        with suppress(Exception):
            handle.timeout = previous


# USB serial numbers by (bus, address, vendor, product). Reading a serial opens the device, and on macOS
# closing that extra handle also cuts off an open session to the same device: the 33522B dropped every
# ~15 seconds. A device keeps its address while plugged in, so each one is read once per plug-in.
USB_SERIALS = {}


def pyvisa_py_usb_resources():
    """PyVISA-py's USB listing, minus the per-scan serial reads. Same resource names."""
    from pyvisa_py.protocols import usbtmc, usbutil
    resources, present = [], set()
    for device in usbtmc.find_tmc_devices():
        key = (device.bus, device.address, device.idVendor, device.idProduct)
        present.add(key)
        serial = USB_SERIALS.get(key)
        if serial is None:
            try:
                serial = device.serial_number
            except Exception:
                continue  # Can't be named yet; the next scan tries again.
            finally:
                # Reading the serial opens the device. Close that handle now, before any session is opened,
                # rather than whenever the garbage collector gets to it (possibly mid-session).
                try:
                    import usb.util
                    usb.util.dispose_resources(device)
                except Exception:
                    pass
            if not serial:
                continue
            USB_SERIALS[key] = serial
        interfaces = usbutil.find_interfaces(device, bInterfaceClass=0xFE, bInterfaceSubClass=3)
        index = getattr(interfaces[0], "index", 0) if interfaces else 0
        resources.append(f"USB0::{device.idVendor}::{device.idProduct}::{serial}::{index}::INSTR")
    for key in set(USB_SERIALS) - present:
        del USB_SERIALS[key]
    return resources


def usb_resources(manager):
    # PyVISA-py enumerates TCP/IP, serial and USB sessions BEFORE applying its VISA filter.
    # Its active library is already imported. Native VISA managers accept the filter directly.
    library = sys.modules.get("pyvisa_py.highlevel")
    if library and isinstance(getattr(manager, "visalib", None), getattr(library, "PyVisaLibrary", ())):
        return pyvisa_py_usb_resources()
    return manager.list_resources("USB?*::INSTR")


def text_query(handle, command, limit=1024):
    """Bound the native VISA read at EOM or the caller's limit, including text terminators."""
    if hasattr(handle, "visalib"):
        handle.write(command)
        raw, _ = handle.visalib.read(handle.session, limit + 1)
        if len(raw) > limit:
            raise BenchError("Instrument reply exceeds the supported length.")
        return raw.decode("ascii").strip()
    # Alternate transports with an already framed query interface (including simulators).
    text = handle.query(command)
    if not isinstance(text, str) or len(text) > limit:
        raise BenchError("Instrument returned an invalid text reply.")
    return text.strip()


def parse_identity(identity, address):
    if len(identity) > 512 or not identity.isascii() or not identity.isprintable():
        raise BenchError("Instrument identification is invalid.")
    parts = [part.strip() for part in identity.split(",", 3)]
    if len(parts) < 3 or not parts[0] or not parts[1]:
        raise BenchError("Instrument identification is incomplete.")
    vendor, model, serial = parts[:3]
    serial = serial.removeprefix("SN:").strip()
    key = [vendor.casefold(), model.casefold(), serial.casefold()]
    if not distinct_serial(serial):
        key.extend((address.backend, address.resource))
    return "tool-" + sha256("\x00".join(key).encode()).hexdigest()[:16], vendor, model, serial


def distinct_serial(serial):
    return bool(serial.strip("0- ")) and serial.casefold() not in {"?", "n/a", "na", "none", "null", "unknown", "no serial", "sim"}


def command_catalog(handle):
    """Use one bounded native read through EOM for either text or an IEEE definite block."""
    native = getattr(handle, "visalib", None)
    if native is None and not callable(getattr(handle, "read_bytes", None)):
        return None
    old_term = handle.read_termination
    try:
        handle.read_termination = None
        handle.write(learning.CATALOG_QUERY)
        if native is not None:
            # The largest block adds eleven header bytes and may end with CRLF.
            cap = learning.MAX_CATALOG_BYTES + 14
            raw, status = native.read(handle.session, cap)
            if int(status) == 0x3fff0006 or len(raw) >= cap:
                return None  # VI_SUCCESS_MAX_CNT does not establish EOM.
            if not raw.startswith(b"#"):
                if len(raw) > learning.MAX_CATALOG_BYTES or not raw.isascii():
                    return None
                return raw if raw.strip() else b"#10"
            if len(raw) < 3 or not 49 <= raw[1] <= 57:
                return None
            digits = int(raw[1:2])
            size = raw[2:2 + digits]
            if len(size) != digits or not size.isdigit():
                return None
            length = int(size)
            end = 2 + digits + length
            if length > learning.MAX_CATALOG_BYTES or end > len(raw) or raw[end:] not in {b"", b"\r", b"\n", b"\r\n"}:
                return None
            return raw[2 + digits:end] if length else b"#10"
        header = handle.read_bytes(2)
        if len(header) != 2 or header[:1] != b"#" or not 49 <= header[1] <= 57:
            return None
        digits = int(header[1:])
        size = handle.read_bytes(digits)
        if len(size) != digits or not size.isdigit():
            return None
        length = int(size)
        if length > learning.MAX_CATALOG_BYTES:
            return None
        if length == 0:
            return b"#10"
        body = handle.read_bytes(length)
        return body if len(body) == length else None
    finally:
        handle.read_termination = old_term


class HardwareWatch:
    """prepare may run off-lock. apply, read, and verify run under the bench's instrument lock."""

    def __init__(self, bench, config, pyvisa):
        self.bench = bench
        self.pyvisa = pyvisa
        self.no_resources = getattr(getattr(pyvisa, "constants", None), "VI_ERROR_RSRC_NFOUND", object())
        self.configured = {role: dict(config[role]) for role in ROLES if role in config}
        self.references = tuple(config.get("catalog_references", ()))
        self.probe_catalogs = config.get("probe_catalogs", True) is True
        journal_path = getattr(bench.journal, "path", None)
        self.catalog = learning.LearnedCatalog(Path(journal_path).parent if journal_path else None)
        self.managers = dict(bench.managers)
        self.tools = {}
        self.bound = {}
        self.reserved = {}
        self.versions = dict.fromkeys(ROLES, 0)
        self.events = deque(maxlen=64)
        self.aliases = {}
        self.missing = {}
        self.health_at = {}
        self.retry_at = {}
        self.scan_generation = 0
        self._publish()

    def _publish(self):
        # A worker reads one immutable snapshot, never a live instrument handle.
        online = {tool.address for tool in self.tools.values() if tool.online}
        online.update(address for address, key in self.aliases.items() if self.tools.get(key) and self.tools[key].online)
        named = frozenset(self._profile_address(role) for role in self.configured if role not in self.bound)
        self._snapshot = self.scan_generation, frozenset(online), tuple(self.retry_at.items()), named

    def _reference(self, vendor, model):
        for reference in self.references:
            if not isinstance(reference, dict):
                continue
            if (str(reference.get("manufacturer", "")).strip().casefold(),
                str(reference.get("model", "")).strip().casefold()) != (vendor.casefold(), model.casefold()):
                continue
            with Path(reference["path"]).open("rb") as stream:
                data = stream.read(learning.MAX_CATALOG_BYTES + 1)
            return data if len(data) <= learning.MAX_CATALOG_BYTES else None
        return None

    def _query(self, handle, device, command, limit=1024):
        journal = self.bench.journal
        journal.add(device, "TX", command)
        try:
            reply = text_query(handle, command, limit)
        except Exception as exc:
            journal.add(device, "ERROR", command, type(exc).__name__)
            raise
        journal.add(device, "RX", command, reply)
        return reply

    def _describe(self, handle, address, learn_catalog):
        identity = self._query(handle, address.resource, "*IDN?", 512)
        tool_id, vendor, model, serial = parse_identity(identity, address)
        role = learning.profile_role(identity)
        catalog = reference = None
        with suppress(OSError, KeyError, TypeError, ValueError):
            reference = self._reference(vendor, model)
        can_read_catalog = hasattr(handle, "visalib") or callable(getattr(handle, "read_bytes", None))
        if learn_catalog and self.probe_catalogs and not role and not reference and can_read_catalog:
            # An unimplemented HELP query is common. Its failure does not invalidate identification.
            self.bench.journal.add(tool_id, "TX", learning.CATALOG_QUERY)
            try:
                catalog = command_catalog(handle)
                detail = f"{len(catalog)} catalog bytes" if catalog is not None else "No usable catalog returned"
                self.bench.journal.add(tool_id, "RX", learning.CATALOG_QUERY, detail)
            except Exception as exc:
                self.bench.journal.add(tool_id, "ERROR", learning.CATALOG_QUERY, type(exc).__name__)
        capabilities = self.catalog.learn(identity, catalog, reference_catalog=reference)
        return Tool(address, identity, tool_id, vendor, model, serial, role, tuple(capabilities))

    def _profile_address(self, role):
        profile = self.configured[role]
        return Address(str(profile.get("backend", "")), str(profile.get("resource", "")).strip())

    def prepare(self):
        generation, online, retries, named = self._snapshot
        now = time.monotonic()
        retry_at = dict(retries)
        enumerated, listed = set(), set()
        for backend, manager in self.managers.items():
            try:
                resources = usb_resources(manager)
                listed.update(address for name in resources if (address := Address(backend, str(name))).usb)
                enumerated.add(backend)
            except Exception as exc:
                # Some VISA implementations use VI_ERROR_RSRC_NFOUND for a valid empty list.
                if getattr(exc, "error_code", None) == self.no_resources:
                    enumerated.add(backend)
        candidates = listed | {address for address in named if address.usb}
        arrivals, failures = [], []
        for address in sorted(candidates - online):
            if retry_at.get(address, 0) > now:
                continue
            handle = None
            try:
                handle = self.managers[address.backend].open_resource(address.resource)
                handle.timeout = PROBE_TIMEOUT_MS
                handle.write_termination = handle.read_termination = "\n"
                arrivals.append(self._describe(handle, address, True))
            except Exception as exc:
                reason = (str(exc) if isinstance(exc, BenchError) else "Not plugged in." if address not in listed
                          else f"No answer over USB ({type(exc).__name__}).")
                failures.append((address, reason))
            finally:
                close(handle)
        return Scan(generation, frozenset(enumerated), frozenset(listed), tuple(arrivals), tuple(failures))

    def _event(self, kind, tool):
        event = {"kind": kind, "at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                 "id": tool.id, "model": tool.model, "role": tool.role}
        self.events.append(event)
        self.bench.journal.add(tool.role or tool.id, "DEVICE", kind, f"{tool.vendor} {tool.model}")

    def _drop_handle(self, role):
        close(self.bench.resources.pop(role, None))
        self.bench.profiles.pop(role, None)
        if role == "supply":
            self.bench.stage = None
            self.bench.invalidate_measurements()

    def _offline(self, tool, reason):
        if tool.role:
            self._drop_handle(tool.role)
            self.bound.pop(tool.role, None)
            self.versions[tool.role] += 1
            self.bench.connection_errors[tool.role] = reason
        self.tools[tool.id] = replace(tool, online=False)
        self.missing.pop(tool.address, None)
        self.health_at.pop(tool.address, None)
        self._event("disconnected", tool)
        return {tool.role or "inventory"}

    def _matches(self, role, tool):
        profile = self.configured.get(role)
        if any(other != role and self._profile_address(other) == tool.address for other in self.configured):
            return False
        if role in self.reserved and self.reserved[role] != tool.id:
            return False
        if not profile:
            return tool.suggested_role == role and distinct_serial(tool.serial)
        address = self._profile_address(role)
        if address.backend != tool.address.backend:
            return False
        serial = str(profile.get("serial", "")).strip()
        if serial and serial.casefold() != tool.serial.casefold():
            return False
        model = "E36104A" if role == "supply" else str(profile.get("model", ""))
        if not model or self.bench.identity_key(model) != self.bench.identity_key(tool.model):
            return False
        if tool.address != address and not (address.usb and tool.address.usb and distinct_serial(serial)):
            return False
        # Existing fixed, read-only DMM profiles may intentionally use a different manufacturer's meter.
        return tool.suggested_role == role or (
            tool.suggested_role is None and role == "dmm" and profile.get("unit") in {"V", "A", "ohms", "Hz"}
        )

    def _attach(self, role, address, candidate=None):
        profile = dict(self.configured.get(role, {}))
        if candidate is not None:
            profile.setdefault("serial", candidate.serial)
            profile.setdefault("model", candidate.model)
        profile.update(resource=address.resource, backend=address.backend)
        try:
            self.bench.open_device(role, address.resource, profile, self.pyvisa)
            handle = self.bench.resources[role]
            with bounded_timeout(handle):
                if candidate:
                    current = self._query(handle, role, "*IDN?", 512)
                    if parse_identity(current, address)[0] != candidate.id:
                        raise BenchError("Instrument identity changed during attachment.")
                    tool = candidate
                else:
                    tool = self._describe(handle, address, False)
            if self.reserved.get(role, tool.id) != tool.id:
                raise BenchError("The instrument differs from the unit previously bound to this role.")
            if role == "supply":
                self.bench.refresh()
        except Exception as exc:
            self._drop_handle(role)
            self.retry_at[address] = time.monotonic() + RETRY_SECONDS
            reason = str(exc) if isinstance(exc, BenchError) else f"VISA connection failed ({type(exc).__name__})."
            self.bench.connection_errors[role] = reason
            return False
        previous = self.tools.get(tool.id)
        attached = replace(tool, role=role, online=True)
        self.tools[tool.id] = attached
        self.bound[role] = self.reserved[role] = tool.id
        self.versions[role] += 1
        self.retry_at.pop(address, None)
        self.health_at[address] = self._next_health(tool)
        self.bench.connection_errors.pop(role, None)
        if previous is None or not previous.online:
            self._event("connected", attached)
        else:
            self.bench.journal.add(role, "DEVICE", "Driver attached", f"{tool.vendor} {tool.model}")
        return True

    def _next_health(self, tool):
        stagger = int(tool.id[-2:], 16) / 255
        return time.monotonic() + HEALTH_SECONDS * (1 + .3 * stagger)

    def _same_handle(self, tool):
        for attempt in range(2):
            handle = self.bench.resources.get(tool.role)
            if handle is None:
                return False
            try:
                with bounded_timeout(handle):
                    return parse_identity(self._query(handle, tool.role, "*IDN?", 512), tool.address)[0] == tool.id
            except Exception:
                # A dead session to an instrument that is still plugged in gets one fresh session.
                if attempt or not self.bench.reopen(tool.role):
                    return False
        return False

    def apply(self, scan):
        if scan.generation != self.scan_generation:
            return set()
        now = time.monotonic()
        changed = set()
        old_errors = dict(self.bench.connection_errors)
        for address, reason in scan.failures:
            self.retry_at[address] = now + RETRY_SECONDS
            for role in self.configured:
                if role not in self.bound and self._profile_address(role) == address:
                    self.bench.connection_errors[role] = reason
        moved = {tool.id: tool.address for tool in scan.arrivals}
        checked_listed = False
        for tool in tuple(self.tools.values()):
            if not tool.online:
                continue
            address = tool.address
            if address in scan.listed or (address.usb and address.backend not in scan.enumerated):
                if address in scan.listed:
                    self.missing.pop(address, None)
                if tool.role and not checked_listed and self.health_at.get(address, 0) <= now:
                    # Handles can outlive an unplug/replug at precisely the same resource name.
                    checked_listed = True
                    self.health_at[address] = self._next_health(tool)
                    if not self._same_handle(tool):
                        changed.update(self._offline(tool, "Instrument identity changed or could not be verified."))
                continue
            misses = self.missing.get(address, 0) + 1
            self.missing[address] = misses
            relocated = tool.id in moved and moved[tool.id] != address
            if address.usb and misses < 2 and not relocated:
                continue
            if tool.role:
                if self.health_at.get(address, 0) > now and not relocated and (misses != 2 or not address.usb):
                    continue
                self.health_at[address] = self._next_health(tool)
                if self._same_handle(tool):
                    continue
            changed.update(self._offline(tool, "Instrument disconnected."))
        for address in tuple(self.aliases):
            if address.backend in scan.enumerated and address not in scan.listed:
                del self.aliases[address]
        fresh = {}
        for tool in scan.arrivals:
            if tool.id not in fresh or tool.address in {self._profile_address(r) for r in self.configured}:
                fresh[tool.id] = tool
        candidates = {key: tool for key, tool in self.tools.items() if tool.online and not tool.role}
        for key, tool in fresh.items():
            old = self.tools.get(key)
            if not old or not old.online:
                candidates[key] = tool
        for role in ROLES:
            if role in self.bound:
                continue
            if role in self.configured:
                address = self._profile_address(role)
                if not address.usb:
                    occupied = any(t.online and t.role and t.address == address for t in self.tools.values())
                    if address.resource and not occupied and self.retry_at.get(address, 0) <= now:
                        if self._attach(role, address):
                            changed.add(role)
                    continue
            qualifying = [tool for tool in candidates.values() if self._matches(role, tool)]
            if len(qualifying) == 1:
                candidate = qualifying[0]
                if self.retry_at.get(candidate.address, 0) <= now and self._attach(role, candidate.address, candidate):
                    changed.add(role)
                    del candidates[candidate.id]
        for key, tool in candidates.items():
            previous = self.tools.get(key)
            if previous is None or not previous.online:
                self.tools[key] = replace(tool, role=None)
                self._event("connected", self.tools[key])
                changed.add("inventory")
        # Two VISA backends or interfaces may advertise the same serial. Probe the alias only once per attachment.
        for arrival in scan.arrivals:
            current = self.tools.get(arrival.id)
            if current and current.online and current.address != arrival.address:
                self.aliases[arrival.address] = arrival.id
        if self.bench.connection_errors != old_errors:
            changed.add("inventory")
        self.scan_generation += 1
        self._publish()
        return changed

    def version(self, role):
        return self.versions.get(role, 0)

    def verify(self, role):
        key = self.bound.get(role)
        if key and self._same_handle(self.tools[key]):
            return
        if key:
            self._offline(self.tools[key], "Instrument identity changed or could not be verified.")
            self.scan_generation += 1
            self._publish()
            raise BenchError(f"The {role} identity could not be verified. Repeat the request after it reconnects.")
        name = {"dmm": "multimeter", "generator": "waveform generator", "scope": "oscilloscope", "supply": "power supply"}.get(role, role)
        raise BenchError(f"The {name} isn't connected. Plug it in and I'll pick it up within a few seconds.")

    def records(self):
        return [{"id": tool.id, "vendor": tool.vendor, "model": tool.model, "serial": tool.serial,
                 "role": tool.role, "online": tool.online,
                 "driver": ("profile" if tool.role in self.configured else "discovered") if tool.role else "read-only",
                 "capabilities": [{"id": cap.id, "label": cap.label, "unit": cap.unit, "source": cap.source}
                                  for cap in tool.capabilities]}
                for _, tool in sorted(self.tools.items())]

    def read(self, tool_id, capability_id):
        tool = self.tools.get(tool_id)
        if not tool or not tool.online:
            raise BenchError("That instrument is offline.")
        capability = next((cap for cap in tool.capabilities if cap.id == capability_id), None)
        if capability is None:
            raise BenchError("That reading is not available on this instrument.")
        owned = tool.role is None
        handle = None
        try:
            if owned:
                handle = self.managers[tool.address.backend].open_resource(tool.address.resource)
                handle.write_termination = handle.read_termination = "\n"
            else:
                self.verify(tool.role)
                handle = self.bench.resources[tool.role]
            with bounded_timeout(handle):
                if owned and parse_identity(self._query(handle, tool.id, "*IDN?", 512), tool.address)[0] != tool.id:
                    self._offline(tool, "Instrument identity changed.")
                    self.scan_generation += 1
                    self._publish()
                    raise BenchError("The instrument at that address changed. Wait for discovery.")
                reply = self._query(handle, tool.role or tool.id, capability.query)
            value = capability.format_reply(reply)
            return f"{tool.model} {capability.label}: {value}."
        except BenchError:
            raise
        except Exception as exc:
            raise BenchError("The requested instrument reading could not be verified.") from exc
        finally:
            if owned:
                close(handle)
