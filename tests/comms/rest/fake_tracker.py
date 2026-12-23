"""An issue tracker for tests, GitHub-shaped: in memory, or served over HTTP for a server process.

``trouble`` is asked before (``when="before"``) and after (``when="after"``) each call is done, as
``trouble(when, method, path)``: ``"lost"`` drops the answer, an int answers with that status, a
float waits that long."""

from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import httpx

REPO = "/repos/o/r"


class FakeTracker:
    def __init__(self) -> None:
        self.issues: list[dict] = []
        self.comments: dict[int, list[str]] = {}
        self.calls: list[tuple[str, str]] = []
        self.trouble = lambda when, method, path: None

    def handle(self, method: str, path: str, query: dict, body: dict | None) -> tuple[int, object]:
        self.calls.append((method, path))
        if path == REPO:
            return 200, {"private": True}
        if path == f"{REPO}/issues" and method == "POST":
            issue = {"number": len(self.issues) + 1, "title": body["title"], "body": body["body"], "state": "open"}
            issue["labels"] = [{"name": n} for n in body["labels"]]
            issue["html_url"] = f"https://tracker.example/o/r/issues/{issue['number']}"
            self.issues.append(issue)
            return 201, issue
        if path == f"{REPO}/issues":
            state, label = query.get("state", "open"), query.get("labels")
            found = [i for i in self.issues if state in ("all", i["state"])]
            found = [i for i in found if not label or label in [x["name"] for x in i["labels"]]]
            return 200, found if query.get("page", "1") == "1" else []
        m = re.fullmatch(rf"{REPO}/issues/(\d+)(/comments)?", path)
        if m is None or int(m[1]) > len(self.issues):
            return 404, {}
        number, issue = int(m[1]), self.issues[int(m[1]) - 1]
        if m[2] and method == "POST":
            self.comments.setdefault(number, []).append(body["body"])
            return 201, {}
        if m[2]:
            return 200, [{"body": c} for c in self.comments.get(number, [])]
        if method == "PATCH":
            issue.update(body)
        return 200, issue

    def failures(self) -> list[dict]:
        """The issues but the dashboard."""
        return [i for i in self.issues if "audit-dashboard" not in [x["name"] for x in i["labels"]]]

    # ── In this process ──

    def transport(self) -> httpx.MockTransport:
        async def answer(request: httpx.Request) -> httpx.Response:
            url = urlsplit(str(request.url))
            path = url.path.removeprefix("/api/v3")
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            done = None
            for when in ("before", "after"):
                if when == "after":
                    done = self.handle(request.method, path, query, json.loads(request.content or b"null"))
                what = self.trouble(when, request.method, path)
                if what == "lost":
                    raise httpx.ReadTimeout("", request=request)
                if isinstance(what, float):
                    await asyncio.sleep(what)
                elif what is not None:
                    return httpx.Response(what, json={})
            return httpx.Response(done[0], json=done[1])

        return httpx.MockTransport(answer)

    # ── For another process ──

    def serve(self) -> tuple[ThreadingHTTPServer, str]:
        tracker, lock = self, threading.Lock()

        class Handler(BaseHTTPRequestHandler):
            def _answer(self) -> None:
                url = urlsplit(self.path)
                query = {k: v[0] for k, v in parse_qs(url.query).items()}
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"null")
                for when in ("before", "after"):
                    if when == "after":
                        with lock:
                            done = tracker.handle(self.command, url.path, query, body)
                    what = tracker.trouble(when, self.command, url.path)
                    if what == "lost":
                        self.close_connection = True
                        return
                    if isinstance(what, float):
                        time.sleep(what)
                    elif what is not None:
                        done = (what, {})
                        break
                data = json.dumps(done[1]).encode()
                self.send_response(done[0])
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PATCH = _answer

            def log_message(self, *_a) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server, f"http://127.0.0.1:{server.server_port}"
