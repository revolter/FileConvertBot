# -*- coding: utf-8 -*-

import asyncio
import contextlib
import io
import re
import secrets
import typing


@contextlib.contextmanager
def close_on_exit(server: asyncio.Server, file_url: str) -> typing.Iterator[str]:
    try:
        yield file_url
    finally:
        server.close()


async def serve_file(file_bytes: io.BytesIO) -> contextlib.AbstractContextManager[str]:
    """
    Serve a file from memory, only on this machine, for as long as the returned context is open.

    This lets ffmpeg jump around in the file, which it can't do when reading from a pipe, without saving it on the disk.
    """

    file_path = f'/{secrets.token_urlsafe()}'

    async def handle_request(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request = (await reader.readuntil(b'\r\n\r\n')).decode()

            if not request.startswith(f'GET {file_path} '):
                writer.write(b'HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')

                return

            content = file_bytes.getvalue()
            size = len(content)

            range_match = re.search(r'^Range: bytes=(?P<start>\d+)-(?P<end>\d*)', request, re.IGNORECASE | re.MULTILINE)

            if range_match is None:
                start = 0
                end = size
            else:
                start = int(range_match['start'])
                end = min(int(range_match['end']) + 1, size) if range_match['end'] else size

            if start >= size:
                writer.write(f'HTTP/1.1 416 Range Not Satisfiable\r\nContent-Range: bytes */{size}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n'.encode())

                return

            writer.write((
                'HTTP/1.1 206 Partial Content\r\n'
                'Accept-Ranges: bytes\r\n'
                f'Content-Range: bytes {start}-{end - 1}/{size}\r\n'
                f'Content-Length: {end - start}\r\n'
                'Connection: close\r\n'
                '\r\n'
            ).encode())
            writer.write(content[start:end])

            await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            # ffmpeg closes the connection as soon as it has read enough.
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle_request, '127.0.0.1', 0)
    port = server.sockets[0].getsockname()[1]

    return close_on_exit(server, f'http://127.0.0.1:{port}{file_path}')
