"""The plain-language lines a sync writes when a step fails, and the summary at the end."""

from __future__ import annotations

import threading

from taste import sync_report
from taste.config import ConfigError
from taste.http_client import ApiError, GaveUpError, HttpClient
from tests.conftest import FakeResponse, FakeTransport


def why(exc, source="MyAnimeList"):
    return sync_report.reason(exc, source)


def test_http_statuses_say_what_they_mean():
    assert why(ApiError("MAL HTTP 401: invalid_token", retryable=False, status=401)) == (
        "MyAnimeList refused the key or sign-in (HTTP 401). Check it in Settings"
    )
    assert "refused access (HTTP 403)" in why(ApiError("TMDB HTTP 403: x", retryable=False))
    assert "couldn't find it (HTTP 404)" in why(ApiError("HTTP 404: {}", retryable=False))
    assert "rate limiting the app (HTTP 429)" in why(ApiError("HTTP 429", retryable=True))
    assert why(ApiError("HTTP 503", retryable=True), "Hardcover") == (
        "Hardcover is having trouble on its side (HTTP 503)"
    )
    assert "wasn't data (HTTP 200)" in why(
        ApiError("HTTP 200 with a body that isn't JSON", retryable=True, status=200)
    )


def test_a_404_mentions_the_username_only_where_there_is_one():
    missing = ApiError("HTTP 404: {}", retryable=False)
    assert why(missing).endswith("Check the username in Settings")
    assert why(missing, "TMDB") == "TMDB couldn't find it (HTTP 404)"


def test_a_long_message_from_a_service_is_cut_short():
    text = why(ApiError("Hardcover: " + "x" * 500, retryable=False), "Hardcover")
    assert len(text) <= sync_report._MAX_REASON + 1 and text.endswith("…")


def test_csv_cells_with_a_formula_after_spaces_are_quoted():
    from taste.reports import safe_cell

    assert safe_cell("  =1+1") == "'  =1+1"
    assert safe_cell("\n@SUM(A1)") == "'\n@SUM(A1)"
    assert safe_cell("A title") == "A title"


def test_an_odd_deezer_answer_is_no_match():
    from taste.sources.deezer import best_match

    assert best_match("A", ["not", "a", "dict"]) is None
    assert best_match("A", {"data": [None, "x", {"name": 5}, {"name": "a"}]}) == {"name": "a"}


def test_a_response_body_is_never_repeated():
    line = why(ApiError("MAL HTTP 400: some text from the server", retryable=False))
    assert "some text" not in line and "HTTP 400" in line


def test_network_errors_say_timed_out_or_no_connection():
    assert why(ApiError("network error: ReadTimeout", retryable=True)) == (
        "MyAnimeList didn't answer within 30 seconds (timed out)"
    )
    assert "no connection" in why(ApiError("network error: ConnectionError", retryable=True))
    assert "(SSLError)" in why(ApiError("request error: SSLError", retryable=False))


def test_last_fm_codes_are_explained():
    def lastfm(code, message):
        return why(ApiError(f"Last.fm error {code}: {message}", retryable=False), "Last.fm")

    assert lastfm(10, "Invalid API key") == (
        "Last.fm refused the API key (error 10). Check it in Settings"
    )
    assert "trouble on its side (error 8)" in lastfm(8, "Operation failed - Most likely x")
    assert "rate limiting" in lastfm(29, "Rate limit exceeded")
    assert lastfm(17, "Login: User required to be logged in - see docs") == (
        "Last.fm said: Login: User required to be logged in (error 17)"
    )


def test_retries_that_ran_out_say_why_and_how_often():
    exc = GaveUpError(
        "gave up after 3 retries, last error: network error: Timeout",
        attempts=4,
        last_error=ApiError("network error: Timeout", retryable=True),
    )
    assert why(exc, "TMDB") == "TMDB didn't answer within 30 seconds (timed out). Tried 4 times"


def test_written_messages_and_other_errors():
    expired = ApiError(
        "Hardcover's sign-in has run out. Connect your account again in Settings.",
        retryable=False,
        status=401,
    )
    assert why(expired, "Hardcover") == (
        "Hardcover's sign-in has run out. Connect your account again in Settings (HTTP 401)"
    )
    assert why(ConfigError("connect your TMDB account on the Settings page first.")) == (
        "connect your TMDB account on the Settings page first."
    )
    assert why(ValueError("secret detail")) == "an unexpected error (ValueError)"


def test_a_line_says_what_failed_why_and_what_was_skipped():
    line = sync_report.failed(
        "TMDB", "sync", ApiError("HTTP 502", retryable=True), "the rest of this sync"
    )
    assert line == (
        "Problem: TMDB sync failed. Why: TMDB is having trouble on its side (HTTP 502). "
        "Skipped: The rest of this sync."
    )
    assert isinstance(line, str) and line.problem.what == "TMDB sync"


def test_the_report_passes_lines_on_and_sums_up_the_problems():
    seen = []
    report = sync_report.Report(seen.append)
    report.out("MAL: 3 entries, 0 new")
    assert report.summary() == ["Summary: everything finished without errors."]
    report.out(sync_report.problem("Last.fm track lengths", "it timed out", "the rest"))
    report.out(sync_report.problem("Deezer artist photos", "HTTP 503", "the rest"))
    assert len(seen) == 3
    assert report.summary() == [
        "Summary: 2 problems during this sync.",
        "- Last.fm track lengths: It timed out.",
        "- Deezer artist photos: HTTP 503.",
    ]


def test_the_report_collects_from_several_threads():
    report = sync_report.Report(lambda line: None)

    def work(name):
        for _ in range(50):
            report.out(sync_report.problem(name, "why", "what"))

    threads = [threading.Thread(target=work, args=(f"s{i}",)) for i in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(report.problems) == 200


def test_a_key_never_reaches_the_line():
    """The client redacts its errors before they are raised; the line keeps that."""
    key = "fake-secret-key-123"

    def handler(url, params):
        return FakeResponse(400, {"message": f"bad key {key}"})

    client = HttpClient(FakeTransport(handler), secrets=[key], sleep=lambda s: None)
    try:
        client.get_json("https://api.example.test/x", params={"api_key": key})
    except ApiError as exc:
        line = sync_report.failed("Example", "sync", exc, "everything")
    assert key not in line
