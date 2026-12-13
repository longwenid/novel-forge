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


_CN_DIGITS = r"〇零一二三四五六七八九十百\d"
# 区间括注的各种写法：「（第 37—54 章）」「（第 37 至 54 章）」「（第 37～54 章）」「（第三十七至五十四章）」「(第 37—54 章)」
_RANGE_NOTE_RE = re.compile(r"[（(]\s*第\s*[%s]+\s*(?:[—–\-~～至到]+\s*[%s]+\s*)?章\s*[）)]" % (_CN_DIGITS, _CN_DIGITS))


def _clean_act_title(head: str) -> str:
    """分片 h1 → 幕标题：剥掉 Markdown 井号、「分片N」标记与自带区间括注。

    区间由规范化结果按实际章号统一追加；这里不剥干净就会出现「（第 37—54 章）（第 37—55 章）」双重矛盾括号。
    """
    s = re.sub(r"^\s*#+\s*", "", head).strip()
    s = _RANGE_NOTE_RE.sub("", s)
    s = re.sub(r"[·・•]?\s*分片[〇零一二三四五六七八九十\d]+", "", s).strip()
    return re.sub(r"^[·・•]\s*|\s*[·・•]$", "", s).strip()


def _demote_heading(ln: str) -> str:
    """前导内容里的标题行降级为加粗文本（文字不丢）。"""
    m = re.match(r"^\s*(#{1,6})\s*(.*?)\s*$", ln)
    if not m:
        return ln
    text = m.group(2).strip()
    if not text:
        return ""
    return "**撰写备注（前导）**" if text == "撰写备注" else "**%s**" % text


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
    # 前导里的标题行降级为加粗文本：下游一律按「首个 `# ` 行 = 幕标题、首个 `## 撰写备注` = 备注节起点」读取，
    # 前导若带 # 行（卷首 h1 / 说明性 h1 / 一行撰写备注）会让下游读错幕标题，或把整幕正文当成备注裁掉。
    lead = [_demote_heading(ln) for ln in lead]
    segments = [lines[start:(h1[k + 1] if k + 1 < len(h1) else len(lines))] for k, start in enumerate(h1)]
    chapters, notes = [], []
    for k, seg in enumerate(segments):
        head, body = seg[0], seg[1:]
        note_i = next((i for i, ln in enumerate(body) if ln.strip().startswith("## 撰写备注")), len(body))
        chapters.extend(body[:note_i])
        label = re.search(r"分片[〇零一二三四五六七八九十\d]+（第[^）]*章）", head)
        notes.append("**%s备注**" % (label.group(0) if label else "分片%d" % (k + 1)))
        notes.extend(body[note_i + 1:])

    first = _clean_act_title(segments[0][0])
    ns = sorted({int(x) for x in re.findall(r"^### 第\s*(\d+)\s*章", "\n".join(chapters), re.M)})
    out = (lead + [""] if lead else []) + ["# " + first + ("（第 %d—%d 章）" % (ns[0], ns[-1]) if ns else ""), ""] + chapters + ["", "## 撰写备注"] + notes

    tag = a.backup or ("normalize-" + p.stem)
    bak = cfg.path("backups_dir") / tag
    bak.mkdir(parents=True, exist_ok=True)
    (bak / p.name).write_text(text, encoding="utf-8", newline="\n")
    p.write_text("\n".join(out).rstrip() + "\n", encoding="utf-8", newline="\n")
    print("重排完成：%d 分片 → 章 %s（%d 章），备注并入文末；备份 → %s" % (
        len(segments), "%d—%d" % (ns[0], ns[-1]) if ns else "无", len(ns), cfg.rel_posix(bak)))


if __name__ == "__main__":
    main()
