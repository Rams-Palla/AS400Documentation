"""Serve a single generated documentation bundle on loopback."""
import io
import mimetypes
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit
from zipfile import ZipFile


@contextmanager
def documentation_server(data, port):
    with ZipFile(io.BytesIO(data)) as archive:
        assets = {name: archive.read(name) for name in archive.namelist() if not name.endswith("/")}

    class DocumentationHandler(BaseHTTPRequestHandler):
        def send_asset(self, send_body):
            parsed = urlsplit(self.path)
            name = unquote(parsed.path).removeprefix("/") or "index.html"
            if name not in assets:
                self.send_error(404, "Documentation asset unavailable")
                return
            body = assets[name]
            mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; "
                             "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
                             "object-src 'none'; base-uri 'none'; frame-ancestors 'self'; form-action 'none'")
            self.end_headers()
            if send_body:
                self.wfile.write(body)

        def do_GET(self):
            self.send_asset(True)

        def do_HEAD(self):
            self.send_asset(False)

    with ThreadingHTTPServer(("127.0.0.1", port), DocumentationHandler) as server:
        yield server


def serve_bundle(data, port):
    with documentation_server(data, port) as server:
        print(f"Documentation available at http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass

