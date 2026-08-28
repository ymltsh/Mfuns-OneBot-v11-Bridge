"""OneBotWebSocket 单元测试（本地真实 WS 服务器）。"""

import asyncio
import json

import pytest
from websockets.asyncio.server import serve

from mfuns_onebot.onebot.models import MessageEvent
from mfuns_onebot.onebot.websocket import OneBotWebSocket

SELF_ID = 10001


def _sample_event() -> MessageEvent:
    return MessageEvent(
        time=1750000000,
        self_id=SELF_ID,
        post_type="message",
        message_type="group",
        sub_type="normal",
        message_id=123456,
        group_id=12345,
        user_id=67890,
        message=[{"type": "text", "data": {"text": "你好"}}],
        raw_message="你好",
        sender={"user_id": 67890, "nickname": "Alice"},
    )


async def _wait_until(pred, timeout: float = 3.0) -> None:
    async def _loop():
        while not pred():
            await asyncio.sleep(0.01)
    await asyncio.wait_for(_loop(), timeout)


async def _collector(server_port: int | None = None):
    """启动收集 WS 服务器，返回 (server, received 列表)。"""
    received: list[dict] = []
    connected = asyncio.Event()

    async def handler(conn):
        connected.set()
        async for msg in conn:
            received.append(json.loads(msg))

    server = await serve(handler, "127.0.0.1", server_port or 0)
    port = server.sockets[0].getsockname()[1]
    return server, port, received, connected


@pytest.mark.asyncio
async def test_connect_and_send_event():
    server, port, received, connected = await _collector()
    ws = OneBotWebSocket(url=f"ws://127.0.0.1:{port}/ws", reconnect_interval=0.5, reconnect_max_interval=1.0)
    try:
        await ws.connect()
        assert ws.connected
        await asyncio.wait_for(connected.wait(), 3.0)
        assert await ws.send_event(_sample_event()) is True
        await _wait_until(lambda: len(received) == 1)
        payload = received[0]
        assert payload["post_type"] == "message"
        assert payload["message_type"] == "group"
        assert payload["group_id"] == 12345
        assert payload["self_id"] == SELF_ID
        assert payload["message"] == [{"type": "text", "data": {"text": "你好"}}]
    finally:
        await ws.close()
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_access_token_header():
    seen_headers: list[dict] = []
    auth_checked = asyncio.Event()

    async def handler(conn):
        seen_headers.append(conn.request.headers)
        if (
            conn.request.headers.get("Authorization") == "Bearer secret"
            and conn.request.headers.get("X-Client-Role") == "universal"
            and conn.request.headers.get("X-Self-ID") == "10001"
        ):
            auth_checked.set()
        async for _ in conn:
            pass

    server = await serve(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    ws = OneBotWebSocket(url=f"ws://127.0.0.1:{port}/ws", access_token="secret", self_id=10001)
    try:
        await ws.connect()
        await asyncio.wait_for(auth_checked.wait(), 3.0)
        # 未配置 token 时也必须携带 X-Client-Role
        ws2 = OneBotWebSocket(url=f"ws://127.0.0.1:{port}/ws")
        await ws2.connect()
        await _wait_until(lambda: len(seen_headers) >= 2, 3.0)
        assert seen_headers[1].get("X-Client-Role") == "universal"
        assert "Authorization" not in seen_headers[1]
        await ws2.close()
    finally:
        await ws.close()
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_send_when_disconnected_returns_false():
    ws = OneBotWebSocket(url="ws://127.0.0.1:59999/ws", reconnect_interval=0.5, reconnect_max_interval=1.0)
    try:
        assert await ws.send_event(_sample_event()) is False
        assert ws.connected is False
    finally:
        await ws.close()


@pytest.mark.asyncio
async def test_connection_failure_then_recovery():
    """连接被拒 → last_error 记录 → 服务器上线后自动连上。"""
    # 先占一个空闲端口再释放（避免使用特权端口）
    probe = await serve(lambda _: None, "127.0.0.1", 0)
    free_port = probe.sockets[0].getsockname()[1]
    probe.close()
    await probe.wait_closed()

    ws = OneBotWebSocket(url=f"ws://127.0.0.1:{free_port}/ws", reconnect_interval=0.5, reconnect_max_interval=1.0)
    await ws.start()
    try:
        await _wait_until(lambda: ws.last_error is not None, 5.0)
        assert not ws.connected
        # 启动同端口服务器
        server, port, received, connected = await _collector(free_port)
        assert port == free_port
        try:
            await _wait_until(lambda: ws.connected, 10.0)
            assert ws.connected
            assert await ws.send_event(_sample_event()) is True
        finally:
            server.close()
            await server.wait_closed()
    finally:
        await ws.close()


@pytest.mark.asyncio
async def test_reconnect_after_server_restart():
    server, port, received, connected = await _collector()
    ws = OneBotWebSocket(url=f"ws://127.0.0.1:{port}/ws", reconnect_interval=0.5, reconnect_max_interval=1.0)
    await ws.start()
    try:
        await asyncio.wait_for(connected.wait(), 3.0)
        server.close()
        await server.wait_closed()
        await _wait_until(lambda: not ws.connected, 5.0)
        # 同端口重启
        server2, port2, received2, connected2 = await _collector(port)
        assert port2 == port
        try:
            await _wait_until(lambda: ws.connected, 10.0)
            assert await ws.send_event(_sample_event()) is True
            await _wait_until(lambda: len(received2) == 1)
            assert received2[0]["message_id"] == 123456
        finally:
            server2.close()
            await server2.wait_closed()
    finally:
        await ws.close()


@pytest.mark.asyncio
async def test_graceful_close():
    server, port, received, connected = await _collector()
    ws = OneBotWebSocket(url=f"ws://127.0.0.1:{port}/ws")
    await ws.start()
    try:
        await asyncio.wait_for(connected.wait(), 3.0)
        await _wait_until(lambda: ws.connected, 3.0)
        assert ws.connected
    finally:
        await ws.close()
    assert not ws.connected
    assert await ws.send_event(_sample_event()) is False
    server.close()
    await server.wait_closed()


@pytest.mark.asyncio
async def test_handshake_rejection_hint():
    """AstrBot 拒绝握手（401/403）时给出 access_token 提示，400 时给出 url 提示。"""
    import threading

    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class RejectHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        status = 401

        def do_GET(self):
            self.send_response(self.status)
            self.send_header("Connection", "close")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), RejectHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    try:
        ws = OneBotWebSocket(url=f"ws://127.0.0.1:{port}/ws")
        with pytest.raises(ConnectionError) as exc:
            await ws.connect()
        assert "access_token" in str(exc.value)

        RejectHandler.status = 400
        ws2 = OneBotWebSocket(url=f"ws://127.0.0.1:{port}/ws")
        with pytest.raises(ConnectionError) as exc2:
            await ws2.connect()
        assert "onebot.url" in str(exc2.value)
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.asyncio
async def test_api_action_handling():
    """收到 AstrBot 的 OneBot API 请求 → 执行 action_handler → 回传结果。"""
    results: list[dict] = []

    async def action_handler(payload):
        if payload.get("action") == "send_private_msg":
            return {
                "status": "ok",
                "retcode": 0,
                "data": {"message_id": "m1"},
                "echo": payload.get("echo"),
            }
        return {"status": "failed", "retcode": 100, "data": None, "echo": payload.get("echo")}

    async def server_handler(conn):
        await conn.send(
            json.dumps(
                {
                    "action": "send_private_msg",
                    "params": {"user_id": 17627, "message": [{"type": "text", "data": {"text": "你好"}}]},
                    "echo": {"seq": 42},
                }
            )
        )
        results.append(json.loads(await conn.recv()))
        await conn.send(
            json.dumps(
                {
                    "action": "get_friend_list",
                    "params": {},
                    "echo": {"seq": 43},
                }
            )
        )
        results.append(json.loads(await conn.recv()))

    server = await serve(server_handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    ws = OneBotWebSocket(
        url=f"ws://127.0.0.1:{port}/ws",
        action_handler=action_handler,
    )
    try:
        await ws.connect()
        await _wait_until(lambda: len(results) >= 2, 5.0)
        ok, fail = results
        assert ok["status"] == "ok"
        assert ok["data"] == {"message_id": "m1"}
        assert ok["echo"] == {"seq": 42}
        assert fail["status"] == "failed"
        assert fail["echo"] == {"seq": 43}
    finally:
        await ws.close()
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_action_timeout_still_responds():
    """处理超时（超过 ACTION_TIMEOUT）也必须回传失败结果，AstrBot 不能等到超时。"""
    import mfuns_onebot.onebot.websocket as ws_mod

    results: list[dict] = []

    async def slow_handler(payload):
        await asyncio.sleep(5.0)
        return {"status": "ok", "retcode": 0, "data": None, "echo": payload.get("echo")}

    async def server_handler(conn):
        await conn.send(
            json.dumps(
                {
                    "action": "send_group_msg",
                    "params": {"group_id": 1, "message": "hi"},
                    "echo": {"seq": 100},
                }
            )
        )
        results.append(json.loads(await conn.recv()))

    server = await serve(server_handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    ws = OneBotWebSocket(
        url=f"ws://127.0.0.1:{port}/ws",
        action_handler=slow_handler,
    )
    old_timeout = ws_mod.ACTION_TIMEOUT
    ws_mod.ACTION_TIMEOUT = 0.1
    try:
        await ws.connect()
        await _wait_until(lambda: len(results) == 1, 5.0)
        assert results[0]["status"] == "failed"
        assert "超时" in results[0].get("message", "")
        assert results[0]["echo"] == {"seq": 100}
    finally:
        ws_mod.ACTION_TIMEOUT = old_timeout
        await ws.close()
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_action_cancelled_still_responds():
    """action_handler 抛 CancelledError 时也必须回传失败结果（不能静默丢响应）。"""
    results: list[dict] = []

    async def cancel_handler(payload):
        raise asyncio.CancelledError

    async def server_handler(conn):
        await conn.send(
            json.dumps(
                {
                    "action": "send_group_msg",
                    "params": {"group_id": 1, "message": "hi"},
                    "echo": {"seq": 101},
                }
            )
        )
        results.append(json.loads(await conn.recv()))

    server = await serve(server_handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    ws = OneBotWebSocket(
        url=f"ws://127.0.0.1:{port}/ws",
        action_handler=cancel_handler,
    )
    try:
        await ws.connect()
        await _wait_until(lambda: len(results) == 1, 5.0)
        assert results[0]["status"] == "failed"
        assert results[0]["echo"] == {"seq": 101}
    finally:
        await ws.close()
        server.close()
        await server.wait_closed()
