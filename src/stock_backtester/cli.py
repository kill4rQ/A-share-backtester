"""Command-line entry points for data synchronization and backtesting."""

from __future__ import annotations

import argparse
import gc
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path

import pandas as pd

from stock_backtester.backtest import load_processed_data, load_processed_date_range
from stock_backtester.config import load_config
from stock_backtester.data.migrations import repair_tencent_sz000_volume_units
from stock_backtester.data.pipeline import run_download
from stock_backtester.data.provider import AkShareProvider
from stock_backtester.data.research import (
    audit_research_data,
    load_corporate_actions,
    load_security_status,
    sync_historical_index_membership,
    sync_historical_security_flags,
    sync_research_facts,
)
from stock_backtester.data.warehouse import SymbolSyncResult, sync_daily_warehouse
from stock_backtester.exceptions import StockBacktesterError
from stock_backtester.market_rules import AShareCostModel
from stock_backtester.portfolio import run_portfolio_backtest
from stock_backtester.reporting import save_portfolio_backtest
from stock_backtester.strategies.alpha101 import (
    alpha001_scores,
    alpha001_target_weights,
    apply_point_in_time_eligibility,
    equal_weight_universe_benchmark,
    evaluate_alpha001,
)
from stock_backtester.strategies.benchmarks import equal_weight_market_benchmark
from stock_backtester.strategies.moving_average import double_moving_average_target_weights


def _date_argument(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("日期必须是有效的 YYYY-MM-DD") from exc


def _years_before(value: date, years: int) -> date:
    try:
        return value.replace(year=value.year - years)
    except ValueError:
        return value.replace(year=value.year - years, day=28)


def _sync_progress(completed: int, total: int, result: SymbolSyncResult) -> None:
    if completed == total or completed % 25 == 0 or result.status == "failed":
        detail = f"：{result.error}" if result.error else ""
        print(f"[{completed}/{total}] {result.symbol} {result.status}{detail}", flush=True)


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

    sync = subparsers.add_parser(
        "sync-daily",
        help="全量或增量同步 A 股日线仓库",
    )
    sync.add_argument("--output-dir", type=Path, default=Path("data"), help="数据仓库根目录")
    sync.add_argument("--start-date", type=_date_argument, help="起始日；不填则按 --years 计算")
    sync.add_argument("--end-date", type=_date_argument, help="结束日；默认今天")
    sync.add_argument("--years", type=int, default=10, help="默认回溯年数（默认 10）")
    sync.add_argument(
        "--adjust",
        choices=("none", "qfq", "hfq"),
        default="qfq",
        help="复权方式（默认 qfq）",
    )
    sync.add_argument("--symbols", nargs="+", help="可选股票代码；不填则同步全部股票")
    sync.add_argument(
        "--status",
        action="append",
        choices=("listed", "delisted"),
        dest="statuses",
        help="只同步指定状态，可重复传入；默认同步全部",
    )
    sync.add_argument(
        "--include-delisted",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="尽力包含沪深退市股（默认开启）",
    )
    sync.add_argument("--workers", type=int, default=4, help="并发下载数（默认 4）")
    sync.add_argument("--retries", type=int, default=2, help="单股失败重试次数（默认 2）")
    sync.add_argument(
        "--request-timeout",
        type=float,
        default=15.0,
        help="东财单请求超时秒数（默认 15）",
    )
    sync.add_argument(
        "--sina-fallback",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="东财失败后是否启用新浪备用源（默认开启）",
    )
    sync.add_argument(
        "--tencent-fallback",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="东财失败后是否优先启用有超时的腾讯备用源（默认开启）",
    )
    sync.add_argument(
        "--adopt-existing-coverage",
        action="store_true",
        help="仅在已确认现有 raw 来自同一请求范围时，初始化覆盖元数据",
    )

    research = subparsers.add_parser(
        "sync-research",
        help="构建复权因子、公司行为、历史证券状态及指数快照",
    )
    research.add_argument("--output-dir", type=Path, default=Path("data"), help="数据仓库根目录")
    research.add_argument("--start-date", type=_date_argument, help="事实起始日；默认回溯十年")
    research.add_argument("--end-date", type=_date_argument, help="事实结束日；默认今天")
    research.add_argument("--years", type=int, default=10, help="默认回溯年数（默认 10）")
    research.add_argument(
        "--index-codes",
        nargs="+",
        default=["000300", "000905", "000852"],
        help="需要保存当前点时快照的中证指数代码",
    )

    historical_status = subparsers.add_parser(
        "sync-security-status",
        help="从 BaoStock 补齐沪深历史 ST 和停牌状态",
    )
    historical_status.add_argument("--output-dir", type=Path, default=Path("data"))
    historical_status.add_argument("--start-date", type=_date_argument)
    historical_status.add_argument("--end-date", type=_date_argument)
    historical_status.add_argument("--years", type=int, default=10)
    historical_status.add_argument(
        "--workers", type=int, default=4, help="BaoStock 独立会话数（默认 4）"
    )

    index_history = subparsers.add_parser(
        "sync-index-history",
        help="从 BaoStock 保存沪深300/中证500月度点时历史成分",
    )
    index_history.add_argument("--output-dir", type=Path, default=Path("data"))
    index_history.add_argument("--start-date", type=_date_argument)
    index_history.add_argument("--end-date", type=_date_argument)
    index_history.add_argument("--years", type=int, default=10)
    index_history.add_argument(
        "--index-codes", nargs="+", default=["000300", "000905"]
    )

    audit_research = subparsers.add_parser(
        "audit-research",
        help="只读审计本地研究事实的结构、覆盖和未解决项",
    )
    audit_research.add_argument("--output-dir", type=Path, default=Path("data"))

    repair_volume = subparsers.add_parser(
        "repair-tencent-volume",
        help="迁移旧腾讯适配器的深市 000 股票成交量单位",
    )
    repair_volume.add_argument(
        "--output-dir", type=Path, default=Path("data"), help="数据仓库根目录"
    )

    backtest = subparsers.add_parser(
        "backtest-ma",
        help="用前复权信号和不复权成交价运行双均线回测",
    )
    backtest.add_argument(
        "--adjusted-data",
        type=Path,
        default=Path("data/processed/daily/adjust=qfq"),
        help="计算均线信号的前复权年度数据目录",
    )
    backtest.add_argument(
        "--unadjusted-data",
        type=Path,
        default=Path("data/processed/daily_unadjusted"),
        help="用于真实撮合的不复权年度数据目录",
    )
    backtest.add_argument(
        "--data",
        type=Path,
        help="兼容旧用法的单一 processed Parquet；指定后不使用双数据模式",
    )
    backtest.add_argument("--short-window", type=int, default=20, help="短期均线（默认 20）")
    backtest.add_argument("--long-window", type=int, default=60, help="长期均线（默认 60）")
    backtest.add_argument(
        "--initial-cash",
        type=float,
        default=100_000.0,
        help="初始资金（默认 100000）",
    )
    backtest.add_argument(
        "--commission-rate",
        type=float,
        default=0.0003,
        help="单边佣金率（默认 0.0003）",
    )
    backtest.add_argument(
        "--minimum-commission",
        type=float,
        default=5.0,
        help="每笔最低佣金（默认 5）",
    )
    backtest.add_argument("--lot-size", type=int, default=100, help="每手股数（默认 100）")
    backtest.add_argument(
        "--slippage-bps",
        type=float,
        default=5.0,
        help="基础单边滑点基点（默认 5bp）",
    )
    backtest.add_argument(
        "--slippage-model",
        choices=("fixed", "volume_share", "square_root"),
        default="square_root",
        help="滑点模型（默认 square_root）",
    )
    backtest.add_argument(
        "--max-participation-rate",
        type=float,
        default=0.025,
        help="单日最多使用此前平均成交量的比例（默认 0.025）",
    )
    backtest.add_argument(
        "--volume-lookback",
        type=int,
        default=20,
        help="平均成交量回看交易日数（默认 20）",
    )
    backtest.add_argument(
        "--price-impact",
        type=float,
        default=0.1,
        help="volume_share 二次冲击系数（默认 0.1）",
    )
    backtest.add_argument(
        "--square-root-impact-coefficient",
        type=float,
        default=0.5,
        help="平方根冲击系数（默认 0.5）",
    )
    backtest.add_argument(
        "--volatility-lookback",
        type=int,
        default=20,
        help="日波动率回看交易日数（默认 20）",
    )
    backtest.add_argument(
        "--start-date",
        type=_date_argument,
        help="起始日 YYYY-MM-DD；默认双数据模式必填",
    )
    backtest.add_argument(
        "--end-date",
        type=_date_argument,
        help="结束日 YYYY-MM-DD；默认双数据模式必填",
    )
    backtest.add_argument(
        "--output-root",
        type=Path,
        default=Path("backtests"),
        help="回测结果根目录（默认 backtests）",
    )
    backtest.add_argument(
        "--data-manifest",
        type=Path,
        help="可选数据 manifest；默认按 adjusted/unadjusted 价格口径自动选择",
    )
    backtest.add_argument(
        "--benchmark-data",
        type=Path,
        help="可选单指数 Parquet；不填则使用可观测A股全市场每日等权基准",
    )
    backtest.add_argument(
        "--trading-calendar",
        type=Path,
        default=Path("data/metadata/trading_calendar.parquet"),
        help="交易日历 Parquet（存在时自动使用）",
    )
    backtest.add_argument(
        "--price-mode",
        choices=("adjusted", "unadjusted"),
        default="adjusted",
        help="仅用于兼容 --data 模式；不复权时叠加公司行为",
    )
    backtest.add_argument(
        "--research-root",
        type=Path,
        default=Path("data"),
        help="公司行为和历史证券状态根目录（默认 data）",
    )
    backtest.add_argument(
        "--use-research-facts",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="使用已存在的历史证券状态；不复权模式下必须存在公司行为事实",
    )
    backtest.add_argument(
        "--delisting-policy",
        choices=("strict", "zero", "recovery"),
        default="strict",
        help="未解决退市事件的处理；默认 strict 拒绝猜测",
    )
    backtest.add_argument(
        "--rights-policy",
        choices=("ignore", "subscribe_with_cash"),
        default="ignore",
        help="配股处理；默认 ignore，可选使用可用现金认购",
    )
    backtest.add_argument(
        "--dividend-tax-policy",
        choices=("none", "deferred_individual"),
        default="deferred_individual",
        help="红利税；默认按个人持有期在卖出时延后扣税",
    )
    backtest.add_argument(
        "--delisting-recovery-rate",
        type=float,
        default=0.0,
        help="recovery 模式的默认回收率（0 到 1）",
    )

    alpha001 = subparsers.add_parser(
        "backtest-alpha001",
        help="运行 Alpha101 Alpha#1 的全市场只做多横截面回测",
    )
    alpha001.add_argument(
        "--adjusted-data",
        type=Path,
        default=Path("data/processed/daily/adjust=qfq"),
        help="用于计算信号的前复权年度数据目录",
    )
    alpha001.add_argument(
        "--unadjusted-data",
        type=Path,
        default=Path("data/processed/daily_unadjusted"),
        help="用于真实撮合的不复权年度数据目录",
    )
    alpha001.add_argument("--start-date", type=_date_argument, required=True)
    alpha001.add_argument("--end-date", type=_date_argument, required=True)
    alpha001.add_argument(
        "--top-fraction", type=float, default=0.10, help="每日最高分持仓比例（默认 0.10）"
    )
    alpha001.add_argument(
        "--minimum-universe", type=int, default=100, help="最小有效横截面股票数（默认 100）"
    )
    alpha001.add_argument(
        "--initial-cash", type=float, default=100_000_000.0, help="初始资金（默认一亿元）"
    )
    alpha001.add_argument("--commission-rate", type=float, default=0.0003)
    alpha001.add_argument("--minimum-commission", type=float, default=5.0)
    alpha001.add_argument("--lot-size", type=int, default=100)
    alpha001.add_argument("--slippage-bps", type=float, default=5.0)
    alpha001.add_argument(
        "--slippage-model",
        choices=("fixed", "volume_share", "square_root"),
        default="square_root",
    )
    alpha001.add_argument("--max-participation-rate", type=float, default=0.025)
    alpha001.add_argument("--volume-lookback", type=int, default=20)
    alpha001.add_argument("--price-impact", type=float, default=0.1)
    alpha001.add_argument("--square-root-impact-coefficient", type=float, default=0.5)
    alpha001.add_argument("--volatility-lookback", type=int, default=20)
    alpha001.add_argument(
        "--delisting-policy",
        choices=("strict", "zero", "recovery"),
        default="strict",
    )
    alpha001.add_argument(
        "--rights-policy",
        choices=("ignore", "subscribe_with_cash"),
        default="ignore",
    )
    alpha001.add_argument(
        "--dividend-tax-policy",
        choices=("none", "deferred_individual"),
        default="deferred_individual",
    )
    alpha001.add_argument("--delisting-recovery-rate", type=float, default=0.0)
    alpha001.add_argument("--research-root", type=Path, default=Path("data"))
    alpha001.add_argument(
        "--trading-calendar",
        type=Path,
        default=Path("data/metadata/trading_calendar.parquet"),
    )
    alpha001.add_argument("--output-root", type=Path, default=Path("backtests"))
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "download":
            config = load_config(args.config)
            artifacts = run_download(config)
            for item in artifacts:
                warning_count = len(item.validation.warnings)
                print(f"{item.symbol}: 已保存 {item.clean_parquet} （校验警告 {warning_count} 条）")
            return 0

        if args.command == "sync-daily":
            end_date = args.end_date or date.today()
            if args.years <= 0:
                raise StockBacktesterError("--years 必须大于零")
            start_date = args.start_date or _years_before(end_date, args.years)
            sync_result = sync_daily_warehouse(
                args.output_dir,
                start_date=start_date,
                end_date=end_date,
                workers=args.workers,
                adjust=args.adjust,
                symbols=args.symbols,
                statuses=args.statuses,
                include_delisted=args.include_delisted,
                retries=args.retries,
                adopt_existing_coverage=args.adopt_existing_coverage,
                provider_factory=lambda: AkShareProvider(
                    args.request_timeout,
                    use_sina_fallback=args.sina_fallback,
                    use_tencent_fallback=args.tencent_fallback,
                ),
                progress=_sync_progress,
            )
            print(f"数据版本：{sync_result.dataset_version}")
            print(
                f"请求 {sync_result.requested} 只，下载 {sync_result.succeeded} 只，"
                f"复用 {sync_result.reused} 只，失败 {sync_result.failed} 只"
            )
            print(f"Manifest：{sync_result.manifest_path}")
            print(f"校验/失败清单：{sync_result.validation_path}")
            return 0 if sync_result.failed == 0 else 2

        if args.command == "sync-research":
            end_date = args.end_date or date.today()
            if args.years <= 0:
                raise StockBacktesterError("--years 必须大于零")
            start_date = args.start_date or _years_before(end_date, args.years)
            result = sync_research_facts(
                args.output_dir,
                start_date=start_date,
                end_date=end_date,
                index_codes=args.index_codes,
                progress=lambda message: print(message, flush=True),
            )
            print(f"研究事实 Manifest：{result.manifest_path}")
            print(
                f"复权因子 {result.adjustment_rows:,} 行，现金分红 {result.dividend_rows:,} 行，"
                f"送转 {result.split_rows:,} 行，配股 {result.rights_rows:,} 行，"
                f"退市事件 {result.delisting_rows:,} 行，"
                f"证券状态 {result.status_rows:,} 行，指数成分 {result.index_rows:,} 行"
            )
            return 0

        if args.command == "sync-security-status":
            end_date = args.end_date or date.today()
            if args.years <= 0:
                raise StockBacktesterError("--years 必须大于零")
            start_date = args.start_date or _years_before(end_date, args.years)
            result = sync_historical_security_flags(
                args.output_dir,
                start_date=start_date,
                end_date=end_date,
                workers=args.workers,
                progress=lambda completed, total, symbol, status: print(
                    f"[{completed}/{total}] {symbol} {status}", flush=True
                ),
            )
            print(
                f"请求 {result.requested:,} 只，成功 {result.succeeded:,} 只，"
                f"失败 {result.failed:,} 只；原始状态区间 {result.interval_rows:,} 行，"
                f"合并规则后 {result.status_rows:,} 行"
            )
            print(f"证券状态 Manifest：{result.manifest_path}")
            return 0 if result.failed == 0 else 2

        if args.command == "sync-index-history":
            end_date = args.end_date or date.today()
            if args.years <= 0:
                raise StockBacktesterError("--years 必须大于零")
            start_date = args.start_date or _years_before(end_date, args.years)
            result = sync_historical_index_membership(
                args.output_dir,
                start_date=start_date,
                end_date=end_date,
                index_codes=args.index_codes,
                progress=lambda completed, total, code, query_date, status: print(
                    f"[{completed}/{total}] {code} {query_date} {status}", flush=True
                ),
            )
            print(
                f"请求 {result.requested_snapshots:,} 个快照，"
                f"成功 {result.succeeded_snapshots:,} 个，"
                f"失败 {result.failed_snapshots:,} 个；"
                f"累计成分记录 {result.membership_rows:,} 行"
            )
            print(f"指数历史 Manifest：{result.manifest_path}")
            return 0 if result.failed_snapshots == 0 else 2

        if args.command == "audit-research":
            result = audit_research_data(args.output_dir)
            print(f"研究事实审计：{result.report_path}")
            print(
                f"阻断问题 {len(result.blocking_issues)} 项，"
                f"警告 {len(result.warnings)} 项"
            )
            for issue in result.blocking_issues:
                print(f"[BLOCK] {issue}")
            for warning in result.warnings:
                print(f"[WARN] {warning}")
            return 0 if not result.blocking_issues else 2

        if args.command == "repair-tencent-volume":
            result = repair_tencent_sz000_volume_units(args.output_dir)
            print(
                f"扫描 {result.scanned} 个旧接口文件，修复 {result.repaired} 个，"
                f"已正确 {result.skipped} 个"
            )
            print(f"迁移报告：{result.report_path}")
            return 0

        if args.command == "backtest-alpha001":
            adjusted = load_processed_date_range(
                args.adjusted_data,
                start_date=args.start_date,
                end_date=args.end_date,
                columns=["date", "symbol", "close"],
                warmup_calendar_days=60,
            )
            status = load_security_status(args.research_root)
            scores = alpha001_scores(adjusted)
            scores = scores[
                (scores["date"].dt.date >= args.start_date)
                & (scores["date"].dt.date <= args.end_date)
            ].reset_index(drop=True)
            scores = apply_point_in_time_eligibility(scores, status)
            targets = alpha001_target_weights(
                scores,
                top_fraction=args.top_fraction,
                minimum_universe=args.minimum_universe,
            )
            evaluation = evaluate_alpha001(
                scores,
                adjusted,
                quantile_fraction=args.top_fraction,
            )
            benchmark = equal_weight_universe_benchmark(evaluation)
            benchmark_start = pd.Timestamp(args.start_date)
            if benchmark.index.min() > benchmark_start:
                benchmark = pd.concat(
                    [
                        pd.Series([1.0], index=pd.DatetimeIndex([benchmark_start])),
                        benchmark,
                    ]
                ).sort_index()
            selected_values = targets.merge(
                scores[["date", "symbol", "alpha001_raw", "alpha001"]],
                on=["date", "symbol"],
                how="left",
            )
            del adjusted, scores
            gc.collect()

            market = load_processed_date_range(
                args.unadjusted_data,
                start_date=args.start_date,
                end_date=args.end_date,
                columns=[
                    "date",
                    "symbol",
                    "open",
                    "high",
                    "low",
                    "close",
                    "volume",
                    "amount",
                ],
            )
            calendar_data = pd.read_parquet(args.trading_calendar)
            if "date" not in calendar_data.columns:
                raise StockBacktesterError("交易日历 Parquet 缺少 date 字段")
            cost_model = AShareCostModel(
                commission_rate=args.commission_rate,
                minimum_commission=args.minimum_commission,
                slippage_bps=args.slippage_bps,
                slippage_model=args.slippage_model,
                max_participation_rate=args.max_participation_rate,
                volume_lookback=args.volume_lookback,
                price_impact=args.price_impact,
                square_root_impact_coefficient=args.square_root_impact_coefficient,
                volatility_lookback=args.volatility_lookback,
            )
            result = run_portfolio_backtest(
                market,
                targets,
                initial_cash=args.initial_cash,
                lot_size=args.lot_size,
                cost_model=cost_model,
                trading_calendar=calendar_data["date"],
                corporate_actions=load_corporate_actions(args.research_root),
                security_status=status,
                rights_policy=args.rights_policy,
                dividend_tax_policy=args.dividend_tax_policy,
                delisting_policy=args.delisting_policy,
                delisting_recovery_rate=args.delisting_recovery_rate,
            )
            run_dir = save_portfolio_backtest(
                result,
                strategy_name="alpha101-alpha001-long-top-quantile",
                strategy_parameters={
                    "paper_formula": (
                        "rank(Ts_ArgMax(SignedPower((returns < 0 ? "
                        "stddev(returns,20) : close),2),5))-0.5"
                    ),
                    "portfolio_mapping": "long-only top fraction, daily equal weight",
                    "top_fraction": args.top_fraction,
                    "minimum_universe": args.minimum_universe,
                    "start_date": args.start_date,
                    "end_date": args.end_date,
                    "initial_cash": args.initial_cash,
                    "price_mode": "qfq signal, unadjusted execution",
                    "delisting_policy": args.delisting_policy,
                    "delisting_recovery_rate": args.delisting_recovery_rate,
                    "rights_policy": args.rights_policy,
                    "dividend_tax_policy": args.dividend_tax_policy,
                },
                cost_model=cost_model,
                output_root=args.output_root,
                data_manifest=args.research_root / "metadata/manifests/daily_adjust=none.json",
                signal_data_manifest=args.research_root / "metadata/manifest.json",
                research_manifest=args.research_root / "metadata/research_manifest.json",
                benchmark=benchmark,
                benchmark_name="A-share observed-universe equal-weight",
                factor_daily=evaluation.daily,
                factor_summary=evaluation.summary,
                factor_values=selected_values,
            )
            print(f"Alpha#1 平均 Spearman IC：{evaluation.summary['mean_spearman_ic']:.6f}")
            print(f"Alpha#1 年化 ICIR：{evaluation.summary['annualized_icir']:.3f}")
            print(
                "Alpha#1 日均最高组减最低组次日收益："
                f"{evaluation.summary['mean_daily_long_short_spread']:.4%}"
            )
        else:
            hybrid_mode = args.data is None
            if hybrid_mode and (args.start_date is None or args.end_date is None):
                raise StockBacktesterError(
                    "双数据回测必须指定 --start-date 和 --end-date，以便只读取相关年度分区"
                )
            if hybrid_mode:
                signal_data = load_processed_date_range(
                    args.adjusted_data,
                    start_date=args.start_date,
                    end_date=args.end_date,
                    columns=["date", "symbol", "close"],
                    warmup_calendar_days=max(args.long_window * 2, 30),
                )
                data = load_processed_date_range(
                    args.unadjusted_data,
                    start_date=args.start_date,
                    end_date=args.end_date,
                    columns=[
                        "date",
                        "symbol",
                        "open",
                        "high",
                        "low",
                        "close",
                        "volume",
                        "amount",
                    ],
                )
            else:
                signal_data = load_processed_data(args.data)
                signal_data["date"] = pd.to_datetime(signal_data["date"], errors="coerce")
                if args.start_date is not None:
                    signal_data = signal_data[signal_data["date"].dt.date >= args.start_date]
                if args.end_date is not None:
                    signal_data = signal_data[signal_data["date"].dt.date <= args.end_date]
                data = signal_data
            targets = double_moving_average_target_weights(
                signal_data,
                short_window=args.short_window,
                long_window=args.long_window,
            )
            if hybrid_mode:
                target_dates = pd.to_datetime(targets["date"]).dt.normalize()
                prior = target_dates[target_dates <= pd.Timestamp(args.start_date)]
                pieces: list[pd.DataFrame] = []
                if not prior.empty:
                    anchor = targets[target_dates == prior.max()].copy()
                    anchor["date"] = pd.Timestamp(args.start_date)
                    pieces.append(anchor)
                later = targets[target_dates > pd.Timestamp(args.start_date)]
                if not later.empty:
                    pieces.append(later)
                if pieces:
                    targets = pd.concat(pieces, ignore_index=True)
                else:
                    raise StockBacktesterError("指定区间及其预热期内没有双均线目标仓位")
            cost_model = AShareCostModel(
                commission_rate=args.commission_rate,
                minimum_commission=args.minimum_commission,
                slippage_bps=args.slippage_bps,
                slippage_model=args.slippage_model,
                max_participation_rate=args.max_participation_rate,
                volume_lookback=args.volume_lookback,
                price_impact=args.price_impact,
                square_root_impact_coefficient=args.square_root_impact_coefficient,
                volatility_lookback=args.volatility_lookback,
            )
            trading_calendar: pd.Series | None = None
            if args.trading_calendar.is_file():
                calendar_data = pd.read_parquet(args.trading_calendar)
                if "date" not in calendar_data.columns:
                    raise StockBacktesterError("交易日历 Parquet 缺少 date 字段")
                trading_calendar = calendar_data["date"]
            corporate_actions: pd.DataFrame | None = None
            security_status: pd.DataFrame | None = None
            research_manifest: Path | None = None
            if args.use_research_facts:
                status_path = args.research_root / "security_status/history.parquet"
                if status_path.is_file():
                    security_status = load_security_status(args.research_root)
                elif hybrid_mode:
                    raise StockBacktesterError(
                        "双数据回测缺少历史证券状态，请先运行 "
                        "sync-security-status"
                    )
                if hybrid_mode or args.price_mode == "unadjusted":
                    corporate_actions = load_corporate_actions(args.research_root)
                    if corporate_actions.empty:
                        raise StockBacktesterError(
                            "不复权回测缺少公司行为事实，请先运行 sync-research"
                        )
                candidate_manifest = args.research_root / "metadata/research_manifest.json"
                if candidate_manifest.is_file():
                    research_manifest = candidate_manifest
            elif hybrid_mode or args.price_mode == "unadjusted":
                raise StockBacktesterError("不复权回测不能关闭研究事实，否则会漏算公司行为")
            result = run_portfolio_backtest(
                data,
                targets,
                initial_cash=args.initial_cash,
                lot_size=args.lot_size,
                cost_model=cost_model,
                trading_calendar=trading_calendar,
                corporate_actions=corporate_actions,
                security_status=security_status,
                rights_policy=args.rights_policy,
                dividend_tax_policy=args.dividend_tax_policy,
                delisting_policy=args.delisting_policy,
                delisting_recovery_rate=args.delisting_recovery_rate,
            )
            benchmark: pd.Series | None = None
            benchmark_name: str
            if args.benchmark_data is not None:
                benchmark_data = load_processed_data(args.benchmark_data)
                required = {"date", "close"}
                missing = sorted(required - set(benchmark_data.columns))
                if missing:
                    raise StockBacktesterError(
                        f"基准 Parquet 缺少字段：{', '.join(missing)}"
                    )
                if "symbol" in benchmark_data and benchmark_data["symbol"].nunique() > 1:
                    raise StockBacktesterError("--benchmark-data 只能包含一个指数或证券")
                benchmark_data["date"] = pd.to_datetime(benchmark_data["date"], errors="coerce")
                benchmark = benchmark_data.sort_values("date").set_index("date")["close"]
                benchmark_name = args.benchmark_data.stem
            else:
                benchmark = equal_weight_market_benchmark(signal_data)
                benchmark_name = "A-share observed-universe equal-weight"
            data_manifest = args.data_manifest
            if data_manifest is None:
                data_manifest = (
                    args.research_root / "metadata/manifests/daily_adjust=none.json"
                    if hybrid_mode or args.price_mode == "unadjusted"
                    else args.research_root / "metadata/manifest.json"
                )
            run_dir = save_portfolio_backtest(
                result,
                strategy_name="double-moving-average",
                strategy_parameters={
                    "short_window": args.short_window,
                    "long_window": args.long_window,
                    "initial_cash": args.initial_cash,
                    "lot_size": args.lot_size,
                    "trading_calendar": (
                        str(args.trading_calendar.resolve())
                        if trading_calendar is not None
                        else None
                    ),
                    "price_mode": (
                        "qfq signal, unadjusted execution"
                        if hybrid_mode
                        else f"legacy single data: {args.price_mode}"
                    ),
                    "signal_data": str(
                        (args.adjusted_data if hybrid_mode else args.data).expanduser().resolve()
                    ),
                    "execution_data": str(
                        (args.unadjusted_data if hybrid_mode else args.data).expanduser().resolve()
                    ),
                    "delisting_policy": args.delisting_policy,
                    "delisting_recovery_rate": args.delisting_recovery_rate,
                    "rights_policy": args.rights_policy,
                    "dividend_tax_policy": args.dividend_tax_policy,
                },
                cost_model=cost_model,
                output_root=args.output_root,
                data_manifest=data_manifest,
                signal_data_manifest=(
                    args.research_root / "metadata/manifest.json" if hybrid_mode else None
                ),
                research_manifest=research_manifest,
                benchmark=benchmark,
                benchmark_name=benchmark_name,
            )
    except StockBacktesterError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1

    print(f"区间：{result.start_date} 至 {result.end_date}")
    print(f"初始资金：{result.initial_cash:,.2f}")
    print(f"期末权益：{result.final_equity:,.2f}")
    print(f"策略总收益：{result.total_return:.2%}")
    print(f"策略年化收益：{result.annualized_return:.2%}")
    print(f"年化波动率：{result.annualized_volatility:.2%}")
    print(f"夏普比率（无风险利率按 0）：{result.sharpe_ratio:.3f}")
    print(f"最大回撤：{result.max_drawdown:.2%}")
    print(f"成交笔数：{result.trade_count}")
    print(f"被拒订单：{result.rejected_order_count}")
    print(f"容量受限订单：{result.capacity_constrained_order_count}")
    print(f"显式费用：{result.total_explicit_fees:,.2f}")
    print(f"滑点成本：{result.total_slippage_cost:,.2f}")
    print(f"结果目录：{run_dir}")
    return 0
