"""LitePerm 权限组配置子命令 ``/lp.perm_group.*``。"""

from __future__ import annotations

from copy import deepcopy

from nonebot.matcher import Matcher
from nonebot_plugin_alconna import Match

from amrita.plugins.menu.models import MatcherData

from ..API.admin import is_lp_admin
from ..command_manager import command
from ..models import (
    DefaultPermissionGroupsEnum,
    PermissionStorage,
)
from ..nodelib import Permissions


@command.command(
    "perm_group.permission",
    with_params=True,
    permission=is_lp_admin,
).handle()
async def lp_perm_group_permission(matcher: Matcher, params: Match[tuple[str, ...]]):
    args_list = list(params.result) if params.available else []

    if len(args_list) < 2:
        await matcher.finish(
            "❌ 参数不足，需要：权限组ID 操作 [权限节点] [值]\n"
            "/lp.perm_group.permission <权限组ID> <操作:del|set|check|list> [权限节点] [值]\n"
            "其中 list 只需 <权限组ID> list"
        )

    id = args_list[0]
    operation = args_list[1]
    target = args_list[2] if len(args_list) >= 3 else ""
    value = args_list[3] if len(args_list) >= 4 else ""

    # 先校验操作与必填参数再读存储，被拒绝的指令不落库
    if operation not in ("del", "set", "check", "list"):
        await matcher.finish("❌ 不支持的操作类型")
    if operation in ("del", "set", "check") and not target:
        await matcher.finish("❌ 请指定权限节点")
    if operation == "set" and value.lower() not in ("true", "false"):
        await matcher.finish("❌ 值必须是 true/false")

    store = PermissionStorage()
    permission_group_data = await store.get_permission_group(id)
    if not permission_group_data:
        await matcher.finish(f"❌ 权限组 {id} 不存在")

    user_perm = Permissions(permission_group_data.permissions)
    msg_str = ""

    match operation:
        case "del":
            user_perm.del_permission(target)
            msg_str = f"✅ 已删除权限节点 {target}"
        case "set":
            user_perm.set_permission(target, value == "true")
            msg_str = f"✅ 已设置 {target} : {value}"
        case "check":
            msg_str = (
                "✅ 持有该权限"
                if user_perm.check_permission(target)
                else "❌ 未持有该权限"
            )
        case "list":
            msg_str = f"权限组权限列表：\n{user_perm.permissions_str}"

    if operation in ("del", "set"):
        permission_group_data.permissions = user_perm.dump_data()
        await store.update_permission_group(permission_group_data)
    await matcher.finish(msg_str)


@command.command(
    "perm_group.parent",
    with_params=True,
    permission=is_lp_admin,
).handle()
async def lp_perm_group_parent(matcher: Matcher, params: Match[tuple[str, ...]]):
    args_list = list(params.result) if params.available else []

    if len(args_list) < 3:
        await matcher.finish(
            "❌ 参数不足，需要：权限组ID 操作 权限组名\n/lp.perm_group.parent <权限组ID> <操作:add|del|set> <权限组名>"
        )

    id = args_list[0]
    operation = args_list[1]
    target = args_list[2]

    store = PermissionStorage()
    permission_group_data = await store.get_permission_group(id)
    if not permission_group_data:
        await matcher.finish(f"❌ 权限组 {id} 不存在")

    perm_target_data = (
        await store.get_permission_group(target)
        if await store.permission_group_exists(target)
        else None
    )
    if perm_target_data is None:
        await matcher.finish("❌ 权限组不存在")

    string_msg = "❌ 操作失败"

    match operation:
        case "add" | "del":
            group_perms = Permissions(perm_target_data.permissions)
            user_perms = Permissions(permission_group_data.permissions)

            for node, state in group_perms.data.items():
                if operation == "add" and not user_perms.check_permission(node):
                    user_perms.set_permission(node, state)
                elif operation == "del" and user_perms.check_permission(node):
                    user_perms.del_permission(node)
            permission_group_data.permissions = user_perms.dump_data()

            string_msg = (
                f"✅ 已{'添加' if operation == 'add' else '移除'}于继承组 {target}"
            )
        case "set":
            permission_group_data.permissions = (
                deepcopy(perm_target_data.permissions) or {}
            )
            string_msg = f"✅ 已覆盖为组 {target} 的权限"
        case _:
            string_msg = "❌ 不支持的操作类型"

    await store.update_permission_group(permission_group_data)
    await matcher.finish(string_msg)


@command.command(
    "perm_group.to",
    with_params=True,
    permission=is_lp_admin,
).handle()
async def lp_perm_group_to(matcher: Matcher, params: Match[tuple[str, ...]]):
    args_list = list(params.result) if params.available else []

    if len(args_list) < 2:
        await matcher.finish(
            "❌ 参数不足，需要：操作 权限组ID\n/lp.perm_group.to <操作:create|remove> <权限组ID>"
        )

    id = args_list[1]
    operation = args_list[0]

    store = PermissionStorage()
    if any(name.value == id for name in DefaultPermissionGroupsEnum):
        await matcher.finish("❌ 默认权限组不允许被删除")
    if operation == "create":
        if await store.permission_group_exists(id):
            await matcher.finish("❌ 权限组已存在")
        new_group_data = await store.get_permission_group(id)
        await store.update_permission_group(new_group_data)
        await matcher.finish("✅ 权限组创建成功")
    elif operation == "remove":
        if not await store.permission_group_exists(id):
            await matcher.finish("❌ 权限组不存在")
        await store.delete_permission_group(id)
        await matcher.finish("✅ 权限组删除成功")
    else:
        await matcher.finish("❌ 操作错误，仅支持 create/remove")


@command.command("perm_group.list", permission=is_lp_admin).handle()
async def _(matcher: Matcher):
    perm_groups = await PermissionStorage().get_all_perm_groups()
    await matcher.finish(
        "权限组列表：\n" + "".join([f"{group.group_name}\n" for group in perm_groups])
    )


@command.command(
    "perm_group",
    permission=is_lp_admin,
    state=MatcherData(
        name="lp权限组配置",
        description="配置权限组权限",
        usage=[
            "/lp.perm_group.permission <权限组ID> <del|set|check|list> [权限节点] [值]",
            "/lp.perm_group.parent <权限组ID> <add|del|set> <权限组名>",
            "/lp.perm_group.to <create|remove> <权限组名>",
            "/lp.perm_group.list — 列出所有权限组",
        ],
        show_if="lp.admin",
    ).model_dump(),
).handle()
async def lp_perm_group(
    matcher: Matcher,
):
    await matcher.finish(
        "请使用以下指令操作：\n"
        "/lp.perm_group.permission <权限组ID> <del|set|check|list> [权限节点] [值]\n"
        "/lp.perm_group.parent <权限组ID> <add|del|set> <权限组名>\n"
        "/lp.perm_group.to <create|remove> <权限组名>\n"
        "/lp.perm_group.list — 列出所有权限组"
    )
