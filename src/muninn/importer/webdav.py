"""PDFs from the WebDAV server Zotero syncs its files to.

Zotero keeps each file as `<url>/zotero/<attachment key>.zip` (next to a `.prop` file, which is not
needed here). The archive is read in memory: nothing is ever unpacked to a path it names.
"""

import base64
import io
import zipfile
import zlib
from urllib.parse import quote

from muninn.config.zotero import WEBDAV_PASSWORD, WEBDAV_USER
from muninn.importer.api import (
    FileUnavailable,
    TooLarge,
    Transport,
    ZoteroError,
    urllib_transport,
)
from muninn.runner import NeedsPerson, RetryableFailure

_TOO_LARGE = "the PDF is larger than import.max_pdf_size_mib"


class WebDav:
    def __init__(
        self,
        url: str,
        user: str | None,
        password: str | None,
        transport: Transport = urllib_transport,
    ) -> None:
        self._url = url.rstrip("/")
        self._user = user
        self._password = password
        self._transport = transport

    def download(self, key: str, limit: int) -> bytes:
        """The PDF of an attachment; neither it nor its archive may exceed `limit` bytes."""
        if not (self._user and self._password):
            raise NeedsPerson(f"{WEBDAV_USER} and {WEBDAV_PASSWORD} are not both set")
        token = base64.b64encode(f"{self._user}:{self._password}".encode()).decode("ascii")
        url = f"{self._url}/zotero/{quote(key, safe='')}.zip"
        try:
            response = self._transport("GET", url, {"Authorization": f"Basic {token}"}, None, limit)
        except TooLarge:
            raise FileUnavailable(_TOO_LARGE) from None
        status = response.status
        if status == 404:
            raise FileUnavailable("the WebDAV server has no file for this PDF")
        if status in (401, 403):
            raise NeedsPerson(f"the WebDAV server rejected the credentials ({status})")
        if 300 <= status < 400:
            raise NeedsPerson("the WebDAV server redirects; set import.webdav_url to its target")
        if status == 429 or status >= 500:
            raise RetryableFailure(f"the WebDAV server answered {status}")
        if status != 200:
            raise ZoteroError(f"the WebDAV server answered {status}")
        return _unzip(response.body, limit)


def _unzip(content: bytes, limit: int) -> bytes:
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            files = [info for info in archive.infolist() if not info.is_dir()]
            if len(files) > 1:
                files = [info for info in files if info.filename.lower().endswith(".pdf")]
            if len(files) != 1:
                raise FileUnavailable("the archive on the WebDAV server holds no single PDF")
            # The declared size can lie, so the read is bounded too.
            if files[0].file_size > limit:
                raise FileUnavailable(_TOO_LARGE)
            with archive.open(files[0]) as file:
                pdf = file.read(limit + 1)
    except zipfile.BadZipFile, zlib.error, EOFError, OSError, RuntimeError, ValueError:
        # RuntimeError: encrypted, or an unknown compression method.
        raise FileUnavailable("the archive on the WebDAV server is damaged") from None
    if len(pdf) > limit:
        raise FileUnavailable(_TOO_LARGE)
    return pdf
