# -*- coding: utf-8 -*-
"""Novel Forge 零污染生命周期 Hook（SessionStart 状态注入 + PreToolUse 整卷读取护栏）。

契约要点（Antigravity hooks.md）：
- SessionStart：非小说项目输出 `{}`（0 注入）；小说项目注入 3 行紧凑状态。
- PreToolUse (read_file|view_file)：`decision` 为必填字段！
  非小说项目、普通文件、按需包（ctx/*.md）或带切片范围的读取一律显式输出 `{"decision": "allow"}`；
  仅在小说项目内试图无切片整读 >25KB 的大体积原始事实源时输出 `{"decision": "deny", "reason": "..."}`。
"""
import json
import os
import sys
from pathlib import Path


def find_config_root(cwd_str, workspaces):
    cands = []
    if cwd_str:
        cands.append(Path(cwd_str))
    for w in workspaces or []:
        cands.append(Path(w))
    for base in cands:
        try:
            p = base.resolve()
        except Exception:
            continue
        if p.is_file():
            p = p.parent
        for d in [p] + list(p.parents)[:4]:
            if (d / "novel.config.json").exists():
                return d
    return None


def handle_session_start(root, cfg):
    title = cfg.get("book", {}).get("title", "未命名长篇")
    vols = cfg.get("book", {}).get("volume_count", 1)
    plugin_root = os.environ.get("PLUGIN_ROOT", str(Path(__file__).resolve().parent.parent))
    engine = str(Path(plugin_root) / "engine")
    wf = str(Path(plugin_root) / "workflows")
    msg = (
        f"[novel-forge active] 项目《{title}》（规划 {vols} 卷｜配置：{root.as_posix()}/novel.config.json）\n"
        f"- 零 Token 引擎：`{engine}`（主入口 `ctx.py`）；原生工作流：`{wf}`\n"
        f"- 低耗铁律：子代理只读单章/单幕按需包（`ctx/*.md`），禁止整读整卷细纲/全本守则/全本手册；过/不过只认脚本输出。"
    )
    return {"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}


def is_protected_source(target_path, root, cfg):
    """判断 target_path 是否属于应按需切片读取的大体积原始事实源（排除 ctx/ 按需包与 prose/ 正文）。"""
    try:
        rel = target_path.resolve().relative_to(root.resolve()).as_posix()
    except Exception:
        return False
    low = rel.lower()
    if "/ctx/" in low or low.startswith("ctx/") or "/reports/" in low:
        return False
    paths = cfg.get("paths") or {}
    watched_keys = ("outline_master", "series_seams", "style_guide", "style_profile", "style_exemplars", "voice_manual", "packet")
    for k in watched_keys:
        v = str(paths.get(k, "")).replace("\\", "/")
        if v and rel == v:
            return True
    if "细纲.md" in rel and "/parts/" not in rel:
        return True
    return False


def handle_pre_tool_use(payload, root, cfg):
    allow = {"decision": "allow"}
    budget = cfg.get("budget") or {}
    if not budget.get("guard_enabled", True):
        return allow
    tc = payload.get("toolCall") or {}
    name = str(tc.get("name", "")).lower()
    if name not in ("read_file", "view_file"):
        return allow
    args = tc.get("args") or {}
    path_str = args.get("Path") or args.get("path") or args.get("AbsolutePath") or ""
    if not path_str:
        return allow
    target = Path(path_str)
    if not target.is_absolute():
        target = root / target
    if not target.exists() or not is_protected_source(target, root, cfg):
        return allow

    max_bytes = int(budget.get("guard_max_whole_read_bytes", 25000))
    max_lines = int(budget.get("guard_max_slice_lines", 250))
    try:
        size = target.stat().st_size
    except OSError:
        return allow
    if size <= max_bytes:
        return allow

    s_line = args.get("StartLine") or args.get("start_line")
    e_line = args.get("EndLine") or args.get("end_line")
    if s_line is not None and e_line is not None:
        try:
            if int(e_line) - int(s_line) + 1 <= max_lines:
                return allow
        except Exception:
            pass

    mode = str(budget.get("guard_mode", "deny")).lower()
    if mode != "deny":
        return allow
    kb = round(size / 1024.0, 1)
    rel = target.resolve().relative_to(root.resolve()).as_posix()
    return {
        "decision": "deny",
        "reason": (
            f"[novel-forge 预算护栏] 拦截整本读取大体积事实源 `{rel}`（{kb} KB > {max_bytes // 1024} KB）。"
            f"请改用以下低 Token 方式之一：① 生成并读取按需包（`ctx.py chapter/act/review/arch`）；"
            f"② 用 `ctx.py get` 或 `ctx.py index` 按节提取；③ 用 `read_file(StartLine, EndLine)` 切片读取（单次 ≤{max_lines} 行）。"
        ),
    }


def main():
    event = ""
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            sys.stdout.write('{"decision":"allow"}')
            return
        payload = json.loads(raw)
        event = payload.get("hookEventName", "")
        pass_out = {"decision": "allow"} if event == "PreToolUse" else {}

        root = find_config_root(payload.get("cwd"), payload.get("workspacePaths"))
        if root is None:
            sys.stdout.write(json.dumps(pass_out))
            return
        cfg = json.loads((root / "novel.config.json").read_text(encoding="utf-8"))

        if event == "SessionStart":
            out = handle_session_start(root, cfg)
        elif event == "PreToolUse":
            out = handle_pre_tool_use(payload, root, cfg)
        else:
            out = pass_out
        sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode("utf-8"))
    except Exception:
        sys.stdout.buffer.write(('{"decision":"allow"}' if event == "PreToolUse" else "{}").encode("utf-8"))


if __name__ == "__main__":
    main()
