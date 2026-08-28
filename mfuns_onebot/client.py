"""Mfuns API 异步客户端（轮询用）：统一信封解包、自动登录、401 重试、5 QPS 限速。

接口约定与 Mfuns MCP 项目一致：
- 统一信封 {code, msg, data}，code == 1 成功
- Authorization 请求头直接携带 token（无 Bearer 前缀）
- token 失效返回 401，自动账密登录后重试一次
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import mimetypes
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from urllib.request import url2pathname

import httpx

from . import config

logger = logging.getLogger(__name__)

RATE_MIN_INTERVAL = 0.25  # API 限制 5 QPS，全局节流

# 本地图片读取超时（秒）：桥接可能跨机访问 AstrBot 的本地文件路径，
# 慢盘 / 卡死的网络挂载点会让同步 read 无限阻塞并拖死整个事件循环
# （表现为 AstrBot 端 WebSocket API 调用超时），必须放到线程并限时。
LOCAL_READ_TIMEOUT = 30.0

# WAF 会拦截无浏览器 UA 的请求（实测返回 403），且 UA 必须完整真实
# （真实 Chrome 固定为 major.minor.build.patch，如 126.0.0.0，缺段会被风控）
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
    " (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

# 图片 MIME 映射（与 Mfuns_Flutter 的 _mimeTypeFor 一致）
_MIME_BY_EXT = {
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".svg": "image/svg+xml",
}

_USER_ID_RE = re.compile(r"&id&(\d+)")


class MfunsError(Exception):
    """携带 Mfuns 业务错误码的异常。"""

    def __init__(self, code: int, msg: str):
        super().__init__(f"[{code}] {msg}")
        self.code = code
        self.msg = msg


def _decode_user_id(token: str) -> int | None:
    """从登录 token 的 Base64 内容中解析用户 ID（格式: ...&id&17627&...）。"""
    try:
        raw = base64.b64decode(token + "=" * (-len(token) % 4))
        m = _USER_ID_RE.search(raw.decode("utf-8", errors="ignore"))
        return int(m.group(1)) if m else None
    except Exception:
        return None


class MfunsClient:
    """桥接账号的 API 客户端（单账号：token 或账密自动登录）。"""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.base_url = config.get_base_url()
        self._account = config.get_account()
        self._token = self._account.get("token") or ""
        self._http = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=30.0,
            transport=transport,
            # UA 作为客户端默认头：所有请求（含外链图片下载）无条件携带真实 UA，
            # 防止任何路径漏带触发 WAF 风控
            headers={"User-Agent": USER_AGENT},
        )
        self._login_lock = asyncio.Lock()
        self._last_ts = 0.0

    @property
    def account_name(self) -> str:
        return self._account.get("user_name") or self._account.get("account") or "?"

    @property
    def user_id(self) -> int:
        """当前账号 user_id（配置优先，其次从 token 解码）。"""
        uid = self._account.get("user_id")
        if uid:
            return int(uid)
        return _decode_user_id(self._token) or 0

    async def aclose(self) -> None:
        await self._http.aclose()

    def _headers(self) -> dict:
        h = {"User-Agent": USER_AGENT}
        if self._token:
            h["Authorization"] = self._token
        return h

    async def _throttle(self) -> None:
        now = time.monotonic()
        wait = RATE_MIN_INTERVAL - (now - self._last_ts)
        if wait > 0:
            await asyncio.sleep(wait)
        self._last_ts = time.monotonic()

    async def login(self) -> str:
        """账密登录，成功后回写 token 与 user_id。"""
        account, password = self._account.get("account") or "", self._account.get("password") or ""
        if not account or not password:
            raise MfunsError(
                401,
                "未配置账号密码（account / password），无法自动登录",
            )
        await self._throttle()
        resp = await self._http.post(
            "/v1/auth/login",
            data={"account": account, "password": password},
            headers=self._headers(),
        )
        try:
            body = resp.json()
        except ValueError:
            raise MfunsError(-1, f"登录接口响应异常 HTTP {resp.status_code}")
        if body.get("code") != 1:
            raise MfunsError(body.get("code") or -1, f"登录失败: {body.get('msg', '')}")
        token = (body.get("data") or {}).get("access_token")
        if not token:
            raise MfunsError(-1, "登录成功但未返回 access_token")
        self._token = token
        uid = _decode_user_id(token)
        config.save_token(token, uid)
        logger.info("Mfuns 登录成功，token 已回写配置（user_id=%s）", uid)
        return token

    async def request(
        self,
        method: str,
        path: str,
        params: dict | None = None,
        form: dict | None = None,
        json_body: dict | None = None,
        files: dict | None = None,
        retry: bool = True,
    ) -> Any:
        """发送请求并解包统一信封（code==1 返回 data）。

        token 失效（401）且配置了账密时自动登录重试一次。
        """
        if not self._token and self._account.get("password"):
            async with self._login_lock:
                if not self._token and self._account.get("password"):
                    await self.login()
        if not self._token:
            raise MfunsError(
                401,
                "未配置 Mfuns 登录凭据（account.token 或 account.password）",
            )
        await self._throttle()
        resp = await self._http.request(
            method,
            path,
            params=params,
            data=form,
            json=json_body,
            files=files,
            headers=self._headers(),
        )
        try:
            body = resp.json()
        except ValueError:
            raise MfunsError(-1, f"HTTP {resp.status_code}: 响应不是 JSON")
        code = body.get("code")
        if retry and code == 401 and self._account.get("password"):
            logger.info("token 失效或需登录，重新登录")
            async with self._login_lock:
                await self.login()
            return await self.request(
                method,
                path,
                params=params,
                form=form,
                json_body=json_body,
                files=files,
                retry=False,
            )
        if code != 1:
            raise MfunsError(code, body.get("msg") or "请求失败")
        return body.get("data")

    async def get(self, path: str, **params: Any) -> Any:
        return await self.request("GET", path, params=params)

    async def send_private_message(
        self, user_id: int, text: str, images: list[str] | None = None
    ) -> str:
        """发送 Mfuns 私信（文本 + 图片）。

        实测必须 form 编码 + msg 字段（JSON + message 会"发送成功"但内容落空）；
        带图时 msg 传 Quill JSON，图片 insert 用媒体库相对路径
        （{"insert": {"image": "/static/xxx.jpg"}}，与收信解析格式一致）。
        """
        msg: str = text or ""
        if images:
            ops: list[dict] = []
            if text:
                for line in text.split("\n"):
                    ops.append({"insert": line + "\n"})
            for path in images:
                ops.append({"insert": {"image": path}})
                ops.append({"insert": "\n"})
            msg = json.dumps({"ops": ops}, ensure_ascii=False)
        await self.request(
            "POST",
            "/v1/message/send",
            form={"to_uid": int(user_id), "msg": msg},
        )
        return f"m{user_id}-{len(text or '')}"

    # ---- 评论回复 ----

    async def article_area_id(self, article_id: int) -> int:
        """由文章 ID 解析评论区 ID（发评论前必须）。"""
        data = await self.get("/v1/article/get", id=article_id)
        area_id = ((data or {}).get("article") or {}).get("comment_area_id")
        if not area_id:
            raise MfunsError(-1, f"文章 {article_id} 没有评论区")
        return int(area_id)

    async def video_area_id(self, video_id: int) -> int:
        """由视频 ID 解析评论区 ID（发评论前必须）。"""
        data = await self.get("/v1/video/get", id=video_id)
        area_id = (data or {}).get("comment_area_id")
        if not area_id:
            raise MfunsError(-1, f"视频 {video_id} 没有评论区")
        return int(area_id)

    async def feed_area_id(self, feed_id: int) -> int:
        """由动态 ID 解析评论区 ID（发评论前必须）。"""
        data = await self.get("/v1/feeds/get", id=feed_id)
        area_id = (data or {}).get("comment_area_id")
        if not area_id:
            raise MfunsError(-1, f"动态 {feed_id} 没有评论区")
        return int(area_id)

    async def comment_area_id(self, resource_type: str, resource_id: int) -> int:
        """按资源类型解析评论区 ID（article / video / feed）。"""
        if resource_type == "article":
            return await self.article_area_id(resource_id)
        if resource_type == "video":
            return await self.video_area_id(resource_id)
        if resource_type == "feed":
            return await self.feed_area_id(resource_id)
        raise MfunsError(-1, f"未知资源类型: {resource_type}")

    async def resolve_comment_area_id(
        self, resource_id: int, resource_type: str | None = None
    ) -> int:
        """由资源 ID 解析评论区 ID；未知类型时依次探测 article/video/feed。"""
        if resource_type:
            return await self.comment_area_id(resource_type, resource_id)
        last_err: MfunsError | None = None
        for rt in ("article", "video", "feed"):
            try:
                return await self.comment_area_id(rt, resource_id)
            except MfunsError as e:
                last_err = e
        raise MfunsError(-1, f"资源 {resource_id} 不存在或没有评论区（{last_err}）")

    async def send_comment(self, area_id: int, text: str, images: list[str] | None = None) -> str:
        """在指定评论区发表评论（楼层评论，images 为用户媒体库 /static/ 路径）。

        与 Mfuns_Flutter 一致：images 必须是用户媒体库相对路径（upload_image 返回值），
        请求体为 JSON 字符串（jsonEncode(images)），正文与图片字段分离。
        """
        payload: dict = {
            "area_id": int(area_id),
            "content": _text_to_quill(text),
            "html": 1,
        }
        if images:
            payload["images"] = json.dumps(images, ensure_ascii=False)
        await self.request("POST", "/v1/comment/create", json_body=payload)
        return f"c{area_id}-{len(text)}"

    async def reply_comment(self, comment_id: int, text: str) -> str:
        """回复指定评论（create_reply）。

        与 Mfuns MCP / Mfuns_Flutter 一致：回复仅文本（Flutter 实现发送 images: "[]"），
        create_reply 不携带图片；create（楼层评论）不会通知被回复者，故回复通知
        触发的纯文本消息必须走此接口。
        注意：带图回复无法走此接口，桥接层会改发楼层评论（见 app._reply_comment）。
        """
        await self.request(
            "POST",
            "/v1/comment/create_reply",
            json_body={
                "comment_id": int(comment_id),
                "content": _text_to_quill(text),
            },
        )
        return f"r{comment_id}-{len(text)}"

    async def get_comment(self, comment_id: int) -> dict:
        """按评论 ID 反查评论详情（含 comment_area_id，供楼层评论回退用）。

        提及通知的 content_id 是评论 ID（实测），当该评论已删除或无法直接回复时，
        用它反查出所属评论区，改发楼层评论。
        """
        data = await self.get("/v1/comment/get", id=int(comment_id))
        comment = (data or {}).get("comment")
        if not comment:
            raise MfunsError(-1, f"评论 {comment_id} 不存在")
        return comment

    async def upload_image(self, data: bytes, filename: str) -> str:
        """上传图片字节到用户媒体库，返回相对路径 /static/xxx.jpg（评论 images 用）。

        与 Mfuns_Flutter 的 /v1/media/upload_image（multipart field=file）一致，
        响应取 file.file_path。
        """
        ext = Path(filename).suffix.lower()
        mime = _MIME_BY_EXT.get(ext) or mimetypes.guess_type(filename)[0] or "image/jpeg"
        media = await self.request(
            "POST",
            "/v1/media/upload_image",
            files={"file": (filename, data, mime)},
        )
        file_path = ((media or {}).get("file") or {}).get("file_path")
        if not file_path:
            raise MfunsError(-1, f"图片上传后未返回 file_path: {media}")
        return str(file_path)

    async def upload_image_ref(self, ref: str) -> str:
        """将 OneBot 图片引用转为平台 /static/ 路径（评论 images / 私信图片共用）。

        支持：
        - http(s) 外链：下载后上传（官方媒体库不接受外链直传）
        - file:// 本地路径 / 普通本地路径：读取字节上传
        - base64:// 数据：解码后上传
        """
        ref = (ref or "").strip()
        if not ref:
            raise MfunsError(-1, "图片引用为空")
        data: bytes
        if ref.startswith("base64://"):
            raw = ref[len("base64://"):]
            data = base64.b64decode(raw + "=" * (-len(raw) % 4))
            filename = f"comment_{int(time.time() * 1000)}{_guess_image_ext(data)}"
        elif ref.startswith(("https://", "http://")):
            data = await self._download_image(ref)
            filename = f"comment_{int(time.time() * 1000)}{_guess_image_ext(data)}"
        else:
            if ref.startswith("file://"):
                local = url2pathname(urlparse(ref).path)
            else:
                local = ref
            try:
                # 同步读文件会阻塞事件循环（卡死的挂载点会一直挂起，导致
                # AstrBot 端 API 超时），放到线程池执行并限时。
                data = await asyncio.wait_for(
                    asyncio.to_thread(_read_file, local), timeout=LOCAL_READ_TIMEOUT
                )
            except asyncio.TimeoutError:
                raise MfunsError(-1, f"本地图片读取超时: {local[:80]}")
            except OSError as e:
                raise MfunsError(-1, f"本地图片不可读: {local}（{e}）")
            filename = Path(local).name or f"comment_{int(time.time() * 1000)}.jpg"
        return await self.upload_image(data, filename)

    async def _download_image(self, url: str) -> bytes:
        """下载外部图片字节（外链无法直传媒体库，需转本地上传）。"""
        try:
            resp = await self._http.get(url, headers={"User-Agent": USER_AGENT})
            resp.raise_for_status()
        except httpx.HTTPError as e:
            raise MfunsError(-1, f"图片下载失败: {url[:80]}（{e}）")
        return resp.content


def _guess_image_ext(data: bytes) -> str:
    """按图片魔数推断扩展名（.png/.gif/.webp/.bmp，未知按 .jpg）。"""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"GIF8"):
        return ".gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return ".webp"
    if data.startswith(b"BM"):
        return ".bmp"
    return ".jpg"


def _read_file(path: str) -> bytes:
    """线程内读取本地文件字节（供 asyncio.to_thread 调用）。"""
    with open(path, "rb") as f:
        return f.read()


def _text_to_quill(text: str) -> str:
    """纯文本 -> Quill JSON 字符串（评论等接口需要，与 Mfuns MCP 一致）。"""
    lines = (text or "").strip().split("\n")
    ops: list[dict] = []
    for line in lines:
        ops.append({"insert": (line.rstrip() + "\n") if line.strip() else "\n"})
    if not ops:
        ops.append({"insert": "\n"})
    return json.dumps({"ops": ops}, ensure_ascii=False)
