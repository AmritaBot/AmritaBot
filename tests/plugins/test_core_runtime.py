"""验证聊天插件保留的 MCP 配置和回合内追问。"""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import nonebot
import pytest
import tomli
from amrita_core.interaction import InteractionInbox


@pytest.fixture(scope="module", autouse=True)
def _init_nb() -> None:
    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init()
    for name in ("perm", "manager", "chat"):
        if nonebot.get_plugin(name) is None:
            nonebot.load_plugin(f"amrita.plugins.{name}")


@pytest.mark.parametrize("section", ["llm.tools", "core.function_config"])
def test_mcp_config_roundtrip(tmp_path: Path, section: str) -> None:
    from amrita.plugins.chat.config import Config

    path = tmp_path / "config.toml"
    path.write_text(
        f"[{section}]\n"
        "agent_mcp_client_enable = true\n"
        'agent_mcp_server_scripts = ["demo.py"]\n'
        "agent_tool_call_limit = 7\n",
        encoding="utf-8",
    )
    Config.load_from_toml(path).save_to_toml(path)
    saved = tomli.loads(path.read_text(encoding="utf-8"))
    assert saved["mcp"] == {"enabled": True, "server_scripts": ["demo.py"]}
    for old in (saved["llm"]["tools"], saved["core"]["function_config"]):
        assert "agent_mcp_client_enable" not in old
        assert "agent_mcp_server_scripts" not in old
    restored = Config.load_from_toml(path)
    assert restored.mcp.enabled
    assert restored.mcp.server_scripts == ["demo.py"]
    assert restored.core.function_config.agent_tool_call_limit == 7


def test_new_mcp_settings_take_priority() -> None:
    from amrita.plugins.chat.config import Config

    old = {"agent_mcp_client_enable": True, "agent_mcp_server_scripts": ["demo.py"]}
    config = Config.model_validate(
        {
            "core": {"function_config": old},
            "mcp": {"enabled": False, "server_scripts": []},
        }
    )
    assert not config.mcp.enabled
    assert config.mcp.server_scripts == []


def test_mcp_startup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from amrita.plugins.chat.config import Config
    from amrita.plugins.chat.mcp_store import MCPStore
    from amrita.plugins.chat.preprocess import deps
    from amrita.plugins.chat.utils import mcp_boot

    path = tmp_path / "config.toml"
    path.write_text(
        '[core.function_config]\nagent_mcp_server_scripts = ["bad.py", "ok.py"]',
        encoding="utf-8",
    )
    config = Config.load_from_toml(path)
    store = MCPStore(tmp_path / "mcp")
    manager = Mock()
    manager.tools_manager.get_tools.return_value = {}
    manager.name_to_clients = {}
    manager.register = AsyncMock(side_effect=[ValueError("不可用"), None])
    fake = Mock(
        ins_config=config,
        safe_get_config=AsyncMock(return_value=config),
        save_config=AsyncMock(side_effect=lambda: config.save_to_toml(path)),
    )
    for module in (deps, mcp_boot):
        monkeypatch.setattr(module, "store", store)
        monkeypatch.setattr(module, "config_manager", fake)
    monkeypatch.setattr(mcp_boot, "ClientManager", lambda: manager)
    monkeypatch.setattr(mcp_boot, "_active", {})
    monkeypatch.setattr(mcp_boot, "_errors", {})
    monkeypatch.setattr(deps, "set_config", Mock())
    monkeypatch.setattr(deps, "load_amrita", AsyncMock())
    asyncio.run(deps.setup_core_runtime())
    manager.register.assert_not_awaited()
    assert tomli.loads(path.read_text(encoding="utf-8"))["mcp"] == {"enabled": False}
    assert len(store.list_specs()) == 2
    config.mcp.enabled = True
    asyncio.run(deps.setup_core_runtime())
    fake.save_config.assert_awaited_once()
    assert {c.args[0].args[0] for c in manager.register.await_args_list} == {
        "bad.py",
        "ok.py",
    }
    states = [
        mcp_boot.server_info(k, s)["status"] for k, s in store.list_specs().items()
    ]
    assert sorted(states) == ["connected", "disconnected"]


def test_mcp_edit_rollback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from amrita.plugins.chat.config import Config
    from amrita.plugins.chat.mcp_store import MCPStore, parse_spec, spec_data
    from amrita.plugins.chat.utils import mcp_boot as mcp

    config = Config()
    config.mcp.enabled = True
    manager = Mock()
    manager.tools_manager.get_tools.return_value = {}
    manager.name_to_clients = {}
    manager.register = AsyncMock(side_effect=[None, ValueError("secret"), None])
    manager.unregister_client = AsyncMock()
    monkeypatch.setattr(mcp, "store", MCPStore(tmp_path))
    monkeypatch.setattr(mcp, "config_manager", Mock(ins_config=config))
    monkeypatch.setattr(mcp, "ClientManager", lambda: manager)
    monkeypatch.setattr(mcp, "_active", {})
    monkeypatch.setattr(mcp, "_errors", {})
    old = parse_spec(
        {
            "name": "demo",
            "url": "https://example.org",
            "auth": "secret",
            "headers": {"x": "secret"},
        }
    )
    key = asyncio.run(mcp.save_server(old))
    info = mcp.server_info(key, old)
    assert "secret" not in str(info)
    assert info["spec"]["has_auth"]
    assert spec_data(manager.register.await_args.args[0])["auth"] == "secret"
    new = mcp.edited_spec({"name": "demo", "url": old.url, "timeout": 6}, old)
    assert new.auth == old.auth
    with pytest.raises(ValueError, match="目标变更"):
        mcp.edited_spec({"name": "demo", "url": "https://other.invalid"}, old)
    with pytest.raises(ValueError, match="连接失败"):
        asyncio.run(mcp.save_server(new, key))
    assert mcp.store.list_specs() == {key: old}
    assert manager.register.await_args.args[0] == old
    asyncio.run(mcp.delete_server(key))
    assert not mcp.store.list_specs()


@pytest.mark.parametrize("ref", ["${MCP_ENDPOINT}", "{{MCP_ENDPOINT}}"])
def test_mcp_env_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ref: str) -> None:
    from amrita.plugins.chat.mcp_store import MCPStore
    from amrita.plugins.chat.utils import mcp_boot as mcp

    store = MCPStore(tmp_path)
    monkeypatch.setenv("MCP_ENDPOINT", "https://example.org/mcp?token=secret")
    store.migrate([ref])
    [(key, spec)] = store.list_specs().items()
    assert spec.url == ref
    assert not spec.command
    assert "secret" not in (tmp_path / f"{key}.json").read_text(encoding="utf-8")
    manager = Mock(register=AsyncMock())
    manager.tools_manager.get_tools.return_value = {}
    monkeypatch.setattr(mcp, "ClientManager", lambda: manager)
    monkeypatch.setattr(mcp, "_active", {})
    monkeypatch.setenv("MCP_ENDPOINT", "https://example.org/rotated")
    asyncio.run(mcp._connect(key, spec))
    assert manager.register.await_args.args[0].url == "https://example.org/rotated"


def test_mcp_revision_and_query(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from amrita.plugins.chat.config import Config
    from amrita.plugins.chat.mcp_store import MCPStore, parse_spec
    from amrita.plugins.chat.utils import mcp_boot as mcp
    from amrita.plugins.chat.webui.page import save_mcp_server

    store = MCPStore(tmp_path)
    monkeypatch.setattr(mcp, "store", store)
    monkeypatch.setattr(mcp, "config_manager", Mock(ins_config=Config()))
    spec = parse_spec(
        {"name": "demo", "url": "https://example.org/mcp?key=secret#hidden"}
    )
    key = store.save(spec)
    info = mcp.server_info(key, spec)
    assert info["spec"]["url"] == "https://example.org/mcp"
    assert "secret" not in str(info)
    data = {"name": "demo", "url": info["spec"]["url"], "timeout": 3}
    assert mcp.edited_spec({**data, "clear_url_params": True}, spec).url == data["url"]
    body = {"revision": info["revision"], "spec": data}
    request = Mock(json=AsyncMock(return_value=body))
    assert asyncio.run(save_mcp_server(request, key)).status_code == 200
    data["timeout"] = 10
    assert asyncio.run(save_mcp_server(request, key)).status_code == 409
    del body["revision"]
    assert asyncio.run(save_mcp_server(request, key)).status_code == 409
    saved = store.list_specs()[key]
    assert saved.url == spec.url
    assert saved.timeout == 3


@pytest.mark.parametrize("disable", [True, False])
def test_failed_unregister(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, disable: bool
) -> None:
    from amrita_core import MCPClient, MCPServerSpec, MultiClientManager

    from amrita.plugins.chat.config import Config
    from amrita.plugins.chat.mcp_store import MCPStore
    from amrita.plugins.chat.utils import mcp_boot as mcp

    config = Config()
    config.mcp.enabled = not disable
    manager = MultiClientManager()
    store = MCPStore(tmp_path)
    old = MCPServerSpec(name="demo", command="old")
    key = store.save(old)
    monkeypatch.setattr(mcp, "ClientManager", lambda: manager)
    monkeypatch.setattr(mcp, "config_manager", Mock(ins_config=config))
    monkeypatch.setattr(mcp, "store", store)
    monkeypatch.setattr(mcp, "_active", {})
    monkeypatch.setattr(mcp, "_errors", {})

    async def register(spec: MCPServerSpec) -> None:
        client = MCPClient(spec)
        manager.clients.append(client)
        manager.script_to_clients[client.name] = client
        manager.name_to_clients[spec.command or ""] = client

    monkeypatch.setattr(manager, "register", register)
    monkeypatch.setattr(
        manager, "unregister_client", AsyncMock(side_effect=RuntimeError("断开失败"))
    )
    asyncio.run(mcp._connect(key, old))
    if disable:
        assert not asyncio.run(mcp.reload_mcp_servers()).ok
        assert not manager.clients
        assert not manager.script_to_clients
        assert not manager.name_to_clients
        assert not mcp._active
    else:
        monkeypatch.setattr(store, "save", Mock(side_effect=OSError("写入失败")))
        with pytest.raises(OSError, match="写入失败"):
            asyncio.run(mcp.save_server(MCPServerSpec(name="demo", command="new"), key))
        assert mcp._active == store.list_specs() == {key: old}
        assert list(manager.name_to_clients) == ["old"]
        assert len(manager.clients) == 1
        assert manager.clients[0].server_script == old


def test_interactive_followups(monkeypatch: pytest.MonkeyPatch) -> None:
    from amrita.plugins.chat.handlers.chat import lock

    inbox = InteractionInbox()
    chat = Mock(interaction=inbox)
    chat.is_running.return_value = True
    monkeypatch.setattr(lock, "pending_chatobj", {"session": [chat]})
    strategy = lock.get_pending_mode_strategy("interactive")
    event = Mock()
    event.message.extract_plain_text.side_effect = ["第一条", "第二条"]
    for _ in range(2):
        asyncio.run(
            strategy.handle_locked(
                lock=Mock(), matcher=Mock(), event=event, session_id="session"
            )
        )
    assert [item.content for item in inbox.take_all()] == ["第一条", "第二条"]
