"""MCP 配置与连接的同步入口。命令和 WebUI 共用操作锁，凭据只在建连时展开。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from amrita_core import MCPServerSpec
from amrita_core.tools.mcp import ClientManager
from exceptiongroup import BaseExceptionGroup
from nonebot import logger
from nonebot_plugin_uniconf.manager import replace_env_vars

from ..config import CONFIG_DIR, config_manager
from ..mcp_store import MCPStore, parse_spec, spec_data

MCP_INIT_TIMEOUT = 30
store = MCPStore(CONFIG_DIR / "mcp")
operation_lock = asyncio.Lock()
_errors: dict[str, str] = {}
_active: dict[str, MCPServerSpec] = {}


@dataclass
class MCPLoadReport:
    """一批 MCP 服务的加载结果。"""

    loaded: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.failed

    def summary(self) -> str:
        """一行摘要，供命令与日志使用。"""
        text = f"成功 {len(self.loaded)} 个，失败 {len(self.failed)} 个"
        if self.failed:
            text += "：" + "；".join(f"{s}（{e}）" for s, e in self.failed)
        return text


def _discard_partial(manager: ClientManager, before: set[str]) -> None:
    """撤掉本次失败尝试留在工具池里、没有路由映射的幽灵工具。

    只删「快照之后新出现且没有 ``name_to_clients`` 映射」的工具：并发的另一次
    加载已注册成功的工具带着映射，不会被误删。
    """
    try:
        added = set(manager.tools_manager.get_tools()) - before
        for name in added - set(manager.name_to_clients):
            manager.tools_manager.remove_tool(name)
            if remap := manager.tools_remapping.pop(name, None):
                manager.reversed_remappings.pop(remap, None)
    except Exception as e:
        #  清理本身失败也不能盖过原始错误，记一笔就放过
        logger.opt(exception=e).warning("清理 MCP 半成品工具失败")


def server_info(server_id: str, spec: MCPServerSpec) -> dict[str, Any]:
    """只公开可编辑的非凭据字段，避免通过列表读取认证信息。"""
    public = spec.model_dump(
        include={
            "name",
            "transport",
            "url",
            "command",
            "args",
            "cwd",
            "timeout",
            "connection_ttl",
            "verify",
        },
        exclude_none=True,
    )
    for key in ("auth", "headers", "env"):
        public[f"has_{key}"] = bool(getattr(spec, key))
    connected = server_id in _active
    status = (
        "disabled"
        if not config_manager.ins_config.mcp.enabled
        else ("connected" if connected else "disconnected")
    )
    return {
        "id": server_id,
        "spec": public,
        "tools_count": sum(
            owner.name == spec.name
            for owner in ClientManager().name_to_clients.values()
        )
        if connected
        else 0,
        "status": status,
        "error": _errors.get(server_id),
    }


def edited_spec(data: dict[str, Any], old: MCPServerSpec | None) -> MCPServerSpec:
    """空值清除凭据，缺省则保留；目标变化时不自动转发旧凭据。"""
    if old is not None:
        changed = (
            any(data.get(k) != getattr(old, k) for k in ("command", "url"))
            or (data.get("args") or []) != old.args
            or data.get("cwd") != old.cwd
        )
        for key in ("auth", "headers", "env"):
            value = getattr(old, key)
            if value and key not in data:
                if changed:
                    raise ValueError("目标变更，请重新填写或清空凭据")
                data[key] = spec_data(old)[key]
    return parse_spec(data)


async def _connect(server_id: str, spec: MCPServerSpec) -> None:
    manager = ClientManager()
    before = set(manager.tools_manager.get_tools())
    try:
        raw = spec_data(spec)
        resolved = parse_spec({**replace_env_vars(raw), "name": spec.name})
        await asyncio.wait_for(manager.register(resolved), MCP_INIT_TIMEOUT)
    except asyncio.CancelledError:
        _discard_partial(manager, before)
        raise
    except (Exception, BaseExceptionGroup) as exc:
        _discard_partial(manager, before)
        reason = (
            "初始化超时"
            if isinstance(exc, (TimeoutError, asyncio.TimeoutError))
            else f"连接失败（{type(exc).__name__}）"
        )
        _errors[server_id] = reason
        logger.warning(f"MCP 服务 {spec.identifier} {reason}")
        raise ValueError(reason) from None
    _errors.pop(server_id, None)
    _active[server_id] = spec


async def _disconnect(server_id: str) -> None:
    if spec := _active.get(server_id):
        await asyncio.wait_for(
            ClientManager().unregister_client(spec.identifier, close=True),
            MCP_INIT_TIMEOUT,
        )
        _active.pop(server_id, None)
    _errors.pop(server_id, None)


async def save_server(spec: MCPServerSpec, server_id: str | None = None) -> str:
    """调用方持锁；更改同名服务需先释放旧路由，失败时恢复原连接。"""
    specs = store.list_specs()
    if server_id is not None and server_id not in specs:
        raise KeyError(server_id)
    if any(s.name == spec.name and key != server_id for key, s in specs.items()):
        raise ValueError("MCP 服务名称重复")
    key = server_id or uuid4().hex
    previous = _active.get(key)
    error = _errors.get(key)
    await _disconnect(key)
    try:
        if config_manager.ins_config.mcp.enabled:
            await _connect(key, spec)
        store.save(spec, key)
    except BaseException:
        await _disconnect(key)
        if previous is not None:
            await _connect(key, previous)
        elif error:
            _errors[key] = error
        raise
    return key


async def delete_server(server_id: str) -> None:
    """调用方持锁；删除文件失败时恢复原连接。"""
    if server_id not in store.list_specs():
        raise KeyError(server_id)
    previous = _active.get(server_id)
    await _disconnect(server_id)
    try:
        store.delete(server_id)
    except OSError:
        if previous:
            await _connect(server_id, previous)
        raise


async def reload_mcp_servers(*, reset_remapping: bool = False) -> MCPLoadReport:
    """调用方持锁；按文件重新加载，单个失败不影响其余服务。"""
    report = MCPLoadReport()
    specs = store.list_specs()
    _errors.clear()
    for key, old in list(_active.items()):
        try:
            await _disconnect(key)
        except Exception:  # noqa: PERF203 - 单个连接关闭失败不应中止整批重载
            _errors[key] = "断开旧连接失败"
            report.failed.append((old.identifier, _errors[key]))
    if reset_remapping and not _active:
        manager = ClientManager()
        manager.tools_remapping.clear()
        manager.reversed_remappings.clear()
    if config_manager.ins_config.mcp.enabled:
        names = {s.name for s in _active.values()}
        for key, spec in specs.items():
            if key in _active:
                continue
            if spec.name in names:
                _errors[key] = "服务名称重复"
                report.failed.append((spec.identifier, _errors[key]))
                continue
            try:
                await _connect(key, spec)
            except ValueError:
                report.failed.append((spec.identifier, _errors[key]))
            else:
                names.add(spec.name)
                report.loaded.append(spec.identifier)
    return report
