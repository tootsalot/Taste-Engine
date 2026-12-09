"""Plain-language lines for what went wrong during a sync, and a summary at the end.

A step that fails writes one line through the sync's usual `out`: what failed, why, and
what was skipped. The line is a `ProblemLine`, an ordinary string that also carries the
`Problem`, so a `Report` wrapped around `out` can collect them (from every source's
thread) and sum them up when the sync ends. Nothing here reads a key or a response body:
the reasons are built from HTTP status codes, error codes, and exception type names. An
error the source code wrote itself (which may quote a short message the service sent, like
a TMDB status message) is passed on cut to `_MAX_REASON` characters, and every message has
already been through the HTTP client's redactor.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable
from dataclasses import dataclass

from taste.config import ConfigError
from taste.http_client import REQUEST_TIMEOUT_SECONDS, ApiError, GaveUpError
from taste.secrets_store import SecretStoreError

_HTTP = re.compile(r"^(?:[\w.]+ )?HTTP (\d{3})\b")
_NOT_DATA = "with a body that isn't JSON"
_LASTFM = re.compile(r"^Last\.fm error (\d+): ?(.*)$", re.DOTALL)
_NETWORK = re.compile(r"^network error: (\w+)")
_REQUEST = re.compile(r"^request error: (\w+)")

# Last.fm's own error codes (https://www.last.fm/api/errorcodes).
_LASTFM_KEY = {10, 26}  # invalid or suspended API key
_LASTFM_NOT_FOUND = {6}
_LASTFM_LIMIT = {29}
_LASTFM_THEIR_SIDE = {8, 11, 16}  # operation failed, offline, temporarily unavailable
_BY_USERNAME = {"MyAnimeList", "Last.fm"}  # the sources that read a typed username
_MAX_REASON = 200  # a service's own message is cut to this many characters


@dataclass(frozen=True)
class Problem:
    what: str  # "MyAnimeList sync", "Last.fm track lengths"
    why: str
    skipped: str


class ProblemLine(str):
    """A log line that also carries the `Problem` it describes."""

    problem: Problem


def _sentence(text: str) -> str:
    text = text.strip().rstrip(".")
    return text[:1].upper() + text[1:] if text else text


def problem(what: str, why: str, skipped: str) -> ProblemLine:
    """The line for one failed step."""
    found = Problem(what, _sentence(why), _sentence(skipped))
    line = ProblemLine(f"Problem: {what} failed. Why: {found.why}. Skipped: {found.skipped}.")
    line.problem = found
    return line


def failed(source: str, step: str, exc: BaseException, skipped: str) -> ProblemLine:
    """The line for a step of `source` that stopped on `exc`."""
    return problem(f"{source} {step}", reason(exc, source), skipped)


def reason(exc: BaseException, source: str) -> str:
    """Why a call to `source` failed, in plain words, with the status or code it gave."""
    if isinstance(exc, GaveUpError):
        if exc.last_error is None:
            return str(exc)
        return f"{reason(exc.last_error, source)}. Tried {exc.attempts} times"
    if isinstance(exc, (ConfigError, SecretStoreError)):
        return str(exc)  # written for people already: a missing key, a store that can't be read
    if not isinstance(exc, ApiError):
        return f"an unexpected error ({type(exc).__name__})"
    text = str(exc)
    if found := _NETWORK.match(text):
        name = found.group(1)
        if "Timeout" in name:
            return f"{source} didn't answer within {REQUEST_TIMEOUT_SECONDS} seconds (timed out)"
        if name == "ConnectionError":
            return f"couldn't reach {source} (no connection; check the internet connection)"
        return f"a network error while reaching {source} ({name})"
    if found := _REQUEST.match(text):
        return f"the request to {source} couldn't be made ({found.group(1)})"
    if found := _LASTFM.match(text):
        return _lastfm_reason(int(found.group(1)), found.group(2))
    if found := _HTTP.match(text):
        status = int(found.group(1))
        if _NOT_DATA in text:
            return f"{source} sent an answer that wasn't data (HTTP {status})"
        return _http_reason(status, source)
    if len(text) > _MAX_REASON:
        text = text[:_MAX_REASON].rstrip() + "…"
    if exc.status is not None and str(exc.status) not in text:
        return f"{text.rstrip('.')} (HTTP {exc.status})"
    return text


def _http_reason(status: int, source: str) -> str:
    if status == 401:
        return f"{source} refused the key or sign-in (HTTP 401). Check it in Settings"
    if status == 403:
        return f"{source} refused access (HTTP 403). Check the key in Settings"
    if status == 404:
        if source in _BY_USERNAME:
            return f"{source} couldn't find it (HTTP 404). Check the username in Settings"
        return f"{source} couldn't find it (HTTP 404)"
    if status == 429:
        return f"{source} is rate limiting the app (HTTP 429): too many requests in a short time"
    if status >= 500:
        return f"{source} is having trouble on its side (HTTP {status})"
    return f"{source} refused the request (HTTP {status})"


def _lastfm_reason(code: int, message: str) -> str:
    if code in _LASTFM_KEY:
        return f"Last.fm refused the API key (error {code}). Check it in Settings"
    if code in _LASTFM_NOT_FOUND:
        return f"Last.fm couldn't find it (error {code}). Check the username in Settings"
    if code in _LASTFM_LIMIT:
        return f"Last.fm is rate limiting the app (error {code}): too many requests in a short time"
    if code in _LASTFM_THEIR_SIDE:
        return f"Last.fm is having trouble on its side (error {code})"
    said = message.split(" - ")[0].strip().rstrip(".")
    return f"Last.fm said: {said} (error {code})" if said else f"Last.fm error {code}"


class Report:
    """Wraps a sync's `out`: passes every line on and keeps the problems. Thread safe,
    since Sync everything runs each source in its own thread."""

    def __init__(self, out: Callable[[str], None]) -> None:
        self._out = out
        self._lock = threading.Lock()
        self.problems: list[Problem] = []

    def out(self, message: str) -> None:
        if isinstance(message, ProblemLine):
            self.keep(message)
        self._out(message)

    def keep(self, line: ProblemLine) -> None:
        """Count a problem whose line was shown some other way."""
        with self._lock:
            self.problems.append(line.problem)

    def summary(self) -> list[str]:
        """The lines that end the sync: none went wrong, or one line per problem."""
        with self._lock:
            problems = list(self.problems)
        if not problems:
            return ["Summary: everything finished without errors."]
        count = len(problems)
        lines = [f"Summary: {count} problem{'' if count == 1 else 's'} during this sync."]
        lines += [f"- {p.what}: {p.why}." for p in problems]
        return lines
