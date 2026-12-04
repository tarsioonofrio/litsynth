"""Local HTTP/CONNECT forwarder that injects Proxy-Authorization for an institutional proxy.

Avoids browser extensions (which Cloudflare distrusts) and credentials in flags. Listens only on 127.0.0.1.
"""
import asyncio
import base64
import os
import threading


def configured() -> bool:
    """Is an institutional proxy set up (host and credentials)?"""
    return all(os.environ.get(v) for v in ("PROXY_HOST", "PROXY_USER", "PROXY_PASS"))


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
                resp = await ur.readuntil(b"\r\n\r\n")  # passes on the proxy's response (200 or error)
                if resp.split(b" ", 2)[1:2] == [b"403"]:
                    # the institutional proxy only lets publishers through; for the rest (arXiv, ACL, AAAI...) connect directly
                    uw.close()
                    host, port = first.split()[1].decode().rsplit(":", 1)
                    try:
                        ur, uw = await asyncio.open_connection(host.strip("[]"), int(port))
                        resp = b"HTTP/1.1 200 Connection established\r\n\r\n"
                    except OSError:
                        pass  # no direct connection: return the original 403
                cw.write(resp)
                await cw.drain()
            await asyncio.gather(self._pipe(cr, uw), self._pipe(ur, cw))
        except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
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
