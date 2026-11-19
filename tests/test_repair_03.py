from __future__ import annotations

import asyncio
import threading
from datetime import date
from pathlib import Path

import anyio
import pytest
from mcp.client.session import ClientSession
from mcp.shared.memory import create_client_server_memory_streams

from behaviour_os.coros_adapter import (
    CorosAdapter,
    CorosRefreshFailure,
    CorosTimeout,
    CorosUnauthorized,
    Credentials,
    CredentialStore,
)
from behaviour_os.coros_parser import CorosSchemaDrift, parse_daily_health
from behaviour_os.engine import Engine
from behaviour_os.errors import CorosUnavailable
from behaviour_os.mcp_server import build_server
from behaviour_os.ports import FakeChainPort, NullNotifier
from behaviour_os.scheduler import Scheduler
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


class SequenceTransport:
    def __init__(self, texts: list[str]) -> None:
        self.texts = list(texts)
        self.tokens: list[str] = []

    def fetch(self, access_token: str, days: int) -> str:
        self.tokens.append(access_token)
        if len(self.texts) > 1:
            return self.texts.pop(0)
        return self.texts[0]


class RecordingAuthenticator:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.calls = 0

    def refresh(self, credentials):
        self.calls += 1
        if self.fail:
            raise CorosRefreshFailure("simulated refresh rejection")
        return Credentials(access_token="access-2", refresh_token="refresh-2")


def _adapter(transport, authenticator=None, clock=None):
    return CorosAdapter(
        transport=transport,
        credentials=CredentialStore("access-1", "refresh-1"),
        authenticator=authenticator or RecordingAuthenticator(),
        clock=clock or MutableClock(at(2026, 3, 15, 10, 0)),
        sleep=lambda _seconds: None,
    )


def _engine(tmp_path, name, clock, transport, authenticator=None) -> Engine:
    return Engine(
        db_path=tmp_path / name,
        clock=clock,
        coros=_adapter(transport, authenticator, clock),
        chain=FakeChainPort(),
        notifier=NullNotifier(),
    )


def _by_date(result):
    return {day.local_date: day for day in result.days}


def _obs_by_date(observations):
    return {item.local_date: item for item in observations}


async def _with_mcp_session(engine, body) -> None:
    server = build_server(engine)
    lowlevel = server._lowlevel_server
    async with create_client_server_memory_streams() as (client_streams, server_streams):
        client_read, client_write = client_streams
        server_read, server_write = server_streams
        async with anyio.create_task_group() as tg:
            tg.start_soon(
                lowlevel.run,
                server_read,
                server_write,
                lowlevel.create_initialization_options(),
            )
            async with ClientSession(client_read, client_write) as session:
                await session.initialize()
                await body(session)
            tg.cancel_scope.cancel()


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


# Finding 5 -----------------------------------------------------------------

CONFLICT_CASES = (
    (
        "Steps: 8,145 | Calories: 312 kcal | Exercise: 2 min | Floors: 4",
        "Steps: 12,000 | Steps: 0 | Calories: 312 kcal | Exercise: 2 min | Floors: 4",
        "CONFLICTING_STEPS",
        None,
    ),
    (
        "Steps: 8,145 | Calories: 312 kcal | Exercise: 2 min | Floors: 4",
        "Steps: 8,145 | Calories: 312 kcal | Calories: 999 kcal | Exercise: 2 min | Floors: 4",
        "CONFLICTING_CALORIES",
        8_145,
    ),
    (
        "Steps: 8,145 | Calories: 312 kcal | Exercise: 2 min | Floors: 4",
        "Steps: 8,145 | Calories: 312 kcal | Exercise: 2 min | Floors: 4 | Floors: 9",
        "CONFLICTING_FLOORS",
        8_145,
    ),
    (
        "Steps: 8,145 | Calories: 312 kcal | Exercise: 2 min | Floors: 4",
        "Steps: 8,145 | Calories: 312 kcal | Exercise: 2 min | Exercise: 9 min | Floors: 4",
        "CONFLICTING_EXERCISE",
        8_145,
    ),
    (
        "Stress: Avg 33",
        "Stress: Avg 33 | Stress: Avg 41",
        "CONFLICTING_STRESS",
        8_145,
    ),
)


@pytest.mark.parametrize("before, after, expected_reason, expected_steps", CONFLICT_CASES)
def test_any_conflicting_duplicate_field_makes_the_day_unavailable_and_never_a_hit(
    before, after, expected_reason, expected_steps
):
    text = FIXTURE.replace(before, after)

    result = parse_daily_health(text, days=7, window_end=date(2026, 3, 15))

    affected = [
        day
        for day in result.days
        if day.status == "UNAVAILABLE" and day.reason == expected_reason
    ]
    assert len(affected) == 1
    day = affected[0]
    assert day.steps == expected_steps
    assert all(item.local_date != day.local_date for item in result.observations)


def test_conflicting_calories_repro_makes_the_day_unavailable_and_never_a_hit():
    text = FIXTURE.replace(
        "Steps: 8,145 | Calories: 312 kcal",
        "Steps: 12,000 | Calories: 0 kcal | Calories: 999 kcal",
    )

    result = parse_daily_health(text, days=7, window_end=date(2026, 3, 15))
    day = _by_date(result)[date(2026, 3, 10)]

    assert day.status == "UNAVAILABLE"
    assert day.steps == 12_000
    assert day.reason == "CONFLICTING_CALORIES"
    assert all(item.local_date != date(2026, 3, 10) for item in result.observations)


def test_repeated_identical_field_values_are_not_a_conflict():
    text = FIXTURE.replace(
        "Steps: 8,145 | Calories: 312 kcal",
        "Steps: 8,145 | Calories: 312 kcal | Calories: 312 kcal",
    )

    day = _by_date(
        parse_daily_health(text, days=7, window_end=date(2026, 3, 15))
    )[date(2026, 3, 10)]

    assert (day.status, day.steps, day.reason) == ("VALID", 8_145, None)


def test_conflicting_steps_fields_make_the_day_unavailable_and_never_a_hit():
    text = FIXTURE.replace(
        "Steps: 8,145 | Calories: 312 kcal",
        "Steps: 12,000 | Steps: 0 | Calories: 312 kcal",
    )

    result = parse_daily_health(text, days=7, window_end=date(2026, 3, 15))
    day = _by_date(result)[date(2026, 3, 10)]

    assert day.status == "UNAVAILABLE"
    assert day.steps is None
    assert day.reason == "CONFLICTING_STEPS"
    assert all(item.local_date != date(2026, 3, 10) for item in result.observations)


# Finding 4 -----------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "upstream response format changed",
        "Daily Health Data — Last 7 days\n--- 20260315 ---\nStep Count: 12,000\n",
    ],
)
def test_unrecognized_response_formats_raise_a_typed_parse_failure(text):
    with pytest.raises(CorosSchemaDrift) as raised:
        parse_daily_health(text, days=7, window_end=date(2026, 3, 15))

    assert raised.value.reason == "SCHEMA_DRIFT"


def test_parse_failure_is_distinct_from_a_successful_empty_response():
    clock = MutableClock(at(2026, 3, 15, 10, 0))
    transport = SequenceTransport([FIXTURE, "upstream response format changed"])
    adapter = _adapter(transport, clock=clock)

    adapter.fetch_daily_observations(days=7)
    last_success = adapter.connection_status()["last_successful_fetch_at"]
    assert last_success is not None

    clock.set(at(2026, 3, 15, 10, 5))
    with pytest.raises(CorosUnavailable) as raised:
        adapter.fetch_daily_observations(days=7)

    assert raised.value.state == "DEGRADED"
    assert raised.value.reason == "PARSE_FAILURE"
    status = adapter.connection_status()
    assert status["state"] == "DEGRADED"
    assert status["reason"] == "PARSE_FAILURE"
    assert status["last_successful_fetch_at"] == last_success

    empty = _adapter(RecordingTransport(text=""), clock=clock)
    assert empty.fetch_daily_observations(days=7) == []
    empty_status = empty.connection_status()
    assert empty_status["state"] == "CONNECTED"
    assert empty_status["reason"] is None
    assert empty_status["last_successful_fetch_at"] is not None


def test_mcp_check_reports_parse_failure_instead_of_connected(tmp_path):
    clock = MutableClock(at(2026, 3, 15, 10, 0))
    engine = _engine(
        tmp_path,
        "mcp-parse-failure.sqlite3",
        clock,
        RecordingTransport(text="upstream response format changed"),
    )

    async def body(session):
        await session.call_tool(
            "set_target",
            {"target": 10_000, "base_stake_wei": 100, "request_id": "setup"},
        )
        checked = (
            await session.call_tool("check", {"refresh": True})
        ).structured_content

        assert checked["steps"] is None
        assert checked["connectivity"]["state"] == "DEGRADED"
        assert checked["connectivity"]["reason"] == "PARSE_FAILURE"
        assert checked["connectivity"]["last_successful_fetch_at"] is None

    asyncio.run(_with_mcp_session(engine, body))


# Finding 3 -----------------------------------------------------------------


class RefreshBudgetTransport:
    def __init__(self) -> None:
        self.tokens: list[str] = []
        self.outcomes = ["401", "timeout", "401", "success"]

    def fetch(self, access_token: str, days: int) -> str:
        self.tokens.append(access_token)
        outcome = self.outcomes.pop(0) if self.outcomes else "success"
        if outcome == "401":
            raise CorosUnauthorized("simulated 401")
        if outcome == "timeout":
            raise CorosTimeout("simulated timeout")
        return FIXTURE


def test_transient_retry_does_not_reset_the_one_refresh_budget():
    transport = RefreshBudgetTransport()
    authenticator = RecordingAuthenticator()
    adapter = _adapter(transport, authenticator)

    with pytest.raises(CorosUnavailable) as raised:
        adapter.fetch_daily_observations(days=7)

    assert authenticator.calls == 1
    assert transport.tokens == ["access-1", "access-2", "access-2"]
    assert raised.value.state == "DISCONNECTED"
    assert raised.value.reason == "REAUTH_REQUIRED"
    assert adapter.connection_status()["state"] == "DISCONNECTED"


# Finding 1 -----------------------------------------------------------------


class InFlightSuccessTransport:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.tokens: list[str] = []
        self.first_started = threading.Event()
        self.release_first = threading.Event()

    def fetch(self, access_token: str, days: int) -> str:
        with self.lock:
            self.tokens.append(access_token)
            call = len(self.tokens)
        if call == 1:
            self.first_started.set()
            if not self.release_first.wait(WAIT):
                raise AssertionError(
                    f"release_first.wait timed out after {WAIT}s: the in-flight "
                    "success was never released"
                )
            return FIXTURE
        if call == 2:
            raise CorosUnauthorized("simulated 401 from the racing read")
        return FIXTURE


def test_late_in_flight_success_does_not_reenable_polling_until_explicit_reconnect():
    transport = InFlightSuccessTransport()
    authenticator = RecordingAuthenticator(fail=True)
    adapter = _adapter(transport, authenticator)

    in_flight = _ThreadRunner(lambda: adapter.fetch_daily_observations(days=7))
    in_flight.start()
    assert transport.first_started.wait(WAIT), (
        "first_started.wait timed out: the in-flight read never reached the transport"
    )

    racing = _ThreadRunner(lambda: adapter.fetch_daily_observations(days=7))
    racing.start()
    racing.join("racing failed-refresh read")
    assert isinstance(racing.error, CorosUnavailable)
    assert racing.error.state == "DISCONNECTED"
    assert racing.error.reason == "REFRESH_FAILED"
    assert adapter.connection_status()["state"] == "DISCONNECTED"

    transport.release_first.set()
    in_flight.join("late in-flight success read")
    assert isinstance(in_flight.error, CorosUnavailable), (
        "the late success must not complete as a normal read while disconnected"
    )
    assert in_flight.error.state == "DISCONNECTED"

    status = adapter.connection_status()
    assert status["state"] == "DISCONNECTED"
    assert status["reason"] == "REFRESH_FAILED"
    assert status["last_successful_fetch_at"] is None

    with pytest.raises(CorosUnavailable) as polling:
        adapter.fetch_daily_observations(days=7)

    assert polling.value.state == "DISCONNECTED"
    assert     transport.tokens == ["access-1", "access-1"]
    assert authenticator.calls == 1

    authenticator.fail = False
    adapter.reconnect()
    observations = adapter.fetch_daily_observations(days=7)

    assert observations
    assert authenticator.calls == 2
    assert adapter.connection_status()["state"] == "CONNECTED"
    assert transport.tokens == ["access-1", "access-1", "access-2"]


MALFORMED_TEXT = "upstream response format changed"


class LateParseFailureTransport:
    """Times out twice, blocks on the third read, then returns malformed prose."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.tokens: list[str] = []
        self.blocked = threading.Event()
        self.release = threading.Event()
        self.succeed_after_reconnect = False

    def fetch(self, access_token: str, days: int) -> str:
        with self.lock:
            self.tokens.append(access_token)
            call = len(self.tokens)
        if call <= 2:
            raise CorosTimeout("simulated timeout")
        if call == 3:
            self.blocked.set()
            if not self.release.wait(WAIT):
                raise AssertionError(
                    f"release.wait timed out after {WAIT}s: the blocked parse "
                    "read was never released"
                )
            return MALFORMED_TEXT
        if self.succeed_after_reconnect:
            return FIXTURE
        raise CorosUnauthorized("simulated 401 from the racing read")


def test_late_parse_failure_after_disconnection_cannot_downgrade_or_reenable_polling():
    transport = LateParseFailureTransport()
    authenticator = RecordingAuthenticator(fail=True)
    adapter = _adapter(transport, authenticator)

    in_flight = _ThreadRunner(lambda: adapter.fetch_daily_observations(days=7))
    in_flight.start()
    assert transport.blocked.wait(WAIT), (
        "blocked.wait timed out: the parse-failing read never reached the transport"
    )

    racing = _ThreadRunner(lambda: adapter.fetch_daily_observations(days=7))
    racing.start()
    racing.join("racing failed-refresh read")
    assert isinstance(racing.error, CorosUnavailable)
    assert racing.error.state == "DISCONNECTED"
    assert racing.error.reason == "REFRESH_FAILED"

    transport.release.set()
    in_flight.join("late parse-failure read")
    assert isinstance(in_flight.error, CorosUnavailable), (
        "the late parse failure must not replace the disconnection"
    )
    assert in_flight.error.state == "DISCONNECTED"
    assert in_flight.error.reason == "REFRESH_FAILED"

    status = adapter.connection_status()
    assert status["state"] == "DISCONNECTED"
    assert status["reason"] == "REFRESH_FAILED"
    assert "opencode mcp auth coros" in status["reconnect"]

    tokens_before = list(transport.tokens)
    with pytest.raises(CorosUnavailable) as polling:
        adapter.fetch_daily_observations(days=7)

    assert polling.value.state == "DISCONNECTED"
    assert polling.value.reason == "REFRESH_FAILED"
    assert transport.tokens == tokens_before

    transport.succeed_after_reconnect = True
    authenticator.fail = False
    adapter.reconnect()
    observations = adapter.fetch_daily_observations(days=7)

    assert observations
    assert authenticator.calls == 2
    assert adapter.connection_status()["state"] == "CONNECTED"
    assert len(transport.tokens) == len(tokens_before) + 1


class OutcomeTransport:
    def __init__(self, outcomes: list[str]) -> None:
        self.outcomes = list(outcomes)
        self.tokens: list[str] = []

    def fetch(self, access_token: str, days: int) -> str:
        self.tokens.append(access_token)
        outcome = self.outcomes.pop(0) if self.outcomes else FIXTURE
        if outcome == "401":
            raise CorosUnauthorized("simulated 401")
        return outcome


def test_disconnection_arriving_after_a_parse_failure_write_is_authoritative():
    transport = OutcomeTransport([MALFORMED_TEXT, MALFORMED_TEXT, MALFORMED_TEXT, "401"])
    authenticator = RecordingAuthenticator(fail=True)
    adapter = _adapter(transport, authenticator)

    with pytest.raises(CorosUnavailable) as degraded:
        adapter.fetch_daily_observations(days=7)
    assert degraded.value.state == "DEGRADED"
    assert degraded.value.reason == "PARSE_FAILURE"

    with pytest.raises(CorosUnavailable) as disconnected:
        adapter.fetch_daily_observations(days=7)
    assert disconnected.value.state == "DISCONNECTED"
    assert disconnected.value.reason == "REFRESH_FAILED"

    tokens_before = list(transport.tokens)
    with pytest.raises(CorosUnavailable) as still_disconnected:
        adapter.fetch_daily_observations(days=7)
    assert still_disconnected.value.state == "DISCONNECTED"
    assert still_disconnected.value.reason == "REFRESH_FAILED"
    assert transport.tokens == tokens_before
    assert authenticator.calls == 1


# Finding 2 -----------------------------------------------------------------

MIDNIGHT_TEXT = """Daily Health Data — Last 7 days
--- 20260315 ---
Steps: 12,000 | Calories: 0 kcal | Exercise: 0 min
"""


class MidnightCrossingTransport:
    def __init__(self, clock: MutableClock, text: str = MIDNIGHT_TEXT) -> None:
        self.clock = clock
        self.text = text

    def fetch(self, access_token: str, days: int) -> str:
        self.clock.set(at(2026, 3, 16, 0, 1))
        return self.text


def _late_flags(record) -> list[bool]:
    return [
        item["late"] for item in record["observations"] if item["source"] == "COROS"
    ]


def test_midnight_crossing_read_settles_identically_from_scheduled_ingest_and_mcp_check(
    tmp_path,
):
    ingest_clock = MutableClock(at(2026, 3, 15, 10, 0))
    ingest_engine = _engine(
        tmp_path,
        "midnight-ingest.sqlite3",
        ingest_clock,
        MidnightCrossingTransport(ingest_clock),
    )
    ingest_engine.set_target(target=10_000, base_stake_wei=100, request_id="setup")
    ingest_clock.set(at(2026, 3, 15, 23, 59))
    Scheduler(ingest_engine).tick()

    ingest_outcome = ingest_engine.status("2026-03-15")["outcome"]
    ingest_record = ingest_engine.history("2026-03-15", "2026-03-15")["records"][0]

    check_clock = MutableClock(at(2026, 3, 15, 10, 0))
    check_engine = _engine(
        tmp_path,
        "midnight-check.sqlite3",
        check_clock,
        MidnightCrossingTransport(check_clock),
    )
    check_engine.set_target(target=10_000, base_stake_wei=100, request_id="setup")
    check_clock.set(at(2026, 3, 16, 0, 1))
    observed: dict[str, object] = {}

    async def body(session):
        checked = (
            await session.call_tool("check", {"refresh": True})
        ).structured_content
        frozen = (
            await session.call_tool("status", {"local_date": "2026-03-15"})
        ).structured_content
        observed["check"] = checked
        observed["outcome"] = frozen["outcome"]
        observed["record"] = check_engine.history("2026-03-15", "2026-03-15")[
            "records"
        ][0]

    asyncio.run(_with_mcp_session(check_engine, body))

    assert ingest_outcome == observed["outcome"] == "VOID"
    assert _late_flags(ingest_record) == _late_flags(observed["record"]) == [True]


# Finding 6 -----------------------------------------------------------------


def test_simulated_oauth_transport_walks_the_documented_discovery_pkce_refresh_chain():
    from tests.coros_oauth_simulation import (
        FakeOAuthHttpLayer,
        SimulatedCorosAuthenticator,
        SimulatedCorosTransport,
        SimulatedOAuthClient,
    )

    layer = FakeOAuthHttpLayer(fixture=FIXTURE)
    client = SimulatedOAuthClient(layer)
    credentials = client.bootstrap()

    paths = [call.path for call in layer.calls]
    assert paths[0] == "/.well-known/oauth-protected-resource/mcp"
    assert "/.well-known/oauth-authorization-server" in paths
    assert "/connect/register" in paths
    assert "/connect/authorize" in paths
    assert "/connect/token" in paths
    assert layer.registration["grant_types"] == [
        "authorization_code",
        "refresh_token",
    ]
    assert layer.authorization_challenge_method == "S256"
    assert layer.pkce_verified == 1
    assert set(layer.scopes_requested) == {"openid", "mcp.tools", "offline_access"}

    store = CredentialStore(credentials.access_token, credentials.refresh_token)
    clock = MutableClock(at(2026, 3, 15, 10, 0))
    adapter = CorosAdapter(
        transport=SimulatedCorosTransport(client),
        credentials=store,
        authenticator=SimulatedCorosAuthenticator(client),
        clock=clock,
        sleep=lambda _seconds: None,
    )

    observations = adapter.fetch_daily_observations(days=7)
    assert _obs_by_date(observations)[date(2026, 3, 11)].steps == 61_240

    layer.revoke_access_token(store.load().access_token)
    refreshed = adapter.fetch_daily_observations(days=7)

    assert _obs_by_date(refreshed)[date(2026, 3, 11)].steps == 61_240
    assert layer.refresh_grants == 1
    assert store.load().access_token != credentials.access_token
    assert store.load().refresh_token != credentials.refresh_token
    assert adapter.connection_status()["state"] == "CONNECTED"


def test_simulated_oauth_layer_rejects_a_wrong_pkce_verifier():
    from tests.coros_oauth_simulation import (
        FakeOAuthHttpLayer,
        SimulatedOAuthClient,
    )

    layer = FakeOAuthHttpLayer(fixture=FIXTURE)
    client = SimulatedOAuthClient(layer)
    client.discover()
    client.register()
    code = client.begin_authorization()

    response = client.exchange_code(code, verifier="wrong-verifier")

    assert response.status == 400
    assert response.json_body["error"] == "invalid_grant"


# Finding 3 (round 2) -------------------------------------------------------


def test_simulated_oauth_codes_stay_unique_and_single_use_across_authorizations():
    from urllib.parse import parse_qs, urlencode, urlsplit

    from tests.coros_oauth_simulation import (
        BASE_URL,
        REDIRECT_URI,
        FakeOAuthHttpLayer,
        SimulatedOAuthClient,
        _s256,
    )

    layer = FakeOAuthHttpLayer(fixture=FIXTURE)
    client = SimulatedOAuthClient(layer)
    client.discover()
    client.register()

    first_code = client.begin_authorization()
    first_verifier = client._verifier
    assert client.exchange_code(first_code).status == 200

    replay = client.exchange_code(first_code, verifier=first_verifier)
    assert replay.status == 400
    assert replay.json_body["error"] == "invalid_grant"

    query = urlencode(
        {
            "response_type": "code",
            "client_id": client.client_id,
            "redirect_uri": REDIRECT_URI,
            "scope": " ".join(("openid", "mcp.tools", "offline_access")),
            "state": "second-authorization",
            "code_challenge": _s256(first_verifier),
            "code_challenge_method": "S256",
        }
    )
    reauthorized = layer.request(
        "GET", f"{BASE_URL}/connect/authorize?{query}"
    )
    assert reauthorized.status == 302
    second_code = parse_qs(urlsplit(reauthorized.headers["location"]).query)["code"][0]
    assert second_code != first_code

    resurrected = client.exchange_code(first_code, verifier=first_verifier)
    assert resurrected.status == 400
    assert resurrected.json_body["error"] == "invalid_grant"

    second_exchange = client.exchange_code(second_code, verifier=first_verifier)
    assert second_exchange.status == 200

    second_replay = client.exchange_code(second_code, verifier=first_verifier)
    assert second_replay.status == 400
    assert second_replay.json_body["error"] == "invalid_grant"
