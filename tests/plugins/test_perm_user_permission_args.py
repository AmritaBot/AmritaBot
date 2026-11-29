"""验证 ``/lp.user.permission`` 的参数分流、只读不回写与被拒指令不落库。"""

from __future__ import annotations

import asyncio
import importlib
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
    """替身存储：记录读写次数与写回数据，便于断言副作用。"""

    def __init__(self) -> None:
        self.reads: int = 0
        self.updated: list[object] = []

    async def get_member_permission(self, member_id: str, type: str):
        self.reads += 1
        return SimpleNamespace(
            member_id=member_id,
            type=type,
            permissions={"lp.user": True, "chat.use": False},
        )

    async def update_member_permission(self, data: object) -> None:
        self.updated.append(data)


class _RunResult:
    def __init__(self, sent: list[object], store: _FakeStore) -> None:
        self.sent = sent
        self.store = store

    @property
    def text(self) -> str:
        return "".join(str(item) for item in self.sent)


def _run_with_args(args: tuple[str, ...]) -> _RunResult:
    """以给定参数调用处理器，返回输出与替身存储的读写痕迹。"""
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
    return _RunResult(matcher.sent, store)


def test_list_only_needs_member_id_and_operation():
    """``<用户ID> list`` 两个参数就够，不应被判成参数不足。"""
    result = _run_with_args(("1253174334", "list"))

    assert "参数不足" not in result.text
    assert "用户权限列表" in result.text


def test_list_does_not_write_back():
    """只读操作不回写：避免用读取时的快照覆盖并发更新。"""
    result = _run_with_args(("1253174334", "list"))

    assert result.store.updated == []


def test_check_does_not_write_back():
    result = _run_with_args(("1253174334", "check", "lp.user"))

    assert "持有该权限" in result.text
    assert result.store.updated == []


def test_unknown_operation_skips_storage_entirely():
    """被拒绝的指令不读存储，也就不会隐式创建成员权限行。"""
    result = _run_with_args(("1253174334", "whatever"))

    assert "不支持的操作类型" in result.text
    assert result.store.reads == 0
    assert result.store.updated == []


def test_missing_operand_still_reports_insufficient_params():
    result = _run_with_args(("1253174334",))

    assert "参数不足" in result.text
    assert result.store.reads == 0


def test_del_without_node_asks_for_node():
    result = _run_with_args(("1253174334", "del"))

    assert "请指定权限节点" in result.text
    assert result.store.reads == 0


def test_set_without_value_asks_for_boolean_value():
    result = _run_with_args(("1253174334", "set", "lp.admin"))

    assert "值必须是 true/false" in result.text
    assert result.store.reads == 0


def test_set_with_full_args_persists_value():
    """成功提示之外，必须真的把新值写回存储。"""
    result = _run_with_args(("1253174334", "set", "lp.admin", "true"))

    assert "已设置 lp.admin : true" in result.text
    assert len(result.store.updated) == 1
    persisted = result.store.updated[0]
    assert persisted.permissions["lp.admin"] is True


def test_del_persists_removal():
    result = _run_with_args(("1253174334", "del", "lp.user"))

    assert "已删除权限节点 lp.user" in result.text
    assert len(result.store.updated) == 1
    assert "lp.user" not in result.store.updated[0].permissions


def test_permission_usage_does_not_advertise_unimplemented_add():
    """usage 与 match 分支对齐：permission 子命令不再宣称支持 add。"""
    lp_user = importlib.import_module("amrita.plugins.perm.commands.lp_user")
    usages: list[str] = []
    for matcher in lp_user.command.matchers:
        state = getattr(matcher, "_default_state", {}) or {}
        usages.extend(state.get("usage", []))

    perm_usage = [u for u in usages if "/lp.user.permission" in u]
    assert perm_usage
    assert all("add" not in u for u in perm_usage)
    assert all("del|set|check|list" in u for u in perm_usage)
    # 权限节点对 list 是可选的，文案不该标成必填
    assert all("[权限节点]" in u for u in perm_usage)
