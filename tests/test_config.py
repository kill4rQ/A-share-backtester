from __future__ import annotations

from pathlib import Path

import pytest

from stock_backtester.config import load_config
from stock_backtester.exceptions import ConfigError


def test_load_config_resolves_relative_output_path(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text(
        """
data:
  symbols: ["000001", "600519"]
  start_date: "2024-01-01"
  end_date: "2024-01-31"
  adjust: qfq
  output_dir: market-data
""".strip(),
        encoding="utf-8",
    )

    config = load_config(path)

    assert config.symbols == ("000001", "600519")
    assert config.adjust == "qfq"
    assert config.output_dir == (tmp_path / "market-data").resolve()


@pytest.mark.parametrize(
    ("yaml_body", "message"),
    [
        (
            "symbols: [1]\n  start_date: '2024-01-01'\n  end_date: '2024-01-31'",
            "带引号",
        ),
        (
            "symbols: ['000001']\n  start_date: '2024-02-01'\n  end_date: '2024-01-31'",
            "不能晚于",
        ),
        (
            "symbols: ['000001']\n"
            "  start_date: '2024-01-01'\n"
            "  end_date: '2024-01-31'\n"
            "  adjust: bad",
            "data.adjust",
        ),
    ],
)
def test_load_config_rejects_invalid_values(
    tmp_path: Path, yaml_body: str, message: str
) -> None:
    path = tmp_path / "config.yaml"
    path.write_text(f"data:\n  {yaml_body}\n", encoding="utf-8")

    with pytest.raises(ConfigError, match=message):
        load_config(path)
