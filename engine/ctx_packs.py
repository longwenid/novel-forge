# -*- coding: utf-8 -*-
"""Novel Forge 按需加载·分幕细纲写手包、分幕复核包与卷级复核包（零模型额度，100% 配置驱动）。"""
import io
import os
import re
import sys

from config_loader import cn_to_num, num_to_cn
from ctx_lib import Arch, Doc, Outline, codes, match_key, name_keys, split_names, table_rows

SEP = re.compile(r"^:?-{2,}:?$")


def out(*xs):
    sys.stdout.reconfigure(encoding="utf-8")
    print(*xs)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with io.open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return len(text), text.count("\n")


def cells_of(line):
    return [x.strip() for x in line.strip()[1:-1].split("|")]


def table_line(c, mark=False):
    c = list(c)
    if mark:
        c[0] = c[0] + "·邻"
    return "| " + " | ".join(c) + " |"


def act_range(arch, m):
    for idx, lo, hi in arch.acts():
        if idx == m:
            return lo, hi, [arch.rows[n] for n in range(lo, hi + 1) if n in arch.rows]
    # fallback if m not in act list
    acts = arch.acts()
    if acts:
        _, lo, hi = acts[-1]
        return lo, hi, [arch.rows[n] for n in range(lo, hi + 1) if n in arch.rows]
    return 1, 18, []


def people_filtered(cfg, arch, names, act_text):
    protag = cfg.book.get("protagonist", "主角")
    aliases = cfg.names.get("aliases")
    ign = cfg.names.get("ignore")
    out_ = []
    for _title, body in arch.doc.subsections(3, "人物表"):
        keep = []
        for l in body.split("\n"):
            s = l.strip()
            if s.startswith("|"):
                c = cells_of(s)
                if c and c[0] not in ("姓名", "人物", "暂用名") and not SEP.match(c[0]):
                    ks = name_keys(c[0], ign)
                    if not (
                        (protag and protag in " ".join(ks))
                        or any(match_key(x, ks, aliases) for x in names)
                        or any(len(k) >= 3 and k in act_text for k in ks)
                    ):
                        continue
            keep.append(l)
        out_.append("\n".join(keep).strip("\n"))
    return "\n\n".join(out_)


def prior_longlines(cfg, need):
    need = sorted((c for c in need if c.startswith("C")), key=lambda x: int(x[1:]))
    if not need:
        return ""
    seams = Doc(cfg.path("series_seams"))
    if not seams.exists:
        return ""
    four = {t[:3]: bd for t, bd in seams.subsections(3, "伏笔接力")}
    parts = []
    for key in ("4.1", "4.2"):
        head, rows = [], []
        for l in four.get(key, "").split("\n"):
            s = l.strip()
            if not s.startswith("|"):
                continue
            c = cells_of(s)
            if len(head) < 2:
                head.append(l)
            elif c and c[0] in need:
                rows.append(l)
        if rows:
            parts.append("\n".join(head + rows))
    if not parts:
        return ""
    return "\n\n### 前卷长线（串联总表原行补录）\n\n" + "\n\n".join(parts)


def clues_filtered(cfg, arch, act_codes, lo, hi):
    px = re.escape(cfg.style.get("clue_prefixes", "SCRU"))
    out_ = []
    for _title, body in arch.doc.subsections(3, "线索账本"):
        keep = []
        for l in body.split("\n"):
            s = l.strip()
            if s.startswith("|"):
                c = cells_of(s)
                if c and re.match(r"^[%s]\d+$" % px, c[0]) and c[0] not in act_codes:
                    continue
            elif s.startswith("- ") and "→" in s[2:].split("：")[0]:
                head = s[2:].split("：")[0].split("→", 1)[1]
                ns = [int(x) for x in re.findall(r"\d+", head)]
                if ns and not any(lo <= x <= hi for x in ns):
                    continue
            else:
                m = re.match(r"^- ([%s]\d+)" % px, s)
                if m and m.group(1) not in act_codes:
                    continue
            keep.append(l)
        out_.append("\n".join(keep).strip("\n"))
    text = "\n\n".join(out_)
    have = set(re.findall(r"^[|\-]\s*\**([%s]\d+)" % px, text, re.M))
    return text + prior_longlines(cfg, act_codes - have)


def act_table(arch, lo, hi):
    max_ch = max(arch.rows) if arch.rows else hi
    a, b = max(1, lo - 2), min(max_ch, hi + 2)
    lines = [table_line(arch.rows[n], n < lo or n > hi) for n in range(a, b + 1) if n in arch.rows]
    head = [l for l in arch.sec.get("二", "").split("\n") if (l.strip().startswith("|") and "章名" in l) or l.startswith(">")]
    cols = len(arch.rows[lo]) if lo in arch.rows else 9
    return "\n".join(head + ["|" + "---|" * cols] + lines)


def seams_of_arch(arch, m):
    sec1 = arch.sec.get("一", "")
    cut = sec1.find("**幕间接缝")
    table, legend = sec1, ""
    if cut > 0:
        table, legend = sec1[:cut], sec1[cut:]
        end = legend.find("### ")
        legend = legend[:end if end > 0 else len(legend)]
    adj = [
        b for t, b in arch.doc.subsections(3, "幕表")
        for x in [re.search(r"接缝\s*(\d+)", t)]
        if x and int(x.group(1)) in (m - 1, m)
    ]
    return table.strip("\n"), legend.strip("\n"), "\n\n".join(adj)


def interface_of_arch(arch, m):
    n_acts = len(arch.acts())
    out_ = []
    for title, body in arch.doc.subsections(3, "接口卡"):
        tag = "入场" if "入场" in title else ("离场" if "离场" in title else "")
        if (m == 1 and tag == "入场") or (m == n_acts and tag == "离场"):
            out_.append(body)
    return "\n\n".join(out_)


def canon_filtered(cfg, volume, act_text):
    if not cfg.canon_enabled():
        return ""
    doc = Doc(cfg.canon_path(volume))
    if not doc.exists:
        return ""
    ign = cfg.names.get("ignore")
    out_ = []
    for parent in ("参照人物", "原著人物", "人物"):
        subs = doc.subsections(3, parent)
        if subs:
            for title, body in subs:
                name = re.sub(r"^\d+(\.\d+)*\s*", "", title).split("——")[0]
                ks = [k for k in name_keys(name, ign) if not re.match(r"^\d", k)]
                hit = any((k in act_text) for k in ks if ("·" in k or len(k) >= 2))
                if hit or "不得复用" in title or "不可用作" in title:
                    out_.append(body)
            break
    return "\n\n".join(out_)


def build_act(cfg, volume, m):
    import ctx_arch

    arch = Arch(volume, cfg)
    if not arch.ok:
        sys.exit("找不到卷架构：%s" % arch.path)
    lo, hi, rows = act_range(arch, m)
    act_text = "\n".join(" | ".join(r) for r in rows)
    names = [x for r in rows for x in split_names(r[4])]
    prefixes = cfg.style.get("clue_prefixes", "SCRU")
    act_codes = set()
    for r in rows:
        act_codes |= codes(r[6], prefixes)
    table, legend, adj = seams_of_arch(arch, m)
    pk = Doc(cfg.path("packet"))
    pk_mods = [
        (k, pk.section_optional(3, k))
        for k in ("已裁定的参数", "解禁时间表", "统一格式与编号规范", "第N章《章名》", "创作原则与硬约束", "角色规范")
    ]
    pk_text = "\n\n".join("### %s\n\n%s" % (k, t) for k, t in pk_mods if t)
    prof = Doc(cfg.path("style_profile"))
    vcn = num_to_cn(volume)
    n_acts = len(arch.acts())
    blocks = [
        ("甲 卷级口径（架构〇全文）", arch.sec.get("〇", "")),
        ("乙 幕表与相邻接缝", "\n\n".join(x for x in (table, legend, adj) if x)),
        ("丙 章位表（本幕第 %d—%d 章；「·邻」只作衔接）" % (lo, hi), act_table(arch, lo, hi)),
        ("丁 人物表（按本幕过滤）", people_filtered(cfg, arch, names, act_text)),
        ("戊 线索账本（按本幕过滤）", clues_filtered(cfg, arch, act_codes, lo, hi)),
        ("己 接口卡（%s）" % ("5.1 入场" if m == 1 else "5.2 离场" if m == n_acts else "本幕无"), interface_of_arch(arch, m)),
        ("庚 本卷待作者定项", arch.sec.get("六", "")),
        ("辛 任务包格式与硬约束", pk_text),
        ("壬 对话与人物互动参考", prof.section_optional(2, "对话")),
    ]
    blocks = [(n, b) for n, b in blocks if b and b.strip()]
    tail = (
        "## 现取与预算\n\n"
        "- 工具调用预算 ≤8（Read 1、Write 分片、Bash 自检 `check_act.py`）。\n"
        "- 缺信息用 `ctx.py get arch/packet/style/canon <键> --volume %d` 现取，不读整卷其他幕。" % volume
    )
    chunk = int(cfg.qc.get("read_chunk_chars", 36000))
    text = ctx_arch.pack(
        "# 第%s卷第 %d 幕细纲撰写包（第 %d—%d 章）——只读这一个文件" % (vcn, m, lo, hi),
        ["> 本包由脚本按幕过滤：只装本幕所需上下文。章位表每行是契约；单句 ≤%d 字。" % int(cfg.style.get("max_outline_sentence_chars", 40))],
        blocks,
        tail,
        chunk_chars=chunk,
    )
    return text, lo, hi, len(act_codes), len(set(names))


def cmd_act(a, cfg):
    import ctx_arch

    arch = Arch(a.volume, cfg)
    if not arch.ok:
        sys.exit("找不到卷架构：%s" % arch.path)
    all_acts = [idx for idx, _, _ in arch.acts()]
    ms = [a.act] if a.act else all_acts
    base = cfg.volume_work_dir(a.volume)
    for m in ms:
        text, lo, hi, nc, np_ = build_act(cfg, a.volume, m)
        path = base / "ctx" / ("outline-act%d.md" % m)
        n, lines = write(str(path), text)
        out("%s：%d 行，%d 字符（第 %d—%d 章；线索 %d 个；在场 %d 种）" % (cfg.rel_posix(path), lines, n, lo, hi, nc, np_))
        out("  " + ctx_arch.guide_of(text))


def act_notes(doc, m):
    if not doc.exists:
        return ""
    for pat in ("第%d幕撰写备注" % m, "第%d 幕撰写备注" % m, "第%s幕撰写备注" % num_to_cn(m)):
        try:
            i, _ = doc.span(2, pat)
            j = next((h[0] for h in doc.heads if h[0] > i and "幕撰写备注" in h[2]), len(doc.lines))
            return "\n".join(doc.lines[i + 1:j]).strip("\n")
        except KeyError:
            continue
    return ""


def integ_filtered(path, lo, hi):
    if not os.path.exists(path):
        return ""
    keep, skip = [], False
    for l in io.open(path, encoding="utf-8").read().replace("\r\n", "\n").split("\n"):
        s = l.strip()
        if not s:
            continue
        if s.startswith("#"):
            skip = "合并做法" in s or "回显" in s
            keep.append(l)
            continue
        if skip:
            continue
        if not re.search(r"ch\s*\d+", s):
            keep.append(l)
            continue
        ns = []
        for mm in re.finditer(r"ch\s*(\d+)(?:\s*[—–-]\s*(?:ch\s*)?(\d+))?", s):
            x, y = int(mm.group(1)), int(mm.group(2) or mm.group(1))
            if y >= x and y - x < 200:
                ns += list(range(x, y + 1))
        if any(lo <= x <= hi for x in ns):
            keep.append(l)
    return "\n".join(keep)


def act_head(o, m):
    if m not in o.acts:
        return ""
    a = o.acts[m]["line"]
    chs = [ch["line"] for ch in o.chapters.values() if ch["act"] == m]
    if not chs:
        return ""
    return "\n".join(o.doc.lines[a:min(chs)]).strip("\n")


CHECKLIST = """## 复核要点（本幕范围；机械项由脚本判，只查语义与连续性）

1. **事件忠实**：逐章对照章位表——日期、地点、在场、事件、线索、钩子是否忠实无篡改。
2. **连续性与所知边界**：交接处衔接自然；人物只知截至本章该知之事；称谓数字一致。
3. **卷级口径**：钱账、称谓、化名、禁写、能力边界逐条对照丁节。
4. **线索账**：埋／加强／收与线索账本一致，含义不漂移。
5. **待定项与撰写备注**：暂拟项未误写为定案；撰写备注能定则给 fix，不能定归 author。

问题按 致命／严重／一般／建议 分级，给出四类分诊（fix / skip / author / verify），每条注明「章号·位置·问题·依据·改法」。"""


def build_review(cfg, volume):
    import ctx_arch

    arch, o = Arch(volume, cfg), Outline(volume, cfg)
    if not arch.ok or not o.ok:
        sys.exit("需要卷架构与定稿细纲：%s / %s" % (arch.path, o.path))
    prev_o = Outline(volume - 1, cfg) if volume > 1 else None
    base = cfg.volume_work_dir(volume)
    notes_doc = Doc(base / "整合素材_撰写备注.md")
    prefixes = cfg.style.get("clue_prefixes", "SCRU")
    max_ch = max(o.chapters) if o.chapters else cfg.volume_total_chapters(volume)
    vcn = num_to_cn(volume)
    chunk = int(cfg.qc.get("read_chunk_chars", 36000))
    n_acts = len(arch.acts())
    out_ = []
    for m, lo, hi in arch.acts():
        rows = [arch.rows[n] for n in range(lo, hi + 1) if n in arch.rows]
        body = [o.chapters[n]["raw"] for n in range(lo, hi + 1) if n in o.chapters]
        act_text = "\n".join(body)
        near = []
        if lo - 2 >= 1:
            near.append("### 上一幕末（交接处）\n\n" + "\n\n".join(o.chapters[n]["raw"] for n in range(lo - 2, lo) if n in o.chapters))
        elif prev_o is not None and prev_o.ok and prev_o.chapters:
            pmax = max(prev_o.chapters)
            near.append("### 上一卷末（卷际交接处）\n\n" + "\n\n".join(prev_o.chapters[n]["raw"] for n in range(max(1, pmax - 1), pmax + 1) if n in prev_o.chapters))
        if hi + 1 <= max_ch:
            near.append("### 下一幕首（交接处）\n\n" + "\n\n".join(o.chapters[n]["raw"] for n in range(hi + 1, min(max_ch, hi + 2) + 1) if n in o.chapters))
        act_codes = set()
        for r in rows:
            act_codes |= codes(r[6], prefixes)
        table, legend, adj = seams_of_arch(arch, m)
        blocks = [
            ("甲 被审对象：第 %d 幕逐章细纲（第 %d—%d 章）" % (m, lo, hi), "\n\n".join(x for x in (act_head(o, m), "\n\n".join(body)) if x)),
            ("乙 交接处（邻幕两章与接缝表）", "\n\n".join(x for x in ("\n\n".join(near), legend, adj) if x)),
            ("丙 本幕依据：章位表", act_table(arch, lo, hi)),
            ("丙 本幕依据：线索账本", clues_filtered(cfg, arch, act_codes, lo, hi)),
            ("丙 本幕依据：幕表", table),
            ("丁 卷级口径（架构〇全文）", arch.sec.get("〇", "")),
            ("戊 接口卡（%s）" % ("5.1 入场" if m == 1 else "5.2 离场" if m == n_acts else "无"), interface_of_arch(arch, m)),
            ("己 本幕撰写备注", act_notes(notes_doc, m)),
            ("己 整合说明相关条目", integ_filtered(str(base / "整合说明.md"), lo, hi)),
        ]
        if cfg.canon_enabled():
            blocks.append(("庚 参照包匹配条目", canon_filtered(cfg, volume, act_text)))
        blocks = [(n, b) for n, b in blocks if b and b.strip()]
        text = ctx_arch.pack(
            "# 第%s卷第 %d 幕复核包（第 %d—%d 章）——只读这一个文件" % (vcn, m, lo, hi),
            ["> 本包按幕过滤，预算 ≤4 次工具调用，不读包外文件、不跑脚本、不改文件。"],
            blocks,
            CHECKLIST,
            chunk_chars=chunk,
        )
        path = base / "ctx" / ("review-act%d.md" % m)
        n, lines = write(str(path), text)
        out_.append((str(path), n, lines, ctx_arch.guide_of(text, blocks)))
    return out_


OUTLINE_CHECK = """## 复核要点（卷级：对总纲与串联总表；幕内细节已由分幕复核覆盖）

1. **骨架对照**：总纲本卷核心事件是否完整落章，次序无颠倒。
2. **成长与时间线**：成长节点、化名/身份转折与串联总表对齐。
3. **遗留接口与交接钩子**：附录 F 与串联总表对齐，无漏项或漂移。
4. **本卷禁写与待定项**：自检属实，未越权改写权威材料，待定项完整汇总。
5. **定点抽查**：拿不准处可用 `ctx.py get chapter <章号> --volume V`（至多 6 章）。"""


def build_outline_review(cfg, volume):
    import ctx_arch

    arch, o = Arch(volume, cfg), Outline(volume, cfg)
    if not arch.ok or not o.ok:
        sys.exit("需要卷架构与定稿细纲")
    ol, seams = Doc(cfg.path("outline_master")), Doc(cfg.path("series_seams"))
    mine = ctx_arch.seam_subsections_for(seams, volume, include_next=True)
    app = {k: o.doc.section_optional(2, "附录" + k) for k in ("D", "E", "F")}
    heads = "\n\n".join(act_head(o, m) for m in sorted(o.acts))
    vcn = num_to_cn(volume)
    blocks = [
        ("甲 细纲卷首与使用说明", "\n\n".join(x for x in (o.preamble, o.doc.section_optional(2, "使用说明")) if x)),
        ("甲 各幕幕信息", heads),
        ("甲 附录 D/E/F", "\n\n".join(app[k] for k in ("D", "E", "F") if app[k])),
        ("甲 架构〇/一/五/六", "\n\n".join(arch.sec.get(k, "") for k in ("〇", "一", "五", "六") if arch.sec.get(k))),
        ("乙 总纲核心与本卷行", "\n\n".join(x for x in (ctx_arch.master_core_sections(ol), ctx_arch.volume_row_in_master(ol, volume)) if x)),
        ("乙 本卷速查与口径裁定", "\n\n".join(x for x in (ctx_arch.digest_from_packet(cfg, volume), ctx_arch.ruling_for_volume(cfg, volume)) if x)),
        ("乙 串联总表·卷际接缝与伏笔", "\n\n".join(x for x in (mine, ctx_arch.body_of(seams, 2, "伏笔接力")) if x)),
    ]
    if cfg.special_ledger_enabled():
        sec_name = cfg.special_ledger_cfg().get("seams_section", "核心机制总账")
        blocks.append(("乙 串联总表·" + sec_name, ctx_arch.body_of(seams, 2, sec_name)))
    blocks = [(t, b) for t, b in blocks if b and b.strip()]
    chunk = int(cfg.qc.get("read_chunk_chars", 36000))
    text = ctx_arch.pack(
        "# 第%s卷卷级复核包（对总纲与串联总表）——只读这一个文件" % vcn,
        ["> 本包只装卷级对总纲所需材料，不重读逐章细纲。"],
        blocks,
        OUTLINE_CHECK.replace("--volume V", "--volume %d" % volume),
        chunk_chars=chunk,
    )
    path = cfg.volume_work_dir(volume) / "ctx" / "review-outline.md"
    write(str(path), text)
    return str(path), text, blocks


def cmd_review(a, cfg):
    import ctx_arch

    if getattr(a, "outline", False):
        path, text, blocks = build_outline_review(cfg, a.volume)
        out("%s：%d 行，%d 字符" % (cfg.rel_posix(path), text.count("\n"), len(text)))
        out("  " + ctx_arch.guide_of(text, blocks))
        return
    for path, n, lines, guide in build_review(cfg, a.volume):
        out("%s：%d 行，%d 字符" % (cfg.rel_posix(path), lines, n))
        out("  " + guide)
