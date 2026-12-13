# -*- coding: utf-8 -*-
"""Novel Forge Antigravity 原生 MCP App 服务器（零第三方依赖，纯 Python stdlib stdio JSON-RPC 2.0）。

特性与极低 Token 设计：
1. 对模型仅暴露 1 个极简工具 `open_workshop_dashboard`（支持 aux_pane 侧栏 + global 左侧栏入口，启动工作流后调用即可在 Antigravity 内直接弹出像素编辑部 3D 工坊与 v2 拓扑看板）；
2. 看板内部通过 `visibility: ["app"]` 隐藏工具 `get_workshop_state` 实时拉取 `workshop-state.json`（仅在实现 MCP Apps 的宿主中对模型不可见，0 Token 实时刷新；普通 MCP 宿主上模型可见但只含进度遥测、不含正文）；
3. UI 资源 `ui://novel-forge/workshop.html`（MIME: `text/html;profile=mcp-app`）为单文件离线自包含产物，无外网 CDN 依赖，不进入对话轨迹（0 Token）。
"""
import json
import os
import sys
from pathlib import Path

MCP_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = MCP_DIR.parent
ENGINE_DIR = PLUGIN_ROOT / "engine"
HTML_PATH = PLUGIN_ROOT / "assets" / "workshop-dashboard.html"
APP_URI = "ui://novel-forge/workshop.html"

sys.path.insert(0, str(ENGINE_DIR))
import workshop_dashboard as wd  # noqa: E402
import workshop_telemetry as wt  # noqa: E402

_LAST_PROJECT = None


def _detect_project(explicit=None):
    global _LAST_PROJECT
    if explicit:
        p = Path(explicit)
        if p.exists():
            _LAST_PROJECT = str(p.resolve())
            wt.record_active_project(_LAST_PROJECT)
            return _LAST_PROJECT
    # 优先跟随跨进程最新活跃项目指针（任何新启动的工作流或 open_workshop_dashboard 都会刷新它）
    active_p = wt.read_active_project()
    if active_p:
        _LAST_PROJECT = active_p
        return _LAST_PROJECT
    for env_k in ("NOVEL_FORGE_PROJECT", "WORKSPACE_ROOT", "AGY_WORKSPACE"):
        v = os.environ.get(env_k)
        if v and (Path(v) / "novel.config.json").exists():
            _LAST_PROJECT = str(Path(v).resolve())
            return _LAST_PROJECT
    if _LAST_PROJECT and (Path(_LAST_PROJECT) / "novel.config.json").exists():
        return _LAST_PROJECT
    # 尝试当前工作目录向上查找
    try:
        cwd = Path.cwd()
        for d in [cwd] + list(cwd.parents)[:4]:
            if (d / "novel.config.json").exists():
                _LAST_PROJECT = str(d.resolve())
                return _LAST_PROJECT
    except Exception:
        pass
    return explicit


def _load_state(project=None, serve=False, read_only=False):
    proj = _detect_project(project)
    if read_only:
        # 轮询快路径：纯只读，不写盘、不重写 1.3MB HTML、零竞态
        cfg, st = wt.read_live_state(proj)
        return cfg, st, ""
    cfg, st = wt.read_live_state(proj)
    html_file = ""
    if cfg is not None:
        if serve:
            info = wd.start_background_server(cfg)
            st["server_url"] = info.get("url", "")
            # 仅在非运行态时写回 server_url，避免与活跃工作流竞态
            if (st.get("active_run") or {}).get("status") != "running":
                wt._atomic_write_json(wt.state_path_for(cfg), st)
        try:
            html_file = wd.render_dashboard_html(cfg, st).as_posix()
        except Exception:
            pass
    return cfg, st, html_file


def _summary_text(st, html_file=""):
    b = st["book"]
    r = st["active_run"]
    t = st["tokens"]
    mode_tag = " [示例预览]" if st.get("demo_mode") else ""
    tok_mode = "实测" if t.get("accounting_mode") == "transcript_actual" else "估算"
    cache_part = f"（缓存读 {t.get('cumulative_cache_read', 0):,}，命中 {t.get('prompt_cache_hit_pct', 0)}%）" if t.get("cumulative_cache_read", 0) > 0 else ""
    lines = [
        f"Novel Forge 工坊看板已就绪{mode_tag}：《{b['title']}》",
        f"- 当前进度：{r['workflow_label']}（{r['status']}）｜卷{r['volume']} 第{r['chapter']}章｜阶段：{r['current_phase']}（{r['run_completed']}/{r['run_total']}，{r['run_progress_pct']}%）",
        f"- 整体进度：{b['completed_chapters']}/{b['planned_chapters']} 章（{b['overall_progress_pct']}%）｜累计 {b['total_chars']:,} 字",
        f"- Token 消耗({tok_mode})：本次 {t['run_total']:,}｜全书净消耗 {t['cumulative_total']:,}{cache_part}｜较传统省耗 {t['savings_pct']}%｜0-Token 操作 {t['zero_token_ops']} 次",
    ]
    if st.get("server_url"):
        lines.append(f"- 本地实时地址：{st['server_url']}")
    if html_file:
        lines.append(f"- 离线快照：{html_file}")
    return "\n".join(lines)


TOOLS = [
    {
        "name": "open_workshop_dashboard",
        "title": "工坊看板",
        "description": (
            "打开并刷新 Novel Forge 像素编辑部 3D 实时工坊与 v2 四雷达看板（显示当前工作流进度、全书卷章整体进度、分层 Token 消耗/省耗、v2 六模块因果闭环及四块实时雷达：张力心电图、伏笔衰减雷达、认知迷雾矩阵、Event DAG 因果高亮）。"
            "启动 write_chapter / write_volume / volume_outline_check / consistency_audit / manuscript_audit / book_pipeline 后立即调用本工具向用户展示实时看板。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {
                    "type": "string",
                    "description": "小说项目根目录绝对路径（含 novel.config.json）；可省略自动探测。",
                },
                "serve": {
                    "type": "boolean",
                    "description": "是否同时在后台启动本地实时 HTTP 服务（默认 false，Antigravity 面板已内置零 Token MCP 实时轮询）。",
                },
            },
        },
        "_meta": {
            "ui": {"resourceUri": APP_URI},
            "com.google.antigravity/ui": {
                "entrypoints": [
                    {"type": "aux_pane", "title": "工坊看板"},
                    {"type": "global", "title": "Novel Forge 工坊"},
                ]
            },
        },
    },
    {
        "name": "get_workshop_state",
        "title": "拉取工坊实时遥测",
        "description": (
            "由工坊看板前端每 1.2s 轮询调用，读取最新 workshop-state.json 全量进度遥测（卷章元数据/阶段/Token 统计/事件，不含章节正文）。"
            "在实现 MCP Apps 的宿主中不暴露给模型（0 Token）；普通 MCP 宿主上模型可见，请勿高频调用。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
            },
        },
        "_meta": {
            "ui": {"visibility": ["app"]},
        },
    },
    {
        "name": "get_chapter_prose",
        "title": "读取单章正文",
        "description": (
            "读取指定卷章的正文，主要由工坊看板书本阅读器按需调用。"
            "在实现 MCP Apps（ui.visibility=[\"app\"]）的宿主中该工具仅由看板前端调用，不进入模型对话（0 Token）；"
            "在普通 MCP 宿主上它是模型可见工具，此时默认 full=false 仅返回章节元信息（卷/章/标题/段落数/字数）与前 10 段预览及截断提示，"
            "避免整章正文被拉进对话；仅看板阅读器 UI 应传 full=true 获取全文。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "volume": {"type": "integer"},
                "chapter": {"type": "integer"},
                "full": {
                    "type": "boolean",
                    "description": "是否返回整章全文；默认 false 仅返回元信息与前 10 段预览（防跨宿主正文泄露与 Token 消耗）。",
                },
            },
            "required": ["volume", "chapter"],
        },
        "_meta": {
            "ui": {"visibility": ["app"]},
        },
    },
]

RESOURCES = [
    {
        "uri": APP_URI,
        "name": "Novel Forge 工坊看板",
        "description": "像素编辑部 3D 实时工坊、v2 六模块拓扑与 Token 消耗看板",
        "mimeType": "text/html;profile=mcp-app",
        "_meta": {"ui": {"prefersBorder": False}},
    }
]


PROSE_PREVIEW_PARAS = 10


def _truncate_prose(data: dict) -> dict:
    """跨宿主防泄露：默认仅返回章节元信息与前 10 段预览（普通 MCP 宿主上该工具对模型可见，避免整章正文被拉进对话）。"""
    paras = data.get("paragraphs") or []
    if data.get("missing") or len(paras) <= PROSE_PREVIEW_PARAS:
        return data
    preview = dict(data)
    preview["paragraphs"] = paras[:PROSE_PREVIEW_PARAS]
    preview["truncated"] = True
    preview["total_paragraphs"] = len(paras)
    preview["message"] = (
        f"正文已截断：本章共 {len(paras)} 段（{data.get('chars', 0):,} 字），此处仅返回前 {PROSE_PREVIEW_PARAS} 段预览；"
        "工坊阅读器 UI 会以 full=true 获取全文。"
    )
    return preview


def _compact_dashboard_summary(st: dict, html_file: str = "") -> dict:
    """精简版看板摘要（供 open_workshop_dashboard 的 structuredContent 返回，避免整本千章级状态灌入模型上下文）。

    完整状态仍由 visibility=["app"] 的 get_workshop_state 0-Token 供给前端看板；
    此处仅保留项目/进度/Token 摘要与 v2 四雷达精简概览（每项最多 3 条样本，向后兼容既有测试契约）。
    """
    b = st.get("book") or {}
    r = st.get("active_run") or {}
    t = st.get("tokens") or {}
    v2 = st.get("v2") or {}
    pacing = v2.get("pacing") or {}
    fr = v2.get("foreshadow_radar") or {}
    em = v2.get("epistemic_matrix") or {}
    dag = v2.get("event_dag") or {}

    return {
        "summary_only": True,
        "schema_version": st.get("schema_version", 1),
        "demo_mode": bool(st.get("demo_mode", False)),
        "project_root": st.get("project_root", ""),
        "server_url": st.get("server_url", ""),
        "html_file": html_file,
        "book": {
            "title": b.get("title", ""),
            "volume_count": b.get("volume_count", 0),
            "planned_chapters": b.get("planned_chapters", 0),
            "completed_chapters": b.get("completed_chapters", 0),
            "overall_progress_pct": b.get("overall_progress_pct", 0),
            "total_chars": b.get("total_chars", 0),
        },
        "active_run": {
            "workflow": r.get("workflow", "idle"),
            "workflow_label": r.get("workflow_label", ""),
            "status": r.get("status", "idle"),
            "volume": r.get("volume", 1),
            "chapter": r.get("chapter", 0),
            "current_phase": r.get("current_phase", ""),
            "run_completed": r.get("run_completed", 0),
            "run_total": r.get("run_total", 0),
            "run_progress_pct": r.get("run_progress_pct", 0),
        },
        "tokens": {
            "accounting_mode": t.get("accounting_mode", "estimated"),
            "run_total": t.get("run_total", 0),
            "cumulative_total": t.get("cumulative_total", 0),
            "cumulative_cache_read": t.get("cumulative_cache_read", 0),
            "prompt_cache_hit_pct": t.get("prompt_cache_hit_pct", 0),
            "savings_pct": t.get("savings_pct", 0),
            "zero_token_ops": t.get("zero_token_ops", 0),
        },
        "v2": {
            "world": v2.get("world") or {},
            "pacing": {
                "status": pacing.get("status", "NO_DATA"),
                "actual_tension": pacing.get("actual_tension", 0),
                "target_tension": pacing.get("target_tension", 0),
            },
            "foreshadow_radar": {
                "open_count": fr.get("open_count", 0),
                "critical_count": fr.get("critical_count", 0),
                "echo_needed_count": fr.get("echo_needed_count", 0),
                "items": [
                    {"id": it.get("id"), "state": it.get("state"), "heat": it.get("heat")}
                    for it in (fr.get("items") or [])[:3]
                ],
            },
            "epistemic_matrix": {
                "total_facts": em.get("total_facts", 0),
                "asymmetry_cells": em.get("asymmetry_cells", 0),
                "irony_facts": em.get("irony_facts", 0),
                "facts": [
                    {"id": fc.get("id"), "dramatic_irony": fc.get("dramatic_irony", False)}
                    for fc in (em.get("facts") or [])[:3]
                ],
            },
            "event_dag": {
                "total_events": dag.get("total_events", 0),
                "total_chapters": dag.get("total_chapters", 0),
                "nodes": [
                    {
                        "id": nd.get("id"),
                        "type": nd.get("type"),
                        "volume": nd.get("volume"),
                        "chapter": nd.get("chapter"),
                        "safe_count": nd.get("safe_count", 0),
                    }
                    for nd in (dag.get("nodes") or [])[:3]
                ],
                "edges": list((dag.get("edges") or [])[:3]),
            },
        },
    }


def _handle_request(req: dict):
    method = req.get("method", "")
    rid = req.get("id")
    params = req.get("params") or {}

    if method == "initialize":
        proto = params.get("protocolVersion") or "2024-11-05"
        return {
            "jsonrpc": "2.0",
            "id": rid,
            "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {}, "resources": {}},
                "serverInfo": {"name": "novel-forge-workshop", "version": "2.3.0"},
            },
        }
    if method == "notifications/initialized" or method.startswith("notifications/"):
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}}
    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"resources": RESOURCES}}
    if method == "resources/templates/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"resourceTemplates": []}}
    if method == "resources/read":
        uri = params.get("uri", "")
        if uri != APP_URI:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": f"Unknown resource URI: {uri}"}}
        html_env = os.environ.get("NOVEL_FORGE_DASHBOARD_HTML")
        hp = Path(html_env) if html_env else HTML_PATH
        if not hp.exists():
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": f"Dashboard HTML missing: {hp}"}}
        text = hp.read_text(encoding="utf-8")
        return {
            "jsonrpc": "2.0",
            "id": rid,
            "result": {
                "contents": [
                    {
                        "uri": APP_URI,
                        "mimeType": "text/html;profile=mcp-app",
                        "text": text,
                        "_meta": {"ui": {"prefersBorder": False}},
                    }
                ]
            },
        }
    if method == "tools/call":
        name = params.get("name", "")
        targs = params.get("arguments") or {}
        if name == "open_workshop_dashboard":
            _, st, html_file = _load_state(targs.get("project"), serve=bool(targs.get("serve", False)))
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "content": [{"type": "text", "text": _summary_text(st, html_file)}],
                    "structuredContent": _compact_dashboard_summary(st, html_file),
                },
            }
        if name == "get_workshop_state":
            _, st, _ = _load_state(targs.get("project"), serve=False, read_only=True)
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "content": [{"type": "text", "text": "ok"}],
                    "structuredContent": st,
                },
            }
        if name == "get_chapter_prose":
            proj = _detect_project(targs.get("project"))
            data = wt.read_chapter_prose(proj, targs.get("volume", 1), targs.get("chapter", 1))
            if not targs.get("full", False):
                data = _truncate_prose(data)
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "content": [{"type": "text", "text": "ok"}],
                    "structuredContent": data,
                },
            }
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"Unknown tool: {name}"}}

    if rid is None:
        return None
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def _read_message(stream):
    """兼容标准 MCP 换行 JSON 与 LSP Content-Length 两种帧格式。"""
    while True:
        line = stream.readline()
        if not line:
            return None, "ndjson"
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.lower().startswith(b"content-length:"):
            length = int(stripped.split(b":", 1)[1].strip())
            while True:
                h = stream.readline()
                if not h or h in (b"\r\n", b"\n"):
                    break
            body = stream.read(length)
            return json.loads(body.decode("utf-8")), "lsp"
        return json.loads(stripped.decode("utf-8")), "ndjson"


def _write_message(stream, msg: dict, framing: str):
    raw = json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if framing == "lsp":
        header = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii")
        stream.write(header + raw)
    else:
        stream.write(raw + b"\n")
    stream.flush()


def main():
    stdin_buf = sys.stdin.buffer
    stdout_buf = sys.stdout.buffer
    while True:
        try:
            req, framing = _read_message(stdin_buf)
        except Exception as e:
            _write_message(stdout_buf, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(e)}}, "ndjson")
            continue
        if req is None:
            break
        try:
            resp = _handle_request(req)
        except (Exception, SystemExit) as e:  # SystemExit：项目配置损坏时的中文原因，回给宿主而不是拖垮 MCP 进程
            rid = req.get("id") if isinstance(req, dict) else None
            resp = {"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": str(e)}} if rid is not None else None
        if resp is not None:
            _write_message(stdout_buf, resp, framing)


if __name__ == "__main__":
    main()
