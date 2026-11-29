"""验证 ``llm.agent_fallback_on_failure``：关闭后 Agent 失败不再回退到纯对话。"""

from __future__ import annotations

import asyncio

import nonebot
import pytest
from amrita_core.agent.context import StrategyContext
from amrita_core.builtins.agent import NoActionAgentStrategy, ReActAgentStrategy
from amrita_core.config import AmritaConfig
from amrita_core.tools.manager import MultiToolsManager
from amrita_core.types import Message
from amrita_core.types.message import SendMessageWrap


@pytest.fixture(scope="module", autouse=True)
def _init_nb():
    """chat.config 在导入期就要定位自己的插件目录，必须先由 NoneBot 认出该插件。"""
    try:
        driver = nonebot.get_driver()
    except ValueError:
        nonebot.init(command_start={"/", ""}, command_sep={"."})
        driver = nonebot.get_driver()
    else:
        driver.config.command_start = {"/", ""}
        driver.config.command_sep = {"."}
    for name in ("perm", "manager", "chat"):
        if nonebot.get_plugin(name) is None:
            nonebot.load_plugin(f"amrita.plugins.{name}")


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


def _llm_config(**overrides):
    from amrita.plugins.chat.config import LLM_Config

    return LLM_Config(**overrides)


def test_config_field_defaults_to_keeping_the_old_behaviour():
    """默认开启：老部署升级后行为不变。"""
    assert _llm_config().agent_fallback_on_failure is True
    assert (
        _llm_config(agent_fallback_on_failure=False).agent_fallback_on_failure is False
    )


def test_strategy_selection_respects_the_switch():
    """开启回退时原样返回内置策略类；关闭后返回终止变体。"""
    from amrita.plugins.chat.handlers.chat.strategy import build_agent_strategy

    assert build_agent_strategy(_llm_config()) is ReActAgentStrategy
    variant = build_agent_strategy(_llm_config(agent_fallback_on_failure=False))
    assert variant is not ReActAgentStrategy
    assert issubclass(variant, ReActAgentStrategy)
    # 每轮都新建类会让 DI/类型缓存无谓增长，这里必须命中缓存
    assert build_agent_strategy(_llm_config(agent_fallback_on_failure=False)) is variant
    # 分类不变，workflow 依旧把它当 agent 分支跑
    assert variant.get_category() == ReActAgentStrategy.get_category()


def test_no_action_strategy_also_gets_the_variant():
    from amrita.plugins.chat.handlers.chat.strategy import build_agent_strategy

    variant = build_agent_strategy(
        _llm_config(agent_strategy="no-action", agent_fallback_on_failure=False)
    )
    assert issubclass(variant, NoActionAgentStrategy)
    assert variant.get_category() == "workflow"


def test_variant_aborts_instead_of_falling_back():
    """关闭回退时 ``on_exception`` 抛出 AgentRunAborted，而不是静默 return。"""
    from amrita.plugins.chat.handlers.chat.strategy import (
        AgentRunAborted,
        build_agent_strategy,
    )

    variant = build_agent_strategy(_llm_config(agent_fallback_on_failure=False))
    strategy = variant(_strategy_ctx())

    async def _run() -> None:
        await strategy.on_exception(RuntimeError("provider exploded"))

    with pytest.raises(AgentRunAborted):
        asyncio.run(_run())


def test_switch_on_keeps_the_silent_callback():
    """开启回退时沿用 Core 原行为：on_exception 不抛异常，交由兜底补全收场。"""
    from amrita.plugins.chat.handlers.chat.strategy import build_agent_strategy

    strategy = build_agent_strategy(_llm_config())(_strategy_ctx())
    assert asyncio.run(strategy.on_exception(RuntimeError("provider exploded"))) is None


def test_abort_does_not_replace_the_response():
    """终止路径不写 final_response，避免下游把兜底补全当成正常回复发出去。"""
    from amrita.plugins.chat.handlers.chat.strategy import (
        AgentRunAborted,
        build_agent_strategy,
    )

    variant = build_agent_strategy(_llm_config(agent_fallback_on_failure=False))
    ctx = _strategy_ctx()
    strategy = variant(ctx)

    async def _run() -> None:
        await strategy.on_exception(RuntimeError("model down"))

    with pytest.raises(AgentRunAborted):
        asyncio.run(_run())
    assert ctx.final_response is None


def test_cancellation_passes_through_untouched():
    """取消不是失败：CancelledError 原样透传，不能被包装成 AgentRunAborted。"""
    from asyncio import CancelledError

    from amrita.plugins.chat.handlers.chat.strategy import (
        AgentRunAborted,
        build_agent_strategy,
    )

    variant = build_agent_strategy(_llm_config(agent_fallback_on_failure=False))
    strategy = variant(_strategy_ctx())

    async def _run() -> None:
        await strategy.on_exception(CancelledError())

    with pytest.raises(CancelledError) as info:
        asyncio.run(_run())
    assert not isinstance(info.value, AgentRunAborted)
