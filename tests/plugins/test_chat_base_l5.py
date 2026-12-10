"""验证 L5 迁移：chat 辅助底座去 onebot.v11 后的 Envelope / Part 行为。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import nonebot
import pytest

from amrita.platform.dto import (
    GROUP,
    MESSAGE,
    NOTICE,
    PRIVATE,
    Actor,
    Envelope,
    Part,
    Scope,
)
from amrita.platform.identity import uni_id as scope_to_uni_id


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
    if nonebot.get_plugin("perm") is None:
        nonebot.load_plugin("amrita.plugins.perm")
    if nonebot.get_plugin("manager") is None:
        nonebot.load_plugin("amrita.plugins.manager")
    if nonebot.get_plugin("chat") is None:
        nonebot.load_plugin("amrita.plugins.chat")


def _make_env(
    *,
    kind: str = MESSAGE,
    scope_kind: str = GROUP,
    scope_id: str = "1001",
    user_id: str = "42",
    nickname: str = "Alice",
    self_id: str = "bot1",
    parts: tuple[Part, ...] = (Part(kind="text", value="hello"),),
    mention_ids: tuple[str, ...] = (),
) -> Envelope:
    return Envelope(
        kind=kind,
        scope=Scope(platform="telegram", kind=scope_kind, id=scope_id),
        actor=Actor(platform="telegram", user_id=user_id, nickname=nickname),
        self_id=self_id,
        parts=(*parts, *(Part(kind="at", value=uid) for uid in mention_ids)),
    )


def test_debounce_collects_envelopes_and_tracks_active_batch():
    from amrita.plugins.chat.utils.debounce import collect_batch, has_active_batch

    env1 = _make_env(parts=(Part(kind="text", value="first"),))
    env2 = _make_env(parts=(Part(kind="image", value="img://1"),))
    matcher = SimpleNamespace(stop_propagation=MagicMock())

    async def run():
        task = asyncio.create_task(collect_batch(env1, cast(Any, matcher), window=0.05))
        await asyncio.sleep(0.01)
        assert has_active_batch(env1) is True
        second = await collect_batch(env2, cast(Any, matcher), window=0.05)
        assert second is None
        matcher.stop_propagation.assert_called_once()
        batch = await task
        assert batch == [env1, env2]
        assert has_active_batch(env1) is False

    asyncio.run(run())


def test_is_card_only_message_and_synthesize_message_with_parts():
    from amrita.plugins.chat.utils.functions import (
        is_card_only_message,
        synthesize_message,
    )

    assert (
        is_card_only_message(
            (Part(kind="xml", value="<msg/>"), Part(kind="text", value="   "))
        )
        is True
    )
    assert is_card_only_message((Part(kind="json", value="{}"),)) is True
    assert (
        is_card_only_message(
            (Part(kind="xml", value="<msg/>"), Part(kind="text", value="hi"))
        )
        is False
    )
    assert is_card_only_message(()) is False

    rendered = asyncio.run(
        synthesize_message(
            (
                Part(kind="text", value="hi "),
                Part(kind="at", value="12345", meta={"name": "Bob"}),
            )
        )
    )
    assert rendered == "hi \\（at: @Bob(QQ:12345))"


def test_build_train_dict_accepts_envelope():
    from amrita.plugins.chat.config import Config
    from amrita.plugins.chat.utils.context import build_train_dict

    env = _make_env(scope_id="g1", user_id="u1", nickname="Alice", self_id="bot1")
    memory = SimpleNamespace(extra_prompt="extra-rule")
    fake_cfg_mgr = SimpleNamespace(
        group_train={"content": "self={self_id} user={user_id} name={user_name}"},
        private_train={"content": ""},
    )

    async def run():
        with (
            patch(
                "amrita.plugins.chat.utils.context.config_manager",
                fake_cfg_mgr,
            ),
            patch(
                "amrita.plugins.chat.utils.context.build_skill_usage_prompt",
                return_value="",
            ),
        ):
            return await build_train_dict(env, cast(Any, memory), Config())

    result = asyncio.run(run())
    assert result["role"] == "system"
    assert "self=bot1 user=u1 name=Alice" in result["content"]
    assert "extra-rule" in result["content"]


def test_libchat_resolve_usage_ids_for_envelope():
    from amrita.plugins.chat.utils.libchat import _resolve_usage_ids

    env = _make_env(scope_kind=GROUP, scope_id="g9", user_id="u7")
    perm_target, user_uid, group_uid = _resolve_usage_ids(env)
    assert perm_target is env
    assert user_uid == scope_to_uni_id(
        Scope(platform="telegram", kind=PRIVATE, id="u7")
    )
    assert group_uid == scope_to_uni_id(env.scope)


def test_report_tool_accepts_envelope():
    from amrita.plugins.chat.utils.llm_tools.builtin_tools import report

    env = _make_env(scope_kind=GROUP, scope_id="g42", user_id="u99")
    pre_event = SimpleNamespace(
        get_context_messages=lambda: SimpleNamespace(
            get_user_query=lambda: SimpleNamespace(content="bad message")
        )
    )
    send_mock = AsyncMock()

    async def run():
        with patch(
            "amrita.plugins.chat.utils.llm_tools.builtin_tools.send_to_admin",
            send_mock,
        ):
            await report(
                cast(Any, pre_event),
                env,
                {"content": "spam"},
                cast(Any, SimpleNamespace()),
            )

    asyncio.run(run())
    send_mock.assert_awaited_once()
    sent_text = send_mock.await_args.args[0]
    assert "群g42用户u99被举报" in sent_text
    assert "bad message" in sent_text


def test_should_respond_to_message_with_envelope():
    from amrita.plugins.chat.check_rule import should_respond_to_message
    from amrita.plugins.chat.config import Config

    bot = cast(Any, SimpleNamespace())
    cfg = Config()
    cfg.autoreply.keywords = ["at"]

    async def run():
        assert await should_respond_to_message(None, bot) is False
        assert await should_respond_to_message(_make_env(kind=NOTICE), bot) is False
        assert (
            await should_respond_to_message(
                _make_env(
                    scope_kind=PRIVATE,
                    parts=(Part(kind="xml", value="<card/>"),),
                ),
                bot,
            )
            is False
        )
        assert (
            await should_respond_to_message(_make_env(scope_kind=PRIVATE), bot) is True
        )
        with patch(
            "amrita.plugins.chat.check_rule.config_manager",
            SimpleNamespace(config=cfg),
        ):
            assert (
                await should_respond_to_message(
                    _make_env(
                        scope_kind=GROUP,
                        self_id="bot1",
                        mention_ids=("bot1",),
                    ),
                    bot,
                )
                is True
            )

    asyncio.run(run())
