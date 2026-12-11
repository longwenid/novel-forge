# -*- coding: utf-8 -*-
"""Novel Forge SessionStart 状态注入 Hook（ZCode 插件契约，hooks/hooks.json 注册）。

契约要点（ZCode diagnosing-hooks 技能文档）：
- stdout 输出严格 JSON，唯一允许的键是 additionalContext（注入对话）；任何多余键都会
  导致输出校验失败。绝不使用旧版 injectSteps 嵌套结构。
- 非小说项目（cwd 及其 4 层父目录内无 novel.config.json）输出为空（0 注入），退出码 0。
- 任何异常都不阻塞会话启动：静默输出空、退出码 0。
- 插件 hook 的命令中可用 ${ZCODE_PLUGIN_ROOT} 模板变量（宿主展开，且同时以环境变量注入）。
"""
import json
import os
import re
import sys
from pathlib import Path


def _read_payload():
    """读取 SessionStart 事件 JSON；空流/TTY/非法 JSON 一律返回 {}。"""
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return {}
        raw = sys.stdin.read()
    except Exception:
        return {}
    if not raw or not raw.strip():
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def find_config_root(payload):
    """从事件 cwd（回退项目目录环境变量/进程 cwd）向上最多 4 层找 novel.config.json。"""
    cands = []
    for v in (
        payload.get("cwd"),
        payload.get("project_dir"),
        os.environ.get("ZCODE_PROJECT_DIR"),
        os.environ.get("CLAUDE_PROJECT_DIR"),
        os.getcwd(),
    ):
        if v and v not in cands:
            cands.append(v)
    for base in cands:
        try:
            p = Path(base).resolve()
        except Exception:
            continue
        if p.is_file():
            p = p.parent
        for d in (p,) + tuple(p.parents)[:4]:
            if (d / "novel.config.json").is_file():
                return d
    return None


def _planned_chapters(book):
    """镜像 config_loader.py 的章数语义：volume_chapters[卷号] 优先，缺省回退幕数×每幕章数。"""
    vols = max(1, int(book.get("volume_count", 1) or 1))
    vc = book.get("volume_chapters") or {}
    acts = max(1, int(book.get("default_acts_per_volume", 5) or 5))
    per_act = max(1, int(book.get("default_chapters_per_act", 18) or 18))
    total = 0
    for v in range(1, vols + 1):
        try:
            n = int(vc.get(str(v)) or 0)
        except Exception:
            n = 0
        total += n if n > 0 else acts * per_act
    return total


def _prose_done(root):
    """统计 prose/ 下已产出的正文章文件数（文件名形如 第012章_*.md）。"""
    prose = root / "prose"
    if not prose.is_dir():
        return 0
    pat = re.compile(r"^第\d+章_")
    try:
        return sum(1 for p in prose.rglob("*.md") if pat.match(p.name))
    except Exception:
        return 0


def build_context(root, cfg):
    book = cfg.get("book") or {}
    title = str(book.get("title") or "未命名长篇")
    vols = max(1, int(book.get("volume_count", 1) or 1))
    planned = _planned_chapters(book)
    done = _prose_done(root)
    pct = round(100.0 * done / planned) if planned > 0 else 0
    return (
        f"[novel-forge] 检测到小说项目《{title}》：规划 {vols} 卷约 {planned} 章，正文已产出 {done} 章（{pct}%）。"
        f"配置真源 {root.as_posix()}/novel.config.json；引擎入口 engine/ctx.py（Windows 统一 python -X utf8）；"
        f"子代理只读单章/单幕按需包 ctx/*.md，过/不过只认脚本输出。"
    )


def main():
    try:
        payload = _read_payload()
        root = find_config_root(payload)
        if root is None:
            return  # 非小说项目：0 注入
        cfg = json.loads((root / "novel.config.json").read_text(encoding="utf-8"))
        msg = build_context(root, cfg)
        out = json.dumps({"additionalContext": msg}, ensure_ascii=False)
        sys.stdout.buffer.write(out.encode("utf-8"))
    except Exception:
        pass  # 任何异常都不阻塞会话启动


if __name__ == "__main__":
    main()
