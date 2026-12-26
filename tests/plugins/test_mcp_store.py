"""验证 MCP 文件隔离、凭据往返和旧配置重试，不连接外部服务。"""

import json
import sys
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import nonebot
import pytest
from amrita_core.tools.mcp_spec import MCPServerSpec
from pydantic import SecretStr


@pytest.fixture(scope="module", autouse=True)
def _init_nb() -> None:
    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init()
    for name in ("perm", "manager", "chat"):
        if nonebot.get_plugin(name) is None:
            nonebot.load_plugin(f"amrita.plugins.{name}")


def test_store_roundtrip(tmp_path: Path) -> None:
    from amrita.plugins.chat.mcp_store import MCPStore, parse_spec, spec_data

    store = MCPStore(tmp_path / "servers")
    assert store.list_specs() == {}
    spec = parse_spec(
        {
            "name": " 示例 ",
            "url": "https://example.org",
            "auth": ["user", "pass"],
            "verify": False,
        }
    )
    assert spec.name == "示例"
    assert spec.auth == ("user", "pass")
    key = store.save(spec)
    assert UUID(key).hex == key
    file = store.directory / f"{key}.json"
    data = json.loads(file.read_text(encoding="utf-8"))
    assert data == spec_data(spec)
    assert "id" not in data
    assert data["auth"] == ["user", "pass"]
    assert store.list_specs() == {key: spec}
    updated = MCPServerSpec(name="other", url=spec.url, auth=SecretStr("token"))
    assert spec_data(updated)["auth"] == "token"
    assert store.save(updated, key) == key
    assert store.list_specs()[key].auth == SecretStr("token")
    store.delete(key)
    store.delete(key)
    assert not file.exists()


def test_bad_files_and_ids(tmp_path: Path) -> None:
    from amrita.plugins.chat.mcp_store import MCPStore

    store = MCPStore(tmp_path)
    spec = MCPServerSpec(name="demo", command="uvx")
    key = store.save(spec)
    for content in (b"{", b"[]", b"{}", b"\xff"):
        (tmp_path / f"{uuid4().hex}.json").write_bytes(content)
    (tmp_path / "bad.json").write_text(
        spec.model_dump_json(exclude_none=True), encoding="utf-8"
    )
    assert store.list_specs() == {key: spec}
    for bad in ("", "../demo", "..\\demo", key + ".json", "z" * 32, key + "\n"):
        with pytest.raises(ValueError, match="ID"):
            store.save(spec, bad)
        with pytest.raises(ValueError, match="ID"):
            store.delete(bad)


@pytest.mark.parametrize(
    "fields",
    [
        {"url": "https://host", "name": " "},
        {"command": " "},
        {"transport": "stdio", "command": "cmd", "url": "https://host"},
        {"transport": "sse", "command": "cmd", "url": "https://host"},
        {"url": "https://host", "args": ["x"]},
        {"command": "cmd", "verify": False},
        {"url": "https://host", "auth": ["a", 1]},
        {"url": "https://host", "auth": {}},
        {"url": "https://host", "verify": 1},
        {"url": "https://host", "timeout": -1},
    ],
)
def test_invalid_spec(fields: dict[str, Any]) -> None:
    from amrita.plugins.chat.mcp_store import parse_spec

    with pytest.raises(ValueError, match=r".+") as error:
        parse_spec({"name": "demo", "auth": "secret", **fields})
    assert "secret" not in str(error.value)


def test_legacy_spec() -> None:
    from amrita.plugins.chat.mcp_store import legacy_spec

    sse = legacy_spec("sse://token@example.org/sse")
    assert (sse.transport, sse.url, sse.auth) == (
        "sse",
        "http://example.org/sse",
        SecretStr("token"),
    )
    assert "token" not in sse.identifier
    http = legacy_spec("streamable+https://user:pass@example.org:123/mcp?q=1")
    assert (http.transport, http.url, http.auth) == (
        "streamable",
        "https://example.org:123/mcp?q=1",
        ("user", "pass"),
    )
    assert legacy_spec("https://example.org/sse").transport == "auto"
    assert legacy_spec("a b.py").command == sys.executable
    assert legacy_spec("demo.js").command == "node"
    assert legacy_spec("python demo.py").args == ["demo.py"]
    for cmd in ('stdio://["uvx", "a b"]', 'uvx "a b"'):
        spec = legacy_spec(cmd)
        assert (spec.command, spec.args) == ("uvx", ["a b"])


def test_migration_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from amrita.plugins.chat.mcp_store import MCPStore

    store = MCPStore(tmp_path)
    with pytest.raises(ValueError, match="旧 MCP"):
        store.migrate(["demo.py", "stdio://[]"])
    store.migrate(["demo.py", "demo.py", "demo.js"])
    before = store.list_specs()
    assert len(before) == 2
    store.migrate(["demo.py", "demo.js"])
    assert store.list_specs() == before

    def fail(*args: object) -> None:
        raise OSError("写入失败")

    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(OSError, match="写入失败"):
        store.migrate(["other.py"])
    with pytest.raises(OSError, match="写入失败"):
        store.save(MCPServerSpec(name="update", command="test"), next(iter(before)))
    assert store.list_specs() == before
    assert len(list(tmp_path.iterdir())) == 2
