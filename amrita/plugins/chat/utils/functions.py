from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any

import pytz
from amrita_core.utils import remove_think_tag
from amrita_sense.logging import debug_log
from nonebot import logger
from nonebot.adapters import Bot as BaseBot
from nonebot.adapters import Event as BaseEvent

from amrita.platform import registry
from amrita.platform.dto import Envelope, Part
from amrita.platform.shim import envelope_from

from ..config import config_manager


async def is_member(event: Envelope | BaseEvent, bot: BaseBot) -> bool:
    """判断用户是否为群组普通成员"""
    env = event if isinstance(event, Envelope) else envelope_from(event, strict=False)
    if env is not None:
        actor = env.actor
        if not actor.role_known and env.is_group:
            port = registry.get_adapter(env.adapter) if env.adapter else None
            if port is None:
                port = registry.resolve_bot(bot)
            if port is not None:
                try:
                    actor = await port.resolve_role(bot, env.scope, actor)
                except Exception:
                    logger.warning(
                        f"获取群成员信息失败: {env.scope.id} {env.actor.user_id}"
                    )
        return env.is_group and actor.role_known and actor.role == "member"

    sender = getattr(event, "sender", None)
    user_role = getattr(sender, "role", None)
    if not user_role:
        get_member_info = getattr(bot, "get_group_member_info", None)
        group_id = getattr(event, "group_id", None)
        user_id = getattr(event, "user_id", None)
        if get_member_info is not None and group_id is not None and user_id is not None:
            info = await get_member_info(group_id=group_id, user_id=user_id)
            user_role = info.get("role") if isinstance(info, Mapping) else None
    return user_role == "member"


def is_card_only_message(message: Sequence[Part] | Iterable[Any]) -> bool:
    """消息只含 xml/json 卡片（纯空白 text 不计）"""
    kinds: set[str] = set()
    for item in message:
        if isinstance(item, Part):
            if item.kind == "text" and not item.value.strip():
                continue
            kinds.add(item.kind)
            continue
        seg_type = getattr(item, "type", None)
        if seg_type is None:
            continue
        data = getattr(item, "data", None)
        if (
            seg_type == "text"
            and not str(
                (data if isinstance(data, Mapping) else {}).get("text", "")
            ).strip()
        ):
            continue
        kinds.add(str(seg_type))
    return bool(kinds) and kinds <= {"xml", "json"}


def format_datetime_timestamp(time: int) -> str:
    """将时间戳格式化为日期、星期和时间字符串"""
    now = datetime.fromtimestamp(time)
    formatted_date = now.strftime("%Y-%m-%d")
    formatted_weekday = now.strftime("%A")
    formatted_time = now.strftime("%I:%M:%S %p")
    return f"[{formatted_date} {formatted_weekday} {formatted_time}]"


def split_message_into_chats(text: str, max_length: int = 100) -> list[str]:
    """
    根据标点符号分割文本为句子

    Args:
        text: 要分割的文本
        max_length: 单个句子的最大长度，默认100个字符

    Returns:
        list[str]: 分割后的句子列表
    """
    if not text or not text.strip():
        return []

    sentences = []
    start = 0
    for match in config_manager.config.function.pattern.finditer(text):
        end = match.end()
        if sentence := text[start:end].strip():
            sentences.append(sentence)
        start = end

    # 处理剩余部分
    if start < len(text):
        if remaining := text[start:].strip():
            sentences.append(remaining)

    # 处理过长的句子
    result = []
    for sentence in sentences:
        if len(sentence) <= max_length:
            result.append(sentence)
        else:
            # 如果句子过长且没有适当的分隔点，按最大长度切分
            chunks = [
                sentence[i : i + max_length]
                for i in range(0, len(sentence), max_length)
            ]
            result.extend(chunks)

    return result


async def synthesize_forward_message(forward_msg: Any, bot: BaseBot) -> str:
    """合成消息数组内容为字符串
    这是一个示例的消息集合/数组：
    [
        {
            "type": "node",
            "data": {
                "user_id": "10001000",
                "nickname": "某人",
                "content": "[CQ:face,id=123]哈喽～",
            }
        },
        {
            "type": "node",
            "data": {
                "user_id": "10001001",
                "nickname": "某人",
                "content": [
                    {"type": "face", "data": {"id": "123"}},
                    {"type": "text", "data": {"text": "哈喽～"}},
                ]
            }
        }
    ]
    """
    result = ""
    get_forward_msg = getattr(bot, "get_forward_msg", None)
    for segment in forward_msg:
        try:
            if isinstance(segment["data"], str):
                try:
                    segment["data"] = json.loads(segment["data"])
                except Exception:
                    result += segment["data"] + "<!--该消息段无法被解析-->"
            nickname: str = segment["data"]["nickname"]
            qq: str = segment["data"]["user_id"]
            result += f"[{nickname}({qq})]说："
            if isinstance(segment["data"]["content"], str):
                result += f"{segment['data']['content']}"
            elif isinstance(segment["data"]["content"], list):
                for segments in segment["data"]["content"]:
                    match segments["type"]:
                        case "text":
                            result += f"{segments['data']['text']}"
                        case "at":
                            result += f" [@{segments['data']['qq']}]"
                        case "forward":
                            if get_forward_msg is not None:
                                nested = await get_forward_msg(
                                    id=segments["data"]["id"]
                                )
                                result += f"\\（合并转发:{await synthesize_forward_message(nested, bot)}）\\"
        except Exception as e:
            logger.opt(colors=True, exception=e, raw=True).warning(
                f"解析消息时出错：{e!s}'"
            )
            result += f"\n<!--该消息段无法被解析--><origin>{segment!s}</origin>"
        result += "\n"
    return result


async def synthesize_message(
    message: Sequence[Part] | Iterable[Any], bot: BaseBot | None = None
) -> str:
    """合成消息内容为字符串（支持平台 Part 序列与旧适配器消息段）"""
    content = ""
    get_forward_msg = getattr(bot, "get_forward_msg", None) if bot is not None else None
    for item in message:
        if isinstance(item, Part):
            if item.kind == "text":
                content += item.value
            elif item.kind == "at":
                raw_data = item.meta.get("data")
                name = (
                    raw_data.get("name")
                    if isinstance(raw_data, Mapping)
                    else item.meta.get("name")
                )
                if name:
                    content += f"\\（at: @{name}({item.value}))"
                else:
                    content += f"\\（at: @{item.value})"
            elif (
                item.kind == "forward"
                and config_manager.config.function.synthesize_forward_message
                and bot is not None
                and get_forward_msg is not None
            ):
                raw_data = item.meta.get("data")
                forward_id = (
                    raw_data.get("id") if isinstance(raw_data, Mapping) else None
                ) or item.value
                if forward_id:
                    forward = await get_forward_msg(id=forward_id)
                    debug_log(str(forward))
                    content += (
                        " \\（合并转发\n"
                        + await synthesize_forward_message(forward, bot)
                        + "）\\\n"
                    )
            continue

        seg_type = getattr(item, "type", None)
        data = getattr(item, "data", None)
        if not isinstance(data, Mapping):
            continue
        if seg_type == "text":
            content += str(data.get("text", ""))
        elif seg_type == "at":
            content += f"\\（at: @{data.get('name')}(QQ:{data.get('qq', '')}))"
        elif (
            seg_type == "forward"
            and config_manager.config.function.synthesize_forward_message
            and bot is not None
            and get_forward_msg is not None
        ):
            forward = await get_forward_msg(id=data["id"])
            debug_log(str(forward))
            content += (
                " \\（合并转发\n"
                + await synthesize_forward_message(forward, bot)
                + "）\\\n"
            )
    return content


def split_list(lst: list, threshold: int) -> list[Any]:
    """将列表分割为多个子列表，每个子列表长度不超过阈值"""
    if len(lst) <= threshold:
        return [lst]
    return [lst[i : i + threshold] for i in range(0, len(lst), threshold)]


def format_current_datetime(utc_time: datetime | None = None) -> str:
    """当前时间，格式 ``YYYY-MM-DD 星期 HH:MM:SS``（Asia/Shanghai，不带方括号）"""
    utc_time = utc_time or datetime.now(pytz.utc)
    now = utc_time.astimezone(pytz.timezone("Asia/Shanghai"))
    formatted_date = now.strftime("%Y-%m-%d")
    formatted_weekday = now.strftime("%A")
    formatted_time = now.strftime("%H:%M:%S")
    return f"{formatted_date} {formatted_weekday} {formatted_time}"


def get_current_datetime_timestamp(utc_time: datetime | None = None) -> str:
    """获取当前时间并格式化为日期、星期和时间字符串（带方括号，供 legacy 文本格式使用）"""
    return f"[{format_current_datetime(utc_time)}]"


async def get_friend_name(qq_number: int | str, bot: BaseBot) -> str:
    """获取好友昵称"""
    get_friend_list = getattr(bot, "get_friend_list", None)
    if get_friend_list is None:
        return ""
    friend_list = await get_friend_list()
    target = str(qq_number)
    return next(
        (
            str(friend.get("nickname", ""))
            for friend in friend_list
            if isinstance(friend, Mapping) and str(friend.get("user_id")) == target
        ),
        "",
    )


__all__ = ["remove_think_tag"]
