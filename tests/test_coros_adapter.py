from __future__ import annotations

import threading
from datetime import date
from pathlib import Path

import pytest

from behaviour_os.errors import CorosUnavailable
from tests.support import MutableClock, at

FIXTURE = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "coros"
    / "queryDailyHealthData-synthetic-7day.txt"
).read_text(encoding="utf-8")
WAIT = 5.0


class RecordingTransport:
    def __init__(self, text: str = FIXTURE) -> None:
        self.text = text
        self.tokens: list[str] = []

    def fetch(self, access_token: str, days: int) -> str:
        self.tokens.append(access_token)
        return self.text


class RotatingTransport(RecordingTransport):
    def fetch(self, access_token: str, days: int) -> str:
        from behaviour_os.coros_adapter import CorosUnauthorized

        self.tokens.append(access_token)
        if access_token == "access-1":
            raise CorosUnauthorized("401 from the simulated COROS endpoint")
        return self.text


class AlwaysUnauthorizedTransport(RecordingTransport):
    def fetch(self, access_token: str, days: int) -> str:
        from behaviour_os.coros_adapter import CorosUnauthorized

        self.tokens.append(access_token)
        raise CorosUnauthorized("401 from the simulated COROS endpoint")


class RecordingAuthenticator:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.calls = 0

    def refresh(self, credentials):
        from behaviour_os.coros_adapter import CorosRefreshFailure, Credentials

        self.calls += 1
        if self.fail:
            raise CorosRefreshFailure("simulated refresh rejection")
        return Credentials(access_token="access-2", refresh_token="refresh-2")


class RecordingSleeper:
    def __init__(self) -> None:
        self.delays: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)


def _adapter(transport, authenticator=None, clock=None):
    from behaviour_os.coros_adapter import CorosAdapter, CredentialStore

    return CorosAdapter(
        transport=transport,
        credentials=CredentialStore("access-1", "refresh-1"),
        authenticator=authenticator or RecordingAuthenticator(),
        clock=clock or MutableClock(at(2026, 3, 15, 10, 0)),
        sleep=RecordingSleeper(),
    )


def _by_date(observations):
    return {observation.local_date: observation for observation in observations}


def test_401_refreshes_once_retries_once_and_persists_rotated_credentials():
    from behaviour_os.coros_adapter import CredentialStore

    store = CredentialStore("access-1", "refresh-1")
    transport = RotatingTransport()
    authenticator = RecordingAuthenticator()
    clock = MutableClock(at(2026, 3, 15, 10, 0))
    adapter = _adapter(transport, authenticator, clock)
    adapter.credentials = store

    observations = adapter.fetch_daily_observations(days=7)

    assert transport.tokens == ["access-1", "access-2"]
    assert authenticator.calls == 1
    assert store.load().access_token == "access-2"
    assert store.load().refresh_token == "refresh-2"

    days = _by_date(observations)
    assert days[date(2026, 3, 10)].steps == 8_145
    assert days[date(2026, 3, 11)].steps == 61_240
    assert date(2026, 3, 13) not in days
    absent = [
        day for day in adapter.last_parse.days if day.local_date == date(2026, 3, 13)
    ][0]
    assert (absent.status, absent.reason) == ("MISSING", "ABSENT_BLOCK")
    assert all(item.source == "COROS" for item in observations)
    assert all(item.freshness == "UNVERIFIED" for item in observations)
    assert {item.fixture_version for item in observations} == {"coros-dailyhealth-v1"}

    status = adapter.connection_status()
    assert status["state"] == "CONNECTED"
    assert status["reason"] is None
    assert status["last_successful_fetch_at"] is not None
    rendered = repr(status)
    assert "access-1" not in rendered and "access-2" not in rendered
    assert "refresh-1" not in rendered and "refresh-2" not in rendered


def test_failed_refresh_marks_disconnected_and_stops_invalid_credential_polling():
    transport = AlwaysUnauthorizedTransport()
    authenticator = RecordingAuthenticator(fail=True)
    adapter = _adapter(transport, authenticator)

    with pytest.raises(CorosUnavailable) as raised:
        adapter.fetch_daily_observations(days=7)

    assert raised.value.state == "DISCONNECTED"
    assert raised.value.reason == "REFRESH_FAILED"
    assert transport.tokens == ["access-1"]
    assert authenticator.calls == 1

    status = adapter.connection_status()
    assert status["state"] == "DISCONNECTED"
    assert status["reason"] == "REFRESH_FAILED"
    assert "opencode mcp auth coros" in status["reconnect"]

    with pytest.raises(CorosUnavailable) as raised_again:
        adapter.fetch_daily_observations(days=7)

    assert raised_again.value.state == "DISCONNECTED"
    assert transport.tokens == ["access-1"]
    assert authenticator.calls == 1


class ReconnectTransport(RecordingTransport):
    def fetch(self, access_token: str, days: int) -> str:
        from behaviour_os.coros_adapter import CorosUnauthorized

        self.tokens.append(access_token)
        if access_token != "operator-access":
            raise CorosUnauthorized("simulated 401")
        return self.text


class OperatorAuthenticator:
    def __init__(self) -> None:
        self.calls = 0

    def refresh(self, credentials):
        from behaviour_os.coros_adapter import Credentials

        self.calls += 1
        return Credentials("operator-access", "operator-refresh-2")


def test_reconnect_resumes_reads_after_disconnection():
    from behaviour_os.coros_adapter import Credentials, CredentialStore

    store = CredentialStore("access-1", "refresh-1")
    transport = ReconnectTransport()
    adapter = _adapter(transport, RecordingAuthenticator(fail=True))
    adapter.credentials = store

    with pytest.raises(CorosUnavailable):
        adapter.fetch_daily_observations(days=7)

    transport.tokens.clear()
    store.save(Credentials("operator-access", "operator-refresh"))
    authenticator = OperatorAuthenticator()
    adapter.authenticator = authenticator
    adapter.reconnect()

    assert authenticator.calls == 1
    observations = adapter.fetch_daily_observations(days=7)

    assert adapter.connection_status()["state"] == "CONNECTED"
    assert transport.tokens == ["operator-access"]
    assert _by_date(observations)[date(2026, 3, 11)].steps == 61_240


def test_second_401_after_refresh_marks_disconnected_without_looping():
    transport = AlwaysUnauthorizedTransport()
    authenticator = RecordingAuthenticator()
    adapter = _adapter(transport, authenticator)

    with pytest.raises(CorosUnavailable) as raised:
        adapter.fetch_daily_observations(days=7)

    assert raised.value.state == "DISCONNECTED"
    assert raised.value.reason == "REAUTH_REQUIRED"
    assert transport.tokens == ["access-1", "access-2"]
    assert authenticator.calls == 1
    assert "opencode mcp auth coros" in raised.value.reconnect


class TimingTransport:
    def __init__(self, failures: list[Exception]) -> None:
        self.failures = list(failures)
        self.calls = 0

    def fetch(self, access_token: str, days: int) -> str:
        from behaviour_os.coros_adapter import CorosTimeout

        self.calls += 1
        if self.failures:
            raise self.failures.pop(0)
        return FIXTURE


@pytest.mark.parametrize(
    "error_name, expected_reason",
    [("CorosTimeout", "TIMEOUT"), ("CorosRateLimited", "RATE_LIMITED")],
)
def test_transient_errors_retry_a_bounded_number_of_times_with_distinct_reasons(
    error_name, expected_reason
):
    from behaviour_os import coros_adapter

    error_cls = getattr(coros_adapter, error_name)
    transport = TimingTransport([error_cls("simulated") for _ in range(3)])
    sleeper = RecordingSleeper()
    adapter = _adapter(transport)
    adapter.sleep = sleeper

    with pytest.raises(CorosUnavailable) as raised:
        adapter.fetch_daily_observations(days=7)

    assert raised.value.state == "DEGRADED"
    assert raised.value.reason == expected_reason
    assert transport.calls == 3
    assert len(sleeper.delays) == 2
    assert adapter.connection_status()["reason"] == expected_reason


def test_parse_failure_retries_are_bounded_and_typed():
    transport = RecordingTransport(text='{"days": []}')
    adapter = _adapter(transport)

    with pytest.raises(CorosUnavailable) as raised:
        adapter.fetch_daily_observations(days=7)

    assert raised.value.state == "DEGRADED"
    assert raised.value.reason == "PARSE_FAILURE"
    assert len(transport.tokens) == 3


def test_transient_failure_then_success_returns_observations():
    from behaviour_os.coros_adapter import CorosTimeout

    transport = TimingTransport([CorosTimeout("one"), CorosTimeout("two")])
    adapter = _adapter(transport)

    observations = adapter.fetch_daily_observations(days=7)

    assert transport.calls == 3
    assert _by_date(observations)[date(2026, 3, 12)].steps == 12
    assert adapter.connection_status()["state"] == "CONNECTED"


def test_rotated_credentials_persist_across_adapter_instances():
    from behaviour_os.coros_adapter import CredentialStore

    store = CredentialStore("access-1", "refresh-1")
    transport = RotatingTransport()
    authenticator = RecordingAuthenticator()
    first = _adapter(transport, authenticator)
    first.credentials = store
    first.fetch_daily_observations(days=7)

    second = _adapter(transport, authenticator)
    second.credentials = store
    second.fetch_daily_observations(days=7)

    assert authenticator.calls == 1
    assert transport.tokens == ["access-1", "access-2", "access-2"]


class ConcurrentTransport:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.tokens: list[str] = []
        self.two_initial_unauthorized = threading.Event()

    def fetch(self, access_token: str, days: int) -> str:
        from behaviour_os.coros_adapter import CorosUnauthorized

        with self.lock:
            self.tokens.append(access_token)
            if access_token == "access-1":
                if self.tokens.count("access-1") == 2:
                    self.two_initial_unauthorized.set()
                raise CorosUnauthorized("simulated 401")
        return FIXTURE


class DelayedAuthenticator:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.refresh_calls = 0
        self.refresh_entered = threading.Event()
        self.release_refresh = threading.Event()

    def refresh(self, credentials):
        from behaviour_os.coros_adapter import Credentials

        with self.lock:
            self.refresh_calls += 1
        self.refresh_entered.set()
        if not self.release_refresh.wait(WAIT):
            raise AssertionError(
                f"release_refresh.wait timed out after {WAIT}s: the delayed "
                "refresh path never resumed"
            )
        return Credentials(access_token="access-2", refresh_token="refresh-2")


class NonSharingAdapter:
    """Reference non-sharing implementation used to prove the regression splits.

    It differs from the real adapter only in that it always refreshes instead of
    sharing the one in-flight refresh, so the same concurrency scenario must
    observe two refresh calls.
    """

    def __init__(self, transport, credentials, authenticator, clock) -> None:
        from behaviour_os.coros_adapter import CorosAdapter

        self._adapter = CorosAdapter(
            transport=transport,
            credentials=credentials,
            authenticator=authenticator,
            clock=clock,
            sleep=lambda _seconds: None,
        )

    def fetch_daily_observations(self, days: int = 7):
        adapter = self._adapter

        def always_refresh(generation_before):
            with adapter._state_lock:
                adapter._state = "REFRESHING"
                adapter._reason = None
                current = adapter.credentials.load()
            try:
                rotated = adapter.authenticator.refresh(current)
            except Exception as exc:
                adapter._set_disconnected("REFRESH_FAILED")
                raise adapter._unavailable() from exc
            adapter.credentials.save(rotated)
            with adapter._state_lock:
                adapter._refresh_generation += 1
                adapter._state = "CONNECTED"
                adapter._reason = None

        adapter._refresh_credentials = always_refresh
        return adapter.fetch_daily_observations(days=days)


class _ThreadRunner:
    def __init__(self, action) -> None:
        self.action = action
        self.error: BaseException | None = None
        self.result = None
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        try:
            self.result = self.action()
        except BaseException as exc:  # noqa: BLE001 - surfaced to the test thread
            self.error = exc

    def start(self) -> None:
        self.thread.start()

    def join(self, name: str) -> None:
        self.thread.join(WAIT)
        assert not self.thread.is_alive(), f"join timed out for {name}"
        if self.error is not None:
            raise self.error


def _run_concurrent_refresh(adapter_factory):
    from behaviour_os.coros_adapter import CredentialStore

    barrier = threading.Barrier(2)
    transport = ConcurrentTransport()
    authenticator = DelayedAuthenticator()
    store = CredentialStore("access-1", "refresh-1")
    adapter = adapter_factory(transport, store, authenticator)

    def fetch():
        assert barrier.wait(timeout=WAIT) is not None
        return adapter.fetch_daily_observations(days=7)

    first = _ThreadRunner(fetch)
    second = _ThreadRunner(fetch)
    first.start()
    second.start()

    assert transport.two_initial_unauthorized.wait(WAIT), (
        "two_initial_unauthorized.wait timed out: both reads did not reach the "
        "simulated 401 before the refresh was released"
    )
    assert authenticator.refresh_entered.wait(WAIT), (
        "refresh_entered.wait timed out: no refresh attempt started"
    )
    authenticator.release_refresh.set()
    first.join("first concurrent read")
    second.join("second concurrent read")
    return transport, authenticator, store, first.result, second.result


def test_connection_status_exposes_refreshing_during_a_delayed_refresh():
    from behaviour_os.coros_adapter import CredentialStore

    transport = RotatingTransport()
    authenticator = DelayedAuthenticator()
    adapter = _adapter(transport, authenticator)
    adapter.credentials = CredentialStore("access-1", "refresh-1")

    runner = _ThreadRunner(lambda: adapter.fetch_daily_observations(days=7))
    runner.start()
    assert authenticator.refresh_entered.wait(WAIT), (
        "refresh_entered.wait timed out: the delayed refresh path never started"
    )
    during = adapter.connection_status()
    assert during["state"] == "REFRESHING"
    assert during["reason"] is None
    assert during["last_successful_fetch_at"] is None

    authenticator.release_refresh.set()
    runner.join("refreshing-state read")
    assert adapter.connection_status()["state"] == "CONNECTED"
    assert adapter.connection_status()["last_successful_fetch_at"] is not None


def test_observed_region_and_format_pins_are_explicit():
    from behaviour_os import coros_adapter, coros_parser

    assert coros_adapter.OBSERVED_ENDPOINT == "https://mcpcn.coros.com/mcp"
    assert coros_adapter.OBSERVED_REGION_HOST == "mcpcn.coros.com"
    assert coros_adapter.REGION_ROUTING == "operator-confirmed-regional-endpoint"
    status = _adapter(RecordingTransport()).connection_status()
    assert status["endpoint"] == "https://mcpcn.coros.com/mcp"
    assert status["region_routing"] == "operator-confirmed-regional-endpoint"
    assert coros_parser.OBSERVED_TIMEZONE == "service-local-date"
    assert coros_parser.OBSERVED_STEPS_UNIT == "steps"


def test_concurrent_reads_share_one_refresh_and_all_retries_succeed():
    def factory(transport, store, authenticator):
        adapter = _adapter(transport, authenticator)
        adapter.credentials = store
        return adapter

    transport, authenticator, store, first, second = _run_concurrent_refresh(factory)

    assert authenticator.refresh_calls == 1
    assert transport.tokens.count("access-1") == 2
    assert transport.tokens.count("access-2") == 2
    assert store.load().refresh_token == "refresh-2"
    assert len(first) == 6 and len(second) == 6


def test_the_concurrency_scenario_splits_sharing_from_non_sharing():
    def factory(transport, store, authenticator):
        adapter = _adapter(transport, authenticator)
        adapter.credentials = store
        return adapter

    def naive_factory(transport, store, authenticator):
        return NonSharingAdapter(
            transport, store, authenticator, MutableClock(at(2026, 3, 15, 10, 0))
        )

    _, sharing_auth, _, _, _ = _run_concurrent_refresh(factory)
    _, naive_auth, _, _, _ = _run_concurrent_refresh(naive_factory)

    assert sharing_auth.refresh_calls == 1
    assert naive_auth.refresh_calls == 2


def _spy_write_state(adapter):
    """Wrap the authority method so tests can observe every attempted write."""
    calls = []
    original = adapter._write_state

    def spy(state, reason, **kwargs):
        wrote = original(state, reason, **kwargs)
        calls.append({"state": state, "reason": reason, "wrote": wrote, **kwargs})
        return wrote

    adapter._write_state = spy
    return calls


def _disconnect_via_failed_read(adapter):
    with pytest.raises(CorosUnavailable):
        adapter.fetch_daily_observations(days=7)
    assert adapter.connection_status()["state"] == "DISCONNECTED"


def test_verified_reconnect_routes_connected_transition_through_write_state():
    from behaviour_os.coros_adapter import Credentials, CredentialStore

    store = CredentialStore("access-1", "refresh-1")
    adapter = _adapter(ReconnectTransport(), RecordingAuthenticator(fail=True))
    adapter.credentials = store
    _disconnect_via_failed_read(adapter)

    store.save(Credentials("operator-access", "operator-refresh"))
    adapter.authenticator = OperatorAuthenticator()
    calls = _spy_write_state(adapter)

    adapter.reconnect()

    assert adapter.connection_status()["state"] == "CONNECTED"
    connected_writes = [call for call in calls if call["state"] == "CONNECTED"]
    assert len(connected_writes) == 1
    assert connected_writes[0]["wrote"] is True


def test_failed_reconnect_verification_never_writes_connected():
    adapter = _adapter(
        AlwaysUnauthorizedTransport(), RecordingAuthenticator(fail=True)
    )
    _disconnect_via_failed_read(adapter)
    calls = _spy_write_state(adapter)

    adapter.reconnect()

    status = adapter.connection_status()
    assert (status["state"], status["reason"]) == ("DISCONNECTED", "REFRESH_FAILED")
    assert not [call for call in calls if call["state"] == "CONNECTED"]


class InterveningDisconnectAuthenticator:
    def __init__(self) -> None:
        self.adapter = None

    def refresh(self, credentials):
        from behaviour_os.coros_adapter import Credentials

        self.adapter._set_disconnected("REAUTH_REQUIRED")
        return Credentials("operator-access", "operator-refresh-2")


def test_intervening_disconnect_between_verified_refresh_and_write_still_wins():
    adapter = _adapter(
        AlwaysUnauthorizedTransport(), RecordingAuthenticator(fail=True)
    )
    _disconnect_via_failed_read(adapter)

    authenticator = InterveningDisconnectAuthenticator()
    authenticator.adapter = adapter
    adapter.authenticator = authenticator
    calls = _spy_write_state(adapter)

    adapter.reconnect()

    status = adapter.connection_status()
    assert (status["state"], status["reason"]) == ("DISCONNECTED", "REAUTH_REQUIRED")
    connected_writes = [call for call in calls if call["state"] == "CONNECTED"]
    assert len(connected_writes) == 1
    assert connected_writes[0]["wrote"] is False
