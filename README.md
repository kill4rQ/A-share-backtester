# stock-backtester

一个从零学习 A 股数据工程和回测的 Python 项目。项目已包含可续传的日线数据仓库、数据版本与校验、
多股只做多账户、A 股交易成本、次日开盘执行，以及每次回测的独立完整报告。

> 本项目用于学习和研究，不构成投资建议。AKShare 聚合公开数据源，接口和上游数据都可能
> 变化；正式研究前应抽样核对，并使用成熟框架或另一数据源交叉验证。

## 当前范围

- 从 AKShare 获取当前 A 股列表，并尽力合并沪深暂停/终止上市 A 股（排除 B 股）
- 全量或增量下载日线；东财不可用时依次尝试带超时的腾讯兼容接口和新浪备用源
- 单股失败会重试并记录，不会阻断后续股票
- 每只股票保留一份可合并的供应商原始 CSV
- processed 按年生成单个 Parquet，避免因子研究时读取几千个小文件
- manifest 记录股票池快照、范围、复权方式、文件哈希和 `dataset_version`
- 单独保存 A 股交易日历，并纳入 `dataset_version`
- 多资产只做多账户，按目标权重分配资金，先卖后买
- 信号在收盘后产生，下一市场交易日开盘执行
- 印花税和过户费按历史日期分段，佣金和滑点可配置
- 停牌/无流动性不成交，一字涨停不买、一字跌停不卖，被阻订单后续重试
- 不复权真实成交价与复权因子分离；现金分红、送转和退市结算由独立事件驱动
- 深市历史简称生成点时 ST/退市整理状态；沪市/北交所缺失部分明确标为不完整
- 指数成分按观测日期存快照，没有历史快照时拒绝使用未来成员
- 每次回测单独保存配置、数据/代码版本、逐日权益、订单、成交、持仓、汇总和收益图
- Alpha101 Alpha#1 的点时横截面计算、IC/分组评价和只做多组合映射

项目仍不是券商级撮合器，也不包含 Django、CTP 或实盘交易。详细成交假设见
[`docs/backtest-assumptions.md`](docs/backtest-assumptions.md)。

## 项目结构

```text
stock-backtester/
├── docs/
│   └── backtest-assumptions.md
├── src/stock_backtester/
│   ├── cli.py
│   ├── config.py
│   ├── backtest.py             # 早期单股回测，保留兼容
│   ├── portfolio.py            # 多资产账户和订单执行
│   ├── market_rules.py         # 印花税、过户费、佣金、滑点
│   ├── reporting.py            # 结果目录和收益图
│   ├── strategies/
│   │   ├── alpha101.py            # Alpha#1 因子、点时过滤和横截面评价
│   │   └── moving_average.py
│   └── data/
│       ├── calendar.py
│       ├── cleaning.py
│       ├── pipeline.py         # 第一阶段配置式单批下载
│       ├── provider.py
│       ├── research.py         # 复权因子、公司行为、状态和指数快照
│       ├── universe.py         # 当前＋退市股票池
│       ├── validation.py
│       └── warehouse.py        # 可续传仓库和年度 Parquet
├── tests/
├── config.example.yaml
├── pyproject.toml
└── README.md
```

## 环境准备

推荐 Python 3.11（项目最低支持 3.10）。不要把虚拟环境提交到 Git。

```bash
python3.11 -m venv .venv
source .venv/bin/activate       # Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

## 同步十年全市场日线

`sync-daily` 在未指定股票时获取全部目标股票。默认回溯十年、前复权、4 并发、单股失败重试两次。

```bash
stock-backtester sync-daily --output-dir data --years 10
```

指定精确范围：

```bash
stock-backtester sync-daily \
  --output-dir data \
  --start-date 2016-08-10 \
  --end-date 2026-08-10 \
  --adjust qfq \
  --include-delisted \
  --workers 8 \
  --retries 2 \
  --request-timeout 15
```

再次运行会读取本地覆盖范围，对需要更新的股票只回溯 14 天并合并去重。失败清单保存在
`metadata/validation/`，命令在存在失败时返回退出码 2，但会继续完成其他股票。
已知上市/退市日的股票会将单股请求范围限制在该存续区间内。
`--no-sina-fallback` 可用于已尝试过备用源后的最终快速重建，避免上游无超时请求无限等待。
coverage 记录每只股票已成功请求的范围，不用“最后一根 K 线”猜测停牌股的数据完整性。
用 `--symbols` 补抓少量股票时只更新这些股票的 raw；年度 Parquet 仍从仓库内全部 raw 重建。

前复权仓库结构：

```text
data/
├── raw/
│   └── provider=akshare/
│       └── adjust=qfq/
│           ├── 000001.csv
│           └── ...
├── processed/
│   └── daily/
│       └── adjust=qfq/
│           ├── year=2016/data.parquet
│           ├── year=2017/data.parquet
│           └── ...
└── metadata/
    ├── manifest.json
    ├── trading_calendar.parquet
    ├── coverage/adjust=qfq/<symbol>.json
    ├── universe/<batch>.csv
    └── validation/<batch>.json
```

`data/` 是本地数据仓库，已被 Git 忽略。需要另行备份，不能把 Git 当成行情数据备份。

## 不复权事实仓库和研究事实

真实撮合与公司行为应使用不复权价格。先同步全市场不复权日线，再构建派生事实：

```bash
stock-backtester sync-daily \
  --output-dir data \
  --start-date 2016-08-10 \
  --end-date 2026-08-10 \
  --adjust none \
  --include-delisted

stock-backtester sync-research \
  --output-dir data \
  --start-date 2016-08-10 \
  --end-date 2026-08-10
```

研究事实结构为：

```text
data/
├── raw/daily_unadjusted/provider=akshare/
├── processed/daily_unadjusted/year=<year>/data.parquet
├── factors/adjustment/year=<year>/data.parquet
├── corporate_actions/
│   ├── dividends.parquet
│   ├── splits.parquet
│   ├── rights.parquet
│   ├── mergers.parquet
│   └── delistings.parquet
├── security_status/history.parquet
├── index_membership/index=<code>/snapshot=<date>/data.parquet
└── metadata/research_manifest.json
```

分红报告期原始响应也按期缓存，后续更新不会重复下载完整十年。244 只历史退市股的终止交易前
日线已经可以通过腾讯兼容备用源补齐；但最终现金收购、换股、清算或转板必须依赖逐公司事件证据。
无法确认时保存为 `unresolved`，不会一律假设归零。字段、manifest 和点时约束见
[`docs/data-model.md`](docs/data-model.md)。

旧版腾讯兼容代码曾将深市 `000xxx` 股票误当成指数，导致成交量少 100 倍。已有旧 coverage 时可
运行一次显式迁移；它先用成交额/不复权对照确认单位，只改旧接口文件，并输出迁移报告：

```bash
stock-backtester repair-tencent-volume --output-dir data
```

## 数据字段

年度 Parquet 的稳定核心字段为：`date`、`symbol`、`open`、`high`、`low`、`close`、
`volume`、`amount`。股票名称、交易所、当前/退市状态单独保存在 universe 快照，避免将当前名称
伪装成历史点时状态。

## 双均线回测和结果

策略在每日收盘后比较短期和长期均线。对多只股票使用时，所有处于多头状态的股票等权；信号在下一
个市场交易日开盘执行。

```bash
stock-backtester backtest-ma \
  --adjusted-data data/processed/daily/adjust=qfq \
  --unadjusted-data data/processed/daily_unadjusted \
  --start-date 2020-01-01 \
  --end-date 2025-12-31 \
  --short-window 20 \
  --long-window 60 \
  --initial-cash 100000 \
  --slippage-bps 5
```

读取年度仓库时，`--data` 也可以指向包含 Parquet 的数据集目录。每次运行会创建独立目录：

```text
backtests/
└── double-moving-average/
    └── <UTC时间>_<参数哈希>/
        ├── config.json
        ├── summary.json
        ├── daily.csv
        ├── daily.parquet
        ├── daily_readable.txt
        ├── orders.csv
        ├── trades.csv
        ├── corporate_actions.csv
        ├── positions.parquet
        ├── equity_curve.png
        └── artifacts.json
```

- `daily` 记录每日现金、市值、权益、当日/累计收益、回撤、换手、费用和被拒订单。
- `daily_readable.txt` 是金额、百分比已格式化并按列对齐的人类阅读版本；精确计算仍以
  `daily.csv/parquet` 为准。
- `orders` 记录所有下单意图，包括因停牌、无流动性或一字板被拒的订单。
- `trades` 记录真正成交的价格、股数、佣金、印花税、过户费和滑点。
- `corporate_actions` 记录本次回测实际遇到的分红、送转、换股和退市结算。
- `positions` 记录每日每只持仓的股数、市值和权重。
- `equity_curve.png` 上图固定画策略累计收益、市场累计收益和相对财富口径的超额收益三条线，
  下图画策略回撤。未传 `--benchmark-data` 时使用可观测A股全市场每日等权基准；该基准不是沪深300。
- `artifacts.json` 记录本次输出中每个文件的字节数、行数和 SHA-256，可用于检查文件是否被改动。

`backtests/` 同样被 Git 忽略，不会把大量实验产物提交到代码仓库。

默认双数据模式使用前复权收盘价产生信号，使用不复权 OHLCV 在下一交易日开盘撮合，并应用分红、
送转、换股和退市事件。`--data` 与 `--price-mode` 仅保留给旧的单文件实验；正式研究不建议使用。

兼容旧的单数据模式：

```bash
stock-backtester backtest-ma \
  --data data/processed/daily_unadjusted \
  --price-mode unadjusted \
  --research-root data \
  --delisting-policy strict
```

`strict` 是默认值：持有 `unresolved` 退市股时会报错，要求先补证据。`zero` 和 `recovery` 是显式
压力测试假设，不代表真实结算。前复权输入必须使用 `--price-mode adjusted`，否则会重复计算分红送转。

## Alpha101 Alpha#1 横截面回测

Alpha#1 按论文公式使用当日及历史数据计算分数。论文没有指定本项目的仓位构建方式，
因此这里明确映射为：每日选分数位于最高 10% 阈值以上的所有股票（并列整体纳入）、等权只做多、
下一交易日开盘执行。信号用前复权价，成交用不复权价并处理公司行为、交易费用和滑点。

```bash
stock-backtester backtest-alpha001 \
  --start-date 2020-01-01 \
  --end-date 2025-12-31 \
  --top-fraction 0.10 \
  --minimum-universe 100 \
  --initial-cash 100000000 \
  --slippage-bps 5 \
  --delisting-policy zero
```

`zero` 仅用于当前退市结算仍有未解决事件时的悲观压力测试。结果目录除通用账户文件外，还保存
`factor_daily.csv/parquet` 和 `factor_values.parquet`，分别记录每日 IC/分组收益与实际入选的因子值。

## 测试和代码检查

```bash
python -m pytest
python -m ruff check .
```

单元测试使用内存数据和 fake provider，不依赖 AKShare 网络服务。真实全量下载是单独的运行任务。

## Git 安全约定

以下内容不会提交：真实 `config.yaml`、`.env`、虚拟环境、`data/`、`backtests/`、日志、测试缓存和
编辑器配置。示例配置中不得放密码或 Token。

## 下一步优先级

1. 用公告或合规事件库逐一确认 244 只退市股的最终结算类型，不凭价格猜测。
2. 补齐沪市/北交所历史 ST、暂停上市和无价格限制日，并交叉核验深市简称历史。
3. 补齐中证指数历史调入调出、点时行业分类和公告修订版本。
4. 接入配股认购、红利税、零碎股和更完整的换股/吸收合并事件。
5. 用成交额参与率、波动率和买卖价差替代固定 5 bp 滑点，增加容量约束。
6. 完成事实覆盖率门禁后，再跑全市场双均线与横截面因子研究。
