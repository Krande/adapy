"""A small standard-library HTTP client for the CLI's remote commands.

``ada files``, ``ada build upload`` and ``ada viewer`` (remote transport) talk to a hosted viewer
and to presigned object-store URLs. They used httpx, which the conda ``ada-py`` package does not
depend on; this module covers the part of httpx's ``Client`` those commands use, on
``urllib.request`` only:

* :meth:`Client.request` (and ``get`` / ``post`` / ``put`` / ``delete``) returns a :class:`Response`
  for **every** status -- a 4xx/5xx is not raised, the caller checks ``status_code`` -- with
  ``json=`` / ``content=`` (bytes or a binary file object, streamed from disk) / ``params=`` /
  ``headers=`` / ``timeout=``.
* :meth:`Client.stream` returns a :class:`StreamResponse` whose ``iter_bytes`` reads the body in
  chunks, so a download goes to disk without being held in memory.

Kept the same as httpx's defaults so the commands behave as before: redirects are **not**
followed (a 3xx comes back as a response), ``gzip`` / ``deflate`` bodies are decoded, proxies come
from the environment (urllib's ``ProxyHandler``), and a request sends no ``Content-Type`` unless
the caller sets one (urllib would otherwise add ``application/x-www-form-urlencoded``, which a
presigned PUT would store on the object). TLS uses ``ssl.create_default_context()``: the system's
(or conda's) trust store. Transport failures (refused connection, DNS, timeout) propagate as
``OSError`` (``urllib.error.URLError``, ``TimeoutError``), as httpx's did as its own exceptions.
"""

from __future__ import annotations

import json as _json
import os
import ssl
import urllib.parse
import urllib.request
import zlib
from email.message import Message
from typing import Any, BinaryIO, Iterator, Mapping

#: httpx's default timeout, for a client created without one.
DEFAULT_TIMEOUT = 5.0
#: Read / send block size for streamed bodies.
CHUNK_SIZE = 1024 * 1024

_UNSET: Any = object()


class _AllStatuses(urllib.request.HTTPErrorProcessor):
    """Hand every response back as it is: no ``HTTPError`` for 4xx/5xx, no redirect following."""

    def http_response(self, request, response):
        return response

    https_response = http_response


def _drop_default_content_type(request: urllib.request.Request, had: bool) -> urllib.request.Request:
    if not had:
        request.unredirected_hdrs.pop("Content-type", None)
    return request


class _HTTPHandler(urllib.request.HTTPHandler):
    def http_request(self, request):
        had = request.has_header("Content-type")
        return _drop_default_content_type(super().http_request(request), had)


class _HTTPSHandler(urllib.request.HTTPSHandler):
    def https_request(self, request):
        had = request.has_header("Content-type")
        return _drop_default_content_type(super().https_request(request), had)


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(
        _HTTPHandler(),
        _HTTPSHandler(context=ssl.create_default_context()),
        _AllStatuses(),
    )


class _FileBody:
    """A binary file object read in :data:`CHUNK_SIZE` blocks (http.client asks for 8 KiB)."""

    def __init__(self, fh: BinaryIO) -> None:
        self._fh = fh

    def read(self, _size: int = -1) -> bytes:
        return self._fh.read(CHUNK_SIZE)


class _Deflate:
    """``Content-Encoding: deflate``: zlib-wrapped, or raw as some servers send it (as httpx does)."""

    def __init__(self) -> None:
        self._obj = zlib.decompressobj()
        self._first = True

    def decompress(self, data: bytes) -> bytes:
        if self._first and data:
            self._first = False
            try:
                return self._obj.decompress(data)
            except zlib.error:
                self._obj = zlib.decompressobj(-zlib.MAX_WBITS)
        return self._obj.decompress(data)

    def flush(self) -> bytes:
        return self._obj.flush()


def _decoder(headers: Message) -> Any:
    enc = (headers.get("Content-Encoding") or "").strip().lower()
    if enc in ("gzip", "x-gzip"):
        return zlib.decompressobj(16 + zlib.MAX_WBITS)
    if enc == "deflate":
        return _Deflate()
    return None


def _primitive(value: Any) -> str:
    # httpx's query encoding: booleans lowercase, None empty.
    if value is True:
        return "true"
    if value is False:
        return "false"
    if value is None:
        return ""
    return str(value)


def _with_params(url: str, params: Mapping[str, Any] | None) -> str:
    if not params:
        return url
    items: list[tuple[str, str]] = []
    for key, value in params.items():
        for v in value if isinstance(value, (list, tuple)) else [value]:
            items.append((key, _primitive(v)))
    parts = urllib.parse.urlsplit(url)
    query = "&".join(q for q in (parts.query, urllib.parse.urlencode(items)) if q)
    return urllib.parse.urlunsplit(parts._replace(query=query))


def _has(headers: Mapping[str, str], name: str) -> bool:
    return any(k.lower() == name.lower() for k in headers)


def error_text(body: str) -> str:
    """What an error answer says: the sentence in the API's ``{"detail": ...}``, else the body as it is."""
    try:
        detail = _json.loads(body)["detail"]
    except (ValueError, KeyError, TypeError):
        return body
    if isinstance(detail, dict):
        detail = detail.get("message")
    return detail if isinstance(detail, str) and detail else body


class Response:
    """A whole response: ``status_code``, ``headers``, ``content`` (decoded bytes), ``text``, ``json()``."""

    def __init__(self, status_code: int, headers: Message, content: bytes) -> None:
        self.status_code = status_code
        self.headers = headers
        self.content = content

    @property
    def text(self) -> str:
        charset = self.headers.get_content_charset() if self.headers is not None else None
        return self.content.decode(charset or "utf-8", errors="replace")

    def json(self) -> Any:
        """The body as JSON; ``ValueError`` (``json.JSONDecodeError``) when it is not."""
        return _json.loads(self.content)


class StreamResponse:
    """A response whose body is read on demand; use as a context manager."""

    def __init__(self, raw: Any) -> None:
        self._raw = raw
        self.status_code: int = raw.status
        self.headers: Message = raw.headers

    def iter_bytes(self, chunk_size: int = CHUNK_SIZE) -> Iterator[bytes]:
        dec = _decoder(self.headers)
        while True:
            block = self._raw.read(chunk_size)
            if not block:
                break
            out = dec.decompress(block) if dec is not None else block
            if out:
                yield out
        if dec is not None:
            tail = dec.flush()
            if tail:
                yield tail

    def read(self) -> bytes:
        return b"".join(self.iter_bytes())

    def close(self) -> None:
        self._raw.close()

    def __enter__(self) -> "StreamResponse":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class Client:
    """The subset of ``httpx.Client`` the CLI uses, on ``urllib.request``. One connection per request."""

    def __init__(self, timeout: float | None = DEFAULT_TIMEOUT) -> None:
        self.timeout = timeout
        self._opener = _opener()

    def __enter__(self) -> "Client":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        pass

    def _open(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None,
        params: Mapping[str, Any] | None,
        json: Any,
        content: bytes | str | BinaryIO | None,
        timeout: Any,
    ) -> Any:
        hdrs = {"Accept-Encoding": "gzip, deflate", **dict(headers or {})}
        data: Any = None
        if json is not None:
            data = _json.dumps(json, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
            if not _has(hdrs, "Content-Type"):
                hdrs["Content-Type"] = "application/json"
        elif isinstance(content, str):
            data = content.encode("utf-8")
        elif isinstance(content, (bytes, bytearray, memoryview)):
            data = bytes(content)
        elif content is not None:
            # A file object: streamed with an explicit Content-Length (never chunked -- a presigned
            # S3 PUT refuses chunked transfer encoding), so the file is never read whole.
            if not _has(hdrs, "Content-Length"):
                hdrs["Content-Length"] = str(os.fstat(content.fileno()).st_size - content.tell())
            data = _FileBody(content)
        if data is not None and not isinstance(data, _FileBody) and not _has(hdrs, "Content-Length"):
            hdrs["Content-Length"] = str(len(data))
        req = urllib.request.Request(_with_params(url, params), data=data, headers=hdrs, method=method.upper())
        t = self.timeout if timeout is _UNSET else timeout
        return self._opener.open(req, timeout=t) if t is not None else self._opener.open(req)

    def stream(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
        content: bytes | str | BinaryIO | None = None,
        timeout: Any = _UNSET,
    ) -> StreamResponse:
        raw = self._open(method, url, headers=headers, params=params, json=json, content=content, timeout=timeout)
        return StreamResponse(raw)

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
        content: bytes | str | BinaryIO | None = None,
        timeout: Any = _UNSET,
    ) -> Response:
        with self.stream(
            method, url, headers=headers, params=params, json=json, content=content, timeout=timeout
        ) as resp:
            body = resp.read()
        return Response(resp.status_code, resp.headers, body)

    def get(self, url: str, **kw: Any) -> Response:
        return self.request("GET", url, **kw)

    def post(self, url: str, **kw: Any) -> Response:
        return self.request("POST", url, **kw)

    def put(self, url: str, **kw: Any) -> Response:
        return self.request("PUT", url, **kw)

    def delete(self, url: str, **kw: Any) -> Response:
        return self.request("DELETE", url, **kw)
