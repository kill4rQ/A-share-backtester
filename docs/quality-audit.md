# 质量、安全与模型审核

审核日期：2026-08-14。范围包括 Git 跟踪的 Python 源码、测试、打包元数据、文档、GitHub 自动化
和本地研究数据 manifest；`data/`、`backtests/`、`.venv/` 与私有策略不属于发布包。

## 自动检查基线

| 检查 | 结果 |
|---|---|
| pytest | 105 项通过 |
| 分支覆盖率 | 72.33%，CI 门槛 70% |
| Ruff | 通过 |
| Bandit | 无中高危发现；3 个低危项均为固定 `git` 参数列表的只读 subprocess，已人工复核 |
| pip-audit | 已安装第三方依赖未发现已知漏洞；本地项目本身不可向漏洞库查询 |
| `pip check` | 依赖关系一致 |
| sdist / wheel | 均可构建 |
| Git 跟踪文件检查 | 未跟踪 `data/`、回测、虚拟环境、私有策略、`.env` 或本地配置 |

CI 使用最小 `contents: read` 权限、关闭 checkout 凭据持久化，并把第三方 Action 固定到完整 commit
SHA。GitHub 也建议为工作流显式设置最小权限并固定第三方 Action；参见
[GitHub Actions 安全加固](https://docs.github.com/en/code-security/tutorials/secure-your-organization/protect-against-threats)。
Dependabot 每周检查 Python 依赖和 Actions；GitHub 的仓库安全建议还包括安全政策、依赖更新、
secret scanning 和 push protection，参见
[仓库最佳实践](https://docs.github.com/en/repositories/creating-and-managing-repositories/best-practices-for-repositories) 与
[仓库安全快速入门](https://docs.github.com/en/code-security/getting-started/quickstart-for-securing-your-repository)。

## 本轮发现并修复的问题

### 高影响模型边界

- 行情入口过去没有拒绝负数/无穷成交量与成交额，也没有完整检查 OHLC 关系。错误 bar 现在会在
  撮合前中止，而不是污染容量、估值或涨跌停判断。
- 证券状态曾允许字符串 `"false"` 被 Python 当成真值，且没有拒绝倒置和重叠有效期。账户撮合与
  Alpha 点时筛选现在使用相同的严格布尔和区间校验。
- 多个周末/休市日信号若落到同一下一交易日，过去会由字典最后写入者静默覆盖。现在明确拒绝歧义，
  要求策略先决定哪个目标有效。
- 公司行为过去只会在实际持仓触发事件时才发现部分坏字段。现在统一预检证券代码、重复事件、无穷
  数值，以及分红、送转、配股、现金结算和换股的必填参数。
- 混合价格 CLI 缺少证券状态文件时曾静默降级。现在失败关闭，避免在用户以为已建模 ST/停牌时
  实际跳过约束。

### 报告与可复现性

- 基准过去只要求起点有值，尾部缺失会一直前向填充旧净值。现在必须覆盖首尾日期。
- `config.json` 现在记录 Git 状态、数据/研究版本、Python 与核心依赖版本。
- API token、密码、secret、private key 等参数会被遮盖；本机路径改为项目相对路径或 `~/`，避免
  公开结果泄露用户名和目录结构。
- 单日回测的波动率和夏普不再产生 `NaN`。

### 工程与供应链

- 用显式异常替代生产代码中的 `assert`，避免 `python -O` 删除关键一致性检查。
- `pyproject.toml` 使用现代 SPDX `license = "MIT"` 和 `license-files` 声明。
- 新增多 Python 版本 CI、Dependabot、贡献指南和私密安全报告政策。
- 新增独立 Backtrader 受控对照；结果见 [`engine-comparison.md`](engine-comparison.md)。

## 仍然存在的风险

这些项目不是隐藏掉的“已完成”，而是决定研究结论可信范围的公开限制：

1. **点时事实仍不完整。** 当前研究审计有 2 类警告：224 个强制退市事件缺退市板块后续价格，
   368 只证券的历史状态覆盖不完整（主要是北交所，另有少量沪市早期记录）。`strict` 会阻止缺乏
   结算事实的持仓静默穿过终止事件，但无法创造不存在的数据。
2. **基准不是官方指数。** 默认“可观测股票等权”会受行情覆盖和退市样本消失影响，也没有自身
   调仓成本；正式业绩归因必须传入独立点时指数序列。
3. **独立验证范围有限。** Backtrader 单资产路径已达到逐日权益一致，但多资产资金竞争、公司行为、
   涨跌停、退市和容量模型还没有第二套实现逐事件验证。
4. **测试分布不均。** `portfolio.py`、报告和仓库主路径覆盖较好；网络驱动的 `calendar.py`、
   `universe.py`、大型 `research.py` 与 CLI 失败路径偏低。72.33% 总覆盖不能替代关键分支测试。
5. **模块体积偏大。** `research.py`、`portfolio.py` 和 `cli.py` 分别承担过多职责，后续应按公司行为、
   点时状态、事件撮合和命令处理器拆分，减少修改耦合。
6. **外部输入仍是信任边界。** 不可信 Parquet/CSV 可能造成资源耗尽或异常数据；当前有 schema 和
   数值校验，但没有文件签名、大小限额或进程隔离。只应读取受信数据源，并用 manifest 哈希核对。
7. **依赖可重复性是“可审计”而非完全锁定。** 运行报告会记录实际版本，CI 会从最低范围解析新
   版本，但仓库没有为所有平台提交完整锁文件。依赖升级必须由 CI 与回测基线共同审核。

## 开源仓库维护要求

- 合并前必须通过 CI，`main` 建议启用分支保护和至少一次审查。
- 开启 GitHub 的 private vulnerability reporting、secret scanning 与 push protection；安全漏洞按
  [`SECURITY.md`](../SECURITY.md) 私下报告。GitHub 官方配置方法见
  [私密漏洞报告](https://docs.github.com/en/code-security/how-tos/report-and-fix-vulnerabilities/configure-vulnerability-reporting)。
- 每次改变交易时序、费用、状态或公司行为，更新 README“未发布”、假设文档和相应回归测试。
- 发布版本前确认 `python -m build`、安装 wheel 后的 smoke test，以及数据 schema/CLI 兼容说明。
- 不把“测试通过”写成“策略有效”或“数据完整”；回测报告必须保留模型限制和数据警告。
