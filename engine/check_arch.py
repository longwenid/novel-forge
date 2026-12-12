# -*- coding: utf-8 -*-
"""Novel Forge 卷架构「二 章位表」机械校验（零模型额度，动态章数/幕末/配置化禁词）。"""
import argparse
import io
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_loader import load_config  # noqa: E402

DATE = re.compile(r"(?:(\d{4})-)?(\d{1,2})-(\d{1,2})")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Novel Forge 卷架构章位表机械校验")
    ap.add_argument("path")
    ap.add_argument("--project", default=None)
    ap.add_argument("--volume", type=int, default=1)
    ap.add_argument("--s", nargs=2, type=int, default=None, help="本卷 S 伏笔区间")
    ap.add_argument("--c", nargs=2, type=int, default=None, help="本卷 C 长线区间")
    ap.add_argument("--start-year", type=int, default=None)
    ap.add_argument("--chapters", type=int, default=None, help="覆盖本卷预期章数")
    a = ap.parse_args()

    cfg = load_config(a.project)
    banned = cfg.style.get("outline_banned") or []
    watch = cfg.style.get("arch_watch_words") or ["下称"]
    emin = int(cfg.style.get("arch_event_min", 60))
    emax = int(cfg.style.get("arch_event_max", 120))
    daily_kw = cfg.features.get("daily_marker", "日常")
    pov_kw = cfg.features.get("other_pov_marker", "他人视角")
    start_year = a.start_year if a.start_year is not None else int(cfg.book.get("start_year", 2025))
    total_ch = a.chapters if a.chapters is not None else cfg.volume_total_chapters(a.volume)
    # 连续编号跨卷的书（卷二 = 181—190）：章号从本卷区间起点起算，不写死 1；--chapters 给的是「章数」
    start_ch = cfg.volume_chapter_range(a.volume)[0]
    act_ends, vol_end = cfg.act_end_chapters(a.volume)
    if a.chapters is not None:
        vol_end = start_ch + total_ch - 1

    lines = io.open(a.path, encoding="utf-8").read().replace("\r\n", "\n").split("\n")
    heads = [(i, l) for i, l in enumerate(lines) if l.startswith("## ")]
    print("标题：", ["L%d %s" % (i + 1, l[3:28]) for i, l in heads])
    print("全文：%d 行，%d 字符" % (len(lines), len("\n".join(lines))))

    start = next((i for i, l in enumerate(lines) if l.startswith("## 二") and "章位表" in l), None)
    if start is None:
        print("ERROR: 找不到「## 二 章位表」")
        sys.exit(2)
    end = next((i for i, l in enumerate(lines) if i > start and l.startswith("## ")), len(lines))
    rows = []
    for i in range(start, end):
        l = lines[i].strip()
        if not l.startswith("|"):
            continue
        cells = [c.strip() for c in l.strip("|").split("|")]
        if len(cells) >= 9 and re.match(r"^\d+$", cells[0]):
            rows.append((i + 1, cells))

    errors = []
    nums = [int(c[0]) for _, c in rows]
    if nums != list(range(start_ch, start_ch + total_ch)):
        errors.append("章位表应恰 %d 行且章号 %d—%d 连续；实际 %d 行" % (total_ch, start_ch, start_ch + total_ch - 1, len(nums)))

    prev, year, flips = None, start_year, []
    marks, event_lens = [], []
    for _ln, c in rows:
        n_int = int(c[0])
        n, name, date, _place, _people, event, clue, hook, mark = (c + [""] * 9)[:9]
        if len(c) != 9:
            errors.append("第%s行 列数为 %d（应为 9）" % (n, len(c)))
        if n_int in act_ends and "幕末" not in name and "幕末" not in mark:
            errors.append("第%s章 缺「幕末」标记：%s" % (n, name))
        if n_int == vol_end and "终章" not in name and "终章" not in mark:
            errors.append("第%s章 缺「终章」标记：%s" % (n, name))
        m = DATE.search(date)
        if not m:
            errors.append("第%s章 日期无法解析：「%s」" % (n, date))
        else:
            if m.group(1):
                year = int(m.group(1))
            key = (year, int(m.group(2)), int(m.group(3)))
            if prev and key < prev:
                if not m.group(1):
                    year += 1
                    flips.append((n, year))
                    key = (year, key[1], key[2])
                if key < prev:
                    errors.append("第%s章 日期 %s 早于上一章 %s" % (n, key, prev))
            prev = key
        event_lens.append(len(event))
        if len(event) < emin or len(event) > emax:
            print("WARN : 第%s章「事件」%d 字（参考 %d—%d）" % (n, len(event), emin, emax))
        for w in banned:
            if w and w in event:
                print("WARN : 第%s章「事件」含禁用词「%s」" % (n, w))
        if not clue:
            print("WARN : 第%s章「线索」栏为空" % n)
        if not hook:
            print("WARN : 第%s章「章末钩子」为空" % n)
        marks.append(mark)

    print("首章日期 %s；末章日期 %s；跨年点：%s" % (rows[0][1][2] if rows else "—", rows[-1][1][2] if rows else "—", flips or "无"))
    if event_lens:
        print("「事件」字数：最少 %d／平均 %d／最多 %d" % (min(event_lens), sum(event_lens) // len(event_lens), max(event_lens)))
    print("标记：%s %d 章；%s %d 章" % (daily_kw, sum(daily_kw in m for m in marks), pov_kw, sum(pov_kw in m for m in marks)))

    body = "\n".join(c[6] for _, c in rows)
    for tag, rng in (("S", a.s), ("C", a.c)):
        if rng:
            lo, hi = rng
            found = sorted({int(x) for x in re.findall(r"%s(\d+)(?!\d)" % tag, body)})
            missing = [k for k in range(lo, hi + 1) if k not in found]
            print("%s%d—%d：缺 %s；区间外 %s" % (tag, lo, hi, missing or "无", [k for k in found if k < lo or k > hi] or "无"))
    text = "\n".join(lines)
    for kw in watch:
        if kw:
            print("全文关注词「%s」出现 %d 次" % (kw, text.count(kw)))
    for e in errors:
        print("ERROR:", e)
    sys.exit(2 if errors else 0)


if __name__ == "__main__":
    main()
