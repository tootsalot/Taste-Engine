"""Shared HTTP client: throttling, retries with exponential backoff, and secret redaction.

Both sources go through this client. It never logs URLs, because a Last.fm URL
contains the API key, and every error message passes through `redact()` before
it's raised.
"""

from __future__ import annotations

import contextlib
import random
import re
import sys
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Protocol

RETRYABLE_HTTP_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_RETRY_AFTER_SECONDS = 60.0
REQUEST_TIMEOUT_SECONDS = 30
# Error messages are cut to this length, after redacting: cut first, a key straddling the
# cut was no longer a whole match and its first half went out.
MAX_ERROR_CHARS = 320

# The names in raw.SECRET_PARAMS. \b: "status_code=500" is not a sign-in's "code=".
_KEY_IN_URL = re.compile(
    r"\b(api_key|api_sig|sk|token|client_id|request_token|access_token|refresh_token|code"
    r"|code_verifier)=[^&\s'\"]+",
    re.IGNORECASE,
)


# I import `requests` on first real use, not at the top: it took a good share of the
# app's start-up, and a client given a fake transport never needs it.
def load_requests() -> Any:
    import requests

    return requests


# Headers a redirect to another site may keep. Everything else (X-MAL-CLIENT-ID, say)
# can carry a key, and requests itself only drops Authorization.
REDIRECT_SAFE_HEADERS = frozenset(
    {"user-agent", "accept", "accept-encoding", "accept-language", "connection"}
)


def strip_for_redirect(headers: Any) -> None:
    """Drop every header not in REDIRECT_SAFE_HEADERS, in place."""
    for name in list(headers):
        if name.lower() not in REDIRECT_SAFE_HEADERS:
            del headers[name]


def new_session() -> Any:
    """A requests session that follows redirects as usual, except that a redirect to
    another host loses every header that could hold a key, not just Authorization."""
    requests = load_requests()

    class _Session(requests.Session):
        def rebuild_auth(self, prepared_request: Any, response: Any) -> None:
            super().rebuild_auth(prepared_request, response)
            if self.should_strip_auth(response.request.url, prepared_request.url):
                strip_for_redirect(prepared_request.headers)

    return _Session()


def transient_errors() -> tuple[type[BaseException], ...]:
    """The `requests` errors worth retrying. Empty until `requests` has been imported,
    because nothing can raise one before then."""
    module = sys.modules.get("requests")
    if module is None:
        return ()
    # ChunkedEncodingError: the connection dropped partway through the answer. It isn't
    # a ConnectionError in `requests`.
    return (module.Timeout, module.ConnectionError, module.exceptions.ChunkedEncodingError)


def request_errors() -> tuple[type[BaseException], ...]:
    """Every error `requests` raises, or an empty tuple while it isn't imported."""
    module = sys.modules.get("requests")
    return () if module is None else (module.RequestException,)


class ApiError(RuntimeError):
    """An API call failed. `retryable` says whether trying again could help."""

    def __init__(self, message: str, *, retryable: bool, status: int | None = None) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.status = status


class GaveUpError(ApiError):
    """Retries ran out."""

    def __init__(self, message: str, attempts: int, last_error: ApiError | None = None) -> None:
        super().__init__(message, retryable=False)
        self.attempts = attempts
        self.last_error = last_error


class Transport(Protocol):
    """The subset of requests.Session the client uses. Tests pass a fake."""

    def get(self, url: str, **kwargs: Any) -> Any: ...

    def request(self, method: str, url: str, **kwargs: Any) -> Any: ...


# A checker inspects a parsed response and raises ApiError if it's an error.
ResponseChecker = Callable[[int, Any], None]


def default_checker(status: int, data: Any) -> None:
    if status in RETRYABLE_HTTP_STATUSES:
        raise ApiError(f"HTTP {status}", retryable=True, status=status)
    if status >= 400:
        # Whole here; the client redacts the message and then shortens it.
        raise ApiError(f"HTTP {status}: {data}", retryable=False, status=status)


@dataclass
class Response:
    status: int
    data: Any


class HttpClient:
    def __init__(
        self,
        transport: Transport | None = None,
        *,
        secrets: Iterable[str] = (),
        min_interval: float = 0.3,
        max_retries: int = 4,
        backoff_base: float = 2.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        jitter: Callable[[], float] = lambda: random.uniform(0, 0.25),
    ) -> None:
        # A session made here is closed here (close); a transport passed in is the caller's.
        self._owns_transport = transport is None
        self.transport = transport if transport is not None else new_session()
        self.secrets = [s for s in secrets if s]
        self.min_interval = min_interval
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.sleep = sleep
        self.clock = clock
        self.jitter = jitter
        self._last_request_at: float | None = None
        self._throttle_lock = threading.Lock()

    def close(self) -> None:
        """Close the session this client made. Left open, each sync and connection test
        kept its sockets until the garbage collector got to it."""
        if self._owns_transport:
            with contextlib.suppress(Exception):
                self.transport.close()

    def __enter__(self) -> HttpClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def redact(self, text: str) -> str:
        text = _KEY_IN_URL.sub(r"\1=<redacted>", text)
        for secret in self.secrets:
            text = text.replace(secret, "<redacted>")
        return text

    def _message(self, text: str) -> str:
        """An error message to raise: redacted first, then cut to MAX_ERROR_CHARS."""
        text = self.redact(text)
        return text if len(text) <= MAX_ERROR_CHARS else text[: MAX_ERROR_CHARS - 3] + "..."

    def _throttle(self) -> None:
        # Held through the wait: two threads sharing a client take turns, as one would.
        with self._throttle_lock:
            self._space_out()

    def _space_out(self) -> None:
        if self._last_request_at is not None:
            wait = self.min_interval - (self.clock() - self._last_request_at)
            if wait > 0:
                self.sleep(wait)
        self._last_request_at = self.clock()

    def _attempt(
        self,
        url: str,
        params: dict[str, Any] | None,
        headers: dict[str, str] | None,
        checker: ResponseChecker,
        method: str = "GET",
        body: dict[str, Any] | None = None,
        form: dict[str, Any] | None = None,
    ) -> tuple[Response | None, ApiError | None, float | None]:
        """One request. Returns (response, None, None) or (None, error, retry_after)."""
        self._throttle()
        try:
            if method == "GET":
                resp = self.transport.get(
                    url, params=params, headers=headers, timeout=REQUEST_TIMEOUT_SECONDS
                )
            elif form is not None:
                # Form-encoded (OAuth token endpoints want this, not JSON).
                resp = self.transport.request(
                    method,
                    url,
                    params=params,
                    data=form,
                    headers=headers,
                    timeout=REQUEST_TIMEOUT_SECONDS,
                )
            else:
                resp = self.transport.request(
                    method,
                    url,
                    params=params,
                    json=body,
                    headers=headers,
                    timeout=REQUEST_TIMEOUT_SECONDS,
                )
        except transient_errors() as exc:
            # Only the exception type is kept. Its message includes the URL, which can hold a key.
            return None, ApiError(f"network error: {type(exc).__name__}", retryable=True), None
        except request_errors() as exc:
            return None, ApiError(f"request error: {type(exc).__name__}", retryable=False), None

        retry_after = _parse_retry_after(getattr(resp, "headers", {}) or {})
        try:
            data = resp.json()
        except (ValueError, RecursionError):  # deeply nested JSON exhausts the parser's stack
            data = None
        try:
            checker(resp.status_code, data)
            if data is None:
                raise ApiError(
                    f"HTTP {resp.status_code} with a body that isn't JSON",
                    retryable=True,
                    status=resp.status_code,
                )
        except ApiError as exc:
            return None, exc, retry_after
        return Response(resp.status_code, data), None, None

    def get_json(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        checker: ResponseChecker = default_checker,
    ) -> Response:
        """GET a JSON resource, retrying retryable failures with exponential backoff."""
        return self.request_json("GET", url, params=params, headers=headers, checker=checker)

    def request_json(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        form: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        checker: ResponseChecker = default_checker,
        max_retries: int | None = None,
    ) -> Response:
        """Any method with an optional JSON body (TMDB's sign-in uses POST and DELETE), or
        a form-encoded one (`form`, for OAuth token endpoints). `max_retries` overrides the
        client's, for a request that mustn't be sent twice."""
        retries = self.max_retries if max_retries is None else max_retries
        last_error: ApiError | None = None
        for attempt in range(retries + 1):
            response, error, retry_after = self._attempt(
                url, params, headers, checker, method, body, form
            )
            if response is not None:
                return response
            assert error is not None
            last_error = error
            if not error.retryable:
                raise ApiError(self._message(str(error)), retryable=False, status=error.status)
            if attempt == retries:
                break
            delay = self.backoff_base * (2**attempt) + self.jitter()
            if retry_after is not None:
                delay = max(delay, retry_after)
            self.sleep(delay)
        raise GaveUpError(
            self._message(f"gave up after {retries} retries, last error: {last_error}"),
            attempts=retries + 1,
            last_error=last_error
            and ApiError(self._message(str(last_error)), retryable=True, status=last_error.status),
        )


def _parse_retry_after(headers: Any) -> float | None:
    value = headers.get("Retry-After") if hasattr(headers, "get") else None
    if value is None:
        return None
    try:
        return min(float(value), MAX_RETRY_AFTER_SECONDS)
    except (TypeError, ValueError):
        return None
