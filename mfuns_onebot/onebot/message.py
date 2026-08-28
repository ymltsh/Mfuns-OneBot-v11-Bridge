"""OneBot v11 消息段转换（Mfuns 内容 → 标准 Message Segment / 回传文本）。"""

from __future__ import annotations

import re
from typing import Any

from ..notify.models import ContentPart
from .models import MessageSegment

_CQ_RE = re.compile(r"\[CQ:[^\]]*\]")
_CQ_SEG_RE = re.compile(r"\[CQ:([a-z]+),([^\]]*)\]")


class MessageMapper:
    """统一 Mfuns → OneBot 消息转换器。

    支持：text / image / at / reply。
    段顺序：reply → at → 内容片段（按原顺序）。
    """

    def to_segments(
        self,
        parts: list[ContentPart] | None = None,
        mentions: list[int] | None = None,
        reply_comment_id: int | None = None,
        content: str = "",
    ) -> list[MessageSegment]:
        segments: list[MessageSegment] = []
        if reply_comment_id is not None:
            segments.append(
                MessageSegment(type="reply", data={"id": str(reply_comment_id)})
            )
        for uid in mentions or []:
            segments.append(MessageSegment(type="at", data={"qq": str(uid)}))
        for part in parts or []:
            if part.type == "image":
                if part.url.startswith("base64://"):
                    # base64 图片走 OneBot file 字段（url 字段会被当远程地址下载）
                    segments.append(
                        MessageSegment(type="image", data={"file": part.url})
                    )
                else:
                    segments.append(
                        MessageSegment(type="image", data={"url": part.url})
                    )
            elif part.text:
                segments.append(MessageSegment(type="text", data={"text": part.text}))
        if not segments and content:
            segments.append(MessageSegment(type="text", data={"text": content}))
        return segments

    def to_raw_message(
        self,
        parts: list[ContentPart] | None = None,
        mentions: list[int] | None = None,
        content: str = "",
    ) -> str:
        """CQ 风格纯文本（raw_message 用）：@提及 + 文本内容。"""
        buf = "".join(f"[CQ:at,qq={uid}]" for uid in mentions or [])
        text = " ".join(p.text for p in (parts or []) if p.type == "text" and p.text).strip()
        if not text:
            text = content
        if text:
            buf += text
        return buf


def segments_to_text(message: Any) -> str:
    """OneBot 消息（段数组或 CQ 字符串）→ 纯文本（供发送回 Mfuns）。

    保留 text / at；reply 跳过；image / record / video 等以 url 文本追加。
    """
    if isinstance(message, str):
        return _cq_to_text(message)
    if isinstance(message, list):
        out: list[str] = []
        for seg in message:
            if not isinstance(seg, dict):
                continue
            typ = seg.get("type")
            data = seg.get("data") or {}
            if typ == "text":
                out.append(str(data.get("text", "")))
            elif typ == "at":
                out.append(f"@{data.get('qq', '')}")
            elif typ in ("image", "record", "video", "audio", "file"):
                url = data.get("url") or data.get("file")
                if url:
                    out.append(str(url))
        return "".join(out).strip()
    return str(message or "").strip()


def _cq_to_text(message: str) -> str:
    """CQ 码字符串 → 纯文本（去掉 [CQ:reply,...] 等，保留图片 url）。"""
    out = []
    pos = 0
    for m in re.finditer(r"\[CQ:([a-z]+),([^\]]*)\]", message):
        out.append(message[pos:m.start()])
        typ, attrs = m.group(1), m.group(2)
        if typ in ("image", "record", "video", "audio", "file"):
            url = re.search(r"url=([^,\]]+)", attrs)
            if url:
                out.append(url.group(1))
        pos = m.end()
    out.append(message[pos:])
    return "".join(out).strip()


def extract_reply_id(message: Any) -> int | None:
    """从 OneBot 消息提取 reply 段 id（= Mfuns 评论 ID，AstrBot 回复时会回传）。

    评论回复优先用该 ID 调 create_reply，避免依赖内存中的通知上下文。
    """
    if isinstance(message, list):
        for seg in message:
            if isinstance(seg, dict) and seg.get("type") == "reply":
                try:
                    return int(seg.get("data", {}).get("id"))
                except (TypeError, ValueError):
                    return None
    return None


def message_to_text_and_images(message: Any) -> tuple[str, list[str]]:
    """OneBot 消息 → (纯文本, 图片引用列表)，供发 Mfuns 评论用。

    reply 段跳过（评论 ID 另由 extract_reply_id 提取）；
    图片引用保留原始形态（http(s) URL / file:// 本地路径 / base64:// 数据），
    由客户端 upload_comment_image 转平台媒体库路径。
    """
    if isinstance(message, str):
        return _cq_to_text_and_images(message)
    text_parts: list[str] = []
    images: list[str] = []
    if isinstance(message, list):
        for seg in message:
            if not isinstance(seg, dict):
                continue
            typ = seg.get("type")
            data = seg.get("data") or {}
            if typ == "text":
                text_parts.append(str(data.get("text", "")))
            elif typ == "at":
                text_parts.append(f"@{data.get('qq', '')}")
            elif typ == "image":
                ref = (data.get("url") or data.get("file") or "").strip()
                if ref:
                    images.append(ref)
    return "".join(text_parts).strip(), images


def _cq_to_text_and_images(message: str) -> tuple[str, list[str]]:
    """CQ 码字符串 → (纯文本, 图片引用列表)；图片不混入文本。"""
    out: list[str] = []
    images: list[str] = []
    pos = 0
    for m in _CQ_SEG_RE.finditer(message):
        out.append(message[pos:m.start()])
        typ, attrs = m.group(1), m.group(2)
        if typ == "image":
            url = re.search(r"url=([^,\]]+)", attrs)
            f = re.search(r"file=([^,\]]+)", attrs)
            ref = (url.group(1) if url else "") or (f.group(1) if f else "")
            if ref:
                images.append(ref)
        pos = m.end()
    out.append(message[pos:])
    return "".join(out).strip(), images
