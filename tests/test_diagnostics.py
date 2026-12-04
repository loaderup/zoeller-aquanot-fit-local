"""Verify authorization and the exact export schema using synthetic data."""

from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, Mock

from homeassistant.components import frontend, websocket_api
from homeassistant.exceptions import Unauthorized

from custom_components.aquanot_fit import async_setup
from custom_components.aquanot_fit.const import DOMAIN
from custom_components.aquanot_fit.diagnostics import async_register_diagnostics

_COMMAND = f"{DOMAIN}/diagnostics"
_REQUEST = {"id": 1, "type": _COMMAND}


class DiagnosticsPanelTests(IsolatedAsyncioTestCase):
    async def test_admin_panel_is_linked_from_integration(self) -> None:
        hass = SimpleNamespace(
            data={},
            http=SimpleNamespace(async_register_static_paths=AsyncMock()),
            bus=SimpleNamespace(async_fire=Mock()),
        )

        self.assertTrue(await async_setup(hass, {}))

        panels = hass.data[frontend.DATA_PANELS]
        panel = panels["aquanot-fit-diagnostics"].to_response()
        self.assertEqual(panel["config_panel_domain"], DOMAIN)
        self.assertTrue(panel["require_admin"])
        self.assertIsNone(panel["title"])
        hass.http.async_register_static_paths.assert_awaited_once()
        [script] = hass.http.async_register_static_paths.await_args.args[0]
        self.assertEqual(script.url_path, "/aquanot-fit-diagnostics-panel.js")
        component = panel["config"]["_panel_custom"]
        self.assertEqual(component["module_url"], script.url_path)
        self.assertEqual(component["name"], "aquanot-fit-integration-diagnostics")
        self.assertIn(
            f'customElements.define("{component["name"]}",',
            Path(script.path).read_text(encoding="utf-8"),
        )
        self.assertIn(_COMMAND, hass.data[websocket_api.DOMAIN])


class DiagnosticsTests(TestCase):
    def setUp(self) -> None:
        self.entry = SimpleNamespace(
            entry_id="SYNTHETIC-ENTRY-ID",
            title="Synthetic private fixture name",
            data={"host": "192.0.2.10", "token": "SYNTHETIC-TOKEN"},
            runtime_data=SimpleNamespace(
                data=SimpleNamespace(
                    device_id="SYNTHETIC-ID",
                    firmware="1.44.2",
                    battery_voltage=12.34,
                    alarms=32,
                ),
                status="stale",
                last_failure_classification="timeout",
                last_failure_reason="Synthetic request detail for 192.0.2.10",
                last_successful_reading="2031-02-03T04:05:06Z",
                poll_diagnostics={
                    "successful_polls": 41,
                    "failed_polls": 9,
                    "brief_dropouts": 3,
                    "sustained_outages": 1,
                    "extra_private_key": "outside the allowlist",
                },
            ),
        )
        self.hass = SimpleNamespace(
            config_entries=SimpleNamespace(
                async_entries=Mock(return_value=[self.entry])
            ),
            data={},
        )
        async_register_diagnostics(self.hass)
        self.handler, _schema = self.hass.data[websocket_api.DOMAIN][_COMMAND]

    def _admin_export(self) -> dict:
        connection = SimpleNamespace(
            user=SimpleNamespace(is_admin=True), send_result=Mock()
        )
        self.handler(self.hass, connection, _REQUEST)
        connection.send_result.assert_called_once()
        request_id, report = connection.send_result.call_args.args
        self.assertEqual(request_id, _REQUEST["id"])
        return report

    def test_admin_gets_only_allowlisted_fields_for_each_entry(self) -> None:
        self.hass.config_entries.async_entries.return_value.append(
            SimpleNamespace(
                entry_id="OTHER-SYNTHETIC-ENTRY", title="Other private name"
            )
        )
        self.assertEqual(
            self._admin_export(),
            {
                "schema_version": 1,
                "controllers": [
                    {
                        "firmware": "1.44.2",
                        "connection_status": "stale",
                        "last_poll_failure": "timeout",
                        "poll_counts": {
                            "successful_polls": 41,
                            "failed_polls": 9,
                            "brief_dropouts": 3,
                            "sustained_outages": 1,
                        },
                    },
                    {
                        "firmware": None,
                        "connection_status": "not_loaded",
                        "last_poll_failure": None,
                        "poll_counts": {
                            "successful_polls": None,
                            "failed_polls": None,
                            "brief_dropouts": None,
                            "sustained_outages": None,
                        },
                    },
                ],
            },
        )
        self.hass.config_entries.async_entries.assert_called_once_with(DOMAIN)

    def test_non_admin_cannot_read_a_report(self) -> None:
        for user in (None, SimpleNamespace(is_admin=False)):
            with self.subTest(user=user):
                connection = SimpleNamespace(user=user, send_result=Mock())
                with self.assertRaises(Unauthorized):
                    self.handler(self.hass, connection, _REQUEST)
                connection.send_result.assert_not_called()
        self.hass.config_entries.async_entries.assert_not_called()

    def test_private_suffixes_and_invalid_scalar_types_are_omitted(self) -> None:
        coordinator = self.entry.runtime_data
        coordinator.status = "offline with private suffix"
        coordinator.last_failure_classification = {"private": "context"}
        coordinator.poll_diagnostics = {
            "successful_polls": True,
            "failed_polls": "private user text",
            "brief_dropouts": -1,
            "sustained_outages": 2**32,
        }
        for version in ("1.44-PRIVATE-ID", "192.0.2.10", "2031.2.3", "not a version"):
            with self.subTest(version=version):
                coordinator.data.firmware = version
                report = self._admin_export()["controllers"][0]
                self.assertEqual(
                    report,
                    {
                        "firmware": None,
                        "connection_status": "unknown",
                        "last_poll_failure": None,
                        "poll_counts": {
                            "successful_polls": None,
                            "failed_polls": None,
                            "brief_dropouts": None,
                            "sustained_outages": None,
                        },
                    },
                )
