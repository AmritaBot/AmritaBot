"""出站与入站端口：Sender / PlatformPort，能力表如实声明平台能做什么。"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Protocol, runtime_checkable

from nonebot.adapters import Bot
from pydantic import BaseModel
from typing_extensions import Self

from .dto import Actor, Envelope, Part, Scope

# 出站能力名
CAP_TEXT = "text"
CAP_IMAGE = "image"
CAP_AT = "at"
CAP_REPLY = "reply"
CAP_RECALL = "recall"
CAP_FORWARD = "forward"  # 合并转发（QQ 系 OneBot / Milky 等）
# 预留：暂未由 QQ 侧实现，给 Telegram 这类平台留位
CAP_THREAD = "thread"  # 发到话题/子区
CAP_EDIT = "edit"  # 编辑已发送消息
CAP_TYPING = "typing"  # "正在输入"指示
CAP_MARKUP = "markup"  # 按钮 / 内联键盘


class CapabilityMissing(RuntimeError):
    """调用了平台不支持的能力。

    业务层应当先查 ``sender.capabilities``；直接调用是编码错误而非运行期异常。
    """


class MessageIds(tuple[str, ...]):
    """一次富消息发送产生的消息 id 序列。

    1.22.4 起 ``send_parts`` 由「单个 id」收口为「id 元组」，但插件生态里仍有代码
    把返回值当字符串用。这里保留一条显式的兼容路径：``str()`` / ``int()`` 取第一条，
    空结果分别为 ``""`` 与 ``ValueError``，与旧契约的行为一致；新代码请用 ``first``
    或直接遍历。
    """

    __slots__ = ()

    def __new__(cls, ids: Iterable[str] | str = ()) -> Self:
        # 传进来一个裸字符串时按「单个 id」处理，避免被拆成字符
        if isinstance(ids, str):
            ids = (ids,) if ids else ()
        return super().__new__(cls, ids)

    @property
    def first(self) -> str:
        """第一条消息 id；没有发出任何消息时为空串。"""
        return self[0] if self else ""

    def __str__(self) -> str:
        return self.first

    def __int__(self) -> int:
        return int(self.first)


class PartialSendError(RuntimeError):
    """拆成多条发送时只成功了一部分。

    ``sent_ids`` 是**已经送达**的消息 id：调用方重试前应先据此去重或撤回，
    否则接收方会看到重复内容。``cause`` 是导致中断的原始异常。
    """

    def __init__(self, sent_ids: Iterable[str], cause: BaseException) -> None:
        self.sent_ids = MessageIds(sent_ids)
        self.cause = cause
        super().__init__(
            f"only {len(self.sent_ids)} message(s) were sent before the failure: {cause}"
        )


@runtime_checkable
class Sender(Protocol):
    """出站端口：只暴露能力，不暴露具体 Bot。"""

    capabilities: frozenset[str]

    def supports(self, capability: str) -> bool: ...

    async def send_text(
        self,
        text: str,
        *,
        reply_to: str | None = None,
        thread: str | None = None,
    ) -> str:
        """发送纯文本，返回消息 id（不可用时返回空串）。"""
        ...

    async def send_parts(
        self,
        parts: Sequence[Part],
        *,
        reply_to: str | None = None,
        thread: str | None = None,
    ) -> MessageIds:
        """发送富消息体，返回发送产生的消息 id（不支持的能力显式抛 CapabilityMissing）。

        若消息被拆成多条、且中途失败，抛 :class:`PartialSendError`，
        其 ``sent_ids`` 保留此前已送达的 id，调用方据此避免重发。
        """
        ...

    async def send_forward(
        self,
        nodes: Sequence[Part],
        *,
        name: str = "",
        uin: str = "",
    ) -> str:
        """发送合并转发消息；需要 ``CAP_FORWARD``。"""
        ...

    async def recall(self, message_id: str) -> bool:
        """撤回消息，成功返回 True；平台不支持或过期返回 False。"""
        ...

    async def edit(self, message_id: str, parts: Sequence[Part]) -> bool:
        """编辑已发送消息；需要 ``CAP_EDIT``。"""
        ...

    async def typing(self) -> None:
        """发送"正在输入"指示；需要 ``CAP_TYPING``，失败静默。"""
        ...


@runtime_checkable
class PlatformPort(Protocol):
    """入站端口：一个 platform 下可以有多个 adapter 实现。"""

    name: str
    adapter: str

    def match(self, raw_event: BaseModel, bot: Bot | None = None) -> bool: ...

    def to_envelope(self, raw_event: BaseModel, bot: Bot | None = None) -> Envelope: ...

    def sender(self, bot: Bot, scope: Scope) -> Sender: ...

    async def resolve_role(self, bot: Bot, scope: Scope, actor: Actor) -> Actor:
        """事件没带角色时向平台查询，返回补全后的 Actor。

        查不到、平台不支持、或本来就有角色时，原样返回 ``actor``。
        实现方可以自行缓存，但不得改变"查不到就是查不到"的语义——
        绝不猜测成 admin。
        """
        ...


class BaseSender:
    """Sender 的公共部分：能力判定、缺能力报错、可选能力的默认实现。"""

    capabilities: frozenset[str] = frozenset()

    def supports(self, capability: str) -> bool:
        return capability in self.capabilities

    def _require(self, capability: str) -> None:
        if capability not in self.capabilities:
            raise CapabilityMissing(
                f"platform does not support {capability!r}: {sorted(self.capabilities)}"
            )

    async def send_forward(
        self,
        nodes: Sequence[Part],
        *,
        name: str = "",
        uin: str = "",
    ) -> str:
        self._require(CAP_FORWARD)
        raise NotImplementedError

    async def edit(self, message_id: str, parts: Sequence[Part]) -> bool:
        if not self.supports(CAP_EDIT):
            return False
        raise NotImplementedError

    async def typing(self) -> None:
        if not self.supports(CAP_TYPING):
            return
        raise NotImplementedError
