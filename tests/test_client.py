"""MfunsClient 单元测试（MockTransport）。"""

import json

import httpx
import pytest

from mfuns_onebot import config
from mfuns_onebot.client import MfunsClient, MfunsError


def _envelope(data, code=1, msg=""):
    return httpx.Response(200, json={"code": code, "msg": msg, "data": data})


async def test_envelope_unwrap(tmp_config):
    def handler(request):
        return _envelope({"like": 3, "comment": 1})

    client = MfunsClient(transport=httpx.MockTransport(handler))
    data = await client.get("/v1/notify/count")
    assert data == {"like": 3, "comment": 1}


async def test_business_error_raises(tmp_config):
    def handler(request):
        return _envelope(None, code=10001, msg="参数无效")

    client = MfunsClient(transport=httpx.MockTransport(handler))
    with pytest.raises(MfunsError) as exc:
        await client.get("/v1/notify/count")
    assert exc.value.code == 10001


async def test_non_json_response_raises(tmp_config):
    def handler(request):
        return httpx.Response(200, text="<html>waf</html>")

    client = MfunsClient(transport=httpx.MockTransport(handler))
    with pytest.raises(MfunsError):
        await client.get("/v1/notify/count")


async def test_auto_login_and_401_retry(tmp_path, monkeypatch):
    """token 失效（401）→ 自动账密登录 → 重试成功，token 回写配置。"""
    cfg = {
        "base_url": "https://api.mfuns.net",
        "account": {"account": "u1", "password": "p1", "token": "expired-token", "user_id": None},
    }
    path = tmp_path / "config.json"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    config.set_config_path(path)

    calls: list[str] = []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path == "/v1/auth/login":
            return _envelope({"access_token": "fresh-token"})
        if request.url.path == "/v1/notify/count":
            if request.headers.get("Authorization") == "fresh-token":
                return _envelope({"like": 1})
            return _envelope(None, code=401, msg="unauthorized")
        return _envelope(None)

    client = MfunsClient(transport=httpx.MockTransport(handler))
    data = await client.get("/v1/notify/count")
    assert data == {"like": 1}
    assert calls == ["/v1/notify/count", "/v1/auth/login", "/v1/notify/count"]
    assert calls.count("/v1/auth/login") == 1
    # token 已回写配置
    assert config.get_account()["token"] == "fresh-token"
    config.set_config_path(None)


async def test_login_failure_no_password(tmp_path):
    """未配置账密且无 token → 明确报错（不发起网络请求）。"""
    cfg = {
        "base_url": "https://api.mfuns.net",
        "account": {"account": "", "password": "", "token": "", "user_id": None},
    }
    path = tmp_path / "config.json"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    config.set_config_path(path)

    def handler(request):
        raise AssertionError("不应发起请求")

    client = MfunsClient(transport=httpx.MockTransport(handler))
    with pytest.raises(MfunsError) as exc:
        await client.get("/v1/notify/count")
    assert "未配置 Mfuns 登录凭据" in exc.value.msg
    config.set_config_path(None)


async def test_login_failure_with_password(tmp_path):
    """配置了账密但登录失败 → 报错且不无限重试。"""
    cfg = {
        "base_url": "https://api.mfuns.net",
        "account": {"account": "u1", "password": "p1", "token": ""},
    }
    path = tmp_path / "config.json"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    config.set_config_path(path)

    def handler(request):
        if request.url.path == "/v1/auth/login":
            return _envelope(None, code=0, msg="账号或密码错误")
        return _envelope(None)

    client = MfunsClient(transport=httpx.MockTransport(handler))
    with pytest.raises(MfunsError) as exc:
        await client.get("/v1/notify/count")
    assert "登录失败" in exc.value.msg
    config.set_config_path(None)


async def test_send_private_message_form(tmp_config):
    """send_private_message 必须用 form 编码（to_uid + msg）。"""
    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        seen["content_type"] = request.headers.get("content-type", "")
        seen["body"] = request.read().decode()
        return _envelope({"id": 1})

    client = MfunsClient(transport=httpx.MockTransport(handler))
    mid = await client.send_private_message(38461, "你好")
    assert mid
    assert seen["path"] == "/v1/message/send"
    assert seen["content_type"].startswith("application/x-www-form-urlencoded")
    assert "to_uid=38461" in seen["body"]
    assert "msg=%E4%BD%A0%E5%A5%BD" in seen["body"]  # 你好 UTF-8 编码


async def test_send_private_message_with_images(tmp_config):
    """私信带图：msg 传 Quill JSON，图片 insert 用媒体库相对路径。"""
    seen = {}

    def handler(request):
        assert request.url.path == "/v1/message/send"
        seen["body"] = request.read().decode()
        return _envelope({"id": 1})

    client = MfunsClient(transport=httpx.MockTransport(handler))
    mid = await client.send_private_message(
        38461, "看这张图", images=["/static/a.jpg", "/static/b.png"]
    )
    assert mid
    assert "to_uid=38461" in seen["body"]
    body = seen["body"]
    # msg= 是 Quill JSON 的 URL 编码形式
    msg_encoded = body.split("msg=", 1)[1]
    from urllib.parse import unquote_plus
    msg = unquote_plus(msg_encoded)
    data = json.loads(msg)
    ops = data["ops"]
    assert ops[0]["insert"] == "看这张图\n"
    assert ops[1]["insert"] == {"image": "/static/a.jpg"}
    assert ops[3]["insert"] == {"image": "/static/b.png"}


async def test_send_private_message_image_only(tmp_config):
    """私信仅图片（无文本）：Quill 仅含图片 insert。"""
    seen = {}

    def handler(request):
        seen["body"] = request.read().decode()
        return _envelope({"id": 1})

    client = MfunsClient(transport=httpx.MockTransport(handler))
    await client.send_private_message(38461, "", images=["/static/a.jpg"])
    from urllib.parse import unquote_plus
    msg = unquote_plus(seen["body"].split("msg=", 1)[1])
    ops = json.loads(msg)["ops"]
    assert ops[0]["insert"] == {"image": "/static/a.jpg"}


async def test_send_comment_area_resolution(tmp_config):
    """评论回复：解析 comment_area_id + POST /v1/comment/create（JSON + Quill）。"""
    calls: list[str] = []
    seen = {}

    def handler(request):
        calls.append(request.url.path)
        if request.url.path == "/v1/article/get":
            return _envelope({"article": {"comment_area_id": 888}})
        if request.url.path == "/v1/comment/create":
            seen["content_type"] = request.headers.get("content-type", "")
            seen["body"] = request.read().decode()
            return _envelope({"floor_num": 3, "id": 999})
        return _envelope(None)

    client = MfunsClient(transport=httpx.MockTransport(handler))
    area_id = await client.resolve_comment_area_id(122777)
    assert area_id == 888
    mid = await client.send_comment(area_id, "你好")
    assert mid == "c888-2"
    assert calls == ["/v1/article/get", "/v1/comment/create"]
    assert seen["content_type"].startswith("application/json")
    body = json.loads(seen["body"])
    assert body["area_id"] == 888
    assert body["html"] == 1
    assert "你好" in body["content"]


async def test_resolve_comment_area_id_probe_fallback(tmp_config):
    """未知类型时依次探测 article/video/feed，命中即返回。"""
    calls: list[str] = []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path == "/v1/article/get":
            return _envelope(None, code=0, msg="文章不存在")
        if request.url.path == "/v1/video/get":
            return _envelope({"comment_area_id": 555})
        return _envelope(None)

    client = MfunsClient(transport=httpx.MockTransport(handler))
    assert await client.resolve_comment_area_id(777) == 555
    assert calls == ["/v1/article/get", "/v1/video/get"]


async def test_resolve_comment_area_id_with_hint(tmp_config):
    """指定资源类型时只查对应接口。"""
    calls: list[str] = []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path == "/v1/feeds/get":
            return _envelope({"comment_area_id": 321})
        return _envelope(None)

    client = MfunsClient(transport=httpx.MockTransport(handler))
    assert await client.resolve_comment_area_id(999, resource_type="feed") == 321
    assert calls == ["/v1/feeds/get"]


async def test_send_comment_missing_area(tmp_config):
    """资源没有评论区 → 明确报错。"""
    def handler(request):
        if request.url.path == "/v1/article/get":
            return _envelope({"article": {}})
        return _envelope(None)

    client = MfunsClient(transport=httpx.MockTransport(handler))
    with pytest.raises(MfunsError) as exc:
        await client.resolve_comment_area_id(1, resource_type="article")
    assert "没有评论区" in exc.value.msg


async def test_reply_comment_create_reply(tmp_config):
    """回复评论：POST /v1/comment/create_reply（JSON + Quill）。"""
    seen = {}

    def handler(request):
        assert request.url.path == "/v1/comment/create_reply"
        seen["content_type"] = request.headers.get("content-type", "")
        seen["body"] = request.read().decode()
        return _envelope(None)

    client = MfunsClient(transport=httpx.MockTransport(handler))
    mid = await client.reply_comment(1216957, "谢谢支持")
    assert mid == "r1216957-4"
    assert seen["content_type"].startswith("application/json")
    body = json.loads(seen["body"])
    assert body["comment_id"] == 1216957
    assert "谢谢支持" in body["content"]


async def test_send_comment_with_images(tmp_config):
    """楼层评论带图片路径 → images 字段（JSON 字符串数组）。"""
    seen = {}

    def handler(request):
        assert request.url.path == "/v1/comment/create"
        seen["body"] = request.read().decode()
        return _envelope({"floor_num": 3, "id": 999})

    client = MfunsClient(transport=httpx.MockTransport(handler))
    mid = await client.send_comment(888, "配图", images=["/static/a.jpg", "/static/b.png"])
    assert mid == "c888-2"
    body = json.loads(seen["body"])
    assert body["area_id"] == 888
    assert json.loads(body["images"]) == ["/static/a.jpg", "/static/b.png"]


async def test_upload_image_multipart(tmp_config):
    """上传图片：multipart file 字段 → 返回 file.file_path。"""
    seen = {}

    def handler(request):
        assert request.url.path == "/v1/media/upload_image"
        seen["content_type"] = request.headers.get("content-type", "")
        seen["body"] = request.read()
        return _envelope({"file": {"file_path": "/static/abc123.jpg"}})

    client = MfunsClient(transport=httpx.MockTransport(handler))
    path = await client.upload_image(b"fake-png", "cat.png")
    assert path == "/static/abc123.jpg"
    assert seen["content_type"].startswith("multipart/form-data")
    assert b"cat.png" in seen["body"]
    assert b"fake-png" in seen["body"]


async def test_upload_image_ref_base64(tmp_config):
    """base64:// 图片数据 → 解码后上传（PNG 魔数推断扩展名）。"""
    seen = {}

    def handler(request):
        assert request.url.path == "/v1/media/upload_image"
        seen["body"] = request.read()
        return _envelope({"file": {"file_path": "/static/b64.png"}})

    import base64

    png = b"\x89PNG\r\n\x1a\nfake"
    client = MfunsClient(transport=httpx.MockTransport(handler))
    path = await client.upload_image_ref("base64://" + base64.b64encode(png).decode())
    assert path == "/static/b64.png"
    assert b"comment_" in seen["body"]
    assert b".png" in seen["body"]
    assert png in seen["body"]


async def test_upload_image_ref_url(tmp_config):
    """http(s) 外链 → 先下载再上传（外链不能直传媒体库）。"""
    calls: list[str] = []

    def handler(request):
        calls.append(str(request.url))
        if str(request.url).startswith("http://img.example.com/"):
            return httpx.Response(200, content=b"\x89PNG\r\n\x1a\nimg")
        if request.url.path == "/v1/media/upload_image":
            return _envelope({"file": {"file_path": "/static/dl.jpg"}})
        return _envelope(None)

    client = MfunsClient(transport=httpx.MockTransport(handler))
    path = await client.upload_image_ref("http://img.example.com/a.jpg")
    assert path == "/static/dl.jpg"
    assert len(calls) == 2
    assert calls[0] == "http://img.example.com/a.jpg"


async def test_upload_image_ref_local(tmp_config, tmp_path):
    """本地图片路径 → 直接读字节上传。"""
    img = tmp_path / "pic.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\nlocal")
    seen = {}

    def handler(request):
        assert request.url.path == "/v1/media/upload_image"
        seen["body"] = request.read()
        return _envelope({"file": {"file_path": "/static/local.png"}})

    client = MfunsClient(transport=httpx.MockTransport(handler))
    path = await client.upload_image_ref(str(img))
    assert path == "/static/local.png"
    assert b"local" in seen["body"]


async def test_upload_image_ref_missing_local(tmp_config):
    """本地图片不存在 → 明确报错（由上层忽略该图）。"""
    client = MfunsClient(transport=httpx.MockTransport(lambda r: _envelope(None)))
    with pytest.raises(MfunsError) as exc:
        await client.upload_image_ref("file:///no/such/file.png")
    assert "本地图片不可读" in exc.value.msg


