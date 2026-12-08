---
name: novel-forge
description: >-
  Ultra-low-token long-form novel production router for Antigravity: initialize a novel
  project, build SHA-256 cached chapter packs, run deterministic prose gates, and orchestrate
  drafting via run_workflow.
---

# Novel Forge

- 入口：`engine/ctx.py --help`（配置真源：`engine/config_loader.py` + `ctx.py validate-config`）；端到端总流水线：`workflows/book_pipeline.py`（大纲质检→细纲质检→正文撰写→完本机械质检→完本深度质检签章门→全过方允许发布正式版 `ctx.py publish`）；存量接入与平台同步：`ctx.py import-prose|sync-export|platform-diff`；短章补齐与高频 AI 句式清洗：`ctx.py polish-plan` + `workflows/length_deai_polish.py`；v2 世界内核与六模块闭环：`ctx.py world-init|world-state|world-event|world-tick|beat-spec|wargame|lsp-verify|retcon-impact|retcon-branch|pacing|voice-test|economy-sim|taste-mine|wiki|companion`。Windows 统一用 `python -X utf8`。
- 不可由代码替代的判断与边界：
  1. 写手与审稿员只读按需包（`ctx/*.md`），改稿仅用 `edit_file` 局部替换，不整章重写。
  2. 不把跨题材 AI 腔作为硬阻塞黑名单；文风漂移与高频 AI 句式以 `ctx.py style-drift`、`ctx.py qc-sweep`、`ctx.py polish-plan` 为提示，是否触发 `workflows/length_deai_polish.py` 清洗由审稿与作者决定。
  3. 启动任意 `run_workflow` 的同一轮，同步调用 MCP 工具 `open_workshop_dashboard(project="<ROOT>")` 弹出像素编辑部实时看板。
