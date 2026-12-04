"""Chat 插件数据后端（AmritaCore MemoryBackend 实现）"""

from amrita_core import MemoryModel
from amrita_core.base.backend import AbilityBackend, MemoryBackend
from amrita_core.contexts import AbilityContext
from amrita_core.preset import MultiPresetManager
from amrita_core.tools.manager import MultiToolsManager
from amrita_core.tools.mcp import MultiClientManager
from amrita_core.types import Message
from nonebot_plugin_amrita.memory import CachedUserDataRepository, MemorySchema

from .utils.context_store import fold_media_in_messages


class ChatMemoryBackend(MemoryBackend):
    """绑定本次会话已预加载/预处理的 ``MemorySchema`` 的记忆后端。

    与 ``nonebot_plugin_amrita.backends.AmritaMemoryBackend`` 同构：
    ``load_memory`` 返回预处理后的 ``memory_json``，``commit_memory``
    增量写回数据库。由 Core 工作流在 ``LOAD_STATE`` / ``COMMIT_MEMORY``
    节点自动调用，无需手动注入 / 回写 ``chat.data``。

    多模态约定：展开（占位符 -> 图片内容）在**聊天触发阶段**完成一次，本后端
    不碰图片二进制。``load_memory`` 只交付预展开好的视图（纯拷贝），
    ``commit_memory`` 的折叠是纯哈希运算（见 ``utils/context_store.py``）。
    """

    repo = CachedUserDataRepository()

    def __init__(self, memory: MemorySchema, memory_view: MemoryModel):
        self.memory_val = memory
        self.memory_view = memory_view

    async def load_memory(self, session_id: str) -> MemoryModel:
        del session_id
        #  纯拷贝，零图片 IO（必须拷贝：JINJA2_RENDER 会 append 本轮 user_input，直接返回共享对象会污染缓存）
        return self.memory_view.model_copy()

    @staticmethod
    def _is_empty_assistant_message(item: object) -> bool:
        """判定是否为空正文且无工具调用的 assistant 消息（避免污染上下文导致上游 400）。"""
        if not isinstance(item, Message) or item.role != "assistant":
            return False
        if item.tool_calls:
            return False
        content = item.content
        if content is None:
            return True
        if isinstance(content, str):
            return content.strip() == ""
        if isinstance(content, list):
            return len(content) == 0
        return False

    async def commit_memory(self, session_id: str, memory: MemoryModel) -> None:
        del session_id
        # 剔除空 content 且无 tool_calls 的 assistant 消息，防止写入空串污染后续请求
        memory.messages = [
            msg for msg in memory.messages if not self._is_empty_assistant_message(msg)
        ]
        #  图片内容 -> 占位符（纯函数，不读库、不入库）
        fold_media_in_messages(memory.messages)
        prev_memory = self.memory_val.memory_json
        if prev_memory is not memory:
            self.memory_val.memory_json = memory
        try:
            await self.repo.update_memory_data(self.memory_val)
        except BaseException:
            self.memory_val.memory_json = prev_memory
            raise


class NoopAbilityBackend(AbilityBackend):
    """能力后端：构建本插件的实际能力容器。

    其中 ``load_presets`` 构建并返回一个以配置选中预设为默认预设的
    ``MultiPresetManager``，由 Core 在 ``LOAD_STATE`` 节点抓取，从而
    彻底脱离全局单例 ``PresetManager``（其默认预设受热重载 / 脏状态影响，
    且 Core 已改为 FailFast）。

    ``load_tools`` 构建 faskill Skills 工具池：以全局 ``ToolsManager``
    单例为基底克隆注册表（copy+mixin），再把已发现技能混合进克隆返回——
    工具池包含全局工具池全部工具，同时不污染全局单例，由 Core 在
    ``LOAD_STATE`` 节点抓取后注入 ``AbilityContext.tools``。其余能力
    （MCP / ability）由 ``DatabackendOptions`` 决定是否抓取。
    """

    async def load_ability_all(self, session_id: str) -> AbilityContext:
        del session_id
        return AbilityContext()

    async def load_mcp_clients(self, session_id: str) -> MultiClientManager:
        del session_id
        return MultiClientManager()

    async def load_tools(self, session_id: str) -> MultiToolsManager:
        del session_id
        # 延迟导入避免与 config / skills 模块产生循环依赖
        from .skills import build_skill_tools

        return await build_skill_tools()

    async def load_presets(self, session_id: str) -> MultiPresetManager:
        del session_id
        # 延迟导入避免与 config 模块产生循环依赖
        from .config import config_manager

        manager = MultiPresetManager()
        # 磁盘预设即唯一来源（default 与普通预设无差别）；重名预设跳过
        registered: set[str] = set()
        for preset in await config_manager.get_all_presets(cache=True):
            if preset.name in registered:
                continue
            manager.add_preset(preset)
            registered.add(preset.name)
        # 默认预设：配置选中的预设（fix 回退保证存在）
        default = await config_manager.get_preset(
            config_manager.config.preset, fix=True, cache=True
        )
        if default is not None:
            manager.set_default_preset(default)
        return manager
