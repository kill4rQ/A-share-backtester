# 安全政策

## 支持范围

项目尚处于 `0.x` 研究阶段，只为 `main` 分支最新版本提供安全修复。它不连接券商账户，
不应存放账户口令、API 密钥、个人证书或实盘凭据。

## 报告漏洞

请不要在公开 Issue 中附上密钥、未公开数据或可直接利用的漏洞细节。优先通过本仓库的
[GitHub Security Advisory](https://github.com/kill4rQ/A-share-backtester/security/advisories/new)
私下报告，并说明：

- 受影响的版本和文件；
- 最小复现步骤与预期影响；
- 是否涉及路径写入、依赖供应链、不可信 Parquet/YAML 或网络数据；
- 如有，不含真实凭据的概念验证。

维护者会尽快确认报告，在修复发布前请协调披露时间。

## 用户责任边界

- 只读取信任来源的 YAML、CSV 和 Parquet；这些格式不应被当作无条件可信输入。
- 保持 Dependabot、密钥扫描和 push protection 开启，并在合并前查看 CI 结果。
- `data/`、`backtests/`、`private_strategies/`、`.env*` 已忽略，但强制 `git add -f` 仍可绕过保护。
- 回测结果不等于实盘保证；模型偏差和上游数据错误属于研究风险，不是资金安全承诺。
