# -*- coding: utf-8 -*-
"""Novel Forge 多分片幕文件规范化（零模型额度）：把多 h1 分片重排为单 h1 + 连排章块 + 文末单一撰写备注。"""
import argparse
import io
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_loader import load_config  # noqa: E402


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="多分片幕文件重排规范化")
    ap.add_argument("path", help="分幕文件路径（如 work/vol1/parts/act4.md）")
    ap.add_argument("--project", default=None)
    ap.add_argument("--backup", default=None, help="备份标签（默认按文件名自动生成）")
    a = ap.parse_args()

    cfg = load_config(a.project)
    p = Path(a.path)
    if not p.is_absolute():
        p = cfg.root / p
    text = io.open(p, encoding="utf-8").read().replace("\r\n", "\n")
    lines = text.split("\n")

    h1 = [i for i, ln in enumerate(lines) if ln.startswith("# ") and "逐章细纲" in ln]
    if len(h1) <= 1:
        print("单分片（h1=%d），无需重排" % len(h1))
        sys.exit(0)

    lead = lines[:h1[0]]  # 首个 h1 之前的前导内容（前言/说明等），保留为产物前言段
    while lead and not lead[-1].strip():
        lead.pop()
    segments = [lines[start:(h1[k + 1] if k + 1 < len(h1) else len(lines))] for k, start in enumerate(h1)]
    chapters, notes = [], []
    for k, seg in enumerate(segments):
        head, body = seg[0], seg[1:]
        note_i = next((i for i, ln in enumerate(body) if ln.strip() == "## 撰写备注"), len(body))
        chapters.extend(body[:note_i])
        label = re.search(r"分片[〇零一二三四五六七八九十\d]+（第[^）]*章）", head)
        notes.append("**%s备注**" % (label.group(0) if label else "分片%d" % (k + 1)))
        notes.extend(body[note_i + 1:])

    first = re.sub(r"·分片[〇零一二三四五六七八九十\d]+（第[^）]*章）", "", segments[0][0]).strip()
    # 分片 h1 若为完整标题而自带「（第 X—Y 章）」后缀，先剥掉，防追加后出现双重矛盾区间括号
    first = re.sub(r"（第\s*\d+(?:\s*[—–-]\s*\d+)?\s*章）\s*$", "", first).strip()
    ns = sorted({int(x) for x in re.findall(r"^### 第\s*(\d+)\s*章", "\n".join(chapters), re.M)})
    out = (lead + [""] if lead else []) + [first + ("（第 %d—%d 章）" % (ns[0], ns[-1]) if ns else ""), ""] + chapters + ["", "## 撰写备注"] + notes

    tag = a.backup or ("normalize-" + p.stem)
    bak = cfg.path("backups_dir") / tag
    bak.mkdir(parents=True, exist_ok=True)
    (bak / p.name).write_text(text, encoding="utf-8", newline="\n")
    p.write_text("\n".join(out).rstrip() + "\n", encoding="utf-8", newline="\n")
    print("重排完成：%d 分片 → 章 %s（%d 章），备注并入文末；备份 → %s" % (
        len(segments), "%d—%d" % (ns[0], ns[-1]) if ns else "无", len(ns), cfg.rel_posix(bak)))


if __name__ == "__main__":
    main()
