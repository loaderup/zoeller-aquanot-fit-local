"""Bounded history of verified motor-counter and polling activity."""

from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import DOMAIN, OFFLINE_AFTER_SECONDS

DAY_SECONDS = 86_400
WEEK_SECONDS = 7 * DAY_SECONDS
_MAX_OBSERVATION_GAP_SECONDS = 60
_RUNTIME_BUCKET_SECONDS = 60
_MAX_RUNTIME_BUCKETS = WEEK_SECONDS // _RUNTIME_BUCKET_SECONDS + 1
_MAX_COVERAGE_SPANS = 4096
_MAX_DROPOUTS = DAY_SECONDS // 10


@dataclass(frozen=True, slots=True)
class ActivityWindow:
    """Counter deltas and verified observation coverage in one window."""

    seconds: float | None
    coverage_seconds: int
    window_seconds: int
    coverage_start: datetime | None

    @property
    def complete(self) -> bool:
        """Return whether the entire window has verified coverage."""
        return self.coverage_seconds >= self.window_seconds


@dataclass(frozen=True, slots=True)
class PollSuccessWindow:
    """Successful and failed coordinator polls in the rolling window."""

    rate: float | None
    successful_polls: int
    failed_polls: int
    window_seconds: int
    observed_since: datetime | None


def activity_cache_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    """Open the private activity history for one config entry."""
    return Store(
        hass, 1, f"{DOMAIN}.{entry_id}.activity", private=True, atomic_writes=True
    )


def _epoch(when: datetime) -> int:
    return int(when.timestamp())


def _datetime(timestamp: int | None) -> datetime | None:
    return None if timestamp is None else datetime.fromtimestamp(timestamp, UTC)


def _integer_at_most(value: object, maximum: int) -> int | None:
    if type(value) is int and 0 <= value <= maximum:
        return value
    return None


class ActivityHistory:
    """Track rolling counter deltas and communication gaps without extra polls."""

    def __init__(self) -> None:
        self._runtime: deque[tuple[int, int, int]] = deque(maxlen=_MAX_RUNTIME_BUCKETS)
        self._coverage: deque[tuple[int, int]] = deque(maxlen=_MAX_COVERAGE_SPANS)
        self._dropouts: deque[int] = deque(maxlen=_MAX_DROPOUTS)
        self._poll_results: deque[tuple[int, int, int]] = deque(maxlen=DAY_SECONDS)
        self._baseline: tuple[int, int] | None = None
        self._last_increase: int | None = None
        self._last_failure: int | None = None
        self._last_wall: int | None = None
        self._last_success_tick: float | None = None
        self._failed_run = False
        self._sustained_run = False
        self._poll_counts = {
            "successful_polls": 0,
            "failed_polls": 0,
            "brief_dropouts": 0,
            "sustained_outages": 0,
        }

    @property
    def last_motor_runtime_increase(self) -> datetime | None:
        """Return when HA last observed the cumulative motor counter increase."""
        return _datetime(self._last_increase)

    @property
    def last_failed_poll(self) -> datetime | None:
        """Return when HA last failed to verify a poll."""
        return _datetime(self._last_failure)

    @property
    def poll_diagnostics(self) -> dict[str, int]:
        """Return only numeric counters accumulated in this session."""
        return self._poll_counts.copy()

    def record_failure(self, when: datetime, tick: float) -> None:
        """Record a failed poll and identify sustained loss once per run."""
        now = self._advance(when)
        self._last_failure = now
        self._poll_counts["failed_polls"] += 1
        self._add_poll_results(now, 0, 1)
        if self._last_success_tick is not None:
            self._failed_run = True
            self._record_sustained_loss(tick)

    def record_success(self, when: datetime, tick: float, motor_runtime: float) -> None:
        """Advance history from one verified cumulative motor counter sample."""
        now = self._advance(when)
        counter = round(motor_runtime * 10)
        self._poll_counts["successful_polls"] += 1
        self._add_poll_results(now, 1, 0)
        elapsed = None
        if self._last_success_tick is not None:
            elapsed = tick - self._last_success_tick
            if self._failed_run:
                self._record_sustained_loss(tick)
                if not self._sustained_run:
                    self._dropouts.append(now)
                    self._poll_counts["brief_dropouts"] += 1

        if self._baseline is not None:
            start, previous = self._baseline
            span = now - start
            delta = counter - previous
            # A large civil-clock correction cannot establish the time of a delta.
            consistent_clock = elapsed is None or abs(span - elapsed) <= 5
            # Allow a poll interval for device reporting cadence and time rounding.
            plausible_delta = 0 <= delta <= (span + 10) * 10
            if span >= 0 and consistent_clock and plausible_delta:
                if delta:
                    if span <= WEEK_SECONDS:
                        self._add_runtime(start, now, delta)
                    self._last_increase = now
                if (
                    0 < span <= _MAX_OBSERVATION_GAP_SECONDS
                    and elapsed is not None
                    and not self._failed_run
                ):
                    self._add_coverage(start, now)
        self._baseline = (now, counter)
        self._last_success_tick = tick
        self._failed_run = False
        self._sustained_run = False

    def _record_sustained_loss(self, tick: float) -> None:
        if (
            self._last_success_tick is not None
            and not self._sustained_run
            and tick - self._last_success_tick >= OFFLINE_AFTER_SECONDS
        ):
            self._sustained_run = True
            self._poll_counts["sustained_outages"] += 1

    def _add_runtime(self, start: int, end: int, deciseconds: int) -> None:
        if self._runtime:
            earlier_start, earlier_end, earlier_delta = self._runtime[-1]
            if earlier_end // _RUNTIME_BUCKET_SECONDS == end // _RUNTIME_BUCKET_SECONDS:
                self._runtime[-1] = (
                    min(earlier_start, start),
                    end,
                    earlier_delta + deciseconds,
                )
                return
        self._runtime.append((start, end, deciseconds))

    def _add_coverage(self, start: int, end: int) -> None:
        if self._coverage and self._coverage[-1][1] >= start:
            earlier_start, earlier_end = self._coverage[-1]
            self._coverage[-1] = (earlier_start, max(earlier_end, end))
        else:
            self._coverage.append((start, end))

    def _add_poll_results(self, second: int, successes: int, failures: int) -> None:
        if self._poll_results and self._poll_results[-1][0] == second:
            _, previous_successes, previous_failures = self._poll_results[-1]
            self._poll_results[-1] = (
                second,
                successes + previous_successes,
                failures + previous_failures,
            )
        else:
            self._poll_results.append((second, successes, failures))

    def poll_success_24h(self, when: datetime) -> PollSuccessWindow:
        """Summarize all completed polls with recorded seconds in (now−24h, now]."""
        now = _epoch(when)
        cutoff = now - DAY_SECONDS
        observed_since = None
        successes = failures = 0
        for second, successful, failed in self._poll_results:
            if cutoff < second <= now:
                if observed_since is None:
                    observed_since = second
                successes += successful
                failures += failed
        polls = successes + failures
        return PollSuccessWindow(
            rate=100 * successes / polls if polls else None,
            successful_polls=successes,
            failed_polls=failures,
            window_seconds=DAY_SECONDS,
            observed_since=_datetime(observed_since),
        )

    def runtime_window(self, when: datetime, window_seconds: int) -> ActivityWindow:
        """Summarize whole observed deltas and coverage in the requested window."""
        now = _epoch(when)
        cutoff = now - window_seconds
        total = sum(
            delta
            for start, end, delta in self._runtime
            if cutoff <= start <= end <= now
        )
        crosses_boundary = any(
            start < cutoff < end <= now for start, end, _ in self._runtime
        )
        covered = 0
        coverage_start = None
        for start, end in self._coverage:
            interval_start = max(start, cutoff)
            interval_end = min(end, now)
            if interval_start < interval_end:
                if coverage_start is None:
                    coverage_start = interval_start
                covered += interval_end - interval_start
        return ActivityWindow(
            seconds=total / 10 if total or (covered and not crosses_boundary) else None,
            coverage_seconds=covered,
            window_seconds=window_seconds,
            coverage_start=_datetime(coverage_start),
        )

    def brief_dropouts_24h(self, when: datetime) -> int | None:
        """Return recovered brief outages, or unknown with no observed window."""
        now = _epoch(when)
        count = sum(now - DAY_SECONDS < event <= now for event in self._dropouts)
        if count or any(
            start < now and end > now - DAY_SECONDS for start, end in self._coverage
        ):
            return count
        return None

    def _advance(self, when: datetime) -> int:
        now = _epoch(when)
        if self._last_wall is not None and now < self._last_wall:
            while self._runtime and self._runtime[-1][1] > now:
                self._runtime.pop()
            while self._coverage and self._coverage[-1][1] > now:
                self._coverage.pop()
            while self._dropouts and self._dropouts[-1] > now:
                self._dropouts.pop()
            while self._poll_results and self._poll_results[-1][0] > now:
                self._poll_results.pop()
            self._baseline = None
            self._last_increase = _integer_at_most(self._last_increase, now)
            self._last_failure = _integer_at_most(self._last_failure, now)
        while self._runtime and self._runtime[0][1] < now - WEEK_SECONDS:
            self._runtime.popleft()
        while self._coverage and self._coverage[0][1] <= now - WEEK_SECONDS:
            self._coverage.popleft()
        while self._dropouts and self._dropouts[0] <= now - DAY_SECONDS:
            self._dropouts.popleft()
        while self._poll_results and self._poll_results[0][0] <= now - DAY_SECONDS:
            self._poll_results.popleft()
        self._last_wall = now
        return now

    def dump(self, device_id: str) -> dict[str, Any]:
        """Serialize numeric history and its own matching counter baseline."""
        return {
            "device_id": device_id,
            "baseline": self._baseline,
            "last_increase": self._last_increase,
            "last_failure": self._last_failure,
            "runtime": list(self._runtime),
            "coverage": list(self._coverage),
            "dropouts": list(self._dropouts),
            "poll_results": list(self._poll_results),
        }

    def restore(self, record: object, device_id: str, when: datetime) -> None:
        """Restore same-device history without inferring a live session."""
        if not isinstance(record, dict) or record.get("device_id") != device_id:
            return
        now = _epoch(when)
        baseline = _stored_rows([record.get("baseline")], 2, 1)
        if baseline and baseline[0][0] <= now:
            self._baseline = (baseline[0][0], baseline[0][1])
        self._last_increase = _integer_at_most(record.get("last_increase"), now)
        self._last_failure = _integer_at_most(record.get("last_failure"), now)

        rows = _stored_rows(record.get("runtime"), 3, _MAX_RUNTIME_BUCKETS)
        for start, end, delta in sorted(rows, key=lambda row: row[1]):
            if now - WEEK_SECONDS <= end <= now and start <= end and delta:
                self._add_runtime(start, end, delta)
        rows = _stored_rows(record.get("coverage"), 2, _MAX_COVERAGE_SPANS)
        for start, end in sorted(rows):
            if now - WEEK_SECONDS < end <= now and start < end:
                self._add_coverage(max(start, now - WEEK_SECONDS), end)
        dropouts = record.get("dropouts")
        if isinstance(dropouts, list):
            self._dropouts.extend(
                sorted(
                    value
                    for value in dropouts[-_MAX_DROPOUTS:]
                    if type(value) is int and now - DAY_SECONDS < value <= now
                )
            )
        rows = _stored_rows(record.get("poll_results"), 3, DAY_SECONDS)
        for second, successes, failures in sorted(rows):
            if now - DAY_SECONDS < second <= now and (successes or failures):
                self._add_poll_results(second, successes, failures)
        self._last_wall = now


def _stored_rows(raw: object, size: int, limit: int) -> list[tuple[int, ...]]:
    if not isinstance(raw, list):
        return []
    return [
        tuple(row)
        for row in raw[-limit:]
        if isinstance(row, (list, tuple))
        and len(row) == size
        and all(type(value) is int and 0 <= value <= 0xFFFFFFFFFF for value in row)
    ]
