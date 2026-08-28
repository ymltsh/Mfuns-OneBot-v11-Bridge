"""OneBot v11 Reverse WebSocket 客户端。

连接方向：
    Mfuns Bridge ── WebSocket Client ──► ws://host:port/ws ──► AstrBot

支持：
- 自动重连（指数退避，reconnect_interval → reconnect_max_interval）
- Access Token（Authorization: Bearer <token>，AstrBot/aiocqhttp 未配置时拒连 401/403）
- X-Client-Role: universal（aiocqhttp 反向 WS 必需请求头，缺失时拒连 400）
- X-Self-ID 请求头
- API 动作处理：接收 AstrBot 发来的 OneBot API 请求（如 send_private_msg），
  交给 action_handler 执行并回传结果（否则 AstrBot 发送回复会 180s 超时）
- 并发安全发送（asyncio.Lock）
- graceful shutdown

说明：使用 universal 角色（事件推送 + API 客户端），使 AstrBot 能通过同一连接
把回复/主动消息经 OneBot API 调用回传给 Mfuns（action_handler 实现）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Awaitable, Callable

from websockets.asyncio.client import ClientConnection
from websockets.asyncio.client import connect as ws_connect
from websockets.exceptions import InvalidStatus, WebSocketException

from .models import OneBotEvent, event_to_json

logger = logging.getLogger(__name__)

CLIENT_ROLE = "universal"  # aiocqhttp 反向 WS 角色：event / api / universal

# API 动作处理超时（秒）：Mfuns 侧异常/卡死时也保证回传结果，
# 避免 AstrBot（aiocqhttp 默认 api_timeout_sec=180）长时间等待超时。
ACTION_TIMEOUT = 150.0

ActionHandler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


def ok_result(echo: Any, data: Any = None) -> dict:
    """OneBot API 成功结果（aiocqhttp ResultStore 通过 echo.seq 匹配）。"""
    return {"status": "ok", "retcode": 0, "data": data, "echo": echo}


def fail_result(echo: Any, msg: str = "") -> dict:
    """OneBot API 失败结果（status=failed 使 AstrBot 快速抛 ActionFailed）。"""
    return {"status": "failed", "retcode": 100, "data": None, "message": msg, "echo": echo}


class OneBotWebSocket:
    """反向 WebSocket 客户端。"""

    def __init__(
        self,
        url: str,
        access_token: str = "",
        self_id: int | None = None,
        reconnect_interval: float = 5.0,
        reconnect_max_interval: float = 60.0,
        action_handler: ActionHandler | None = None,
    ) -> None:
        self.url = url
        self.access_token = access_token
        self.self_id = self_id
        self.reconnect_interval = max(0.5, reconnect_interval)
        self.reconnect_max_interval = max(self.reconnect_interval, reconnect_max_interval)
        self._action_handler = action_handler
        self._ws: ClientConnection | None = None
        self._read_task: asyncio.Task | None = None
        self._run_task: asyncio.Task | None = None
        self._send_lock = asyncio.Lock()
        self._closed = False
        self._connected = asyncio.Event()
        self._last_error: Exception | None = None

    @property
    def connected(self) -> bool:
        return self._ws is not None and not self._closed

    @property
    def last_error(self) -> Exception | None:
        return self._last_error

    def _headers(self) -> dict[str, str]:
        h: dict[str, str] = {"X-Client-Role": CLIENT_ROLE}
        if self.access_token:
            h["Authorization"] = f"Bearer {self.access_token}"
        if self.self_id is not None:
            h["X-Self-ID"] = str(self.self_id)
        return h

    async def connect(self) -> None:
        """建立连接；已连接则直接返回（幂等）。"""
        async with self._send_lock:
            if self._ws is not None:
                return
            try:
                ws = await ws_connect(
                    self.url,
                    additional_headers=self._headers(),
                    ping_interval=20.0,
                    ping_timeout=20.0,
                    close_timeout=5.0,
                    open_timeout=15.0,
                )
            except InvalidStatus as e:
                status = e.response.status_code
                if status in (401, 403):
                    raise ConnectionError(
                        f"OneBot 服务器拒绝连接（HTTP {status}）：access_token 缺失或不匹配，"
                        f"请检查 onebot.access_token 与 AstrBot 配置是否一致"
                    ) from e
                raise ConnectionError(
                    f"OneBot 服务器拒绝连接（HTTP {status}）：请检查 onebot.url "
                    f"（主机/端口/路径是否与 AstrBot 的 WS 服务器一致）"
                ) from e
            self._ws = ws
            self._read_task = asyncio.create_task(self._read_loop(ws), name="onebot-ws-read")
            self._connected.set()
            self._last_error = None
            logger.info("已连接 OneBot Reverse WS: %s", self.url)

    async def _read_loop(self, ws: ClientConnection) -> None:
        """消费服务端帧：处理 OneBot API 请求，并感知断开。"""
        try:
            while True:
                try:
                    raw = await ws.recv()
                except (WebSocketException, OSError) as e:
                    logger.debug("读取结束: %s", e)
                    break
                if isinstance(raw, bytes):
                    continue
                try:
                    payload = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(payload, dict) and payload.get("action"):
                    asyncio.create_task(self._handle_action(ws, payload), name="onebot-ws-action")
        finally:
            if self._ws is ws:
                self._ws = None
                self._connected.clear()
            try:
                await ws.close()
            except Exception:
                pass

    async def _handle_action(self, ws: ClientConnection, payload: dict) -> None:
        """执行 AstrBot 发来的 OneBot API 请求并回传结果。

        任何路径（异常 / 取消 / 超时）都必须回传结果，否则 AstrBot
        （aiocqhttp 默认 api_timeout_sec=180）会等待到 WebSocket API 超时。
        """
        echo = payload.get("echo")
        action = payload.get("action")
        start = time.monotonic()
        result: dict | None = None
        try:
            if self._action_handler is None:
                result = fail_result(echo, "未配置 action_handler")
            else:
                try:
                    result = await asyncio.wait_for(
                        self._action_handler(payload), timeout=ACTION_TIMEOUT
                    )
                except asyncio.TimeoutError:
                    logger.warning(
                        "处理 API %s 超时（%.0fs），返回失败", action, ACTION_TIMEOUT
                    )
                    result = fail_result(echo, "处理超时")
                except asyncio.CancelledError:
                    logger.warning("处理 API %s 被取消，返回失败", action)
                    result = fail_result(echo, "处理被取消")
                except Exception as e:
                    logger.warning("处理 API %s 出错: %s", action, e)
                    result = fail_result(echo, str(e))
        finally:
            if result is not None:
                await self._send_action_result(ws, result)
            logger.debug("处理 API %s 完成，耗时 %.1fs", action, time.monotonic() - start)

    async def _send_action_result(self, ws: ClientConnection, result: dict) -> None:
        """回传 API 结果；原连接已断开时改用当前连接（重连竞态兜底）。

        失败仅记日志，不再向 _handle_action 抛异常，保证结果尽量送达。
        """
        async with self._send_lock:
            if self._closed:
                return
            for target in (ws, self._ws):
                if target is None:
                    continue
                try:
                    await target.send(json.dumps(result, ensure_ascii=False))
                    return
                except Exception as e:  # noqa: BLE001 - 回传失败不能中断任何路径
                    self._last_error = e
                    logger.warning("回传 API 结果失败: %s", e)

    async def send_event(self, event: OneBotEvent) -> bool:
        """推送一个 OneBot 事件；失败返回 False（由上层下轮重试）。"""
        if self._ws is None or self._closed:
            return False
        async with self._send_lock:
            if self._ws is None or self._closed:
                return False
            try:
                await self._ws.send(event_to_json(event))
                logger.debug("已发送: %s", event_to_json(event))
                return True
            except (WebSocketException, OSError) as e:
                self._last_error = e
                logger.warning("发送失败（等待重连后重试）: %s", e)
                return False

    async def send_json(self, payload: dict | str) -> bool:
        """推送原始 JSON（调试/测试用）。"""
        if self._ws is None or self._closed:
            return False
        async with self._send_lock:
            if self._ws is None or self._closed:
                return False
            try:
                await self._ws.send(payload if isinstance(payload, str) else json.dumps(payload))
                return True
            except (WebSocketException, OSError) as e:
                self._last_error = e
                return False

    async def run(self) -> None:
        """连接维护循环：连接 → 等待断开 → 退避重连。"""
        delay = self.reconnect_interval
        while not self._closed:
            try:
                await self.connect()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._last_error = e
                logger.warning(
                    "连接 %s 失败: %s（%.1fs 后重试）", self.url, e, delay
                )
                await asyncio.sleep(delay)
                delay = min(delay * 2, self.reconnect_max_interval)
                continue
            delay = self.reconnect_interval
            await self._wait_disconnect()

    async def _wait_disconnect(self) -> None:
        """等待当前连接断开（连接维护循环用）。"""
        while not self._closed and self._ws is not None:
            await asyncio.sleep(0.5)

    async def start(self) -> None:
        """启动后台连接维护任务（幂等）。"""
        if self._run_task and not self._run_task.done():
            return
        self._closed = False
        self._run_task = asyncio.create_task(self.run(), name="onebot-ws-run")

    async def close(self) -> None:
        """优雅关闭：取消维护循环并关闭连接。"""
        self._closed = True
        if self._run_task:
            self._run_task.cancel()
            try:
                await self._run_task
            except (asyncio.CancelledError, Exception):
                pass
            self._run_task = None
        if self._read_task:
            self._read_task.cancel()
            try:
                await self._read_task
            except (asyncio.CancelledError, Exception):
                pass
            self._read_task = None
        ws, self._ws = self._ws, None
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass
        self._connected.clear()
        logger.info("OneBot Reverse WS 已关闭")
