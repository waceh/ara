"""Load / save YAML configs with validation."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import ValidationError

from ..paths import ara_home
from .models import GlobalConfig, WorkspaceConfig


class ConfigError(Exception):
    pass


def _read_yaml(path: Path) -> dict:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as e:
        raise ConfigError(f"{path}: invalid YAML: {e}") from e
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: top level must be a mapping")
    return data


def _write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    tmp.replace(path)


def global_config_path() -> Path:
    return ara_home() / "config.yaml"


def load_global() -> GlobalConfig:
    path = global_config_path()
    if not path.exists():
        return GlobalConfig()
    try:
        return GlobalConfig.model_validate(_read_yaml(path))
    except ValidationError as e:
        raise ConfigError(f"{path}:\n{e}") from e


def save_global(cfg: GlobalConfig) -> None:
    _write_yaml(global_config_path(), cfg.model_dump(mode="json", exclude_defaults=False))


def load_workspace(path: Path) -> WorkspaceConfig:
    if not path.exists():
        raise ConfigError(f"workspace config not found: {path}")
    try:
        return WorkspaceConfig.model_validate(_read_yaml(path))
    except ValidationError as e:
        raise ConfigError(f"{path}:\n{e}") from e


def save_workspace(path: Path, cfg: WorkspaceConfig) -> None:
    data = cfg.model_dump(mode="json", exclude_defaults=True)
    data = {"schema_version": cfg.schema_version, "id": cfg.id, **data}
    _write_yaml(path, data)
