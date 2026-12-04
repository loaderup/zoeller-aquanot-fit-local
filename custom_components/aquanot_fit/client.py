"""Read the AquaNot Fit controller's local telemetry."""

from __future__ import annotations

import re
from asyncio import sleep
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network
from xml.etree import ElementTree

from aiohttp import (
    ClientConnectionError,
    ClientError,
    ClientPayloadError,
    ClientSession,
    ClientTimeout,
)

_PRIVATE_NETWORKS = (
    IPv4Network("10.0.0.0/8"),
    IPv4Network("172.16.0.0/12"),
    IPv4Network("192.168.0.0/16"),
)
_MAX_RESPONSE_BYTES = 16_384
_TIMEOUT = ClientTimeout(total=4)
_RETRY_DELAY = 0.75
_TRANSIENT_ERRORS = (TimeoutError, ClientConnectionError, ClientPayloadError)
_DEVICE_ID = re.compile(r"[A-Za-z0-9_-]{4,64}")
_FIRMWARE = re.compile(r"[0-9]{1,3}(?:\.[0-9]{1,4}){1,2}(?:[A-Za-z0-9._-]{1,16})?")
_INTEGER = re.compile(r"-?[0-9]{1,10}")
_XML_DECLARATION = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)


class AquaNotError(Exception):
    """Base error for local pump telemetry."""


class InvalidHost(AquaNotError):
    """The address is outside the supported private IPv4 ranges."""


class CannotConnect(AquaNotError):
    """The local controller could not be read."""


class InvalidResponse(AquaNotError):
    """The response does not contain valid pump telemetry."""


@dataclass(frozen=True)
class AquaNotReading:
    """A validated sample, with readings in volts, amperes and seconds."""

    device_id: str
    firmware: str
    battery_voltage: float | None
    charge_current: float
    motor_current: float
    motor_runtime: float
    system_runtime: float
    operational_float_closed: bool
    high_water_float_closed: bool
    operational_float_count: int
    high_water_float_count: int
    pump_running: bool
    charger_active: bool
    alarms: int
    latched_alarms: int
    primary_power_missing: bool


def normalize_host(host: str) -> str:
    """Accept a literal address on a private IPv4 network."""
    try:
        address = IPv4Address(host.strip())
    except ValueError:
        raise InvalidHost("Enter a private IPv4 address for the controller") from None
    if not any(address in network for network in _PRIVATE_NETWORKS):
        raise InvalidHost("Enter a private IPv4 address for the controller")
    return str(address)


def _field(root: ElementTree.Element, key: str) -> str | None:
    matches = root.findall(key)
    if not matches:
        return None
    # Nested or repeated fields cannot be interpreted as a single measurement.
    if len(matches) != 1 or len(matches[0]) or not matches[0].text:
        raise InvalidResponse(f"Invalid telemetry field: {key}")
    return matches[0].text.strip()


def _integer(value: str | None, key: str, *, minimum: int = 0) -> int:
    if value is None or not _INTEGER.fullmatch(value):
        raise InvalidResponse(f"Invalid telemetry field: {key}")
    number = int(value)
    if not minimum <= number <= 0xFFFFFFFF:
        raise InvalidResponse(f"Invalid telemetry field: {key}")
    return number


def _flag(value: str | None, key: str) -> bool:
    if value not in ("0", "1"):
        raise InvalidResponse(f"Invalid telemetry flag: {key}")
    return value == "1"


def _primary_power_missing(root: ElementTree.Element) -> bool:
    direct = _field(root, "prmissing")
    status = _field(root, "status")
    if direct is None and status is None:
        raise InvalidResponse("Missing primary power status")
    explicit_loss = _flag(direct, "prmissing") if direct is not None else False
    status_loss = bool(_integer(status, "status") & 32) if status is not None else False
    return explicit_loss or status_loss


def parse_reading(payload: bytes) -> AquaNotReading:
    """Parse one snapshot without accepting partial alarm state."""
    if len(payload) > _MAX_RESPONSE_BYTES or b"\x00" in payload:
        raise InvalidResponse("Unexpected telemetry encoding or size")
    try:
        document = payload.decode("utf-8-sig")
        if _XML_DECLARATION.search(document):
            raise InvalidResponse("Unexpected XML declaration in telemetry")
        root = ElementTree.fromstring(document)
    except (UnicodeError, ElementTree.ParseError, ValueError):
        raise InvalidResponse("Invalid XML telemetry") from None

    if root.tag != "response":
        raise InvalidResponse("Unexpected telemetry response")
    device_id = _field(root, "deviceid")
    firmware = _field(root, "firm")
    if not device_id or not _DEVICE_ID.fullmatch(device_id):
        raise InvalidResponse("Invalid controller identifier")
    if not firmware or not _FIRMWARE.fullmatch(firmware):
        raise InvalidResponse("Invalid controller firmware version")
    battery = _integer(_field(root, "batteryv"), "batteryv", minimum=-0x80000000)

    return AquaNotReading(
        device_id=device_id,
        firmware=firmware,
        battery_voltage=battery / 100 if battery >= 100 else None,
        charge_current=_integer(_field(root, "chargei"), "chargei") / 10,
        motor_current=_integer(_field(root, "motori"), "motori") / 10,
        motor_runtime=_integer(_field(root, "mrt"), "mrt") / 10,
        system_runtime=_integer(_field(root, "nt"), "nt") / 10,
        operational_float_closed=_flag(_field(root, "of"), "of"),
        high_water_float_closed=not _flag(_field(root, "hiwaterfloat"), "hiwaterfloat"),
        operational_float_count=_integer(_field(root, "ofc"), "ofc"),
        high_water_float_count=_integer(_field(root, "hi"), "hi"),
        pump_running=_flag(_field(root, "pump"), "pump"),
        charger_active=_flag(_field(root, "chargestate"), "chargestate"),
        alarms=_integer(_field(root, "alarms"), "alarms"),
        latched_alarms=_integer(_field(root, "latched"), "latched"),
        primary_power_missing=_primary_power_missing(root),
    )


class AquaNotClient:
    """Read a single controller over the local network."""

    def __init__(self, session: ClientSession, host: str) -> None:
        self._session = session
        self._url = f"http://{normalize_host(host)}/status.xml"

    async def read(self) -> AquaNotReading:
        """Retry a transient connection failure once within the polling interval."""
        try:
            try:
                return await self._read_once()
            except _TRANSIENT_ERRORS:
                await sleep(_RETRY_DELAY)
                return await self._read_once()
        except TimeoutError:
            raise CannotConnect("Controller timed out after one retry") from None
        except (ClientConnectionError, ClientPayloadError):
            raise CannotConnect(
                "Controller connection failed after one retry"
            ) from None
        except ClientError:
            raise CannotConnect("Could not read controller telemetry") from None

    async def _read_once(self) -> AquaNotReading:
        """Fetch and validate one bounded, read-only snapshot."""
        body = bytearray()
        async with self._session.get(
            self._url,
            allow_redirects=False,
            auto_decompress=False,
            headers={"Accept-Encoding": "identity", "Connection": "close"},
            raise_for_status=False,
            timeout=_TIMEOUT,
        ) as response:
            if response.status != 200:
                raise CannotConnect(f"Controller returned HTTP {response.status}")
            async for chunk in response.content.iter_chunked(4096):
                if len(body) + len(chunk) > _MAX_RESPONSE_BYTES:
                    raise InvalidResponse("Telemetry response is too large")
                body.extend(chunk)
        return parse_reading(bytes(body))
