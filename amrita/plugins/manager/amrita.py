"""Amrita 信息命令：-v 与 -p 互斥，未识别事件不猜平台来路。"""

from __future__ import annotations

import platform
from importlib import metadata
from typing import cast

from arclet.alconna import Alconna, Option
from nonebot.adapters import Bot, Event
from nonebot_plugin_alconna import AlconnaResult, CommandResult, on_alconna
from pydantic import BaseModel

from amrita.config import get_amrita_config
from amrita.platform import registry
from amrita.plugins.menu.models import MatcherData
from amrita.utils.utils import get_amrita_version, get_core_version, get_sense_version

amrita_cmd = on_alconna(
    Alconna("amrita", Option("-v"), Option("-p")),
    aliases={"Amrita", "版本", "关于"},
    use_cmd_start=True,
    priority=10,
    block=True,
    default_state=MatcherData(
        name="Amrita 信息",
        description="查看 Amrita 版本与环境信息",
        usage="/amrita [-v|-p]",
    ).model_dump(),
)


def _major_version(version: str) -> str:
    """版本串异常时原样兜底，不猜数字。"""
    normalized = version.strip().lstrip("vV")
    major = normalized.split(".", 1)[0]
    return major or normalized or "unknown"


def _resolve_origin(bot: Bot, event: Event) -> tuple[str, str]:
    """未识别的事件一律 unknown，不拿适配器显示名冒充协议。"""
    port = registry.resolve(cast(BaseModel, event), bot)
    if port is None:
        return "unknown", "unknown"
    return port.name, port.adapter


@amrita_cmd.handle()
async def _(
    bot: Bot,
    event: Event,
    result: CommandResult = AlconnaResult(),
) -> None:
    conf = get_amrita_config()
    if conf.no_amrita_flag:
        return

    verbose = bool(result.result.find("v"))
    show_origin = bool(result.result.find("p"))
    if verbose and show_origin:
        await amrita_cmd.finish("参数不合法。")

    if show_origin:
        platform_name, adapter_name = _resolve_origin(bot, event)
        await amrita_cmd.finish(f"平台类型: {platform_name}\n具体协议: {adapter_name}")

    if verbose:
        nb_version = metadata.version("nonebot2")

        os_name = platform.system()  # Linux / Windows / Darwin
        lines = [
            f"系统环境: {os_name}",
            f"Amrita版本: v{get_amrita_version()}",
            f"Core运行时版本: v{get_core_version()} (Sense: v{get_sense_version()})",
            f"NoneBot2版本: v{nb_version}",
        ]
        await amrita_cmd.finish("\n".join(lines))

    await amrita_cmd.finish(f"Amrita V{_major_version(get_amrita_version())}")
