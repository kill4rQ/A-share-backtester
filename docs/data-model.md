# 数据仓库与事实口径

## 为什么有两个 manifest

`data/metadata/manifest.json` 是前复权日线仓库的一次可复现快照，不是行情本身，也不是逐笔日志。
它记录：

- 本次请求的起止日、周期和复权口径；
- AKShare 及其实际上游接口版本；
- 当时看到的上市/退市股票池文件、来源、数量与 SHA-256；
- A 股交易日历的日期范围、行数与 SHA-256；
- 每个年度 Parquet 的相对路径、行数、起止日与 SHA-256；
- coverage 和 validation 所在位置、成功/复用/失败数量；
- 由股票池、交易日历和年度文件共同计算的 `dataset_version`。

回测报告保存这个版本号后，可以确认两次实验是否真的用了同一批行情。文件哈希变化时，版本也会
变化。`data/metadata/manifests/daily_adjust=none.json` 对不复权仓库承担同样职责。

`data/metadata/research_manifest.json` 则描述复权因子、公司行为、证券状态和指数快照，使用独立的
`research_version`。它还必须记录数据源没有覆盖的部分，不能把“文件存在”误写成“事实完整”。

## 目录

```text
data/
├── raw/
│   ├── daily_unadjusted/provider=akshare/<symbol>.csv
│   ├── provider=akshare/adjust=qfq/<symbol>.csv   # 兼容旧的前复权仓库
│   └── reference/
│       ├── distributions/report=<date>.parquet
│       ├── rights/stock_pg_em.parquet
│       ├── baostock_status/<symbol>_<range>.parquet
│       └── baostock_index/index=<code>/query=<date>.parquet
├── processed/
│   ├── daily_unadjusted/year=<year>/data.parquet
│   └── daily/adjust=qfq/year=<year>/data.parquet
├── factors/adjustment/year=<year>/data.parquet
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
├── index_membership/index=<code>/snapshot=<date>/data.parquet
└── metadata/
    ├── manifest.json
    ├── manifests/daily_adjust=none.json
    ├── research_manifest.json
    ├── security_status_manifest.json
    ├── index_history_manifest.json
    ├── research_audit.json
    ├── trading_calendar.parquet
    ├── coverage/adjust=<mode>/<symbol>.json
    ├── universe/<batch>.csv
    └── validation/<batch>.json
```

`raw/daily_unadjusted` 保存真实成交口径，适合撮合并叠加公司行为。`factors/adjustment` 中的
`qfq_factor = qfq_close / unadjusted_close` 是逐日派生事实；研究信号可以使用复权序列，但订单价格、
现金分红和持股数量变化应回到不复权口径处理。

## 公司行为字段和终止事件

退市表不会仅凭最后一根 K 线猜测最终权益。`settlement_type` 支持：

- `cash` / `cash_acquisition` / `privatization`：按 `cash_per_share` 转成现金；
- `stock` / `share_exchange` / `absorption_merger`：按 `replacement_symbol` 和
  `replacement_ratio` 换股；
- `bankruptcy` / `writeoff` / `zero`：有证据时核销为零；
- `transfer_board`：停止主板交易，但按有证据的残余价值保留不可交易持仓；
- `unresolved`：交易所或事件类型本身尚无法归类，默认拒绝猜测；当前仓库已无此类历史事件。

强制退市的 `transfer_board` 只解决“股份去了哪里”，没有假装知道退市板块未来价格。若回测持仓
一直无法在退市整理期卖出，正式 `strict` 估值仍需要退市板块行情；压力测试才使用 `zero` 或
研究者指定的 `recovery`。

退市整理期仍属于真实交易期，行情与成交量照常入库。`security_status/history.parquet` 用
`effective_from`、`effective_to` 表达 ST、退市整理期、是否可交易、是否允许新买，以及
`price_limit_up_ratio` / `price_limit_down_ratio` 两个方向的当日涨跌停比例。旧的
`price_limit_ratio` 作为兼容字段保留。

## 点时数据约束

指数目录中的 `snapshot=<date>` 表示该份名单从哪天起可知。`index_members_as_of()` 只会返回查询日
之前的最近快照；没有历史快照时会报错，不会把未来成员倒填。证券状态同样用有效期连接，不使用
当前 ST 标记覆盖过去。

`sync-index-history` 使用历史日期查询沪深300和中证500，并在每月首个交易日保存一份只从当天起
可用的快照。该方案不会向过去泄漏未来名单，但可能到下月才反映月内临时调整；因此
`history_complete=false`。中证1000的免费历史成分源仍未接入，不能把当前1000只成分倒填十年。

`research_audit.json` 是 `audit-research` 的只读检查结果：缺少核心事实、字段或非法有效期属于
`blocking_issues`；尚未解决的退市、点时覆盖缺口和“有成交但无法匹配”的复权记录属于
`warnings`。只有前复权源存在的零成交停牌占位行会单独计数，不冒充可成交的不复权 K 线，也不
作为数据缺失告警。审计报告不会替代原始 manifest，也不会自动篡改有问题的数据。

## 本地数据为什么不提交 Git

行情、缓存和回测结果体积大且可重新生成，会频繁变化，也可能受上游数据许可约束，因此由仓库根
目录 `.gitignore` 的 `/data/`、`/backtests/` 规则忽略。`.venv/`、`__pycache__/`、`*.egg-info/`、
`.pytest_cache/` 和 `.ruff_cache/` 是解释器、安装器或工具生成的本机产物，也不应成为源码版本的一
部分。缓存目录里自己出现的空 `.gitignore` 只管理缓存目录内部；真正忽略整个目录的是仓库根的
`.gitignore`。
