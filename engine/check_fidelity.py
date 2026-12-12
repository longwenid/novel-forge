# -*- coding: utf-8 -*-
"""Novel Forge 章位表 ↔ 分幕稿 逐章机械对照（零模型额度，100% 配置驱动，支持 --json）。"""
import argparse
import io
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_loader import load_config  # noqa: E402
from ctx_lib import CHAPTER, Arch, codes  # noqa: E402

DATE = re.compile(r"(?:(\d{4})-)?(\d{1,2})-(\d{1,2})")
SENT = re.compile(r"[^。！？；…]*[。！？；…]")
SHI = re.compile(r"迫使|使得|使(?=[他她其人众])")


def read(path):
    with io.open(path, encoding="utf-8") as f:
        return f.read().replace("\r\n", "\n")


def arch_rows(path, start_year):
    lines = read(path).split("\n")
    start = next(i for i, l in enumerate(lines) if l.startswith("## 二") and "章位表" in l)
    end = next((i for i, l in enumerate(lines) if i > start and l.startswith("## ")), len(lines))
    rows, year, prev = {}, start_year, None
    for l in lines[start:end]:
        l = l.strip()
        if l.startswith("|"):
            c = [x.strip() for x in l.strip("|").split("|")]
            if len(c) >= 9 and c[0].isdigit():
                m = DATE.search(c[2])
                if m and m.group(1):
                    year = int(m.group(1))
                key = None
                if m:
                    key = (year, int(m.group(2)), int(m.group(3)))
                    if prev and key < prev:
                        year += 1
                        key = (year, key[1], key[2])
                    prev = key
                full = "%04d-%02d-%02d" % key if key else c[2]
                rows[int(c[0])] = (c, full, full[5:])
    return rows


def act_chapters(path, fields):
    lines = read(path).split("\n")
    starts = [
        (i, int(CHAPTER.match(l).group(1)), CHAPTER.match(l).group(2), CHAPTER.match(l).group(3) or "")
        for i, l in enumerate(lines)
        if CHAPTER.match(l)
    ]
    out = {}
    for i, n, name, suffix in starts:
        end = next((j for j in range(i + 1, len(lines)) if lines[j].startswith("### ") or lines[j].startswith("## ")), len(lines))
        fmap = {}
        for f in fields:
            hit = next((l for l in lines[i + 1:end] if l.startswith("- **%s**：" % f)), "")
            fmap[f] = hit.split("：", 1)[1].strip() if "：" in hit else ""
        out[n] = dict(name=name, suffix=suffix, f=fmap)
    return out


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Novel Forge 章位表 ↔ 分幕稿机械对照")
    ap.add_argument("--project", default=None)
    ap.add_argument("--volume", type=int, default=1)
    ap.add_argument("--arch", default=None)
    ap.add_argument("--parts", default=None)
    ap.add_argument("--lo", type=int, default=None, help="起始章号（默认取本卷章号区间起点；连续编号跨卷的书不从 1 起）")
    ap.add_argument("--hi", type=int, default=None)
    ap.add_argument("--start-year", type=int, default=None)
    ap.add_argument("--strict", action="store_true", help="将剧情超长句与迫使/使得也计入非零退出码")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    cfg = load_config(a.project)
    arch_path = Path(a.arch) if a.arch else cfg.volume_arch_path(a.volume)
    parts_dir = Path(a.parts) if a.parts else (cfg.volume_work_dir(a.volume) / "parts")
    start_year = a.start_year if a.start_year is not None else int(cfg.book.get("start_year", 2025))
    fields = cfg.style["outline_fields"]
    prefixes = cfg.style.get("clue_prefixes", "SCRU")
    max_sent = int(cfg.style.get("max_outline_sentence_chars", 40))

    rows = arch_rows(arch_path, start_year)
    # 章号区间以配置为准：连续编号跨卷的书（卷二 = 181—190）不能写死从 1 起算；total_ch 是「章数」不是末章号
    vol_lo, vol_hi = cfg.volume_chapter_range(a.volume)
    lo = a.lo if a.lo is not None else vol_lo
    hi = a.hi if a.hi is not None else (max(rows) if rows else vol_hi)

    chapters = {}
    for p in sorted(parts_dir.glob("act*.md")):
        if re.match(r"^act\d+\.md$", p.name):
            chapters.update(act_chapters(p, fields))

    todo = [n for n in range(lo, hi + 1) if n in chapters and n in rows]
    missing = [n for n in range(lo, hi + 1) if n not in chapters]
    stat = dict(章名=0, 日期=0, 在场=0, 线索=0, 钩子=0)
    long_total, shi_total, over_chaps, items = 0, 0, [], []

    for n in todo:
        c, full, md = rows[n]
        ch = chapters[n]
        notes = []
        if re.sub(r"（[^）]*）", "", ch["name"]) != re.sub(r"（[^）]*）", "", c[1]):
            notes.append("章名「%s」≠ 章位表「%s」" % (ch["name"], c[1]))
        if full not in ch["f"].get("时间地点", "") and md not in ch["f"].get("时间地点", ""):
            notes.append("时间地点未见日期 %s" % full)
        for tok in re.split(r"[、，,／/]", c[4]):
            tok = re.sub(r"(等|（.*?）|\(.*?\))", "", tok).strip()
            if len(tok) >= 2 and tok[:2] not in ch["f"].get("在场人物", ""):
                notes.append("章位表在场「%s」未见于在场人物栏" % tok)
        extra = sorted(codes(ch["f"].get("线索", ""), prefixes) - codes(c[6], prefixes))
        if extra:
            notes.append("线索栏超出章位表该行：%s" % "、".join(extra))
        hook = re.sub(r"[「」『』\s]", "", ch["f"].get("章末钩子", ""))
        ref = re.sub(r"[「」『』\s]", "", c[7])
        if ref[:5] and ref[:5] not in hook and hook[:5] not in ref:
            notes.append("钩子措辞与章位表不同")
        if notes:
            for k, kw in (("章名", "章名"), ("日期", "时间地点"), ("在场", "未见于在场"), ("线索", "超出章位表"), ("钩子", "钩子")):
                if any(kw in x for x in notes):
                    stat[k] += 1
            items.append("ch%d：%s" % (n, "；".join(notes)))
        plot = ch["f"].get("剧情", "")
        longs = [len(s.strip()) for s in SENT.findall(plot) if len(s.strip()) > max_sent]
        if longs:
            over_chaps.append((n, len(longs), max(longs)))
        long_total += len(longs)
        shi_total += len(SHI.findall(plot))

    structural_drift = bool(missing) or any(v > 0 for v in stat.values())
    clean = (not structural_drift) and long_total == 0 and shi_total == 0
    exit_code = 2 if (structural_drift or (a.strict and not clean)) else 0
    if a.json:
        print(json.dumps({
            "clean": clean,
            "structural_drift": structural_drift,
            "checked": len(todo),
            "missing": missing,
            "stat": stat,
            "long_total": long_total,
            "shi_total": shi_total,
            "over_chaps": over_chaps[:10],
            "items": items[:60],
        }, ensure_ascii=False, indent=1))
        sys.exit(exit_code)

    for it in items:
        print(it)
    print("\n范围 ch%d—ch%d：已有 %d 章，缺 %s" % (lo, hi, len(todo), missing or "无"))
    print("告警章数：%s" % stat)
    print("剧情单句超 %d 字：共 %d 句，分布在 %d 章" % (max_sent, long_total, len(over_chaps)))
    print("「迫使／使得」命中：%d 处" % shi_total)
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
