import pytest
import requests

from taste.http_client import ApiError, GaveUpError, HttpClient, new_session
from tests.conftest import FAKE_LASTFM_KEY, FakeResponse, FakeTransport, runs_without_requests


def sequence(*responses):
    items = list(responses)

    def handler(url, params):
        return items.pop(0)

    return handler


def test_success_first_try(make_client, sleeper):
    client, transport = make_client(sequence(FakeResponse(200, {"ok": True})))
    assert client.get_json("https://example.test").data == {"ok": True}
    assert len(transport.calls) == 1
    assert sleeper.delays == []


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_retries_retryable_http_status_with_backoff(make_client, sleeper, status):
    client, transport = make_client(
        sequence(FakeResponse(status, {}), FakeResponse(status, {}), FakeResponse(200, {"ok": 1}))
    )
    assert client.get_json("https://example.test").data == {"ok": 1}
    assert len(transport.calls) == 3
    backoff = [d for d in sleeper.delays if d >= 1]
    assert backoff == [2.0, 4.0]


def test_retry_after_header_wins_when_longer(make_client, sleeper):
    client, _ = make_client(
        sequence(FakeResponse(429, {}, headers={"Retry-After": "10"}), FakeResponse(200, {}))
    )
    client.get_json("https://example.test")
    assert 10.0 in sleeper.delays


def test_gives_up_after_max_retries(make_client, sleeper):
    client, transport = make_client(lambda url, params: FakeResponse(503, {}))
    with pytest.raises(GaveUpError) as info:
        client.get_json("https://example.test")
    assert len(transport.calls) == 5  # first try + 4 retries
    assert [d for d in sleeper.delays if d >= 1] == [2.0, 4.0, 8.0, 16.0]
    assert "gave up after 4 retries" in str(info.value)


def test_non_retryable_status_fails_immediately(make_client, sleeper):
    client, transport = make_client(lambda url, params: FakeResponse(404, {"error": "nope"}))
    with pytest.raises(ApiError) as info:
        client.get_json("https://example.test")
    assert not info.value.retryable
    assert len(transport.calls) == 1


def test_network_errors_are_retried_and_redacted(make_client):
    url = f"https://ws.example.test/?api_key={FAKE_LASTFM_KEY}"
    error = requests.ConnectionError(f"Max retries exceeded with url: {url}")
    client, transport = make_client(lambda u, p: error)
    with pytest.raises(GaveUpError) as info:
        client.get_json(url)
    assert FAKE_LASTFM_KEY not in str(info.value)
    assert "ConnectionError" in str(info.value)


def test_non_json_body_is_retried(make_client):
    client, transport = make_client(
        sequence(FakeResponse(200, "<html>oops</html>"), FakeResponse(200, {"ok": 1}))
    )
    assert client.get_json("https://example.test").data == {"ok": 1}
    assert len(transport.calls) == 2


def test_redact_strips_key_values_and_query_params():
    client = HttpClient(FakeTransport(lambda u, p: None), secrets=["s3cret-value"])
    text = "failed: https://x.test/?api_key=abc123&user=me plus s3cret-value"
    redacted = client.redact(text)
    assert "abc123" not in redacted
    assert "s3cret-value" not in redacted
    assert "user=me" in redacted


def test_throttle_spaces_requests(sleeper):
    now = [100.0]
    client = HttpClient(
        FakeTransport(lambda u, p: FakeResponse(200, {})),
        sleep=sleeper,
        clock=lambda: now[0],
        min_interval=0.3,
    )
    client.get_json("https://example.test")
    now[0] += 0.1
    client.get_json("https://example.test")
    assert sleeper.delays == [pytest.approx(0.2)]


def test_http_client_with_a_fake_transport_does_not_import_requests():
    runs_without_requests(
        "from taste.http_client import HttpClient\n"
        "class Fake:\n"
        "    def get(self, url, **kw):\n"
        "        raise TimeoutError\n"
        "    def request(self, method, url, **kw):\n"
        "        raise TimeoutError\n"
        "client = HttpClient(Fake())\n"
        "assert client.transport is not None\n"
    )


def test_http_client_without_a_transport_builds_a_real_session():
    # The default path imports requests on first use, and the client is unchanged.
    client = HttpClient()
    assert isinstance(client.transport, requests.Session)


@pytest.mark.parametrize(
    ("error", "retryable", "text"),
    [
        (requests.Timeout("slow"), True, "network error: Timeout"),
        (requests.ConnectionError("down"), True, "network error: ConnectionError"),
        (
            requests.exceptions.ChunkedEncodingError("cut off"),
            True,
            "network error: ChunkedEncodingError",
        ),
        (requests.TooManyRedirects("loop"), False, "request error: TooManyRedirects"),
    ],
)
def test_requests_errors_still_map_to_the_apps_errors(error, retryable, text):
    client = HttpClient(
        FakeTransport(lambda u, p: error), sleep=lambda s: None, max_retries=0, jitter=lambda: 0
    )
    response, api_error, _ = client._attempt("https://example.test", None, None, lambda s, d: None)
    assert response is None
    assert api_error.retryable is retryable
    assert text in str(api_error)


# ---------------------------------------------------------------------------
# Audit fixes (2026-11-27)
# ---------------------------------------------------------------------------


def test_a_key_cut_by_the_length_limit_is_still_redacted(make_client):
    """The error body was cut to 300 characters before redacting, so a key that straddled
    the cut was no longer a whole match and its first half went out in the message."""
    for pad in range(250, 300):
        body = {"detail": "x" * pad + FAKE_LASTFM_KEY}
        client, _ = make_client(lambda url, params, body=body: FakeResponse(400, body))
        with pytest.raises(ApiError) as info:
            client.get_json("https://example.test")
        assert FAKE_LASTFM_KEY[:8] not in str(info.value), pad
        assert len(str(info.value)) < 400


def test_a_deeply_nested_body_reads_as_not_json(make_client):
    class Deep(FakeResponse):
        def json(self):
            raise RecursionError("maximum recursion depth exceeded")

    client, transport = make_client(lambda url, params: Deep(200, None), max_retries=1)
    with pytest.raises(GaveUpError, match="isn't JSON"):
        client.get_json("https://example.test")
    assert len(transport.calls) == 2


def test_close_closes_only_a_session_the_client_made(monkeypatch):
    closed = []

    class Session:
        def close(self):
            closed.append("made here")

    monkeypatch.setattr(
        "taste.http_client.load_requests", lambda: type("R", (), {"Session": Session})
    )
    with HttpClient(secrets=[]):
        pass
    assert closed == ["made here"]
    transport = FakeTransport(lambda u, p: FakeResponse(200, {}))
    transport.close = lambda: closed.append("passed in")
    HttpClient(transport).close()
    assert closed == ["made here"]  # a transport passed in is the caller's to close


def test_closing_clients_closes_every_client_it_made():
    from taste.runner import closing_clients

    made = []

    def factory(secrets):
        client = HttpClient(FakeTransport(lambda u, p: FakeResponse(200, {})), secrets=secrets)
        client.closed = False
        client.close = lambda: setattr(client, "closed", True)
        made.append(client)
        return client

    with closing_clients(factory) as make:
        make(["a"])
        make(["b"])
        assert not any(c.closed for c in made)
    assert [c.closed for c in made] == [True, True]


def test_two_threads_sharing_a_client_still_take_turns():
    import threading

    gaps = []
    clock_lock = threading.Lock()

    def sleep(seconds):
        with clock_lock:
            gaps.append(seconds)

    client = HttpClient(
        FakeTransport(lambda u, p: FakeResponse(200, {})),
        sleep=sleep,
        clock=lambda: 100.0,  # time stands still: every request after the first must wait
        min_interval=0.3,
    )
    threads = [
        threading.Thread(target=lambda: client.get_json("https://example.test")) for _ in range(8)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert len(gaps) == 7 and all(g == pytest.approx(0.3) for g in gaps)


def test_a_redirect_to_another_site_drops_every_header_that_could_hold_a_key():
    session = new_session()
    try:
        first = requests.Request(
            "GET",
            "https://api.example.test/v2/list",
            headers={"X-MAL-CLIENT-ID": "fake-id", "Authorization": "Bearer x", "Accept": "*/*"},
        ).prepare()
        response = requests.Response()
        response.request = first

        elsewhere = first.copy()
        elsewhere.prepare_url("https://other.example.test/v2/list", None)
        session.rebuild_auth(elsewhere, response)
        assert dict(elsewhere.headers).keys() <= {"Accept"}

        same_site = first.copy()
        same_site.prepare_url("https://api.example.test/v2/list?page=2", None)
        session.rebuild_auth(same_site, response)
        assert same_site.headers["X-MAL-CLIENT-ID"] == "fake-id"
    finally:
        session.close()
