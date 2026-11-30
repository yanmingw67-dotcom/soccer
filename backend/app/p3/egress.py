"""TLS CONNECT relay for a single approved HTTPS Provider host on an internal network."""

import ipaddress
import os
import selectors
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from backend.app.p3.sources import approved_endpoint


class ProviderRelay(BaseHTTPRequestHandler):
    timeout = 35

    def log_message(self, *_: object) -> None:
        return

    def do_CONNECT(self) -> None:
        host = os.getenv("FRA_P3_MODEL_HOST", "")
        if (
            not approved_endpoint(f"https://{host}/", host)
            or self.path != f"{host}:443"
        ):
            self.send_error(403)
            return
        try:
            addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
            if not addresses or any(
                not ipaddress.ip_address(record[4][0]).is_global for record in addresses
            ):
                self.send_error(403)
                return
            family, socktype, proto, _, address = addresses[0]
            with socket.socket(family, socktype, proto) as upstream:
                upstream.settimeout(self.timeout)
                upstream.connect(address)
                self.send_response(200)
                self.end_headers()
                self.wfile.flush()
                with selectors.DefaultSelector() as ready:
                    ready.register(
                        self.connection, selectors.EVENT_READ, (self.connection, upstream),
                    )
                    ready.register(upstream, selectors.EVENT_READ, (upstream, self.connection))
                    while signals := ready.select(self.timeout):
                        for event, _ in signals:
                            src, dest = event.data
                            data = src.recv(16384)
                            if not data:
                                return
                            dest.sendall(data)
        except OSError:
            self.close_connection = True


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8890), ProviderRelay).serve_forever()
