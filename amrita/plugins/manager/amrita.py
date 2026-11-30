"""Amrita 信息命令：默认只报主版本号，-v 展开详情，-p 查看来路平台。"""

from __future__ import annotations

import platform
from importlib import metadata

from arclet.alconna import Alconna, Option
from nonebot.adapters import Bot
from nonebot_plugin_alconna import AlconnaResult, CommandResult, on_alconna

from amrita.config import get_amrita_config
from amrita.platform.di import OptionalEnvelopeNBDep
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
    """只取主版本号；版本串缺失或格式异常时原样兜底。"""
    normalized = version.strip().lstrip("vV")
    major = normalized.split(".", 1)[0]
    return major or normalized or "unknown"


def _resolve_origin(bot: Bot, env) -> tuple[str, str]:
    """返回 (平台类型, 具体协议)。

    优先用平台层归一化后的结果；事件没被任一端口识别时，
    平台留 unknown，协议退化为适配器显示名，不猜测平台。
    """
    if env is not None:
        return env.scope.platform, env.adapter or "unknown"
    adapter_name = "unknown"
    adapter = getattr(bot, "adapter", None)
    getter = getattr(adapter, "get_name", None)
    if callable(getter):
        try:
            adapter_name = str(getter())
        except Exception:
            adapter_name = type(adapter).__name__
    return "unknown", adapter_name


@amrita_cmd.handle()
async def _(
    bot: Bot,
    env: OptionalEnvelopeNBDep,
    result: CommandResult = AlconnaResult(),
):
    conf = get_amrita_config()
    if conf.no_amrita_flag:
        return

    verbose = bool(result.result.find("v"))
    show_origin = bool(result.result.find("p"))
    if verbose and show_origin:
        await amrita_cmd.finish("参数不合法。")

    if show_origin:
        platform_name, adapter_name = _resolve_origin(bot, env)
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
