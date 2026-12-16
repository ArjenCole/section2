"""config.toml 读写：界面主题、最近打开 / 历史保存工程、AI profile。

- 配置文件位置见 core.paths.config_file_path()，与工程文件严格分离；
- 只放“用户设置”与用户数据：新建工程的各项默认值（工程名、标段名与四个
  默认原则名等）写死在代码里（NewProjectSpec / 新建向导），不在这里配置；
- API key 一律不进配置文件（只进系统钥匙串 keyring），此模块不提供保存 key 的接口；
- 读取用标准库 tomllib（Python 3.11+），写入用 tomli_w。
"""

from __future__ import annotations

import copy
import tomllib
from pathlib import Path
from typing import Any

import tomli_w

from app.core.paths import config_file_path

DEFAULT_CONFIG: dict[str, Any] = {
    "ui": {
        "theme": "light",
        "ai_panel_expanded": False,
        # 主表格埋深 / 数量列非编辑态的显示口径："result" 求值结果（默认）
        # / "formula" 算式原文（视图菜单「显示算式」切换）
        "depth_amount_display": "result",
        "last_dir": "",
    },
    # M7 使用；providers 为 [[ai.providers]] 数组表，key 存 keyring 不在此处
    "ai": {
        "active_provider": "",
        # false = 内置 AI 助手执行写操作默认不弹人工确认窗；
        # 用户在 AI 模型设置里勾选后即改即存（每次确认判定实时读配置）
        "require_confirmation": False,
        "providers": [],
    },
    # MCP 服务（GUI 内嵌，仅本机回环；见 docs/mcp.md）
    "mcp": {
        "enabled": False,
        "host": "127.0.0.1",
        "port": 8765,
        "token": "",
        # false = 只暴露只读工具（写工具被过滤）
        "allow_actions": True,
        # MCP 通道写操作是否弹确认卡（false = 信任客户端自身批准，直接执行）
        "require_confirmation": True,
        # 文件写入类工具的目标路径白名单；空 = 不限制
        "allowed_dirs": [],
    },
    "recent_projects": [],
    # 历史保存记录：只在显式保存 / 另存为成功后写入（打开工程不写）
    "save_history": [],
}

_RECENT_LIMIT = 10
_HISTORY_LIMIT = 10

#: 已废弃的配置节：读取时丢掉，避免它随每次保存一直留在文件里。
#: new_project（新建工程的默认名）曾可在这里覆盖，但“文件值优先 + 整份写回”
#: 会把默认值固化进文件、改代码里的默认值时老机器不生效；这些默认值现在
#: 全部写死在 NewProjectSpec / 新建向导里，配置里不再有这一节。
_OBSOLETE_SECTIONS = ("new_project",)


def _merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """递归合并，保证新增默认项对老配置文件也生效。"""
    result = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(result.get(key), dict) and isinstance(value, dict):
            result[key] = _merge(result[key], value)
        else:
            result[key] = value
    return result


def _drop_obsolete(config: dict[str, Any]) -> dict[str, Any]:
    """丢掉已废弃的配置节（见 _OBSOLETE_SECTIONS）。"""
    for section in _OBSOLETE_SECTIONS:
        config.pop(section, None)
    return config


def load_config() -> dict[str, Any]:
    """读取 config.toml；文件不存在或损坏时返回默认配置。"""
    path = config_file_path()
    if not path.exists():
        return copy.deepcopy(DEFAULT_CONFIG)
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return copy.deepcopy(DEFAULT_CONFIG)
    return _drop_obsolete(_merge(DEFAULT_CONFIG, data))


def save_config(config: dict[str, Any]) -> None:
    """整份写回 config.toml 并刷新缓存。"""
    with config_file_path().open("wb") as handle:
        tomli_w.dump(config, handle)
    _Proxy.reload()


def update_config(updates: dict[str, Any]) -> dict[str, Any]:
    """按键合并写回（嵌套 dict 递归合并）。"""
    merged = _merge(load_config(), updates)
    save_config(merged)
    return merged


def set_ai_active_provider(name: str) -> None:
    """切换当前启用的 AI 模型来源（AI 面板“模型来源”下拉用）。"""
    name = str(name or "").strip()
    if not name:
        return
    config = load_config()
    ai = config.get("ai", {})
    providers = ai.get("providers", [])
    if not any(provider.get("name") == name for provider in providers):
        return
    if ai.get("active_provider") == name:
        return
    ai["active_provider"] = name
    save_config(config)


def add_recent_project(path: str | Path) -> None:
    """把工程路径插到最近打开列表首位（去重、限长）。"""
    config = load_config()
    text = str(path)
    recent: list[str] = [p for p in config.get("recent_projects", []) if p != text]
    recent.insert(0, text)
    config["recent_projects"] = recent[:_RECENT_LIMIT]
    save_config(config)


def remove_recent_project(path: str) -> None:
    config = load_config()
    text = str(path)
    config["recent_projects"] = [p for p in config.get("recent_projects", []) if p != text]
    save_config(config)


def clear_recent_projects() -> None:
    """清空最近打开记录（文件菜单「清除最近记录」）。"""
    config = load_config()
    if not config.get("recent_projects"):
        return
    config["recent_projects"] = []
    save_config(config)


def add_save_history(path: str | Path) -> None:
    """把工程路径插到历史保存记录首位（去重、限长）。"""
    config = load_config()
    text = str(path)
    history: list[str] = [p for p in config.get("save_history", []) if p != text]
    history.insert(0, text)
    config["save_history"] = history[:_HISTORY_LIMIT]
    save_config(config)


def remove_save_history(path: str) -> None:
    config = load_config()
    text = str(path)
    config["save_history"] = [p for p in config.get("save_history", []) if p != text]
    save_config(config)


def clear_save_history() -> None:
    """清空历史保存记录（文件菜单「清除历史记录」）。"""
    config = load_config()
    if not config.get("save_history"):
        return
    config["save_history"] = []
    save_config(config)


class _Proxy:
    """配置读取代理，带缓存；任何写操作后缓存自动失效。"""

    _cache: dict[str, Any] | None = None

    @classmethod
    def reload(cls) -> None:
        cls._cache = None

    @classmethod
    def _data(cls) -> dict[str, Any]:
        if cls._cache is None:
            cls._cache = load_config()
        return cls._cache

    @property
    def ui(self) -> dict[str, Any]:
        return self._data().get("ui", {})

    @property
    def ui_theme(self) -> str:
        theme = self.ui.get("theme", "light")
        return theme if theme in ("light", "dark") else "light"

    @property
    def ai_panel_expanded(self) -> bool:
        return bool(self.ui.get("ai_panel_expanded", False))

    @property
    def depth_amount_display(self) -> str:
        """主表格埋深 / 数量列非编辑态的显示口径："result" / "formula"。"""
        value = str(self.ui.get("depth_amount_display", "result"))
        return value if value in ("result", "formula") else "result"

    @property
    def last_dir(self) -> str:
        return str(self.ui.get("last_dir", ""))

    @property
    def ai(self) -> dict[str, Any]:
        return self._data().get("ai", {})

    @property
    def ai_providers(self) -> list[dict[str, Any]]:
        return list(self.ai.get("providers", []))

    @property
    def ai_active_provider(self) -> str:
        return str(self.ai.get("active_provider", ""))

    @property
    def ai_require_confirmation(self) -> bool:
        """AI 写操作是否需要人工确认（AI 设置里即改即存；默认不勾选）。"""
        return bool(self.ai.get("require_confirmation", False))

    def ai_provider(self, name: str) -> dict[str, Any] | None:
        for provider in self.ai_providers:
            if provider.get("name") == name:
                return provider
        return None

    # ------------------------------------------------------------------ MCP
    @property
    def mcp(self) -> dict[str, Any]:
        return self._data().get("mcp", {})

    @property
    def mcp_enabled(self) -> bool:
        return bool(self.mcp.get("enabled", False))

    @property
    def mcp_host(self) -> str:
        # 仅允许回环地址：DNS rebinding / 局域网访问防护
        return "127.0.0.1"

    @property
    def mcp_port(self) -> int:
        try:
            return int(self.mcp.get("port", 8765))
        except (TypeError, ValueError):
            return 8765

    @property
    def mcp_token(self) -> str:
        return str(self.mcp.get("token", ""))

    @property
    def mcp_allow_actions(self) -> bool:
        return bool(self.mcp.get("allow_actions", True))

    @property
    def mcp_require_confirmation(self) -> bool:
        return bool(self.mcp.get("require_confirmation", True))

    @property
    def mcp_allowed_dirs(self) -> list[str]:
        return [str(p) for p in self.mcp.get("allowed_dirs", [])]

    @property
    def recent_projects(self) -> list[str]:
        return [str(p) for p in self._data().get("recent_projects", [])]

    @property
    def save_history(self) -> list[str]:
        return [str(p) for p in self._data().get("save_history", [])]


def get_config() -> _Proxy:
    return _Proxy()
