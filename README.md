# stock-backtester

一个从零学习 A 股回测工程的 Python 项目。第一阶段只解决一件事：把可追溯、经过校验的
A 股日线数据稳定地落盘，为后续实现最小回测核心打基础。

> 本项目用于学习和研究，不构成投资建议。AKShare 聚合公开数据源，接口和上游数据都可能
> 变化；正式研究前应抽样核对，并在后续阶段使用成熟框架交叉验证。

## 第一阶段范围

- 通过 AKShare `stock_zh_a_hist` 下载可配置股票的日线数据
- 保存供应商原始 CSV 和规范化 Parquet
- 用 JSON 记录股票代码、日期范围、复权方式、UTC 下载时间、AKShare 版本和数据哈希版本
- 校验重复日期、缺失值、非正价格、成交量异常和 OHLC 关系
- 用不访问网络的单元测试覆盖核心行为

暂不包含回测引擎、策略、Django、CTP 或实盘交易。

## 为什么这样设计

项目采用 `src/` 布局，避免测试时意外导入仓库根目录中的同名代码；只有“安装后的包”才能
被导入，更接近用户真实使用方式。

数据分成三层：

1. `raw/` 保存 AKShare 原始中文字段 CSV，用于复现和排查上游变化。
2. `processed/` 保存统一英文列、稳定类型、按日期排序的 Parquet，供后续回测读取。
3. `metadata/` 保存请求、版本、哈希和校验报告，使每份数据可以追溯。

下载器与清洗/校验逻辑分离。清洗和校验都是接收 DataFrame 的普通函数，因此测试无需网络；
如果未来增加其他数据源，也不必改动校验核心。

零成交量会产生警告但不会自动删行，因为它可能来自停牌，也可能是数据异常。负成交量、
非正价格等明确破坏行情含义的问题会阻止生成清洗文件。失败时仍保留原始 CSV 和元数据，
便于定位问题。

## 项目结构

```text
stock-backtester/
├── config.example.yaml
├── pyproject.toml
├── src/stock_backtester/
│   ├── cli.py
│   ├── config.py
│   └── data/
│       ├── cleaning.py
│       ├── pipeline.py
│       ├── provider.py
│       └── validation.py
└── tests/
```

## 环境准备

推荐 Python 3.11（项目最低支持 3.10）。不要把虚拟环境建到 Git 中；`.venv/` 已被忽略。

```bash
python3.11 -m venv .venv
source .venv/bin/activate       # Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

## 配置与下载

先复制示例。真实 `config.yaml` 已在 `.gitignore` 中，不会提交：

```bash
cp config.example.yaml config.yaml
```

股票代码必须写成带引号的六位字符串。复权方式可选：

- `none`：不复权，价格是真实历史成交价，但除权除息会造成跳变
- `qfq`：前复权，当前价格不变、历史价格调整，常用于观察连续收益
- `hfq`：后复权，最早价格不变、后续价格调整

同一次研究应保持复权口径一致。运行下载：

```bash
stock-backtester download --config config.yaml
# 或
python -m stock_backtester download --config config.yaml
```

相对 `output_dir` 以配置文件所在目录为基准。生成文件名同时包含股票、请求日期和复权方式：

```text
data/
├── raw/000001_20200101_20241231_qfq.csv
├── processed/000001_20200101_20241231_qfq.parquet
└── metadata/000001_20200101_20241231_qfq.json
```

`dataset_version` 是原始 CSV 的 SHA-256；只要供应商返回内容发生变化，它也会变化。
`data_schema_version` 则表示本项目清洗后字段契约的版本。

## 测试和代码检查

```bash
pytest
ruff check .
```

测试使用内存中的样例 DataFrame 和 fake provider，不依赖 AKShare 网络服务，因而更快、更稳定。

## 数据字段

清洗后的核心字段为：`date`、`symbol`、`open`、`high`、`low`、`close`、`volume`、
`amount`。如果上游提供，还会保留 `amplitude`、`pct_change`、`change` 和
`turnover_rate`。

## Git 安全约定

以下内容不会提交：真实 `config.yaml`、`.env`、虚拟环境、`data/`、日志、测试缓存和编辑器
配置。示例配置中不得放密码或 Token；AKShare 当前日线接口也不需要这些凭据。

## 后续阶段（尚未实现）

- 定义订单、持仓、现金和交易成本模型
- 实现避免未来函数的逐日撮合核心
- 增加基准、绩效指标和可复现实验
- 用成熟框架对同一数据和策略做交叉验证
