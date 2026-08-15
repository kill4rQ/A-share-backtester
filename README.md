# A股量化回测平台

[![CI](https://github.com/kill4rQ/A-share-backtester/actions/workflows/ci.yml/badge.svg)](https://github.com/kill4rQ/A-share-backtester/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

一个基于 Python、AKShare、pandas 和 PyArrow 构建的 A 股日频量化研究项目。项目把行情采集、
数据清洗、版本管理、策略信号、账户撮合和结果报告拆成独立模块，目标是让一次回测能够回答三个
问题：使用了哪一版数据、按照什么交易规则执行、结果能否被复查。

本项目当前专注于本地日线研究和多股票只做多回测，不连接券商账户，也不提供实盘交易。

> 本项目仅用于学习和研究，不构成投资建议。AKShare 聚合公开数据源，上游接口和数据口径可能
> 变化；正式研究前应抽样核对，并使用另一独立数据源交叉验证。

## 版本记录

本节采用 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/) 的写法，并按语义化版本整理
重要变化。尚未形成新版本的日常修复统一记录在“未发布”，因此不需要每改一个文件就修改版本号。

### 未发布

#### 新增

- GitHub Actions：在 Python 3.10、3.12、3.13 上运行 Ruff、105 项测试、分支覆盖率、安全扫描、
  依赖漏洞审计和源码/轮子构建。
- Dependabot、[`SECURITY.md`](SECURITY.md) 和 [`CONTRIBUTING.md`](CONTRIBUTING.md)，补齐依赖更新、
  私密漏洞报告和贡献检查入口。
- 可重复的 Backtrader 双均线交叉验证脚本，以及
  [`跨引擎验证报告`](docs/engine-comparison.md) 和 [`质量与安全审核`](docs/quality-audit.md)。
- 每份回测 `config.json` 记录 Python、操作系统类型和核心依赖版本，便于复现实验环境。

#### 修复

- 拒绝无穷目标权重、负数或无穷成交量/成交额、错误 OHLC 关系、倒置或重叠状态区间，以及字符串
  伪装的布尔状态。
- 公司行为在入账前校验六位代码、重复事件、有限数值和分红/送转/配股/终止结算必填字段，避免
  无持仓时把损坏事件静默放过。
- 拒绝多个非交易日信号映射到同一成交日后发生静默覆盖；单日回测波动率改为有限值 0。
- 混合价格回测缺少点时证券状态时改为失败关闭；基准必须完整覆盖回测首尾，避免把过期净值静默
  向后填充。
- 报告会遮盖 token、密码等敏感参数，并把本地绝对路径改成项目相对路径或 `~/` 路径。

### 0.3.0 — 2026-08-13

- 建立“前复权信号＋不复权成交＋公司行为”的混合价格回测路径。
- 加入历史印花税/过户费、红利税、涨跌停、停牌、成交量参与率、市场冲击和延期成交。
- 加入 ST/可交易状态、点时指数成分、配股、分红送转、现金收购、换股及退市分类审计。
- 每次回测生成独立目录、三线收益图、可读日报、参数/代码/数据版本和文件 SHA-256。

### 0.2.0 — 2026-08-10

- 建立首次全量、每日增量、失败继续、按年 Parquet 分区的全市场日线仓库。
- 实现多股票只做多账户、目标权重撮合、双均线示例和 Alpha101 Alpha#1 横截面研究示例。

### 0.1.0 — 2026-08-09

- 完成 YAML 配置、AKShare 下载、字段清洗、质量校验，以及 raw/processed/metadata 最小数据链路。

## 项目基于什么

- **Python 3.10+**：项目语言和命令行入口。
- **AKShare**：股票列表、交易日、日线及部分公司行为等公开数据接口。
- **BaoStock**：沪深股票的历史 ST/停牌标记，以及沪深300/中证500历史成分查询。
- **pandas / NumPy**：表格清洗、时间序列和横截面计算。
- **PyArrow / Parquet**：按年度保存全市场行情，减少反复读取几千个小文件的开销。
- **matplotlib**：生成策略、基准、超额收益和回撤图。
- **pytest / Ruff**：自动测试与静态代码检查。

核心设计不是把某个策略写死在引擎中，而是让策略只负责产生目标权重：

```text
策略输入：历史上当时可知的数据
策略输出：date + symbol + target_weight
                    │
                    ▼
组合与撮合引擎：交易日、现金、持仓、费用、涨跌停、公司行为
                    │
                    ▼
审计报告：配置、数据版本、订单、成交、持仓、净值和文件哈希
```

## 快速开始

### 1. 安装

推荐在独立虚拟环境中安装。以下命令适用于 macOS 和 Linux：

```bash
git clone git@github.com:kill4rQ/A-share-backtester.git
cd A-share-backtester

python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

Windows PowerShell 激活命令为：

```powershell
.venv\Scripts\Activate.ps1
```

安装后可以查看全部命令：

```bash
stock-backtester --help
```

也可以始终使用等价写法：

```bash
python -m stock_backtester --help
```

### 2. 准备回测数据

正式回测使用两套价格：前复权行情负责计算信号，不复权行情负责模拟真实成交。首次准备十年日线：

```bash
# 前复权：用于均线、动量、收益率和因子计算
stock-backtester sync-daily \
  --output-dir data \
  --years 10 \
  --adjust qfq

# 不复权：用于真实价格撮合、股数、费用和公司行为
stock-backtester sync-daily \
  --output-dir data \
  --years 10 \
  --adjust none

# 构建复权因子、公司行为、证券状态和指数成分快照
stock-backtester sync-research \
  --output-dir data \
  --years 10

# 补齐沪深股票逐日历史 ST/停牌状态（可中断后重跑，原始响应会复用）
stock-backtester sync-security-status \
  --output-dir data \
  --years 10 \
  --workers 4

# 保存沪深300/中证500月度点时历史成分，避免使用今天的成分回测过去
stock-backtester sync-index-history \
  --output-dir data \
  --years 10

# 汇总检查缺文件、无效字段、未解决退市和点时覆盖；不下载行情
stock-backtester audit-research --output-dir data
```

同步任务会逐只股票记录覆盖范围。再次运行相同命令时，会复用已有数据并更新需要补充的区间；
单只股票失败会重试和记录，不会阻断后续股票。全市场十年数据可能占用数 GB，本地 `data/` 已被
Git 忽略，应独立备份。

如果只想先验证流程，可以限制股票和日期：

```bash
stock-backtester sync-daily \
  --output-dir data \
  --start-date 2020-01-01 \
  --end-date 2025-12-31 \
  --adjust qfq \
  --symbols 000001 600519
```

### 3. 运行一次回测

仓库内的双均线是最小的端到端示例，用来演示“信号 → 目标权重 → 撮合 → 报告”，并不限制引擎
只能运行均线策略：

```bash
stock-backtester backtest-ma \
  --start-date 2020-01-01 \
  --end-date 2025-12-31 \
  --short-window 20 \
  --long-window 60 \
  --initial-cash 1000000 \
  --slippage-bps 5 \
  --delisting-policy zero
```

默认读取：

```text
信号行情：data/processed/daily/adjust=qfq/
成交行情：data/processed/daily_unadjusted/
公司行为：data/corporate_actions/
证券状态：data/security_status/history.parquet
交易日历：data/metadata/trading_calendar.parquet
结果目录：backtests/
```

`zero` 表示遇到尚未查明最终结算方式的退市持仓时，采用归零的悲观压力测试假设。正式研究建议
使用默认的 `strict`；它会在事实不足时停止回测，避免悄悄编造结算结果。

回测结束后，终端会打印本次独立结果目录，例如：

```text
backtests/double-moving-average/20260811T192037Z_19dbe8b3/
```

## 如何接入自己的策略

准备公开的示例策略放在 `src/stock_backtester/strategies/`。个人研究或不希望上传 GitHub 的策略放在
仓库根目录的 `private_strategies/`；该目录已整体加入 `.gitignore`，只保留在本机。Git 不会备份这些
私有文件，因此应另行保存私有备份，也不要使用 `git add -f` 强制提交。

无论放在哪个目录，策略都不直接修改现金或持仓，只根据历史数据返回目标权重表：

| 字段 | 含义 |
|---|---|
| `date` | 信号产生日；引擎最早在下一交易日开盘执行 |
| `symbol` | 六位证券代码 |
| `target_weight` | 目标账户权重；当前引擎只做多，单日合计不能超过 1 |

最小接口形态：

```python
import pandas as pd


def my_strategy_target_weights(adjusted_data: pd.DataFrame) -> pd.DataFrame:
    # 只能使用当前 date 及之前已经知道的数据计算信号
    # 返回完整的目标组合；新目标中没有出现的旧持仓会被降到 0
    ...
    return targets[["date", "symbol", "target_weight"]]
```

可以参考 `strategies/moving_average.py` 中的目标权重实现；本地私有目录中也提供了不上传的
`strategy_template.py`。通用执行接口是：

```python
result = run_portfolio_backtest(
    market_data=unadjusted_market,
    target_weights=targets,
    corporate_actions=actions,
    security_status=status,
    cost_model=cost_model,
)

run_dir = save_portfolio_backtest(
    result,
    strategy_name="my-strategy",
    strategy_parameters=parameters,
    cost_model=cost_model,
    benchmark=benchmark,
)
```

如果希望像 `backtest-ma` 一样从终端调用公开策略，需要在 `cli.py` 注册参数和调用入口。这一步只负责
把终端参数连接到策略函数，不需要修改 `portfolio.py`、`market_rules.py` 或 `reporting.py`。私有策略则
应使用 `private_strategies/` 中的本地运行脚本，避免在受 Git 跟踪的 `cli.py` 中暴露策略名称或导入路径。
当前版本尚未实现自动发现任意策略文件的插件机制。

## 数据处理流程

数据只在同步和建仓阶段清洗，不会在每次回测时重新下载或重新清洗：

```text
AKShare / 备用公开接口
        │
        ▼
供应商原始 CSV                         raw/
        │
        ├── 中文字段映射、代码补零、类型转换、日期排序
        ├── 空值、重复日期、OHLC、价格和成交量校验
        ▼
年度 Parquet                           processed/
        │
        ├── 前复权序列 ──────────────► 策略信号
        ├── 不复权序列 ──────────────► 订单撮合与收盘估值
        └── 两者配对 ────────────────► 复权因子
                                            │
公司行为、证券状态、交易日历 ───────────────┘
        │
        ▼
回测账户与独立结果目录
```

### 为什么同时保存前复权和不复权

| 使用场景 | 价格口径 | 原因 |
|---|---|---|
| 均线、动量、收益率、横截面因子 | 前复权 | 减少分红送转造成的机械价格跳变 |
| 开盘成交、可买股数、整手约束 | 不复权 | 保留当时市场真正可成交的价格 |
| 佣金、印花税、过户费、滑点 | 不复权 | 费用必须基于真实成交金额 |
| 涨跌停判断 | 不复权 | 涨跌停价相对于真实前收盘价计算 |
| 分红、送转、换股和退市结算 | 不复权＋公司行为 | 显式改变现金或持股数量，避免重复计入收益 |

### 日线核心字段

年度行情 Parquet 保持统一字段：

| 字段 | 含义 |
|---|---|
| `date` | 交易日期 |
| `symbol` | 六位证券代码 |
| `open` / `high` / `low` / `close` | 开、高、低、收盘价 |
| `volume` | 成交量 |
| `amount` | 成交额 |

股票名称、上市/退市日期、ST 状态和指数成分不直接复制到每一根 K 线，而是按快照或有效期单独保存，
防止把今天看到的状态错误地倒填到历史。

## 本地数据仓库结构

```text
data/
├── raw/
│   ├── provider=akshare/adjust=qfq/<symbol>.csv
│   ├── daily_unadjusted/provider=akshare/<symbol>.csv
│   └── reference/
│       ├── distributions/report=<date>.parquet
│       ├── rights/stock_pg_em.parquet
│       ├── baostock_status/<symbol>_<range>.parquet
│       └── baostock_index/index=<code>/query=<date>.parquet
├── processed/
│   ├── daily/adjust=qfq/year=<year>/data.parquet
│   └── daily_unadjusted/year=<year>/data.parquet
├── factors/
│   └── adjustment/year=<year>/data.parquet
├── corporate_actions/
│   ├── dividends.parquet
│   ├── splits.parquet
│   ├── rights.parquet
│   ├── mergers.parquet
│   └── delistings.parquet
├── security_status/
│   ├── history.parquet
│   ├── baostock_flags.parquet
│   └── szse_name_changes.parquet
├── index_membership/
│   └── index=<code>/snapshot=<date>/data.parquet
└── metadata/
    ├── manifest.json
    ├── manifests/daily_adjust=none.json
    ├── research_manifest.json
    ├── security_status_manifest.json
    ├── index_history_manifest.json
    ├── trading_calendar.parquet
    ├── coverage/adjust=<mode>/<symbol>.json
    ├── universe/<batch>.csv
    └── validation/<batch>.json
```

- `raw/` 保存供应商返回的原始事实，便于排查和重新构建。
- `processed/` 是回测直接读取的标准化年度分区。
- `factors/adjustment/` 保存 `qfq_close / unadjusted_close` 派生的逐日复权因子。
- `corporate_actions/` 保存会改变现金、股数或证券代码的事件。
- `security_status/` 用生效区间描述 ST、退市整理、可交易性和涨跌停比例。
- `index_membership/` 按观测日期保存成分快照；没有当时快照时拒绝使用未来名单。
- `metadata/` 保存股票池、交易日历、单股覆盖范围、校验报告和数据版本。

`manifest.json` 不是行情文件。它记录请求范围、供应商、股票池、年度文件行数、SHA-256 和
`dataset_version`，用于确认两次回测是否使用了同一份数据。研究事实使用独立的
`research_version`。完整字段见 [`docs/data-model.md`](docs/data-model.md)。

## 项目文件结构

```text
A-share-backtester/
├── .github/
│   ├── workflows/ci.yml            # 多版本测试、安全审计和构建
│   └── dependabot.yml              # Python依赖与Actions每周更新
├── src/stock_backtester/
│   ├── __init__.py                 # Python 包信息和版本
│   ├── __main__.py                 # python -m stock_backtester 入口
│   ├── cli.py                      # 终端命令、参数解析和工作流连接
│   ├── config.py                   # YAML 配置读取与校验
│   ├── backtest.py                 # Parquet 区间读取及早期单股接口
│   ├── portfolio.py                # 多股票账户、目标权重和逐日撮合
│   ├── market_rules.py             # A股费用和滑点模型
│   ├── reporting.py                # 结果保存、收益图和文件哈希
│   ├── exceptions.py               # 项目统一业务异常
│   ├── strategies/
│   │   ├── moving_average.py       # 示例：双均线目标权重
│   │   ├── alpha101.py             # 示例：横截面因子计算
│   │   └── benchmarks.py           # 默认全市场等权基准
│   └── data/
│       ├── provider.py             # AKShare及备用行情接口适配
│       ├── universe.py             # 当前及历史退市A股股票池
│       ├── calendar.py             # 市场交易日历
│       ├── cleaning.py             # 字段、类型和排序标准化
│       ├── validation.py           # 行情质量检查和结构化报告
│       ├── warehouse.py            # 全量/增量同步和年度Parquet
│       ├── research.py             # 复权因子、公司行为、状态和指数快照
│       ├── delisting_overrides.py  # 有公告证据的逐公司退市结算覆盖
│       ├── pipeline.py             # YAML驱动的小批量下载入口
│       └── migrations.py           # 有证据约束的历史数据修复
├── tests/                          # 数据、费用、撮合、策略和报告测试
├── docs/
│   ├── data-model.md               # 数据事实、版本和点时约束
│   ├── backtest-assumptions.md     # 成交规则、依据和已知限制
│   ├── model-evolution.md          # 模型升级、证据和剩余风险日志
│   ├── engine-comparison.md        # 与Backtrader的受控交叉验证
│   └── quality-audit.md            # 工程、安全与模型审核结论
├── scripts/
│   └── compare_backtrader_ma.py    # 可重复运行的独立引擎对照脚本
├── config.example.yaml             # 小批量下载示例配置
├── pyproject.toml                  # 依赖、命令入口、pytest和Ruff配置
├── .gitignore                      # 本地数据、环境、缓存和结果忽略规则
├── CONTRIBUTING.md                 # 开发、测试和PR规范
├── SECURITY.md                     # 私密漏洞报告与支持边界
├── LICENSE                         # MIT许可证
└── README.md
```

## 回测引擎如何处理数据

### 1. 信号与未来数据

策略在交易日收盘后使用当时及之前可知的数据生成目标权重。引擎用交易日历寻找下一个市场交易日，
最早在下一交易日开盘执行，避免用当天收盘后才知道的信号在当天成交。

### 2. 目标组合与账户

- 当前账户只做多，不接受负权重，目标权重合计不能超过 100%。
- 每次新目标被视为完整组合；旧持仓中未出现在新目标里的股票目标为零。
- 按开盘时账户权益计算目标股数，买入数量按 100 股整手向下取整。
- 调仓先卖后买，卖出资金可用于同日后续买入。
- 日频信号下一交易日执行，因此不会在同一天卖出当天买入的股票。

### 3. 交易可执行性

每笔订单按当日证券状态和不复权行情检查：

- 停牌、成交量为零或成交额为零：不成交。
- 缺少当日行情：不成交，持仓继续用最后已知收盘价估值。
- 一字涨停：拒绝买入；一字跌停：拒绝卖出。
- ST、退市整理期和不同板块使用当时有效的涨跌停比例；旧主板新股首日分别使用上涨 44% 和
  下跌 36% 的方向性限制。
- 临时拒绝的订单会在后续市场交易日重试，直到成交或被新目标替换。
- 容量模型只使用成交日前已经出现的平均成交量限制容量；超出部分只成交允许数量，余单顺延，
  不会假设大资金一次性吃掉全部流动性。

日线没有委托队列信息，因此非一字板默认可以按开盘价加滑点成交；这对大额资金可能偏乐观。

### 4. 费用与滑点

默认费用模型为：

| 项目 | 默认处理 |
|---|---|
| 佣金 | 买卖双边万分之三，每笔最低 5 元，可配置 |
| 印花税 | 仅卖出收取；按历史日期区分 0.1% 与 0.05% |
| 过户费 | 买卖双边收取，按历史日期和市场区分费率 |
| 基础滑点 | 单边 5 bp；买入价上调、卖出价下调，可配置 |
| 容量约束 | 默认最多成交此前 20 日平均成交量的 2.5% |
| 市场冲击 | 默认 `5bp + 0.5 × 滞后日波动率 × √参与率`；也保留二次冲击和固定滑点对照 |
| 红利税 | 默认个人账户口径：分红先全额入账，卖出时按持有期递延扣缴 |

具体费率依据和日期见 [`docs/backtest-assumptions.md`](docs/backtest-assumptions.md)。

### 5. 公司行为与退市

公司行为在事件日开盘撮合前处理：现金分红进入账户现金，送转增加持股；配股可选择忽略或用可用
现金认购，认购股份到上市日才进入持仓；现金收购按证据价格结算，吸收合并按比例换成新股票。
主动退市现金选择权只对已有公告证据且符合条件的普通无限售账户建模，并在事件来源中记录“全部
行权”的研究假设，不把它伪装成强制收购。
送转和换股产生的小数股采用保守向下取整，并在审计表中记录舍弃数量。退市整理期仍使用真实行情
和流动性；最后交易日后不制造虚假成交。

强制退市按交易所规则标记为 `transfer_board`，表示主板交易停止、股份进入全国股转系统退市板块；
它不是现金结算，也不是价值自动归零。仓库覆盖期内的主动现金选择权和吸收合并分别按公告参数
覆盖。只有交易所类型未知或无法归类的新事件才保留为 `unresolved`：

- `strict`：默认中止，要求补充事实。
- `zero`：显式假设持仓归零，用于悲观压力测试。
- `recovery`：按指定回收率结算，用于敏感性分析。

### 6. 每日估值与基准

每日收盘后计算现金、持仓市值、账户权益、当日收益、累计收益、换手率和回撤。未传入独立指数行情
时，默认基准是“当时行情仓库中可观测 A 股的每日等权组合”，不是沪深300，也不是一只可直接交易
且计入交易成本的指数产品。它适合做研究参照，但会受股票覆盖和退市样本消失影响；正式归因建议通过
`--benchmark-data` 指定经点时校验的指数净值 Parquet。

超额累计收益采用相对财富口径：

```text
超额累计收益 = 策略归一化净值 ÷ 基准归一化净值 - 1
```

## 回测结果与解读

每次运行保存在独立目录，不覆盖历史实验：

```text
backtests/<strategy>/<UTC时间>_<参数哈希>/
├── config.json
├── summary.json
├── daily.csv
├── daily.parquet
├── daily_readable.txt
├── orders.csv
├── trades.csv
├── positions.parquet
├── corporate_actions.csv
├── equity_curve.png
└── artifacts.json
```

### 先看哪几个文件

1. **`config.json`**：策略参数、费用模型、信号/成交数据版本、研究事实版本、Git commit、工作区
   是否干净，以及 Python/核心依赖版本。它回答“这次实验究竟用了什么”。敏感参数会自动遮盖。
2. **`summary.json`**：总收益、年化收益、波动率、夏普、最大回撤、费用、基准与超额收益。
3. **`equity_curve.png`**：上图显示策略累计收益、基准累计收益和超额累计收益，下图显示策略回撤。
4. **`daily_readable.txt`**：金额与百分比已经格式化并按列对齐，适合直接阅读。
5. **`orders.csv` / `trades.csv`**：分别回答“想交易什么”和“最终成交了什么”。

### 汇总指标

| 指标 | 解读 |
|---|---|
| `total_return` | 期末权益相对初始资金的总收益 |
| `annualized_return` | 按实际回测天数复合年化后的收益 |
| `annualized_volatility` | 日收益标准差乘以 `√252` |
| `sharpe_ratio` | 当前按无风险利率为 0 计算的年化夏普 |
| `max_drawdown` | 净值相对历史最高点的最大跌幅 |
| `benchmark_total_return` | 同期市场基准总收益 |
| `excess_total_return` | 策略净值相对基准净值的最终超额收益 |
| `total_explicit_fees` | 佣金、印花税和过户费合计 |
| `total_dividend_tax` | 按持有期在卖出或终止结算时扣缴的红利税 |
| `total_slippage_cost` | 滑点导致的估算成本 |
| `capacity_constrained_order_count` | 因平均成交量参与率上限而只部分成交的订单次数 |
| `trade_count` | 实际成交笔数 |
| `rejected_order_count` | 因停牌、一字板、缺行情等未成交的订单次数 |

不能只看总收益。至少同时检查最大回撤、换手率、费用、被拒订单、基准收益和超额收益。高收益如果
伴随极高换手和费用，可能只是不可执行的信号映射；大量 `missing_bar` 或退市假设也可能改变结论。

### 逐日账户字段

`daily.csv/parquet` 保留精确数值，主要字段包括：

| 字段 | 含义 |
|---|---|
| `cash` | 当日撮合和公司行为处理后的现金 |
| `market_value` | 按当日收盘价计算的持仓市值 |
| `equity` | 现金加持仓市值 |
| `daily_return` | 相对上一交易日的账户收益 |
| `cumulative_return` | 相对初始资金的累计收益 |
| `turnover` | 当日成交总额除以上一日权益 |
| `explicit_fees` | 当日佣金、印花税和过户费 |
| `dividend_tax` | 当日递延扣缴的个人红利税 |
| `slippage_cost` | 当日滑点成本 |
| `drawdown` | 相对历史最高权益的回撤 |
| `benchmark_cumulative_return` | 基准累计收益 |
| `excess_cumulative_return` | 相对财富口径的累计超额收益 |

### 订单拒绝原因

`orders.csv` 中常见的 `reason`：

| 原因 | 含义 |
|---|---|
| `missing_bar` | 该股票当日没有行情 |
| `suspended_or_no_liquidity` | 停牌或成交量/成交额为零 |
| `one_price_limit_board` | 对应方向的一字涨跌停 |
| `security_not_tradable` | 点时证券状态不允许交易 |
| `security_not_eligible_for_buy` | 允许持有或卖出，但不允许新买 |
| `insufficient_cash_or_below_lot` | 现金不足或数量不足一手 |
| `missing_liquidity_history` | 尚无成交日前历史成交量，容量模型等待下一日 |
| `participation_cap_below_lot` | 容量上限不足一手，订单继续顺延 |
| `participation_cap` | 订单按容量上限部分成交，剩余数量继续顺延 |
| `terminal_security` | 已进入最终公司行为结算，不再接受普通订单 |

`artifacts.json` 记录每个结果文件的字节数、行数和 SHA-256。可以用它检查文件后来是否被改动；
它与 `config.json` 中的数据版本和代码版本一起构成最小审计链。

## 测试

```bash
python -m ruff check .
python -m pytest --cov=stock_backtester --cov-branch
python -m bandit -q -ll -r src
python -m pip_audit
python -m build
```

当前审核基线为 105 项测试、72.33% 分支覆盖率；CI 门槛为 70%。测试覆盖数据清洗、校验、供应商
回退、年度仓库、历史费用、涨跌停、公司行为、多股票账户、基准和报告输出。单元测试使用内存数据
和 fake provider，不依赖外部行情网络。完整结论和未解决风险见
[`docs/quality-audit.md`](docs/quality-audit.md)。

测试通过表示代码符合已经写下来的规则，不代表数据事实完整，也不代表策略具有未来收益。

`stock-backtester audit-research` 会把当前数据事实的阻断问题、警告和覆盖计数写到
`data/metadata/research_audit.json`；同步后或正式回测前应运行一次。

## 与 Backtrader 的交叉验证

仓库提供 [`scripts/compare_backtrader_ma.py`](scripts/compare_backtrader_ma.py)，用平安银行
（`000001`）、2020—2025 年、20/60 日双均线验证信号时间和账户记账。单股票仅用于隔离撮合逻辑，
不是为了证明该策略适合全市场选股。

| 场景 | 本项目期末权益 | Backtrader 期末权益 | 差额 |
|---|---:|---:|---:|
| 相同前复权行情、次日开盘、100股整手、零费用 | 948,821.00 | 948,821.00 | < 0.000001 |
| 本项目完整 A 股模型 vs 通用佣金/5bp 基线 | 898,063.17 | 926,167.98 | -28,104.81 |

第一组 30 笔成交完全一致，说明受控假设下的信号时序、整手数量和现金记账没有发现引擎级偏差。
第二组差异不是“哪个引擎算错了”：本项目额外计入历史印花税/过户费、15,411.73 元递延红利税，
并使用不复权成交和显式公司行为；通用 Backtrader 基线只计佣金与固定滑点。详细参数、限制和复现
命令见 [`跨引擎验证报告`](docs/engine-comparison.md)。

## 已知限制

- 当前是日频、只做多、目标权重驱动的研究引擎，不支持做空、融资融券、期货或实盘交易。
- 非一字板默认使用滞后波动率平方根冲击、平均成交量参与率上限和延期成交，但日线仍没有盘口队列、
  买卖价差及逐笔成交；模型参数需要用真实成交记录校准后才能称为机构级执行估计。
- 沪深历史 ST/停牌可由 BaoStock 补齐；北交所历史状态和更早暂停上市事件仍不完整。
- 已审计的 12 个换股事件和 8 个主动退市现金选择权事件使用逐公司公告覆盖；其余强制退市按
  交易所规则标记为 `transfer_board`。退市板块后续行情尚未完整接入，因此持有到摘牌的仓位在
  `strict` 下仍要求可审计残余价格；`zero`/`recovery` 只是显式估值情景。
- 配股现金认购、个人红利税和小数股保守处理已经实现；配股选择权价值、机构税制及公告修订版本
  仍未建模。
- 沪深300/中证500提供月度点时历史快照，但月内临时调整可能滞后；中证1000仍只有当前快照。
- 默认等权基准不是官方指数，也未模拟基准自身交易成本；用于正式业绩归因时必须传入独立、完整且
  点时正确的指数序列。
- 单股票 Backtrader 对照验证了基础时序和记账，尚不能替代多资产、公司行为、退市及容量约束的
  第二实现交叉验证。
- `research.py`、`portfolio.py` 和 `cli.py` 仍偏大；后续应按数据域和事件处理器拆分，并优先提高
  `calendar.py`、`universe.py`、`research.py` 与 CLI 网络失败路径的测试覆盖。

这些限制会直接影响可交易性和收益，不应只作为文档备注。正式研究前请阅读
[`docs/backtest-assumptions.md`](docs/backtest-assumptions.md) 和
[`docs/data-model.md`](docs/data-model.md)。

## 安全与贡献

发现可利用漏洞时请按 [`SECURITY.md`](SECURITY.md) 私密报告，不要把凭据或未公开数据贴入公开
Issue。准备提交改动前请阅读 [`CONTRIBUTING.md`](CONTRIBUTING.md)。GitHub 仓库还应在 Settings 中
开启 secret scanning、push protection、私密漏洞报告和分支保护；这些服务端设置不能仅靠代码文件
替代。

## 许可证

本项目采用 [MIT License](LICENSE)。
