"""Loopback integration fixture for the Java gateway. Never reads or writes project data."""
import json
import os
from pathlib import Path
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import unquote


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        headers = self.headers
        if (headers.get("X-Research-Token") != os.environ["RESEARCH_GATEWAY_TOKEN"]
                or str(os.getppid()) != os.environ["RESEARCH_PARENT_PID"]
                or headers.get("Cookie") or headers.get("Authorization")):
            self.send_error(403)
            return
        payload = self.rfile.read(int(headers.get("Content-Length", 0)))
        if self.path == "/api/v1/ingestion/upload":
            self.send_response(200)
            self.send_header("Content-Type", headers["Content-Type"])
            self.send_header("Content-Disposition", 'attachment; filename="test.bin"')
            self.send_header("Set-Cookie", "untrusted=bad")
            self.send_header("X-Research-Token", "must-not-forward")
        elif self.path == "/api/v1/redirect":
            self.send_response(302)
            self.send_header("Location", "/api/v1/bootstrap")
        else:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            payload = json.dumps({
                "role": headers.get("X-Research-Role"),
                "actor": headers.get("X-Research-User"),
                "name": unquote(headers.get("X-Research-Name", "")),
                "delegate": headers.get("X-Project-User", ""),
                "projectName": unquote(headers.get("X-Project-Name", "")),
                "tenant": headers.get("X-LingShu-Tenant"),
                "published": headers.get("X-Pilot-Published", ""),
                "path": self.path,
                "body": json.loads(payload) if payload else None,
            }).encode("utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_POST = do_GET


if __name__ == "__main__":
    bound = os.environ["RESEARCH_PILOT_BINDING"]
    assert len(bound) == 64
    research = Path(os.environ["PILOT_DATA_DIR"], "research")
    research.mkdir()
    (research / "research.sqlite3").write_bytes(b"fixture")
    with HTTPServer(("127.0.0.1", int(os.environ["RESEARCH_PORT"])), Handler) as server:
        print(f"RESEARCH_READY {server.server_port}", flush=True)
        server.serve_forever()
