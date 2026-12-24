#!/usr/bin/env python3
"""Compat-audit proxy: a loopback TCP pass-through that lets Servo keep zzz's
session cookie.

Servo ignores a `Secure` cookie set over `http://localhost` (see the cookie
entry in docs/compat.md), and refuses a `__Host-` name without `Secure`, so
zzz's session cookie never sticks and nothing behind the login can be audited.
The proxy drops `Secure` from `Set-Cookie` and swaps the `__Host-` prefix for
one of its own, then restores the prefix in the browser's `Cookie` header, so
the daemon sees the name it set.

It exists for that one gap and nothing else: it is not a general proxy, it
weakens the cookie it rewrites, and it should never sit in front of a daemon
that holds anything real. Delete it once Servo accepts `Secure` cookies on
loopback.

Both directions are scanned per received chunk with no HTTP parsing: any line
that starts with `Set-Cookie:` from the server, or `Cookie:` from the browser,
is rewritten wherever it is, so a body or WebSocket frame containing such a line
would be altered too (not something zzz serves; JSON escapes newlines). A line
split across two reads can keep its old text, which is fine for the small
messages that carry the session.

Usage: strip_secure_proxy.py [--listen PORT] [--upstream PORT]
"""

import argparse
import asyncio
import re
from collections.abc import Callable

HOST = "127.0.0.1"
DEFAULT_LISTEN_PORT = 4481
DEFAULT_UPSTREAM_PORT = 4480

SET_COOKIE_LINE = re.compile(rb"^set-cookie:[^\r\n]*", re.IGNORECASE | re.MULTILINE)
COOKIE_LINE = re.compile(rb"^cookie:[^\r\n]*", re.IGNORECASE | re.MULTILINE)
HOST_PREFIX = b"__Host-"
RENAMED_PREFIX = b"zervo_audit_host-"
HOST_NAME = re.compile(rb"(?<=:)([ \t]*)" + HOST_PREFIX, re.IGNORECASE)
RENAMED_NAME = re.compile(rb"(?<=[:;])([ \t]*)" + RENAMED_PREFIX)
SECURE_ATTRIBUTE = re.compile(rb";[ \t]*secure(?=[ \t]*(?:;|$))", re.IGNORECASE)


def weaken_set_cookie(data: bytes) -> bytes:
    """Drops `Secure` and renames `__Host-` in each `Set-Cookie` line in `data`."""

    def weaken(match: re.Match[bytes]) -> bytes:
        line = HOST_NAME.sub(rb"\1" + RENAMED_PREFIX, match.group(0), count=1)
        return SECURE_ATTRIBUTE.sub(b"", line)

    return SET_COOKIE_LINE.sub(weaken, data)


def restore_cookie(data: bytes) -> bytes:
    """Restores the `__Host-` names in each `Cookie` line in `data`."""
    if RENAMED_PREFIX not in data:
        return data
    return COOKIE_LINE.sub(
        lambda m: RENAMED_NAME.sub(rb"\1" + HOST_PREFIX, m.group(0)), data
    )


async def pipe(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    rewrite: Callable[[bytes], bytes],
) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(rewrite(data))
            await writer.drain()
    except (ConnectionError, asyncio.CancelledError):
        pass
    finally:
        writer.close()


async def serve(listen_port: int, upstream_port: int) -> None:
    async def handle(
        client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter
    ) -> None:
        try:
            upstream_reader, upstream_writer = await asyncio.open_connection(
                HOST, upstream_port
            )
        except OSError:
            client_writer.close()
            return
        await asyncio.gather(
            pipe(client_reader, upstream_writer, restore_cookie),
            pipe(upstream_reader, client_writer, weaken_set_cookie),
        )

    server = await asyncio.start_server(handle, HOST, listen_port)
    print(
        f"strip_secure_proxy: http://{HOST}:{listen_port} -> http://{HOST}:{upstream_port}",
        flush=True,
    )
    async with server:
        await server.serve_forever()


def port(value: str) -> int:
    number = int(value)
    if not 1 <= number <= 65535:
        raise argparse.ArgumentTypeError(f"not a port in 1..=65535: {value}")
    return number


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Loopback pass-through that lets Servo keep zzz's session cookie "
        "(compat-audit workaround, see docs/compat.md)."
    )
    parser.add_argument(
        "--listen",
        type=port,
        default=DEFAULT_LISTEN_PORT,
        help=f"port to listen on (default {DEFAULT_LISTEN_PORT})",
    )
    parser.add_argument(
        "--upstream",
        type=port,
        default=DEFAULT_UPSTREAM_PORT,
        help=f"zzzd port to forward to (default {DEFAULT_UPSTREAM_PORT})",
    )
    args = parser.parse_args()
    try:
        asyncio.run(serve(args.listen, args.upstream))
    except KeyboardInterrupt:
        pass
    except OSError as error:
        raise SystemExit(f"strip_secure_proxy: {error}") from None


if __name__ == "__main__":
    main()
