"""启动依赖：AmritaCore 运行时装配"""

from __future__ import annotations

from amrita_core import load_amrita, set_config
from nonebot import logger

from ..config import config_manager
from ..utils.mcp_boot import operation_lock, reload_mcp_servers, store


async def setup_core_runtime() -> None:
    """加载并装配 AmritaCore 运行时

    读取聊天插件配置，注入 AmritaCore 全局配置并加载其运行时。
    """
    config = await config_manager.safe_get_config()
    set_config(config.core)
    await load_amrita()

    async with operation_lock:
        mcp = config_manager.ins_config.mcp
        scripts = mcp.server_scripts
        if scripts is not None:
            try:
                store.migrate(scripts)
                mcp.server_scripts = None
                await config_manager.save_config()
            except Exception:
                mcp.server_scripts = scripts
                logger.error("MCP 迁移未完成，请检查旧服务列表和配置目录写入权限")
        await reload_mcp_servers()
