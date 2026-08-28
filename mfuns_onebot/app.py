"""BridgeApp：组装完整数据流并启动。

    Mfuns /v1/notify/*
        → NotifyReceiver
            → NotificationDispatcher（Parser → Store 去重 → Mapper）
                → OneBotWebSocket（Reverse WS）
                    → AstrBot
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
from typing import Any

from . import config, __version__
from .client import MfunsClient, MfunsError
from .notify import NotificationDispatcher, NotificationParser, NotifyReceiver, SeenStore
from .onebot import MessageMapper, NotificationMapper, OneBotWebSocket

logger = logging.getLogger(__name__)


class BridgeApp:
    def __init__(
        self,
        config_path: str | None = None,
        dry_run: bool = False,
        once: bool = False,
    ) -> None:
        if config_path:
            config.set_config_path(config_path)
        self.dry_run = dry_run
        self.once = once
        self._client: MfunsClient | None = None
        self._ws: OneBotWebSocket | None = None
        self._receiver: NotifyReceiver | None = None
        # 评论上下文：资源 ID（OneBot group_id）→ 最近一次收到的评论 ID（回复用）
        self._comment_ctx: dict[int, int] = {}

    def _build(self) -> None:
        ob = config.get_onebot()
        poll = config.get_poll()
        dedup = config.get_dedup()
        self._client = MfunsClient()
        self._ws = OneBotWebSocket(
            url=ob["url"],
            access_token=ob["access_token"],
            self_id=int(ob["self_id"]),
            reconnect_interval=ob["reconnect_interval"] / 1000.0,
            reconnect_max_interval=ob["reconnect_max_interval"] / 1000.0,
            action_handler=self._handle_action,
        )
        parser = NotificationParser()
        mapper = NotificationMapper(self_id=int(ob["self_id"]), message_mapper=MessageMapper())
        store = SeenStore(path=dedup["seen_file"], max_seen=int(dedup["max_seen"]))
        dispatcher = NotificationDispatcher(
            parser=parser,
            mapper=mapper,
            websocket=self._ws,
            store=store,
            dry_run=self.dry_run,
            my_user_id=self._client.user_id,
            on_event=self._on_notify_event,
        )
        self._receiver = NotifyReceiver(
            client=self._client,
            dispatcher=dispatcher,
            interval=float(poll["interval"]),
            page_size=int(poll["page_size"]),
            prime_on_start=bool(dedup.get("prime_on_start", True)),
        )

    async def _handle_action(self, payload: dict) -> dict:
        """执行 AstrBot 发来的 OneBot API 请求（回复/主动消息回传 Mfuns）。"""
        from .onebot.websocket import fail_result

        action = payload.get("action")
        params = payload.get("params") or {}
        echo = payload.get("echo")
        try:
            if action == "send_private_msg":
                return await self._reply_private(echo, params)
            if action == "send_msg":
                if params.get("message_type") == "private":
                    return await self._reply_private(echo, params)
                return await self._reply_comment(echo, params)
            if action == "send_group_msg":
                return await self._reply_comment(echo, params)
            return fail_result(echo, f"不支持的 API: {action}")
        except Exception as e:
            logger.warning("API %s 执行失败: %s", action, e)
            return fail_result(echo, str(e))

    async def _reply_private(self, echo: Any, params: dict) -> dict:
        """私信回复：OneBot user_id → Mfuns 私信（文本 + 图片）。

        图片先经 /v1/media/upload_image 转用户媒体库 /static/ 路径，
        再以 Quill JSON（{"insert": {"image": ...}}）随 msg 发送。
        """
        from .onebot.message import message_to_text_and_images
        from .onebot.websocket import fail_result, ok_result

        uid = int(params.get("user_id") or 0)
        if not uid:
            return fail_result(echo, "缺少 user_id")
        text, images = message_to_text_and_images(params.get("message"))
        if not text and not images:
            return fail_result(echo, "空消息")
        uploaded: list[str] = []
        for ref in images:
            try:
                uploaded.append(await self._client.upload_image_ref(ref))
            except Exception as e:
                logger.warning("私信图片处理失败，忽略 %s: %s", str(ref)[:60], e)
        mid = await self._client.send_private_message(uid, text, images=uploaded or None)
        logger.info("已回复 Mfuns 用户 %s: %s（%d 张图）", uid, text[:50], len(uploaded))
        return ok_result(echo, {"message_id": mid})

    def _on_notify_event(self, event: Any) -> None:
        """记录评论/提及事件的评论上下文：资源 ID → 最新评论 ID（供回复用）。

        评论：content_id=资源 ID → comment_id=新评论 ID；
        提及：content_id 与 comment_id 同为评论 ID（实测 content_id 即评论 ID）。
        """
        if event.event_type == "comment" and event.comment_id and event.resource_id:
            self._comment_ctx[int(event.resource_id)] = int(event.comment_id)
        elif event.event_type == "mention" and event.comment_id:
            cid = int(event.comment_id)
            self._comment_ctx[cid] = cid

    async def _reply_comment(self, echo: Any, params: dict) -> dict:
        """评论回复：OneBot group_id（=Mfuns 资源 ID 或评论 ID）→ 回复对应评论。

        纯文本：优先用 AstrBot 回传的 reply 段评论 ID（其次最近通知的评论上下文）调
        create_reply（二级回复，评论者会收到回复通知，楼层评论不会通知）；
        带图：create_reply 仅支持文本（工具接口限制，与 Mfuns_Flutter 一致），
        故带图时改发楼层评论（/v1/comment/create，图片先经 /v1/media/upload_image
        转平台 /static/ 路径再随 images 提交）；
        无上下文或原评论已删除时同样回退为楼层评论。楼层评论前先按资源 ID 解析
        评论区；若 group_id 实为评论 ID（提及通知），则反查评论所属评论区。
        """
        from .onebot.message import extract_reply_id, message_to_text_and_images
        from .onebot.websocket import fail_result, ok_result

        gid = int(params.get("group_id") or 0)
        if not gid:
            return fail_result(echo, "缺少 group_id（评论回复需 Mfuns 资源 ID）")
        message = params.get("message")
        text, images = message_to_text_and_images(message)
        if not text and not images:
            return fail_result(echo, "空消息")
        reply_id = extract_reply_id(message)
        if reply_id and not images:
            # create_reply 仅支持文本：带图时无法携带，走下方楼层评论
            try:
                mid = await self._client.reply_comment(reply_id, text)
                logger.info(
                    "已回复 Mfuns 评论 %s（资源 %s）: %s", reply_id, gid, text[:50]
                )
                return ok_result(echo, {"message_id": mid})
            except MfunsError as e:
                logger.warning("回复评论 %s 失败（%s），回退为楼层评论", reply_id, e)
        comment_id = self._comment_ctx.get(gid)
        if comment_id and not images:
            try:
                mid = await self._client.reply_comment(comment_id, text)
                logger.info(
                    "已回复 Mfuns 评论 %s（资源 %s）: %s", comment_id, gid, text[:50]
                )
                return ok_result(echo, {"message_id": mid})
            except MfunsError as e:
                logger.warning("回复评论 %s 失败（%s），回退为楼层评论", comment_id, e)
        uploaded: list[str] = []
        for ref in images:
            try:
                uploaded.append(await self._client.upload_image_ref(ref))
            except Exception as e:
                logger.warning("评论图片处理失败，忽略 %s: %s", str(ref)[:60], e)
        area_id = await self._resolve_comment_area(gid, reply_id or comment_id)
        mid = await self._client.send_comment(area_id, text, images=uploaded or None)
        logger.info(
            "已回复 Mfuns 评论区 %s（资源 %s，%d 张图）: %s",
            area_id,
            gid,
            len(uploaded),
            text[:50],
        )
        return ok_result(echo, {"message_id": mid})

    async def _resolve_comment_area(
        self, gid: int, comment_id_hint: int | None = None
    ) -> int:
        """解析评论区 ID：先按资源 ID 探测，失败时按评论 ID 反查。

        提及通知的 group_id（=content_id）实为评论 ID，无法直接作为资源 ID 探测，
        此时用评论详情接口反查出其 comment_area_id，保证楼层评论回退仍可发表。
        """
        try:
            return await self._client.resolve_comment_area_id(gid)
        except MfunsError as e:
            logger.debug("按资源 ID %s 解析评论区失败: %s", gid, e)
        for cid in dict.fromkeys(filter(None, (gid, comment_id_hint))):
            try:
                comment = await self._client.get_comment(cid)
            except MfunsError as e:
                logger.debug("评论 %s 反查失败: %s", cid, e)
                continue
            area = comment.get("comment_area_id")
            if area:
                return int(area)
        raise MfunsError(
            -1, f"资源 {gid} 不存在或没有评论区，且无法由评论 ID 反查评论区"
        )

    async def run(self) -> None:
        self._build()
        acc = config.get_account()
        if not acc.get("token") and not acc.get("password"):
            print("错误: 未配置 Mfuns 账号（account.password 或 account.token），无法接收通知", file=sys.stderr)
            raise SystemExit(1)
        print(
            f"Mfuns OneBot Bridge v{__version__}\n"
            f"  Mfuns: {config.get_base_url()}（账号: {self._client.account_name}）\n"
            f"  OneBot Reverse WS: {config.get_onebot()['url']}"
            + ("（dry-run 模式，不建立连接）" if self.dry_run else ""),
            file=sys.stderr,
        )
        if self.once:
            await self._run_once()
            return
        if not self.dry_run:
            await self._ws.start()
        await self._receiver.start()
        await self._wait_for_stop()
        await self.stop()

    async def _run_once(self) -> None:
        """单轮轮询后退出（调试用）。"""
        logger.info("--once 模式：执行一轮轮询后退出")
        dispatched = await self._receiver._poll_once()
        print(f"本轮派发 {dispatched} 条事件", file=sys.stderr)

    async def _wait_for_stop(self) -> None:
        loop = asyncio.get_running_loop()
        stop = asyncio.Event()
        try:
            for sig in (signal.SIGINT, signal.SIGTERM):
                loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            pass
        try:
            await stop.wait()
        except KeyboardInterrupt:
            pass

    async def stop(self) -> None:
        if self._receiver:
            await self._receiver.stop()
        if self._ws:
            await self._ws.close()
        if self._client:
            await self._client.aclose()
        logger.info("Bridge 已停止")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="mfuns-onebot",
        description="Mfuns 通知 → OneBot v11 事件桥接（Reverse WebSocket → AstrBot）",
    )
    parser.add_argument("--config", default=None, help="配置文件路径（默认 ./config.json 或 $MFUNS_ONEOT_CONFIG）")
    parser.add_argument("--once", action="store_true", help="执行一轮轮询后退出（调试用）")
    parser.add_argument("--dry-run", action="store_true", help="不建立 OneBot 连接，仅打印生成的事件")
    parser.add_argument("--log-level", default=None, help="日志级别（DEBUG/INFO/WARNING/ERROR）")
    args = parser.parse_args(argv)

    if args.config:
        config.set_config_path(args.config)
    logging.basicConfig(
        level=getattr(logging, (args.log_level or config.get_log_level()).upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    app = BridgeApp(dry_run=args.dry_run, once=args.once)
    try:
        asyncio.run(app.run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
