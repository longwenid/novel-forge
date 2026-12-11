# Novel Forge

配置驱动（`novel.config.json`）、全题材中性的 Antigravity 长篇小说写作插件：0-Token Python 引擎（`engine/ctx.py --help`）+ 原生 `run_workflow` 编排（`workflows/*.py`）+ SessionStart 项目状态注入 Hook（`hooks/hooks.json` + `hooks/session_boot.py`）+ 像素编辑部 3D 实时工坊看板 MCP App（`mcp/workshop_mcp.py`，经根 `.mcp.json` 接线）。

- 初始化：`python -X utf8 "<PLUGIN>/engine/ctx.py" init --project ./my-novel --title "书名" --protagonist "主角" --volumes 3`
- 启用 v2 事件溯源世界内核：`python -X utf8 "<PLUGIN>/engine/ctx.py" world-init --project ./my-novel`（支持 `world-state` MVCC 时间旅行、`world-event` 契约预演、`world-tick` 幕后时钟、`retcon-impact`/`retcon-branch` 蝴蝶效应分析、`beat-spec`/`wargame`/`lsp-verify` 六模块闭环、`pacing` 分形节奏 PID、`voice-test` 盲测声纹、`economy-sim` 防通胀仿真、`taste-mine` 味蕾学习、`wiki` 防剧透百科与 `companion` 伴生资产导出）
- 完本全书工业级质检（支持项目或百万字独立 `.txt`/`.md`）：`python -X utf8 "<PLUGIN>/engine/ctx.py" qc-sweep|qc-chunk|qc-grep|qc-prompts --project ./my-novel` + 工作流 `workflows/manuscript_audit.py`（0-Token 扫雷/形近漂移/口头禅热力图/POV/人物蒸发/黄金 10% 分流 + 2万字规范词典 Map/v2 事件流直出 + Reduce 前置 grep 核实 + 单卷 4 拼体验）
- 校验配置：`python -X utf8 "<PLUGIN>/engine/ctx.py" validate-config --project ./my-novel`
- 运行仓库不变量测试：`python -X utf8 tests/test_invariants.py`
- 插件接线：清单 `.zcode-plugin/plugin.json`（组件声明 `skills`/`hooks`）；技能入口根 `SKILL.md`（路由到 `skills/novel-forge{,-outline,-audit}/SKILL.md`）；SessionStart 状态注入由插件级 `hooks/hooks.json` 注册；工坊看板 MCP 由根 `.mcp.json` 声明（`${ZCODE_PLUGIN_ROOT}` 模板变量仅插件作用域由宿主展开）。
