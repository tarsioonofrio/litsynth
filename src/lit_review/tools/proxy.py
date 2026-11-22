"""Encaminhador HTTP/CONNECT local que injeta Proxy-Authorization para um proxy institucional.

Evita extensões no navegador (que o Cloudflare estranha) e credenciais em flags. Escuta só em 127.0.0.1.
"""
import asyncio
import base64
import threading


class AuthProxy:
    def __init__(self, upstream: str, user: str, password: str):
        host, port = upstream.rsplit(":", 1)
        self.up = (host, int(port))
        tok = base64.b64encode(f"{user}:{password}".encode()).decode()
        self.auth = f"Proxy-Authorization: Basic {tok}\r\n".encode()
        self.port = 0
        self._ready = threading.Event()

    async def _pipe(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        try:
            while data := await r.read(65536):
                w.write(data)
                await w.drain()
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            w.close()

    async def _handle(self, cr: asyncio.StreamReader, cw: asyncio.StreamWriter) -> None:
        try:
            head = await cr.readuntil(b"\r\n\r\n")
            ur, uw = await asyncio.open_connection(*self.up)
            first, rest = head.split(b"\r\n", 1)
            uw.write(first + b"\r\n" + self.auth + rest)
            await uw.drain()
            if first.upper().startswith(b"CONNECT"):
                resp = await ur.readuntil(b"\r\n\r\n")  # repassa a resposta do proxy (200 ou erro)
                cw.write(resp)
                await cw.drain()
            await asyncio.gather(self._pipe(cr, uw), self._pipe(ur, cw))
        except (ConnectionError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        finally:
            cw.close()

    async def _main(self) -> None:
        srv = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = srv.sockets[0].getsockname()[1]
        self._ready.set()
        async with srv:
            await srv.serve_forever()

    def start(self) -> int:
        threading.Thread(target=lambda: asyncio.run(self._main()), daemon=True).start()
        self._ready.wait(10)
        return self.port
