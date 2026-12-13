"""上下文构建工具

build_train_dict(): 构建与 chat 主流程完全一致的 system prompt（含格式说明与 EXTRA 规则）
"""

from __future__ import annotations

from nonebot.adapters import Event as BaseEvent
from nonebot_plugin_amrita.memory import MemorySchema

from amrita.platform.dto import Envelope
from amrita.platform.shim import envelope_from

from ..config import Config, config_manager
from ..skills import build_skill_usage_prompt


def _format_desc_xml() -> str:
    """XML 消息格式说明（与 chat 主流程一致）"""
    return (
        "你的工作环境是一个社交软件。**输入**的聊天记录使用 XML 标签标记：\n"
        '  <msg role="群主/管理员/普通成员/自己" name="昵称" uid="QQ号" '
        'time="2026-09-19 Saturday 15:24:37">\n'
        "  消息内容（多行）\n"
        "  </msg>\n"
        "time 属性是消息发送时间（北京时间，24 小时制），"
        "可据此判断消息的先后顺序与间隔。\n"
        "引用消息使用 <ref name='...' uid='...'>...</ref> 包裹。\n"
        "你的**输出**必须是纯自然语言文本，**严禁**输出任何 XML 标签、属性或类似的结构化标记。\n"
        "正确示例：\n"
        "  输入：<msg role='普通成员' name='张三' uid='12345'>今天天气真好</msg>\n"
        "  输出：今天天气真好呢。\n"
        "错误示例（**禁止**）：\n"
        "  输入：<msg role='普通成员' name='张三' uid='12345'>今天天气真好</msg>\n"
        "  输出：<msg role='自己' name='爱丽丝' uid='67890'>是啊，阳光明媚。</msg>\n"
    )


def _format_desc_legacy() -> str:
    """legacy 消息格式说明（与 chat 主流程一致）"""
    return (
        "你的工作环境是一个社交软件。所有**输入**的聊天记录遵循以下格式：\n"
        "- 每条消息以 [身份][时间] 开头，方括号内分别是消息发送者的身份标记"
        "（群主/管理员/普通成员/自己）与发送时间（北京时间，24 小时制）\n"
        "- 时间后跟 [昵称（QQ号）] 再跟 说:内容\n"
        "  示例: [普通成员][2026-09-19 Saturday 15:24:37][张三（12345）]说:今天天气真好\n"
        "- 用户输入中已对特殊字符做了全角转义（［ ］ 说：），避免与格式标记混淆\n"
        "你的**输出**必须是纯自然语言文本，**严禁**使用上述方括号或“说:”格式，也不能添加任何身份、时间、昵称或QQ号标记。\n"
        "正确示例：\n"
        "  输入：[普通成员][2026-09-19 Saturday 15:24:37][张三（12345）]说:今天天气真好\n"
        "  输出：今天天气真好呢。\n"
        "错误示例（**禁止**）：\n"
        "  输入：[普通成员][2026-09-19 Saturday 15:24:37][张三（12345）]说:今天天气真好\n"
        "  输出：[自己][2026-09-19 Saturday 15:24:38][爱丽丝（67890）]说:是啊，阳光明媚。\n"
    )


def _resolve_train_context(
    target: Envelope | BaseEvent,
) -> tuple[bool, str, str, str]:
    """提取 system prompt 所需的 (is_group, self_id, user_id, user_name)。"""
    env = (
        target if isinstance(target, Envelope) else envelope_from(target, strict=False)
    )
    if env is not None:
        return (
            env.is_group,
            env.self_id,
            env.actor.user_id,
            env.actor.nickname or "",
        )
    is_group = bool(getattr(target, "group_id", None))
    self_id = str(getattr(target, "self_id", ""))
    user_id = str(getattr(target, "user_id", ""))
    sender = getattr(target, "sender", None)
    user_name = str(getattr(sender, "nickname", "") or "")
    return is_group, self_id, user_id, user_name


async def build_train_dict(
    event: Envelope | BaseEvent, memory: MemorySchema, config: Config
) -> dict[str, str]:
    """构建 system prompt（与 chat 主流程完全一致）

    Args:
        event: 归一化信封或原始消息事件
        memory: 用户记忆（用于 EXTRA 规则拼接）
        config: 插件配置

    Returns:
        {"role": "system", "content": train_content}
    """
    is_group, self_id, user_id, user_name = _resolve_train_context(event)
    train = config_manager.group_train if is_group else config_manager.private_train
    format_desc = (
        _format_desc_xml()
        if config.function.message_type == "xml"
        else _format_desc_legacy()
    )
    train_content = (
        "<SCHEMA_EXTENSIONS>\n"
        + "你在纯文本环境工作，不允许使用MarkDown回复。"
        + f"<IO_REQUIREMENT>\n{format_desc}\n</IO_REQUIREMENT>"
        + "请以你自己的角色身份参与讨论，交流时不同话题尽量不使用相似句式回复。"
        + "`<EXTRA>`规则仅作为补充，如果与EXTRA规则上文有冲突，请遵循上文规则。"
        + "\n</SCHEMA_EXTENSION>\n"
        + (
            train["content"]
            .replace("{self_id}", self_id)
            .replace("{user_id}", user_id)
            .replace("{user_name}", user_name)
        )
        + (
            f"<EXTRA>\n（此处是EXTRA规则，如果与上文有任何冲突，请忽略此EXTRA规则）\n{memory.extra_prompt}\n</EXTRA>"
            if config.function.allow_custom_prompt
            else ""
        )
        + (await build_skill_usage_prompt())
    )
    return {"role": "system", "content": train_content}
