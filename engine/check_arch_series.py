# -*- coding: utf-8 -*-
"""Novel Forge 架构阶段全书对表 A—J（零模型额度，100% 配置驱动，支持动态幕/可选币制与机制）。"""
import argparse
import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_loader import cn_to_num, load_config, num_to_cn  # noqa: E402
from ctx_lib import Arch, Doc, codes, display_name, match_key, name_keys, split_names, table_rows  # noqa: E402
import check_series as cs  # noqa: E402
import ctx_integ  # noqa: E402

TAGS = "ABCDEFGHIJ"
ABSENT = ("信", "转述", "被提起", "远场", "不出场", "被说起")


def expand_nums(text):
    out = set()
    rest = re.sub(r"(\d+)\s*[—–\-]\s*(\d+)", lambda m: out.update(range(int(m.group(1)), int(m.group(2)) + 1)) or "", text)
    out |= {int(x) for x in re.findall(r"\d+", rest)}
    return out


def stated_chapters(cell, total):
    cell = cell.strip()
    notes = re.findall(r"[（(][^（）()]*[）)]", cell)
    if "除外" in cell or re.match(r"^除\s", cell) or (cell.startswith("全卷") and not notes and "（" not in cell):
        return set(range(1, total + 1)) - expand_nums(cell), set(), set()
    letters, others = set(), set()

    def _take(m):
        ns = expand_nums(m.group(1) + ("—" + m.group(2) if m.group(2) else ""))
        (letters if "信" in m.group(3) else others).update(ns)
        return ""

    body = re.sub(r"(\d+)(?:\s*[—–\-]\s*(\d+))?\s*[（(]([^（）()]*)[）)]\s*[、，,]?", _take, cell)
    body = re.sub(r"[（(][^（）()]*[）)]", "", body).strip("、，, ")
    if not body or body.startswith("—"):
        return set(), letters, others
    return expand_nums(body), letters, others


def fmt_chapters(ns):
    ns, out, i = sorted(ns), [], 0
    while i < len(ns):
        j = i
        while j + 1 < len(ns) and ns[j + 1] == ns[j] + 1:
            j += 1
        out.append("%d—%d" % (ns[i], ns[j]) if j > i else str(ns[i]))
        i = j + 1
    return "、".join(out)


def present_tokens(arch, cfg):
    group_re = re.compile(cfg.names.get("group_regex") or r"(众人|士兵|守卫)")
    roles = set(cfg.names.get("roles") or ())
    ign = set(cfg.names.get("ignore") or ())
    extra_g = set(cfg.names.get("extra_groups") or ())
    present = {}
    for n, r in arch.rows.items():
        for tok in split_names(r[4]):
            d = display_name(tok)
            note = re.search(r"[（(]([^（）()]*)[）)]", tok)
            if len(d) < 2 or group_re.search(d) or d in roles or d in ign or d in extra_g:
                continue
            if note and any(k in note.group(1) for k in ABSENT):
                continue
            present.setdefault(d, (set(), tok))[0].add(n)
    return present


def letter_tokens(arch, cfg):
    group_re = re.compile(cfg.names.get("group_regex") or r"(众人|士兵|守卫)")
    roles = set(cfg.names.get("roles") or ())
    ign = set(cfg.names.get("ignore") or ())
    extra_g = set(cfg.names.get("extra_groups") or ())
    letters = {}
    for n, r in arch.rows.items():
        for tok in split_names(r[4]):
            d = display_name(tok)
            note = re.search(r"[（(]([^（）()]*)[）)]", tok)
            if not d or group_re.search(d) or d in roles or d in ign or d in extra_g:
                continue
            if note and "信" in note.group(1):
                letters.setdefault(d, (set(), tok))[0].add(n)
    return letters


def arch_tables(arch):
    return {t[:3]: table_rows(b.split("\n")) for t, b in arch.doc.subsections(3, "线索账本") if re.match(r"\s*\d\.\d", t)}


def people_of(arch, cfg):
    ign = cfg.names.get("ignore")
    res = []
    for _t, b in arch.doc.subsections(3, "人物表"):
        for r in table_rows(b.split("\n")):
            if r and r[0] and not any(k in r[0] for k in ("姓名", "暂用名", "人物")):
                res.append((display_name(r[0]), name_keys(r[0], ign)))
    return res


def interface_of(arch, kw):
    tag = {"入场": "5.1", "离场": "5.2"}[kw]
    return "\n".join(b for t, b in arch.doc.subsections(3, "接口卡") if re.match(r"\s*%s" % re.escape(tag), t))


def run_arch_series(v, cfg):
    find = defaultdict(list)
    arch = Arch(v, cfg)
    if not arch.ok:
        sys.exit("找不到卷%s架构：%s" % (num_to_cn(v), arch.path))
    seams = Doc(cfg.path("series_seams"))
    prefixes = cfg.style.get("clue_prefixes", "SCRU")
    aliases = cfg.names.get("aliases")
    ign = cfg.names.get("ignore")
    total_ch = max(arch.rows) if arch.rows else cfg.volume_total_chapters(v)

    chapters_stub = {n: {"f": {"时间地点": r[2]}} for n, r in arch.rows.items()}
    yrs = ctx_integ.year_map(arch, chapters_stub, cfg.book.get("start_year", 2025))
    ad = {n: (yrs.get(n), ctx_integ.md_dates(r[2])) for n, r in arch.rows.items()}

    # B 章位日期单调性
    prev = None
    for n in sorted(ad):
        y, ds = ad[n]
        if not ds:
            find["B"].append("ch%d 章位表日期无法识别：%s" % (n, arch.rows[n][2]))
            continue
        y = y if y is not None else (prev[0] if prev else 0)
        if prev and (y, ds[0]) < prev:
            find["B"].append("ch%d 日期 %02d-%02d 早于上一章末日" % (n, ds[0][0], ds[0][1]))
        prev = (y, ds[-1])

    # C 线索账 ↔ 章位表
    agg = {}
    for n, r in arch.rows.items():
        for cid, vs in cs.parse_clues({"f": {"线索": r[6]}}, prefixes).items():
            for kind in vs:
                agg.setdefault(cid, {}).setdefault(kind, set()).add(n)
    tables = arch_tables(arch)
    px = re.escape(prefixes)
    for key, kinds in (("4.1", (("埋", 2), ("加强", 3), ("收", 4))), ("4.2", (("埋", 2), ("加强", 3)))):
        for r in tables.get(key, [])[1:]:
            if not (r and re.match(r"^[%s]\d+$" % px, r[0])):
                continue
            for kind, i in kinds:
                led = set(cs.nums(r[i])) if i < len(r) else set()
                got = agg.get(r[0], {}).get(kind, set())
                if led != got:
                    find["C"].append("架构四 %s「%s」%s章 %s ↔ 章位表 %s" % (key, r[0], kind, sorted(led) or "无", sorted(got) or "无"))

    # D & E 长线落点与回收卷章
    want_long = cs.seam_newlong(cfg)
    if want_long:
        row_codes = {n: codes(r[6], prefixes) for n, r in arch.rows.items()}
        for cid, w in sorted(want_long.items()):
            for kind in ("埋", "加强"):
                for vv, x, y in sorted(w[kind]):
                    if vv == v and not [n for n in range(x, y + 1) if cid in row_codes.get(n, set())]:
                        find["D"].append("串联总表 4.2：%s %s落在卷%s ch%d—%d，章位表未见" % (cid, kind, num_to_cn(v), x, y))
        for r in tables.get("4.2", [])[1:]:
            if not (r and re.match(r"^C\d+$", r[0])):
                continue
            cid = r[0]
            w = want_long.get(cid)
            if w is None:
                find["E"].append("架构 4.2「%s」在串联总表 4.2 未见" % cid)
                continue
            got = cs.vol_ranges(r[4]) if len(r) > 4 else set()
            aft = {k: {x for x in w[k] if x[0] > v} for k in ("加强", "收")}
            miss = [x for k in ("收", "加强") for x in aft[k] if not any(d[0] == x[0] and d[1] <= x[1] and x[2] <= d[2] for d in got)]
            if miss:
                find["E"].append("架构 4.2「%s」漏列后卷落点 %s" % (cid, sorted(miss)))

    # F 在场人物在架构三可检索
    ppl = people_of(arch, cfg)
    group_re = re.compile(cfg.names.get("group_regex") or r"(众人|士兵|守卫)")
    roles = set(cfg.names.get("roles") or ())
    extra_g = set(cfg.names.get("extra_groups") or ())
    miss_p = {}
    for n in sorted(arch.rows):
        for tok in split_names(arch.rows[n][4]):
            d = display_name(tok)
            if len(d) < 2 or group_re.search(d) or d in roles or d in ign or d in extra_g:
                continue
            if not any(match_key(tok, ks, aliases) for _nm, ks in ppl) and d not in miss_p:
                miss_p[d] = n
    for d, n in sorted(miss_p.items(), key=lambda x: x[1]):
        find["F"].append("章位表在场「%s」（首见 ch%d）在架构三人物表未见" % (d, n))

    # G 接口卡存在性检查
    if not interface_of(arch, "入场"):
        find["G"].append("架构五缺少「5.1 入场状态」")
    if not interface_of(arch, "离场"):
        find["G"].append("架构五缺少「5.2 离场状态」")

    # H 本卷禁写检查
    if seams.exists:
        line = ""
        for _t, b in seams.subsections(3, "卷际接缝"):
            m = re.search(r"卷\s*([〇零一二三四五六七八九十百\d]+)", _t)
            if m and cn_to_num(m.group(1)) == v:
                line = " ".join(l for l in b.split("\n") if "本卷禁写" in l)
        mine = arch.parts.get("本卷禁写", "")
        if line and "无" not in line and not mine:
            find["H"].append("架构〇缺少「本卷禁写」段")

    # I 幕间接缝检查（动态幕数，不再写死 18/36/54/72！）
    acts = arch.acts()
    expected_seams = {idx: hi for idx, _lo, hi in acts[:-1]}
    got_seams = []
    for t, b in arch.doc.subsections(3, "幕表"):
        m = re.search(r"接缝\s*(\d+)", t)
        if not m:
            continue
        k = int(m.group(1))
        got_seams.append(k)
        mm = re.search(r"ch\s*(\d+)\s*[→—\-–>]+\s*(?:ch\s*)?(\d+)", t + b[:60])
        if not mm:
            find["I"].append("接缝 %d 缺少 chA→B 标注" % k)
        elif k in expected_seams and (int(mm.group(1)) != expected_seams[k] or int(mm.group(2)) != expected_seams[k] + 1):
            find["I"].append("接缝 %d 标 ch%s→%s，应为 ch%d→%d" % (k, mm.group(1), mm.group(2), expected_seams[k], expected_seams[k] + 1))
    if expected_seams and sorted(got_seams) != sorted(expected_seams):
        find["I"].append("接缝编号为 %s，应为 %s" % (sorted(got_seams), sorted(expected_seams)))

    # J 人物表出场章 ↔ 章位表在场栏
    pres_map, ltr_map = present_tokens(arch, cfg), letter_tokens(arch, cfg)
    for t, b in arch.doc.subsections(3, "人物表"):
        if not re.match(r"\s*3\.[12]", t):
            continue
        for r in table_rows(b.split("\n")):
            if not r or len(r) < 5 or not r[0] or any(k in r[0] for k in ("姓名", "暂用名", "人物")):
                continue
            names = [p for p in re.split(r"[／/]", re.sub(r"[（(][^（）()]*[）)]", "", r[0])) if p.strip()]
            pres, ltr = set(), set()
            for nm in names:
                ks = name_keys(nm, ign)
                pres |= set().union(*(chs for chs, tok in pres_map.values() if match_key(tok, ks, aliases)))
                ltr |= set().union(*(chs for chs, tok in ltr_map.values() if match_key(tok, ks, aliases)))
            plain, ltr_st, _other = stated_chapters(r[-1], total_ch)
            more, miss = plain - pres - ltr, (pres - plain - ltr_st) | (ltr - ltr_st)
            if more or miss:
                parts = []
                if more:
                    parts.append("多列 %s" % fmt_chapters(more))
                if miss:
                    parts.append("漏列 %s" % fmt_chapters(miss))
                find["J"].append("人物表「%s」出场章：%s" % (r[0][:14], "；".join(parts)))

    return find


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Novel Forge 架构阶段全书对表 A—J")
    ap.add_argument("--project", default=None)
    ap.add_argument("--volume", type=int, required=True)
    a = ap.parse_args()
    cfg = load_config(a.project)
    find = run_arch_series(a.volume, cfg)
    print("第%s卷架构对总纲串联总表：%s" % (num_to_cn(a.volume), "；".join("%s %d" % (t, len(find[t])) for t in TAGS)))
    for t in TAGS:
        for x in find[t]:
            print("  [%s] %s" % (t, x))
    if any(find.get(t) for t in TAGS):
        sys.exit(2)


if __name__ == "__main__":
    main()
