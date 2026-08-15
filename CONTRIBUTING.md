# 贡献指南

感谢帮助改进这个 A 股日频研究项目。提交的改动应该尽量小、可复现、可审计，并说明它改变了
哪一个数据口径或交易假设。

## 本地开发

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
python -m ruff check .
python -m pytest --cov=stock_backtester --cov-branch
python -m bandit -q -ll -r src
python -m pip_audit
python -m build
```

## 提交要求

- 修复缺陷时先增加能复现问题的测试；新功能同时覆盖正常路径和失败边界。
- 任何信号、成交或公司行为改动，都必须写明时间顺序，防止未来数据泄漏。
- 不提交 `data/`、`backtests/`、`.venv/`、私有策略、凭据或不可再分发的数据。
- 修改 CLI、数据 schema、默认费用或结果文件时，同步更新 README 的版本记录和相关文档。
- Commit 建议使用 `feat:`、`fix:`、`docs:`、`test:`、`chore:` 前缀，一个提交聚焦一类改动。

## Pull Request 检查表

- [ ] 没有密钥、本地绝对路径、个人数据或大型行情文件。
- [ ] Ruff、pytest、覆盖率、Bandit、pip-audit 和构建全部通过。
- [ ] 新增数据字段包含单位、时区、生效时间和来源。
- [ ] 回测变化已核对信号日、成交日、公司行为日和估值日。
- [ ] README 的“未发布”版本记录已更新。
