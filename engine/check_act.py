# -*- coding: utf-8 -*-
"""Novel Forge 单幕分幕稿自检门（零模型额度，100% 配置驱动，动态幕末与终章判断）。"""
import argparse
import io
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from assemble_volume import ACT_TITLE  # noqa: E402
from config_loader import load_config  # noqa: E402
from ctx_lib import CHAPTER  # noqa: E402

RE_PART = re.compile(r"^act(\d+)\.part(\d+)\.md$")


def read(path):
    with io.open(path, encoding="utf-8") as f:
        return f.read().replace("\r\n", "\n")


def join_parts(path):
    d, act = os.path.dirname(path), os.path.basename(path)
    m = re.match(r"^act(\d+)\.md$", act)
    if not m:
        sys.exit("--join 只适用于 actN.md")
    parts = sorted(
        (int(RE_PART.match(f).group(2)), f)
        for f in os.listdir(d)
        if RE_PART.match(f) and RE_PART.match(f).group(1) == m.group(1)
    )
    if not parts:
        sys.exit("同目录下没有 %s" % act.replace(".md", ".partK.md"))
    text = "\n\n".join(read(os.path.join(d, f)).strip("\n") for _, f in parts) + "\n"
    with io.open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    print("joined: %s ← %s（%d 行，%d 字符）" % (act, "、".join(f for _, f in parts), text.count("\n"), len(text)))
    return text


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Novel Forge 单幕分幕稿自检")
    ap.add_argument("path")
    ap.add_argument("--project", default=None)
    ap.add_argument("--volume", type=int, default=1)
    ap.add_argument("--lo", type=int, required=True)
    ap.add_argument("--hi", type=int, required=True)
    ap.add_argument("--join", action="store_true")
    a = ap.parse_args()

    cfg = load_config(a.project)
    fields = cfg.style["outline_fields"]
    banned = cfg.style.get("outline_banned") or []
    pmin = int(cfg.style.get("outline_plot_min", 250))
    pmax = int(cfg.style.get("outline_plot_max", 500))
    act_ends, vol_end = cfg.act_end_chapters(a.volume)

    text = join_parts(a.path) if a.join else read(a.path)
    lines = text.split("\n")
    errors, warns = [], []
    title = next((l for l in lines if l.startswith("# ")), "")
    if not ACT_TITLE.match(title):
        errors.append("首行幕标题应为「# 第M幕「幕名」逐章细纲（第 X—Y 章）」，实际：%s" % title[:40])
    if "## 撰写备注" not in text:
        errors.append("文末缺「## 撰写备注」一节（无分歧也写「无分歧」）")

    starts = [
        (i, int(CHAPTER.match(l).group(1)), CHAPTER.match(l).group(2), CHAPTER.match(l).group(3) or "")
        for i, l in enumerate(lines)
        if CHAPTER.match(l)
    ]
    nums = [n for _, n, _, _ in starts]
    if nums != list(range(a.lo, a.hi + 1)):
        errors.append("章号应为 %d—%d 连续，实际：%s" % (a.lo, a.hi, nums))

    lens = []
    for i, n, name, suffix in starts:
        end = next((j for j in range(i + 1, len(lines)) if lines[j].startswith("### ") or lines[j].startswith("## ")), len(lines))
        block = lines[i + 1:end]
        for f in fields:
            hits = [l for l in block if l.startswith("- **%s**：" % f)]
            if len(hits) != 1:
                errors.append("第%d章《%s》字段「%s」出现 %d 次" % (n, name, f, len(hits)))
        plot = next((l for l in block if l.startswith("- **剧情**：")), "")
        body = plot.split("：", 1)[1] if "：" in plot else ""
        lens.append((n, len(body.strip())))
        for w in banned:
            if w and w in body:
                warns.append("第%d章《%s》剧情含禁用词「%s」" % (n, name, w))
        clue = next((l for l in block if l.startswith("- **线索**：")), "")
        if clue and not clue.startswith("- **线索**：（线："):
            warns.append("第%d章《%s》线索栏未以「（线：」起头" % (n, name))
        if n in act_ends and "幕末" not in suffix:
            errors.append("第%d章是幕末章，标题后应加「（幕末）」" % n)
        if n == vol_end and "终章" not in suffix:
            errors.append("第%d章是卷终章，标题后应加「（终章）」" % n)
        if n not in act_ends and n != vol_end and suffix:
            warns.append("第%d章《%s》带多余后缀「%s」" % (n, name, suffix))

    if lens:
        bad = [(c, k) for c, k in lens if k < pmin or k > pmax]
        if bad:
            warns.append("剧情字数不在 %d—%d：%s" % (pmin, pmax, "、".join("ch%d(%d字)" % x for x in bad)))
        ks = [k for _, k in lens]
        print("剧情字数：最少 %d／平均 %d／最多 %d（%d 章）" % (min(ks), sum(ks) // len(ks), max(ks), len(ks)))
    print("文件：%d 行，%d 字符" % (text.count("\n"), len(text)))
    for e in errors:
        print("ERROR:", e)
    for w in warns:
        print("WARN :", w)
    sys.exit(2 if errors else 0)


if __name__ == "__main__":
    main()
