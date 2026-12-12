# -*- coding: utf-8 -*-
"""Novel Forge 结构层 ★ 分诊（零模型额度，100% 配置驱动）：按设计性存放关键词滤除误报，输出真问题清单。"""
import argparse
import io
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_loader import load_config, num_to_cn  # noqa: E402
from ctx_lib import Outline  # noqa: E402
from apply_fixes import guard_writable_out  # noqa: E402
from outline_clue_util import clue_chapters  # noqa: E402


def gaps(ns, lo, hi):
    pts = [lo] + sorted(set(ns)) + [hi]
    best, span = 0, None
    for a, b in zip(pts, pts[1:]):
        if b - a > best:
            best, span = b - a, (a, b)
    return best, span


def run(v, cfg, out):
    o = Outline(v, cfg)
    vcn = num_to_cn(v)
    if not o.ok or not o.chapters:
        out.append("── 卷%s：细纲不可读" % vcn)
        return
    chapters = o.chapters
    maxch = max(chapters)
    fields = cfg.style["outline_fields"]
    lines_chars = cfg.style.get("line_codes", "〇甲乙丙丁戊己庚辛壬")
    park = cfg.qc.get("park_keywords") or []
    char_gap = int(cfg.qc.get("char_gap_threshold", 25))
    new_max = int(cfg.qc.get("new_named_per_ch_max", 2))
    clue_alert = int(cfg.qc.get("clue_gap_alert", 60))
    line_gap = int(cfg.qc.get("line_gap_threshold", 25))

    parked1, real1, obs1 = [], [], []
    for row in o.people:
        name = (row[0] or "").strip()
        if not name or name == "姓名":
            continue
        desc = " ".join((x or "") for x in row[1:] if isinstance(x, str))
        cands = [name] + (name.split("·")[1:] if "·" in name else []) + ([name[:2]] if len(name) >= 4 else [])
        cands = [t for t in cands if len(t) >= 2]
        occ = sorted({
            n for n, c in chapters.items()
            if any(t in "｜".join(c["f"].get(k, "") for k in fields) or t in c.get("names", []) for t in cands)
        })
        if not occ:
            continue
        best, span = gaps(occ, 0, maxch)
        last = occ[-1]
        if any(m in desc for m in park):
            if best >= char_gap or last <= maxch - 5:
                parked1.append(name)
            continue
        if best >= char_gap:
            real1.append("%s：最长消失 %d 章（ch%s—ch%s），出场 %d 次" % (name, best, span[0], span[1], len(occ)))
        if last <= maxch - 5:
            obs1.append("%s：末见 ch%d，其后 %d 章" % (name, last, maxch - last))
    out.append("── 卷%s ①角色：" % vcn)
    out.append("  设计性存放：%d 人；弧线收束观察级：%d 人" % (len(parked1), len(obs1)))
    for x in real1:
        out.append("  ★真 " + x)

    dens = {}
    for row in o.people:
        m = re.search(r"ch\s*(\d+)", row[2] if len(row) > 2 else "")
        if m:
            dens[int(m.group(1))] = dens.get(int(m.group(1)), 0) + 1
    bad = {k: n for k, n in sorted(dens.items()) if n > new_max and k != 1}
    if bad:
        out.append("── 卷%s ②新具名密度（豁免开篇 ch1）：" % vcn)
        for k, n in bad.items():
            out.append("  ★真 ch%d=%d 人" % (k, n))

    rows = []
    for code, rowtext in (o.clues or {}).items():
        ns = clue_chapters(rowtext)  # 兼容 chN 记法与多卷裸数字列（共用 outline_clue_util）
        if len(ns) >= 2 and ns[-1] - ns[0] >= clue_alert:
            rows.append((ns[-1] - ns[0], code, ns, len(set(ns))))
    rows.sort(reverse=True)
    if rows:
        out.append("── 卷%s ③伏笔兑现 ≥%d 章（共 %d 条）：" % (vcn, clue_alert, len(rows)))
        for dist, code, ns, touch in rows:
            tag = "★真" if touch <= 2 else "·　"
            note = "一次未碰" if touch <= 2 else "回碰 %d 次" % (touch - 2)
            out.append("  %s %s：埋 ch%d → 收 ch%d（跨 %d，%s）" % (tag, code, ns[0], ns[-1], dist, note))

    linech = {}
    for n, c in chapters.items():
        seg = " ".join(re.findall(r"（线：([^）]*)）", c["f"].get("线索", "")))
        for k in set(re.findall("[%s]" % re.escape(lines_chars), seg)):
            linech.setdefault(k, []).append(n)
    out.append("── 卷%s ④分线断档 ≥%d：" % (vcn, line_gap))
    any4 = False
    for k in sorted(linech):
        ns = sorted(set(linech[k]))
        best, span = gaps(ns, 0, maxch)
        if best >= line_gap:
            out.append("  ★真 线%s：连续 %d 章无推进（ch%s—ch%s），全程 %d 章" % (k, best, span[0], span[1], len(ns)))
            any4 = True
    if not any4:
        out.append("  无")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Novel Forge 结构层 ★ 分诊")
    ap.add_argument("--project", default=None)
    ap.add_argument("--volume", nargs="+", type=int, default=None)
    ap.add_argument("--out", default=None, help="输出清单路径（默认写 reports_dir/outline-triage.txt）")
    a = ap.parse_args()

    cfg = load_config(a.project)
    vols = a.volume if a.volume else list(range(1, cfg.volume_count() + 1))
    out = []
    for v in vols:
        run(v, cfg, out)
    text = "\n".join(out) + "\n"
    out_path = guard_writable_out(cfg, a.out) if a.out else (cfg.path("reports_dir") / "outline-triage.txt")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    io.open(out_path, "w", encoding="utf-8", newline="\n").write(text)
    print("真问题条目：%d（全文 → %s）" % (text.count("★真"), cfg.rel_posix(out_path)))
    for seg in out:
        if seg.startswith("──") or seg.startswith("  设计性存放"):
            print(seg)


if __name__ == "__main__":
    main()
