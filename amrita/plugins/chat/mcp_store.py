"""按 UUID 原子保存 MCP 服务，磁盘与 WebUI 共用校验，不依赖插件配置。"""

import json
import math
import os
import re
import shlex
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid4, uuid5

from amrita_core.tools.mcp_spec import MCPServerSpec
from nonebot_plugin_uniconf.manager import replace_env_vars
from pydantic import SecretStr

_ENV_REF = re.compile(r"(?:\$\{\w+\}|\{\{\w+\}\})")


def parse_spec(data: dict[str, Any]) -> MCPServerSpec:
    """只接受可持久化字段，避免核心校验错误回显凭据。"""
    if not isinstance(data, dict) or data.keys() - (
        MCPServerSpec.model_fields.keys() - {"httpx_client_factory"}
    ):
        raise ValueError("MCP 服务配置字段无效")
    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("MCP 服务名称不能为空")
    data = {**data, "name": name.strip()}
    auth = data.get("auth")
    if auth is not None and not isinstance(auth, str):
        if not (
            isinstance(auth, (list, tuple))
            and len(auth) == 2
            and all(isinstance(item, str) for item in auth)
        ):
            raise ValueError("auth 必须为字符串或 Basic 用户名与密码数组")
        data["auth"] = tuple(auth)
    if data.get("verify") is not None and not isinstance(data["verify"], bool):
        raise ValueError("verify 必须为布尔值")
    try:
        spec = MCPServerSpec.model_validate(data, strict=True)
    except ValueError:
        raise ValueError("MCP 服务参数或传输方式无效") from None
    if spec.timeout is not None and not math.isfinite(spec.timeout):
        raise ValueError("timeout 必须是有限值")
    if spec.url is not None:
        try:
            target = urlsplit(spec.url)
            if not _ENV_REF.fullmatch(spec.url) and (
                target.scheme not in ("http", "https")
                or not target.hostname
                or target.username is not None
            ):
                raise ValueError
        except ValueError:
            raise ValueError("请使用不含凭据的 HTTP 或 HTTPS 地址") from None
        if (
            not spec.url.strip()
            or spec.command is not None
            or spec.args
            or spec.env
            or spec.cwd
        ):
            raise ValueError("URL 服务不能同时配置本地命令参数")
    elif not (spec.command or "").strip() or any(
        value is not None for value in (spec.auth, spec.headers, spec.verify)
    ):
        raise ValueError("本地服务需要非空命令且不能配置 HTTP 参数")
    return spec


def spec_data(spec: MCPServerSpec) -> dict[str, Any]:
    """返回可直接写入 JSON 的明文配置，不得用于日志。"""
    data = dict(spec)
    if data.get("httpx_client_factory") is None:
        data.pop("httpx_client_factory", None)
    if isinstance(spec.auth, SecretStr):
        data["auth"] = spec.auth.get_secret_value()
    payload = parse_spec(data).model_dump(
        mode="json", exclude_none=True, exclude={"auth"}
    )
    auth = data.get("auth")
    if auth is not None:
        payload["auth"] = list(auth) if isinstance(auth, tuple) else auth
    return payload


def legacy_spec(script: str) -> MCPServerSpec:
    """兼容核心旧式地址和脚本，不实例化传输或启动进程。"""
    if not isinstance(script, str) or not script.strip():
        raise ValueError("旧 MCP 服务配置不能为空")
    script = script.strip()
    tag = uuid5(NAMESPACE_URL, script).hex[:10]
    try:
        if _ENV_REF.fullmatch(script):
            resolved = replace_env_vars(script).strip()
            if not resolved:
                raise ValueError
            if urlsplit(resolved).scheme in ("http", "https"):
                return parse_spec({"name": f"remote-{tag}", "url": script})
            if "://" in resolved or resolved.endswith((".py", ".js")):
                raise ValueError
        if script.startswith("stdio://"):
            argv = json.loads(script.removeprefix("stdio://"))
            if not isinstance(argv, list) or not argv:
                raise ValueError
        elif "://" in script:
            parsed = urlsplit(script)
            if not parsed.hostname:
                raise ValueError
            data: dict[str, Any] = {"name": f"{parsed.hostname}-{tag}"}
            extra, sep, protocol = parsed.scheme.partition("+")
            if parsed.scheme == "sse" or (sep and extra in ("streamable", "sse")):
                data["transport"] = extra
                parsed = parsed._replace(scheme=protocol or "http")
            if parsed.username:
                data["auth"] = (
                    (parsed.username, parsed.password)
                    if parsed.password
                    else parsed.username
                )
                parsed = parsed._replace(netloc=parsed.netloc.rsplit("@", 1)[-1])
            data["url"] = parsed.geturl()
            return parse_spec(data)
        elif script.endswith((".py", ".js")) and not script.startswith(
            ("python ", "python3 ", "node ", "uv run ")
        ):
            python = script.endswith(".py")
            return parse_spec(
                {
                    "name": f"{Path(script).stem}-{tag}",
                    "transport": "stdio",
                    "command": sys.executable if python else "node",
                    "args": [script],
                    "env": {"PYTHONUTF8": "1"} if python else None,
                }
            )
        else:
            argv = shlex.split(script)
        return parse_spec(
            {
                "name": f"stdio-{tag}",
                "transport": "stdio",
                "command": argv[0],
                "args": argv[1:],
            }
        )
    except (ValueError, RecursionError):
        raise ValueError("旧 MCP 服务配置无效") from None


class MCPStore:
    """每个服务独占一个 JSON 文件，名称不参与路径拼接。"""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def _path(self, server_id: str) -> Path:
        if not isinstance(server_id, str) or not re.fullmatch(
            r"[0-9a-f]{32}", server_id
        ):
            raise ValueError("MCP 服务 ID 无效")
        return self.directory / f"{server_id}.json"

    def list_specs(self) -> dict[str, MCPServerSpec]:
        """隔离损坏或不可读的单个文件，不记录原文或异常详情。"""
        specs: dict[str, MCPServerSpec] = {}
        for path in sorted(self.directory.glob("*.json")):
            try:
                if (
                    path != self._path(path.stem)
                    or path.is_symlink()
                    or not path.is_file()
                ):
                    continue
                specs[path.stem] = parse_spec(
                    json.loads(path.read_text(encoding="utf-8"))
                )
            except (OSError, ValueError, RecursionError):
                continue
        return specs

    def save(self, spec: MCPServerSpec, server_id: str | None = None) -> str:
        """同目录写临时文件后替换，失败时保留上一版本。"""
        if server_id is None:
            server_id = uuid4().hex
        path = self._path(server_id)
        payload = spec_data(spec)
        self.directory.mkdir(parents=True, exist_ok=True)
        tmp = NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=self.directory, delete=False
        )
        try:
            with tmp:
                json.dump(payload, tmp, ensure_ascii=False, indent=2, allow_nan=False)
                tmp.flush()
                os.fsync(tmp.fileno())
            Path(tmp.name).replace(path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
        return server_id

    def delete(self, server_id: str) -> None:
        """允许重复删除同一服务。"""
        self._path(server_id).unlink(missing_ok=True)

    def migrate(self, scripts: list[str]) -> None:
        """以稳定 ID 重试未完成的迁移，失败必须向上传播以保留旧配置。"""
        existing = self.list_specs()
        for script in scripts:
            spec = legacy_spec(script)
            server_id = uuid5(NAMESPACE_URL, script.strip()).hex
            if server_id not in existing:
                self.save(spec, server_id)
                existing[server_id] = spec
