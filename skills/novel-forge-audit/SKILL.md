---
name: novel-forge-audit
description: >-
  Cross-volume consistency auditing, book-scale diagnostics, prose continuity checks, and
  reader-risk audits.
---

# Novel Forge Audit

- 入口：`check_series.py`、`check_outline_qc.py`、`check_book_scale.py`、`check_prose_continuity.py`、工作流 `workflows/consistency_audit.py`。
- 不可由代码替代的判断与边界：
  1. 读者雷区/毒点体检与只读材料问题**只出建议稿，绝不自动改写**。
  2. 独立核实员只核 `high` 与 `repairable=true` 条目，低程度仅留档标注。
