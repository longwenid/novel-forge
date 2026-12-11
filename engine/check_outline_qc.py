# -*- coding: utf-8 -*-
"""Novel Forge 卷纲结构层质检（零模型额度，100% 配置驱动）：
①角色下落与出场间隔 ②新具名密度 ③伏笔兑现间隔与中途回碰
④分线推进断档 ⑤幕内节奏曲线 ⑥金额流水（按配置币制） ⑦章名查重。
"""
import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_loader import load_config, num_to_cn  # noqa: E402
from ctx_lib import Outline  # noqa: E402
from outline_clue_util import clue_chapters  # noqa: E402


def nums_in(text):
    """线索行 → 章号列表：兼容 chN 记法与多卷裸数字列（共用 outline_clue_util）。"""
    return clue_chapters(text)


def linecodes(field, lines_chars):
    seg = " ".join(re.findall(r"（线：([^）]*)）", field or ""))
    return set(re.findall("[%s]" % re.escape(lines_chars), seg)), ("常" in seg), ("视" in seg)


def chapter_text(c, fields):
    return "｜".join(c["f"].get(k, "") for k in fields)


def gaps(sorted_ns, lo, hi):
    pts = [lo] + sorted(sorted_ns) + [hi]
    best, span = 0, None
    for a, b in zip(pts, pts[1:]):
        if b - a > best:
            best, span = b - a, (a, b)
    return best, span


def run(v, cfg):
    o = Outline(v, cfg)
    vcn = num_to_cn(v)
    if not o.ok or not o.chapters:
        print("卷%s：细纲不可读或为空，跳过" % vcn)
        return
    chapters = o.chapters
    maxch = max(chapters)
    fields = cfg.style["outline_fields"]
    lines_chars = cfg.style.get("line_codes", "〇甲乙丙丁戊己庚辛壬")
    char_gap = int(cfg.qc.get("char_gap_threshold", 25))
    new_max = int(cfg.qc.get("new_named_per_ch_max", 2))
    clue_alert = int(cfg.qc.get("clue_gap_alert", 60))
    clue_obs = int(cfg.qc.get("clue_gap_observe", 40))
    line_gap = int(cfg.qc.get("line_gap_threshold", 25))
    flat_gap = int(cfg.qc.get("act_flat_gap", 9))

    print("======== 卷%s（%d 章）========" % (vcn, len(chapters)))

    print("① 角色出场（★间隔≥%d 或 末5章前消失；·观察）" % char_gap)
    seen_any = False
    for row in o.people:
        name = (row[0] or "").strip()
        if not name or name == "姓名":
            continue
        cands = [name] + (name.split("·")[1:] if "·" in name else []) + ([name[:2]] if len(name) >= 4 else [])
        occ = sorted({n for n, c in chapters.items() if any(t in chapter_text(c, fields) or t in c.get("names", []) for t in cands if len(t) >= 2)})
        if not occ:
            print("  · %s：全卷未检索到出场（表列首现 %s）" % (name, row[2] if len(row) > 2 else "?"))
            seen_any = True
            continue
        last = occ[-1]
        best, span = gaps(occ, 0, maxch)
        if best >= char_gap:
            print("  ★ %s：最长消失 %d 章（ch%s—ch%s），出场 %d 次" % (name, best, span[0], span[1], len(occ)))
            seen_any = True
        if last <= maxch - 5:
            print("  · %s：末见 ch%d（其后 %d 章未现）" % (name, last, maxch - last))
            seen_any = True
    if not seen_any:
        print("  无")

    dens = {}
    for row in o.people:
        m = re.search(r"ch\s*(\d+)", row[2] if len(row) > 2 else "")
        if m:
            dens[int(m.group(1))] = dens.get(int(m.group(1)), 0) + 1
    bad = {k: n for k, n in sorted(dens.items()) if n > new_max and k != 1}  # 开篇章豁免，与分诊口径一致
    print("② 新具名密度（开篇章豁免）：" + ("★ " + "、".join("ch%d=%d人" % (k, n) for k, n in bad.items()) + "（阈值 ≤%d/章）" % new_max if bad else "无超标"))

    rows = []
    for code, rowtext in (o.clues or {}).items():
        ns = nums_in(rowtext)
        if len(ns) >= 2:
            rows.append((ns[-1] - ns[0], code, ns))
    rows.sort(reverse=True)
    shown = 0
    print("③ 伏笔兑现间隔（★≥%d；·≥%d）" % (clue_alert, clue_obs))
    for dist, code, ns in rows:
        if dist < clue_obs or shown >= 8:
            break
        tag = "★" if dist >= clue_alert else "·"
        touch = len(set(ns))
        note = "一次未碰" if touch <= 2 else "中途回碰 %d 次" % (touch - 2)
        print("  %s %s：埋 ch%d → 收 ch%d（跨 %d 章，%s）" % (tag, code, ns[0], ns[-1], dist, note))
        shown += 1
    if shown == 0:
        print("  无超阈长间隔")

    linech = {}
    for n, c in chapters.items():
        codes_, _, _ = linecodes(c["f"].get("线索", ""), lines_chars)
        for k in codes_:
            linech.setdefault(k, []).append(n)
    print("④ 分线推进（★断档≥%d）" % line_gap)
    any_bad = False
    for k in sorted(linech):
        ns = sorted(set(linech[k]))
        best, span = gaps(ns, 0, maxch)
        if best >= line_gap:
            print("  ★ 线%s：连续 %d 章无推进（ch%s—ch%s），全程 %d 章" % (k, best, span[0], span[1], len(ns)))
            any_bad = True
    if not any_bad:
        print("  无断档（" + ("、".join(k + "×" + str(len(ns)) for k, ns in sorted(linech.items())) or "未标分线码") + "）")

    print("⑤ 幕内节奏（·主推堆后 1/3 或连续 %d 章无主推/日常）" % flat_gap)
    any_note = False
    for a_idx, meta in sorted(o.acts.items()):
        lo, hi = meta["lo"], meta["hi"]
        ns = [n for n in range(lo, hi + 1) if n in chapters]
        push = [n for n in ns if "●" in chapters[n]["f"].get("线索", "")]
        calm = [n for n in ns if linecodes(chapters[n]["f"].get("线索", ""), lines_chars)[1]]
        best, span = gaps(push + calm, lo - 1, hi + 1)
        if best >= flat_gap:
            print("  · 第%d幕：连续 %d 章无主推/日常（ch%s—ch%s）" % (a_idx, best, span[0], span[1]))
            any_note = True
        third = lo + (hi - lo) * 2 // 3
        if push and all(p >= third for p in push):
            print("  · 第%d幕：主推全部落在后 1/3（%s）" % (a_idx, "、".join(str(p) for p in push)))
            any_note = True
    if not any_note:
        print("  无")

    currencies = cfg.style.get("currency_units") or ["元"]
    primary_cur = cfg.style.get("primary_currency", currencies[0])
    pat = re.compile(r"(\d[\d,，]*|[一二三四五六七八九十百千两]+)\s*(%s)" % "|".join(re.escape(u) for u in currencies))
    money = {}
    for n, c in sorted(chapters.items()):
        text = c["f"].get("剧情", "") + c["f"].get("人物状态", "")
        found = ["%s%s" % (m.group(1), m.group(2)) for m in pat.finditer(text)]
        if found:
            money[n] = found
    if money:
        total_prim = 0
        for found in money.values():
            for x in found:
                if x.endswith(primary_cur):
                    num_s = x[:-len(primary_cur)].replace(",", "").replace("，", "")
                    if num_s.isdigit():
                        total_prim += int(num_s)
        print("⑥ 金额流水：涉及 %d 章；主币「%s」数字合计 %s（人工对架构收支表）" % (len(money), primary_cur, "{:,}".format(total_prim)))
    else:
        print("⑥ 金额流水：无")

    names = {}
    for n, c in chapters.items():
        names.setdefault(c["name"], []).append(n)
    dups = {k: v for k, v in names.items() if len(v) > 1}
    longs = [(n, c["name"]) for n, c in chapters.items() if len(c["name"]) > 14]
    if dups or longs:
        if dups:
            print("⑦ 章名重复：" + "、".join(k + "（ch" + "、ch".join(str(x) for x in v) + "）" for k, v in dups.items()))
        for n, k in longs:
            print("⑦ 章名偏长（ch%d）：%s" % (n, k))
    else:
        print("⑦ 章名：无重复、无超长")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Novel Forge 卷纲结构层质检")
    ap.add_argument("--project", default=None)
    ap.add_argument("--volume", nargs="+", type=int, required=True)
    a = ap.parse_args()
    cfg = load_config(a.project)
    for v in a.volume:
        run(v, cfg)


if __name__ == "__main__":
    main()
