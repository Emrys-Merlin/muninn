"""PDFs from WebDAV, against a fake server on localhost."""

import base64
import io
import threading
import zipfile
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from muninn.commands import importing
from muninn.config import ConfigError, load_config
from muninn.importer.api import FileUnavailable, HttpZotero, ZoteroError
from muninn.importer.webdav import WebDav
from muninn.runner import NeedsPerson, RetryableFailure

PDF = b"%PDF-1.7 invented"
AUTH = "Basic " + base64.b64encode(b"reader:s3cret").decode()


def zipped(files: dict[str, bytes], compression: int = zipfile.ZIP_DEFLATED) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return out.getvalue()


class Server:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.status: int | None = None
        self.seen: list[str] = []
        self.url = ""


@pytest.fixture
def server(monkeypatch) -> Iterator[Server]:
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    fake = Server()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            fake.seen.append(self.path)
            content = fake.files.get(self.path)
            status = fake.status or (200 if content is not None else 404)
            if self.headers.get("Authorization") != AUTH:
                status = 401
            body = content if status == 200 and content is not None else b""
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True).start()
    fake.url = f"http://127.0.0.1:{httpd.server_address[1]}/dav/"
    yield fake
    httpd.shutdown()
    httpd.server_close()


def source(server: Server, password: str | None = "s3cret") -> WebDav:
    return WebDav(server.url, "reader", password)


PATH = "/dav/zotero/PDFMAIN1.zip"


@pytest.mark.parametrize(
    "files",
    [{"paper.pdf": PDF}, {"cGFwZXI=%ZB64": PDF}, {"../../etc/paper.pdf": PDF, "a.txt": b"x"}],
)
def test_found(server, tmp_path, monkeypatch, files) -> None:
    monkeypatch.chdir(tmp_path)
    server.files[PATH] = zipped(files)
    assert source(server).download("PDFMAIN1", 1000) == PDF
    assert server.seen == [PATH]
    assert list(tmp_path.iterdir()) == []


def test_missing(server) -> None:
    with pytest.raises(FileUnavailable, match="no file"):
        source(server).download("PDFMAIN1", 1000)


def _corrupted() -> bytes:
    archive = bytearray(zipped({"paper.pdf": PDF}, zipfile.ZIP_STORED))
    archive[archive.index(b"invented")] ^= 0xFF  # the checksum no longer matches
    return bytes(archive)


@pytest.mark.parametrize(
    "content",
    [b"not a zip", zipped({"paper.pdf": PDF})[:20], _corrupted(), zipped({})],
    ids=["no-zip", "cut", "checksum", "empty"],
)
def test_damaged_zip(server, content) -> None:
    server.files[PATH] = content
    with pytest.raises(FileUnavailable, match=r"damaged|no single PDF"):
        source(server).download("PDFMAIN1", 1000)


def test_size_limits(server) -> None:
    server.files[PATH] = zipped({"paper.pdf": b"0" * 100_000})  # small zip, large content
    assert len(server.files[PATH]) < 1000
    with pytest.raises(FileUnavailable, match="max_pdf_size_mib"):
        source(server).download("PDFMAIN1", 1000)
    server.files[PATH] = zipped({"paper.pdf": PDF * 100}, zipfile.ZIP_STORED)
    with pytest.raises(FileUnavailable, match="max_pdf_size_mib"):
        source(server).download("PDFMAIN1", 1000)


def test_lying_size_is_not_believed(server) -> None:
    archive = bytearray(zipped({"paper.pdf": b"0" * 100_000}))
    real, lie = (100_000).to_bytes(4, "little"), (10).to_bytes(4, "little")
    server.files[PATH] = bytes(archive).replace(real, lie)
    with pytest.raises(FileUnavailable):
        source(server).download("PDFMAIN1", 1000)


@pytest.mark.parametrize(
    ("status", "error"),
    [(503, RetryableFailure), (302, NeedsPerson), (403, NeedsPerson), (400, ZoteroError)],
)
def test_server_errors(server, status, error) -> None:
    server.status = status
    with pytest.raises(error):
        source(server).download("PDFMAIN1", 1000)


@pytest.mark.parametrize("password", ["wrong", None])
def test_credentials(server, password) -> None:
    with pytest.raises(NeedsPerson) as raised:
        source(server, password).download("PDFMAIN1", 1000)
    assert "wrong" not in str(raised.value)


def test_unreachable(monkeypatch) -> None:
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    with pytest.raises(RetryableFailure, match=r"cannot reach 127\.0\.0\.1"):
        WebDav("http://127.0.0.1:1", "a", "b").download("PDFMAIN1", 10)


def test_personal_library_reads_webdav_and_groups_do_not(server, tmp_path, clock) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        f'[import]\nwebdav_url = "{server.url}"\nwebdav_allow_http = true\n', encoding="utf-8"
    )
    config = load_config(
        {
            "MUNINN_CONFIG": str(path),
            "MUNINN_WEBDAV_USER": "reader",
            "MUNINN_WEBDAV_PASSWORD": "s3cret",
        }
    )
    server.files[PATH] = zipped({"paper.pdf": PDF})
    zotero = importing.client(config, clock)
    assert zotero.download("PDFMAIN1", 1000) == PDF
    assert "s3cret" not in config.redactor()("password s3cret")
    # A group goes to the Zotero API, which this client has no key for.
    assert isinstance(zotero, HttpZotero)
    with pytest.raises(NeedsPerson, match="MUNINN_ZOTERO_API_KEY"):
        zotero.for_library("group:7").download("PDFMAIN1", 1000)


@pytest.mark.parametrize(
    "url",
    ["http://dav.example.com", "ftp://example.com", "https://a:b@example.com", "https://", "x"],
)
def test_bad_address(tmp_path, url) -> None:
    path = tmp_path / "config.toml"
    path.write_text(f'[import]\nwebdav_url = "{url}"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="webdav_url"):
        load_config({"MUNINN_CONFIG": str(path)})


def test_credentials_are_needed_only_with_webdav(tmp_path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('[import]\nwebdav_url = "https://dav.example.com"\n', encoding="utf-8")
    env = {"MUNINN_CONFIG": str(path), "MUNINN_ZOTERO_API_KEY": "k"}
    assert load_config(env).missing("import") == [
        "MUNINN_WEBDAV_USER is not set",
        "MUNINN_WEBDAV_PASSWORD is not set",
    ]
    path.write_text("", encoding="utf-8")
    assert load_config(env).missing("import") == []
