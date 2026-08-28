"""Notify 接收器：轮询 Mfuns /v1/notify/* 与 /v1/message/list。

Mfuns 通知无 Webhook / SSE，只能轮询（与 Mfuns MCP 实现一致，实测确认）：
- /v1/notify/get?type=1|2|3&page=N: 赞 / 评论 / 提及 列表
- /v1/message/list: 私信会话列表；无公开聊天记录接口（实测所有参数均返回会话列表），
  仅取每会话 last_msg（含稳定 msg_id），以 msg_id 去重

收到数据后交给 NotificationDispatcher.dispatch()。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from .dispatcher import NotificationDispatcher

logger = logging.getLogger(__name__)

NOTIFY_TYPES = (1, 2, 3)  # like / comment / mention


def _ensure_list(data: Any) -> list:
    """兼容 data 直接为数组或 {list/items: [...]} 包装（与 Mfuns MCP 一致）。"""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        lst = data.get("list") or data.get("items")
        if isinstance(lst, list):
            return lst
    return []


class NotifyReceiver:
    """异步轮询接收器。"""

    def __init__(
        self,
        client: Any,
        dispatcher: NotificationDispatcher,
        interval: float = 5.0,
        page_size: int = 20,
        prime_on_start: bool = True,
    ) -> None:
        self._client = client
        self._dispatcher = dispatcher
        self._interval = interval
        self._page_size = page_size
        self._prime_on_start = prime_on_start
        self._task: asyncio.Task | None = None
        self._stopping = asyncio.Event()

    async def start(self) -> None:
        """启动轮询后台任务（幂等）。"""
        if self._task and not self._task.done():
            return
        self._stopping.clear()
        self._task = asyncio.create_task(self._run(), name="notify-receiver")

    async def stop(self) -> None:
        """停止轮询。"""
        self._stopping.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _run(self) -> None:
        logger.info("Notify 轮询启动（间隔 %.1fs）", self._interval)
        while not self._stopping.is_set():
            try:
                if self._prime_on_start and not self._dispatcher.primed:
                    await self._prime()
                    self._dispatcher.mark_primed()
                dispatched = await self._poll_once()
                if dispatched:
                    logger.info("本轮轮询派发 %d 条通知", dispatched)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.warning("轮询出错: %s", e)
            try:
                await asyncio.wait_for(self._stopping.wait(), timeout=self._interval)
            except asyncio.TimeoutError:
                pass

    async def _prime(self) -> int:
        """初始化去重存储：记录全部存量通知 ID，但不推送。

        完成后仅新出现的通知才会被派发（默认行为，见 dedup.prime_on_start）。
        """
        count = 0
        for ntype in NOTIFY_TYPES:
            page = 1
            while True:
                items = _ensure_list(
                    await self._client.get("/v1/notify/get", type=ntype, page=page)
                )
                if not items:
                    break
                for item in items:
                    if self._dispatcher.prime_item(item, kind="notify"):
                        count += 1
                if len(items) < self._page_size:
                    break
                page += 1
        convs = _ensure_list(await self._client.get("/v1/message/list"))
        for conv in convs:
            if not isinstance(conv, dict):
                continue
            user = conv.get("user") or {}
            uid = user.get("id")
            last = conv.get("last_msg") or {}
            if not uid or not isinstance(last, dict):
                continue
            item = {
                "user": user,
                "uid": last.get("uid"),
                "data": last.get("data") or {},
                "msg_id": last.get("msg_id") or "",
            }
            if self._dispatcher.prime_item(item, kind="message"):
                count += 1
        logger.info("初始化去重存储完成：已记录 %d 条存量通知（之后仅推送新增）", count)
        return count

    async def _poll_once(self) -> int:
        """单轮轮询：返回派发的事件数。"""
        total = 0
        for ntype in NOTIFY_TYPES:
            total += await self._poll_notify_type(ntype)
        total += await self._poll_messages()
        return total

    async def _poll_notify_type(self, ntype: int) -> int:
        """轮询某一类型通知，整页已处理时提前停止翻页。"""
        dispatched = 0
        page = 1
        while True:
            items = _ensure_list(await self._client.get("/v1/notify/get", type=ntype, page=page))
            if not items:
                break
            all_seen = True
            for item in items:
                if await self._dispatcher.dispatch(item, kind="notify"):
                    dispatched += 1
                    all_seen = False
            if len(items) < self._page_size or all_seen:
                break
            page += 1
        return dispatched

    async def _poll_messages(self) -> int:
        """轮询私信：遍历会话 last_msg（无公开聊天记录接口，实测确认）。

        每条会话只取最新一条消息，以 msg_id 去重；
        自己发出的消息由 parser（my_user_id）跳过。
        """
        dispatched = 0
        convs = _ensure_list(await self._client.get("/v1/message/list"))
        if not convs:
            return 0
        for conv in convs:
            if not isinstance(conv, dict):
                continue
            user = conv.get("user") or {}
            uid = user.get("id")
            last = conv.get("last_msg") or {}
            if not uid or not isinstance(last, dict):
                continue
            item = {
                "user": user,
                "uid": last.get("uid"),
                "data": last.get("data") or {},
                "msg_id": last.get("msg_id") or "",
            }
            if await self._dispatcher.dispatch(item, kind="message"):
                dispatched += 1
        return dispatched
