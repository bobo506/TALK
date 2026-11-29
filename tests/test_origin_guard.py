"""Same-origin and Host-binding protection tests for trusted-mode HTTP, SSE, MCP, shutdown, and WebSocket."""

from __future__ import annotations

import asyncio
import base64
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine
from starlette.websockets import WebSocketDisconnect

import server.db as db

_original_log_path = db.LOG_PATH
db.LOG_PATH = Path(tempfile.gettempdir()) / "talk-origin-guard-test.log"
import server.main as main
db.LOG_PATH = _original_log_path

from server.auth import ensure_local_operator
from server.models import Member
from server.origin_guard import (
    FORBIDDEN_ORIGIN_DETAIL,
    TrustedOriginMiddleware,
    WS_CLOSE_FORBIDDEN_ORIGIN,
    normalize_origin,
)
from server.routes import local_shutdown


def _run_raw_asgi(scope: dict) -> tuple[bool, list[dict]]:
    called: list[bool] = []
    sent: list[dict] = []

    async def inner(sc, receive, send):
        called.append(True)

    async def send(message):
        sent.append(message)

    async def receive():
        return {"type": "http.request", "body": b""}

    mw = TrustedOriginMiddleware(inner)
    asyncio.run(mw(scope, receive, send))
    return bool(called), sent


class NormalizeOriginTests(unittest.TestCase):
    def test_valid_origins(self):
        self.assertEqual(normalize_origin("http://127.0.0.1:8000"), ("http", "127.0.0.1", 8000))
        self.assertEqual(normalize_origin("HTTP://LOCALHOST:8000"), ("http", "localhost", 8000))
        self.assertEqual(normalize_origin("http://127.0.0.1"), ("http", "127.0.0.1", 80))
        self.assertEqual(normalize_origin("https://talk.home.lan"), ("https", "talk.home.lan", 443))
        self.assertEqual(normalize_origin("http://[::1]:8000"), ("http", "::1", 8000))
        self.assertEqual(normalize_origin("http://[0:0:0:0:0:0:0:1]:8000"), ("http", "::1", 8000))
        self.assertEqual(
            normalize_origin("http://192.168.1.5:8000/base/", strict_origin=False),
            ("http", "192.168.1.5", 8000),
        )

    def test_invalid_or_smuggled_origins_rejected(self):
        bad_values = [
            None,
            "",
            "   ",
            "null",
            "NULL",
            "file://",
            "javascript:alert(1)",
            "ws://127.0.0.1:8000",
            "http://127.0.0.1:8000/path",
            "http://127.0.0.1:8000?",
            "http://127.0.0.1:8000?a=1",
            "http://127.0.0.1:8000#",
            "http://127.0.0.1:8000#frag",
            "http://127.0.0.1:8000\\",
            "http://127.0.0.1:8000@evil.example",
            "http://user:pass@127.0.0.1:8000",
            "http://127.0.0.1:",
            "http://127.0.0.1:0",
            "http://127.0.0.1:08000",
            "http://127.0.0.1:70000",
            "http://127.0.0.1:abc",
            "http://[::1%251]:8000",
            "http://127.0.0.1:8000\r\nX-Injected: 1",
            "http://127.0.0.1:8000\xa0",
            "http://127.0.0.1:8000\x85",
            "http://127.0.0.1:8000\t",
            "http://127.0.0.1 8000",
        ]
        for raw in bad_values:
            with self.subTest(raw=raw):
                self.assertIsNone(normalize_origin(raw))


class TrustedOriginGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="origin-guard-")
        self.addCleanup(self.tmp.cleanup)
        self.engine = create_engine(
            "sqlite:///" + str(Path(self.tmp.name) / "test.db"),
            connect_args={"check_same_thread": False},
        )
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        self.patches = [
            patch.object(db, "engine", self.engine),
            patch.object(main, "engine", self.engine),
            patch.object(db, "AUTH_MODE", "trusted"),
            patch.object(db, "TRUSTED_NETWORKS", ("loopback", "private")),
            patch.object(db, "PUBLIC_URL", "http://127.0.0.1:8000"),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        with Session(self.engine) as session:
            session.add(Member(id="agent:cli", kind="agent", display_name="CLI", api_key="cli-secret-key"))
            session.commit()
            ensure_local_operator(session)

    def client(self, host="127.0.0.1", base_url="http://127.0.0.1:8000"):
        return TestClient(main.app, base_url=base_url, client=(host, 50000))

    def test_cross_origin_http_requests_blocked_in_trusted_mode(self):
        marker = Path(self.tmp.name) / "api.stop"
        c = self.client()
        with patch.dict(os.environ, {"TALK_API_CONTROL_FILE": str(marker)}, clear=False):
            for headers in (
                {"Origin": "https://evil.example"},
                {"Origin": "http://127.0.0.1:3000"},
                {"Origin": "http://127.0.0.1:8000.evil.example"},
                {"Origin": "null"},
                {"Origin": ""},
                {"Sec-Fetch-Site": ""},
                {"Sec-Fetch-Site": "unknown"},
                {"Sec-Fetch-Site": "cross-site"},
                {"Sec-Fetch-Site": "same-site"},
                {"Origin": "http://127.0.0.1:8000", "Sec-Fetch-Site": "cross-site"},
                {"Origin": "https://evil.example", "Sec-Fetch-Site": "none"},
            ):
                with self.subTest(headers=headers):
                    resp = c.post("/api/local/shutdown", headers=headers)
                    self.assertEqual(resp.status_code, 403)
                    self.assertEqual(resp.json()["detail"], FORBIDDEN_ORIGIN_DETAIL)
                    self.assertFalse(marker.exists())

                    self.assertEqual(c.post("/api/messages", json={"type": "text", "content": "csrf"}, headers=headers).status_code, 403)
                    self.assertEqual(
                        c.post(
                            "/api/members",
                            json={"id": "agent:evil", "display_name": "Evil", "api_key": "evil-key-123"},
                            headers=headers,
                        ).status_code,
                        403,
                    )
                    self.assertEqual(c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers=headers).status_code, 403)
                    self.assertEqual(c.get("/api/members/me", headers=headers).status_code, 403)
                    self.assertEqual(c.get("/api/setup/status", headers=headers).status_code, 403)
                    self.assertEqual(c.options("/api/messages", headers=headers).status_code, 403)
                    self.assertEqual(c.get("/api/events", headers=headers).status_code, 403)
                    self.assertEqual(c.post("/", headers=headers).status_code, 403)

    def test_default_loopback_public_url_cannot_bypass_lan_or_cross_port(self):
        # P1 regression: default PUBLIC_URL="http://127.0.0.1:8000" must NOT allow LAN HTTP
        # or cross-port requests without Sec-Fetch-Site to bypass Origin checks.
        lan_client = self.client(host="192.168.1.10", base_url="http://192.168.1.5:8000")
        self.assertEqual(
            lan_client.post("/api/messages", json={"type": "text", "content": "lan csrf"}, headers={"Origin": "http://127.0.0.1:8000"}).status_code,
            403,
        )
        self.assertEqual(
            lan_client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers={"Origin": "http://127.0.0.1:8000"}).status_code,
            403,
        )
        with self.assertRaises(WebSocketDisconnect) as ctx:
            with lan_client.websocket_connect("ws://192.168.1.5:8000/ws", headers={"Origin": "http://127.0.0.1:8000"}):
                pass
        self.assertEqual(ctx.exception.code, WS_CLOSE_FORBIDDEN_ORIGIN)

        # Cross-port on loopback (TALK on 8001, default PUBLIC_URL still 8000) must also be blocked.
        marker = Path(self.tmp.name) / "cross-port.stop"
        port8001 = self.client(host="127.0.0.1", base_url="http://127.0.0.1:8001")
        with patch.dict(os.environ, {"TALK_API_CONTROL_FILE": str(marker)}, clear=False):
            self.assertEqual(
                port8001.post("/api/local/shutdown", headers={"Origin": "http://127.0.0.1:8000"}).status_code,
                403,
            )
            self.assertFalse(marker.exists())
        with self.assertRaises(WebSocketDisconnect) as ctx2:
            with port8001.websocket_connect("ws://127.0.0.1:8001/ws", headers={"Origin": "http://127.0.0.1:8000"}):
                pass
        self.assertEqual(ctx2.exception.code, WS_CLOSE_FORBIDDEN_ORIGIN)

    def test_dns_rebinding_host_rejected(self):
        rebind = self.client(host="127.0.0.1", base_url="http://rebind.evil.example:8000")
        headers = {"Origin": "http://rebind.evil.example:8000", "Sec-Fetch-Site": "same-origin"}
        # Even plain-HTTP same-origin GET without Origin/Sec-Fetch-Site must be blocked.
        self.assertEqual(rebind.get("/api/members/me").status_code, 403)
        self.assertEqual(rebind.get("/api/messages").status_code, 403)
        self.assertEqual(rebind.get("/api/events").status_code, 403)
        # Bogus X-API-Key cannot bypass non-key-authenticated routes (403) or key-authenticated routes (401).
        self.assertEqual(rebind.get("/api/boot/status", headers={"X-API-Key": "fake"}).status_code, 403)
        self.assertEqual(rebind.get("/api/events", headers={"X-API-Key": "fake"}).status_code, 403)
        self.assertEqual(
            rebind.post(
                "/api/members",
                json={"id": "agent:rebind", "display_name": "R", "api_key": "rebind-key-123"},
                headers={"X-API-Key": "fake"},
            ).status_code,
            403,
        )
        self.assertEqual(rebind.get("/api/messages", headers={"X-API-Key": "fake"}).status_code, 401)
        self.assertEqual(rebind.get("/api/members/me", headers=headers).status_code, 403)
        self.assertEqual(rebind.post("/api/local/shutdown", headers=headers).status_code, 403)
        with self.assertRaises(WebSocketDisconnect) as ctx:
            with rebind.websocket_connect("ws://rebind.evil.example:8000/ws", headers=headers):
                pass
        self.assertEqual(ctx.exception.code, WS_CLOSE_FORBIDDEN_ORIGIN)

        # Unspecified and IPv4-mapped addresses (0.0.0.0 Day) must never be treated as private LAN hosts.
        for bad_base in ("http://0.0.0.0:8000", "http://[::]:8000", "http://[::ffff:127.0.0.1]:8000"):
            with self.subTest(bad_base=bad_base):
                bad_client = self.client(host="127.0.0.1", base_url=bad_base)
                self.assertEqual(bad_client.get("/api/members/me").status_code, 403)
                self.assertEqual(bad_client.get("/api/members/me", headers={"Origin": bad_base}).status_code, 403)

        # Private IP Host is rejected when trusted_networks only permits loopback.
        with patch.object(db, "TRUSTED_NETWORKS", ("loopback",)):
            lan = self.client(host="127.0.0.1", base_url="http://192.168.1.5:8000")
            self.assertEqual(lan.get("/api/members/me").status_code, 403)
            self.assertEqual(
                lan.get("/api/members/me", headers={"Origin": "http://192.168.1.5:8000"}).status_code,
                403,
            )

    def test_proxy_public_url_rules_and_shutdown_strict_same_origin(self):
        marker = Path(self.tmp.name) / "proxy.stop"
        c = self.client(host="127.0.0.1", base_url="http://127.0.0.1:8000")
        with patch.object(db, "PUBLIC_URL", "https://talk.home.lan"), \
             patch.dict(os.environ, {"TALK_API_CONTROL_FILE": str(marker)}, clear=False):
            os.environ.pop("TALK_RUNTIME_CONFIG", None)
            # HTTPS reverse proxy with same-origin Fetch Metadata succeeds on ordinary APIs
            # (both when Host is rewritten to loopback and when Host preserves talk.home.lan).
            self.assertEqual(
                c.get("/api/members/me", headers={"Origin": "https://talk.home.lan", "Sec-Fetch-Site": "same-origin"}).status_code,
                200,
            )
            tls_proxy = self.client(host="127.0.0.1", base_url="http://talk.home.lan")
            self.assertEqual(
                tls_proxy.get("/api/members/me", headers={"Origin": "https://talk.home.lan", "Sec-Fetch-Site": "same-origin"}).status_code,
                200,
            )
            self.assertEqual(
                tls_proxy.get("/api/members/me", headers={"Origin": "https://talk.home.lan"}).status_code,
                403,
            )
            # Missing or non-same-origin Sec-Fetch-Site is rejected for cross-host HTTPS PUBLIC_URL.
            self.assertEqual(
                c.get("/api/members/me", headers={"Origin": "https://talk.home.lan"}).status_code,
                403,
            )
            self.assertEqual(
                c.get("/api/members/me", headers={"Origin": "https://talk.home.lan", "Sec-Fetch-Site": "none"}).status_code,
                403,
            )
            # /api/local/shutdown NEVER accepts PUBLIC_URL fallback; requires strict same-origin Host.
            self.assertEqual(
                c.post("/api/local/shutdown", headers={"Origin": "https://talk.home.lan", "Sec-Fetch-Site": "same-origin"}).status_code,
                403,
            )
            self.assertFalse(marker.exists())

    def test_same_origin_and_cli_requests_allowed(self):
        marker = Path(self.tmp.name) / "api.stop"
        c = self.client()
        for client_ip, origin_url in (
            ("127.0.0.1", "http://127.0.0.1:8000"),
            ("127.0.0.1", "http://localhost:8000"),
            ("::1", "http://[::1]:8000"),
            ("192.168.1.5", "http://192.168.1.5:8000"),
        ):
            with self.subTest(origin=origin_url):
                tc = self.client(host=client_ip, base_url=origin_url)
                resp = tc.get(
                    "/api/members/me",
                    headers={"Origin": origin_url, "Sec-Fetch-Site": "same-origin"},
                )
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(resp.json()["id"], "human:operator")

        # Same-origin shutdown succeeds.
        with patch.dict(os.environ, {"TALK_API_CONTROL_FILE": str(marker)}, clear=False):
            os.environ.pop("TALK_RUNTIME_CONFIG", None)
            resp = c.post(
                "/api/local/shutdown",
                headers={"Origin": "http://127.0.0.1:8000", "Sec-Fetch-Site": "same-origin"},
            )
            self.assertEqual(resp.status_code, 202)
            self.assertTrue(marker.is_file())

        # Non-browser CLI / SDK requests (no Origin, no Sec-Fetch-Site) with or without X-API-Key.
        self.assertEqual(c.get("/api/members/me").status_code, 200)
        self.assertEqual(c.get("/api/members/me", headers={"X-API-Key": "cli-secret-key"}).json()["id"], "agent:cli")
        self.assertEqual(c.post("/api/messages", json={"type": "text", "content": "cli ok"}).status_code, 201)
        self.assertEqual(c.get("/api/members/me", headers={"Sec-Fetch-Site": "none"}).status_code, 200)

        # Public GET static/navigation routes stay reachable even with cross-site navigation header.
        for pub_path in ("/", "/loading", "/healthz", "/vendor/marked.min.js"):
            with self.subTest(path=pub_path):
                self.assertEqual(c.get(pub_path, headers={"Sec-Fetch-Site": "cross-site"}).status_code, 200)

    def test_key_mode_unaffected_by_trusted_origin_guard(self):
        c = self.client()
        with patch.object(db, "AUTH_MODE", "key"):
            resp = c.get(
                "/api/members/me",
                headers={"X-API-Key": "cli-secret-key", "Origin": "https://other.example"},
            )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.json()["id"], "agent:cli")

    def test_malformed_and_duplicate_headers_rejected_at_asgi_level(self):
        base_scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/api/local/shutdown",
            "raw_path": b"/api/local/shutdown",
            "query_string": b"",
            "client": ("127.0.0.1", 50000),
            "server": ("127.0.0.1", 8000),
        }
        cases = [
            # Duplicate Origin
            [(b"host", b"127.0.0.1:8000"), (b"origin", b"http://127.0.0.1:8000"), (b"origin", b"https://evil.example")],
            # Duplicate Sec-Fetch-Site
            [(b"host", b"127.0.0.1:8000"), (b"sec-fetch-site", b"same-origin"), (b"sec-fetch-site", b"cross-site")],
            # Missing Host with Sec-Fetch-Site
            [(b"sec-fetch-site", b"same-origin")],
            # Duplicate Host with Sec-Fetch-Site
            [(b"host", b"127.0.0.1:8000"), (b"host", b"127.0.0.1:8000"), (b"sec-fetch-site", b"same-origin")],
            # Malformed Host with Sec-Fetch-Site only (no Origin)
            [(b"host", b"bad host\r\n"), (b"sec-fetch-site", b"same-origin")],
            # Control chars in Sec-Fetch-Site
            [(b"host", b"127.0.0.1:8000"), (b"sec-fetch-site", b"\r\nsame-origin\x0b")],
        ]
        for hdrs in cases:
            with self.subTest(headers=hdrs):
                called, sent = _run_raw_asgi({**base_scope, "headers": hdrs})
                self.assertFalse(called)
                self.assertEqual(sent[0]["status"], 403)

    def test_websocket_origin_guard(self):
        c = self.client()
        with c.websocket_connect(
            "ws://127.0.0.1:8000/ws", headers={"Origin": "http://127.0.0.1:8000", "Sec-Fetch-Site": "same-origin"}
        ) as ws:
            self.assertEqual(ws.receive_json()["type"], "presence")
        with c.websocket_connect("ws://127.0.0.1:8000/ws") as ws:
            self.assertEqual(ws.receive_json()["type"], "presence")

        for bad_headers in (
            {"Origin": "https://evil.example"},
            {"Origin": "http://127.0.0.1:3000"},
            {"Origin": "null"},
            {"Origin": ""},
            {"Sec-Fetch-Site": "cross-site"},
            {"Sec-Fetch-Site": "same-site"},
        ):
            with self.subTest(headers=bad_headers):
                with self.assertRaises(WebSocketDisconnect) as ctx:
                    with c.websocket_connect("ws://127.0.0.1:8000/ws", headers=bad_headers):
                        pass
                self.assertEqual(ctx.exception.code, WS_CLOSE_FORBIDDEN_ORIGIN)

    def test_standalone_local_shutdown_router_enforces_strict_same_origin(self):
        standalone = FastAPI()
        standalone.include_router(local_shutdown.router)
        mem_engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        with mem_engine.begin() as conn:
            conn.execute(text("CREATE TABLE agent_tasks (id INTEGER PRIMARY KEY, status TEXT, project_id TEXT)"))
        def get_mem_session():
            with Session(mem_engine) as s:
                yield s
        standalone.dependency_overrides[local_shutdown.get_session] = get_mem_session
        marker = Path(self.tmp.name) / "standalone.stop"
        tc = TestClient(standalone, base_url="http://127.0.0.1:8000")
        with patch.dict(os.environ, {"TALK_API_CONTROL_FILE": str(marker)}, clear=False), \
             patch.object(db, "PUBLIC_URL", "https://talk.home.lan"), \
             patch.object(local_shutdown, "resolve_transport_member",
                          return_value=Member(id="human:operator", kind="human", display_name="Op", api_key="k")):
            os.environ.pop("TALK_RUNTIME_CONFIG", None)
            self.assertEqual(tc.post("/api/local/shutdown", headers={"Origin": "https://evil.example"}).status_code, 403)
            self.assertEqual(
                tc.post("/api/local/shutdown", headers={"Origin": "https://talk.home.lan", "Sec-Fetch-Site": "same-origin"}).status_code,
                403,
            )
            self.assertFalse(marker.exists())
            self.assertEqual(
                tc.post(
                    "/api/local/shutdown",
                    headers={"Origin": "http://127.0.0.1:8000", "Sec-Fetch-Site": "same-origin"},
                ).status_code,
                202,
            )
            self.assertTrue(marker.is_file())

    def test_real_uvicorn_ws_403_percent_encoded_path_and_same_origin_sse(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(main.app, host="127.0.0.1", port=port, lifespan="off", log_level="error")
        )
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.05)
            self.assertTrue(server.started)

            # 1) Cross-origin WS handshake rejected with HTTP 403 before accept.
            ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
            raw_ws = (
                f"GET /ws HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{port}\r\n"
                f"Upgrade: websocket\r\n"
                f"Connection: Upgrade\r\n"
                f"Sec-WebSocket-Version: 13\r\n"
                f"Sec-WebSocket-Key: {ws_key}\r\n"
                f"Origin: https://evil.example\r\n\r\n"
            ).encode("ascii")
            with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
                s.sendall(raw_ws)
                head = s.recv(4096).decode("iso-8859-1", errors="replace")
            self.assertIn("403", head.splitlines()[0] if head else "")

            # 2) Percent-encoded path /%61pi/members/me with cross-origin is decoded and rejected 403.
            raw_enc = (
                f"GET /%61pi/members/me HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{port}\r\n"
                f"Origin: https://evil.example\r\n"
                f"Connection: close\r\n\r\n"
            ).encode("ascii")
            with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
                s.sendall(raw_enc)
                head_enc = s.recv(4096).decode("iso-8859-1", errors="replace")
            self.assertIn("403", head_enc.splitlines()[0] if head_enc else "")

            # 3) Same-origin SSE stream still delivers events without middleware buffering issues.
            with httpx.stream(
                "GET",
                f"http://127.0.0.1:{port}/api/events",
                headers={"Origin": f"http://127.0.0.1:{port}", "Sec-Fetch-Site": "same-origin"},
                timeout=5,
                trust_env=False,
            ) as response:
                self.assertEqual(response.status_code, 200)
                self.assertIn("event: presence", next(response.iter_lines()))
        finally:
            server.should_exit = True
            thread.join(10)
            self.assertFalse(thread.is_alive())


if __name__ == "__main__":
    unittest.main()
