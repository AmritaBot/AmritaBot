from __future__ import annotations

from amrita_core import UniResponseUsage, call_completion
from amrita_core.libchat import (
    text_generator,
    tools_caller,
)
from nonebot.adapters import Event as BaseEvent
from nonebot_plugin_amrita.database import InsightsModel
from nonebot_plugin_amrita.memory import CachedUserDataRepository, UserMetadataSchema

from amrita.platform.dto import PRIVATE, Envelope, Scope
from amrita.platform.identity import uni_id as scope_to_uni_id
from amrita.platform.shim import envelope_from
from amrita.plugins.chat.config import config_manager
from amrita.plugins.perm.API.admin import is_lp_admin_for
from amrita.plugins.perm.API.rules import has_any_permission

from .sql import make_uni_id


def add_usage(
    ins: InsightsModel | UserMetadataSchema, usage: UniResponseUsage[int] | None
) -> None:
    """累加 token 用量"""
    if isinstance(ins, InsightsModel):
        if usage:
            ins.token_output += usage.completion_tokens
            ins.token_input += usage.prompt_tokens
        ins.usage_count += 1
    else:
        if usage:
            ins.tokens_input += usage.prompt_tokens
            ins.tokens_output += usage.completion_tokens
            ins.total_input_token += usage.prompt_tokens
            ins.total_output_token += usage.completion_tokens
        ins.called_count += 1
        ins.total_called_count += 1


def _resolve_usage_ids(
    target: Envelope | BaseEvent,
) -> tuple[Envelope | BaseEvent, str, str | None]:
    env = (
        target if isinstance(target, Envelope) else envelope_from(target, strict=False)
    )
    if env is not None:
        user_uni_id = scope_to_uni_id(
            Scope(platform=env.scope.platform, kind=PRIVATE, id=env.actor.user_id)
        )
        group_uni_id = scope_to_uni_id(env.scope) if env.is_group else None
        return env, user_uni_id, group_uni_id

    uid: int | str | None = getattr(target, "user_id", None)
    assert uid is not None
    user_uni_id = make_uni_id(uid, is_group=False)
    group_id: int | str | None = getattr(target, "group_id", None)
    group_uni_id = (
        make_uni_id(group_id, is_group=True) if group_id is not None else None
    )
    return target, user_uni_id, group_uni_id


async def usage_enough(event: Envelope | BaseEvent) -> bool:
    dm = CachedUserDataRepository()

    config = config_manager.config
    if not config.usage_limit.enable_usage_limit:
        return True

    perm_target, user_uni_id, group_uni_id = _resolve_usage_ids(event)
    if await is_lp_admin_for(perm_target):
        return True
    if await has_any_permission(perm_target, "amrita.usage.bypass"):
        return True

    # ### Starts of Global Insights ###
    global_insights = await InsightsModel.get()
    if (
        config.usage_limit.total_daily_limit != -1
        and global_insights.usage_count >= config.usage_limit.total_daily_limit
    ):
        return False

    if config.usage_limit.total_daily_token_limit != -1 and (
        global_insights.token_input + global_insights.token_output
        >= config.usage_limit.total_daily_token_limit
    ):
        return False

    # ### End of global insights ###

    # ### User insights ###
    data: UserMetadataSchema = await dm.get_metadata(user_uni_id)
    if (
        data.called_count >= config.usage_limit.user_daily_limit
        and config.usage_limit.user_daily_limit != -1
    ):
        return False
    if (
        config.usage_limit.user_daily_token_limit != -1
        and (data.tokens_input + data.tokens_output)
        >= config.usage_limit.user_daily_token_limit
    ):
        return False

    # ### End of user check ###

    # ### Start of group check ###
    if group_uni_id is not None:
        data = await dm.get_metadata(group_uni_id)

        if (
            config.usage_limit.group_daily_limit != -1
            and data.called_count >= config.usage_limit.group_daily_limit
        ):
            return False
        if (
            config.usage_limit.group_daily_token_limit != -1
            and data.tokens_input + data.tokens_output
            >= config.usage_limit.group_daily_token_limit
        ):
            return False

    # ### End of group check ###

    return True


__all__ = [
    "add_usage",
    "call_completion",
    "text_generator",
    "tools_caller",
    "usage_enough",
]
