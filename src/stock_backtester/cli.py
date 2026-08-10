"""Command-line entry point for the phase-one data pipeline."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from stock_backtester.config import load_config
from stock_backtester.data.pipeline import run_download
from stock_backtester.exceptions import StockBacktesterError


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="stock-backtester",
        description="下载、清洗并校验 A 股日线数据",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    download = subparsers.add_parser("download", help="按 YAML 配置下载日线数据")
    download.add_argument(
        "--config",
        type=Path,
        default=Path("config.yaml"),
        help="配置文件路径（默认：config.yaml）",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        config = load_config(args.config)
        artifacts = run_download(config)
    except StockBacktesterError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1

    for item in artifacts:
        warning_count = len(item.validation.warnings)
        print(
            f"{item.symbol}: 已保存 {item.clean_parquet} "
            f"（校验警告 {warning_count} 条）"
        )
    return 0
