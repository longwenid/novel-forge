# -*- coding: utf-8 -*-
"""Novel Forge 整合环节瘦身（零模型额度，100% 配置驱动）。由 ctx.py integrate 调用。

机械产出：
  parts/_幕信息.md        幕名、起止、幕功能与幕末钩子
  parts/_附录.part1.md    附录 A 人物表、B 线索账本、C 逐日时间线草稿
  ctx/integrator.md       精简整合者包（整合者只写 _卷首.md 与 _附录.part2.md，并审校 part1）
"""
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from config_loader import cn_to_num, num_to_cn
from ctx_lib import ACT, CHAPTER, Arch, Doc, Outline, display_name, match_key, name_keys, read_text, split_names, table_rows

A_HEAD = ("姓名", "身份定位", "首现", "卷内轨迹与结局", "声纹、欲望与恐惧", "来源")


def out(*xs):
    sys.stdout.reconfigure(encoding="utf-8")
    print(*xs)


def write(path, text):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with io.open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return len(text), text.count("\n")


def load_parts(cfg, volume):
    base = cfg.volume_work_dir(volume)
    fields = cfg.style["outline_fields"]
    field_re = re.compile(r"^- \*\*(%s)\*\*：(.*)$" % "|".join(re.escape(f) for f in fields))
    chapters, act, cur = {}, 0, None
    parts_dir = base / "parts"
    if not parts_dir.exists():
        return chapters
    act_files = sorted(
        parts_dir.glob("act*.md"),
        key=lambda p: int(re.search(r"act(\d+)", p.name).group(1)) if re.search(r"act(\d+)", p.name) else 999,
    )
    for p in act_files:
        m_num = re.search(r"act(\d+)\.md$", p.name)
        if not m_num:
            continue
        m = int(m_num.group(1))
        for l in read_text(p).split("\n"):
            mm = ACT.match(l)
            if mm or l.startswith("## "):
                act = (cn_to_num(mm.group(1)) or m) if mm else 0
                cur = None
                continue
            mm = CHAPTER.match(l)
            if mm:
                cur = dict(n=int(mm.group(1)), name=mm.group(2), suffix=(mm.group(3) or "").strip("（）"), act=act or m, f={})
                chapters[cur["n"]] = cur
                continue
            mm = field_re.match(l)
            if mm and cur is not None:
                cur["f"][mm.group(1)] = mm.group(2).strip()
    return chapters


def md_dates(cell):
    cell = re.sub(r"\d{4}-", "", str(cell))
    ns = [int(x) for x in re.findall(r"\d+", cell)]
    if len(ns) >= 4:
        return [(ns[0], ns[1]), (ns[2], ns[3])]
    if len(ns) == 3:
        return [(ns[0], ns[1]), (ns[0], ns[2])]
    return [(ns[0], ns[1])] if len(ns) >= 2 else []


def year_map(arch, chapters, default_year=None):
    m = re.search(r"(\d{4})-\d{1,2}-\d{1,2}", arch.sec.get("〇", "")) if arch and arch.ok else None
    year = int(m.group(1)) if m else default_year
    prev, res = None, {}
    for n in sorted(chapters):
        f = chapters[n]["f"]
        ds = md_dates(f.get("时间地点", "")) or md_dates(arch.rows[n][2] if arch and n in arch.rows else "")
        if not ds:
            continue
        y = re.search(r"(\d{4})-\d{1,2}-\d{1,2}", f.get("时间地点", ""))
        if y and year is not None and int(y.group(1)) != year:
            year = int(y.group(1))
        elif prev and ds[0] < prev and year is not None:
            year += 1
        res[n] = year
        prev = ds[-1]
    return res


def compress(ns):
    ns, res, i = sorted(set(ns)), [], 0
    while i < len(ns):
        j = i
        while j + 1 < len(ns) and ns[j + 1] == ns[j] + 1:
            j += 1
        res.append("%d—%d" % (ns[i], ns[j]) if j - i >= 2 else "、".join(str(x) for x in ns[i:j + 1]))
        i = j + 1
    return "、".join(res)


def compress_ch(ns):
    """compress 的 ch 前缀版：[5,6,7,12] → ch5—ch7、ch12（带 ch 记法，upto_k 才能防剧透截断）。"""
    ns, res, i = sorted(set(int(x) for x in ns)), [], 0
    while i < len(ns):
        j = i
        while j + 1 < len(ns) and ns[j + 1] == ns[j] + 1:
            j += 1
        res.append("ch%d—ch%d" % (ns[i], ns[j]) if j - i >= 2 else "、".join("ch%d" % x for x in ns[i:j + 1]))
        i = j + 1
    return "、".join(res)


def cell(row, i):
    return row[i].strip() if i < len(row) else ""


def flat(cells):
    return "| " + " | ".join(str(c).replace("|", "／") for c in cells) + " |"


def _ch_notation(text):
    """架构「出场章」列的裸数字章位 → ch 记法（「5—7、12」→「ch5—ch7、ch12」，「全卷（除 2、9 外）」同理）。

    附录 A 轨迹格要按本章进度截断，而 ctx_lib.upto_k 只认带前缀的章号；裸数字原样拼进去就永远截不掉。"""
    return re.sub(r"(?<![A-Za-z0-9])(\d+)", r"ch\1", str(text or ""))


def act_info(arch, chapters, yrs):
    res = []
    for r in table_rows(arch.sec.get("一", "").split("\n")):
        m_idx = cn_to_num(r[0]) if r else None
        nums_ = re.findall(r"\d+", cell(r, 2).split("（")[0].split("(")[0])
        if len(r) < 4 or m_idx is None or not nums_:
            continue
        lo, hi = int(nums_[0]), int(nums_[-1])
        d1 = md_dates(arch.rows[lo][2]) if lo in arch.rows else []
        d2 = md_dates(arch.rows[hi][2]) if hi in arch.rows else []
        y1, y2 = yrs.get(lo), yrs.get(hi)
        s1 = ("%04d-%02d-%02d" % (y1, *d1[0])) if d1 and y1 else "?"
        s2 = ("??" if not d2 or not y2 else "%04d-%02d-%02d" % (y2, *d2[-1]) if y2 != y1 else "%02d-%02d" % d2[-1])
        hook = cell(r, 4).strip() or ("ch%d：%s" % (hi, arch.rows[hi][7]) if hi in arch.rows else "—")
        res.append(
            "<!-- act %d -->\n- 幕名：%s（第%s幕）\n- 起止：ch%d—%d（%s—%s）\n- 幕功能：%s\n- 幕末钩子：%s"
            % (m_idx, r[1], num_to_cn(m_idx), lo, hi, s1, s2, r[3].strip(), hook)
        )
    return "\n\n".join(res) + ("\n" if res else "")


COLS = (
    ("name", ("姓名", "暂用名")),
    ("id", ("身份", "定位")),
    ("first", ("首现",)),
    ("trace", ("轨迹", "用法", "结局")),
    ("voice", ("声纹", "称谓")),
    ("want", ("欲", "惧")),
    ("know", ("所知",)),
    ("ban", ("禁区",)),
    ("src", ("出处",)),
    ("chapters", ("出场章", "出场")),
    ("where", ("所在", "动向")),
)


def colmap(header):
    idx = {}
    for i, h in enumerate(header):
        for key, kws in COLS:
            if key not in idx and any(k in h for k in kws):
                idx[key] = i
    return idx


def pick(r, idx, *keys):
    for k in keys:
        if k in idx and idx[k] < len(r):
            return r[idx[k]].strip()
    return ""


def appendix_a(cfg, arch, chapters):
    aliases = cfg.names.get("aliases")
    ign = set(cfg.names.get("ignore") or ())
    group_re = re.compile(cfg.names.get("group_regex") or r"(众人|士兵|守卫)")
    roles = set(cfg.names.get("roles") or ())
    vcn = num_to_cn(arch.volume)

    def pres_of(ks):
        return [n for n in sorted(chapters) if any(match_key(tok, ks, aliases) for tok in split_names(chapters[n]["f"].get("在场人物", "")))]

    tables = {
        re.match(r"\s*(\d\.\d)", t).group(1): table_rows(b.split("\n"))
        for t, b in arch.doc.subsections(3, "人物表")
        if re.match(r"\s*(\d\.\d)", t)
    }
    known = []
    head = [
        "## 附录 A 人物表",
        "",
        "> 首现与在场章由脚本从各章「在场人物」栏扫出（草稿）；身份与声纹照第%s卷架构三。" % vcn,
        "",
    ]
    parts = []
    sections = [
        ("A.1 回归角色", "3.1", "前卷"),
        ("A.2 参照/既有角色", "3.2", "参照包"),
        ("A.3 新增角色（暂用名）", "3.3", "卷%s架构" % vcn),
    ]
    for title, key, src in sections:
        rows = tables.get(key, [])
        if len(rows) < 2:
            continue
        cm = colmap(rows[0]) if rows[0] and any(k in rows[0][0] for k in ("姓名", "暂用名", "人物")) else {}
        lines = ["### " + title, "", "| " + " | ".join(A_HEAD) + " |", "|" + "---|" * len(A_HEAD)]
        for r in rows[1:]:
            if not r or not r[0]:
                continue
            ks = name_keys(r[0], ign)
            known.append(ks)
            pres = pres_of(ks)
            arch_ch = pick(r, cm, "chapters", "first")
            m0 = re.search(r"\d+", arch_ch)
            first = "ch%d" % pres[0] if pres else ("ch" + m0.group(0) if m0 else "—")
            if key == "3.3":
                trace = "；".join(x for x in (pick(r, cm, "trace"), "在场章 %s" % (compress_ch(pres) or "—")) if x)
                v1, v2 = pick(r, cm, "voice"), pick(r, cm, "want")
                voice = v1 if v1 == v2 else "；".join(x for x in (v1, v2) if x)
                vals = [r[0], pick(r, cm, "id"), first, trace, voice, src]
            elif key == "3.1":
                trace = "；".join(x for x in ("在场章 %s" % (compress_ch(pres) or "—"), "架构出场章：%s" % (_ch_notation(arch_ch) or "—")) if x)
                know = pick(r, cm, "know")
                vals = [r[0], pick(r, cm, "where", "id"), first, "；".join(x for x in (trace, "所知边界：%s" % know if know else "") if x), pick(r, cm, "voice"), src]
            else:
                trace = "；".join(x for x in ("在场章 %s" % (compress_ch(pres) or "—"), "架构出场章：%s" % (_ch_notation(arch_ch) or "—")) if x)
                use, _, desire = pick(r, cm, "trace", "id").partition("欲望：")
                ban = pick(r, cm, "ban")
                vals = [
                    r[0],
                    use.strip("。 "),
                    first,
                    trace,
                    "；".join(x for x in (("欲望：" + desire.strip()) if desire.strip() else "", ("（禁区：%s）" % ban) if ban else "") if x),
                    pick(r, cm, "src") or src,
                ]
            lines.append(flat(vals))
        parts.append("\n".join(lines))

    extra = {}
    for n in sorted(chapters):
        for tok in split_names(chapters[n]["f"].get("在场人物", "")):
            d = display_name(tok)
            if len(d) < 2 or group_re.search(d) or d in roles or d in ign:
                continue
            if not any(match_key(tok, ks, aliases) for ks in known) and d not in extra:
                extra[d] = n
    if extra:
        parts.append(
            "### A.4 功能角色（未入 A.1—A.3 的具名片段）\n\n"
            + "、".join("%s（ch%d）" % (k, v) for k, v in sorted(extra.items(), key=lambda x: x[1]))
        )
    return "\n\n".join(head + parts).rstrip("\n") + "\n"


def appendix_b(cfg, arch, chapters):
    import check_series

    prefixes = cfg.style.get("clue_prefixes", "SCRU")
    agg, note = {}, {}
    for n in sorted(chapters):
        text = re.sub(r"（线：[^）]*）", "", chapters[n]["f"].get("线索", ""))
        for cid, vs in check_series.parse_clues(chapters[n], prefixes).items():
            for v in vs:
                agg.setdefault(cid, {}).setdefault(v, set()).add(n)
        ex = check_series.expand(text, prefixes)
        for m in re.finditer(r"([%s])(\d+)(?!\d)" % re.escape(prefixes), ex):
            nt = re.match(r"\s*[（(]([^）)]*)", ex[m.end():])
            cid = m.group(1) + m.group(2)
            if nt and nt.group(1).strip() and cid not in note:
                note[cid] = nt.group(1).strip()

    tables = {
        re.match(r"\s*(\d\.\d)", t).group(1): table_rows(b.split("\n"))
        for t, b in arch.doc.subsections(3, "线索账本")
        if re.match(r"\s*(\d\.\d)", t)
    }

    def chs(cid, cls, fallback):
        s = agg.get(cid, {}).get(cls, set())
        if s:
            return compress(s)
        return fallback + "〔稿内未见〕" if fallback not in ("", "—") else (fallback or "—")

    def extra_q(cid):
        q = agg.get(cid, {}).get("?", set())
        return ("；动作未辨 ch%s" % compress(q)) if q else ""

    vcn = num_to_cn(arch.volume)
    head = ["## 附录 B 线索账本终稿", "", "> 埋／加强／收章位由脚本从各章「线索」栏扫出（草稿）。", ""]
    parts, seen = [], set()
    for title, key, prefix, last in (("B.1 主伏笔", "4.1", "S", "回收章"), ("B.2 跨卷长线", "4.2", "C", "回收卷章")):
        rows = [r for r in tables.get(key, []) if r and re.match(r"^%s\d+$" % prefix, r[0])]
        lines = ["### %s" % title, "", "| 编号 | 内容 | 埋设章 | 加强章 | %s | 公平性 |" % last, "| --- | --- | --- | --- | --- | --- |"]
        for r in rows:
            cid = r[0]
            seen.add(cid)
            later = cell(r, 4) if prefix == "C" else chs(cid, "收", cell(r, 4))
            lines.append(flat([cid, cell(r, 1), chs(cid, "埋", cell(r, 2)), chs(cid, "加强", cell(r, 3)) + extra_q(cid), later, cell(r, 5)]))
        left = sorted((c for c in agg if c[0] == prefix and c not in seen), key=lambda x: int(x[1:]))
        for cid in left:
            seen.add(cid)
            a = agg[cid]
            lines.append(flat([
                cid, note.get(cid) or "〔架构线索账本无此行，待补〕",
                compress(a.get("埋", ())) or "—", (compress(a.get("加强", ())) or "—") + extra_q(cid),
                compress(a.get("收", ())) or "—", "稿内出现，待整合者核",
            ]))
        if len(lines) > 4:
            parts.append("\n".join(lines))
    rl = sorted((c for c in agg if c[0] == "R"), key=lambda x: int(x[1:]))
    if rl:
        lines = ["### B.3 规则与回收（R 系）", ""]
        for cid in rl:
            a = agg[cid]
            lines.append("- %s %s：ch%s 埋→ch%s 加强→ch%s 收。%s" % (
                cid, note.get(cid, ""), compress(a.get("埋", ())) or "—",
                compress(a.get("加强", ())) or "—", compress(a.get("收", ())) or "—", extra_q(cid).lstrip("；"),
            ))
        parts.append("\n".join(lines))
    return "\n\n".join(head + parts).rstrip("\n") + "\n"


def appendix_c(arch, chapters, yrs):
    runs = []
    for n in sorted(chapters):
        y = yrs.get(n)
        if not runs or runs[-1][0] != y:
            runs.append([y, n, n])
        else:
            runs[-1][2] = n
    note = "；".join(("ch%d—%d" % (a, b) if a != b else "ch%d" % a) + (" 为 %s 年" % y if y else " 年份未定") for y, a, b in runs)
    lines = ["## 附录 C 逐日时间线摘要", "", "年份分段：%s；摘要取章位表事件前段（草稿）。" % note, "", "| 章 | 日期 | 地点 | 摘要 |", "| --- | --- | --- | --- |"]
    for n in sorted(chapters):
        r = arch.rows.get(n)
        if not r:
            continue
        use, size = [], 0
        for s in re.split(r"(?<=[。；！？])", r[5]):
            if size + len(s) > 110 and use:
                break
            use.append(s)
            size += len(s)
        lines.append(flat([n, r[2], r[3], "".join(use).strip("；。 ")]))
    return "\n".join(lines) + "\n"


def special_ledger_material(cfg, chapters):
    if not cfg.special_ledger_enabled():
        return ""
    sl = cfg.special_ledger_cfg()
    kws = sl.get("keywords") or []
    if not kws:
        return ""
    pat = re.compile("|".join(re.escape(k) for k in kws))
    lines = []
    for n in sorted(chapters):
        f = chapters[n]["f"]
        for fld in ("剧情", "人物状态"):
            for s in re.split(r"(?<=[。！？])", f.get(fld, "")):
                if pat.search(s) and len(s.strip()) > 4:
                    lines.append("- ch%d·%s：%s" % (n, fld, s.strip()[:150]))
    return "\n".join(lines)


def banned_scan(cfg, chapters, volume):
    bans = [(w, 0) for w in (cfg.style.get("outline_banned") or [])]
    vcfg = cfg.volume_work_dir(volume) / "ctx.json"
    if vcfg.exists():
        d = json.loads(read_text(vcfg))
        bans += [(w, 0) for w in d.get("banned", [])]
        for k, ws in (d.get("banned_before") or {}).items():
            bans += [(w, int(k)) for w in ws]
    hits = []
    for w, before in bans:
        cs = [
            n for n in sorted(chapters)
            if w in "".join(chapters[n]["f"].get(k, "") for k in ("剧情", "人物状态", "章末钩子"))
            and (not before or n < before)
        ]
        if cs:
            hits.append("- 「%s」命中章：%s%s" % (w, compress(cs), "（限第 %d 章前）" % before if before else ""))
    return "禁词 %d 项；命中 %d 项。" % (len(bans), len(hits)) + ("\n" + "\n".join(hits) if hits else "")


def sample_prev(prev_o):
    if not (prev_o and prev_o.ok):
        return ""
    res = []
    if prev_o.preamble:
        res.append("### 上一卷 卷首\n\n" + prev_o.preamble.split("\n", 1)[-1].strip("\n"))
    usage = prev_o.doc.section_optional(2, "使用说明")
    if usage:
        res.append("### 上一卷 使用说明\n\n" + usage.split("\n", 1)[-1].strip("\n"))
    for k in sorted(prev_o.appendix):
        lim, buf, size = (800 if k in ("D", "E", "F") else 480), [], 0
        for l in prev_o.doc.section_optional(2, "附录" + k).split("\n"):
            if not l.strip():
                continue
            if size + len(l) > lim and (l.startswith("#") or l.startswith("|")):
                break
            buf.append(l)
            size += len(l)
        if buf:
            res.append("\n".join(buf))
    return "\n\n".join(res)


def build(cfg, volume, dry=False):
    import ctx_arch

    base = cfg.volume_work_dir(volume)
    arch = Arch(volume, cfg)
    chapters = load_parts(cfg, volume)
    if not arch.ok or not chapters:
        sys.exit("需要卷架构与分幕稿（%s / parts/act*.md）" % arch.path)
    vcn = num_to_cn(volume)
    yrs = year_map(arch, chapters, cfg.book.get("start_year", 2025))
    info = act_info(arch, chapters, yrs)
    app = appendix_a(cfg, arch, chapters) + "\n" + appendix_b(cfg, arch, chapters) + "\n" + appendix_c(arch, chapters, yrs)
    notes = []
    for m, _, _ in arch.acts():
        p = base / "parts" / ("act%d.md" % m)
        if p.exists() and "## 撰写备注" in read_text(p):
            notes.append("## 第%d 幕撰写备注\n\n%s" % (m, read_text(p).split("## 撰写备注", 1)[1].strip("\n")))
    ol, seams = Doc(cfg.path("outline_master")), Doc(cfg.path("series_seams"))
    fid_script = Path(__file__).resolve().parent / "check_fidelity.py"
    fid = subprocess.run(
        [sys.executable, str(fid_script), "--project", str(cfg.root), "--volume", str(volume)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        env=dict(os.environ, PYTHONIOENCODING="utf-8"),
    )
    sl_mat = special_ledger_material(cfg, chapters)
    task = (
        f"你是第{vcn}卷整合者。机械件已由脚本生成，你只写需要判断的两份，并审校 part1：\n"
        f"1. `parts/_卷首.md`（卷首 + 使用说明，保持精炼，口径以架构〇为准只指路）；\n"
        f"2. `parts/_附录.part2.md`（附录 E 与总纲对应及偏差清单、附录 F 卷际串联对照"
        + ("、以及附录 %s %s" % (cfg.special_ledger_cfg().get("appendix_letter", "D"), cfg.special_ledger_cfg().get("name", "核心机制台账")) if cfg.special_ledger_enabled() else "")
        + "）；\n"
        f"3. 审校 `parts/_附录.part1.md`（处理标有〔稿内未见〕〔待补〕的行）。\n"
        f"预算：工具调用 ≤10；不读分幕全稿，缺章用 `ctx.py get chapter N --volume {volume}` 现取。"
    )
    blocks = [
        ("甲 任务说明", task),
        ("乙 卷架构全文", "\n\n".join(arch.sec.get(k, "") for k in ("〇", "一", "二", "三", "四", "五", "六") if arch.sec.get(k))),
        ("丙 上一卷样板", sample_prev(Outline(volume - 1, cfg) if volume > 1 else None)),
        ("丁 串联总表相关节", ctx_arch.seam_subsections_for(seams, volume, include_next=True)),
        ("戊 总纲本卷行与成长落点", "\n\n".join(x for x in (ctx_arch.volume_row_in_master(ol, volume), ctx_arch.body_of(ol, 2, "成长") or ctx_arch.body_of(ol, 2, "晋升")) if x)),
        ("己 各幕撰写备注", "\n\n".join(notes)),
        ("庚 脚本产出：幕信息", info),
        ("庚 脚本产出：附录 A/B/C 草稿", app),
        ("庚 章位表对照回执", fid.stdout.decode("utf-8", "replace").strip()),
        ("庚 禁写扫描", banned_scan(cfg, chapters, volume)),
    ]
    if sl_mat:
        blocks.append(("庚 特殊机制素材句", sl_mat))
    blocks = [(t, b) for t, b in blocks if b and b.strip()]
    chunk = int(cfg.qc.get("read_chunk_chars", 36000))
    text = ctx_arch.pack(
        "# 第%s卷整合者包——只读这一个文件" % vcn,
        ["> 机械件已由脚本生成（庚节）；只写卷首与附录后半，不重读全部分幕稿。"],
        blocks,
        chunk_chars=chunk,
    )
    d = base / "ctx" / "integ-dry" if dry else base / "parts"
    res = [("幕信息", write(d / "_幕信息.md", info))]
    p1 = d / "_附录.part1.md"
    if p1.exists() and not dry:
        res.append(("附录 part1 已存在未覆盖", None))
    else:
        res.append(("附录 part1", write(p1, app)))
    pack_path = base / "ctx" / ("integrator-dry.md" if dry else "integrator.md")
    res.append(("整合者包", write(pack_path, text)))
    return res, blocks, ctx_arch.guide_of(text, blocks)


def cmd_integrate(a, cfg):
    res, blocks, guide = build(cfg, a.volume, dry=a.dry)
    for label, r in res:
        out("%s：%s" % (label, ("%d 字符，%d 行" % r) if r else ""))
    if guide:
        out("  " + guide)
