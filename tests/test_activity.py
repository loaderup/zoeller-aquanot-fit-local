"""Rolling AquaNot activity and restart boundary tests."""

import json
import unittest
from datetime import UTC, datetime, timedelta
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from homeassistant.core import HomeAssistant

from custom_components.aquanot_fit.activity import (
    DAY_SECONDS,
    WEEK_SECONDS,
    ActivityHistory,
)
from custom_components.aquanot_fit.client import InvalidResponse
from custom_components.aquanot_fit.coordinator import AquaNotCoordinator

_START = datetime(2026, 1, 1, tzinfo=UTC)


def _at(seconds: int) -> datetime:
    return _START + timedelta(seconds=seconds)


class ActivityHistoryTests(unittest.TestCase):
    def test_zero_requires_observed_interval(self) -> None:
        history = ActivityHistory()
        history.record_success(_at(0), 0, 100)
        self.assertIsNone(history.runtime_window(_at(0), DAY_SECONDS).seconds)
        self.assertIsNone(history.brief_dropouts_24h(_at(0)))

        history.record_success(_at(10), 10, 100)
        window = history.runtime_window(_at(10), DAY_SECONDS)
        self.assertEqual(window.seconds, 0)
        self.assertEqual(window.coverage_seconds, 10)
        self.assertEqual(window.coverage_start, _at(0))
        self.assertFalse(window.complete)
        self.assertEqual(history.brief_dropouts_24h(_at(10)), 0)

    def test_resets_and_implausible_increases_rebaseline(self) -> None:
        history = ActivityHistory()
        for time, counter in [(0, 100), (10, 104), (20, 1), (30, 3), (40, 1000)]:
            history.record_success(_at(time), time, counter)
        window = history.runtime_window(_at(40), DAY_SECONDS)
        self.assertEqual(window.seconds, 6)
        self.assertEqual(window.coverage_seconds, 20)
        self.assertEqual(history.last_motor_runtime_increase, _at(30))

    def test_bucket_boundary_and_long_delta_are_conservative(self) -> None:
        history = ActivityHistory()
        for time, counter in [(0, 0), (10, 2), (20, 4), (DAY_SECONDS + 30, 8)]:
            history.record_success(_at(time), time, counter)
        moment = _at(DAY_SECONDS + 30)
        self.assertIsNone(history.runtime_window(moment, DAY_SECONDS).seconds)
        self.assertEqual(history.runtime_window(moment, WEEK_SECONDS).seconds, 8)
        self.assertEqual(
            history.runtime_window(moment, WEEK_SECONDS).coverage_seconds, 20
        )
        self.assertEqual(history.last_motor_runtime_increase, moment)

    def test_ambiguous_boundary_does_not_report_an_observed_zero(self) -> None:
        history = ActivityHistory()
        history.record_success(_at(0), 0, 100)
        history.record_success(_at(10), 10, 102)
        history.record_success(_at(20), 20, 102)
        window = history.runtime_window(_at(DAY_SECONDS + 5), DAY_SECONDS)
        self.assertIsNone(window.seconds)
        self.assertEqual(window.coverage_seconds, 15)

    def test_one_brief_dropout_per_recovered_run(self) -> None:
        history = ActivityHistory()
        history.record_failure(_at(0), 0)
        history.record_success(_at(10), 10, 100)
        for time in (20, 70):
            history.record_failure(_at(time), time)
        history.record_success(_at(129), 129, 100)
        self.assertEqual(history.brief_dropouts_24h(_at(129)), 1)

        for time in (139, 210, 249, 260):
            history.record_failure(_at(time), time)
        history.record_success(_at(270), 270, 100)
        self.assertEqual(history.brief_dropouts_24h(_at(270)), 1)
        self.assertEqual(history.last_failed_poll, _at(260))
        self.assertEqual(history.poll_diagnostics["brief_dropouts"], 1)
        self.assertEqual(history.poll_diagnostics["sustained_outages"], 1)

    def test_recovery_at_two_minutes_is_sustained(self) -> None:
        history = ActivityHistory()
        history.record_success(_at(0), 0, 10)
        history.record_failure(_at(10), 10)
        history.record_success(_at(120), 120, 10)
        self.assertEqual(history.poll_diagnostics["brief_dropouts"], 0)
        self.assertEqual(history.poll_diagnostics["sustained_outages"], 1)

    def test_runtime_coverage_does_not_span_more_than_sixty_seconds(self) -> None:
        history = ActivityHistory()
        for time in (0, 60, 121):
            history.record_success(_at(time), time, 10)

        self.assertEqual(
            history.runtime_window(_at(121), DAY_SECONDS).coverage_seconds, 60
        )

    def test_restart_keeps_history_without_double_counting_or_counting_startup(
        self,
    ) -> None:
        history = ActivityHistory()
        history.record_success(_at(0), 0, 10)
        history.record_success(_at(10), 10, 12)
        history.record_failure(_at(20), 20)
        stored = json.loads(json.dumps(history.dump("PUMP")))

        restarted = ActivityHistory()
        restarted.restore(stored, "PUMP", _at(25))
        self.assertEqual(restarted.last_failed_poll, _at(20))
        self.assertEqual(restarted.last_motor_runtime_increase, _at(10))
        restarted.record_failure(_at(30), 2)
        restarted.record_success(_at(40), 12, 15)
        self.assertEqual(restarted.runtime_window(_at(40), DAY_SECONDS).seconds, 5)
        self.assertEqual(
            restarted.runtime_window(_at(40), DAY_SECONDS).coverage_seconds, 10
        )
        self.assertEqual(restarted.brief_dropouts_24h(_at(40)), 0)

        other = ActivityHistory()
        other.restore(stored, "OTHER", _at(25))
        self.assertIsNone(other.last_failed_poll)
        self.assertIsNone(other.runtime_window(_at(25), DAY_SECONDS).seconds)

    def test_history_expires_on_failed_polls_and_clock_correction_does_not_add_time(
        self,
    ) -> None:
        history = ActivityHistory()
        history.record_success(_at(0), 0, 10)
        history.record_success(_at(10), 10, 12)
        history.record_success(_at(300), 20, 14)
        self.assertEqual(history.runtime_window(_at(300), DAY_SECONDS).seconds, 2)
        history.record_success(_at(5), 30, 16)
        self.assertIsNone(history.last_motor_runtime_increase)
        self.assertIsNone(history.runtime_window(_at(5), DAY_SECONDS).seconds)
        history.record_success(_at(15), 40, 19)
        self.assertEqual(history.runtime_window(_at(15), WEEK_SECONDS).seconds, 3)
        history.record_failure(_at(WEEK_SECONDS + 16), WEEK_SECONDS + 40)
        self.assertIsNone(
            history.runtime_window(_at(WEEK_SECONDS + 16), WEEK_SECONDS).seconds
        )


class PollSuccessTests(unittest.TestCase):
    def test_unknown_before_any_poll_and_real_zero_and_full_success_rates(self) -> None:
        history = ActivityHistory()
        blank = history.poll_success_24h(_at(0))
        self.assertIsNone(blank.rate)
        self.assertIsNone(blank.observed_since)
        self.assertEqual(blank.window_seconds, DAY_SECONDS)

        history.record_failure(_at(1), 1)
        failed = history.poll_success_24h(_at(1))
        self.assertEqual(
            (failed.rate, failed.successful_polls, failed.failed_polls), (0, 0, 1)
        )
        self.assertEqual(failed.observed_since, _at(1))

        history.record_success(_at(DAY_SECONDS + 1), DAY_SECONDS + 1, 0)
        recovered = history.poll_success_24h(_at(DAY_SECONDS + 1))
        self.assertEqual(
            (recovered.rate, recovered.successful_polls, recovered.failed_polls),
            (100, 1, 0),
        )

    def test_mixed_results_and_cutoff_at_exactly_twenty_four_hours(self) -> None:
        history = ActivityHistory()
        history.record_success(_at(0), 0, 0)
        history.record_failure(_at(1), 1)
        history.record_success(_at(1), 1.5, 0)
        history.record_failure(_at(10), 10)

        before_cutoff = history.poll_success_24h(_at(DAY_SECONDS - 1))
        self.assertEqual(before_cutoff.rate, 50)
        self.assertEqual(before_cutoff.observed_since, _at(0))
        at_cutoff = history.poll_success_24h(_at(DAY_SECONDS))
        self.assertAlmostEqual(at_cutoff.rate, 100 / 3)
        self.assertEqual((at_cutoff.successful_polls, at_cutoff.failed_polls), (1, 2))
        self.assertEqual(at_cutoff.observed_since, _at(1))
        self.assertIsNone(history.poll_success_24h(_at(DAY_SECONDS + 10)).rate)

    def test_restore_outcomes_without_restoring_session_diagnostics(self) -> None:
        history = ActivityHistory()
        history.record_failure(_at(1), 1)
        history.record_success(_at(10), 10, 1)
        stored = json.loads(json.dumps(history.dump("PUMP")))

        restarted = ActivityHistory()
        restarted.restore(stored, "PUMP", _at(15))
        self.assertEqual(restarted.poll_success_24h(_at(15)).rate, 50)
        self.assertEqual(restarted.poll_diagnostics["successful_polls"], 0)
        self.assertEqual(restarted.poll_diagnostics["failed_polls"], 0)
        restarted.record_success(_at(20), 2, 1)
        self.assertAlmostEqual(restarted.poll_success_24h(_at(20)).rate, 200 / 3)

        other = ActivityHistory()
        other.restore(stored, "OTHER", _at(15))
        self.assertIsNone(other.poll_success_24h(_at(15)).rate)

    def test_pre_upgrade_history_does_not_invent_poll_outcomes(self) -> None:
        history = ActivityHistory()
        history.record_failure(_at(1), 1)
        history.record_success(_at(10), 10, 1)
        older_record = history.dump("PUMP")
        older_record.pop("poll_results")

        upgraded = ActivityHistory()
        upgraded.restore(older_record, "PUMP", _at(20))
        self.assertEqual(upgraded.last_failed_poll, _at(1))
        self.assertIsNone(upgraded.poll_success_24h(_at(20)).rate)
        upgraded.record_success(_at(21), 1, 1)
        self.assertEqual(upgraded.poll_success_24h(_at(21)).rate, 100)

    def test_backward_clock_removes_future_results_and_forward_clock_expires_them(
        self,
    ) -> None:
        history = ActivityHistory()
        history.record_success(_at(0), 0, 1)
        history.record_failure(_at(10), 10)
        history.record_success(_at(5), 20, 1)

        corrected = history.poll_success_24h(_at(10))
        self.assertEqual((corrected.successful_polls, corrected.failed_polls), (2, 0))
        self.assertEqual(corrected.rate, 100)

        history.record_failure(_at(DAY_SECONDS + 5), 30)
        advanced = history.poll_success_24h(_at(DAY_SECONDS + 5))
        self.assertEqual((advanced.successful_polls, advanced.failed_polls), (0, 1))
        self.assertEqual(advanced.rate, 0)


class CoordinatorPollSuccessTests(unittest.IsolatedAsyncioTestCase):
    async def test_counts_completed_polls_once_regardless_of_transport_attempts(
        self,
    ) -> None:
        config_dir = TemporaryDirectory()
        self.addCleanup(config_dir.cleanup)
        hass = HomeAssistant(config_dir.name)
        entry = SimpleNamespace(
            entry_id="synthetic-poll-outcomes",
            data={"host": "192.168.25.67"},
            pref_disable_polling=True,
            async_on_unload=Mock(),
        )
        reading = SimpleNamespace(
            device_id="PUMP",
            firmware="1.44",
            battery_voltage=13.2,
            charge_current=0.1,
            motor_current=0,
            motor_runtime=1,
            system_runtime=60,
        )
        with patch("custom_components.aquanot_fit.coordinator.async_get_clientsession"):
            coordinator = AquaNotCoordinator(hass, entry, "PUMP")
        self.addAsyncCleanup(coordinator.async_shutdown)
        read_attempts = AsyncMock(
            side_effect=[
                TimeoutError(),
                reading,
                TimeoutError(),
                TimeoutError(),
                InvalidResponse("synthetic malformed sample"),
                SimpleNamespace(device_id="OTHER"),
            ]
        )
        with (
            patch.object(coordinator._client, "_read_once", read_attempts),
            patch("custom_components.aquanot_fit.client.sleep", new_callable=AsyncMock),
        ):
            for _ in range(4):
                await coordinator.async_refresh()

        self.assertEqual(read_attempts.await_count, 6)
        summary = coordinator.poll_success_last_24h
        self.assertEqual((summary.successful_polls, summary.failed_polls), (1, 3))
        self.assertEqual(summary.rate, 25)


if __name__ == "__main__":
    unittest.main()
