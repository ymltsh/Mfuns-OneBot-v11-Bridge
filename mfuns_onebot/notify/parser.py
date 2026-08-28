"""原始 Notify / 私信数据 → 统一 NotifyEvent。

字段依据真实 API 抓包（2026-08-27）：
- /v1/notify/get 条目: content_id/content_type 为资源上下文，user.name 为发送者昵称，
  notify_params {text, count, comment_id, reply_text, comment_is_reply, type}
- /v1/message/list 会话 last_msg: uid(发送者) / data.message(Quill) / msg_id(稳定 ID)

内容解析支持三种来源：
- Quill JSON（私信 message）
- 服务端渲染 HTML（含 <img> 标签）
- 纯文本（notify_params.text，可能内嵌 [表情代码]）
"""

from __future__ import annotations

import hashlib
import html as html_lib
import json
import logging
import re
from typing import Any

from .models import ContentPart, Notification, NotifyEvent, NotifyParams

logger = logging.getLogger(__name__)

# 通知类型：1 收到的赞, 2 收到的评论/回复, 3 @提及（实测与请求 type 一致）
NOTIFY_TYPE_LIKE = 1
NOTIFY_TYPE_COMMENT = 2
NOTIFY_TYPE_MENTION = 3

# Mfuns 资源类型（实测 content_type）：0 文章, 1 视频, 4 动态（与 Mfuns MCP 一致）
RESOURCE_TYPE_MAP = {0: "article", 1: "video", 4: "feed"}

# 平台图片 CDN 域名（/static/ 相对路径前缀；与 Mfuns_Flutter 一致：
# 图片字节在 cdn2.mfuns.net，同路径放 api.mfuns.net 会返回 JSON）
RESOURCE_HOST = "https://cdn2.mfuns.net"

_IMG_TAG_RE = re.compile(r'<img[^>]*src=["\']([^"\']+)["\'][^>]*>', re.I)
_IMG_SPLIT_RE = re.compile(r"(<img[^>]*src=[\"'][^\"']+[\"'][^>]*>)", re.I)
_MD_IMG_RE = re.compile(r"!\[[^\]]*\]\((\s*https?://[^)\s]+)\)")
_TEXT_IMG_RE = re.compile(r"\[图片:\s*(https?://[^\]\s]+)\]")
_IMG_URL_RE = re.compile(r"https?://[^\s<>\"']+\.(?:png|jpe?g|gif|webp|bmp)(?:\?[^\s<>\"']*)?", re.I)
# 私信图片实测以 base64:// 数据内嵌于文本（对方客户端直发）
_BASE64_IMG_RE = re.compile(r"base64://[A-Za-z0-9+/=]+", re.I)
_BLOCK_RE = re.compile(
    r"<(p|div|h[1-6]|li|blockquote|pre|tr|br|/p|/div|/h[1-6]|/li|/blockquote|/pre|/ul|/ol)[^>]*>",
    re.I,
)


def _stable_int(key: str) -> int:
    """字符串 → 稳定非负整数（message_id 兜底用）。"""
    return int(hashlib.md5(key.encode("utf-8")).hexdigest()[:8], 16)


def _normalize_image_url(url: str) -> str:
    url = (url or "").strip()
    if url.startswith("/static/") or url.startswith("/uploads/"):
        return RESOURCE_HOST + url
    return url


def _extract_text_images(text: str) -> tuple[str, list[str]]:
    """从纯文本提取图片（Markdown 图片 / [图片: url] / 裸图片链接 / base64:// 数据）。

    Returns:
        (剩余文本, 图片引用列表)
    """
    images: list[str] = []
    for pattern in (_MD_IMG_RE, _TEXT_IMG_RE):
        matches = list(pattern.finditer(text))
        for m in reversed(matches):
            images.insert(0, _normalize_image_url(m.group(1)))
            text = text[: m.start()] + text[m.end() :]
    for m in reversed(list(_IMG_URL_RE.finditer(text))):
        images.insert(0, _normalize_image_url(m.group(0)))
        text = text[: m.start()] + text[m.end() :]
    for m in reversed(list(_BASE64_IMG_RE.finditer(text))):
        images.insert(0, m.group(0))
        text = text[: m.start()] + text[m.end() :]
    text = re.sub(r"[ \t]{2,}", " ", text)
    return text.strip(), images


def text_to_parts(text: str) -> list[ContentPart]:
    """纯文本 → 内容片段（识别内嵌图片）。"""
    cleaned, images = _extract_text_images(text or "")
    parts: list[ContentPart] = []
    if cleaned:
        parts.append(ContentPart(type="text", text=cleaned))
    for url in images:
        parts.append(ContentPart(type="image", url=url))
    return parts


def html_to_parts(raw: str) -> list[ContentPart]:
    """服务端渲染 HTML → 内容片段（<img> 转 image 段，其余转文本）。"""
    if not raw:
        return []
    parts: list[ContentPart] = []
    for token in _IMG_SPLIT_RE.split(raw):
        m = _IMG_TAG_RE.search(token)
        if m:
            parts.append(ContentPart(type="image", url=_normalize_image_url(m.group(1))))
            continue
        s = _BLOCK_RE.sub("\n", token)
        s = re.sub(r"<[^>]+>", "", s)
        s = html_lib.unescape(s)
        s = re.sub(r"[ \t]+\n", "\n", s)
        s = re.sub(r"\n{3,}", "\n\n", s).strip()
        if s:
            parts.append(ContentPart(type="text", text=s))
    return parts


def quill_to_parts(raw: str) -> list[ContentPart]:
    """Quill JSON 字符串 → 内容片段（str insert 转文本，{image: url} 转图片）。"""
    if not raw:
        return []
    try:
        ops = json.loads(raw).get("ops", [])
    except (ValueError, AttributeError):
        return text_to_parts(raw)
    parts: list[ContentPart] = []
    buf = ""
    for op in ops:
        insert = op.get("insert")
        if isinstance(insert, str):
            buf += insert
        elif isinstance(insert, dict) and insert.get("image"):
            parts.extend(_buf_to_parts(buf))
            buf = ""
            parts.append(ContentPart(type="image", url=_normalize_image_url(str(insert["image"]))))
    parts.extend(_buf_to_parts(buf))
    return parts


def _buf_to_parts(buf: str) -> list[ContentPart]:
    """文本缓冲 → 片段（拆分内嵌 base64:// 图片，其余保持文本）。"""
    if not buf:
        return []
    parts: list[ContentPart] = []
    pos = 0
    for m in _BASE64_IMG_RE.finditer(buf):
        if m.start() > pos:
            parts.append(ContentPart(type="text", text=buf[pos:m.start()].rstrip("\n")))
        parts.append(ContentPart(type="image", url=m.group(0)))
        pos = m.end()
    tail = buf[pos:].strip()
    if tail:
        parts.append(ContentPart(type="text", text=tail.rstrip("\n")))
    return parts


def _content_to_parts(raw: str) -> list[ContentPart]:
    """按内容形态自动选择解析方式。"""
    if not raw:
        return []
    if raw.lstrip().startswith("<") and ">" in raw:
        return html_to_parts(raw)
    if raw.lstrip().startswith("{"):
        return quill_to_parts(raw)
    return text_to_parts(raw)


def _parts_to_text(parts: list[ContentPart]) -> str:
    return "".join(p.text for p in parts if p.type == "text" and p.text).strip()


def _hash_id(*parts: Any) -> str:
    key = "|".join(str(p) for p in parts if p is not None)
    return f"{_stable_int(key)}"


class NotificationParser:
    """原始数据 → NotifyEvent；无法识别的数据返回 None（不抛异常）。"""

    def parse_notify_item(self, raw: Any) -> NotifyEvent | None:
        """解析 /v1/notify/get 条目（赞/评论/提及）。"""
        if not isinstance(raw, dict):
            return None
        try:
            notification = Notification.model_validate(raw)
        except Exception:
            return None
        params = notification.notify_params
        ntype = notification.notify_type
        if ntype == NOTIFY_TYPE_LIKE:
            event_type = "like"
        elif ntype == NOTIFY_TYPE_COMMENT:
            event_type = "comment"
        elif ntype == NOTIFY_TYPE_MENTION:
            event_type = "mention"
        else:
            logger.debug("未知通知类型 notify_type=%s，跳过", ntype)
            return None
        if not notification.sender_user_id:
            logger.debug("通知缺少 sender_user_id，跳过: %s", raw)
            return None

        sender = notification.user
        text = (params.text or "").strip()
        parts = _content_to_parts(text)
        if params.reply_text:
            # 回复型评论：被回复内容无独立 ID（实测 API 未提供 reply_id），以文本引用形式保留
            reply_part = ContentPart(type="text", text=f"回复「{params.reply_text.strip()}」")
            parts = [reply_part] + parts
        content = _parts_to_text(parts)

        resource_id = notification.content_id
        resource_type = RESOURCE_TYPE_MAP.get(notification.content_type or 0) if notification.content_type is not None else None

        event_id = f"notify:{notification.id}" if notification.id is not None else (
            f"notify:{ntype}:{notification.sender_user_id}:{notification.created_at}"
            f":{params.comment_id}:{_hash_id(text)}"
        )
        if event_type == "mention":
            # 实测：提及通知（notify_type=3, type="评论回复@"）的 content_id 是
            # 评论 ID，而非资源 ID；notify_params 不含 comment_id。把该评论 ID
            # 用作 comment_id / message_id，AstrBot 回传的 Reply id 才能命中
            # 真实评论（否则会拿通知 ID 调 create_reply 导致"评论不存在"）。
            comment_id = resource_id
            message_id = str(comment_id) if comment_id is not None else str(notification.id)
        else:
            comment_id = params.comment_id
            message_id = str(params.comment_id or notification.id or _hash_id(event_id))
        return NotifyEvent(
            event_id=event_id,
            event_type=event_type,
            timestamp=int(notification.created_at or 0),
            sender_user_id=notification.sender_user_id,
            sender_name=(sender.name if sender else "") or "",
            message_id=message_id,
            content=content,
            content_parts=parts,
            mentions=list(params.at_user_ids or []),
            reply_comment_id=params.reply_id,
            comment_id=comment_id,
            resource_type=resource_type,
            resource_id=int(resource_id) if resource_id is not None else None,
            raw=raw,
        )

    def parse_message_item(self, raw: Any, my_user_id: int = 0) -> NotifyEvent | None:
        """解析会话 last_msg（私信最新一条）。

        raw 结构（由 receiver 组装）:
            {user: {id, name}, uid: 发送者, data: {type, message, time}, msg_id: 稳定 ID}

        my_user_id 为当前账号 ID 时跳过自己发出的消息。
        """
        if not isinstance(raw, dict):
            return None
        uid = raw.get("uid")
        msg_id = raw.get("msg_id") or ""
        data = raw.get("data") or {}
        if not uid or not msg_id:
            return None
        if my_user_id and uid == my_user_id:
            return None
        parts = quill_to_parts(str(data.get("message") or ""))
        content = _parts_to_text(parts)
        ts = int(data.get("time") or 0)
        user = raw.get("user") or {}
        peer_name = str(user.get("name") or "")
        event_id = f"msg:{uid}:{msg_id}"
        return NotifyEvent(
            event_id=event_id,
            event_type="private_message",
            timestamp=ts,
            sender_user_id=uid,
            sender_name=peer_name,
            message_id=_hash_id(event_id),
            content=content,
            content_parts=parts,
            raw=raw,
        )
