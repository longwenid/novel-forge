# -*- coding: utf-8 -*-
"""Novel Forge 按需上下文打包与统一 CLI 入口（零模型额度，100% 配置驱动）。

用法（任意目录运行，自动向上定位 novel.config.json，或传 --project）：
  python ctx.py init --project <目录> --title "书名" --protagonist "主角"
  python ctx.py chapter --volume N --chapter K [--force] [--prev-tail]
  python ctx.py prose-review --volume N --chapter K [--file 路径]
  python ctx.py batch-review --volume N --from A --to B
  python ctx.py act --volume N [--act M]
  python ctx.py review --volume N [--outline]
  python ctx.py arch --volume N [--join | --review]
  python ctx.py integrate --volume N [--dry]
  python ctx.py check --volume N --chapter K [--file 路径] [--ext] [--strict] [--json]
  python ctx.py get voice|person|clue|chapter|dossier|style|arch|canon|packet <键> --volume N --chapter K
  python ctx.py index <文件...> [--depth 3] [--grep 词]
  python ctx.py audit --volume N
  python ctx.py dashboard [--serve] [--bg] [--port N] [--open] [--json]
"""
import argparse
import glob
import io
import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

ENGINE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ENGINE_DIR))

from config_loader import load_config, num_to_cn, validate_config  # noqa: E402
from ctx_cards import Ctx  # noqa: E402
from ctx_lib import Arch, Doc, Manual, Outline, codes  # noqa: E402
from ctx_style import StyleEngine  # noqa: E402
from ctx_voice import events, stage_text  # noqa: E402
import ctx_arch  # noqa: E402
import ctx_integ  # noqa: E402
import ctx_packs  # noqa: E402
import ctx_prose_review  # noqa: E402
import init_project  # noqa: E402
import prose_guards  # noqa: E402
import style_profiler  # noqa: E402


def out(*xs):
    sys.stdout.reconfigure(encoding="utf-8")
    print(*xs)


def write(path, text):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with io.open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return len(text), text.count("\n")


def load_ctx(cfg, volume):
    vols = {v: o for v in range(1, volume + 1) for o in [Outline(v, cfg)] if o.ok}
    if volume not in vols:
        sys.exit("找不到第%s卷细纲：%s" % (num_to_cn(volume), cfg.volume_outline_path(volume)))
    arch = Arch(volume, cfg)
    return Ctx(volume, vols, Manual(cfg), arch if arch.ok else None, cfg)


def join_mods(mods):
    return "\n\n".join("### %s\n\n%s" % (name, text) for name, text in mods if text)


def deliver_text(cfg, volume, lo, hi, chs):
    pdir = cfg.rel_posix(cfg.prose_dir(volume))
    lines = [
        "- **写哪里**：`%s/%s`；首行 `# 第 K 章 章名`（章名照细纲，不带书名号与「幕末／终章」），其下纯正文、段间空行。" % (
            pdir, cfg.paths["prose_file_pattern"].replace("{ch:03d}", "KKK").replace("{title}", "章名")),
        "- **极低 Token 写稿规范**：只做 `Read 本包 → Write 正文`（如走 `run_workflow` 编排，机械自检由脚本自动执行，写手无需手动跑终端自检）。",
        "- **独立单章自检命令**：",
    ]
    for ch in chs:
        lines.append("  - 第 %d 章：`python \"%s\" check --project \"%s\" --volume %d --chapter %d --ext --strict`" % (
            ch["n"], (ENGINE_DIR / "ctx.py").as_posix(), cfg.root.as_posix(), volume, ch["n"]))
    lines += [
        "- **字数规则**：固定限制 %d—%d 字；不够不硬凑，删净注水仍不足则如实回报缺口。" % (
            int(cfg.style.get("prose_chars_min", 2000)), int(cfg.style.get("prose_chars_max", 8000))),
        "- **现取（每章至多 2 次，按需调用）**：`ctx.py get voice|clue|dossier|style|chapter <键> --volume %d --chapter %d`" % (volume, lo),
        "- **严禁读取**：整卷细纲、整本守则、整本声纹手册、总纲、串联总表或其他章包。包内未给的未来情节严禁提前点破。",
    ]
    return "\n".join(lines)


def build_chapters(ctx, lo, hi, include_prev_tail=True):
    cfg = ctx.cfg
    V, o, a = ctx.V, ctx.vols[ctx.V], ctx.arch
    chs = [o.chapters[n] for n in range(lo, hi + 1) if n in o.chapters]
    if not chs:
        sys.exit("第%s卷细纲中找不到第 %d—%d 章" % (num_to_cn(V), lo, hi))
    other = bool(a and a.ok and a.is_other_pov(lo))
    present = ctx.present(lo, hi, other)
    pieces = [x for n in range(lo, hi + 1) if n in o.chapters for x in o.chapters[n]["names"]]
    named, groups = ctx.unmatched([x for x in pieces if ctx.find_person(x)["kind"] == "未建档"])
    ids = set()
    for ch in chs:
        ids |= ch["codes"]
    text = "\n".join(
        "\n".join(ch["f"].get(k, "") for k in ("剧情", "章末钩子", "在场人物", "时间地点", "线索"))
        for ch in chs
    )
    st_eng = StyleEngine(cfg)
    st = st_eng.build(V, lo, hi, text, len(present), other, a, o.glossary)
    k = hi if lo == hi else lo
    states = [stage_text(p, V, k, ctx.stages, ctx.aliases)[1] for p in present]

    # 极低 Token 衔接窗：只嵌入上一章成品末 4 段（≤500 字），彻底避免写手再 Read 3500 字整章正文！
    prev_tail_block = ""
    if include_prev_tail:
        prev_v, prev_ch = (V, lo - 1) if lo > 1 else (V - 1, cfg.volume_total_chapters(V - 1) if V > 1 else 0)
        if prev_v >= 1 and prev_ch >= 1:
            pf = ctx_prose_review.find_prose_file(cfg, prev_v, prev_ch)
            if pf and pf.exists():
                tail_txt = ctx_prose_review.extract_prose_tail(
                    pf,
                    max_paras=int(cfg.budget.get("prev_chapter_tail_paras", 4)),
                    max_chars=int(cfg.budget.get("prev_chapter_tail_max_chars", 500)),
                )
                if tail_txt:
                    prev_tail_block = "\n\n### 上一章正文末段衔接窗（%s；只对齐语感与动作衔接，不抄句）\n\n%s" % (pf.name, tail_txt)

    # 上一章终态快照（由写手 END_STATE 零成本沉淀）
    prev_es_ch, prev_es_txt = prose_guards.load_prev_end_state(cfg, V, lo)
    if prev_es_txt:
        prev_tail_block = (
            "\n\n### 上一章终态核对（第 %d 章 END_STATE；硬状态唯一承接源）\n\n- %s" % (prev_es_ch, prev_es_txt)
        ) + prev_tail_block

    # 下章预告 Lookahead（仅作章末钩子衔接参考，严禁提前写出下章正文）
    outline_body = "\n\n".join(ch["raw"] for ch in chs)
    if cfg.budget.get("include_lookahead", True) and (hi + 1) in o.chapters:
        nxt = o.chapters[hi + 1]
        nxt_plot = (nxt["f"].get("剧情") or "").strip()[:180]
        nxt_hook = (nxt["f"].get("章末钩子") or "").strip()[:80]
        la_lines = [
            "",
            "> **下章预告（第 %d 章《%s》，仅作章末钩子自然衔接参考，严禁提前写出该章内容）**：" % (nxt["n"], nxt["name"]),
        ]
        if nxt_plot:
            la_lines.append("> - 剧情走向：%s" % nxt_plot)
        if nxt_hook:
            la_lines.append("> - 下章钩子：%s" % nxt_hook)
        outline_body += "\n" + "\n".join(la_lines)

    hard_list = list(st["hard"])
    selfcheck_list = list(st_eng.selfcheck(st["dialog"], ctx.manual))
    if cfg.style.get("forbid_date_opening", True):
        hard_list.append(("开场禁令", "正文首段不得以裸日期开头（「×月×日」「×年」「YYYY-MM-DD」一律禁用）。以动作、声音、物件或对白切入，时间自然融进叙事。"))
        selfcheck_list.append(("开场日期检查", "首段若以裸日期开头 → 不通过。"))

    note = "写每句对白前看该人声纹卡；只写卡上人物的台词。轨迹、称谓与分期均已机械截断至本章，不含未来信息。"
    blocks = [
        ("1 本章细纲", outline_body),
        ("2 截至本章", ctx.state_text(lo, present) + prev_tail_block),
        ("3 在场人物卡", "（%d 人）%s\n\n%s" % (len(present), note, "\n\n".join(ctx.card_text(p, k, present) for p in present))),
        ("4 同场区分键", ctx.pairs_text(present) or "（手册未列本章同场对照对；按各人声纹卡区分，叙述不借人物口癖。）"),
        ("5 本章线索卡", ctx.clue_text(ids, lo, hi) if ids else "（线索栏无编号。）"),
        ("6 文风·恒载核心", join_mods(st["core"]) or "（未配置文风守则，按简洁写实标准执行。）"),
        ("6 文风·场景模块", join_mods(st["scene"]) or "（本章未触发专项场景模块。）"),
        ("6 文风·正反例锚点", join_mods(st.get("exemplars", [])) or "（未配置 docs/文风正反例.md；建议试写前三章后沉淀标杆正反例。）"),
        ("7 硬约束", join_mods(hard_list)),
        ("8 交稿前自检", join_mods(selfcheck_list)),
        ("9 交稿与现取", deliver_text(cfg, V, lo, hi, chs)),
    ]
    rng = "第 %d 章" % lo if lo == hi else "第 %d—%d 章" % (lo, hi)
    head = [
        "# 《%s》卷%s %s 写作包（按需加载）——只读这一个文件" % (cfg.book.get("title", "未命名"), num_to_cn(V), rng),
        "> 本包由脚本从单一事实源按需摘出。缺信息用 §9 现取，严禁整读整卷细纲、守则或手册。",
        "",
    ]
    if other:
        head.append("> **本章为他人视角章**：视点锚点切换，严禁偷写主角内心。")
    if named:
        head.append("> **在场但无档具名人物**：%s——仅按细纲写，不新增口癖。" % "、".join(dict.fromkeys(named)))
    if groups:
        head.append("> 群体角色（不立卡）：%s。" % "、".join(dict.fromkeys(groups)))
    head += ["", "## 0 加载清单", "", "| 块 | 字符 |", "| --- | --- |"]
    for name, body in blocks:
        head.append("| %s | %d |" % (name, len(body)))
    head.append("| 未装入 | 整卷其余 %d 章、不在场人物、未来轨迹与未揭伏笔 | — |" % max(0, len(o.chapters) - len(chs)))
    text_out = "\n".join(head) + "\n\n" + "\n\n".join("## %s\n\n%s" % (name, body) for name, body in blocks) + "\n"
    info = dict(
        total=len(text_out),
        body=sum(len(b) for _, b in blocks),
        people=[p["display"] for p in present],
        named=named,
        groups=groups,
        staged=states.count("分期"),
        unstaged=states.count("未分期"),
        hits=st["hits"],
        dialog=st["dialog"],
        ids=sorted(ids),
        other=other,
        missing=st_eng.missing,
    )
    return text_out, info


def cmd_chapter(a, cfg):
    if a.chapter is None and not a.chapters:
        sys.exit("需要 --chapter K 或 --chapters A B")
    lo, hi = (a.chapter, a.chapter) if a.chapter is not None else tuple(a.chapters)
    name = "ch%03d.md" % lo if lo == hi else "ch%03d-%03d.md" % (lo, hi)
    path = cfg.volume_work_dir(a.volume) / "ctx" / name

    deps = [
        cfg.config_path,
        cfg.volume_outline_path(a.volume),
        cfg.volume_arch_path(a.volume),
        cfg.path("style_guide"),
        cfg.path("style_profile"),
        cfg.path("style_exemplars"),
        cfg.path("style_fingerprint"),
        cfg.path("voice_manual"),
        cfg.path("voice_stages"),
        cfg.volume_work_dir(a.volume) / "ctx_cards_extra.md",
    ]
    if lo > 1:
        pf = ctx_prose_review.find_prose_file(cfg, a.volume, lo - 1)
        if pf:
            deps.append(pf)
    es_path = prose_guards.end_states_path(cfg, a.volume)
    if es_path.exists():
        deps.append(es_path)
    ckey = cfg.cache_key("chapter", deps, extra=f"v={a.volume}:{lo}-{hi}:pt={not a.no_prev_tail}:la={cfg.budget.get('include_lookahead', True)}")
    if not a.force and not a.stdout and cfg.cache_hit(path, ckey):
        text = path.read_text(encoding="utf-8")
        out("%s：命中增量缓存（%d 行，%d 字符，跳过重算）" % (cfg.rel_posix(path), text.count("\n"), len(text)))
        return

    ctx = load_ctx(cfg, a.volume)
    text, info = build_chapters(ctx, lo, hi, include_prev_tail=not a.no_prev_tail)
    if a.stdout:
        out(text)
        return
    n, lines = write(path, text)
    cfg.cache_save(path, ckey)
    out("%s：%d 行，%d 字符（正文块 %d）" % (cfg.rel_posix(path), lines, n, info["body"]))
    out(
        "  在场 %d 人：%s｜未建档：%s｜线索：%s｜场景：%s｜声纹：分期 %d／未分期 %d"
        % (
            len(info["people"]),
            "、".join(info["people"]) or "无",
            "、".join(info["named"]) or "无",
            "、".join(info["ids"]) or "无",
            "、".join(info["hits"]) or "无",
            info["staged"],
            info["unstaged"],
        )
    )
    for m in info["missing"]:
        out("  〔缺节〕", m)


def cmd_prose_review(a, cfg):
    ctx = load_ctx(cfg, a.volume)
    p, nc, nl = ctx_prose_review.build_prose_review_pack(ctx, a.chapter, prose_path=a.file)
    out("%s：%d 行，%d 字符（审稿精简包）" % (cfg.rel_posix(p), nl, nc))


def cmd_batch_review(a, cfg):
    ctx = load_ctx(cfg, a.volume)
    p, nc, nl = ctx_prose_review.build_batch_review_pack(ctx, a.from_ch, a.to_ch)
    out("%s：%d 行，%d 字符（连续性批量复核包 ch%d—%d）" % (cfg.rel_posix(p), nl, nc, a.from_ch, a.to_ch))


def cmd_get(a, cfg):
    kind, key = a.kind, a.key
    if kind in ("chapter", "voice", "person", "clue", "dossier"):
        ctx = load_ctx(cfg, a.volume)
    else:
        ctx = None
    if kind == "chapter":
        v, sep, k = key.partition(":")
        v, k = (int(v), k) if sep else (a.volume, v)
        lo, _, hi = k.partition("-")
        o = ctx.vols.get(v) or Outline(v, cfg)
        if not o.ok:
            sys.exit("没有第%s卷细纲" % num_to_cn(v))
        for n in range(int(lo), int(hi or lo) + 1):
            out(o.chapters[n]["raw"] if n in o.chapters else "〔第 %d 章不存在〕" % n, "\n")
    elif kind == "voice":
        out(ctx.card_text(ctx.find_person(key), a.chapter, []))
    elif kind == "person":
        for v in range(a.volume, 0, -1):
            ov = ctx.vols.get(v)
            if not ov:
                continue
            for row in ov.people:
                if key in row[0] or key in "|".join(row[1:]):
                    out("〔卷%s附录 A｜完整轨迹，含未来〕%s" % (num_to_cn(v), " | ".join(row)), "\n")
    elif kind == "clue":
        head, sep, tail = key.partition(":")
        if sep:
            ctx, key = load_ctx(cfg, int(head)), tail
        out(ctx.clue_text(codes(key, cfg.style.get("clue_prefixes", "SCRU")), a.chapter, a.chapter))
    elif kind == "dossier":
        ev = events(ctx, ctx.find_person(key), a.chapter, 40, 3)
        out("；".join(ev) if ev else "〔细纲到第 %d 章为止未单独提到此人〕" % a.chapter)
    elif kind == "arch":
        arch = Arch(a.volume, cfg)
        rev = {v: k for k, v in Arch.KEYS.items()}
        out(arch.sec.get(rev.get(key, key)) or "〔卷%s架构里没有：%s〕" % (num_to_cn(a.volume), key))
    elif kind == "canon":
        if not cfg.canon_enabled():
            out("〔本项目未启用 canon_reference 模块〕")
            return
        doc = Doc(cfg.canon_path(a.volume))
        for lv in (2, 3):
            res = doc.section_optional(lv, key)
            if res:
                out(res)
                return
        out("〔canon-vol%d 里找不到：%s〕" % (a.volume, key))
    elif kind == "packet":
        doc = Doc(cfg.path("packet"))
        for lv in (2, 3):
            res = doc.section_optional(lv, key)
            if res:
                out(res)
                return
        out("〔任务包里找不到：%s〕" % key)
    elif kind == "style":
        st_eng = StyleEngine(cfg)
        manual = Manual(cfg)
        if re.match(r"^Y\d+$", key):
            # BUG FIXED: check `key in st_eng.Y`, not `[key] in st_eng.Y`
            out("%s\n\n%s" % (key, st_eng.Y[key]) if key in st_eng.Y else "〔没有 %s〕" % key)
        else:
            for doc, lv in ((st_eng.G, 2), (manual.doc, 2), (st_eng.P, 3), (st_eng.P, 2)):
                res = doc.section_optional(lv, key)
                if res:
                    out(res)
                    return
            out("〔守则、手册、文风档案中均未找到：%s〕" % key)


def cmd_index(a, cfg):
    for p in a.paths:
        fp = Path(p)
        if not fp.is_absolute():
            fp = cfg.root / fp
        doc = Doc(fp)
        if not doc.exists:
            out("== %s：不存在" % p)
            continue
        lines = doc.lines
        out("== %s：%d 行，%d 字符" % (p, len(lines), len("\n".join(lines))))
        for i, lv, t in doc.heads:
            if lv > a.depth:
                continue
            e = next((h[0] for h in doc.heads if h[0] > i and h[1] <= lv), len(lines))
            if a.grep and a.grep not in t:
                continue
            out("L%-5d %s  [%d 字符]" % (i + 1, t, len("\n".join(lines[i:e]))))


def vol_bans(cfg, volume, chapter):
    p = cfg.volume_work_dir(volume) / "ctx.json"
    cfg_v = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    words = list(cfg.style.get("prose_banned") or []) + list(cfg_v.get("banned", []))
    for s, ws in (cfg_v.get("banned_before") or {}).items():
        if chapter < int(s):
            words += ws
    for s, ws in (cfg_v.get("banned_from") or {}).items():
        if chapter >= int(s):
            words += ws
    return list(dict.fromkeys(words))


def cmd_check(a, cfg):
    ctx = load_ctx(cfg, a.volume)
    o = ctx.vols[a.volume]
    if a.chapter not in o.chapters:
        sys.exit("第 %d 章不在细纲里" % a.chapter)
    ch = o.chapters[a.chapter]
    dup_files = []
    if a.file:
        files = [a.file]
    else:
        found = ctx_prose_review.find_prose_files(cfg, a.volume, a.chapter)
        if len(found) > 1:
            dup_files = [p.name for p in found]
        files = [str(found[0])] if found else []
    if not files:
        sys.exit("找不到第 %d 章正文（目录：%s）" % (a.chapter, cfg.prose_dir(a.volume)))

    banned_file = cfg.path("banned_words")
    cmd = [
        sys.executable, str(ENGINE_DIR / "check_prose.py"),
        "--project", str(cfg.root),
        "--hook", ch["f"].get("章末钩子", ""),
    ]
    if banned_file.exists():
        cmd += ["--words", str(banned_file)]
    cmd += files
    r = subprocess.run(cmd, cwd=str(cfg.root), env=dict(os.environ, PYTHONIOENCODING="utf-8"), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    prose_out = r.stdout.decode("utf-8", "replace").strip()
    bad = r.returncode

    bans = vol_bans(cfg, a.volume, a.chapter)
    guard_cfg = prose_guards.load_guard_config(cfg, a.volume)
    supp_issues = []
    issue_lines = set()
    if dup_files:
        supp_issues.append("重复章号文件（DUPS）：第 %d 章命中 %d 个文件（%s），请仅保留唯一成品" % (a.chapter, len(dup_files), "、".join(dup_files)))
    for f in files:
        lines = io.open(f, encoding="utf-8").read().replace("\r\n", "\n").split("\n")
        want = "# 第 %d 章 %s" % (a.chapter, ch["name"])
        if not lines or lines[0].strip() != want:
            supp_issues.append("L001: 首行应为「%s」，实际「%s」" % (want, lines[0].strip()[:40] if lines else ""))
            issue_lines.add(1)
        body = "\n".join(lines[1:])
        for w in bans:
            if w and w in body:
                hit_lns = [i for i, ln in enumerate(lines[1:], 2) if w in ln]
                for ln_no in hit_lns[:5]:
                    issue_lines.add(ln_no)
                ln_tag = ("（" + ",".join("L%03d" % x for x in hit_lns[:5]) + "）") if hit_lns else ""
                supp_issues.append("本卷禁词「%s」命中 %d 处%s" % (w, body.count(w), ln_tag))
        # BUG FIXED: real fullwidth space \u3000 instead of literal "\\u3000"
        for w, label in (("\u3000", "全角空格"), ("下称", "细纲括注「下称」")):
            if w in body:
                supp_issues.append("%s %d 处" % (label, body.count(w)))
        if cfg.style.get("require_curly_quotes", True):
            n_ascii = len(re.findall(r"[\"']", body))
            if n_ascii:
                supp_issues.append("ASCII 引号 %d 个（对白只用弯引号）" % n_ascii)
        head_para_idx, head_para = next(((i, ln.strip()) for i, ln in enumerate(lines[1:], 2) if ln.strip()), (2, ""))
        if cfg.style.get("forbid_date_opening", True) and re.match(
            r"^[〇零一二三四五六七八九十0-9]{1,6}月|^[〇零一二三四五六七八九十0-9]{1,8}年|^\d{4}-", head_para
        ):
            issue_lines.add(head_para_idx)
            supp_issues.append("L%03d: 开场即日期「%s…」——时间须融进叙事，首段不得以裸日期开头" % (head_para_idx, head_para[:18]))
        g_issues, g_lines = prose_guards.run_guards(lines, a.chapter, guard_cfg)
        if g_issues:
            supp_issues.extend(g_issues)
            issue_lines.update(g_lines)

    if supp_issues:
        bad = 2

    ext_out, ext_rc = "", 0
    if a.ext:
        ecmd = [sys.executable, str(ENGINE_DIR / "check_prose_ext.py"), "--project", str(cfg.root)]
        if a.strict:
            ecmd.append("--strict")
        ecmd += files
        er = subprocess.run(ecmd, cwd=str(cfg.root), env=dict(os.environ, PYTHONIOENCODING="utf-8"), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        ext_out = er.stdout.decode("utf-8", "replace").strip()
        ext_rc = er.returncode
        if ext_rc != 0:
            bad = 2

    if a.json:
        payload = {
            "ok": bad == 0,
            "files": [cfg.rel_posix(x) for x in files],
            "prose_exit": r.returncode,
            "ext_exit": ext_rc,
            "supp_issues": supp_issues,
            "issue_lines": sorted(issue_lines),
            "prose_summary": prose_out,
            "ext_summary": ext_out,
        }
        out(json.dumps(payload, ensure_ascii=False, indent=1))
    else:
        out(prose_out)
        if supp_issues:
            out("ctx 补充检查失败（%d 项）：" % len(supp_issues))
            for x in supp_issues:
                out("  ← " + x)
        else:
            out("ctx 补充检查：标题行、本卷禁词（%d 个）、全角空格、ASCII 引号、开场日期均通过" % len(bans))
        if ext_out:
            out("--- 扩展质检 ---")
            out(ext_out)
    sys.exit(bad)


def cmd_style_proxy(a, cfg):
    cli = ["--project", str(cfg.root), a._mode] + list(a.files)
    if getattr(a, "apply", False):
        cli.append("--apply")
    if getattr(a, "write_card", False):
        cli.append("--write-card")
    if getattr(a, "json", False):
        cli.append("--json")
    r = subprocess.run(
        [sys.executable, "-X", "utf8", str(ENGINE_DIR / "style_profiler.py")] + cli,
        cwd=str(cfg.root),
        env=dict(os.environ, PYTHONIOENCODING="utf-8"),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    out(r.stdout.decode("utf-8", "replace").strip())
    sys.exit(r.returncode)


def cmd_validate_config(a, cfg):
    cfg_path = cfg.root / "novel.config.json"
    if not cfg_path.exists():
        errs = [f"未找到配置文件：{cfg_path.as_posix()}"]
    else:
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            errs = validate_config(raw)
        except Exception as ex:
            errs = [f"JSON 解析失败：{ex}"]
    if a.json:
        out(json.dumps({"ok": not errs, "config": cfg.rel_posix(cfg_path), "errors": errs}, ensure_ascii=False, indent=1))
    else:
        if errs:
            out("配置校验失败（%d 项）：" % len(errs))
            for e in errs:
                out("  ✗ " + e)
        else:
            out("配置校验通过：%s" % cfg.rel_posix(cfg_path))
    sys.exit(1 if errs else 0)


def cmd_publish(a, cfg):
    cli = ["--project", str(cfg.root), "--version", a.version]
    if a.volumes:
        cli += ["--volumes", a.volumes]
    if a.check_only:
        cli.append("--check-only")
    if a.force:
        cli.append("--force")
    if a.json:
        cli.append("--json")
    r = subprocess.run(
        [sys.executable, "-X", "utf8", str(ENGINE_DIR / "publish_release.py")] + cli,
        cwd=str(cfg.root),
        env=dict(os.environ, PYTHONIOENCODING="utf-8"),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    out(r.stdout.decode("utf-8", "replace").strip())
    sys.exit(r.returncode)


def cmd_dashboard(a, cfg):
    cli = ["--project", str(cfg.root)]
    if a.serve:
        cli.append("--serve")
    if a.bg:
        cli.append("--bg")
    if a.port:
        cli += ["--port", str(a.port)]
    if a.open:
        cli.append("--open")
    if a.json:
        cli.append("--json")
    r = subprocess.run(
        [sys.executable, "-X", "utf8", str(ENGINE_DIR / "workshop_dashboard.py")] + cli,
        cwd=str(cfg.root),
        env=dict(os.environ, PYTHONIOENCODING="utf-8"),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    out(r.stdout.decode("utf-8", "replace").strip())
    sys.exit(r.returncode)


def cmd_audit(a, cfg):
    ctx = load_ctx(cfg, a.volume)
    sizes, named, groups, people_n, hits, failed = [], Counter(), Counter(), [], Counter(), []
    for k in sorted(ctx.vols[a.volume].chapters):
        try:
            text, info = build_chapters(ctx, k, k, include_prev_tail=False)
        except Exception as e:  # noqa: BLE001
            failed.append((k, repr(e)[:160]))
            continue
        sizes.append(len(text))
        named.update(info["named"])
        groups.update(info["groups"])
        people_n.append(len(info["people"]))
        hits.update(info["hits"])
    sizes.sort()
    n = len(sizes) or 1
    out("卷%s：%d 章生成成功，%d 章失败" % (num_to_cn(a.volume), len(sizes), len(failed)))
    if sizes:
        out("单包字符：最小 %d｜中位 %d｜最大 %d｜合计 %d｜平均 %d" % (
            sizes[0], sizes[len(sizes) // 2], sizes[-1], sum(sizes), sum(sizes) // n))
        out("在场有档人数：平均 %.1f，最多 %d" % (sum(people_n) / n, max(people_n)))
    for k, e in failed:
        out("  失败 ch%d：%s" % (k, e))
    out("场景触发：%s" % ("、".join("%s %d" % kv for kv in hits.most_common()) or "无"))
    out("无档具名人物：%s" % ("、".join("%s %d" % kv for kv in named.most_common()) or "无"))


def main():
    ap = argparse.ArgumentParser(description="Novel Forge 按需上下文引擎与统一入口")
    ap.add_argument("--project", default=None, help="小说项目根目录（默认向上查找 novel.config.json）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init", help="初始化新项目目录与 novel.config.json")
    p.add_argument("--title", default="未命名长篇")
    p.add_argument("--protagonist", default="主角")
    p.add_argument("--volumes", type=int, default=3)
    p.add_argument("--acts", type=int, default=5)
    p.add_argument("--chapters-per-act", type=int, default=18)
    p.add_argument("--start-year", type=int, default=2025)
    p.add_argument("--currency", default="")
    p.add_argument("--enable-canon", action="store_true")
    p.add_argument("--enable-special-ledger", default="")
    p.add_argument("--force", action="store_true")

    p = sub.add_parser("chapter", help="生成正文写手单章（或连章）按需包")
    p.add_argument("--volume", type=int, required=True)
    p.add_argument("--chapter", type=int)
    p.add_argument("--chapters", nargs=2, type=int)
    p.add_argument("--stdout", action="store_true")
    p.add_argument("--force", action="store_true", help="跳过哈希缓存强制重出")
    p.add_argument("--no-prev-tail", action="store_true", help="不嵌入上一章末段衔接窗")
    p.set_defaults(fn=cmd_chapter)

    p = sub.add_parser("prose-review", help="生成单章超精简审稿包（较写手包瘦身 ~60%%）")
    p.add_argument("--volume", type=int, required=True)
    p.add_argument("--chapter", type=int, required=True)
    p.add_argument("--file", help="初稿文件路径（可选）")
    p.set_defaults(fn=cmd_prose_review)

    p = sub.add_parser("batch-review", help="生成连续多章正文连续性复核包")
    p.add_argument("--volume", type=int, required=True)
    p.add_argument("--from", dest="from_ch", type=int, required=True)
    p.add_argument("--to", dest="to_ch", type=int, required=True)
    p.set_defaults(fn=cmd_batch_review)

    p = sub.add_parser("get", help="中途现取单块信息")
    p.add_argument("kind", choices=["voice", "person", "clue", "chapter", "dossier", "style", "arch", "canon", "packet"])
    p.add_argument("key")
    p.add_argument("--volume", type=int, default=1)
    p.add_argument("--chapter", type=int, default=1)
    p.set_defaults(fn=cmd_get)

    p = sub.add_parser("index", help="查看文档目录与各节字符数")
    p.add_argument("paths", nargs="+")
    p.add_argument("--depth", type=int, default=2)
    p.add_argument("--grep")
    p.set_defaults(fn=cmd_index)

    p = sub.add_parser("check", help="正文自检门（禁词+钩子+标题+引号+全角空格+开场日期+可选扩展层）")
    p.add_argument("--volume", type=int, required=True)
    p.add_argument("--chapter", type=int, required=True)
    p.add_argument("--file")
    p.add_argument("--ext", action="store_true", help="同时运行扩展层质检 check_prose_ext")
    p.add_argument("--strict", action="store_true", help="扩展层格式阻塞项（括号/半角/开场日期）也判失败")
    p.add_argument("--json", action="store_true", help="输出结构化 JSON 供工作流脚本解析")
    p.set_defaults(fn=cmd_check)

    p = sub.add_parser("style-scan", help="0-Token 文风量化采样（提取句长/段落/对白/虚词/标点/感官指纹）")
    p.add_argument("files", nargs="+")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_style_proxy, _mode="scan")

    p = sub.add_parser("style-calibrate", help="从标杆/试写样章校准 novel.config.json 文风量化基线并生成指纹卡")
    p.add_argument("files", nargs="+")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--write-card", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_style_proxy, _mode="calibrate")

    p = sub.add_parser("style-drift", help="对照 novel.config.json 基线检测单章或多章文风漂移")
    p.add_argument("files", nargs="+")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_style_proxy, _mode="drift")

    p = sub.add_parser("act", help="生成分幕细纲写手包")
    p.add_argument("--volume", type=int, required=True)
    p.add_argument("--act", type=int, default=0, help="0＝全部幕")
    p.set_defaults(fn=ctx_packs.cmd_act)

    p = sub.add_parser("review", help="生成分幕复核包或卷级复核包")
    p.add_argument("--volume", type=int, required=True)
    p.add_argument("--outline", action="store_true")
    p.set_defaults(fn=ctx_packs.cmd_review)

    p = sub.add_parser("arch", help="生成卷架构师包 / 拼装架构分片 / 架构复核包")
    p.add_argument("--volume", type=int, required=True)
    p.add_argument("--join", action="store_true")
    p.add_argument("--review", action="store_true")
    p.set_defaults(fn=ctx_arch.cmd_arch)

    p = sub.add_parser("integrate", help="生成机械幕信息/附录A-C与整合者包")
    p.add_argument("--volume", type=int, required=True)
    p.add_argument("--dry", action="store_true")
    p.set_defaults(fn=ctx_integ.cmd_integrate)

    p = sub.add_parser("audit", help="全卷章包体检（不写文件）")
    p.add_argument("--volume", type=int, required=True)
    p.set_defaults(fn=cmd_audit)

    p = sub.add_parser("validate-config", help="强类型校验 novel.config.json 配置结构与字段合法性")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_validate_config)

    p = sub.add_parser("publish", help="完本整体质检并编译发布正式版（MD + TXT + release-manifest.json）")
    p.add_argument("--volumes", default=None, help="卷范围，如 1-3（默认全卷）")
    p.add_argument("--version", default="v1.0.0", help="发布版本号")
    p.add_argument("--check-only", action="store_true", help="仅执行完本整体质检不发布")
    p.add_argument("--force", action="store_true", help="忽略质检阻塞项强制发布")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_publish)

    p = sub.add_parser("dashboard", help="生成/刷新像素编辑部 3D 工坊看板快照或启动本地实时服务")
    p.add_argument("--serve", action="store_true", help="启动本地实时 HTTP 服务")
    p.add_argument("--bg", action="store_true", help="配合 --serve 在后台启动并立即返回 URL")
    p.add_argument("--port", type=int, default=0, help="监听端口（0=自动分配）")
    p.add_argument("--open", action="store_true", help="在默认浏览器打开看板")
    p.add_argument("--json", action="store_true", help="输出 JSON 元数据")
    p.set_defaults(fn=cmd_dashboard)

    # Allow --project before OR after subcommand
    argv = sys.argv[1:]
    proj = None
    cleaned = []
    i = 0
    while i < len(argv):
        if argv[i] == "--project" and i + 1 < len(argv):
            proj = argv[i + 1]
            i += 2
        elif argv[i].startswith("--project="):
            proj = argv[i].split("=", 1)[1]
            i += 1
        else:
            cleaned.append(argv[i])
            i += 1

    a = ap.parse_args(cleaned)
    if a.cmd == "init":
        currencies = [x.strip() for x in a.currency.replace("，", ",").split(",") if x.strip()] if a.currency else None
        root, created, skipped = init_project.init_project(
            proj or ".",
            title=a.title, protagonist=a.protagonist, volumes=a.volumes,
            acts=a.acts, chapters_per_act=a.chapters_per_act, start_year=a.start_year,
            currencies=currencies, enable_canon=a.enable_canon,
            special_ledger_name=a.enable_special_ledger, force=a.force,
        )
        out("初始化完成：%s（新建 %d，跳过 %d）" % (root, len(created), len(skipped)))
        return

    cfg = load_config(proj)
    a.fn(a, cfg)


if __name__ == "__main__":
    main()
