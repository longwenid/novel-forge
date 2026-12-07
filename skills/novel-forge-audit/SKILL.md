---
name: novel-forge-audit
description: >-
  Cross-volume consistency auditing, book-scale diagnostics, prose continuity checks, and
  reader-risk audits.
---

# Novel Forge Audit

- 入口：
  - 大纲/跨卷：`check_series.py`、`check_outline_qc.py`、`check_book_scale.py`、`check_prose_continuity.py`、`workflows/consistency_audit.py`。
  - 完本全书（支持百万—四百万字项目或独立 `.txt`/`.md`）：`ctx.py qc-sweep|qc-chunk|qc-prompts`、`workflows/manuscript_audit.py`（0-Token 扫雷 + 5万字 Map 建账 + Reduce 六大绝症 + 单卷体验/黄金三章 + 黄金 10% 微观精修）。
- 不可由代码替代的判断与边界：
  1. 读者雷区体检、只读材料问题与完本微观精修**只出建议稿，绝不自动改写**；微观精修保留作者“毛边感”，不洗成模板腔。
  2. 独立核实员对 `high`/`S`/`A` 与 `repairable=true` 条目回查原文防 AI 幻觉；多轮质检分独立窗口执行防顺从偏见。
