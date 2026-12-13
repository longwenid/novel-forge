# -*- coding: utf-8 -*-
"""Novel Forge 架构师预装包与架构复核包（零模型额度，100% 配置驱动）。

按标题/表行动态提取总纲与串联总表相关节，不再依赖硬编码行号；
自动生成按字符上限切分的分段读法提示，适配任意卷数与幕数。
"""
import glob
import io
import os
import re
import sys
from pathlib import Path

from config_loader import cn_to_num, num_to_cn
from ctx_lib import Arch, Doc, table_rows

PH = "{{读法}}"


def out(*xs):
    sys.stdout.reconfigure(encoding="utf-8")
    print(*xs)


def body_of(doc, level, *keys):
    t = doc.section_optional(level, *keys)
    return t.split("\n", 1)[1].strip("\n") if t.startswith("#") and "\n" in t else t


def pick_any(doc, *keys):
    if not doc.exists:
        return ""
    hits = [h for h in doc.heads if all(k in h[2].replace(" ", "") for k in keys)]
    if len(hits) != 1:
        return ""
    i, lv = hits[0][0], hits[0][1]
    j = next((h[0] for h in doc.heads if h[0] > i and h[1] <= lv), len(doc.lines))
    return "\n".join(doc.lines[i:j]).strip("\n")


def blocks_level2(doc, drop=("证据索引", "修订说明")):
    if not doc.exists:
        return ""
    res = []
    for i, lv, t in doc.heads:
        if lv != 2 or any(d in t for d in drop):
            continue
        j = next((h[0] for h in doc.heads if h[0] > i and h[1] <= 2), len(doc.lines))
        res.append("\n".join(doc.lines[i:j]).strip("\n"))
    return "\n\n".join(res)


def volume_row_in_master(ol, volume):
    """在总纲里按「第N卷」或「卷N」定位该卷行，替代脆弱的硬编码行号。"""
    if not ol.exists:
        return ""
    vcn = num_to_cn(volume)
    pat = re.compile(r"^\|\s*\**(?:第\s*(?:%s|%d)\s*卷|卷\s*(?:%s|%d))\**" % (re.escape(vcn), volume, re.escape(vcn), volume))
    return next((l for l in ol.lines if pat.match(l)), "")


def volume_years(row, default_year=2025):
    m = re.search(r"(\d{4})\s*[—–\-~]\s*(\d{4})\s*年?", row or "")
    if m:
        return int(m.group(1)), int(m.group(2))
    m1 = re.search(r"(\d{4})\s*年?", row or "")
    if m1:
        y = int(m1.group(1))
        return y, y
    return default_year, default_year


def master_core_sections(ol):
    """动态摘取总纲的核心定位、成长/晋升落点与分卷规划三类核心节。"""
    if not ol.exists:
        return ""
    wanted = ("核心定位", "世界观", "成长", "晋升", "分卷", "卷表", "核心规则")
    parts = []
    for i, lv, title in ol.heads:
        if lv == 2 and any(k in title for k in wanted):
            j = next((h[0] for h in ol.heads if h[0] > i and h[1] <= 2), len(ol.lines))
            parts.append("\n".join(ol.lines[i:j]).strip("\n"))
    return "\n\n".join(parts) if parts else "\n".join(ol.lines[:120]).strip("\n")


def digest_from_packet(cfg, volume):
    pk = Doc(cfg.path("packet"))
    if not pk.exists:
        return ""
    vcn = num_to_cn(volume)
    pat = re.compile(r"^\*\*卷\s*(?:%s|%d)[《「]" % (re.escape(vcn), volume))
    ls = pk.lines
    start = next((i for i, l in enumerate(ls) if pat.match(l)), None)
    if start is None:
        return ""
    end = next(
        (i for i in range(start + 1, len(ls)) if re.match(r"^\*\*卷.+[《「]", ls[i]) or ls[i].startswith("### ")),
        len(ls),
    )
    while end > start and not ls[end - 1].strip():
        end -= 1
    return "\n".join(ls[start:end])


def ranges_from_seams(cfg, volume):
    doc = Doc(cfg.path("series_seams"))
    s_rng, c_rng, us = "", "", []
    if not doc.exists:
        return s_rng, c_rng, us
    vcn = num_to_cn(volume)
    try:
        a, b = doc.span(3, "短伏笔")
        for r in table_rows(doc.lines[a:b]):
            if r and cn_to_num(r[0].replace("卷", "").replace("第", "")) == volume:
                s_rng = r[1] if len(r) > 1 else ""
                m = re.search(r"C(\d+)\s*[—–-]\s*C?(\d+)", " ".join(r[2:]))
                c_rng = "C%s—C%s" % (m.group(1), m.group(2)) if m else ""
    except KeyError:
        pass
    if cfg.special_ledger_enabled():
        sl = cfg.special_ledger_cfg()
        sec_name = sl.get("seams_section", "核心机制总账")
        px = re.escape(sl.get("clue_prefix", "U"))
        try:
            a, b = doc.span(2, sec_name)
            for r in table_rows(doc.lines[a:b]):
                if len(r) >= 4 and re.match(r"^%s\d+$" % px, r[0]) and cn_to_num(r[1].replace("卷", "")) == volume:
                    us.append("%s（%s）" % (r[0], re.split(r"[（(]", r[2])[0].strip()))
        except KeyError:
            pass
    return s_rng, c_rng, us


def ruling_for_volume(cfg, volume):
    doc = Doc(cfg.path("ruling"))
    if not doc.exists:
        return ""
    rows_ = [r for r in table_rows(doc.lines) if r]
    if len(rows_) < 2:
        return ""
    vcn = num_to_cn(volume)
    pat = r"卷\s*%s|第%s卷|卷\s*%d|后卷|续卷|各卷|全书" % (re.escape(vcn), re.escape(vcn), volume)
    hit = [r for r in rows_[1:] if re.match(r"^[A-Z]-", r[0]) and re.search(pat, " ".join(r))]
    if not hit:
        return ""
    header = rows_[0]
    return (
        "| " + " | ".join(header) + " |\n"
        + "|" + "---|" * len(header) + "\n"
        + "\n".join("| " + " | ".join(r) + " |" for r in hit)
    )


def seam_subsections_for(seams, volume, include_prev=False, include_next=False):
    mine = ""
    for idx, (title, b) in enumerate(seams.subsections(3, "卷际接缝")):
        m = re.search(r"卷\s*([〇零一二三四五六七八九十百\d]+)", title)
        v = cn_to_num(m.group(1)) if m else idx + 1
        if v == volume:
            mine = b
        elif include_prev and v == volume - 1:
            keep = [r for r in table_rows(b.split("\n")) if r and r[0][:1] in ("⑦", "⑧")]
            if keep:
                mine += "\n\n### 上一卷离场状态与交接钩子（＝本卷 5.1 入场）\n\n| 栏 | 内容 |\n| --- | --- |\n" + "\n".join(
                    "| " + " | ".join(r) + " |" for r in keep
                )
        elif include_next and v == volume + 1:
            keep = [r for r in table_rows(b.split("\n")) if r and r[0][:1] == "④"]
            if keep:
                mine += "\n\n### 下一卷入场状态（＝本卷离场）\n\n| 栏 | 内容 |\n| --- | --- |\n" + "\n".join(
                    "| " + " | ".join(r) + " |" for r in keep
                )
    return mine


def read_guide(text, starts, chunk_chars=36000):
    lines = text.split("\n")
    cum, acc = [], 0
    for l in lines:
        cum.append(acc)
        acc += len(l) + 1
    cum.append(acc)
    k = max(1, -(-acc // chunk_chars))
    cuts = [0]
    for j in range(1, k):
        tgt = acc * j // k
        near = [s - 1 for s in starts if abs(cum[s - 1] - tgt) <= chunk_chars // 4]
        if near:
            cuts.append(min(near, key=lambda i: abs(cum[i] - tgt)))
    cuts = sorted(set(cuts))
    while True:
        big = next(((a, b) for a, b in zip(cuts, cuts[1:] + [len(lines)]) if cum[b] - cum[a] > chunk_chars and b - a > 1), None)
        if not big:
            break
        a, b = big
        mid = (cum[a] + cum[b]) // 2
        cuts = sorted(
            set(cuts) | {min(range(a + 1, b), key=lambda i: abs(cum[i] - mid) + (chunk_chars // 4 if lines[i].startswith("|") else 0))}
        )
    if len(cuts) == 1:
        return "> 本包共 %d 行、约 %d 字符，一次读完。" % (len(lines) - 1, acc)
    segs = ["第 %d 段 StartLine=%d, EndLine=%d" % (i + 1, a + 1, b) for i, (a, b) in enumerate(zip(cuts, cuts[1:] + [len(lines)]))]
    return (
        "> 本包共 %d 行、约 %d 字符，分 %d 段读（每段只读一次；回看某块按上表起始行切片读取）：%s。"
        % (len(lines) - 1, acc, len(cuts), "；".join(segs))
    )


def pack(title, notes, blocks, tail="", chunk_chars=36000):
    parts = ["## %s\n\n%s" % (t, b) for t, b in blocks]
    starts, pos = [], len(notes) + len(blocks) + 7
    for p in parts:
        starts.append(pos)
        pos += p.count("\n") + 2
    head = (
        [title]
        + list(notes)
        + ["", "| 块 | 字符 | 起始行 |", "| --- | --- | --- |"]
        + ["| %s | %d | %d |" % (t[:44], len(b), s) for (t, b), s in zip(blocks, starts)]
        + [PH]
    )
    text = "\n".join(head) + "\n\n" + "\n\n".join(parts) + ("\n\n" + tail if tail else "") + "\n"
    return text.replace(PH, read_guide(text, starts, chunk_chars), 1)


def guide_of(text, blocks=()):
    return next((l[2:] for l in text.split("\n")[:max(80, len(blocks) + 12)] if l.startswith("> 本包共")), "")


def skeleton(cfg, prev):
    if prev < 1:
        return ""
    arch = Arch(prev, cfg)
    if not arch.ok:
        return ""
    res = ["#" * h[1] + " " + h[2] for h in arch.doc.heads]
    if arch.sec.get("〇"):
        res.append("【〇 全文】\n" + arch.sec["〇"].split("\n", 1)[-1].strip("\n"))
    rows = [r for _, r in sorted(arch.rows.items())][:4]
    if rows:
        res.append(
            "【二 章位表 表头与前 4 行】\n"
            + "| 章 | 章名（暂定） | 日期 | 地点 | 在场人物 | 事件 | 线索 | 章末钩子 | 标记 |\n"
            + "| --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
            + "\n".join("| " + " | ".join(r) + " |" for r in rows)
        )
    for key in ("人物表", "线索账本"):
        for title, b in arch.doc.subsections(3, key):
            res.append("【" + title + "｜表头与首行】\n" + "\n".join(l for l in b.split("\n") if l.strip())[:420])
    if arch.sec.get("五"):
        res.append("【五 接口卡 全文】\n" + arch.sec["五"].split("\n", 1)[-1].strip("\n"))
    if arch.sec.get("六"):
        res.append("【六 上一卷待作者定项】\n" + arch.sec["六"].split("\n", 1)[-1].strip("\n"))
    return "\n\n".join(res)


def brief(cfg, volume, s_rng, c_rng, us, years):
    vcn = num_to_cn(volume)
    acts = cfg.volume_acts(volume)
    total_ch = cfg.volume_total_chapters(volume)
    act_ends = "／".join(str(hi) for _, _, hi in acts[:-1]) if len(acts) > 1 else "无"
    arch_rel = cfg.rel_posix(cfg.volume_arch_path(volume))
    y0, y1 = years
    sl_note = ""
    if cfg.special_ledger_enabled():
        sl = cfg.special_ledger_cfg()
        sl_note = "\n- 本卷%s条目：%s" % (sl.get("name", "核心机制"), "、".join(us) or "见串联总表")
    return (
        f"你是第{vcn}卷架构师。产物：`{arch_rel}`（分片写 part1/part2/part3 后运行 `ctx.py arch --volume {volume} --join` 拼装）。\n\n"
        f"## 结构约定（〇—六）\n"
        f"- **〇 使用口径与禁写**：时间跨度与关键日期、称谓与用语、本卷禁写、能力边界与消耗、分线码。\n"
        f"- **一 幕表与幕间接缝**：共 {len(acts)} 幕表 + {max(0, len(acts) - 1)} 张接缝交接表。\n"
        f"- **二 章位表**：共 {total_ch} 行、9 列（章｜章名｜日期｜地点｜在场人物｜事件｜线索｜章末钩子｜标记）；"
        f"幕末章（{act_ends}）加「（幕末）」，第 {total_ch} 章加「（终章）」；事件 60—120 字。\n"
        f"- **三 人物表**：3.1 回归角色、3.2 参照/既有角色（如启用）、3.3 新增角色。\n"
        f"- **四 线索账本**：4.1 卷内伏笔（{s_rng or '按总表'}）、4.2 跨卷长线（{c_rng or '按总表'}）、4.3 规则与回收、4.4 上卷遗留接口。\n"
        f"- **五 接口卡**：5.1 入场状态（＝上卷离场）、5.2 离场状态（交下卷）。\n"
        f"- **六 本卷待作者定项**：集中列出暂用名、冲突与待拍板项，绝不擅改权威材料。\n"
        f"- 时间年份：{y0}—{y1}。{sl_note}\n\n"
        f"## 预算与门控\n"
        f"- 工具调用 ≤12：按包首分段读法分批 Read；分片 Write 后 `--join`；跑 `check_arch.py` 与 `check_arch_series.py`。\n"
        f"- 回信五行（≤150 字）：产物路径与字数｜机械核对结果｜与总纲冲突条数｜待定项条数｜工具调用次数。"
    )


_SEAMS_ACTIVE_RE = re.compile(r"\bOPEN\b|进行中|未收|未回收|活跃|延续|待收|在场|存活|待定|接力|跨卷", re.I)
_SEAMS_CLOSED_RE = re.compile(r"\b(?:CLOSED|PAID_OFF|DEAD|RETIRED)\b|已收|已回收|已结|已故|退场|完结|已销", re.I)
_SEAMS_GLOBAL_RE = re.compile(r"全书|各卷|贯通|全程")
_SEAMS_VOL_RANGE_RE = re.compile(r"(?:第?\s*([〇零一二三四五六七八九十百\d]+)\s*卷|卷\s*([〇零一二三四五六七八九十百\d]+)|[Vv]\s*(\d+))\s*[—–\-~至到]\s*(?:第?\s*([〇零一二三四五六七八九十百\d]+)\s*卷|卷\s*([〇零一二三四五六七八九十百\d]+)|[Vv]\s*(\d+))")
_SEAMS_VOL_SINGLE_RE = re.compile(r"第\s*([〇零一二三四五六七八九十百\d]+)\s*卷|卷\s*([〇零一二三四五六七八九十百\d]+)|(?<![A-Za-z])[Vv](\d+)(?!\d)")


def _seams_row_relevant(line, volume):
    """判断《串联总表》表格数据行是否与 volume-1..volume+1 或 OPEN/活跃状态相关。"""
    if _SEAMS_ACTIVE_RE.search(line) or _SEAMS_GLOBAL_RE.search(line):
        return True
    lo_v, hi_v = max(1, volume - 1), volume + 1
    vols = set()
    for m in _SEAMS_VOL_RANGE_RE.finditer(line):
        a = cn_to_num(m.group(1) or m.group(2) or m.group(3))
        b = cn_to_num(m.group(4) or m.group(5) or m.group(6))
        if a is not None and b is not None:
            r_lo, r_hi = (a, b) if a <= b else (b, a)
            if r_lo <= hi_v and r_hi >= lo_v:
                return True
            vols.add(a)
            vols.add(b)
    for m in _SEAMS_VOL_SINGLE_RE.finditer(line):
        v = cn_to_num(m.group(1) or m.group(2) or m.group(3))
        if v is not None:
            if lo_v <= v <= hi_v:
                return True
            vols.add(v)
    if vols:
        return False
    return not bool(_SEAMS_CLOSED_RE.search(line))


def filter_seams_section(text, volume):
    """按 volume-1..volume+1 或 OPEN/活跃状态过滤《串联总表》中的 Markdown 表格行，避免全书线性膨胀。"""
    if not text or not text.strip():
        return text
    lines = text.split("\n")
    out_lines = []
    in_table = False
    seen_sep = False
    kept_rows = 0
    total_rows = 0
    for ln in lines:
        s = ln.strip()
        if s.startswith("|") and s.endswith("|"):
            if not in_table:
                in_table = True
                seen_sep = False
                out_lines.append(ln)
            elif not seen_sep and re.match(r"^\|\s*[-:]+(?:\s*\|\s*[-:]+)*\s*\|$", s):
                seen_sep = True
                out_lines.append(ln)
            elif seen_sep:
                total_rows += 1
                if _seams_row_relevant(s, volume):
                    kept_rows += 1
                    out_lines.append(ln)
            else:
                out_lines.append(ln)
        else:
            in_table = False
            seen_sep = False
            out_lines.append(ln)
    if total_rows > kept_rows:
        out_lines.append(f"\n> （已按卷 {max(1, volume - 1)}–{volume + 1} 与 OPEN/活跃状态过滤：保留 {kept_rows}/{total_rows} 行）")
    return "\n".join(out_lines)


def build(cfg, volume):
    vcn = num_to_cn(volume)
    seams = Doc(cfg.path("series_seams"))
    ol = Doc(cfg.path("outline_master"))
    pk = Doc(cfg.path("packet"))
    row = volume_row_in_master(ol, volume)
    years = volume_years(row, cfg.book.get("start_year", 2025))
    s_rng, c_rng, us = ranges_from_seams(cfg, volume)
    mine = seam_subsections_for(seams, volume, include_prev=True)

    timeline = ""
    if seams.exists:
        tl_sec = seams.section_optional(2, "全书时间线")
        if tl_sec:
            rows_tl = [
                "| " + " | ".join(r) + " |"
                for r in table_rows(tl_sec.split("\n"))
                if r and re.match(r"(\d{4})", r[0]) and years[0] - 1 <= int(re.match(r"(\d{4})", r[0]).group(1)) <= years[1]
            ]
            if rows_tl:
                timeline = "## 全书时间线（%d—%d）\n\n| 年-月 | 卷 | 事件 |\n| --- | --- | --- |\n" % (years[0] - 1, years[1]) + "\n".join(rows_tl)

    pending = ""
    if seams.exists:
        p_sec = seams.section_optional(2, "待作者定项")
        rows_p = table_rows(p_sec.split("\n"))
        if len(rows_p) >= 2:
            keep = [r for r in rows_p[1:] if len(r) >= 3 and re.search(r"卷\s*%s|卷\s*%d|全书|各卷|—|^$" % (re.escape(vcn), volume), r[2])]
            if keep:
                pending = "## 待作者定项（本卷或全书）\n\n| " + " | ".join(rows_p[0]) + " |\n|" + "---|" * len(rows_p[0]) + "\n" + "\n".join(
                    "| " + " | ".join(r) + " |" for r in keep
                )

    blocks = [
        ("甲 任务与格式", brief(cfg, volume, s_rng, c_rng, us, years)),
        ("乙 总纲核心", master_core_sections(ol)),
        ("丙 总纲本卷行", row),
        ("丁 任务包硬约束", "\n\n".join(x for x in (pick_any(pk, k) for k in ("已裁定的参数", "解禁时间表", "统一格式与编号规范", "创作原则与硬约束", "角色规范")) if x)),
        ("戊 本卷速查", digest_from_packet(cfg, volume)),
        ("己 口径裁定（本卷与全书）", ruling_for_volume(cfg, volume)),
        ("庚 串联总表·卷际接缝", mine),
    ]
    if cfg.special_ledger_enabled():
        sl = cfg.special_ledger_cfg()
        blocks.append(("辛 串联总表·" + sl.get("seams_section", "核心机制总账"), filter_seams_section(body_of(seams, 2, sl.get("seams_section", "核心机制总账")), volume)))
    blocks += [
        ("壬 串联总表·人物接力表", filter_seams_section(body_of(seams, 2, "人物接力"), volume)),
        ("癸 串联总表·伏笔接力账本", filter_seams_section(body_of(seams, 2, "伏笔接力"), volume)),
        ("子 时间线与待定项", "\n\n".join(x for x in (timeline, body_of(seams, 2, "代价节奏"), pending) if x)),
        ("丑 上一卷架构骨架样板", skeleton(cfg, volume - 1)),
    ]
    if cfg.canon_enabled():
        canon = Doc(cfg.canon_path(volume))
        if canon.exists:
            blocks.append(("寅 参照包 canon-vol%d" % volume, blocks_level2(canon)))
    blocks = [(t, b) for t, b in blocks if b and b.strip()]
    chunk = int(cfg.qc.get("read_chunk_chars", 36000))
    return pack(
        "# 第%s卷架构师预装包——只读这一个文件" % vcn,
        ["> 本包由脚本按卷过滤，只装设计本卷所需材料；不要整读总纲、串联总表或上卷细纲全文。"],
        blocks,
        chunk_chars=chunk,
    ), blocks


REVIEW_CHECK = """## 复核要点（架构阶段：细纲动笔前核架构是否漂移）

1. **骨架与幕末**：各幕划分是否落在自然小高潮上；幕末钩子与卷末钩子是否衔接下卷。
2. **章位表逐行**：事件是否忠实落实总纲与接缝骨架，无遗漏或次序颠倒；日常/他人视角配额达标。
3. **时间与成长线**：关键日期与成长节点与总纲及串联总表一致。
4. **人物与所知边界**：回归人物动向与所知边界连贯；新增角色已登记且标暂用名。
5. **线索与接口卡**：跨卷长线、遗留接口、入场/离场状态逐项对齐。
6. **禁写与待定项**：本卷禁写完整覆盖解禁表；暂定项全部归入「六」。

机械项已由脚本核对；问题按 致命／严重／一般／建议 分级，给出「位置·问题·依据·改法」。"""


def build_review(cfg, volume):
    import ctx_packs

    vcn = num_to_cn(volume)
    arch = Arch(volume, cfg)
    if not arch.ok:
        sys.exit("找不到卷架构：%s" % arch.path)
    seams, ol, pk = Doc(cfg.path("series_seams")), Doc(cfg.path("outline_master")), Doc(cfg.path("packet"))
    full = "\n\n".join(arch.sec[k] for k in ("〇", "一", "二", "三", "四", "五", "六") if arch.sec.get(k))
    mine = seam_subsections_for(seams, volume, include_next=True)
    prev = Arch(volume - 1, cfg) if volume > 1 else None
    blocks = [
        ("甲 被审对象：第%s卷架构全文" % vcn, full),
        ("乙 串联总表·卷际接缝", mine),
        ("丙 总纲本卷行与成长落点", "\n\n".join(x for x in (volume_row_in_master(ol, volume), body_of(ol, 2, "成长") or body_of(ol, 2, "晋升")) if x)),
        ("丁 本卷速查", digest_from_packet(cfg, volume)),
        ("戊 口径裁定", ruling_for_volume(cfg, volume)),
        ("己 串联总表·人物与伏笔接力", "\n\n".join(x for x in (filter_seams_section(body_of(seams, 2, "人物接力"), volume), filter_seams_section(body_of(seams, 2, "伏笔接力"), volume)) if x)),
        ("庚 上一卷接口卡与能力边界", "\n\n".join(x for x in (prev.sec.get("五", "") if prev and prev.ok else "", prev.parts.get("能力边界与消耗", "") if prev and prev.ok else "") if x)),
        ("辛 解禁时间表", pick_any(pk, "解禁时间表")),
    ]
    if cfg.special_ledger_enabled():
        sec_name = cfg.special_ledger_cfg().get("seams_section", "核心机制总账")
        blocks.append(("壬 " + sec_name, filter_seams_section(body_of(seams, 2, sec_name), volume)))
    if cfg.canon_enabled():
        canon = Doc(cfg.canon_path(volume))
        if canon.exists:
            blocks.append(("癸 参照包匹配条目", ctx_packs.canon_filtered(cfg, volume, full)))
    blocks = [(t, b) for t, b in blocks if b and b.strip()]
    chunk = int(cfg.qc.get("read_chunk_chars", 36000))
    return pack(
        "# 第%s卷架构复核包——只读这一个文件" % vcn,
        ["> 机械项已由脚本核对；本包只装语义忠实与逻辑复核所需对照材料。"],
        blocks,
        REVIEW_CHECK,
        chunk_chars=chunk,
    ), blocks


def cmd_arch(a, cfg):
    base = cfg.volume_work_dir(a.volume)
    vcn = num_to_cn(a.volume)
    if getattr(a, "review", False):
        text, blocks = build_review(cfg, a.volume)
        path = base / "ctx" / "arch-review.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        out("%s：%d 行，%d 字符" % (cfg.rel_posix(path), text.count("\n"), len(text)))
        out("  " + guide_of(text, blocks))
        return
    if a.join:
        arch_path = cfg.volume_arch_path(a.volume)
        stem = arch_path.stem
        parts = sorted(
            glob.glob(str(arch_path.parent / ("%s.part*.md" % stem))),
            key=lambda p: int(re.search(r"part(\d+)", p).group(1)),
        )
        if not parts:
            sys.exit("找不到架构分片：%s/%s.part*.md" % (arch_path.parent, stem))
        text = "\n\n".join(io.open(p, encoding="utf-8").read().replace("\r\n", "\n").strip("\n") for p in parts) + "\n"
        arch_path.parent.mkdir(parents=True, exist_ok=True)
        arch_path.write_text(text, encoding="utf-8", newline="\n")
        out("%s：%d 个分片拼成，%d 行，%d 字符" % (cfg.rel_posix(arch_path), len(parts), text.count("\n"), len(text)))
        return
    text, blocks = build(cfg, a.volume)
    path = base / "ctx" / "arch-pack.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    out("%s：%d 行，%d 字符" % (cfg.rel_posix(path), text.count("\n"), len(text)))
    out("  " + guide_of(text, blocks))
