"""The HTTP client of the Zotero API, over a fake transport."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from muninn.importer.api import (
    FileUnavailable,
    HttpZotero,
    Response,
    TooLarge,
    ZoteroError,
    urllib_transport,
)
from muninn.runner import NeedsPerson, RetryableFailure


class Transport:
    """Answers with the queued responses and records the requests."""

    def __init__(self, *responses: Response) -> None:
        self.responses = list(responses)
        self.requests: list[tuple[str, str, dict, bytes | None]] = []

    def __call__(self, method, url, headers, body, limit) -> Response:
        self.requests.append((method, url, dict(headers), body))
        return self.responses.pop(0)


def reply(body: object = None, status: int = 200, **headers: str) -> Response:
    headers = {name.replace("_", "-"): value for name, value in headers.items()}
    return Response(status, headers, json.dumps(body).encode())


WHO = reply({"userID": 42, "access": {"user": {"library": True, "write": True}}})


def client(clock, *responses: Response) -> tuple[HttpZotero, Transport]:
    transport = Transport(*responses)
    return HttpZotero("sekrit", clock, transport), transport


def test_user_comes_from_the_key(clock) -> None:
    zotero, transport = client(clock, WHO, reply({"key": "A"}), reply(status=404))
    assert zotero.item("A") == {"key": "A"}
    assert zotero.item("B") is None
    urls = [url for _, url, _, _ in transport.requests]
    assert urls == [
        "https://api.zotero.org/keys/current",
        "https://api.zotero.org/users/42/items/A",
        "https://api.zotero.org/users/42/items/B",
    ]
    assert all(h["Zotero-API-Key"] == "sekrit" for _, _, h, _ in transport.requests)
    assert all("sekrit" not in url for url in urls)


def test_paging(clock) -> None:
    first = reply([{"key": str(i)} for i in range(100)], total_results="130")
    second = reply([{"key": str(i)} for i in range(100, 130)], total_results="130")
    zotero, transport = client(clock, WHO, first, second)
    assert len(zotero.children("A")) == 130
    assert "start=0" in transport.requests[1][1]
    assert "start=100" in transport.requests[2][1]
    assert "limit=100" in transport.requests[2][1]


def test_rate_limit_waits_and_repeats(clock) -> None:
    zotero, transport = client(clock, WHO, reply(status=429, retry_after="7"), reply({"key": "A"}))
    assert zotero.item("A") == {"key": "A"}
    assert clock.waits == [7]
    assert len(transport.requests) == 3


def test_backoff_delays_the_next_request(clock) -> None:
    zotero, _ = client(clock, WHO, reply({}, backoff="30"), reply({}))
    zotero.item("A")
    clock.advance(10)
    zotero.item("A")
    assert clock.waits == [20]


def test_long_wait_gives_up_the_round_and_is_still_obeyed(clock) -> None:
    zotero, transport = client(clock, WHO, reply(status=503, retry_after="4000"), reply({}))
    with pytest.raises(RetryableFailure):
        zotero.item("A")
    with pytest.raises(RetryableFailure):
        zotero.item("A")
    assert len(transport.requests) == 2
    assert clock.waits == []


@pytest.mark.parametrize(
    ("status", "error"),
    [(403, NeedsPerson), (500, RetryableFailure), (429, RetryableFailure), (400, ZoteroError)],
)
def test_errors(clock, status, error) -> None:
    zotero, _ = client(clock, WHO, reply(status=status))
    with pytest.raises(error):
        zotero.item("A")


@pytest.mark.parametrize("status", [403, 404])
def test_rejected_key(clock, status) -> None:
    zotero, _ = client(clock, reply(status=status))
    with pytest.raises(NeedsPerson):
        zotero.item("A")


def test_missing_key(clock) -> None:
    zotero = HttpZotero(None, clock, Transport())
    with pytest.raises(NeedsPerson, match="MUNINN_ZOTERO_API_KEY"):
        zotero.item("A")


def test_transport_follows_no_redirect(monkeypatch) -> None:
    """The one test with a socket (on localhost): urllib must not carry the key elsewhere."""
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen.append(self.path)
            self.send_response(302)
            self.send_header("Location", "/elsewhere?signature=x")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/file"
        response = urllib_transport("GET", url, {"Zotero-API-Key": "k"}, None, 100)
    finally:
        server.shutdown()
        server.server_close()
    assert (response.status, response.headers["location"]) == (302, "/elsewhere?signature=x")
    assert seen == ["/file"]


def test_download_follows_the_redirect_without_the_key(clock) -> None:
    url = "https://files.example.com/x?signature=s"
    file = Response(200, {}, b"%PDF")
    zotero, transport = client(clock, WHO, reply(status=302, location=url), file)
    assert zotero.download("A", 100) == b"%PDF"
    assert transport.requests[1][1] == "https://api.zotero.org/users/42/items/A/file"
    assert transport.requests[2][1:3] == (url, {})


@pytest.mark.parametrize(
    ("answers", "error"),
    [
        ([reply(status=404)], FileUnavailable),
        ([reply(status=403)], NeedsPerson),
        ([reply(status=302, location="http://example.com/x")], RetryableFailure),
        (
            [reply(status=302, location="https://e.com/x?sig=s"), reply(status=403)],
            RetryableFailure,
        ),
        ([reply(status=302, location="https://e.com/x?sig=s"), reply(status=404)], FileUnavailable),
    ],
)
def test_download_failures(clock, answers, error) -> None:
    zotero, _ = client(clock, WHO, *answers)
    with pytest.raises(error) as raised:
        zotero.download("A", 100)
    assert "sig=" not in str(raised.value)


def test_download_over_the_limit(clock) -> None:
    def transport(method, url, headers, body, limit) -> Response:
        if url.endswith("/keys/current"):
            return WHO
        raise TooLarge

    with pytest.raises(FileUnavailable, match="max_pdf_size_mib"):
        HttpZotero("sekrit", clock, transport).download("A", 1)


def test_tag_search_and_update(clock) -> None:
    zotero, transport = client(clock, WHO, reply([]), reply(status=204), reply(status=412))
    assert zotero.tagged("-x") == []
    assert zotero.update_tags("A", [{"tag": "b"}], 7)
    assert not zotero.update_tags("A", [], 7)
    assert "tag=%5C-x" in transport.requests[1][1]
    method, url, headers, body = transport.requests[2]
    assert (method, url) == ("PATCH", "https://api.zotero.org/users/42/items/A")
    assert headers["If-Unmodified-Since-Version"] == "7"
    assert json.loads(body or b"") == {"tags": [{"tag": "b"}]}


def test_write_access_is_asked_for_until_granted(clock) -> None:
    read_only = reply({"userID": 42, "access": {"user": {"library": True}}})
    zotero, transport = client(clock, read_only, WHO)
    with pytest.raises(NeedsPerson, match="write access"):
        zotero.check_write()
    zotero.check_write()
    zotero.check_write()
    assert len(transport.requests) == 2


def test_group_library(clock) -> None:
    who = reply({"userID": 42, "access": {"groups": {"all": {"write": True}, "8": {}}}})
    zotero, transport = client(clock, who, reply([]), reply(status=404), who, who)
    group = zotero.for_library("group:77")
    group.check_write()
    assert group.tagged("t") == []
    assert transport.requests[1][1].startswith("https://api.zotero.org/groups/77/items?")
    with pytest.raises(ZoteroError):
        group.tagged("t")
    with pytest.raises(NeedsPerson):
        zotero.check_write()  # no access to the personal library


def test_libraries_share_the_backoff(clock) -> None:
    zotero, _ = client(clock, reply({}, backoff="5"), reply({}))
    zotero.for_library("group:1").item("A")
    zotero.for_library("group:2").item("A")
    assert clock.waits == [5]
