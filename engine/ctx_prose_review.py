# -*- coding: utf-8 -*-
"""Novel Forge 审稿精简包与批量正文连续性复核包（极低 Token 专项模块）。

解决原版两大缺口：
1. `prose-review`：单章审稿员不再读 ~20,000 字完整写手包，只读约 4,000—6,000 字的
   「本章六字段 + 截至本章状态 + 精简在场人物声纹 + 本章硬约束摘要 + 机械检查回执」，
   使审稿输入 token 直降约 60%。
2. `batch-review`：每 N 章（默认 10 章）生成一次正文连续性复核包——自动汇总多章机械体检、
   章尾衔接句与章首切入句对照、跨章数字/金额/称谓抽样，供独立审稿员低成本把关长跑漂移。
"""
import glob
import io
import os
import re
import subprocess
import sys
from pathlib import Path

from config_loader import cn_to_num, num_to_cn
from ctx_lib import read_text
from ctx_style import StyleEngine


def write_text(path, text):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with io.open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return len(text), text.count("\n")


def extract_prose_tail(path, max_paras=4, max_chars=500):
    """提取上一章正文末尾若干段（默认 ≤500 字），替代整章投喂给下一章写手。"""
    p = Path(path)
    if not p.exists():
        return ""
    lines = read_text(p).split("\n")
    paras = [l.strip() for l in lines if l.strip() and not l.startswith("#") and not l.startswith("<!--")]
    if not paras:
        return ""
    picked = paras[-max_paras:]
    text = "\n\n".join(picked)
    if len(text) > max_chars:
        text = "…" + text[-max_chars:]
    return text


def extract_prose_head(path, max_paras=2, max_chars=260):
    p = Path(path)
    if not p.exists():
        return ""
    lines = read_text(p).split("\n")
    paras = [l.strip() for l in lines if l.strip() and not l.startswith("#") and not l.startswith("<!--")]
    if not paras:
        return ""
    text = "\n\n".join(paras[:max_paras])
    return text[:max_chars] + ("…" if len(text) > max_chars else "")


def pick_prose_file(hits):
    """同章号命中多个文件时的统一取舍：优先文件名带标题的（含「_」），否则取首个。

    此前 scan_prose_dir 按「带 _ 优先」、find_prose_file(s) 按「文件名排序取首个」，两套索引会把同一章
    解析到不同文件：check / 审稿包 / 写手章包读「第005章.md」，publish / pacing / 看板读「第005章_修订.md」。
    """
    hits = list(hits)
    return next((fp for fp in hits if "_" in fp.name), hits[0])


def scan_prose_dir(pdir):
    """单次扫描正文目录，建立 {chapter_int: Path} 索引，同时兼容阿拉伯数字与中文数字文件名。"""
    out = {}
    p = Path(pdir)
    if not p.exists():
        return out
    pat = re.compile(r"^第([〇零一二三四五六七八九十百千\d]+)章(?:[_\-\s].*)?\.md$")
    try:
        entries = sorted(p.iterdir(), key=lambda x: x.name)
    except Exception:
        return out
    for fp in entries:
        if not fp.is_file() or fp.suffix.lower() != ".md":
            continue
        m = pat.match(fp.name)
        if not m:
            continue
        ch_num = cn_to_num(m.group(1))
        if ch_num is None:
            continue
        if ch_num not in out:
            out[ch_num] = fp
        else:
            out[ch_num] = pick_prose_file([out[ch_num], fp])
    return out


def find_prose_files(cfg, volume, chapter):
    """返回指定卷章号匹配到的全部正文文件（用于检测同章号重复文件 DUPS）。"""
    pdir = cfg.prose_dir(volume)
    ch = int(chapter)
    if not pdir.exists():
        return []
    pat = re.compile(r"^第([〇零一二三四五六七八九十百千\d]+)章(?:[_\-\s].*)?\.md$")
    hits = []
    for fp in sorted(pdir.iterdir(), key=lambda x: x.name):
        if not fp.is_file() or fp.suffix.lower() != ".md":
            continue
        m = pat.match(fp.name)
        if m and cn_to_num(m.group(1)) == ch:
            hits.append(fp)
    return hits


def find_prose_file(cfg, volume, chapter):
    hits = find_prose_files(cfg, volume, chapter)
    return pick_prose_file(hits) if hits else None


def build_prose_review_pack(ctx, chapter, prose_path=None, check_summary=""):
    """构建单章审稿精简包（目标 4,000—6,500 字符，不含完整文风教程）。"""
    cfg = ctx.cfg
    v = ctx.V
    o = ctx.vols[v]
    if chapter not in o.chapters:
        sys.exit("第 %d 章不在第%s卷细纲中" % (chapter, num_to_cn(v)))
    ch = o.chapters[chapter]
    other = bool(ctx.arch and ctx.arch.ok and ctx.arch.is_other_pov(chapter))
    present = ctx.present(chapter, chapter, other)
    ids = ch["codes"]
    st_eng = StyleEngine(cfg)
    raw_text = "\n".join(ch["f"].get(k, "") for k in ("剧情", "章末钩子", "在场人物", "时间地点", "线索"))
    st = st_eng.build(v, chapter, chapter, raw_text, len(present), other, ctx.arch, o.glossary)

    pfile = Path(prose_path) if prose_path else find_prose_file(cfg, v, chapter)
    prose_note = cfg.rel_posix(pfile) if (pfile and pfile.exists()) else "（待指定初稿路径）"

    voice_compact = "\n\n".join(ctx.card_text(p, chapter, present, compact=True) for p in present)
    hard_compact = "\n\n".join("### %s\n\n%s" % (k, b) for k, b in st["hard"] if b)
    dna_compact = st_eng.dna_card()
    ex_compact = "\n\n".join("### %s\n\n%s" % (k, b) for k, b in st.get("exemplars", []) if b)
    pairs = ctx.pairs_text(present)
    clues = ctx.clue_text(ids, chapter, chapter) if ids else "（本章线索栏无编号）"

    sections = [
        "# 卷%s第 %d 章 审稿精简包（低 Token 专用）" % (num_to_cn(v), chapter),
        "> 仅用于换人独立审稿。只读本包 + 待审正文（`%s`），不读整卷细纲、不读完整写手包、不改文件。" % prose_note,
        "> 判据：六字段逐句落实（剧情不漏不倒、章末钩子逐字）、限知视角不越界、声纹区分与称谓一致、贴合本作文风 DNA；只报必改项（≤5 条）。",
        "",
        "## 1 本章细纲（契约）",
        "",
        ch["raw"],
        "",
        "## 2 截至本章前情",
        "",
        ctx.state_text(chapter, present),
        "",
        "## 3 在场人物声纹速查（精简卡）",
        "",
        voice_compact or "（无建档在场人物）",
    ]
    if pairs:
        sections += ["", "## 4 同场区分键", "", pairs]
    sections += [
        "",
        "## 5 本章线索边界（未揭含义禁提前点破）",
        "",
        clues,
        "",
        "## 6 本作文风 DNA 与场景正反例标杆",
        "",
        dna_compact or "（未配置文风 DNA）",
    ]
    if ex_compact:
        sections += ["", ex_compact]
    sections += [
        "",
        "## 7 本章硬约束（禁写与口径）",
        "",
        hard_compact or "（无额外卷级硬约束）",
    ]
    if check_summary:
        sections += ["", "## 8 机械门回执（已由脚本跑过，审稿员不重复判机械项）", "", "```\n" + check_summary.strip() + "\n```"]
    sections += [
        "",
        "## 9 审稿输出要求",
        "",
        "- 只列 **必须修改** 的实质问题（剧情遗漏/倒序、视角越界、设定/人设/声纹/称谓冲突、严重偏离本作 DNA、钩子未落）；不提个人偏好润色。",
        "- 每条必须给出：`where`（段号或原句前 15 字）、`what`（具体偏差）、`fix`（最小局部改法，避免整段重写）。",
        "- 无必改项则返回空数组 `[]` 与一句通过结论。",
    ]
    text = "\n".join(sections) + "\n"
    out_path = cfg.volume_work_dir(v) / "ctx" / ("review-prose-ch%03d.md" % chapter)
    n_chars, n_lines = write_text(out_path, text)
    return out_path, n_chars, n_lines


def build_batch_review_pack(ctx, lo, hi):
    """构建连续多章（如每 10 章）的正文连续性复核包：机械体检 + 跨章衔接窗口 + 人物状态线。"""
    cfg = ctx.cfg
    v = ctx.V
    o = ctx.vols[v]
    engine_dir = Path(__file__).resolve().parent
    files = []
    seams_lines = []
    prev_tail = ""
    prev_ch = None

    if hi < lo:  # 库层兜底：反向区间不静默产出空包（CLI 入口 cmd_batch_review 已先行校验）
        raise ValueError("batch-review 区间反向：%d > %d，请写升序区间" % (lo, hi))
    for ch in range(lo, hi + 1):
        pf = find_prose_file(cfg, v, ch)
        if not pf or not pf.exists():
            seams_lines.append("- **ch%d**：缺正文成品" % ch)
            continue
        files.append(str(pf))
        head = extract_prose_head(pf, max_paras=2, max_chars=200)
        tail = extract_prose_tail(pf, max_paras=2, max_chars=200)
        hook = o.chapters[ch]["f"].get("章末钩子", "—") if ch in o.chapters else "—"
        status = o.chapters[ch]["f"].get("人物状态", "—") if ch in o.chapters else "—"
        if prev_ch is not None:
            seams_lines.append("### 接缝 ch%d → ch%d\n- 上章末：%s\n- 本章首：%s" % (prev_ch, ch, prev_tail.replace("\n\n", " / "), head.replace("\n\n", " / ")))
        seams_lines.append("- **ch%d**（`%s`）状态：%s｜钩子：%s" % (ch, pf.name, status[:80], hook[:50]))
        prev_tail = tail
        prev_ch = ch

    mech_out = "（区间内无可用正文成品）"
    if files:
        r = subprocess.run(
            [sys.executable, str(engine_dir / "check_prose_continuity.py"),
             "--project", str(cfg.root), "--volume", str(v), "--from", str(lo), "--to", str(hi)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            env=dict(os.environ, PYTHONIOENCODING="utf-8"),
        )
        mech_out = r.stdout.decode("utf-8", "replace").strip()

    body = [
        "# 卷%s ch%d—%d 正文批量连续性复核包" % (num_to_cn(v), lo, hi),
        "> 用于每 %d 章一次的周期性正文体检：查跨章衔接、称谓/物件/数字漂移、声纹退化与复读疲劳。" % int(cfg.budget.get("continuity_audit_interval", 10)),
        "> 原则：先看脚本已标出的异常，只对疑似漂移的章节定点切片回查，不要通读全部章节正文。",
        "",
        "## 1 零 Token 机械连续性体检回执",
        "",
        "```",
        mech_out,
        "```",
        "",
        "## 2 逐章首尾衔接与状态链",
        "",
        "\n\n".join(seams_lines) if seams_lines else "（无）",
        "",
        "## 3 审读核查要点（工具调用 ≤8）",
        "",
        "1. 逐条核实上方机械体检中标出的数字不一致、高频跨章复读与异常句长漂移。",
        "2. 核查每处「上章末 → 本章首」时间、空间、动作与情绪是否自然衔接，无跳帧或重复改写上章钩子。",
        "3. 抽查 2—3 处关键人物对白，确认称谓与声纹未随章数增加而趋同。",
        "4. 只输出确凿漂移项（含章号、定位、最小局部改法）；无问题直接返回通过。",
    ]
    text = "\n".join(body) + "\n"
    out_path = cfg.volume_work_dir(v) / "ctx" / ("batch-review-ch%03d-%03d.md" % (lo, hi))
    n_chars, n_lines = write_text(out_path, text)
    return out_path, n_chars, n_lines
