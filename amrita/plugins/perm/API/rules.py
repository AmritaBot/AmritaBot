"""LitePerm 权限判定规则：基于归一化 Envelope 做用户与群组权限校验。

权限判定按主体取快照，快照在事件内复用、事件结束失效；写入路径经
set_snapshot_invalidator 主动失效，保证改权后同一事件内的后续检查读到新状态。
"""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from async_lru import alru_cache
from nonebot.adapters import Event
from nonebot.log import logger
from nonebot.message import event_postprocessor
from typing_extensions import override

from amrita.platform.di import OptionalEnvelopeNBDep
from amrita.platform.dto import META, Envelope
from amrita.platform.shim import envelope_from

from ..identity import envelope_group_member_id, envelope_user_member_id
from ..models import (
    PERM_TYPE,
    DefaultPermissionGroupsEnum,
    PermissionStorage,
    set_snapshot_invalidator,
)
from ..nodelib import Permissions

PermTarget = Envelope | Event | None

# 事件去重键 -> 该事件内需要失效的权限快照主体 (kind, member_id)
_event_to_keys: dict[str, set[tuple[str, str]]] = {}


def _resolve_envelope(target: PermTarget) -> Envelope | None:
    """将 Envelope 或原始 NoneBot 事件解析为 Envelope；meta 与未知事件返回 None。"""
    if target is None:
        return None
    env = (
        target if isinstance(target, Envelope) else envelope_from(target, strict=False)
    )
    if env is None or env.kind == META:
        return None
    return env


def _cache_token(env: Envelope) -> str | None:
    """事件级缓存失效键：优先 dedupe_key，缺失时退回 scope/actor/ts。"""
    if env.dedupe_key:
        return env.dedupe_key
    if env.scope.id or env.actor.user_id:
        return f"{env.scope}:{env.actor.user_id}:{env.ts}"
    return None


@event_postprocessor
async def _(env: OptionalEnvelopeNBDep) -> None:
    if env is None or env.kind == META:
        return
    token = _cache_token(env)
    if token is None:
        return
    entries = _event_to_keys.pop(token, None)
    if not entries:
        return
    for kind, member_id in entries:
        if kind == "group":
            _group_permission_snapshot.cache_invalidate(member_id)
        else:
            _user_permission_snapshot.cache_invalidate(member_id)


@dataclass
class _PermissionSnapshot:
    """某个主体在快照有效期内的权限视图。"""

    own: Permissions
    groups: tuple[Permissions, ...]

    def has(self, perm: str) -> bool:
        return self.own.check_permission(perm) or any(
            group.check_permission(perm) for group in self.groups
        )


async def _load_snapshot(member_id: str, type: PERM_TYPE) -> _PermissionSnapshot:
    """读取主体权限并构建快照。

    Args:
        member_id: 归一化主体 ID，已带平台前缀。
        type: 主体类型，user 取用户权限，group 取群组权限。

    Returns:
        与主体当前权限一致的快照，权限字典均为副本，后续写入不会回灌进快照。
    """
    store = PermissionStorage()
    own = await store.get_member_permission(member_id, type)
    related = await store.get_member_related_permission_groups(member_id, type)
    default_group = (
        DefaultPermissionGroupsEnum.default_group.value
        if type == "group"
        else DefaultPermissionGroupsEnum.default.value
    )
    group_names = list(related.groups)
    # 旧实现里 user 没有权限组时不套默认组，group 始终套用，这里保持原样
    if group_names or type == "group":
        group_names.append(default_group)
    groups: list[Permissions] = []
    for group_name in group_names:
        if not await store.permission_group_exists(group_name):
            logger.warning(f"权限组 {group_name} 不存在")
            continue
        group_data = await store.get_permission_group(group_name)
        groups.append(Permissions((group_data.permissions or {}).copy()))
    return _PermissionSnapshot(
        Permissions((own.permissions or {}).copy()), tuple(groups)
    )


@alru_cache()
async def _user_permission_snapshot(user_id: str) -> _PermissionSnapshot:
    """取用户权限快照并缓存。

    Args:
        user_id: 归一化用户 ID。

    Returns:
        该用户的权限快照。

    副作用:
        读取 PermissionStorage 的成员与权限组缓存，并把结果放入进程内缓存。
    """
    logger.debug(f"正在加载用户权限快照 {user_id}")
    return await _load_snapshot(user_id, "user")


@alru_cache()
async def _group_permission_snapshot(group_id: str) -> _PermissionSnapshot:
    """取群组权限快照并缓存。

    Args:
        group_id: 归一化群组 ID。

    Returns:
        该群组的权限快照。

    副作用:
        读取 PermissionStorage 的成员与权限组缓存，并把结果放入进程内缓存。
    """
    logger.debug(f"正在加载群组权限快照 {group_id}")
    return await _load_snapshot(group_id, "group")


def _invalidate_snapshot(kind: PERM_TYPE | None, member_id: str = "") -> None:
    """改权后失效快照，供 PermissionStorage 写入路径回调。

    Args:
        kind: 主体类型；为 None 时清空全部快照。
        member_id: 要失效的主体 ID，kind 为 None 时忽略。
    """
    if kind is None:
        _user_permission_snapshot.cache_clear()
        _group_permission_snapshot.cache_clear()
        return
    if kind == "group":
        _group_permission_snapshot.cache_invalidate(member_id)
    else:
        _user_permission_snapshot.cache_invalidate(member_id)


set_snapshot_invalidator(_invalidate_snapshot)


@dataclass
class PermissionChecker:
    """权限检查器基类。

    Args:
        permission: 权限节点名称
    """

    permission: str = field(default="")

    def __hash__(self) -> int:
        return hash(self.permission)

    def checker(self) -> Callable[[OptionalEnvelopeNBDep], Awaitable[bool]]:
        """生成可被 NoneBot Permission/Rule 使用的检查器闭包。"""
        current_perm = self.permission

        async def _checker(env: OptionalEnvelopeNBDep) -> bool:
            return await self._check_permission(env, current_perm)

        return _checker

    @abstractmethod
    async def _check_permission(self, target: PermTarget, perm: str) -> bool:
        raise NotImplementedError("Awaitable '_check_permission' not implemented")


@dataclass
class UserPermissionChecker(PermissionChecker):
    """用户权限检查器。"""

    def __hash__(self) -> int:
        return hash(self.permission)

    @override
    async def _check_permission(self, target: PermTarget, perm: str) -> bool:
        env = _resolve_envelope(target)
        if env is None or not env.actor.user_id:
            return False
        user_id = envelope_user_member_id(env)
        if token := _cache_token(env):
            _event_to_keys.setdefault(token, set()).add(("user", user_id))
        return (await _user_permission_snapshot(user_id)).has(perm)


@dataclass
class GroupPermissionChecker(PermissionChecker):
    """群组权限检查器。

    Args:
        only_group: 为 False 时，非群聊会话直接放行
    """

    only_group: bool = True

    def __hash__(self) -> int:
        return hash((self.permission, self.only_group))

    @override
    async def _check_permission(self, target: PermTarget, perm: str) -> bool:
        env = _resolve_envelope(target)
        if env is None:
            return False
        if not env.is_group:
            return not self.only_group
        group_id = envelope_group_member_id(env)
        if token := _cache_token(env):
            _event_to_keys.setdefault(token, set()).add(("group", group_id))
        return (await _group_permission_snapshot(group_id)).has(perm)


async def has_any_permission(target: PermTarget, permission: str) -> bool:
    """检查目标（Envelope 或原始事件）的群组或用户任一是否持有指定权限。"""
    resolved = _resolve_envelope(target)
    if resolved is None:
        return False
    return (
        await GroupPermissionChecker(permission, True)._check_permission(
            resolved, permission
        )
    ) or (
        await UserPermissionChecker(permission)._check_permission(resolved, permission)
    )


def any_has_permission(
    permission: str,
) -> Callable[[OptionalEnvelopeNBDep], Awaitable[bool]]:
    """生成“群组或用户任一持有该权限即放行”的 NoneBot 权限检查器。"""

    async def inner(env: OptionalEnvelopeNBDep) -> bool:
        return await has_any_permission(env, permission)

    return inner
