"""Map device-advertised queries and exact driver profiles to typed readbacks.

Keysight documents the multiline IEEE block and /nquery/, /qonly/ markers at
https://helpfiles.keysight.com/scopes/FlexDCA-PG/Content/Topics/Commands/SYSTem/HELP_HEADers.htm
The Trueform 33500B programming guide documents per-channel settings and units:
https://fotronic.asset.akeneo.cloud/pdfs/media/usedequipment_33500b_33600a_series_manual.pdf
"""
from dataclasses import dataclass, replace
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile

from .remote import DMM_MODELS, DMM_MODE_NAMES, TWO_CHANNEL_MODELS
from .scpi import BenchError, enabled, number

CATALOG_QUERY = "SYST:HELP:HEAD?"
MAX_CATALOG_BYTES = 512 * 1024


@dataclass(frozen=True)
class Capability:
    id: str
    label: str
    query: str
    unit: str
    source: str
    kind: str = "number"

    def format_reply(self, raw):
        if isinstance(raw, bytes):
            try:
                raw = raw.decode("ascii")
            except UnicodeDecodeError:
                raise BenchError("The instrument returned non-text data.") from None
        if not isinstance(raw, str) or len(raw) > 512:
            raise BenchError("The instrument returned an oversized or missing value.")
        value = raw.strip(" \t\r\n")
        if not value or not value.isascii() or not value.isprintable():
            raise BenchError("The instrument returned an invalid text value.")
        # Tektronix HEADER ON replies include the command header before the scalar.
        if value.startswith(":"):
            header, separator, value = value.partition(" ")
            if not separator or _canonical(header.rstrip("?") + "?") != _canonical(self.query):
                raise BenchError("The instrument replied to a different query.")
            value = value.strip()
        if self.kind == "identity":
            if len(value.split(",")) < 2 or not re.fullmatch(r"[A-Za-z0-9 &.,/()+#:_+-]{3,256}", value):
                raise BenchError("The instrument returned an invalid identity.")
            return value
        if self.kind == "output":
            return "on" if enabled(value.upper()) else "off"
        if self.kind == "version":
            if re.fullmatch(r"[0-9]{4}\.[0-9]{1,2}", value):
                return value
            raise BenchError("The instrument returned an invalid SCPI version.")
        if self.kind == "mode":
            # CONF? may append a numeric range and resolution to the quoted function.
            match = re.fullmatch(r'"?([A-Za-z]+(?::[A-Za-z]+)?)(?: [0-9+.eE,-]+)?"?', value)
            if match:
                mode = match[1].upper()
                return DMM_MODE_NAMES.get({"VOLT": "VOLT:DC", "CURR": "CURR:DC"}.get(mode, mode), mode)
            raise BenchError("The meter returned an unfamiliar mode response.")
        if self.kind == "token":
            token = value.strip('"')
            if re.fullmatch(r"[A-Za-z][A-Za-z0-9:_-]{0,23}", token):
                return token
            raise BenchError("The instrument returned an unfamiliar setting.")
        if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d{1,3})?", value):
            raise BenchError("The instrument did not return one numeric reading.")
        scalar = number(value)
        normalized = scalar.normalize()
        reading = format(normalized, "f") if scalar == 0 or normalized.adjusted() >= -9 else str(normalized)
        return f"{reading} {self.unit}".rstrip()


# Only these SCPI nodes can resolve to a capability below. Digits remain explicit
# channel selectors, so an optional/unspecified channel never adds another one.
_KEYWORDS = (
    "SOURce", "SENSe", "VOLTage", "CURRent", "OUTPut", "STATe", "FREQuency", "FUNCtion",
    "OFFSet", "UNIT", "CONFigure", "FETCh", "TEMPerature", "RESistance", "MEASure", "MEASUrement",
    "IMMed", "IMMediate", "VALue", "HORizontal", "MAIn", "TIMebase", "SCALe", "CHANnel", "CH",
    "COUPling", "AC", "DC", "SYSTem", "VERSion", "ACQuire", "RLENgth", "RANGe",
    "CENTer", "SPAN", "STARt", "STOP", "BANDwidth", "RESolution", "INPut", "IMPedance",
)
_ALIASES = {spelling: "".join(char for char in word if char.isupper())
            for word in _KEYWORDS
            for spelling in (word.upper(), "".join(c for c in word if c.isupper()))}

_ALIASES["SCA"] = "SCAL"  # Tektronix SCAle and SCPI SCALe.


def _canonical(header):
    if header == "*IDN?":
        return header
    if not re.fullmatch(r":?[A-Za-z][A-Za-z0-9]*(?::[A-Za-z][A-Za-z0-9]*)*\?", header):
        return None
    result = []
    for node in header.lstrip(":")[:-1].upper().split(":"):
        match = re.fullmatch(r"([A-Z]+)(\d*)", node)
        if not match:
            return None
        word, channel = match.groups()
        if word not in _ALIASES:
            return None
        result.append(_ALIASES[word] + channel)
    return ":".join(result) + "?"


def _cap(identifier, label, query, unit="", kind="number"):
    return Capability(identifier, label, query, unit, "", kind)


_IDENTITY = replace(_cap("identity", "instrument identity", "*IDN?", kind="identity"), source="identity query")
_BASE = (
    _cap("output_state", "output state", "OUTP?", kind="output"),
    _cap("output_state", "output state", "OUTP:STAT?", kind="output"),
    _cap("frequency", "frequency setting", "FREQ?", "hertz"),
    _cap("function_setting", "function setting", "FUNC?", kind="token"),
    _cap("voltage_setting", "voltage setting in the configured units", "VOLT?"),
    _cap("current_setting", "current setting", "CURR?", "amps"),
    _cap("voltage_units", "voltage units", "VOLT:UNIT?", kind="token"),
    _cap("voltage_offset", "voltage offset", "VOLT:OFFS?", "volts"),
    _cap("center_frequency", "center frequency", "SENS:FREQ:CENT?", "hertz"),
    _cap("frequency_span", "frequency span", "SENS:FREQ:SPAN?", "hertz"),
    _cap("start_frequency", "start frequency", "SENS:FREQ:STAR?", "hertz"),
    _cap("stop_frequency", "stop frequency", "SENS:FREQ:STOP?", "hertz"),
    _cap("resolution_bandwidth", "resolution bandwidth", "SENS:BAND:RES?", "hertz"),
    _cap("input_impedance", "input impedance", "INP:IMP?", "ohms"),
    _cap("dc_voltage_range", "DC voltage range", "SENS:VOLT:DC:RANG?", "volts"),
    _cap("ac_voltage_range", "AC voltage range", "SENS:VOLT:AC:RANG?", "volts"),
    _cap("dc_current_range", "DC current range", "SENS:CURR:DC:RANG?", "amps"),
    _cap("ac_current_range", "AC current range", "SENS:CURR:AC:RANG?", "amps"),
    _cap("function", "measurement function", "SENS:FUNC?", kind="mode"),
    _cap("last_reading", "last acquired reading in the instrument's units", "FETC?"),
    _cap("timebase", "timebase scale", "TIM:SCAL?", "seconds per division"),
    _cap("timebase", "timebase scale", "HORIZONTAL:MAIN:SCALE?", "seconds per division"),
    _cap("immediate_value", "current scope measurement in its configured units", "MEASU:IMM:VAL?"),
    _cap("record_length", "acquisition record length", "ACQ:RLEN?", "points"),
    _cap("scpi_version", "SCPI version", "SYST:VERS?", kind="version"),
)
_FETCH_FIELDS = (
    ("voltage", "voltage", "VOLT", "volts"), ("current", "current", "CURR", "amps"),
    ("resistance", "resistance", "RES", "ohms"), ("frequency", "frequency", "FREQ", "hertz"),
    ("temperature", "temperature in the configured units", "TEMP", ""),
)
_FETCH = tuple(_cap(f"last_{key}", f"last acquired {label}", f"FETC:{node}?", unit)
               for key, label, node, unit in _FETCH_FIELDS)
_SOURCE = tuple(replace(cap, query="SOUR:" + cap.query) for cap in _BASE
                if cap.id in {"frequency", "voltage_setting", "current_setting", "voltage_units", "voltage_offset", "function_setting"})


def _channel_caps(ch):
    props = [
        _cap("output", "output state", f"OUTP{ch}?", kind="output"),
        _cap("output", "output state", f"OUTP{ch}:STAT?", kind="output"),
        _cap("scale", "vertical scale", f"CH{ch}:SCALE?", "units per division"),
        _cap("scale", "vertical scale", f"CHAN{ch}:SCAL?", "units per division"),
        _cap("coupling", "coupling", f"CH{ch}:COUPLING?", kind="token"),
        _cap("coupling", "coupling", f"CHAN{ch}:COUP?", kind="token"),
    ]
    props.extend(replace(cap, query=cap.query.replace("SOUR:", f"SOUR{ch}:")) for cap in _SOURCE)
    return tuple(replace(cap, id=f"ch{ch}_{cap.id}", label=f"channel {ch} {cap.label}") for cap in props)


_CATALOG_CAPS = _BASE + _FETCH + _SOURCE + tuple(cap for ch in range(1, 9) for cap in _channel_caps(ch))
_SCPI = {_canonical(cap.query): cap for cap in _CATALOG_CAPS}


def _identity_fields(identity):
    parts = identity.strip().upper().split(",")
    if len(parts) < 2 or not parts[1].strip():
        return "", ""
    return parts[0].strip(), parts[1].strip()


def profile_role(identity):
    vendor, model = _identity_fields(identity)
    if vendor in {"KEYSIGHT", "KEYSIGHT TECHNOLOGIES", "AGILENT", "AGILENT TECHNOLOGIES"}:
        if model == "E36104A":
            return "supply"
        if re.fullmatch(r"335(?:09|10|11|12|19|20|21|22)B", model):
            return "generator"
        if model in DMM_MODELS:
            return "dmm"
        if re.fullmatch(r"(?:MSO|DSO|EDU)-?X ?\d{4}[A-Z]?", model):
            return "scope"
    if vendor in {"TEKTRONIX", "TEKTRONIX INC.", "TEKTRONIX INC"} and re.fullmatch(r"TDS ?340A?", model):
        return "scope"
    return None


def _profile(identity):
    _, model = _identity_fields(identity)
    role = profile_role(identity)
    if role == "supply":
        caps = (_cap("measured_voltage", "measured voltage", "MEAS:VOLT?", "volts"),
                _cap("measured_current", "measured current", "MEAS:CURR?", "amps"),
                _cap("voltage_setting", "voltage setpoint", "VOLT?", "volts"),
                _cap("current_setting", "current limit", "CURR?", "amps"), _SCPI["OUTP?"])
    elif role == "generator":
        channels = (1, 2) if model in TWO_CHANNEL_MODELS else (1,)
        caps = tuple(_SCPI[f"{cmd}?"] for ch in channels for cmd in
                     (f"OUTP{ch}", f"SOUR{ch}:FREQ", f"SOUR{ch}:FUNC", f"SOUR{ch}:VOLT",
                      f"SOUR{ch}:VOLT:UNIT", f"SOUR{ch}:VOLT:OFFS"))
        # FUNC? on these documented waveform generators reports the selected wave
        # shape. Unknown devices can use the same header for a source/measure mode.
        caps = tuple(replace(cap, id=cap.id.replace("_function_setting", "_waveform"),
                             label=cap.label.replace("function setting", "waveform setting"))
                     if cap.id.endswith("_function_setting") else cap for cap in caps)
    elif role == "scope" and not model.startswith("TDS"):
        caps = (_cap("timebase", "timebase", ":TIM:SCAL?", "seconds"),
                _cap("ch1_scale", "channel 1 scale", ":CHAN1:SCAL?", "volts"),
                _cap("ch2_scale", "channel 2 scale", ":CHAN2:SCAL?", "volts"),
                _cap("trigger_level", "trigger level", ":TRIG:EDGE:LEV?", "volts"),
                _cap("ch1_frequency", "channel 1 frequency", ":MEAS:FREQ? CHAN1", "hertz"),
                _cap("ch1_vpp", "channel 1 peak to peak voltage", ":MEAS:VPP? CHAN1", "volts"))
    elif role == "scope":
        caps = tuple(_SCPI[query] for query in ("HOR:MAI:SCAL?", "CH1:SCAL?", "CH2:SCAL?", "CH1:COUP?", "CH2:COUP?"))
    elif role == "dmm":
        caps = (_cap("function", "configured measurement function", "CONF?", kind="mode"),
                _cap("last_reading", "last acquired reading in the meter's units", "FETC?"))
    else:
        return ()
    return tuple(replace(cap, source=f"{model} driver profile") for cap in caps)


def _catalog_text(catalog):
    if not isinstance(catalog, (str, bytes)) or not catalog or len(catalog) > MAX_CATALOG_BYTES + 14:
        return None
    try:
        data = catalog.encode("ascii") if isinstance(catalog, str) else catalog
        if data.startswith(b"#"):
            if len(data) < 2 or not 49 <= data[1] <= 57:
                return None
            digits = int(data[1:2])
            start = 2 + digits
            size = data[2:start]
            if len(size) != digits or not size.isdigit():
                return None
            end = start + int(size)
            if end > len(data) or data[end:].strip(b"\r\n"):
                return None
            data = data[start:end]
        return data.decode("ascii") if len(data) <= MAX_CATALOG_BYTES else None
    except UnicodeError:
        return None


def _header_tokens(text):
    for line in (text or "").splitlines():
        if len(line) > 8192:
            continue
        tokens = [token.strip().strip('"') for token in line.split(",")]
        pattern = r":?(?:\*[A-Za-z0-9]+|[A-Za-z][A-Za-z0-9]*(?::[A-Za-z][A-Za-z0-9]*)*)\??(?:/(?:nquery|qonly)/)?"
        if all(re.fullmatch(pattern, token, re.IGNORECASE) for token in tokens):
            yield from tokens


def learn_capabilities(identity, catalog=None, *, reference_catalog=None):
    """Reference catalogs must be bound by the caller to this IDN manufacturer/model."""
    caps = {cap.id: cap for cap in (_IDENTITY, *_profile(identity))}
    queries = {_canonical(cap.query) for cap in caps.values()}
    # The FlexDCA manual defines unmarked entries as queryable. Other firmware
    # must explicitly advertise '?' or '/qonly/' before learning a header.
    vendor, model = _identity_fields(identity)
    role = profile_role(identity)
    limit = {"supply": 1, "generator": 2 if model in TWO_CHANNEL_MODELS else 1, "scope": 2, "dmm": 1}.get(role, 8)
    flexdca = vendor in {"KEYSIGHT TECHNOLOGIES", "AGILENT TECHNOLOGIES"} and model in {"N1000A", "N1010A", "FLEXDCA"}
    for source, blob in (("instrument catalog", catalog), ("local model catalog", reference_catalog)):
        for header in _header_tokens(_catalog_text(blob)):
            if len(header) > 96 or header.lower().endswith("/nquery/"):
                continue
            if header.lower().endswith("/qonly/"):
                header = header[:-7].rstrip("?") + "?"
            elif flexdca and source == "instrument catalog" and not header.endswith("?"):
                header += "?"
            query = _canonical(header)
            match = _SCPI.get(query)
            if not match or match.id in caps or query in queries:
                continue
            channel = re.match(r"ch(\d+)_", match.id)
            if channel and int(channel[1]) > limit:
                continue
            caps[match.id] = replace(match, source=source)
            queries.add(query)
    return tuple(caps.values())


class LearnedCatalog:
    """Reuse device evidence only for the same physical unit and firmware."""
    MAX_CACHE_BYTES = 12 * 1024

    def __init__(self, log_directory):
        self.directory = Path(log_directory) / ".learned-catalogs" if log_directory is not None else None

    def _path(self, identity):
        if self.directory is None or not isinstance(identity, str) or len(identity) > 512:
            return None
        fields = [part.strip() for part in identity.split(",")]
        placeholders = {"", "-", "?", "N/A", "NA", "NONE", "NULL", "UNKNOWN", "NO SERIAL", "SIM"}
        if len(fields) != 4 or not all(field.isascii() and field.isprintable() for field in fields):
            return None
        serial = fields[2].upper().removeprefix("SN:").strip()
        if (any(field.upper() in placeholders for field in fields) or serial in placeholders
                or not serial.strip("0- ") or not fields[3].strip("0. -")):
            return None
        digest = sha256(json.dumps(fields, ensure_ascii=True).encode()).hexdigest()
        return self.directory / f"{digest}.json"

    def _save(self, path, capabilities):
        queries = sorted({cap.query for cap in capabilities if cap.source == "instrument catalog"})
        temp_path = None
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if path.parent.is_symlink():
                return
            with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
                temp_path = Path(stream.name)
                json.dump(queries, stream)
            os.replace(temp_path, path)
        except OSError:
            pass
        finally:
            if temp_path is not None:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def _load(self, path):
        try:
            if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
                return None
            with path.open("rb") as stream:
                raw = stream.read(self.MAX_CACHE_BYTES + 1)
            if len(raw) > self.MAX_CACHE_BYTES:
                return None
            queries = json.loads(raw)
            if not isinstance(queries, list) or len(queries) > len(_SCPI):
                return None
            for query in queries:
                if not isinstance(query, str) or len(query) > 96:
                    return None
                cap = _SCPI.get(_canonical(query))
                if cap is None or cap.query != query:
                    return None
            return "\n".join(queries)
        except (OSError, ValueError, UnicodeError, RecursionError):
            return None

    def learn(self, identity, catalog=None, *, reference_catalog=None):
        learned = learn_capabilities(identity, catalog, reference_catalog=reference_catalog)
        path = self._path(identity)
        if path is None:
            return learned
        # A timeout, malformed block or SCPI error string is not a fresh catalog.
        # A structurally valid catalog of new, unrecognized queries retires old ones.
        text = _catalog_text(catalog)
        if text is not None and (not text.strip() or
                any(any(marker in header for marker in (":", "?", "*", "/")) for header in _header_tokens(text))):
            self._save(path, learned)
            return learned
        previous = self._load(path)
        if not previous:
            return learned
        caps = {cap.id: cap for cap in learned}
        for cap in learn_capabilities(identity, previous):
            if cap.source == "instrument catalog" and cap.id not in caps:
                caps[cap.id] = replace(cap, source="previous instrument catalog")
        return tuple(caps.values())
