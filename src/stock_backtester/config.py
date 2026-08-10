"""Load and validate the small YAML configuration used by the data pipeline."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from stock_backtester.exceptions import ConfigError

VALID_ADJUSTMENTS = {"none", "qfq", "hfq"}
SYMBOL_PATTERN = re.compile(r"^\d{6}$")


@dataclass(frozen=True)
class DataConfig:
    """Validated parameters needed to download daily bars."""

    symbols: tuple[str, ...]
    start_date: date
    end_date: date
    adjust: str
    output_dir: Path


def _parse_date(value: Any, field_name: str) -> date:
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        raise ConfigError(f"{field_name} 必须是 YYYY-MM-DD 格式的字符串")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ConfigError(f"{field_name} 必须是有效的 YYYY-MM-DD 日期") from exc


def _parse_symbols(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise ConfigError("data.symbols 必须是非空列表")

    symbols: list[str] = []
    for symbol in value:
        if not isinstance(symbol, str):
            raise ConfigError("股票代码必须写成带引号的六位字符串，例如 \"000001\"")
        normalized = symbol.strip()
        if not SYMBOL_PATTERN.fullmatch(normalized):
            raise ConfigError(f"无效股票代码 {symbol!r}：应为六位数字")
        symbols.append(normalized)

    if len(symbols) != len(set(symbols)):
        raise ConfigError("data.symbols 中存在重复股票代码")
    return tuple(symbols)


def load_config(path: str | Path) -> DataConfig:
    """Read YAML and return a strictly validated configuration."""

    config_path = Path(path).expanduser().resolve()
    if not config_path.is_file():
        raise ConfigError(f"配置文件不存在：{config_path}")

    try:
        content = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"YAML 格式错误：{exc}") from exc

    if not isinstance(content, dict) or not isinstance(content.get("data"), dict):
        raise ConfigError("配置文件必须包含 data 映射")

    raw = content["data"]
    required = {"symbols", "start_date", "end_date"}
    missing = sorted(required - raw.keys())
    if missing:
        raise ConfigError(f"缺少配置项：{', '.join(f'data.{item}' for item in missing)}")

    symbols = _parse_symbols(raw["symbols"])
    start_date = _parse_date(raw["start_date"], "data.start_date")
    end_date = _parse_date(raw["end_date"], "data.end_date")
    if start_date > end_date:
        raise ConfigError("data.start_date 不能晚于 data.end_date")

    adjust = raw.get("adjust", "none")
    if adjust not in VALID_ADJUSTMENTS:
        choices = ", ".join(sorted(VALID_ADJUSTMENTS))
        raise ConfigError(f"data.adjust 必须是以下之一：{choices}")

    output_value = raw.get("output_dir", "data")
    if not isinstance(output_value, str) or not output_value.strip():
        raise ConfigError("data.output_dir 必须是非空路径字符串")
    output_path = Path(output_value).expanduser()
    if not output_path.is_absolute():
        output_path = config_path.parent / output_path

    return DataConfig(
        symbols=symbols,
        start_date=start_date,
        end_date=end_date,
        adjust=adjust,
        output_dir=output_path.resolve(),
    )
