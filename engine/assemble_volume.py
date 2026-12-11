# -*- coding: utf-8 -*-
"""Novel Forge 卷细纲拼装与结构门（零模型额度，100% 配置驱动，支持动态幕数/章数）。"""
import argparse
import io
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from apply_fixes import is_readonly_authority  # noqa: E402
from config_loader import load_config, num_to_cn  # noqa: E402
from ctx_lib import CHAPTER, Arch  # noqa: E402

ACT_TITLE = re.compile(r"^#\s*第\s*(\S+?)\s*幕[「『\"“](.+?)[」』\"”]")


def read(path):
    with io.open(path, encoding="utf-8") as f:
        return f.read().replace("\r\n", "\n")


def split_act(text):
    lines = text.split("\n")
    cut = next((i for i, l in enumerate(lines) if l.startswith("## 撰写备注")), len(lines))
    body, notes = lines[:cut], lines[cut:]
    title = next((l for l in body if l.startswith("# ")), "")
    m = ACT_TITLE.match(title)
    name = m.group(2) if m else "（幕名缺失）"
    first = next((i for i, l in enumerate(body) if CHAPTER.match(l)), None)
    if first is None:
        raise SystemExit("分幕稿没有任何「### 第 N 章《…》」章节行")
    while body and not body[-1].strip():
        body.pop()
    return name, "\n".join(body[first:]).strip("\n"), "\n".join(notes).strip("\n")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Novel Forge 卷细纲拼装与结构校验")
    ap.add_argument("--project", default=None)
    ap.add_argument("--volume", type=int, required=True)
    ap.add_argument("--preamble")
    ap.add_argument("--acts")
    ap.add_argument("--appendix")
    ap.add_argument("--out")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--parts-dir")
    a = ap.parse_args()

    cfg = load_config(a.project)
    n = a.volume
    base = cfg.volume_work_dir(n)
    parts = Path(a.parts_dir) if a.parts_dir else (base / "parts")
    if a.parts_dir:
        a.dry_run = True

    arch = Arch(n, cfg)
    act_defs = arch.acts() if arch.ok else cfg.volume_acts(n)
    total_ch = act_defs[-1][2] if act_defs else cfg.volume_total_chapters(n)
    fields = cfg.style["outline_fields"]
    banned = cfg.style.get("outline_banned") or []
    pmin = int(cfg.style.get("outline_plot_min", 250))
    pmax = int(cfg.style.get("outline_plot_max", 500))

    acts_md = {}
    if a.acts and Path(a.acts).exists():
        cur = None
        for line in read(a.acts).split("\n"):
            m = re.match(r"^<!--\s*act\s*(\d+)\s*-->\s*$", line)
            if m:
                cur = int(m.group(1))
                acts_md[cur] = []
            elif cur is not None:
                acts_md[cur].append(line)
        acts_md = {k: "\n".join(v).strip("\n") for k, v in acts_md.items()}

    pieces, all_notes, errors = [], [], []
    if a.preamble and Path(a.preamble).exists():
        pieces.append(read(a.preamble).strip("\n"))
    chapters = []
    for m, lo, hi in act_defs:
        path = parts / ("act%d.md" % m)
        if not path.exists():
            errors.append("缺分幕稿：%s" % path)
            continue
        name, body, notes = split_act(read(path))
        pieces.append("## 第%s幕「%s」（第 %d—%d 章）\n\n%s\n\n%s" % (
            num_to_cn(m), name, lo, hi, acts_md.get(m, "（幕信息待补）").strip("\n"), body))
        if notes:
            all_notes.append("## 第%d 幕撰写备注（照录自 parts/act%d.md）\n\n%s" % (m, m, notes))
        found = [int(CHAPTER.match(l).group(1)) for l in body.split("\n") if CHAPTER.match(l)]
        chapters.append((m, lo, hi, found))
    if a.appendix and Path(a.appendix).exists():
        pieces.append(read(a.appendix).strip("\n"))
    text = "\n\n".join(pieces) + "\n"

    for m, lo, hi, found in chapters:
        if found != list(range(lo, hi + 1)):
            errors.append("第%d幕章号应为 %d—%d 连续，实际 %s" % (m, lo, hi, found))
    lines = text.split("\n")
    starts = [(i, int(CHAPTER.match(l).group(1)), CHAPTER.match(l).group(2)) for i, l in enumerate(lines) if CHAPTER.match(l)]
    # 期望章号以本卷首章号（幕表起点）起算，兼容跨卷连续编号书籍（如卷二为 821—1000）
    want = list(range(act_defs[0][1], total_ch + 1)) if act_defs else list(range(1, total_ch + 1))
    if [c for _, c, _ in starts] != want:
        errors.append("合并稿章号应为 %d—%d 连续，实际共 %d 章" % (want[0] if want else 1, total_ch, len(starts)))

    warns, lengths = [], []
    for i, num, title in starts:
        end = next((j for j in range(i + 1, len(lines)) if lines[j].startswith("### ") or lines[j].startswith("## ")), len(lines))
        block = lines[i + 1:end]
        for f in fields:
            hits = [l for l in block if l.startswith("- **%s**：" % f)]
            if len(hits) != 1:
                errors.append("第%d章《%s》字段「%s」出现 %d 次" % (num, title, f, len(hits)))
        plot = next((l for l in block if l.startswith("- **剧情**：")), "")
        body = plot.split("：", 1)[1] if "：" in plot else ""
        lengths.append((num, len(body.strip())))
        for w in banned:
            if w and w in body:
                warns.append("第%d章《%s》剧情含禁用词「%s」" % (num, title, w))
    if lengths:
        bad = [(c, k) for c, k in lengths if k < pmin or k > pmax]
        if bad:
            warns.append("剧情字数不在 %d—%d 的章：%s" % (pmin, pmax, "、".join("ch%d(%d字)" % (c, k) for c, k in bad)))
    missing_acts = [m for m, _, _ in act_defs if m not in acts_md]
    if missing_acts:
        warns.append("幕信息缺少 act %s 段" % "、".join(map(str, missing_acts)))
    if not a.appendix or not Path(a.appendix).exists():
        warns.append("未提供附录文件")

    if not a.dry_run and not errors:
        out_path = Path(a.out) if a.out else cfg.volume_outline_path(n)
        if not out_path.is_absolute():
            out_path = cfg.root / out_path
        if is_readonly_authority(cfg, out_path):  # --out 不得直写权威只读文件
            sys.exit("拒绝写出：%s 命中权威只读红线（总纲/串联总表/口径裁定/参照包），请改用其他 --out 路径" % cfg.rel_posix(out_path))
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text, encoding="utf-8", newline="\n")
        notes_path = base / "整合素材_撰写备注.md"
        notes_path.parent.mkdir(parents=True, exist_ok=True)
        notes_path.write_text("\n\n".join(all_notes) + ("\n" if all_notes else ""), encoding="utf-8", newline="\n")
        print("written:", cfg.rel_posix(out_path), "| lines:", text.count("\n"), "| chars:", len(text))
        print("notes :", cfg.rel_posix(notes_path))
    for e in errors:
        print("ERROR:", e)
    for w in warns:
        print("WARN :", w)
    if lengths:
        ks = [k for _, k in lengths]
        print("剧情字数：最少 %d／平均 %d／最多 %d（%d 章）" % (min(ks), sum(ks) // len(ks), max(ks), len(ks)))
    sys.exit(2 if errors else 0)


if __name__ == "__main__":
    main()
