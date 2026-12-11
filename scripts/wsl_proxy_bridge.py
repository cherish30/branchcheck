"""Forward WSL traffic from the Windows vEthernet address to a loopback HTTP proxy."""

import argparse
import selectors
import socket
import socketserver


class Forward(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            upstream = socket.create_connection(self.server.upstream, timeout=10)
        except OSError:
            return
        with upstream, selectors.DefaultSelector() as selector:
            self.request.setblocking(False)
            upstream.setblocking(False)
            selector.register(self.request, selectors.EVENT_READ, upstream)
            selector.register(upstream, selectors.EVENT_READ, self.request)
            while selector.get_map():
                for key, _ in selector.select(timeout=60):
                    try:
                        data = key.fileobj.recv(65536)
                        if not data:
                            return
                        key.data.sendall(data)
                    except OSError:
                        return


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--listen", required=True, help="Windows WSL vEthernet IPv4 address")
    parser.add_argument("--port", type=int, default=7898)
    parser.add_argument("--upstream-port", type=int, default=7897)
    args = parser.parse_args()
    with Server((args.listen, args.port), Forward) as server:
        server.upstream = ("127.0.0.1", args.upstream_port)
        server.serve_forever()


if __name__ == "__main__":
    main()
