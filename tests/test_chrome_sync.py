# tests/test_chrome_sync.py
import base64
import json
import os
import socket
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path

from roblox_alt_manager import chrome_sync


def _encode_client_ws_frame(text: str, opcode: int = 0x1) -> bytes:
    payload = text.encode("utf-8")
    mask = os.urandom(4)
    n = len(payload)
    if n < 126:
        header = struct.pack("!BB", 0x80 | opcode, 0x80 | n)
    elif n < 65536:
        header = struct.pack("!BBH", 0x80 | opcode, 0x80 | 126, n)
    else:
        header = struct.pack("!BBQ", 0x80 | opcode, 0x80 | 127, n)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return header + mask + masked


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("EOF")
        buf.extend(chunk)
    return bytes(buf)


def _read_server_ws_frame(sock: socket.socket) -> tuple[int, bytes]:
    b1, b2 = _recv_exact(sock, 2)
    opcode = b1 & 0x0F
    length = b2 & 0x7F
    if length == 126:
        (length,) = struct.unpack("!H", _recv_exact(sock, 2))
    elif length == 127:
        (length,) = struct.unpack("!Q", _recv_exact(sock, 8))
    data = _recv_exact(sock, length)
    return opcode, data


def _ws_connect(port: int, origin: str, token: str | None = None) -> tuple[socket.socket, bytes]:
    sock = socket.create_connection(("127.0.0.1", port), timeout=3.0)
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    path = f"/?token={token}" if token is not None else "/"
    req = (
        f"GET {path} HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{port}\r\n"
        f"Upgrade: websocket\r\n"
        f"Connection: Upgrade\r\n"
        f"Origin: {origin}\r\n"
        f"Sec-WebSocket-Key: {key}\r\n"
        f"Sec-WebSocket-Version: 13\r\n\r\n"
    ).encode("ascii")
    sock.sendall(req)
    buf = bytearray()
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(1024)
        if not chunk:
            break
        buf.extend(chunk)
    return sock, bytes(buf)


class TestChromeSync(unittest.TestCase):
    def test_export_chrome_extension_writes_write_only_mv3_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = chrome_sync.export_chrome_extension(Path(tmp), 18423, "tok_abc123")
            manifest = json.loads((dest / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["manifest_version"], 3)
            self.assertEqual(manifest["permissions"], ["cookies", "tabs", "alarms"])
            self.assertEqual(manifest["host_permissions"], ["https://*.roblox.com/*"])
            self.assertNotIn("<all_urls>", json.dumps(manifest))

            cfg = (dest / "config.js").read_text(encoding="utf-8")
            self.assertIn("18423", cfg)
            self.assertIn("tok_abc123", cfg)
            self.assertNotIn(".ROBLOSECURITY", cfg)

            bg = (dest / "background.js").read_text(encoding="utf-8")
            self.assertNotIn("?token=", bg)
            for required in (
                "getAllCookieStores",
                "cookies.remove",
                ".ROBLOSECURITY",
                ".RBXIDCHECK",
                "https://www.roblox.com/",
                "https://roblox.com/",
                "cookies.set",
                "httpOnly: true",
                "secure: true",
                'sameSite: "lax"',
                "tabs.reload",
                'type: "auth"',
                "auth_ok",
                "wasConnected",
                "if (!created)",
                "Chrome rejected .ROBLOSECURITY cookie",
                "/health",
                'mode: "no-cors"',
                "periodInMinutes: 0.5",
                "chrome.alarms.get",
                "chrome.tabs.onActivated",
                "chrome.windows.onFocusChanged",
                "5000",
            ):
                self.assertIn(required, bg)
            for forbidden in ("/v2/logout", "cookies.get(", "cookies.getAll("):
                self.assertNotIn(forbidden, bg)

            self.assertTrue((dest / "README.txt").is_file())

    def test_bridge_handshake_rejects_bad_origin_and_bad_token(self):
        bridge = chrome_sync.ChromeSyncBridge(token="secret_tok", port=0)
        ok, msg = bridge.start()
        self.assertTrue(ok, msg)
        try:
            s1, resp1 = _ws_connect(bridge.bound_port, "https://evil.example")
            s1.close()
            self.assertIn(b"403", resp1)

            # Query-string ?token= must NOT bypass first-frame auth
            s2, resp2 = _ws_connect(bridge.bound_port, "chrome-extension://abcdef", "secret_tok")
            try:
                self.assertIn(b"101", resp2)
                s2.settimeout(0.3)
                self.assertFalse(bridge.is_connected)
            finally:
                s2.close()

            # First-frame auth: wrong token or non-auth frame closes with 1008 and never connects.
            s3, resp3 = _ws_connect(bridge.bound_port, "chrome-extension://abcdef")
            try:
                self.assertIn(b"101", resp3)
                s3.sendall(_encode_client_ws_frame(json.dumps({"type": "auth", "token": "wrong_tok"})))
                op3, data3 = _read_server_ws_frame(s3)
                self.assertEqual(op3, 0x8)
                self.assertEqual(struct.unpack("!H", data3[:2])[0], 1008)
                self.assertFalse(bridge.is_connected)
            finally:
                s3.close()

            s4, resp4 = _ws_connect(bridge.bound_port, "chrome-extension://abcdef")
            try:
                self.assertIn(b"101", resp4)
                s4.sendall(_encode_client_ws_frame(json.dumps({"type": "pong"})))
                op4, data4 = _read_server_ws_frame(s4)
                self.assertEqual(op4, 0x8)
                self.assertEqual(struct.unpack("!H", data4[:2])[0], 1008)
                self.assertFalse(bridge.is_connected)
            finally:
                s4.close()
        finally:
            bridge.stop()

    def test_bridge_first_frame_auth_and_sync_flow(self):
        events: list[bool] = []
        bridge = chrome_sync.ChromeSyncBridge(
            token="secret_tok",
            port=0,
            on_status_change=events.append,
            ping_interval=60.0,
        )
        ok, msg = bridge.start()
        self.assertTrue(ok, msg)
        sock = None
        try:
            sock, resp = _ws_connect(bridge.bound_port, "chrome-extension://abcdef")
            self.assertIn(b"101", resp)
            # Not connected yet until valid first-frame auth arrives.
            self.assertFalse(bridge.is_connected)
            sock.sendall(_encode_client_ws_frame(json.dumps({"type": "auth", "token": "secret_tok"})))
            op, data = _read_server_ws_frame(sock)
            self.assertEqual(op, 0x1)
            self.assertEqual(json.loads(data.decode("utf-8")), {"type": "auth_ok"})
            for _ in range(20):
                if bridge.is_connected:
                    break
                threading.Event().wait(0.05)
            self.assertTrue(bridge.is_connected)
            self.assertIn(True, events)
        finally:
            if sock is not None:
                sock.close()
            bridge.stop()

    def test_bridge_sync_set_clear_disconnect_and_timeout(self):
        events: list[bool] = []
        bridge = chrome_sync.ChromeSyncBridge(
            token="secret_tok",
            port=0,
            on_status_change=events.append,
            ping_interval=60.0,
        )
        ok, msg = bridge.start()
        self.assertTrue(ok, msg)
        sock = None
        try:
            sock, resp = _ws_connect(bridge.bound_port, "chrome-extension://abcdef")
            self.assertIn(b"101", resp)
            sock.sendall(_encode_client_ws_frame(json.dumps({"type": "auth", "token": "secret_tok"})))
            op_a, data_a = _read_server_ws_frame(sock)
            self.assertEqual(op_a, 0x1)
            self.assertEqual(json.loads(data_a.decode("utf-8")), {"type": "auth_ok"})
            for _ in range(20):
                if bridge.is_connected:
                    break
                threading.Event().wait(0.05)
            self.assertTrue(bridge.is_connected)
            self.assertIn(True, events)

            def respond_once(expected_action: str, expected_cookie: str | None) -> None:
                op, data = _read_server_ws_frame(sock)
                self.assertEqual(op, 0x1)
                msg_obj = json.loads(data.decode("utf-8"))
                self.assertEqual(msg_obj["type"], "sync")
                self.assertEqual(msg_obj["action"], expected_action)
                self.assertEqual(msg_obj.get("cookie"), expected_cookie)
                ack = json.dumps({"type": "ack", "id": msg_obj["id"], "ok": True, "reloaded": 2})
                sock.sendall(_encode_client_ws_frame(ack))

            long_cookie = "FAKE_LONG_" + ("x" * 900)
            t1 = threading.Thread(target=respond_once, args=("set", long_cookie), daemon=True)
            t1.start()
            res_set = bridge.sync_cookie(long_cookie, timeout=2.0)
            t1.join(timeout=2.0)
            self.assertTrue(res_set.ok)
            self.assertEqual(res_set.reloaded, 2)
            self.assertNotIn("FAKE_LONG_", res_set.detail)

            t2 = threading.Thread(target=respond_once, args=("clear", None), daemon=True)
            t2.start()
            res_clr = bridge.sync_cookie(None, timeout=2.0)
            t2.join(timeout=2.0)
            self.assertTrue(res_clr.ok)

            # Timeout when client does not respond
            res_to = bridge.sync_cookie("NO_ACK", timeout=0.15)
            self.assertFalse(res_to.ok)
            self.assertNotIn("NO_ACK", res_to.detail)

            # Mid-sync disconnect wakes pending sync_cookie immediately instead of stalling for timeout
            def drop_after_recv() -> None:
                _read_server_ws_frame(sock)
                sock.close()

            t3 = threading.Thread(target=drop_after_recv, daemon=True)
            t3.start()
            t0 = time.monotonic()
            res_drop = bridge.sync_cookie("MID_DROP", timeout=3.0)
            elapsed = time.monotonic() - t0
            t3.join(timeout=1.0)
            sock = None
            self.assertFalse(res_drop.ok)
            self.assertLess(elapsed, 1.0)

            for _ in range(20):
                if not bridge.is_connected:
                    break
                threading.Event().wait(0.05)
            res_off = bridge.sync_cookie("X", timeout=0.5)
            self.assertFalse(res_off.ok)
        finally:
            if sock is not None:
                sock.close()
            bridge.stop()

    def test_bridge_port_conflict_fails_gracefully(self):
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            blocker.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        occupied_port = blocker.getsockname()[1]
        try:
            bridge = chrome_sync.ChromeSyncBridge(token="tok", port=occupied_port)
            ok, msg = bridge.start()
            self.assertFalse(ok)
            self.assertIn(str(occupied_port), msg)
            self.assertFalse(bridge.is_running)
            self.assertFalse(bridge.is_connected)
            self.assertNotEqual(bridge.last_error, "")
        finally:
            blocker.close()

    def test_bridge_health_endpoint_returns_200_without_connecting(self):
        bridge = chrome_sync.ChromeSyncBridge(token="secret_tok", port=0)
        ok, msg = bridge.start()
        self.assertTrue(ok, msg)
        try:
            with socket.create_connection(("127.0.0.1", bridge.bound_port), timeout=2.0) as s:
                s.sendall(
                    f"GET /health HTTP/1.1\r\nHost: 127.0.0.1:{bridge.bound_port}\r\nConnection: close\r\n\r\n".encode("ascii")
                )
                chunks = []
                while True:
                    data = s.recv(1024)
                    if not data:
                        break
                    chunks.append(data)
                resp = b"".join(chunks)
            self.assertTrue(resp.startswith(b"HTTP/1.1 200 OK"))
            self.assertTrue(resp.endswith(b"\r\n\r\nok"))
            self.assertFalse(bridge.is_connected)
        finally:
            bridge.stop()


if __name__ == "__main__":
    unittest.main()
