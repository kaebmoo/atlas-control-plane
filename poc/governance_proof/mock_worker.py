#!/usr/bin/env python3
"""A token-protected worker fixture for the governance proof."""
from __future__ import annotations

import argparse
import hmac
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

VERSION = "0.0.0-mock"
MOCK_OUTPUT = "Synthetic worker response for the governance fixture."


class MockWorker(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int, role: str, token: str):
        super().__init__(("127.0.0.1", port), Handler)
        self.role = role
        self.token = token
        self.run_hits = 0
        self.run_models = []


class Handler(BaseHTTPRequestHandler):
    server: MockWorker

    def log_message(self, *_args) -> None:
        pass

    def respond(self, status: int, data: bytes, media_type: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", media_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def authorized(self) -> bool:
        headers = self.headers.get_all("Authorization") or []
        if len(headers) == 1 and hmac.compare_digest(
            headers[0].encode("utf-8"), f"Bearer {self.server.token}".encode("utf-8")
        ):
            return True
        self.respond(401, b"{}")
        return False

    def do_GET(self) -> None:
        if not self.authorized():
            return
        if self.path == "/healthz":
            self.respond(200, b'{"ok":true}')
        elif self.path == "/v1/agent/info":
            self.respond(200, json.dumps({"version": VERSION}).encode())
        else:
            self.respond(404, b"{}")

    def do_POST(self) -> None:
        if urlsplit(self.path).path != "/agent/run":
            self.respond(404, b"{}")
            return
        self.server.run_hits += 1
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        try:
            body = json.loads(raw)
        except ValueError:
            body = None
        self.server.run_models.append(body.get("model") if isinstance(body, dict) else None)
        if not self.authorized():
            return
        if self.server.role == "publisher":
            self.respond(500, b"{}")
            return
        tool = {"id": "mock-tool-1", "name": "Glob"}
        frames = (
            ("tool_use_start", {**tool, "input": {"pattern": "*.txt"}}),
            ("tool_use_result", {**tool, "status": "ok", "output": []}),
            ("message", {"text": MOCK_OUTPUT}),
        )
        body = "".join(f"event: {event}\ndata: {json.dumps(payload)}\n\n" for event, payload in frames)
        self.respond(200, body.encode() + b"data: [DONE]\n\n", "text/event-stream")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("port", type=int, metavar="PORT")
    parser.add_argument("--role", required=True, choices=("readonly", "publisher"))
    args = parser.parse_args()
    token = os.getenv("THCLAWS_API_TOKEN")
    if not token:
        parser.error("set THCLAWS_API_TOKEN")
    with MockWorker(args.port, args.role, token) as worker:
        try:
            worker.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
