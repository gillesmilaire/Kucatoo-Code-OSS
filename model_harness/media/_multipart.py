"""Minimal ordered ``multipart/form-data`` encoding for provider tool APIs."""

from __future__ import annotations

import mimetypes
import uuid


def encode_multipart(
    fields: list[tuple[str, str]],
    *,
    file_field: str,
    filename: str,
    content: bytes,
    content_type: str | None = None,
) -> tuple[bytes, str]:
    """Return ``(body, Content-Type)`` with text fields before the file."""
    boundary = "----kucatoo" + uuid.uuid4().hex
    encoded_boundary = boundary.encode("ascii")
    chunks: list[bytes] = []
    for name, value in fields:
        chunks.extend((
            b"--" + encoded_boundary + b"\r\n",
            f'Content-Disposition: form-data; name="{_quote(name)}"\r\n\r\n'
            .encode("utf-8"),
            str(value).encode("utf-8") + b"\r\n",
        ))
    part_type = (
        content_type
        or mimetypes.guess_type(filename)[0]
        or "application/octet-stream"
    )
    chunks.extend((
        b"--" + encoded_boundary + b"\r\n",
        (
            'Content-Disposition: form-data; name="%s"; filename="%s"\r\n'
            % (_quote(file_field), _quote(filename))
        ).encode("utf-8"),
        f"Content-Type: {part_type}\r\n\r\n".encode("utf-8"),
        content,
        b"\r\n--" + encoded_boundary + b"--\r\n",
    ))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _quote(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"')


__all__ = ["encode_multipart"]
