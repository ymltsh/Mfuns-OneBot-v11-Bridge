"""集成测试：完整链路 Notify → Parser → Mapper → WebSocket（Mock Mfuns API）。"""

import asyncio
import json

import httpx
import pytest
from websockets.asyncio.server import serve

from mfuns_onebot.app import BridgeApp
from mfuns_onebot.client import MfunsClient
from mfuns_onebot.notify import NotificationDispatcher, NotificationParser, NotifyReceiver, SeenStore
from mfuns_onebot.onebot import MessageMapper, NotificationMapper, OneBotWebSocket


def _envelope(data):
    return httpx.Response(200, json={"code": 1, "msg": "", "data": data})


def make_mock_transport(comment_notify, mention_notify, like_notify, conversation):
    """模拟 Mfuns /v1/notify/* 与 /v1/message/list（真实返回结构）。"""
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/notify/count":
            return _envelope({"like": 1, "comment": 1, "mention": 1, "system": 0, "message": 1})
        if path == "/v1/notify/get":
            ntype = int(request.url.params.get("type", 0))
            by_type = {1: [like_notify], 2: [comment_notify], 3: [mention_notify]}
            return _envelope(by_type.get(ntype, []))
        if path == "/v1/message/list":
            return _envelope([conversation])
        return _envelope(None)
    return handler


@pytest.mark.asyncio
async def test_full_pipeline(tmp_config, comment_notify, mention_notify, like_notify, conversation, tmp_path):
    """Notify → Parser → Mapper → WS：完整链路 + 事件去重。"""
    received: list[dict] = []
    connected = asyncio.Event()

    async def ws_handler(conn):
        connected.set()
        async for msg in conn:
            received.append(json.loads(msg))

    server = await serve(ws_handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    transport = httpx.MockTransport(
        make_mock_transport(comment_notify, mention_notify, like_notify, conversation)
    )
    client = MfunsClient(transport=transport)
    ws = OneBotWebSocket(url=f"ws://127.0.0.1:{port}/ws", reconnect_interval=0.5, reconnect_max_interval=1.0)
    parser = NotificationParser()
    mapper = NotificationMapper(self_id=10001, message_mapper=MessageMapper())
    store = SeenStore(path=tmp_path / "seen.json")
    dispatcher = NotificationDispatcher(parser, mapper, ws, store, my_user_id=17627)
    receiver = NotifyReceiver(client, dispatcher, interval=0.5, page_size=20)

    try:
        await ws.connect()
        await asyncio.wait_for(connected.wait(), 3.0)
        # 第一轮：评论+提及+点赞+私信 = 4 条全部派发
        n = await receiver._poll_once()
        assert n == 4

        async def wait_events(count):
            async def _loop():
                while len(received) < count:
                    await asyncio.sleep(0.01)
            await asyncio.wait_for(_loop(), 5.0)

        await wait_events(4)
        events = {e["post_type"] + ":" + e.get("message_type", e.get("notice_type")): e for e in received}
        assert "message:private" in events          # 私信（last_msg）
        assert "message:group" in events            # 评论/提及
        assert "notice:notify" in events            # 点赞

        comment_evt = [e for e in received if e.get("post_type") == "message" and e.get("group_id") == 122777]
        assert comment_evt and comment_evt[0]["message_id"] == 1216957
        assert comment_evt[0]["sender"]["nickname"] == "小蓝TheBlueFire"

        private_evt = events["message:private"]
        assert private_evt["user_id"] == 38461
        assert private_evt["raw_message"] == "[s-2]"

        # 第二轮：全部去重，无新事件
        n2 = await receiver._poll_once()
        assert n2 == 0
        assert len(received) == 4
        # store 已持久化 4 条
        assert store.size == 4
    finally:
        await receiver.stop()
        await ws.close()
        await client.aclose()
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_dry_run_dispatcher(tmp_config, comment_notify, tmp_path):
    """dry-run：不连接 WS，仅记录去重状态。"""
    client = MfunsClient()
    ws = OneBotWebSocket(url="ws://127.0.0.1:59998/ws")
    parser = NotificationParser()
    mapper = NotificationMapper(self_id=10001)
    store = SeenStore(path=tmp_path / "seen.json")
    dispatcher = NotificationDispatcher(parser, mapper, ws, store, dry_run=True)
    try:
        assert await dispatcher.dispatch(comment_notify, kind="notify") is True
        assert store.size == 1
        # 重复派发 → 去重
        assert await dispatcher.dispatch(comment_notify, kind="notify") is False
        assert store.size == 1
        assert await ws.send_event(mapper.map(parser.parse_notify_item(comment_notify))) is False
    finally:
        await ws.close()
        await client.aclose()


@pytest.mark.asyncio
async def test_priming_only_pushes_new(tmp_config, comment_notify, mention_notify, like_notify, conversation, tmp_path):
    """默认启动：存量通知只记录不推送，新通知才派发（prime_on_start）。"""
    received: list[dict] = []
    connected = asyncio.Event()

    async def ws_handler(conn):
        connected.set()
        async for msg in conn:
            received.append(json.loads(msg))

    server = await serve(ws_handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    state = {"new_item": False}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/notify/count":
            return _envelope({})
        if path == "/v1/notify/get":
            ntype = int(request.url.params.get("type", 0))
            by_type = {1: [like_notify], 2: [comment_notify], 3: [mention_notify]}
            items = list(by_type.get(ntype, []))
            if state["new_item"] and ntype == 2:
                new = dict(comment_notify)
                new["id"] = 999999
                new["notify_params"] = dict(comment_notify["notify_params"])
                new["notify_params"]["comment_id"] = 555999
                new["notify_params"]["text"] = "新评论"
                items.insert(0, new)
            return _envelope(items)
        if path == "/v1/message/list":
            return _envelope([conversation])
        return _envelope(None)

    transport = httpx.MockTransport(handler)
    client = MfunsClient(transport=transport)
    ws = OneBotWebSocket(url=f"ws://127.0.0.1:{port}/ws", reconnect_interval=0.5, reconnect_max_interval=1.0)
    parser = NotificationParser()
    mapper = NotificationMapper(self_id=10001)
    store = SeenStore(path=tmp_path / "seen.json")
    dispatcher = NotificationDispatcher(parser, mapper, ws, store)
    receiver = NotifyReceiver(client, dispatcher, interval=0.5, page_size=20, prime_on_start=True)
    try:
        await ws.connect()
        await asyncio.wait_for(connected.wait(), 3.0)
        # 1) 初始化：记录存量，不推送
        primed = await receiver._prime()
        assert primed == 4
        assert store.is_primed is False          # 未标记前不视为完成
        dispatcher.mark_primed()
        assert store.is_primed is True
        assert len(received) == 0                # 存量全部未推送

        # 2) 存量轮询：全部去重，0 派发
        assert await receiver._poll_once() == 0
        assert len(received) == 0

        # 3) 出现新通知 → 仅派发新的一条
        state["new_item"] = True
        assert await receiver._poll_once() == 1
        assert len(received) == 1
        assert received[0]["message_id"] == 555999
        assert received[0]["raw_message"] == "新评论"
    finally:
        await receiver.stop()
        await ws.close()
        await client.aclose()
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_priming_skipped_when_disabled(tmp_config, comment_notify, tmp_path):
    """prime_on_start=False 时保留旧行为：存量也推送。"""
    ws = OneBotWebSocket(url="ws://127.0.0.1:59996/ws")
    parser = NotificationParser()
    mapper = NotificationMapper(self_id=10001)
    store = SeenStore(path=tmp_path / "seen.json")
    dispatcher = NotificationDispatcher(parser, mapper, ws, store)
    receiver = NotifyReceiver(client=None, dispatcher=dispatcher, prime_on_start=False)
    try:
        assert receiver._prime_on_start is False
        # 手动 prime 仍可用，但默认轮询不会触发
        assert dispatcher.prime_item(comment_notify, kind="notify") is True
        assert store.size == 1
    finally:
        await ws.close()


@pytest.mark.asyncio
async def test_action_handler_reply(tmp_config, tmp_path):
    """AstrBot 的 send_private_msg API → 桥接回传 Mfuns（form 发送）。"""
    sent = {}

    def mfuns_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/message/send":
            sent["api"] = "message_send"
            sent["to_uid"] = request.url.params.get("to_uid")
            sent["body"] = request.read().decode()
            return _envelope({"id": 1})
        if request.url.path == "/v1/media/upload_image":
            sent["api"] = "upload_image"
            return _envelope({"file": {"file_path": "/static/pm.jpg"}})
        if request.url.host in ("x", "img.example.com"):
            return httpx.Response(200, content=b"\x89PNG\r\n\x1a\nimg")
        return _envelope(None)

    client = MfunsClient(transport=httpx.MockTransport(mfuns_handler))
    app = BridgeApp()
    app._client = client  # 只测 _handle_action 本身，不跑 _build

    result = await app._handle_action(
        {
            "action": "send_private_msg",
            "params": {
                "user_id": 38461,
                "message": [
                    {"type": "reply", "data": {"id": "2509316528"}},
                    {"type": "text", "data": {"text": "看得到哦"}},
                ],
            },
            "echo": {"seq": 7},
        }
    )
    assert result["status"] == "ok"
    assert result["echo"] == {"seq": 7}
    assert result["data"]["message_id"]
    assert sent["body"] is not None
    assert "to_uid=38461" in sent["body"]

    # 不支持的 API → 快速失败
    bad = await app._handle_action({"action": "get_friend_list", "params": {}, "echo": {"seq": 8}})
    assert bad["status"] == "failed"
    assert bad["echo"] == {"seq": 8}

    # 空消息 → 失败
    empty = await app._handle_action(
        {"action": "send_private_msg", "params": {"user_id": 1, "message": []}, "echo": {"seq": 9}}
    )
    assert empty["status"] == "failed"

    # 私信带图：http 图片 → 上传 → msg 为含图片 insert 的 Quill JSON
    import urllib.parse as up

    sent.clear()
    img_msg = await app._handle_action(
        {
            "action": "send_private_msg",
            "params": {
                "user_id": 38461,
                "message": [
                    {"type": "text", "data": {"text": "看看"}},
                    {"type": "image", "data": {"url": "https://img.example.com/p.png"}},
                ],
            },
            "echo": {"seq": 10},
        }
    )
    assert img_msg["status"] == "ok"
    assert sent["api"] == "message_send"
    pm = json.loads(up.unquote_plus(sent["body"].split("msg=", 1)[1]))
    assert pm["ops"][0]["insert"] == "看看\n"
    assert pm["ops"][1]["insert"] == {"image": "/static/pm.jpg"}

    # 私信仅图片：Quill 仅含图片 insert
    sent.clear()
    only_img = await app._handle_action(
        {
            "action": "send_private_msg",
            "params": {
                "user_id": 38461,
                "message": [{"type": "image", "data": {"file": "base64://aGVsbG8="}}],
            },
            "echo": {"seq": 11},
        }
    )
    assert only_img["status"] == "ok"
    assert sent["api"] == "message_send"

    await client.aclose()


@pytest.mark.asyncio
async def test_action_handler_comment_reply(tmp_config, tmp_path):
    """AstrBot 的 send_group_msg API → 评论回复（create_reply / create 兜底）。"""
    sent = {}

    def mfuns_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/article/get":
            return _envelope({"article": {"comment_area_id": 888}})
        if request.url.path == "/v1/comment/create":
            sent["api"] = "create"
            sent["body"] = request.read().decode()
            return _envelope({"floor_num": 3, "id": 999})
        if request.url.path == "/v1/comment/create_reply":
            sent["api"] = "create_reply"
            sent["body"] = request.read().decode()
            return _envelope(None)
        if request.url.path == "/v1/message/send":
            sent["api"] = "message_send"
            sent["body"] = request.read().decode()
            return _envelope({"id": 1})
        if request.url.path == "/v1/media/upload_image":
            sent["api"] = "upload_image"
            return _envelope({"file": {"file_path": "/static/abc123.jpg"}})
        if request.url.host in ("x", "img.example.com"):  # 外部图片下载
            return httpx.Response(200, content=b"\x89PNG\r\n\x1a\nimg")
        return _envelope(None)

    client = MfunsClient(transport=httpx.MockTransport(mfuns_handler))
    app = BridgeApp()
    app._client = client

    # 1) 无评论上下文 → 回退为楼层评论（create）
    result = await app._handle_action(
        {
            "action": "send_group_msg",
            "params": {
                "group_id": 122777,
                "message": [{"type": "text", "data": {"text": "谢谢支持"}}],
            },
            "echo": {"seq": 7},
        }
    )
    assert result["status"] == "ok"
    assert result["echo"] == {"seq": 7}
    assert result["data"]["message_id"]
    assert sent["api"] == "create"
    body = json.loads(sent["body"])
    assert body["area_id"] == 888
    assert body["html"] == 1
    assert "谢谢支持" in body["content"]

    # 2) 记录评论上下文（模拟收到评论通知）→ 用 create_reply 回复具体评论
    app._comment_ctx[122777] = 1216957
    sent.clear()
    r2 = await app._handle_action(
        {
            "action": "send_group_msg",
            "params": {"group_id": 122777, "message": "收到！"},
            "echo": {"seq": 8},
        }
    )
    assert r2["status"] == "ok"
    assert sent["api"] == "create_reply"
    rbody = json.loads(sent["body"])
    assert rbody["comment_id"] == 1216957
    assert "收到" in rbody["content"]

    # 3) 原评论已删除（create_reply 失败）→ 回退为楼层评论（create）
    def fail_reply(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/comment/create_reply":
            return httpx.Response(200, json={"code": 404, "msg": "评论不存在", "data": None})
        if request.url.path == "/v1/article/get":
            return _envelope({"article": {"comment_area_id": 888}})
        if request.url.path == "/v1/comment/create":
            sent["api"] = "create"
            sent["body"] = request.read().decode()
            return _envelope({"floor_num": 5, "id": 1000})
        return _envelope(None)

    client2 = MfunsClient(transport=httpx.MockTransport(fail_reply))
    app._client = client2
    sent.clear()
    r3 = await app._handle_action(
        {"action": "send_group_msg", "params": {"group_id": 122777, "message": "兜底"}, "echo": {"seq": 9}}
    )
    assert r3["status"] == "ok"
    assert sent["api"] == "create"

    # 4) send_msg（group 语义）同样走评论回复
    app._client = client
    sent.clear()
    r4 = await app._handle_action(
        {
            "action": "send_msg",
            "params": {"message_type": "group", "group_id": 122777, "message": "好的"},
            "echo": {"seq": 10},
        }
    )
    assert r4["status"] == "ok"
    assert sent["api"] == "create_reply"

    # 5) send_msg（private 语义）走私信
    sent.clear()
    r5 = await app._handle_action(
        {
            "action": "send_msg",
            "params": {"message_type": "private", "user_id": 38461, "message": "私信"},
            "echo": {"seq": 11},
        }
    )
    assert r5["status"] == "ok"
    assert sent["api"] == "message_send"

    # 6) 缺少 group_id → 失败
    bad = await app._handle_action(
        {"action": "send_group_msg", "params": {"message": "hi"}, "echo": {"seq": 12}}
    )
    assert bad["status"] == "failed"

    # 7) AstrBot 回传 reply 段（含评论 ID）+ 可上传图片 → create_reply 仅文本，改发楼层评论带图
    app._client = client
    sent.clear()
    r7 = await app._handle_action(
        {
            "action": "send_group_msg",
            "params": {
                "group_id": 122777,
                "message": [
                    {"type": "reply", "data": {"id": "2299391"}},
                    {"type": "text", "data": {"text": "收到啦"}},
                    {"type": "image", "data": {"url": "https://x/a.png"}},
                ],
            },
            "echo": {"seq": 13},
        }
    )
    assert r7["status"] == "ok"
    assert sent["api"] == "create"
    rb = json.loads(sent["body"])
    assert rb["area_id"] == 888
    assert "收到啦" in rb["content"]
    assert json.loads(rb["images"]) == ["/static/abc123.jpg"]

    # 7b) reply 段 + 本地 file:// 图片（跨机不可读）→ 楼层评论，图片忽略但文本正常发布
    sent.clear()
    r7b = await app._handle_action(
        {
            "action": "send_group_msg",
            "params": {
                "group_id": 122777,
                "message": [
                    {"type": "reply", "data": {"id": "2299391"}},
                    {"type": "text", "data": {"text": "带本地图"}},
                    {"type": "image", "data": {"file": "file:///no/such/meme.png"}},
                ],
            },
            "echo": {"seq": 15},
        }
    )
    assert r7b["status"] == "ok"
    assert sent["api"] == "create"
    assert "images" not in json.loads(sent["body"])

    # 7c) 仅图片无文本的楼层评论（空文本不再被拦截）
    sent.clear()
    r7c = await app._handle_action(
        {
            "action": "send_group_msg",
            "params": {
                "group_id": 122777,
                "message": [{"type": "image", "data": {"url": "https://x/a.png"}}],
            },
            "echo": {"seq": 16},
        }
    )
    assert r7c["status"] == "ok"
    assert sent["api"] == "create"

    # 8) 无 reply 段 + 无上下文 + http 图片 → 下载上传 → 楼层评论带 /static/ 图片路径
    app._comment_ctx.pop(122777, None)
    sent.clear()
    r8 = await app._handle_action(
        {
            "action": "send_group_msg",
            "params": {
                "group_id": 122777,
                "message": [
                    {"type": "text", "data": {"text": "带图"}},
                    {"type": "image", "data": {"url": "https://x/a.png"}},
                ],
            },
            "echo": {"seq": 14},
        }
    )
    assert r8["status"] == "ok"
    assert sent["api"] == "create"
    cb = json.loads(sent["body"])
    assert cb["area_id"] == 888
    assert json.loads(cb["images"]) == ["/static/abc123.jpg"]

    # 9) 本地 file:// 图片（跨机不可读）→ 忽略该图，评论仍正常发布
    sent.clear()
    r9 = await app._handle_action(
        {
            "action": "send_group_msg",
            "params": {
                "group_id": 122777,
                "message": [
                    {"type": "text", "data": {"text": "带本地图"}},
                    {"type": "image", "data": {"file": "file:///no/such/meme.png"}},
                ],
            },
            "echo": {"seq": 15},
        }
    )
    assert r9["status"] == "ok"
    assert sent["api"] == "create"
    cb9 = json.loads(sent["body"])
    assert "images" not in cb9

    await client.aclose()
    await client2.aclose()


@pytest.mark.asyncio
async def test_action_handler_mention_reply(tmp_config, tmp_path):
    """提及（@）回复：message_id=评论 ID，回传 Reply id 直接命中真实评论。

    实测提及通知（notify_type=3, type="评论回复@"）的 content_id 是评论 ID 而非
    资源 ID；桥接把评论 ID 作为 message_id，AstrBot 回传后 create_reply 可命中。
    create_reply 失败（评论已删）时回退楼层评论：group_id 实为评论 ID，需经
    /v1/comment/get 反查 comment_area_id 再发楼层评论。
    """
    sent = {}

    def mfuns_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/comment/create_reply":
            if request.url.params.get("debug") is None:
                sent["api"] = "create_reply"
                sent["body"] = request.read().decode()
            return _envelope(None)
        if path == "/v1/comment/get":
            cid = int(request.url.params.get("id", 0))
            if cid in (1217451, 1215365):
                return _envelope({"comment": {"id": cid, "comment_area_id": 285205}})
            return httpx.Response(200, json={"code": 404, "msg": "评论不存在", "data": None})
        if path == "/v1/comment/create":
            sent["api"] = "create"
            sent["body"] = request.read().decode()
            return _envelope({"id": 1001})
        if path in ("/v1/article/get", "/v1/video/get", "/v1/feeds/get"):
            return httpx.Response(200, json={"code": 404, "msg": "没有找到", "data": None})
        return _envelope(None)

    client = MfunsClient(transport=httpx.MockTransport(mfuns_handler))
    app = BridgeApp()
    app._client = client

    # 1) 提及回复主路径：Reply id = 评论 ID → create_reply 成功
    r1 = await app._handle_action(
        {
            "action": "send_group_msg",
            "params": {
                "group_id": 1217451,
                "message": [
                    {"type": "reply", "data": {"id": "1217451"}},
                    {"type": "text", "data": {"text": "最喜欢的是微风与少年那条"}},
                ],
            },
            "echo": {"seq": 60},
        }
    )
    assert r1["status"] == "ok"
    assert sent["api"] == "create_reply"
    rb1 = json.loads(sent["body"])
    assert rb1["comment_id"] == 1217451

    # 2) 评论被删：create_reply 404 → 回退楼层评论，反查评论评论区后发表
    def fail_reply_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/comment/create_reply":
            return httpx.Response(200, json={"code": 404, "msg": "评论不存在", "data": None})
        if path == "/v1/comment/get":
            cid = int(request.url.params.get("id", 0))
            if cid in (1217451, 1215365):
                return _envelope({"comment": {"id": cid, "comment_area_id": 285205}})
            return httpx.Response(200, json={"code": 404, "msg": "评论不存在", "data": None})
        if path == "/v1/comment/create":
            sent["api"] = "create"
            sent["body"] = request.read().decode()
            return _envelope({"id": 1002})
        if path in ("/v1/article/get", "/v1/video/get", "/v1/feeds/get"):
            return httpx.Response(200, json={"code": 404, "msg": "没有找到", "data": None})
        return _envelope(None)

    client2 = MfunsClient(transport=httpx.MockTransport(fail_reply_handler))
    app._client = client2
    sent.clear()
    r2 = await app._handle_action(
        {
            "action": "send_group_msg",
            "params": {
                "group_id": 1217451,
                "message": [
                    {"type": "reply", "data": {"id": "1217451"}},
                    {"type": "text", "data": {"text": "评论没了就发楼层"}},
                ],
            },
            "echo": {"seq": 61},
        }
    )
    assert r2["status"] == "ok"
    assert sent["api"] == "create"
    cb2 = json.loads(sent["body"])
    assert cb2["area_id"] == 285205

    await client.aclose()
    await client2.aclose()
