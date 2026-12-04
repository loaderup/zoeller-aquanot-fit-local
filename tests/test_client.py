"""Unit tests using synthetic responses only."""

from __future__ import annotations

from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import ClientConnectionError

from custom_components.aquanot_fit.client import (
    AquaNotClient,
    CannotConnect,
    InvalidHost,
    InvalidResponse,
    normalize_host,
    parse_reading,
)

_SYNTHETIC_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<response>
  <deviceid>SYNTHETIC123</deviceid><firm>1.44</firm>
  <batteryv>1315</batteryv><chargei>9</chargei><motori>41</motori>
  <mrt>127</mrt><nt>12045</nt><ofc>23</ofc><hi>4</hi>
  <of>1</of><hiwaterfloat>1</hiwaterfloat><pump>1</pump><chargestate>1</chargestate>
  <alarms>32</alarms><latched>64</latched><status>32</status><prmissing>0</prmissing>
</response>"""


class ReadingTests(TestCase):
    def test_unit_conversions_and_alarm_polarity(self) -> None:
        reading = parse_reading(_SYNTHETIC_XML)
        self.assertEqual(reading.device_id, "SYNTHETIC123")
        self.assertEqual(reading.firmware, "1.44")
        self.assertEqual(reading.battery_voltage, 13.15)
        self.assertEqual(reading.charge_current, 0.9)
        self.assertEqual(reading.motor_current, 4.1)
        self.assertEqual(reading.motor_runtime, 12.7)
        self.assertEqual(reading.system_runtime, 1204.5)
        self.assertEqual(reading.operational_float_count, 23)
        self.assertEqual(reading.high_water_float_count, 4)
        self.assertTrue(reading.operational_float_closed)
        self.assertFalse(reading.high_water_float_closed)
        self.assertTrue(reading.pump_running)
        self.assertTrue(reading.charger_active)
        self.assertEqual(reading.alarms, 32)
        self.assertEqual(reading.latched_alarms, 64)
        self.assertTrue(reading.primary_power_missing)

    def test_disconnected_battery_has_no_voltage_value(self) -> None:
        cases = [b"0", b"47", b"-200"]
        for raw in cases:
            with self.subTest(raw=raw):
                sample = _SYNTHETIC_XML.replace(b"<batteryv>1315", b"<batteryv>" + raw)
                self.assertIsNone(parse_reading(sample).battery_voltage)

    def test_primary_power_uses_either_valid_field(self) -> None:
        status_only = _SYNTHETIC_XML.replace(b"<prmissing>0</prmissing>", b"")
        direct_only = _SYNTHETIC_XML.replace(b"<status>32</status>", b"")
        self.assertTrue(parse_reading(status_only).primary_power_missing)
        self.assertFalse(parse_reading(direct_only).primary_power_missing)
        self.assertTrue(
            parse_reading(
                direct_only.replace(b"<prmissing>0", b"<prmissing>1")
            ).primary_power_missing
        )
        with self.assertRaises(InvalidResponse):
            parse_reading(status_only.replace(b"<status>32</status>", b""))

    def test_rejects_incomplete_or_ambiguous_alarm_samples(self) -> None:
        cases = (
            _SYNTHETIC_XML.replace(b"<alarms>32</alarms>", b""),
            _SYNTHETIC_XML.replace(b"<latched>64</latched>", b""),
            _SYNTHETIC_XML.replace(b"<alarms>32", b"<alarms>-1"),
            _SYNTHETIC_XML.replace(b"<alarms>32", b"<alarms>4294967296"),
            _SYNTHETIC_XML.replace(b"<pump>1", b"<pump>3"),
            _SYNTHETIC_XML.replace(
                b"<alarms>32</alarms>", b"<alarms>0</alarms><alarms>32</alarms>"
            ),
            _SYNTHETIC_XML.replace(
                b"<alarms>32</alarms>", b"<alarms>32<tag/></alarms>"
            ),
        )
        for sample in cases:
            with self.subTest(sample=sample), self.assertRaises(InvalidResponse):
                parse_reading(sample)

    def test_rejects_html_invalid_xml_and_dtd(self) -> None:
        cases = (
            b"<html></html>",
            _SYNTHETIC_XML[:-6],
            _SYNTHETIC_XML + b"\x00",
            _SYNTHETIC_XML.replace(
                b"<response>",
                b'<!DOCTYPE response [<!ENTITY sample "TEST">]><response>',
            ),
            _SYNTHETIC_XML.decode("ascii").encode("utf-16"),
        )
        for sample in cases:
            with self.subTest(sample=sample), self.assertRaises(InvalidResponse):
                parse_reading(sample)


class AddressTests(TestCase):
    def test_accepts_private_ipv4_literals(self) -> None:
        self.assertEqual(normalize_host(" 10.23.45.67 "), "10.23.45.67")
        self.assertEqual(normalize_host("172.16.45.67"), "172.16.45.67")
        self.assertEqual(normalize_host("192.168.25.67"), "192.168.25.67")

    def test_rejects_non_lan_addresses_and_url_parts(self) -> None:
        for host in (
            "127.0.0.1",
            "169.254.169.254",
            "192.0.2.10",
            "fc00::1",
            "pump.example.invalid",
            "http://10.23.45.67",
            "10.23.45.67:81",
            "10.23.45.67/status.xml",
            "",
            "10.023.45.67",
        ):
            with self.subTest(host=host), self.assertRaises(InvalidHost):
                normalize_host(host)


class ClientTests(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.session = MagicMock()
        self.client = AquaNotClient(self.session, "10.23.45.67")
        self.response = MagicMock(status=200)
        self.session.get.return_value.__aenter__.return_value = self.response

    def set_chunks(self, *parts: bytes) -> None:
        async def chunks(_: int):
            for part in parts:
                yield part

        self.response.content.iter_chunked.side_effect = chunks

    async def test_get_reads_split_xml_without_following_redirects(self) -> None:
        self.set_chunks(_SYNTHETIC_XML[:17], _SYNTHETIC_XML[17:])
        sample = await self.client.read()
        self.assertEqual(sample.alarms, 32)
        self.session.get.assert_called_once()
        args, kwargs = self.session.get.call_args
        self.assertEqual(args, ("http://10.23.45.67/status.xml",))
        self.assertFalse(kwargs["allow_redirects"])
        self.assertFalse(kwargs["auto_decompress"])
        self.assertEqual(kwargs["headers"]["Connection"], "close")
        self.assertGreater(kwargs["timeout"].total, 0)

    async def test_rejects_redirect_and_does_not_read_alternate_target(self) -> None:
        self.response.status = 302
        with self.assertRaisesRegex(CannotConnect, "HTTP 302"):
            await self.client.read()
        self.session.get.assert_called_once()
        self.response.content.iter_chunked.assert_not_called()

    async def test_rejects_oversize_response_while_streaming(self) -> None:
        self.set_chunks(b" " * 4096, b" " * 4096, b" " * 4096, b" " * 4096, b" ")
        with self.assertRaisesRegex(InvalidResponse, "too large"):
            await self.client.read()
        self.session.get.assert_called_once()

    async def test_retry_returns_fresh_telemetry_after_timeout(self) -> None:
        self.set_chunks(_SYNTHETIC_XML)
        self.session.get.side_effect = [TimeoutError(), self.session.get.return_value]
        with patch(
            "custom_components.aquanot_fit.client.sleep", new_callable=AsyncMock
        ) as pause:
            sample = await self.client.read()
        self.assertEqual(sample.alarms, 32)
        self.assertEqual(self.session.get.call_count, 2)
        pause.assert_awaited_once()

    async def test_transport_error_stops_after_one_retry_without_leaking_context(
        self,
    ) -> None:
        self.session.get.side_effect = ClientConnectionError(
            "synthetic private context"
        )
        with (
            patch(
                "custom_components.aquanot_fit.client.sleep", new_callable=AsyncMock
            ) as pause,
            self.assertRaisesRegex(
                CannotConnect, "Controller connection failed after one retry"
            ) as error,
        ):
            await self.client.read()
        self.assertEqual(self.session.get.call_count, 2)
        pause.assert_awaited_once()
        self.assertTrue(error.exception.__suppress_context__)
