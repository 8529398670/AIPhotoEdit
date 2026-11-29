"""The one way a provider adapter talks to the outside: HTTPS only, to a public
address checked after DNS (the webhooks' guarded dialler), with a time limit
on the whole call and a cap on how much is read back.

http.client rather than a new dependency, for the reasons app/core/webhooks.py
gives: no redirects followed, no proxy settings read.

The adapters only ever dial their own vendor's fixed host, plus the image URLs
a vendor hands back (Replicate, fal). Those are the reason for the guard: a
URL in a reply is someone else's text.
"""
from __future__ import annotations

import http.client
import json
import socket
import ssl
import threading
import uuid
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from app.core.webhooks import _guarded_dialler

# A generated image is a few MB; a reply bigger than this is not one.
MAX_REPLY_BYTES = 64 * 1024 * 1024
DEFAULT_TIMEOUT = 180.0
USER_AGENT = "AIPhotoEdit"


class HttpError(Exception):
    """The call itself failed: no answer, too slow, or too big."""


@dataclass
class Reply:
    status: int
    headers: dict[str, str]
    body: bytes

    def json(self) -> Any:
        try:
            return json.loads(self.body or b"null")
        except ValueError:
            return None


def request(method: str, url: str, headers: dict[str, str] | None = None, body: bytes | None = None, timeout: float = DEFAULT_TIMEOUT) -> Reply:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise HttpError("only https addresses are called")
    target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    connection = http.client.HTTPSConnection(parts.hostname, parts.port, timeout=timeout, context=ssl.create_default_context())
    connection._create_connection = _guarded_dialler(False)  # type: ignore[attr-defined]

    def hang_up() -> None:
        if connection.sock is not None:
            try:
                connection.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    deadline = threading.Timer(timeout, hang_up)
    deadline.daemon = True
    deadline.start()
    sent = {"User-Agent": USER_AGENT, **(headers or {})}
    try:
        try:
            connection.request(method, target, body=body, headers=sent)
        except (BrokenPipeError, ConnectionResetError):
            # A service that refuses the request (a wrong key, an account that
            # can't pay) often answers and hangs up before reading a big body.
            # Its answer is still there to read, and says more than "broken pipe".
            pass
        response = connection.getresponse()
        data = response.read(MAX_REPLY_BYTES + 1)
        if len(data) > MAX_REPLY_BYTES:
            raise HttpError("the reply was too big")
        return Reply(response.status, {key.lower(): value for key, value in response.getheaders()}, data)
    except (OSError, http.client.HTTPException) as error:
        raise HttpError(str(error) or type(error).__name__) from error
    finally:
        deadline.cancel()
        connection.close()


def post_json(url: str, payload: Any, headers: dict[str, str] | None = None, timeout: float = DEFAULT_TIMEOUT) -> Reply:
    return request("POST", url, {"Content-Type": "application/json", **(headers or {})}, json.dumps(payload).encode("utf-8"), timeout)


def multipart(fields: list[tuple[str, str]], files: list[tuple[str, str, str, bytes]]) -> tuple[bytes, str]:
    """A multipart/form-data body: fields as (name, value), files as
    (field name, file name, type, bytes). Returns the body and its type."""
    boundary = "----aiphotoedit" + uuid.uuid4().hex
    parts: list[bytes] = []
    for name, value in fields:
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode("utf-8"))
    for name, filename, kind, data in files:
        head = f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{filename}"\r\nContent-Type: {kind}\r\n\r\n'
        parts.append(head.encode("utf-8") + data + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"
