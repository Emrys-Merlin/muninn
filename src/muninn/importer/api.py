"""The Zotero web API v3, as far as the import needs it.

`Zotero` is what the job talks to; `HttpZotero` is the real one. Items and collections are returned
as the API sends them: `{"key": …, "version": …, "data": {…}}`.
"""

import copy
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from http.client import HTTPException
from typing import NamedTuple, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from muninn.clock import Clock
from muninn.config.zotero import API_KEY, PERSONAL
from muninn.runner import NeedsPerson, RetryableFailure

BASE = "https://api.zotero.org"
PAGE = 100
ATTEMPTS = 3
MAX_WAIT = 300
"""Longest pause within a round that Zotero can ask for; beyond that the round is given up."""
MAX_JSON = 20 * 1024 * 1024
TIMEOUT = 60


class ZoteroError(Exception):
    """Zotero refused one request for a reason that trying again will not change."""


class Zotero(Protocol):
    """One library of the account."""

    library: str
    """`user` or `group:<id>`."""

    def for_library(self, library: str) -> Zotero:
        """The same account's access to another library."""

    def item(self, key: str) -> dict | None:
        """The item, or None if the library has no such item."""

    def children(self, key: str) -> list[dict]:
        """All attachments and notes of an item, or all annotations of an attachment."""

    def collection(self, key: str) -> dict | None: ...

    def download(self, key: str, limit: int) -> bytes:
        """The file of an attachment, at most `limit` bytes. Raises `FileUnavailable`."""

    def check_write(self) -> None:
        """Raise `NeedsPerson` unless items can be changed."""

    def tagged(self, tag: str) -> list[dict]:
        """All items with the tag, attachments and annotations included."""

    def update_tags(self, key: str, tags: list[dict], version: int) -> bool:
        """Replace the item's tags. False if the item is newer than `version`."""


class Response(NamedTuple):
    status: int
    headers: Mapping[str, str]
    """Header names in lower case."""
    body: bytes


Transport = Callable[[str, str, Mapping[str, str], bytes | None, int], Response]
"""`(method, url, headers, body, limit)`. Follows no redirects; reads at most `limit` bytes."""


class TooLarge(ZoteroError):
    """The response is larger than the limit."""


class FileUnavailable(Exception):
    """An attachment's file cannot be had. The message says why."""


class _NoRedirects(HTTPRedirectHandler):
    # urllib would send the API key along to whatever host a redirect names.
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


def urllib_transport(
    method: str, url: str, headers: Mapping[str, str], body: bytes | None, limit: int
) -> Response:
    # No error message may contain the URL: download URLs carry a signature. The host is fine.
    host = urlsplit(url).hostname
    opener = build_opener(_NoRedirects)
    try:
        request = Request(url, data=body, headers=dict(headers), method=method)
        try:
            reply = opener.open(request, timeout=TIMEOUT)
        except HTTPError as error:
            reply = error
        with reply:
            found = {name.lower(): value for name, value in reply.headers.items()}
            status = reply.status or 0
            content = reply.read(limit + 1)
    except URLError as error:
        raise RetryableFailure(f"cannot reach {host}: {error.reason}") from None
    except (OSError, HTTPException, ValueError) as error:
        raise RetryableFailure(f"cannot reach {host}: {type(error).__name__}") from None
    if len(content) > limit:
        raise TooLarge
    length = found.get("content-length", "")
    if method != "HEAD" and length.isdigit() and len(content) < int(length):
        raise RetryableFailure(f"cannot reach {host}: the response was cut off")
    return Response(status, found, content)


@dataclass
class _Account:
    """What the libraries of one key share."""

    user: int | None = None
    writable: set[str] = field(default_factory=set)
    not_before: datetime | None = None
    """When Zotero wants to be asked again."""


class FileSource(Protocol):
    def download(self, key: str, limit: int) -> bytes:
        """The file of an attachment, at most `limit` bytes. Raises `FileUnavailable`."""


class HttpZotero:
    """One library, by default the personal one of the API key's owner."""

    def __init__(
        self,
        api_key: str | None,
        clock: Clock,
        transport: Transport = urllib_transport,
        base: str = BASE,
        files: FileSource | None = None,
    ) -> None:
        self._key = api_key
        self._clock = clock
        self._transport = transport
        self._base = base
        self._files = files
        """Where the personal library's files are, if not in Zotero storage."""
        self._account = _Account()
        self.library = PERSONAL

    def for_library(self, library: str) -> HttpZotero:
        other = copy.copy(self)
        other.library = library
        return other

    def item(self, key: str) -> dict | None:
        return self._object(f"items/{quote(key, safe='')}")

    def collection(self, key: str) -> dict | None:
        return self._object(f"collections/{quote(key, safe='')}")

    def children(self, key: str) -> list[dict]:
        return self._list(f"items/{quote(key, safe='')}/children", {})

    def check_write(self) -> None:
        if self.library in self._account.writable:
            return
        # Asked again every time until it is granted, so a changed key takes effect.
        access = self._key_info().get("access", {})
        if self.library == PERSONAL:
            granted = access.get("user", {})
        else:
            groups = access.get("groups", {})
            granted = groups.get(self.library.removeprefix("group:")) or groups.get("all", {})
        if not granted.get("write"):
            raise NeedsPerson("the Zotero API key has no write access to the library")
        self._account.writable.add(self.library)

    def tagged(self, tag: str) -> list[dict]:
        # A leading minus would search for items without the tag.
        query = {"tag": f"\\{tag}" if tag.startswith("-") else tag}
        return self._list("items", query, must_exist=True)

    def update_tags(self, key: str, tags: list[dict], version: int) -> bool:
        response = self._request(
            "PATCH",
            f"{self._library()}/items/{quote(key, safe='')}",
            body=json.dumps({"tags": tags}).encode(),
            headers={
                "Content-Type": "application/json",
                "If-Unmodified-Since-Version": str(version),
            },
        )
        if response.status == 412:
            return False
        if response.status != 404:  # deleted meanwhile: no tag left to remove
            self._expect(response, 204)
        return True

    def download(self, key: str, limit: int) -> bytes:
        # Files of groups are only ever in Zotero storage.
        if self._files is not None and self.library == PERSONAL:
            return self._files.download(key, limit)
        path = f"{self._library()}/items/{quote(key, safe='')}/file"
        try:
            response = self._request("GET", path, limit=limit)
            self._expect(response, 200, 301, 302, 303, 307, 308, 404)
            for _ in range(ATTEMPTS):
                if response.status not in (301, 302, 303, 307, 308):
                    break
                url = response.headers.get("location", "")
                if not url.startswith("https://"):
                    raise RetryableFailure("Zotero redirected the download to no https URL")
                # Another host: without the API key. The URL is signed, so it is never logged.
                response = self._transport("GET", url, {}, None, limit)
        except TooLarge:
            raise FileUnavailable("the PDF is larger than import.max_pdf_size_mib") from None
        if response.status == 404:
            raise FileUnavailable("Zotero storage has no file for this PDF")
        if response.status != 200:
            # Also a refusal by the file host, whose links expire.
            raise RetryableFailure(f"the download failed: {response.status}")
        return response.body

    def _list(
        self, path: str, parameters: Mapping[str, str], *, must_exist: bool = False
    ) -> list[dict]:
        found: list[dict] = []
        while True:
            # A fixed order, so that pages do not shift while they are read.
            query = urlencode(
                {
                    **parameters,
                    "sort": "dateAdded",
                    "direction": "asc",
                    "limit": PAGE,
                    "start": len(found),
                }
            )
            response = self._request("GET", f"{self._library()}/{path}?{query}")
            if response.status == 404 and not must_exist:
                return found
            self._expect(response, 200)
            page = _json(response)
            found += page
            total = response.headers.get("total-results", "")
            if not page or (len(found) >= int(total) if total.isdigit() else len(page) < PAGE):
                return found

    def _object(self, path: str) -> dict | None:
        response = self._request("GET", f"{self._library()}/{path}")
        if response.status == 404:
            return None
        self._expect(response, 200)
        return _json(response)

    def _library(self) -> str:
        """`/users/<id>` or `/groups/<id>`; the user's id comes from the key."""
        if self.library != PERSONAL:
            return f"/groups/{self.library.removeprefix('group:')}"
        if self._account.user is None:
            self._account.user = self._key_info()["userID"]
        return f"/users/{self._account.user}"

    def _key_info(self) -> dict:
        response = self._request("GET", "/keys/current")
        if response.status == 404:
            raise NeedsPerson("Zotero does not know this API key")
        self._expect(response, 200)
        return _json(response)

    def _request(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        headers: Mapping[str, str] | None = None,
        limit: int = MAX_JSON,
    ) -> Response:
        """One request to the API, obeying `Backoff` and `Retry-After`."""
        if not self._key:
            raise NeedsPerson(f"{API_KEY} is not set")
        sent = {"Zotero-API-Version": "3", "Zotero-API-Key": self._key, **(headers or {})}
        for _ in range(ATTEMPTS):
            self._pause()
            response = self._transport(method, self._base + path, sent, body, limit)
            backoff = _seconds(response.headers.get("backoff"))
            retry = _seconds(response.headers.get("retry-after"))
            if wait := max(backoff, retry):
                self._account.not_before = self._clock.now() + timedelta(seconds=wait)
            if response.status not in (429, 503) or not retry:
                return response
        raise RetryableFailure(f"Zotero keeps answering {response.status}")

    def _pause(self) -> None:
        if self._account.not_before is None:
            return
        seconds = (self._account.not_before - self._clock.now()).total_seconds()
        if seconds > MAX_WAIT:
            raise RetryableFailure(f"Zotero asks to wait {round(seconds)} s")
        if seconds > 0 and self._clock.wait(seconds):
            raise RetryableFailure("stopped while waiting for Zotero")

    def _expect(self, response: Response, *statuses: int) -> None:
        status = response.status
        if status in statuses:
            return
        if status in (401, 403):
            raise NeedsPerson(f"Zotero rejected the API key ({status}); check its permissions")
        if status in (409, 429) or status >= 500:  # 409: the library is locked
            raise RetryableFailure(f"Zotero answered {status}")
        raise ZoteroError(f"Zotero answered {status}")


def _seconds(header: str | None) -> int:
    return int(header) if header and header.strip().isdigit() else 0


def _json(response: Response):
    try:
        return json.loads(response.body)
    except ValueError:
        raise RetryableFailure("Zotero sent something that is not JSON") from None
