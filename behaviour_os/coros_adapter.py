"""Authenticated COROS adapter seam with an explicit connection state machine.

The live OAuth/MCP transport is not implemented in this ticket (O2 remains
blocked). This module owns the deterministic state machine and credential
rotation contract; tests inject a simulated transport and authenticator.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Protocol

from behaviour_os.coros_parser import (
    FRESHNESS_UNVERIFIED,
    PARSER_VERSION,
    CorosSchemaDrift,
    ParseResult,
    parse_daily_health,
)
from behaviour_os.errors import CorosUnavailable
from behaviour_os.models import ObservationInput
from behaviour_os.timeutil import iso_date, local_date_of, utc_iso

READ_ATTEMPTS = 3
OBSERVED_ENDPOINT = "https://mcpcn.coros.com/mcp"
OBSERVED_REGION_HOST = "mcpcn.coros.com"
REGION_ROUTING = "operator-confirmed-regional-endpoint"
RECONNECT_INSTRUCTION = (
    "Reconnect: run `opencode mcp auth coros`, complete the browser login, "
    "then retry the read."
)


class CorosTransportError(Exception):
    reason = "TRANSPORT_ERROR"


class CorosUnauthorized(CorosTransportError):
    reason = "UNAUTHORIZED"


class CorosTimeout(CorosTransportError):
    reason = "TIMEOUT"


class CorosRateLimited(CorosTransportError):
    reason = "RATE_LIMITED"


class CorosProtocolError(CorosTransportError):
    reason = "PROTOCOL_ERROR"


class CorosRefreshFailure(Exception):
    reason = "REFRESH_FAILED"


class CorosTransport(Protocol):
    def fetch(self, access_token: str, days: int) -> str: ...


class CorosAuthenticator(Protocol):
    def refresh(self, credentials: "Credentials") -> "Credentials": ...


@dataclass(frozen=True)
class Credentials:
    access_token: str
    refresh_token: str


class CredentialStore:
    """Protected client boundary for rotated credentials; never exposed as output."""

    def __init__(self, access_token: str, refresh_token: str) -> None:
        self._lock = threading.Lock()
        self._credentials = Credentials(access_token, refresh_token)

    def load(self) -> Credentials:
        with self._lock:
            return self._credentials

    def save(self, credentials: Credentials) -> None:
        with self._lock:
            self._credentials = credentials


class CorosAdapter:
    def __init__(
        self,
        transport: CorosTransport,
        credentials: CredentialStore,
        authenticator: CorosAuthenticator,
        clock,
        *,
        endpoint: str = OBSERVED_ENDPOINT,
        sleep=None,
        max_read_attempts: int = READ_ATTEMPTS,
    ) -> None:
        self.transport = transport
        self.endpoint = endpoint
        self.credentials = credentials
        self.authenticator = authenticator
        self.clock = clock
        self.sleep = sleep or (lambda _seconds: None)
        self.max_read_attempts = max_read_attempts
        self.last_parse: ParseResult | None = None

        self._state_lock = threading.RLock()
        self._refresh_lock = threading.Lock()
        self._state = "CONNECTED"
        self._reason: str | None = None
        self._refresh_generation = 0
        self._disconnect_generation = 0
        self._last_successful_fetch_at = None

    def connection_status(self) -> dict:
        with self._state_lock:
            state = self._state
            reason = self._reason
            last = self._last_successful_fetch_at
        return {
            "state": state,
            "reason": reason,
            "endpoint": self.endpoint,
            "region_routing": REGION_ROUTING,
            "last_fetch_at": utc_iso(last) if last is not None else None,
            "last_successful_fetch_at": utc_iso(last) if last is not None else None,
            "reconnect": RECONNECT_INSTRUCTION if state == "DISCONNECTED" else None,
        }

    def reconnect(self) -> None:
        """Establish working credentials before reporting CONNECTED again."""
        with self._refresh_lock:
            with self._state_lock:
                disconnect_generation = self._disconnect_generation
                self._state = "REFRESHING"
                self._reason = None
                current = self.credentials.load()
            try:
                rotated = self.authenticator.refresh(current)
            except Exception:
                self._set_disconnected("REFRESH_FAILED")
                return
            self.credentials.save(rotated)
            with self._state_lock:
                wrote = self._write_state(
                    "CONNECTED",
                    None,
                    disconnect_generation=disconnect_generation,
                    explicit_reconnect=True,
                )
                if wrote:
                    self._refresh_generation += 1

    def _unavailable(self) -> CorosUnavailable:
        with self._state_lock:
            state = self._state
            reason = self._reason
        return CorosUnavailable(
            f"COROS {state.lower()}: {reason or 'unavailable'}",
            reason=reason,
            state=state,
            reconnect=RECONNECT_INSTRUCTION if state == "DISCONNECTED" else None,
        )

    def _set_disconnected(self, reason: str) -> None:
        with self._state_lock:
            self._state = "DISCONNECTED"
            self._reason = reason
            self._disconnect_generation += 1

    def _write_state(
        self,
        state: str,
        reason: str | None,
        *,
        disconnect_generation: int | None = None,
        explicit_reconnect: bool = False,
    ) -> bool:
        """Write a non-terminal state unless a disconnection is authoritative.

        Only an explicit operator reconnect may clear DISCONNECTED; every other
        caller must still defer to the authoritative disconnection state.
        """
        with self._state_lock:
            if self._state == "DISCONNECTED" and not explicit_reconnect:
                return False
            if (
                disconnect_generation is not None
                and self._disconnect_generation != disconnect_generation
            ):
                return False
            self._state = state
            self._reason = reason
            return True

    def _refresh_credentials(self, generation_before: int) -> None:
        with self._refresh_lock:
            with self._state_lock:
                if self._state == "DISCONNECTED":
                    raise self._unavailable()
                if self._refresh_generation != generation_before:
                    return
                disconnect_generation = self._disconnect_generation
                self._write_state("REFRESHING", None)
                current = self.credentials.load()
            try:
                rotated = self.authenticator.refresh(current)
            except Exception as exc:
                self._set_disconnected("REFRESH_FAILED")
                raise self._unavailable() from exc
            self.credentials.save(rotated)
            with self._state_lock:
                self._refresh_generation += 1
                self._write_state(
                    "CONNECTED", None, disconnect_generation=disconnect_generation
                )

    def _fetch_once(self, days: int, read_state: dict[str, bool]) -> str:
        with self._state_lock:
            if self._state == "DISCONNECTED":
                raise self._unavailable()
            generation = self._refresh_generation
            credentials = self.credentials.load()
        try:
            return self.transport.fetch(credentials.access_token, days)
        except CorosUnauthorized:
            pass

        if read_state["refreshed"]:
            self._set_disconnected("REAUTH_REQUIRED")
            raise self._unavailable() from None
        read_state["refreshed"] = True
        self._refresh_credentials(generation)
        rotated = self.credentials.load()
        try:
            return self.transport.fetch(rotated.access_token, days)
        except CorosUnauthorized:
            self._set_disconnected("REAUTH_REQUIRED")
            raise self._unavailable() from None

    def _read(self, days: int):
        with self._state_lock:
            disconnect_generation = self._disconnect_generation
        last_reason: str | None = None
        read_state = {"refreshed": False}
        for attempt in range(self.max_read_attempts):
            try:
                text = self._fetch_once(days, read_state)
            except CorosUnavailable:
                raise
            except CorosTransportError as exc:
                last_reason = exc.reason
            else:
                received_at = self.clock.now()
                try:
                    parsed = parse_daily_health(
                        text, days=days, window_end=local_date_of(received_at)
                    )
                except CorosSchemaDrift:
                    last_reason = "PARSE_FAILURE"
                else:
                    return parsed, received_at
            if attempt + 1 < self.max_read_attempts:
                self.sleep(0.05 * (attempt + 1))

        self._write_state(
            "DEGRADED",
            last_reason or "UNAVAILABLE",
            disconnect_generation=disconnect_generation,
        )
        raise self._unavailable()

    def fetch_daily_observations(self, days: int = 7) -> list[ObservationInput]:
        with self._state_lock:
            disconnect_generation = self._disconnect_generation
        parsed, received_at = self._read(days)
        with self._state_lock:
            wrote = self._write_state(
                "CONNECTED", None, disconnect_generation=disconnect_generation
            )
            if wrote:
                self._last_successful_fetch_at = received_at
        if not wrote:
            raise self._unavailable()

        observations = [
            ObservationInput(
                source="COROS",
                local_date=day.local_date,
                steps=day.steps,
                received_at=received_at,
                validation_status="VALID",
                source_timestamp=day.source_timestamp,
                fixture_version=PARSER_VERSION,
                external_id=f"coros:{iso_date(day.local_date)}:{utc_iso(received_at)}",
                freshness=FRESHNESS_UNVERIFIED,
            )
            for day in parsed.observations
        ]
        self.last_parse = parsed
        return observations
