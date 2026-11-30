"""验证 /amrita 的输出契约：默认主版本、-v 详情、-p 来路、-v/-p 互斥。"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import nonebot
import pytest
from nonebot.exception import FinishedException
from nonebot_plugin_alconna import CommandResult

from amrita.platform.dto import Actor, Envelope, Scope


@pytest.fixture(scope="module", autouse=True)
def _init_plugins():
    try:
        driver = nonebot.get_driver()
    except ValueError:
        nonebot.init(command_start={"/", ""}, command_sep={"."})
        driver = nonebot.get_driver()
    else:
        driver.config.command_start = {"/", ""}
        driver.config.command_sep = {"."}
    for name, module in (
        ("perm", "amrita.plugins.perm"),
        ("manager", "amrita.plugins.manager"),
    ):
        if nonebot.get_plugin(name) is None:
            nonebot.load_plugin(module)


class _FakeAdapter:
    def get_name(self) -> str:
        return "OneBot V11"


class _FakeBot:
    adapter = _FakeAdapter()


def _env(adapter: str = "onebot11") -> Envelope:
    return Envelope(
        kind="message",
        scope=Scope(platform="qq", kind="private", id="1000"),
        actor=Actor(platform="qq", user_id="1000"),
        adapter=adapter,
    )


def _run(text: str, env: Envelope | None = None) -> str:
    from amrita.plugins.manager import amrita as mod

    arparma = mod.amrita_cmd._rule.command().parse(text)
    assert arparma.matched
    result = CommandResult(result=arparma)
    finish = AsyncMock(side_effect=FinishedException)
    with patch.object(mod.amrita_cmd, "finish", finish):
        try:
            asyncio.run(
                mod._(
                    bot=_FakeBot(),
                    env=_env() if env is None else env,
                    result=result,
                )
            )
        except FinishedException:
            pass
    finish.assert_awaited_once()
    return str(finish.await_args.args[0])


def test_default_outputs_major_version_only():
    assert _run("/amrita") == "Amrita V1"


def test_verbose_outputs_details():
    out = _run("/amrita -v")
    assert "系统环境:" in out
    assert "Amrita版本:" in out
    assert "NoneBot2版本:" in out


def test_platform_outputs_type_and_adapter():
    out = _run("/amrita -p")
    assert "平台类型: qq" in out
    assert "具体协议: onebot11" in out


def test_platform_without_adapter_name_stays_unknown():
    out = _run("/amrita -p", env=_env(adapter=""))
    assert "具体协议: unknown" in out


def test_verbose_and_platform_are_mutually_exclusive():
    out = _run("/amrita -v -p")
    assert out == "参数不合法。"
    assert "Amrita V" not in out
