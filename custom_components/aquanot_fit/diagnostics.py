"""Export a private support report without the Core diagnostics envelope."""

import re
from typing import TypedDict

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from .const import DOMAIN
from .coordinator import AquaNotCoordinator

_COMMAND = f"{DOMAIN}/diagnostics"
_FIRMWARE_VERSION = re.compile(r"[0-9]{1,3}\.[0-9]{1,4}(?:\.[0-9]{1,4})?")
_CONNECTION_STATES = frozenset({"live", "stale", "offline"})
_FAILURE_CODES = frozenset(
    {
        "timeout",
        "connection",
        "http",
        "invalid_telemetry",
        "wrong_controller",
        "unexpected",
    }
)
_POLL_COUNT_KEYS = (
    "successful_polls",
    "failed_polls",
    "brief_dropouts",
    "sustained_outages",
)


class _ControllerReport(TypedDict):
    firmware: str | None
    connection_status: str
    last_poll_failure: str | None
    poll_counts: dict[str, int | None]


def _count(value: object) -> int | None:
    """Allow only bounded integer values from known aggregate counters."""
    return value if type(value) is int and 0 <= value <= 0xFFFFFFFF else None


def _controller_report(coordinator: AquaNotCoordinator | None) -> _ControllerReport:
    """Select only fields that are safe to share in a public support report."""
    if coordinator is None:
        return {
            "firmware": None,
            "connection_status": "not_loaded",
            "last_poll_failure": None,
            "poll_counts": dict.fromkeys(_POLL_COUNT_KEYS),
        }

    firmware = coordinator.data.firmware if coordinator.data is not None else None
    state = coordinator.status
    failure = coordinator.last_failure_classification
    counts = coordinator.poll_diagnostics

    return {
        "firmware": (
            firmware
            if isinstance(firmware, str) and _FIRMWARE_VERSION.fullmatch(firmware)
            else None
        ),
        "connection_status": (
            state
            if isinstance(state, str) and state in _CONNECTION_STATES
            else "unknown"
        ),
        "last_poll_failure": (
            failure if isinstance(failure, str) and failure in _FAILURE_CODES else None
        ),
        "poll_counts": {key: _count(counts.get(key)) for key in _POLL_COUNT_KEYS},
    }


@websocket_api.require_admin
@websocket_api.websocket_command({"type": _COMMAND})
@callback
def websocket_diagnostics(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    """Return only the safe report for the admin diagnostics panel."""
    connection.send_result(
        msg["id"],
        {
            "schema_version": 1,
            "controllers": [
                _controller_report(getattr(entry, "runtime_data", None))
                for entry in hass.config_entries.async_entries(DOMAIN)
            ],
        },
    )


@callback
def async_register_diagnostics(hass: HomeAssistant) -> None:
    """Register the private admin-only diagnostics API during setup."""
    websocket_api.async_register_command(hass, websocket_diagnostics)
