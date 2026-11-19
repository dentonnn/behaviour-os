from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from behaviour_os.coros_adapter import (
    CorosAdapter,
    CorosRefreshFailure,
    CorosTimeout,
    CredentialStore,
)
from behaviour_os.coros_parser import parse_daily_health
from behaviour_os.errors import CorosUnavailable
from tests.coros_oauth_simulation import (
    FakeOAuthHttpLayer,
    SimulatedCorosAuthenticator,
    SimulatedCorosTransport,
    SimulatedOAuthClient,
)
from tests.support import MutableClock, at

FIXTURE = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "coros"
    / "queryDailyHealthData-synthetic-7day.txt"
).read_text(encoding="utf-8")


class ToggleAuthenticator:
    def __init__(self, inner) -> None:
        self.inner = inner
        self.fail = False
        self.calls = 0

    def refresh(self, credentials):
        self.calls += 1
        if self.fail:
            raise CorosRefreshFailure("simulated missing operator authorization")
        return self.inner.refresh(credentials)


class DegradableTransport:
    def __init__(self, inner) -> None:
        self.inner = inner
        self.degrade = False

    def fetch(self, access_token: str, days: int) -> str:
        if self.degrade:
            raise CorosTimeout("simulated timeout")
        return self.inner.fetch(access_token, days)


def _simulated_adapter():
    layer = FakeOAuthHttpLayer(fixture=FIXTURE)
    client = SimulatedOAuthClient(layer)
    credentials = client.bootstrap()
    store = CredentialStore(credentials.access_token, credentials.refresh_token)
    authenticator = ToggleAuthenticator(SimulatedCorosAuthenticator(client))
    transport = DegradableTransport(SimulatedCorosTransport(client))
    adapter = CorosAdapter(
        transport=transport,
        credentials=store,
        authenticator=authenticator,
        clock=MutableClock(at(2026, 3, 15, 10, 0)),
        sleep=lambda _seconds: None,
    )
    return layer, store, authenticator, transport, adapter


def _disconnect(layer, store, authenticator, adapter) -> None:
    layer.revoke_access_token(store.load().access_token)
    authenticator.fail = True
    with pytest.raises(CorosUnavailable) as raised:
        adapter.fetch_daily_observations(days=7)
    assert raised.value.state == "DISCONNECTED"
    assert raised.value.reason == "REFRESH_FAILED"


def _degrade(transport, adapter) -> None:
    transport.degrade = True
    with pytest.raises(CorosUnavailable) as raised:
        adapter.fetch_daily_observations(days=7)
    assert raised.value.state == "DEGRADED"
    transport.degrade = False


def test_reconnect_from_disconnected_establishes_credentials_with_a_refresh_grant():
    layer, store, authenticator, _, adapter = _simulated_adapter()
    _disconnect(layer, store, authenticator, adapter)
    grants_before = layer.refresh_grants
    authenticator.fail = False

    adapter.reconnect()

    assert layer.refresh_grants == grants_before + 1
    status = adapter.connection_status()
    assert status["state"] == "CONNECTED"
    assert status["reason"] is None
    assert adapter.fetch_daily_observations(days=7)


def test_reconnect_from_degraded_establishes_credentials_with_a_refresh_grant():
    layer, _, _, transport, adapter = _simulated_adapter()
    _degrade(transport, adapter)
    grants_before = layer.refresh_grants

    adapter.reconnect()

    assert layer.refresh_grants == grants_before + 1
    status = adapter.connection_status()
    assert status["state"] == "CONNECTED"
    assert status["reason"] is None
    assert adapter.fetch_daily_observations(days=7)


def test_failed_reconnect_from_disconnected_stays_disconnected_with_typed_reason():
    layer, store, authenticator, _, adapter = _simulated_adapter()
    _disconnect(layer, store, authenticator, adapter)
    grants_before = layer.refresh_grants

    adapter.reconnect()

    status = adapter.connection_status()
    assert status["state"] == "DISCONNECTED"
    assert status["reason"] == "REFRESH_FAILED"
    assert layer.refresh_grants == grants_before
    with pytest.raises(CorosUnavailable) as raised:
        adapter.fetch_daily_observations(days=7)
    assert raised.value.state == "DISCONNECTED"
    assert raised.value.reason == "REFRESH_FAILED"


def test_failed_reconnect_from_degraded_stays_disconnected_with_typed_reason():
    layer, _, authenticator, transport, adapter = _simulated_adapter()
    _degrade(transport, adapter)
    grants_before = layer.refresh_grants
    authenticator.fail = True

    adapter.reconnect()

    status = adapter.connection_status()
    assert status["state"] == "DISCONNECTED"
    assert status["reason"] == "REFRESH_FAILED"
    assert layer.refresh_grants == grants_before
    with pytest.raises(CorosUnavailable) as raised:
        adapter.fetch_daily_observations(days=7)
    assert raised.value.state == "DISCONNECTED"


def test_conflicting_non_step_fields_preserve_cleanly_parsed_steps_for_provenance():
    text = FIXTURE.replace(
        "Steps: 8,145 | Calories: 312 kcal | Exercise: 2 min | Floors: 4",
        "Steps: 12,000 | Calories: 0 kcal | Calories: 999 kcal | "
        "Exercise: 2 min | Floors: 4",
    )

    result = parse_daily_health(text, days=7, window_end=date(2026, 3, 15))
    day = {item.local_date: item for item in result.days}[date(2026, 3, 10)]

    assert day.status == "UNAVAILABLE"
    assert day.reason == "CONFLICTING_CALORIES"
    assert day.steps == 12_000
    assert all(item.local_date != day.local_date for item in result.observations)
