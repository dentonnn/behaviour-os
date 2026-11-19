"""Local, fake-but-faithful HTTP simulation of the spike-verified COROS OAuth chain.

This module is deliberate test infrastructure, not a live client. It pins the
contract recorded in docs/agents/03-spike-results-20261118.md: RFC 9728 resource
metadata, RFC 8414 authorization-server metadata, dynamic client registration at
/connect/register, the authorization-code redirect, PKCE S256 verification and
refresh-token rotation. No socket is opened and no real token or personal value
exists here; O1/O2 remain NOT VERIFIED.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass
from urllib.parse import parse_qs, urlencode, urlsplit

from behaviour_os.coros_adapter import (
    CorosProtocolError,
    CorosRefreshFailure,
    CorosUnauthorized,
    Credentials,
)

BASE_URL = "https://mcpcn.coros.com"
RESOURCE_URL = f"{BASE_URL}/mcp"
REDIRECT_URI = "http://127.0.0.1:8765/callback"
SCOPES = ("openid", "mcp.tools", "offline_access")


class OAuthSimulationError(Exception):
    pass


@dataclass(frozen=True)
class HttpCall:
    method: str
    path: str
    status: int


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: str

    @property
    def json_body(self) -> dict:
        return json.loads(self.body)


def _json(status: int, payload: dict, headers: dict[str, str] | None = None):
    merged = {"content-type": "application/json"}
    if headers:
        merged.update(headers)
    return HttpResponse(status, merged, json.dumps(payload, sort_keys=True))


def _s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


class FakeOAuthHttpLayer:
    """A local HTTP surface; the simulated client walks it request by request."""

    def __init__(self, fixture: str) -> None:
        self.fixture = fixture
        self.calls: list[HttpCall] = []
        self.registration: dict | None = None
        self.client_id: str | None = None
        self.scopes_requested: list[str] = []
        self.authorization_challenge_method: str | None = None
        self.pkce_verified = 0
        self.refresh_grants = 0
        self._codes: dict[str, dict] = {}
        self._access: dict[str, str] = {}
        self._refresh: dict[str, str] = {}
        self._counter = 0
        self._authorization_counter = 0

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json_body: dict | None = None,
        form: dict[str, str] | None = None,
    ) -> HttpResponse:
        parsed = urlsplit(url)
        query = parse_qs(parsed.query, keep_blank_values=True)
        lowered = {key.lower(): value for key, value in (headers or {}).items()}
        response = self._route(
            method.upper(), parsed.path, query, lowered, json_body or {}, form or {}
        )
        self.calls.append(HttpCall(method.upper(), parsed.path, response.status))
        return response

    def revoke_access_token(self, access_token: str) -> None:
        self._access.pop(access_token, None)

    def _route(self, method, path, query, headers, json_body, form) -> HttpResponse:
        if method == "GET" and path == "/.well-known/oauth-protected-resource/mcp":
            return _json(
                200,
                {
                    "resource": RESOURCE_URL,
                    "authorization_servers": [BASE_URL],
                    "scopes_supported": list(SCOPES),
                },
            )
        if method == "GET" and path == "/.well-known/oauth-authorization-server":
            return _json(
                200,
                {
                    "issuer": BASE_URL,
                    "authorization_endpoint": f"{BASE_URL}/connect/authorize",
                    "token_endpoint": f"{BASE_URL}/connect/token",
                    "registration_endpoint": f"{BASE_URL}/connect/register",
                    "scopes_supported": list(SCOPES),
                    "code_challenge_methods_supported": ["S256"],
                    "grant_types_supported": [
                        "authorization_code",
                        "refresh_token",
                    ],
                },
            )
        if method == "POST" and path == "/connect/register":
            return self._register(json_body)
        if method == "GET" and path == "/connect/authorize":
            return self._authorize(query)
        if method == "POST" and path == "/connect/token":
            return self._token(form)
        if method == "POST" and path == "/mcp":
            return self._mcp(headers, json_body)
        return _json(404, {"error": "not_found"})

    def _register(self, payload: dict) -> HttpResponse:
        redirect_uris = payload.get("redirect_uris") or []
        if REDIRECT_URI not in redirect_uris:
            return _json(400, {"error": "invalid_redirect_uri"})
        if payload.get("token_endpoint_auth_method", "none") != "none":
            return _json(400, {"error": "unsupported_token_endpoint_auth_method"})
        grants = payload.get("grant_types") or []
        if grants != ["authorization_code", "refresh_token"]:
            return _json(400, {"error": "invalid_client_metadata"})
        self.registration = dict(payload)
        self.client_id = "simulated-client-1"
        return _json(
            201,
            {
                "client_id": self.client_id,
                "client_id_issued_at": 0,
                "grant_types": grants,
                "redirect_uris": redirect_uris,
                "token_endpoint_auth_method": "none",
            },
        )

    def _authorize(self, query: dict[str, list[str]]) -> HttpResponse:
        def first(name: str) -> str | None:
            values = query.get(name)
            return values[0] if values else None

        if first("response_type") != "code":
            return _json(400, {"error": "unsupported_response_type"})
        if first("client_id") != self.client_id:
            return _json(400, {"error": "invalid_client"})
        if first("redirect_uri") != REDIRECT_URI:
            return _json(400, {"error": "invalid_redirect_uri"})
        method = first("code_challenge_method")
        challenge = first("code_challenge")
        if method != "S256" or not challenge:
            return _json(400, {"error": "invalid_request"})
        self.authorization_challenge_method = method
        scope = first("scope") or ""
        self.scopes_requested = scope.split()
        self._authorization_counter += 1
        code = f"simulated-code-{self._authorization_counter}"
        self._codes[code] = {
            "challenge": challenge,
            "client_id": self.client_id,
            "redirect_uri": REDIRECT_URI,
            "used": False,
        }
        state = first("state") or ""
        location = f"{REDIRECT_URI}?{urlencode({'code': code, 'state': state})}"
        return HttpResponse(302, {"location": location}, "")

    def _token(self, form: dict[str, str]) -> HttpResponse:
        grant = form.get("grant_type")
        if grant == "authorization_code":
            record = self._codes.get(form.get("code", ""))
            if record is None or record["used"]:
                return _json(400, {"error": "invalid_grant"})
            if (
                form.get("client_id") != record["client_id"]
                or form.get("redirect_uri") != record["redirect_uri"]
            ):
                return _json(400, {"error": "invalid_grant"})
            verifier = form.get("code_verifier") or ""
            if not hmac.compare_digest(_s256(verifier), record["challenge"]):
                return _json(400, {"error": "invalid_grant"})
            record["used"] = True
            self.pkce_verified += 1
            return self._issue_tokens()
        if grant == "refresh_token":
            refresh = form.get("refresh_token", "")
            old_access = self._refresh.get(refresh)
            if old_access is None or form.get("client_id") != self.client_id:
                return _json(400, {"error": "invalid_grant"})
            self._refresh.pop(refresh, None)
            self._access.pop(old_access, None)
            self.refresh_grants += 1
            return self._issue_tokens()
        return _json(400, {"error": "unsupported_grant_type"})

    def _issue_tokens(self) -> HttpResponse:
        self._counter += 1
        access = f"simulated-access-{self._counter}"
        refresh = f"simulated-refresh-{self._counter}"
        self._access[access] = refresh
        self._refresh[refresh] = access
        return _json(
            200,
            {
                "access_token": access,
                "refresh_token": refresh,
                "token_type": "Bearer",
                "expires_in": 3600,
                "scope": " ".join(SCOPES),
            },
        )

    def _mcp(self, headers: dict[str, str], payload: dict) -> HttpResponse:
        authorization = headers.get("authorization", "")
        prefix = "Bearer "
        if not authorization.startswith(prefix):
            return _json(401, {"error": "invalid_token"})
        if authorization[len(prefix) :] not in self._access:
            return _json(401, {"error": "invalid_token"})
        if payload.get("method") != "tools/call":
            return _json(400, {"error": "unsupported_method"})
        params = payload.get("params") or {}
        if params.get("name") != "queryDailyHealthData":
            return _json(400, {"error": "unknown_tool"})
        return _json(
            200,
            {
                "jsonrpc": "2.0",
                "id": payload.get("id"),
                "result": {
                    "content": [{"type": "text", "text": self.fixture}]
                },
            },
        )


class SimulatedOAuthClient:
    """Test-local OAuth client; it only ever talks to FakeOAuthHttpLayer."""

    def __init__(self, http: FakeOAuthHttpLayer) -> None:
        self.http = http
        self.resource_metadata: dict = {}
        self.metadata: dict = {}
        self.client_id: str | None = None
        self._verifier: str | None = None

    def discover(self) -> dict:
        resource = self.http.request(
            "GET", f"{BASE_URL}/.well-known/oauth-protected-resource/mcp"
        )
        if resource.status != 200:
            raise OAuthSimulationError("resource metadata discovery failed")
        self.resource_metadata = resource.json_body
        authorization_server = self.resource_metadata["authorization_servers"][0]
        server = self.http.request(
            "GET", f"{authorization_server}/.well-known/oauth-authorization-server"
        )
        if server.status != 200:
            raise OAuthSimulationError("authorization-server metadata discovery failed")
        self.metadata = server.json_body
        return self.metadata

    def register(self) -> str:
        if not self.metadata:
            self.discover()
        response = self.http.request(
            "POST",
            self.metadata["registration_endpoint"],
            json_body={
                "client_name": "behaviour-os-ticket-03-simulation",
                "redirect_uris": [REDIRECT_URI],
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "token_endpoint_auth_method": "none",
            },
        )
        if response.status not in (200, 201):
            raise OAuthSimulationError("dynamic client registration failed")
        self.client_id = response.json_body["client_id"]
        return self.client_id

    def begin_authorization(self) -> str:
        if self.client_id is None:
            self.register()
        verifier = secrets.token_urlsafe(64)
        state = secrets.token_urlsafe(16)
        query = urlencode(
            {
                "response_type": "code",
                "client_id": self.client_id,
                "redirect_uri": REDIRECT_URI,
                "scope": " ".join(SCOPES),
                "state": state,
                "code_challenge": _s256(verifier),
                "code_challenge_method": "S256",
            }
        )
        response = self.http.request(
            "GET", f"{self.metadata['authorization_endpoint']}?{query}"
        )
        if response.status != 302:
            raise OAuthSimulationError("authorization redirect was not issued")
        returned = parse_qs(urlsplit(response.headers["location"]).query)
        if returned.get("state", [None])[0] != state:
            raise OAuthSimulationError("authorization state mismatch")
        self._verifier = verifier
        return returned["code"][0]

    def exchange_code(self, code: str, verifier: str | None = None) -> HttpResponse:
        return self.http.request(
            "POST",
            self.metadata["token_endpoint"],
            form={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": REDIRECT_URI,
                "client_id": self.client_id or "",
                "code_verifier": verifier if verifier is not None else self._verifier or "",
            },
        )

    def bootstrap(self) -> Credentials:
        self.discover()
        self.register()
        code = self.begin_authorization()
        response = self.exchange_code(code)
        if response.status != 200:
            raise OAuthSimulationError("PKCE token exchange failed")
        payload = response.json_body
        return Credentials(
            access_token=payload["access_token"],
            refresh_token=payload["refresh_token"],
        )

    def refresh(self, refresh_token: str) -> Credentials:
        response = self.http.request(
            "POST",
            self.metadata["token_endpoint"],
            form={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": self.client_id or "",
            },
        )
        if response.status != 200:
            raise OAuthSimulationError("refresh-token grant failed")
        payload = response.json_body
        return Credentials(
            access_token=payload["access_token"],
            refresh_token=payload["refresh_token"],
        )

    def call_mcp(self, access_token: str, days: int) -> HttpResponse:
        return self.http.request(
            "POST",
            RESOURCE_URL,
            headers={
                "authorization": f"Bearer {access_token}",
                "content-type": "application/json",
            },
            json_body={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "queryDailyHealthData",
                    "arguments": {"days": days},
                },
            },
        )


class SimulatedCorosTransport:
    def __init__(self, client: SimulatedOAuthClient) -> None:
        self.client = client

    def fetch(self, access_token: str, days: int) -> str:
        response = self.client.call_mcp(access_token, days)
        if response.status == 401:
            raise CorosUnauthorized("simulated HTTP 401 from /mcp")
        if response.status != 200:
            raise CorosProtocolError(
                f"simulated HTTP {response.status} from /mcp"
            )
        return response.json_body["result"]["content"][0]["text"]


class SimulatedCorosAuthenticator:
    def __init__(self, client: SimulatedOAuthClient) -> None:
        self.client = client

    def refresh(self, credentials: Credentials) -> Credentials:
        try:
            return self.client.refresh(credentials.refresh_token)
        except OAuthSimulationError as exc:
            raise CorosRefreshFailure(str(exc)) from exc
