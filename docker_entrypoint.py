"""Serve the application in one process and preserve the lab's local API URLs."""
import os
import selectors
import socket
import socketserver
from contextlib import ExitStack
from threading import Thread

from waitress import serve

from app import app


class LocalAPIProxy(socketserver.BaseRequestHandler):
    """Forward TCP without terminating TLS or changing the HTTP Host header."""
    def handle(self):
        with socket.create_connection(self.server.endpoint, timeout=10) as upstream, selectors.DefaultSelector() as selector:
            upstream.settimeout(90)
            self.request.settimeout(90)
            selector.register(self.request, selectors.EVENT_READ, upstream)
            selector.register(upstream, selectors.EVENT_READ, self.request)
            while True:
                for event, _ in selector.select():
                    data = event.fileobj.recv(65536)
                    if not data:
                        return
                    event.data.sendall(data)


def main():
    with ExitStack() as stack:
        if os.environ.get("IPAM_DOCKER_LAB") == "1":
            for port, endpoint in ((8010, ("netbox", 8080)), (8011, ("phpipam", 80)),
                                   (8443, ("phpipam-https", 443))):
                server = stack.enter_context(socketserver.ThreadingTCPServer(("127.0.0.1", port), LocalAPIProxy))
                server.endpoint = endpoint
                server.daemon_threads = True
                Thread(target=server.serve_forever, daemon=True).start()
                stack.callback(server.shutdown)
        app.config["SESSION_COOKIE_NAME"] = "ipam_docker_session"
        serve(app, host="0.0.0.0", port=5000, threads=8)


if __name__ == "__main__":
    main()
