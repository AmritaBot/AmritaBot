from __future__ import annotations

from amrita_core.tools.mcp import ClientManager
from nonebot.adapters import Bot
from nonebot.matcher import Matcher
from nonebot_plugin_alconna import AlconnaResult, CommandResult

from amrita.platform.di import EnvelopeNBDep
from amrita.platform.dto import PRIVATE, Envelope
from amrita.plugins.chat.config import config_manager
from amrita.plugins.chat.mcp_store import legacy_spec
from amrita.plugins.chat.utils import mcp_boot as mcp
from amrita.utils.send import send_forward_msg

from ._alconna import extract_raw_args


async def mcp_command(
    bot: Bot,
    env: EnvelopeNBDep,
    matcher: Matcher,
    result: CommandResult = AlconnaResult(),
):
    arg_list = extract_raw_args(result).strip().split(maxsplit=1)
    match len(arg_list):
        case 0:
            await matcher.finish(
                "❌ 缺少参数！\n可用：\n\n"
                "   stats [-d|--details]\n"
                "   add <server_script>\n"
                "   del <id|name|server_script>\n"
                "   reload\n"
                "   deep-reload"
            )
        case 1 | 2:
            if arg_list[0] == "stats":
                return await mcp_status(bot, matcher, env, arg_list[1:])
            elif arg_list[0] == "reload":
                return await reload(matcher)
            elif arg_list[0].replace("_", "-") == "deep-reload":
                return await reload(matcher, deep=True)
            elif len(arg_list) == 2:
                if arg_list[0] in ("add", "添加"):
                    return await add_mcp_server(matcher, bot, env, arg_list[1])
                elif arg_list[0] in ("del", "删除"):
                    return await del_mcp_server(matcher, arg_list[1])

    await matcher.finish("参数数量或类型错误，请检查命令格式。")


async def mcp_status(bot: Bot, matcher: Matcher, env: Envelope, arg: list[str]):
    arg_text = arg[0] if arg else ""
    states = mcp.store.list_specs()
    tools_count = len(ClientManager().name_to_clients)
    mcp_server_counts = len(states)
    tools_mapping_count = len(ClientManager().tools_remapping)
    lines = [
        "MCP状态统计",
        f"MCP Servers: {mcp_server_counts}",
        f"MCP Tools: {tools_count}",
        f"MCP Tools(Mapped): {tools_mapping_count}",
    ]
    for key, spec in states.items():
        state = mcp.server_info(key, spec)
        detail = state["error"] or (
            f"{state['tools_count']} 个工具"
            if state["status"] == "connected"
            else "未连接"
        )
        lines.append(f"{spec.identifier}（{key}）：{detail}")
    std_txt = "\n".join(lines)
    if arg_text in ("-d", "--detail", "--details"):
        if env.scope.kind != PRIVATE:
            await matcher.finish("-d只允许在私聊执行来避免安全问题")
        detailed_info = [
            std_txt,
            *[
                f"Server@{client.name} Tools: \n".join(
                    [
                        f" - {tool.function.name}:{tool.function.description}\n"
                        for tool in client.openai_tools
                    ]
                )
                for client in ClientManager().clients
            ],
        ]

        await send_forward_msg(
            bot,
            env,
            "Amrita-MCP",
            env.self_id or str(bot.self_id),
            detailed_info,
        )
    else:
        await matcher.finish(std_txt)


async def add_mcp_server(matcher: Matcher, bot: Bot, env: Envelope, mcp_server: str):
    del bot, env
    if not config_manager.ins_config.mcp.enabled:
        await matcher.finish("请先启用 MCP 客户端")
    try:
        async with mcp.operation_lock:
            key = await mcp.save_server(legacy_spec(mcp_server))
    except (ValueError, OSError):
        await matcher.finish("添加失败，请检查服务地址、连接和配置目录权限")
    await matcher.send(f"添加成功（{key}）")


async def del_mcp_server(matcher: Matcher, mcp_server: str) -> None:
    async with mcp.operation_lock:
        specs = mcp.store.list_specs()
        key = next((k for k, s in specs.items() if s.name == mcp_server), mcp_server)
        if key not in specs:
            try:
                name = legacy_spec(mcp_server).name
            except ValueError:
                name = None
            key = next((k for k, s in specs.items() if s.name == name), key)
        if key not in specs:
            await matcher.finish("MCP 服务不存在")
        await mcp.delete_server(key)
    await matcher.send(f"删除成功：{key}")


async def reload(matcher: Matcher, *, deep: bool = False) -> None:
    async with mcp.operation_lock:
        report = await mcp.reload_mcp_servers(reset_remapping=deep)
    await matcher.send(f"重载{'成功' if report.ok else '部分失败'}：{report.summary()}")
