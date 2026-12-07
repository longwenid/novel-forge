---
name: novel-forge-outline
description: >-
  Volume architecture, per-act outlining, volume assembly, and atomic dry-run-first fix
  orders for long-form novels.
---

# Novel Forge Outline

- 入口：`ctx.py arch|act|integrate`、`gen_fixes.py --help`、`apply_fixes.py --help`、`finalize_volume.py`、工作流 `workflows/volume_outline_check.py`。
- 不可由代码替代的判断与边界：
  1. 凡机械可修项（日期/钩子/出场章/超长拆句）优先用 `gen_fixes.py` 0-Token 生成修单，不派 LLM 手改。
  2. 权威只读文件（总纲/串联总表/口径裁定/参照包）由 `apply_fixes.py` 硬拦截；冲突记为 `verify` 或 `author` 交作者拍板。
  3. 改过 `parts/act*.md` 后必须重跑 `finalize_volume.py --volume V` 与 `check_series.py`。
