"""适配器请求错误重试中间件（基于 Sense Panic-Recover 重入解释器）

``ChatObject`` 不可重入，但其 ``middleware`` 钩子接管了对解释器的驱动权：
``_entry`` 在有 middleware 时不再自行调用 ``_interpreter.run()``。本模块
利用这一点，在适配器请求失败（限流 / 超时 / 连接失败等归一化异常）时
按带抖动的有界指数退避重入解释器、从崩溃节点重跑，而不是终止本轮。

判定链：默认配置下 Agent 分支把 ``single_execute`` 的异常交给
``on_exception``，``NoFallback`` 变体抛出 ``AgentRunAborted`` 并把归一化
异常挂在 ``__cause__`` 上；本模块沿 cause 链回溯，只有根因是可重试的
:class:`AdapterError` 才重试，策略自身的逻辑失败与鉴权/不支持内容错误原样上抛。

现场还原：框架在 ``on_exception`` 之后会把 ``WorkingState.context_wrap``
回滚到本轮开头的 ``ctx_backup``，已完成的工具轮次会被覆盖。
``AgentRunAborted.context_snapshot`` 在回滚前留了一份拷贝，重试前写回，
并触发 ``on_retry`` 清空失败尝试未刷出的流式缓冲。
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from amrita_core import logger
from amrita_core.exceptions import (
    AdapterAuthError,
    AdapterError,
    UnsupportedContentError,
)
from nonebot.adapters.onebot.v11 import MessageSegment

from .strategy import AgentRunAborted

if TYPE_CHECKING:
    from amrita_core.chatmanager import ChatObject as CoreChatObject
    from nonebot.matcher import Matcher

__all__ = [
    "make_adapter_retry_middleware",
    "root_adapter_error",
]

_NON_RETRYABLE_ADAPTER_ERRORS = (AdapterAuthError, UnsupportedContentError)
_DEFAULT_BACKOFF_BASE = 1.0
_DEFAULT_BACKOFF_MAX = 10.0


def root_adapter_error(exc: BaseException | None) -> AdapterError | None:
    """沿 ``__cause__`` / ``__context__`` 链回溯，返回根因上的 ``AdapterError``。

    ``AgentRunAborted`` 是 ``RuntimeError`` 的子类，本身不是适配器异常；
    策略逻辑失败抛出的 ``AgentRunAborted`` 不带 ``AdapterError`` 根因，
    返回 ``None``，由调用方决定不重试。
    """
    seen: set[int] = set()
    cur = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, AdapterError):
            return cur
        cur = cur.__cause__ or cur.__context__
    return None


def _retry_delay(attempt: int, base: float, max_delay: float) -> float:
    """计算带随机抖动的有界指数退避秒数，避免重试立即再次撞上限流。"""
    if base <= 0:
        return 0.0
    exp = min(max_delay, base * (2 ** (attempt - 1)))
    jitter = random.uniform(0.0, min(0.5, exp * 0.25))
    return min(max_delay, exp + jitter)


def make_adapter_retry_middleware(
    matcher: Matcher,
    max_retry: int,
    *,
    on_retry: Callable[[], None] | None = None,
    backoff_base: float = _DEFAULT_BACKOFF_BASE,
    backoff_max: float = _DEFAULT_BACKOFF_MAX,
) -> Callable[[CoreChatObject], Awaitable[Any]]:
    """构造 ``ChatObject(middleware=...)`` 钩子。

    Args:
        matcher: 当前 NoneBot matcher，用于发送重试提示
        max_retry: 最大重试次数；``0`` 等价于不装中间件
        on_retry: 每次重试前触发的回调，用于重置流式缓冲等每轮状态
        backoff_base: 指数退避基数（秒）；``0`` 表示不等待（测试用）
        backoff_max: 指数退避上限（秒）

    Returns:
        async callable，签名为 ``(chat) -> Awaitable[Any]``
    """

    async def _middleware(chat: CoreChatObject) -> None:
        attempt = 0
        while True:
            try:
                await chat._interpreter.run()
                return
            except AgentRunAborted as e:  # noqa: PERF203 — 重试语义要求每次迭代独立捕获
                adapter_err = root_adapter_error(e)
                if (
                    adapter_err is None
                    or isinstance(adapter_err, _NON_RETRYABLE_ADAPTER_ERRORS)
                    or attempt >= max_retry
                ):
                    raise
                attempt += 1
                if on_retry is not None:
                    on_retry()
                snapshot = e.context_snapshot
                if snapshot is not None:
                    chat._di_working.context_wrap = snapshot.copy()
                delay = _retry_delay(attempt, backoff_base, backoff_max)
                logger.warning(
                    f"Adapter request failed ({type(adapter_err).__name__}: "
                    f"{adapter_err}); retrying from crashed node in {delay:.2f}s, "
                    f"attempt {attempt}/{max_retry}"
                )
                await matcher.send(MessageSegment.text("尝试重新请求..."))
                if delay > 0:
                    await asyncio.sleep(delay)

    return _middleware
