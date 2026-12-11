---
name: novel-forge
description: >-
  Ultra-low-token long-form novel engineering engine for Antigravity: config-driven
  0-token Python pipeline (project init, outlining, prose gates, book-scale QC sweep,
  v2 event-sourced world kernel) with an offline pixel editorial workshop dashboard.
---

# Novel Forge

- 引擎入口：`python -X utf8 engine/ctx.py --help`（配置真源 `novel.config.json`，校验：`ctx.py validate-config`；Windows 统一 `python -X utf8`）。
- 子技能路由（按任务先读对应 SKILL.md 再执行）：
  - 立书/正文撰写/世界内核 → `skills/novel-forge/SKILL.md`
  - 卷架构/细纲/原子修单 → `skills/novel-forge-outline/SKILL.md`
  - 跨卷一致性/完本全书质检 → `skills/novel-forge-audit/SKILL.md`
- 工坊看板：会话内调用 MCP 工具 `open_workshop_dashboard`（本插件 `.mcp.json` 提供的 `workshop` 服务器）。
- 原生工作流编排：`workflows/*.py`；仓库不变量回归：`python -X utf8 tests/test_invariants.py`。
