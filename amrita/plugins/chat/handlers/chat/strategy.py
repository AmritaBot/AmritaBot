"""Agent 策略选择与 workflow 装配（从原 chat.py 抽出）"""

from __future__ import annotations

from asyncio import CancelledError
from functools import cache
from typing import TYPE_CHECKING

from amrita_core.agent.strategy import AgentStrategy
from amrita_core.builtins.agent import (
    NoActionAgentStrategy,
    ReActAgentStrategy,
)
from amrita_core.chatmanager import _step_workflow_rendered

if TYPE_CHECKING:
    from amrita_core.chatmanager.chat_object import NodeComposeRendered
    from amrita_core.types import SendMessageWrap

    from ...config import LLM_Config

__all__ = [
    "AgentRunAborted",
    "build_agent_strategy",
    "build_workflow",
    "select_agent_strategy",
]


class AgentRunAborted(RuntimeError):
    """Agent 运行失败且配置禁止回退纯对话时抛出，直接终止本轮。

    ``context_snapshot`` 保存失败瞬间的工作上下文（框架随后会把
    ``WorkingState.context_wrap`` 回滚到本轮开头的 ``ctx_backup``，已完成的
    工具轮次会被覆盖）。适配器重试中间件用它还原现场后重入解释器；重试
    耗尽时 ``entry()`` 用它提交记忆，保留进度并如实提示请求失败。
    为 ``None`` 表示失败早于上下文就绪或快照不可用。
    """

    context_snapshot: "SendMessageWrap | None"

    def __init__(
        self, message: str, *, context_snapshot: "SendMessageWrap | None" = None
    ) -> None:
        super().__init__(message)
        self.context_snapshot = (
            context_snapshot.copy() if context_snapshot is not None else None
        )


def _working_context_snapshot(strategy: AgentStrategy) -> "SendMessageWrap | None":
    """从策略实例回溯到 ``ChatObject._di_working.context_wrap``，失败返回 None。"""
    chat = getattr(strategy, "chat_object", None)
    working = getattr(chat, "_di_working", None)
    return getattr(working, "context_wrap", None)


def _no_fallback_exception_handler(base: type[AgentStrategy]):
    """生成覆盖 ``on_exception`` 的实现：策略失败即终止，跳过纯对话兜底。

    必须挂在 ``on_exception`` 上：``single_execute`` 抛出的异常会被框架
    当成可兜底的失败（回滚 + ``return False``），只有 ``on_exception``
    位于兜底之前。
    """

    async def on_exception(self: AgentStrategy, exc: BaseException) -> None:
        await base.on_exception(self, exc)
        if isinstance(exc, CancelledError):
            # 取消不是失败：照原样抛出，交回 entry() 的 CancelledError 分支静默收场
            raise exc
        # on_exception 在框架回滚 context_wrap 之前被调用，此刻上下文仍含
        # 本轮已完成的工具轮次；先快照再抛，供重试中间件 / 失败收尾使用。
        raise AgentRunAborted(
            f"Agent 运行失败，已按配置终止本轮（不回退纯对话）：{exc}",
            context_snapshot=_working_context_snapshot(self),
        ) from exc

    return on_exception


@cache
def _no_fallback_strategy(base: type[AgentStrategy]) -> type[AgentStrategy]:
    """为给定策略类生成「失败即终止」的变体（按基类缓存，避免每轮建新类）。"""
    return type(
        f"NoFallback{base.__name__}",
        (base,),
        {
            "__module__": __name__,
            "__doc__": base.__doc__,
            "on_exception": _no_fallback_exception_handler(base),
        },
    )


def build_agent_strategy(config: LLM_Config) -> type[AgentStrategy]:
    """按配置装配 Agent 策略类，并按 ``agent_fallback_on_failure`` 决定失败语义。

    Args:
        config: chat 插件的 LLM 配置段

    Returns:
        策略类；关闭回退时返回在 ``on_exception`` 里直接终止的变体
    """
    base = select_agent_strategy(config.agent_strategy)
    if config.agent_fallback_on_failure:
        return base
    return _no_fallback_strategy(base)


def select_agent_strategy(name: str) -> type[AgentStrategy]:
    """根据配置选择 Agent 执行策略类

    ``hybrid-react`` 归并到 ``ReActAgentStrategy``：AmritaCore 1.0 移除了
    ``HybridReActAgentStrategy``，而前者现在同样以
    ``assistant(tool_calls)`` + ``tool`` 消息对表达调用与结果，
    ``get_category()`` 仍为 ``agent-mixed``。

    Args:
        name: 策略名（react / hybrid-react / no-action）

    Returns:
        对应策略类

    Raises:
        ValueError: 未知策略名
    """
    match name:
        case "react" | "hybrid-react":
            return ReActAgentStrategy
        case "no-action":
            return NoActionAgentStrategy
        case _:
            raise ValueError(f"Invalid agent strategy: {name}")


def build_workflow(agent_workflow: str) -> NodeComposeRendered | None:
    """装配 workflow：仅 step-react 模式使用预编译工作流

    Args:
        agent_workflow: 配置的工作流名

    Returns:
        预编译渲染的工作流，非 step-react 时返回 None
    """
    return _step_workflow_rendered if agent_workflow == "step-react" else None
