"""适配器请求错误重试中间件（``llm.adapter_retry_max``）。

覆盖四件事：
1. ``root_adapter_error`` 只对根因为 ``AdapterError`` 的异常链放行；
2. ``AgentRunAborted.context_snapshot`` 在框架回滚前留住上下文，且与原对象解耦；
3. 中间件按配置次数重入解释器、重试前还原上下文与重置流缓冲、跳过不可重试错误、耗尽后原样上抛；
4. ``ChatMemoryBackend.commit_memory`` 写库失败时回滚缓存，避免污染后续会话。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import nonebot
import pytest
from amrita_core import MemoryModel
from amrita_core.agent.context import StrategyContext
from amrita_core.config import AmritaConfig
from amrita_core.exceptions import (
    AdapterAuthError,
    AdapterConnectionError,
    AdapterError,
    AdapterRateLimitError,
    UnsupportedContentError,
)
from amrita_core.tools.manager import MultiToolsManager
from amrita_core.types import Message
from amrita_core.types.message import SendMessageWrap

if TYPE_CHECKING:
    from amrita.plugins.chat.config import LLM_Config
    from amrita.plugins.chat.handlers.chat.strategy import AgentRunAborted


@pytest.fixture(scope="module", autouse=True)
def _init_nb() -> None:
    """chat.config 在导入期就要定位自己的插件目录，必须先由 NoneBot 认出该插件。"""
    try:
        driver = nonebot.get_driver()
    except ValueError:
        nonebot.init(command_start={"/", ""}, command_sep={"."})
        driver = nonebot.get_driver()
    else:
        driver.config.command_start = {"/", ""}
        driver.config.command_sep = {".", ""}
    for name in ("perm", "manager", "chat"):
        if nonebot.get_plugin(name) is None:
            nonebot.load_plugin(f"amrita.plugins.{name}")


def _wrap(*extra: str) -> SendMessageWrap:
    """构造上下文：末尾 user 消息被 SendMessageWrap 弹出作为 user_query，不进 memory。"""
    return SendMessageWrap(
        Message(role="system", content="sys"),
        [Message(role="user", content="hi")]
        + [Message(role=r, content=f"m-{i}") for i, r in enumerate(extra)]  # type: ignore[arg-type]
        + [Message(role="user", content="query")],
    )


def _aborted(
    exc: BaseException | None, snapshot: SendMessageWrap | None
) -> AgentRunAborted:
    from amrita.plugins.chat.handlers.chat.strategy import AgentRunAborted

    del exc
    return AgentRunAborted("aborted", context_snapshot=snapshot)


def _msg_pairs(wrap: SendMessageWrap) -> list[tuple[str, Any]]:
    """提取 memory 中每条消息的 (role, content)，用于内容级断言。"""
    return [(m.role, m.content) for m in wrap.memory]


def test_root_adapter_error_walks_the_cause_chain() -> None:
    from amrita.plugins.chat.handlers.chat.adapter_retry import root_adapter_error

    root = AdapterRateLimitError("429")
    wrapped = _aborted(root, None)
    wrapped.__cause__ = root
    assert root_adapter_error(wrapped) is root

    nested = RuntimeError("mid")
    nested.__cause__ = root
    outer = _aborted(nested, None)
    outer.__cause__ = nested
    assert root_adapter_error(outer) is root


def test_root_adapter_error_ignores_strategy_failures() -> None:
    """策略逻辑失败抛出的 AgentRunAborted 没有 AdapterError 根因，不能重试。"""
    from amrita.plugins.chat.handlers.chat.adapter_retry import root_adapter_error

    plain = _aborted(None, None)
    assert root_adapter_error(plain) is None

    logic = RuntimeError("bad plan")
    chained = _aborted(logic, None)
    chained.__cause__ = logic
    assert root_adapter_error(chained) is None


def test_root_adapter_error_survives_cycles() -> None:
    from amrita.plugins.chat.handlers.chat.adapter_retry import root_adapter_error

    a, b = RuntimeError("a"), RuntimeError("b")
    a.__cause__, b.__cause__ = b, a
    assert root_adapter_error(a) is None
    assert root_adapter_error(None) is None


def test_snapshot_is_decoupled_from_working_state() -> None:
    from amrita.plugins.chat.handlers.chat.strategy import AgentRunAborted

    original = _wrap("assistant", "user")
    aborted = AgentRunAborted("x", context_snapshot=original)
    assert aborted.context_snapshot is not None
    assert aborted.context_snapshot is not original
    assert _msg_pairs(aborted.context_snapshot) == [
        ("user", "hi"),
        ("assistant", "m-0"),
        ("user", "m-1"),
    ]
    original.memory.append(Message(role="user", content="later"))
    assert _msg_pairs(aborted.context_snapshot) == [
        ("user", "hi"),
        ("assistant", "m-0"),
        ("user", "m-1"),
    ]


def test_snapshot_defaults_to_none() -> None:
    from amrita.plugins.chat.handlers.chat.strategy import AgentRunAborted

    assert AgentRunAborted("x").context_snapshot is None


def test_on_exception_snapshots_before_rollback() -> None:
    """on_exception 抛出时 context_snapshot 来自 chat_object._di_working。"""
    from amrita.plugins.chat.handlers.chat.strategy import (
        AgentRunAborted,
        build_agent_strategy,
    )

    variant = build_agent_strategy(_llm_config())
    strategy = variant(_strategy_ctx())
    wrap = _wrap("assistant", "user")
    strategy.chat_object = SimpleNamespace(
        _di_working=SimpleNamespace(context_wrap=wrap)
    )  # pyright: ignore[reportAttributeAccessIssue]

    async def _run() -> None:
        await strategy.on_exception(RuntimeError("down"))

    with pytest.raises(AgentRunAborted) as info:
        asyncio.run(_run())
    assert info.value.context_snapshot is not None
    assert _msg_pairs(info.value.context_snapshot) == [
        ("user", "hi"),
        ("assistant", "m-0"),
        ("user", "m-1"),
    ]
    assert info.value.context_snapshot.user_query.content == "query"


def _llm_config(**overrides: Any) -> LLM_Config:
    from amrita.plugins.chat.config import LLM_Config

    return LLM_Config(**overrides)


def _strategy_ctx() -> StrategyContext:
    return StrategyContext(
        user_input="你好",
        original_context=SendMessageWrap(
            Message(role="system", content="sys"),
            [Message(role="user", content="你好")],
        ),
        config=AmritaConfig(),
        tools_manager=MultiToolsManager(),
        train_content="sys",
    )


class _FakeInterpreter:
    """按脚本依次抛出 / 成功，记录每次 run() 时看到的 context_wrap 内容。"""

    def __init__(self, outcomes: list[BaseException | None], chat: Any) -> None:
        self.outcomes = list(outcomes)
        self.seen: list[list[tuple[str, Any]]] = []
        self.runs = 0
        self.chat = chat

    async def run(self) -> None:
        self.runs += 1
        self.seen.append(_msg_pairs(self.chat._di_working.context_wrap))
        outcome = self.outcomes.pop(0)
        if outcome is not None:
            raise outcome


class _FakeMatcher:
    def __init__(self) -> None:
        self.sent: list[Any] = []

    async def send(self, message: Any) -> None:
        self.sent.append(message)


def _chat(outcomes: list[BaseException | None], wrap: SendMessageWrap) -> Any:
    chat = SimpleNamespace()
    chat._interpreter = _FakeInterpreter(outcomes, chat)
    chat._di_working = SimpleNamespace(context_wrap=wrap)
    return chat


def _middleware(
    matcher: _FakeMatcher,
    max_retry: int,
    *,
    on_retry: Callable[[], None] | None = None,
    backoff_base: float = 0.0,
) -> Callable[[Any], Awaitable[Any]]:
    from amrita.plugins.chat.handlers.chat.adapter_retry import (
        make_adapter_retry_middleware,
    )

    return make_adapter_retry_middleware(
        matcher,  # type: ignore[arg-type]
        max_retry,
        on_retry=on_retry,
        backoff_base=backoff_base,
    )


def _adapter_abort(err: BaseException | None = None) -> AgentRunAborted:
    cause = err if err is not None else AdapterConnectionError("reset")
    aborted = _aborted(None, None)
    aborted.__cause__ = cause
    return aborted


def test_retries_then_succeeds_and_notifies() -> None:
    chat = _chat([_adapter_abort(), _adapter_abort(), None], _wrap())
    matcher = _FakeMatcher()
    resets = 0

    def _on_retry() -> None:
        nonlocal resets
        resets += 1

    async def _run() -> None:
        await _middleware(matcher, 2, on_retry=_on_retry)(chat)

    asyncio.run(_run())
    assert chat._interpreter.runs == 3
    assert len(matcher.sent) == 2
    assert resets == 2


def test_restores_snapshot_before_each_retry() -> None:
    full = _wrap("assistant", "user")
    rolled_back = _wrap()

    first = _aborted(None, full)
    first.__cause__ = AdapterError("x")
    chat = _chat([first, None], rolled_back)

    async def _run() -> None:
        await _middleware(_FakeMatcher(), 1)(chat)

    asyncio.run(_run())
    assert chat._interpreter.seen == [
        [("user", "hi")],
        [("user", "hi"), ("assistant", "m-0"), ("user", "m-1")],
    ]


def test_exhausted_raises_original() -> None:
    chat = _chat([_adapter_abort(), _adapter_abort(), _adapter_abort()], _wrap())
    last = _adapter_abort()
    chat._interpreter.outcomes[-1] = last

    async def _run() -> None:
        await _middleware(_FakeMatcher(), 2)(chat)

    with pytest.raises(type(last), match="aborted") as info:
        asyncio.run(_run())
    assert info.value is last
    assert chat._interpreter.runs == 3


def test_max_retry_zero_passes_through() -> None:
    from amrita.plugins.chat.handlers.chat.strategy import AgentRunAborted

    chat = _chat([_adapter_abort()], _wrap())

    async def _run() -> None:
        await _middleware(_FakeMatcher(), 0)(chat)

    with pytest.raises(AgentRunAborted, match="aborted"):
        asyncio.run(_run())
    assert chat._interpreter.runs == 1


def test_non_adapter_abort_is_not_retried() -> None:
    logic = _aborted(None, None)
    logic.__cause__ = ValueError("bad plan")
    chat = _chat([logic], _wrap())

    async def _run() -> None:
        await _middleware(_FakeMatcher(), 3)(chat)

    with pytest.raises(type(logic), match="aborted") as info:
        asyncio.run(_run())
    assert info.value is logic
    assert chat._interpreter.runs == 1


def test_non_retryable_adapter_errors_are_not_retried() -> None:
    """鉴权错误与不支持内容错误属于确定性失败，不应重试。"""
    for err in (
        AdapterAuthError("401"),
        UnsupportedContentError(protocol="openai", scope="input", kinds=("audio",)),
    ):
        abort = _adapter_abort(err)
        chat = _chat([abort], _wrap())
        with pytest.raises(type(abort)) as info:
            asyncio.run(_middleware(_FakeMatcher(), 3)(chat))
        assert info.value is abort
        assert chat._interpreter.runs == 1


def test_snapshotless_abort_still_retries() -> None:
    """快照缺失（失败早于上下文就绪）也要重试，只是不还原上下文。"""
    chat = _chat([_adapter_abort(), None], _wrap())

    async def _run() -> None:
        await _middleware(_FakeMatcher(), 1)(chat)

    asyncio.run(_run())
    assert chat._interpreter.runs == 2


def test_retry_delay_is_bounded() -> None:
    from amrita.plugins.chat.handlers.chat.adapter_retry import _retry_delay

    assert _retry_delay(1, 0.0, 10.0) == 0.0
    d1 = _retry_delay(1, 1.0, 10.0)
    d2 = _retry_delay(2, 1.0, 10.0)
    d_cap = _retry_delay(10, 1.0, 5.0)
    assert 1.0 <= d1 <= 1.25
    assert 2.0 <= d2 <= 2.5
    assert d_cap == 5.0


def test_commit_memory_restores_cache_on_failure() -> None:
    """持久化失败时必须恢复缓存中的旧 memory_json，不能残留失败快照。"""
    from amrita.plugins.chat.backends import ChatMemoryBackend

    original = MemoryModel(messages=[Message(role="user", content="old")])
    partial = MemoryModel(messages=[Message(role="user", content="partial")])
    schema: Any = SimpleNamespace(memory_json=original)
    backend = ChatMemoryBackend(schema, original)
    backend.repo = SimpleNamespace(
        update_memory_data=AsyncMock(side_effect=RuntimeError("db down"))
    )  # type: ignore[assignment]

    with pytest.raises(RuntimeError, match="db down"):
        asyncio.run(backend.commit_memory("sess", partial))
    assert schema.memory_json is original


def test_config_default_and_bounds() -> None:
    cfg = _llm_config()
    assert cfg.adapter_retry_max == 2
    assert _llm_config(adapter_retry_max=0).adapter_retry_max == 0
    with pytest.raises(ValueError, match="adapter_retry_max"):
        _llm_config(adapter_retry_max=-1)
