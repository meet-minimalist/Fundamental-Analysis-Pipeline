"""Configuration loading.

Two kinds of configuration:

* ``get_settings()`` - typed main settings from ``config/settings.yaml``, overridable with
  environment variables ``STOCKINTEL_<SECTION>__<KEY>`` or ``config/settings.local.yaml``.
* ``load_yaml(name)`` - any other YAML file in ``config/`` (sources, calendar, llm, scoring,
  redflags, universe), merged with ``<name>.local.yaml`` when it exists.
"""

from __future__ import annotations

import copy
import functools
import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
CONFIG_DIR = Path(os.environ.get("STOCKINTEL_CONFIG_DIR", REPO_ROOT / "config"))


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Return a new dict: ``override`` merged into ``base`` recursively."""
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


@functools.cache
def load_yaml(name: str) -> dict[str, Any]:
    """Load ``config/<name>.yaml`` (+ ``<name>.local.yaml``). Result is cached; do not mutate."""
    stem = name.removesuffix(".yaml")
    path = CONFIG_DIR / f"{stem}.yaml"
    data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    local = CONFIG_DIR / f"{stem}.local.yaml"
    # STOCKINTEL_NO_LOCAL_CONFIG=1 (set by the tests): ignore machine-specific overrides
    if local.exists() and not os.environ.get("STOCKINTEL_NO_LOCAL_CONFIG"):
        data = deep_merge(data, yaml.safe_load(local.read_text(encoding="utf-8")) or {})
    return data


class AppSettings(BaseModel):
    name: str = "StockIntel"
    timezone: str = "Asia/Kolkata"
    data_root: Path = Path("./data")
    log_level: str = "INFO"
    keep_awake: bool = True  # Windows: no idle sleep while a worker / bootstrap runs (core/power.py)


class DatabaseSettings(BaseModel):
    url: str = "postgresql+psycopg://stockintel:stockintel@localhost:5432/stockintel"
    pool_size: int = 5


class UniverseSettings(BaseModel):
    mode: str = "pilot"
    pilot_file: str = "universe.yaml"
    deep_tier_size: int = 500
    history_years: int = 5
    peer_tier_a: bool = True


class StorageSettings(BaseModel):
    keep_raw_pdf: str = "deep_tier"
    disk_guard_min_free_gb: float = 5.0


class HttpSettings(BaseModel):
    user_agent: str = "Mozilla/5.0 (compatible; StockIntel/0.1; +personal-research)"
    timeout_seconds: float = 30.0
    max_retries: int = 4
    cache_ttl_hours: float = 6.0


class WebSettings(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8000


class _YamlSource(PydanticBaseSettingsSource):
    """Lowest-priority settings source: settings.yaml merged with settings.local.yaml."""

    def get_field_value(self, field, field_name):  # pragma: no cover - not used
        return None, field_name, False

    def __call__(self) -> dict[str, Any]:
        try:
            return dict(load_yaml("settings"))
        except FileNotFoundError:
            return {}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="STOCKINTEL_",
        env_nested_delimiter="__",
        env_file=str(REPO_ROOT / ".env"),
        extra="ignore",
    )

    app: AppSettings = Field(default_factory=AppSettings)
    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    universe: UniverseSettings = Field(default_factory=UniverseSettings)
    storage: StorageSettings = Field(default_factory=StorageSettings)
    http: HttpSettings = Field(default_factory=HttpSettings)
    web: WebSettings = Field(default_factory=WebSettings)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls,
        init_settings,
        env_settings,
        dotenv_settings,
        file_secret_settings,
    ):
        return (init_settings, env_settings, dotenv_settings, _YamlSource(settings_cls))

    @property
    def data_root(self) -> Path:
        root = self.app.data_root
        return root if root.is_absolute() else (REPO_ROOT / root).resolve()


@functools.cache
def get_settings() -> Settings:
    return Settings()


def source_config(source: str) -> dict[str, Any]:
    """Return the merged config of one source from ``sources.yaml`` (defaults applied)."""
    cfg = load_yaml("sources")
    defaults = cfg.get("defaults", {})
    try:
        entry = cfg["sources"][source]
    except KeyError as exc:
        raise KeyError(f"Unknown source '{source}' - add it to config/sources.yaml") from exc
    return deep_merge(defaults, entry or {})


def clear_caches() -> None:
    """For tests: forget cached settings and YAML files."""
    load_yaml.cache_clear()
    get_settings.cache_clear()
