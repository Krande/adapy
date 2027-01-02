"""Bounded request-body readers and ZIP-bomb guards shared by REST upload routes.

Every route that buffers a raw upload body must bound what it reads from the wire rather than
trusting ``Content-Length`` alone (which is absent on chunked transfer encoding and can lie).
"""

from __future__ import annotations

import lzma
import zipfile
import zlib
from collections.abc import AsyncIterator

from fastapi import HTTPException, Request

#: Chunk size used when streaming ZIP entries for validation or upload (64 KiB).
ZIP_STREAM_CHUNK_BYTES: int = 64 * 1024

#: Decompression / framing errors raised by corrupt ZIP members across deflate, bzip2, and LZMA.
CORRUPT_ZIP_ERRORS = (zipfile.BadZipFile, zlib.error, lzma.LZMAError, OSError, EOFError, RuntimeError)

_GZIP_MAGIC = b"\x1f\x8b"


def check_content_length(
    request: Request,
    max_bytes: int,
    *,
    detail: str | None = None,
    status_code: int = 413,
) -> None:
    """Fast-reject when ``Content-Length`` is present and exceeds ``max_bytes``."""
    cl = request.headers.get("content-length")
    if cl is None:
        return
    try:
        announced = int(cl.strip())
    except ValueError:
        return
    if announced > max_bytes:
        raise HTTPException(
            status_code=status_code,
            detail=detail or f"request body exceeds {max_bytes} bytes",
        )


async def iter_body_limited(
    request: Request,
    max_bytes: int,
    *,
    detail: str | None = None,
    status_code: int = 413,
) -> AsyncIterator[bytes]:
    """Yield chunks of ``request`` while enforcing ``max_bytes`` on both ``Content-Length`` and
    actual streamed bytes, stopping immediately once the limit is exceeded."""
    check_content_length(request, max_bytes, detail=detail, status_code=status_code)
    seen = 0
    stream = request.stream()
    try:
        async for chunk in stream:
            if not chunk:
                continue
            seen += len(chunk)
            if seen > max_bytes:
                raise HTTPException(
                    status_code=status_code,
                    detail=detail or f"request body exceeds {max_bytes} bytes",
                )
            yield chunk
    finally:
        aclose = getattr(stream, "aclose", None)
        if aclose is not None:
            await aclose()


async def read_body_limited(
    request: Request,
    max_bytes: int,
    *,
    detail: str | None = None,
    status_code: int = 413,
) -> bytes:
    """Read ``request`` into bytes while enforcing ``max_bytes`` up front and while streaming.

    Rejects immediately when ``Content-Length`` exceeds ``max_bytes``, and otherwise counts
    received bytes chunk by chunk, stopping as soon as the running total passes ``max_bytes``.
    """
    chunks: list[bytes] = []
    it = iter_body_limited(request, max_bytes, detail=detail, status_code=status_code)
    try:
        async for chunk in it:
            chunks.append(chunk)
    finally:
        await it.aclose()
    return b"".join(chunks)


async def read_storage_stream_limited(
    stream_result,
    max_bytes: int,
    *,
    detail: str | None = None,
) -> bytes:
    """Read a ``Storage.open_stream`` result into bytes with a hard ``max_bytes`` cap.

    Enforces ``max_bytes`` on both the raw stored bytes and — when the stream is gzip-compressed
    (by ``content_encoding == "gzip"`` or ``\\x1f\\x8b`` magic) — incrementally on the decompressed
    output using ``zlib.decompressobj`` with ``max_length``, stopping immediately before a gzip
    bomb can expand in memory. Corrupt or truncated gzip raises 400.
    """
    too_large = detail or f"upload exceeds {max_bytes} bytes"
    stream = stream_result.stream
    raw_seen = 0
    out_seen = 0
    out: list[bytes] = []
    is_gzip: bool | None = True if stream_result.content_encoding == "gzip" else None
    probe = bytearray()
    decomp: zlib._Decompress | None = None

    def _feed_gzip(data: bytes) -> None:
        nonlocal decomp, out_seen
        if decomp is None:
            decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
        buf = data
        while buf:
            remaining = max_bytes - out_seen
            try:
                piece = decomp.decompress(buf, remaining + 1)
            except (zlib.error, EOFError, OSError) as exc:
                raise HTTPException(status_code=400, detail=f"corrupt gzip upload: {exc}") from None
            if piece:
                out_seen += len(piece)
                if out_seen > max_bytes:
                    raise HTTPException(status_code=413, detail=too_large)
                out.append(piece)
            if decomp.eof:
                buf = decomp.unused_data
                if buf:
                    decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
            else:
                buf = decomp.unconsumed_tail

    try:
        async for chunk in stream:
            if not chunk:
                continue
            raw_seen += len(chunk)
            if raw_seen > max_bytes:
                raise HTTPException(status_code=413, detail=too_large)
            if is_gzip is None:
                probe.extend(chunk)
                if len(probe) < 2:
                    continue
                is_gzip = bytes(probe[:2]) == _GZIP_MAGIC
                chunk = bytes(probe)
                probe.clear()
            if is_gzip:
                _feed_gzip(chunk)
            else:
                out_seen += len(chunk)
                if out_seen > max_bytes:
                    raise HTTPException(status_code=413, detail=too_large)
                out.append(chunk)

        if probe:
            out_seen += len(probe)
            if out_seen > max_bytes:
                raise HTTPException(status_code=413, detail=too_large)
            out.append(bytes(probe))

        if is_gzip:
            if decomp is None:
                raise HTTPException(status_code=400, detail="corrupt gzip upload: empty gzip stream")
            try:
                tail = decomp.flush()
            except (zlib.error, EOFError, OSError) as exc:
                raise HTTPException(status_code=400, detail=f"corrupt gzip upload: {exc}") from None
            if tail:
                out_seen += len(tail)
                if out_seen > max_bytes:
                    raise HTTPException(status_code=413, detail=too_large)
                out.append(tail)
            if not decomp.eof:
                raise HTTPException(status_code=400, detail="corrupt gzip upload: truncated gzip stream")
    finally:
        aclose = getattr(stream, "aclose", None)
        if aclose is not None:
            await aclose()

    return b"".join(out)


def validate_zip_limits(
    zf: zipfile.ZipFile,
    *,
    max_files: int,
    max_member_bytes: int,
    max_total_bytes: int,
    chunk_size: int = ZIP_STREAM_CHUNK_BYTES,
) -> dict[str, int]:
    """Verify ZIP member count, per-member size, and total uncompressed size before any writes.

    Inspects every entry in ``zf.infolist()`` (including trailing-slash directory entries so they
    cannot carry hidden payloads or flood the central directory). Checks declared header sizes
    first for a fast reject, then streams each entry through ``zf.open`` in bounded chunks
    (discarding bytes) so a crafted header claiming a small ``file_size`` cannot sneak an
    oversized payload past the limit. Rejects directory-named entries that contain any data.
    Returns ``{filename: actual_size}`` for all entries.
    """
    infos = zf.infolist()
    if len(infos) > max_files:
        raise HTTPException(
            status_code=413,
            detail=f"zip contains {len(infos)} entries; limit is {max_files}",
        )

    declared_total = 0
    for info in infos:
        if info.flag_bits & 0x1:
            raise HTTPException(status_code=400, detail=f"encrypted zip entry not allowed: {info.filename!r}")
        if info.file_size > max_member_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"zip entry {info.filename!r} exceeds {max_member_bytes} bytes",
            )
        declared_total += info.file_size
        if declared_total > max_total_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"zip uncompressed total exceeds {max_total_bytes} bytes",
            )

    actual_sizes: dict[str, int] = {}
    actual_total = 0
    for info in infos:
        is_dir = info.is_dir() or info.filename.endswith("/")
        member_bytes = 0
        try:
            with zf.open(info, "r") as fh:
                while True:
                    chunk = fh.read(chunk_size)
                    if not chunk:
                        break
                    member_bytes += len(chunk)
                    if member_bytes > max_member_bytes:
                        raise HTTPException(
                            status_code=413,
                            detail=f"zip entry {info.filename!r} exceeds {max_member_bytes} bytes",
                        )
                    actual_total += len(chunk)
                    if actual_total > max_total_bytes:
                        raise HTTPException(
                            status_code=413,
                            detail=f"zip uncompressed total exceeds {max_total_bytes} bytes",
                        )
        except HTTPException:
            raise
        except CORRUPT_ZIP_ERRORS as exc:
            raise HTTPException(status_code=400, detail=f"corrupt zip entry {info.filename!r}: {exc}") from None
        if is_dir and member_bytes > 0:
            raise HTTPException(
                status_code=400,
                detail=f"directory zip entry must not contain data: {info.filename!r}",
            )
        actual_sizes[info.filename] = member_bytes
    return actual_sizes


async def iter_zip_member(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    max_bytes: int,
    chunk_size: int = ZIP_STREAM_CHUNK_BYTES,
) -> AsyncIterator[bytes]:
    """Stream one ZIP member in bounded chunks while re-enforcing ``max_bytes``."""
    seen = 0
    try:
        with zf.open(info, "r") as fh:
            while True:
                chunk = fh.read(chunk_size)
                if not chunk:
                    break
                seen += len(chunk)
                if seen > max_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"zip entry {info.filename!r} exceeds {max_bytes} bytes",
                    )
                yield chunk
    except HTTPException:
        raise
    except CORRUPT_ZIP_ERRORS as exc:
        raise HTTPException(status_code=400, detail=f"corrupt zip entry {info.filename!r}: {exc}") from None


def read_zip_member_limited(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    max_bytes: int,
    chunk_size: int = ZIP_STREAM_CHUNK_BYTES,
) -> bytes:
    """Read one small ZIP member into bytes in bounded chunks while enforcing ``max_bytes``."""
    chunks: list[bytes] = []
    seen = 0
    try:
        with zf.open(info, "r") as fh:
            while True:
                chunk = fh.read(chunk_size)
                if not chunk:
                    break
                seen += len(chunk)
                if seen > max_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"zip entry {info.filename!r} exceeds {max_bytes} bytes",
                    )
                chunks.append(chunk)
    except HTTPException:
        raise
    except CORRUPT_ZIP_ERRORS as exc:
        raise HTTPException(status_code=400, detail=f"corrupt zip entry {info.filename!r}: {exc}") from None
    return b"".join(chunks)
