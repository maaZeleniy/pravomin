#!/usr/bin/env python3
"""Быстрый статический сервер мини-аппа: один файл, gzip, кэш.

  python3 tools/serve.py [port]
Отдаёт:
  /            -> app/standalone.html (банк вопросов встроен)
  /app/*.js    -> статика (для режима разработки index.html)
  /questions.json
"""
import gzip
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.join(BASE, "app")
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8787

CACHEABLE = {".js", ".png", ".jpg", ".svg", ".woff2"}
TEXT = {".html", ".js", ".json", ".css", ".svg", ".txt"}


def read_file(path):
    with open(path, "rb") as f:
        return f.read()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            file_path = os.path.join(APP, "standalone.html")
        elif path == "/questions.json":
            file_path = os.path.join(APP, "questions.json")
        else:
            file_path = os.path.join(APP, path.lstrip("/"))

        real = os.path.abspath(file_path)
        if not real.startswith(APP) or not os.path.isfile(real):
            self._send(404, b"not found", "text/plain; charset=utf-8")
            return
        try:
            body = read_file(real)
        except OSError:
            self._send(500, b"read error", "text/plain; charset=utf-8")
            return

        ext = os.path.splitext(real)[1].lower()
        ctype = {
            ".html": "text/html; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".json": "application/json; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".png": "image/png",
            ".svg": "image/svg+xml",
        }.get(ext, "application/octet-stream")

        gz = False
        if ext in TEXT and len(body) > 512 and "gzip" in (self.headers.get("Accept-Encoding") or ""):
            body = gzip.compress(body, 6)
            gz = True

        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if gz:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Cache-Control", "public, max-age=120" if ext == ".html" else ("public, max-age=300" if ext in CACHEABLE else "no-cache"))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def do_HEAD(self):
        self.do_GET()

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (time.strftime("%H:%M:%S"), fmt % args))


if __name__ == "__main__":
    print("serving %s on http://127.0.0.1:%d" % (APP, PORT), flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
