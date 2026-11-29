"""验证 ``/lp.user.permission`` 的参数下限按操作类型分流（list/check 两参数即可）。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import nonebot
import pytest
from nonebot.exception import FinishedException
from nonebot_plugin_alconna import Match


@pytest.fixture(scope="module", autouse=True)
def _init_perm():
    try:
        driver = nonebot.get_driver()
    except ValueError:
        nonebot.init(command_start={"/", ""}, command_sep={"."})
        driver = nonebot.get_driver()
    else:
        driver.config.command_start = {"/", ""}
        driver.config.command_sep = {"."}
    if nonebot.get_plugin("perm") is None:
        nonebot.load_plugin("amrita.plugins.perm")


class _FakeMatcher:
    def __init__(self) -> None:
        self.sent: list[object] = []

    async def send(self, msg: object) -> None:
        self.sent.append(msg)

    async def finish(self, msg: object = "") -> None:
        if msg != "":
            self.sent.append(msg)
        raise FinishedException


class _FakeStore:
    """替身存储：固定返回一个持有若干权限节点的用户。"""

    def __init__(self) -> None:
        self.updated: list[object] = []

    async def get_member_permission(self, member_id: str, type: str):
        return SimpleNamespace(
            member_id=member_id,
            type=type,
            permissions={"lp.user": True, "chat.use": False},
        )

    async def update_member_permission(self, data: object) -> None:
        self.updated.append(data)


def _run_with_args(args: tuple[str, ...]) -> list[object]:
    """以给定参数调用处理器，返回其 finish 输出的消息列表。"""
    import importlib

    lp_user = importlib.import_module("amrita.plugins.perm.commands.lp_user")
    matcher = _FakeMatcher()
    store = _FakeStore()

    async def _run() -> None:
        with patch.object(lp_user, "PermissionStorage", lambda: store):
            await lp_user.lp_user_permission(  # type: ignore[arg-type]
                matcher, Match(args, True), None
            )

    with pytest.raises(FinishedException):
        asyncio.run(_run())
    return matcher.sent


def test_list_only_needs_member_id_and_operation():
    """``<用户ID> list`` 两个参数就够，不应被判成参数不足。"""
    sent = _run_with_args(("1253174334", "list"))

    text = "".join(str(item) for item in sent)
    assert "参数不足" not in text
    assert "用户权限列表" in text


def test_two_args_ambiguous_op_reports_unknown_operation():
    """未知操作仍走两参数下限，报错落在操作类型而不是参数不足。"""
    sent = _run_with_args(("1253174334", "whatever"))

    text = "".join(str(item) for item in sent)
    assert "参数不足" not in text
    assert "不支持的操作类型" in text


def test_missing_operand_still_reports_insufficient_params():
    sent = _run_with_args(("1253174334",))

    assert "参数不足" in "".join(str(item) for item in sent)


def test_del_without_node_asks_for_node():
    sent = _run_with_args(("1253174334", "del"))

    assert "请指定权限节点" in "".join(str(item) for item in sent)


def test_set_without_value_asks_for_boolean_value():
    sent = _run_with_args(("1253174334", "set", "lp.admin"))

    assert "值必须是 true/false" in "".join(str(item) for item in sent)


def test_set_with_full_args_writes_back():
    sent = _run_with_args(("1253174334", "set", "lp.admin", "true"))

    text = "".join(str(item) for item in sent)
    assert "已设置 lp.admin : true" in text


def test_stub_does_not_leak_into_module_export():
    """打桩只作用于模块内引用，模块原有的 PermissionStorage 仍是真类。"""
    import importlib

    lp_user = importlib.import_module("amrita.plugins.perm.commands.lp_user")
    assert lp_user.PermissionStorage.__module__ == "amrita.plugins.perm.models"


def test_permission_usage_does_not_advertise_unimplemented_add():
    """usage 与 match 分支对齐：permission 子命令不再宣称支持 add。"""
    import importlib

    lp_user = importlib.import_module("amrita.plugins.perm.commands.lp_user")
    usages: list[str] = []
    for matcher in lp_user.command.matchers:
        state = getattr(matcher, "_default_state", {}) or {}
        usages.extend(state.get("usage", []))

    perm_usage = [u for u in usages if "/lp.user.permission" in u]
    assert perm_usage
    assert all("add" not in u for u in perm_usage)
    assert all("del|set|check|list" in u for u in perm_usage)
