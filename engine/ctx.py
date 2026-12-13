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
import hashlib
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

from config_loader import ParamError, atomic_write_text, load_config, num_to_cn, validate_config  # noqa: E402
from ctx_cards import Ctx  # noqa: E402
from ctx_lib import Arch, Doc, Manual, Outline, codes  # noqa: E402
from ctx_style import StyleEngine  # noqa: E402
from ctx_voice import events, stage_text  # noqa: E402
import ctx_arch  # noqa: E402
import ctx_integ  # noqa: E402
import ctx_packs  # noqa: E402
import ctx_prose_review  # noqa: E402
import init_project  # noqa: E402
import living_artifacts  # noqa: E402
import manuscript_qc as mqc  # noqa: E402
import narrative_compiler as nc  # noqa: E402
import platform_sync  # noqa: E402
import narrative_telemetry as nt  # noqa: E402
import prose_guards  # noqa: E402
import style_profiler  # noqa: E402
import world_kernel as wk  # noqa: E402


_REAL_STDERR = sys.stderr
_DIAG = []  # --json 模式下截住的诊断文本：随 JSON 的 diagnostics 字段输出，调用方把 stderr 并进 stdout 也能解析


class _DiagTap(io.TextIOBase):
    """--json 模式下顶替 sys.stderr：写进来的诊断文本只进 _DIAG，不落管道。"""

    encoding = "utf-8"
    errors = "replace"

    def write(self, s):
        if s:
            _DIAG.extend(ln for ln in s.splitlines() if ln.strip())
        return len(s)

    def isatty(self):
        try:
            return _REAL_STDERR.isatty()
        except Exception:
            return False


def out(*xs):
    sys.stdout.reconfigure(encoding="utf-8")
    if _DIAG and len(xs) == 1 and isinstance(xs[0], str) and xs[0].lstrip()[:1] in ("{", "["):
        try:
            obj = json.loads(xs[0])
        except ValueError:
            obj = None
        if isinstance(obj, dict):
            diag = obj.setdefault("diagnostics", [])
            if isinstance(diag, list):
                diag.extend(_DIAG)
            _DIAG.clear()
            xs = (json.dumps(obj, ensure_ascii=False, indent=1),)
    print(*xs)


def _child_stderr(a):
    """调用子进程的命令用：--json 时子进程 stderr 单独捕获后交给 _relay_stderr（不并进 stdout）；文本模式照旧并流。"""
    return subprocess.PIPE if getattr(a, "json", False) else subprocess.STDOUT


def _relay_stderr(r):
    """把子进程 stderr 交给当前 sys.stderr（--json 下是 _DiagTap，随 JSON 输出；文本模式下 r.stderr 为 None）。"""
    if getattr(r, "stderr", None):
        sys.stderr.write(r.stderr.decode("utf-8", "replace"))


def param_error(msg, as_json=False):
    """参数错误统一出口：JSON 输出的命令回 {ok:false,error} 并以 2 退出（合并流下仍是合法 JSON），文本命令直接提示。"""
    if as_json:
        out(json.dumps({"ok": False, "error": msg}, ensure_ascii=False))
        sys.exit(2)
    sys.exit(msg)


def write(path, text):
    # 原子写：临时名带 pid+随机后缀（并发 chapter 进程互不抢占），目标被占用时短暂重试，避免留下半截章包
    atomic_write_text(path, text)
    return len(text), text.count("\n")


_OUTLINE_CACHE = {}


def _file_stamp(p):
    """文件指纹 (路径, mtime_ns, size)；读取失败以 None 标记（等价于视为未变）。"""
    try:
        st = Path(p).stat()
        return (str(p), st.st_mtime_ns, st.st_size)
    except OSError:
        return (str(p), None, None)


def load_ctx(cfg, volume):
    # 细纲解析缓存：键含 novel.config.json、第 1..V 卷细纲与各卷 ctx_cards_extra.md（Outline 会把它并入 people）的
    # (mtime, size)，任一变化（含文件出现/消失）即失效重析。
    # Outline 构造后全库只读（调用方仅查询 chapters/people/clues），故直接缓存实例，不做防御性拷贝。
    key = (_file_stamp(cfg.config_path),) + tuple(
        _file_stamp(p) for v in range(1, volume + 1)
        for p in (cfg.volume_outline_path(v), cfg.volume_work_dir(v) / "ctx_cards_extra.md")
    )
    vols = _OUTLINE_CACHE.get(key)
    if vols is None:
        vols = {v: o for v in range(1, volume + 1) for o in [Outline(v, cfg)] if o.ok}
        _OUTLINE_CACHE[key] = vols
    if volume not in vols:
        sys.exit("找不到第%s卷细纲：%s" % (num_to_cn(volume), cfg.volume_outline_path(volume)))
    arch = Arch(volume, cfg)
    return Ctx(volume, vols, Manual(cfg), arch if arch.ok else None, cfg)


def join_mods(mods):
    return "\n\n".join("### %s\n\n%s" % (name, text) for name, text in mods if text)


def deliver_text(cfg, volume, lo, hi, chs):
    pdir = cfg.rel_posix(cfg.prose_dir(volume))
    lines = [
        "- **写哪里**：`%s/%s`；首行 `# 第 K 章 章名`（章名照细纲，不带书名号、反引号与「幕末／终章」），其下纯中文正文、段间空行；严禁在正文中使用任何 Markdown 或 LaTeX 排版语法（禁止 `**粗体**`、`*斜体*`、反引号、`$...$` 数学公式与 `\\%%`/`\\rightarrow`、`> 引用块`、`- / * / 1.` 列表、`---` 分隔线、`| 表格 |` 与 `##` 子标题，系统面板/文档统一用【】与纯段落表达）。" % (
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


def _resolve_pov_actor(cfg, arch, lo, other, present, named):
    """解析本章实际视点人物：他人视角章优先取架构标记/在场首位非主角人物，避免硬编码主角。"""
    protag = str(cfg.book.get("protagonist") or "")
    if not other:
        return protag
    if arch is not None and arch.ok:
        r = arch.rows.get(lo)
        if r:
            tag_txt = (r[1] if len(r) > 1 else "") + " " + (r[8] if len(r) > 8 else "")
            for p in present:
                if p["display"] and p["display"] != protag and p["display"] in tag_txt:
                    return p["display"]
            m = re.search(r"他人视角\s*[：:·（(]\s*([^\s）)，,；;、]+)", tag_txt)
            if m:
                return m.group(1).strip()
    non_protag = [p["display"] for p in present if p["display"] and p["display"] != protag]
    if non_protag:
        return non_protag[0]
    if present:
        return present[0]["display"]
    if named:
        return named[0]
    return protag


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
        prev_loc = cfg.prev_chapter(V, lo)  # 上一章所在 (卷, 章)：连续编号跨卷书的卷首章要回查上一卷末章
        if prev_loc:
            prev_v, prev_ch = prev_loc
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

    # v2 事件溯源世界内核：若项目启用 ledger/events，自动注入规范指纹哈希（冻结前缀，审计用途）+ 最小因果光锥 + 认知迷雾锁 + 伏笔雷达
    if wk.has_world_ledger(cfg):
        pov_actor = _resolve_pov_actor(cfg, a, lo, other, present, named)
        lc = nc.compile_light_cone(
            cfg, V, lo,
            pov=pov_actor,
            present_actors=[p["display"] for p in present],
        )
        prev_tail_block = "\n\n### 世界内核因果光锥与认知迷雾（0-Token MVCC）\n\n" + lc["markdown"] + prev_tail_block

    # v2.1 零和博弈 Action Lock 与 Beat Spec 自动注入（若已预演落盘）
    al_p = nc.action_lock_path(cfg, V, lo)
    if al_p.exists():
        try:
            al_data = json.loads(al_p.read_text(encoding="utf-8"))
            prev_tail_block = "\n\n### 零和博弈 Action Lock（必遵动作与暴露边界）\n\n" + nc.format_action_lock_markdown(al_data) + prev_tail_block
        except Exception:
            pass
    bs_p = nc.beat_spec_path(cfg, V, lo)
    if bs_p.exists():
        try:
            bs_data = json.loads(bs_p.read_text(encoding="utf-8"))
            blines = [
                f"- 节拍 {b['seq']} [{b['role']}]（上限 {b['max_chars']} 字）：{b['objective']}"
                for b in (bs_data.get("beats") or [])
            ]
            if blines:
                prev_tail_block = (
                    f"\n\n### 单章节拍规约 Beat Spec（Lane {bs_data.get('lane', 'B')}｜模式={bs_data.get('mode', 'forward')}）\n\n"
                    + "\n".join(blines)
                ) + prev_tail_block
        except Exception:
            pass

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
        hard_list.append(("开场禁令", "正文首段不得以裸日期或报时开头（「×月×日」「×年」「YYYY-MM-DD」「周日晚，二十一点三十分。」「凌晨两点十五分，…」一律禁用）。必须以动作、声音、物件或对白切入，时间自然融进叙事。"))
        selfcheck_list.append(("开场日期/报时检查", "首段若以裸日期或时钟报时开头 → 不通过。"))

    note = "写每句对白前看该人声纹卡；只写卡上人物的台词。轨迹、称谓与分期均已机械截断至本章，不含未来信息。"
    # Prefix Cache 排布：全卷静态不变区块（§6–§9）置于动态区块（§1–§5）之前，最大化跨章前缀缓存命中率
    blocks = [
        ("6 文风·恒载核心", join_mods(st["core"]) or "（未配置文风守则，按简洁写实标准执行。）"),
        ("7 硬约束", join_mods(hard_list)),
        ("8 交稿前自检", join_mods(selfcheck_list)),
        ("6 文风·正反例锚点", join_mods(st.get("exemplars", [])) or "（未配置 docs/文风正反例.md；建议试写前三章后沉淀标杆正反例。）"),
        ("6 文风·场景模块", join_mods(st["scene"]) or "（本章未触发专项场景模块。）"),
        ("9 交稿与现取", deliver_text(cfg, V, lo, hi, chs)),
        ("1 本章细纲", outline_body),
        ("2 截至本章", ctx.state_text(lo, present) + prev_tail_block),
        ("3 在场人物卡", "（%d 人）%s\n\n%s" % (len(present), note, "\n\n".join(ctx.card_text(p, k, present) for p in present))),
        ("4 同场区分键", ctx.pairs_text(present) or "（手册未列本章同场对照对；按各人声纹卡区分，叙述不借人物口癖。）"),
        ("5 本章线索卡", ctx.clue_text(ids, lo, hi) if ids else "（线索栏无编号。）"),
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
    if a.chapter is not None:
        lo, hi = a.chapter, a.chapter
    else:
        if a.chapters[0] > a.chapters[1]:
            sys.exit("chapter 参数错误：--chapters 需升序区间（前小后大），当前 %d %d；示例：--chapters 3 5" % tuple(a.chapters))
        lo, hi = a.chapters
    name = "ch%03d.md" % lo if lo == hi else "ch%03d-%03d.md" % (lo, hi)
    path = cfg.volume_work_dir(a.volume) / "ctx" / name

    deps = [
        cfg.config_path,
        cfg.volume_outline_path(a.volume),
        cfg.volume_arch_path(a.volume),
        cfg.path("style_guide"),
        cfg.path("style_profile"),
        cfg.path("style_exemplars"),
        cfg.path("voice_manual"),
        cfg.path("voice_stages"),
        cfg.volume_work_dir(a.volume) / "ctx_cards_extra.md",
    ]
    # 前卷细纲与人物卡也进缓存键：章包经 load_ctx 装载第 1..V 全部卷并遍历前卷人物/线索，前卷改纲/加卡必须重出章包。
    # 依赖不存在时照样计入（cache_key 记为 missing）：依赖文件出现或消失都要让缓存失效。
    for pv in range(1, a.volume):
        deps.append(cfg.volume_outline_path(pv))
        deps.append(cfg.volume_work_dir(pv) / "ctx_cards_extra.md")
    prev_loc = cfg.prev_chapter(a.volume, lo)  # 连续编号跨卷书：卷首章的上一章在上一卷
    if prev_loc and not a.no_prev_tail:
        deps.append(ctx_prose_review.find_prose_file(cfg, *prev_loc))
    # 单章终态哈希：只哈希 prev_ch 对应的 end_state 值（无前章/无终态则空串），避免写后章更新 end_states.json mtime 误失效前章缓存
    _, _prev_es_txt = prose_guards.load_prev_end_state(cfg, a.volume, lo)
    _es_hash = hashlib.sha256(_prev_es_txt.encode("utf-8")).hexdigest()[:16] if _prev_es_txt else ""
    if wk.has_world_ledger(cfg):
        deps.extend(sorted(wk.events_dir(cfg).glob("*.jsonl")))
        if wk.world_rules_path(cfg).exists():
            deps.append(wk.world_rules_path(cfg))
    for opt_p in (nc.action_lock_path(cfg, a.volume, lo), nc.beat_spec_path(cfg, a.volume, lo)):
        if opt_p.exists():
            deps.append(opt_p)
    ckey = cfg.cache_key("chapter", deps, extra=f"v={a.volume}:{lo}-{hi}:pt={not a.no_prev_tail}:la={cfg.budget.get('include_lookahead', True)}:es={_es_hash}")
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
    if a.from_ch > a.to_ch:
        sys.exit("batch-review 参数错误：--from %d 大于 --to %d，请写升序区间；示例：--from 3 --to 5" % (a.from_ch, a.to_ch))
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
        head, sep, tail = key.partition(":")
        k_part = tail if sep else key  # 无卷前缀时整键即章键
        try:
            v = int(head) if sep else a.volume
            lo_s, _, hi_s = k_part.partition("-")
            lo, hi = int(lo_s), int(hi_s or lo_s)
        except ValueError:
            sys.exit(
                "get chapter 键「%s」无法解析为章号：应为「章」或「卷:章」，章支持单章或升序区间；"
                "合法示例：12、2:12、2:10-14（反向区间如 5-3 请改写为 3-5）" % key
            )
        if hi < lo:
            sys.exit("get chapter 键「%s」是反向区间（%d > %d），请写升序区间，如：%d-%d" % (key, lo, hi, hi, lo))
        if hi - lo >= 100:  # 区间宽度上限：一次误传即把上下文冲爆
            param_error("get chapter 键「%s」区间过宽（%d 章）：单次至多取 100 章，请分段取用，如：%d-%d" % (key, hi - lo + 1, lo, lo + 99))
        o = ctx.vols.get(v) or Outline(v, cfg)
        if not o.ok:
            sys.exit("没有第%s卷细纲" % num_to_cn(v))
        for n in range(lo, hi + 1):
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
            try:
                v_head = int(head)
            except ValueError:
                sys.exit(
                    "get clue 键「%s」的卷前缀「%s」不是数字：应为「卷:线索编号」或单「线索编号」；"
                    "合法示例：S3、C12、2:S5（第2卷的 S3）" % (key, head)
                )
            ctx, key = load_ctx(cfg, v_head), tail
        ids = codes(key, cfg.style.get("clue_prefixes", "SCRU"))
        if not ids:  # 键解析不出任何线索编号（如 s1、hello）：明确报错，不静默空输出
            param_error(
                "get clue 键「%s」无法解析为线索编号：应为「卷:线索编号」或单「线索编号」，编号 = 前缀字母（本项目：%s，区分大小写）+ 数字；"
                "合法示例：S3、C12、S1-S3、2:S5（第2卷的 S3）" % (key, cfg.style.get("clue_prefixes", "SCRU"))
            )
        out(ctx.clue_text(ids, a.chapter, a.chapter))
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
        # 入口即解析为绝对路径：子进程 cwd=项目根、父进程按进程 cwd，两处解析必须一致
        files = [str(Path(a.file).expanduser().resolve())]
    else:
        found = ctx_prose_review.find_prose_files(cfg, a.volume, a.chapter)
        if len(found) > 1:
            dup_files = [p.name for p in found]
        files = [str(ctx_prose_review.pick_prose_file(found))] if found else []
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
    r = subprocess.run(cmd, cwd=str(cfg.root), env=dict(os.environ, PYTHONIOENCODING="utf-8"), stdout=subprocess.PIPE, stderr=_child_stderr(a))
    _relay_stderr(r)
    prose_out = r.stdout.decode("utf-8", "replace").strip()
    bad = r.returncode

    bans = vol_bans(cfg, a.volume, a.chapter)
    guard_cfg = prose_guards.load_guard_config(cfg, a.volume)
    # 禁词扫描前剥离 END_STATE 终态块：终态核对行属机器对账不是正文，混入会误报禁词
    # （依赖 prose_guards.strip_end_state_lines(lines: list[str]) -> list[str]，并行开发未落地时按原行扫描）
    strip_es = getattr(prose_guards, "strip_end_state_lines", None)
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
        scan_lines = strip_es(lines) if strip_es else lines
        scan_body = "\n".join(scan_lines[1:])
        for w in bans:
            if w and w in scan_body:
                hit_lns = [i for i, ln in enumerate(scan_lines[1:], 2) if w in ln]
                for ln_no in hit_lns[:5]:
                    issue_lines.add(ln_no)
                ln_tag = ("（" + ",".join("L%03d" % x for x in hit_lns[:5]) + "）") if hit_lns else ""
                supp_issues.append("本卷禁词「%s」命中 %d 处%s" % (w, scan_body.count(w), ln_tag))
        # BUG FIXED: real fullwidth space \u3000 instead of literal "\\u3000"
        # 全角空格 /「下称」/ ASCII 引号三项同样扫描剥离终态块后的正文：终态核对行里的写法不算正文问题
        for w, label in (("\u3000", "全角空格"), ("下称", "细纲括注「下称」")):
            if w in scan_body:
                supp_issues.append("%s %d 处" % (label, scan_body.count(w)))
        if cfg.style.get("require_curly_quotes", True):
            n_ascii = len(re.findall(r"[\"']", scan_body))
            if n_ascii:
                supp_issues.append("ASCII 引号 %d 个（对白只用弯引号）" % n_ascii)
        if cfg.style.get("forbid_date_opening", True):
            t_hit = prose_guards.detect_time_opening(lines)
            if t_hit:
                issue_lines.add(t_hit["line"])
                supp_issues.append("L%03d: 开场即日期/报时「%s…」——时间须融进叙事，首段不得以裸日期或报时开头" % (t_hit["line"], t_hit["snippet"][:24]))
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
        er = subprocess.run(ecmd, cwd=str(cfg.root), env=dict(os.environ, PYTHONIOENCODING="utf-8"), stdout=subprocess.PIPE, stderr=_child_stderr(a))
        _relay_stderr(er)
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
        stdout=subprocess.PIPE, stderr=_child_stderr(a),
    )
    _relay_stderr(r)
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
    if getattr(a, "skip_deep_qc", False):
        cli.append("--skip-deep-qc")
    if a.force:
        cli.append("--force")
    if a.json:
        cli.append("--json")
    r = subprocess.run(
        [sys.executable, "-X", "utf8", str(ENGINE_DIR / "publish_release.py")] + cli,
        cwd=str(cfg.root),
        env=dict(os.environ, PYTHONIOENCODING="utf-8"),
        stdout=subprocess.PIPE, stderr=_child_stderr(a),
    )
    _relay_stderr(r)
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
        stdout=subprocess.PIPE, stderr=_child_stderr(a),
    )
    _relay_stderr(r)
    out(r.stdout.decode("utf-8", "replace").strip())
    sys.exit(r.returncode)


def cmd_world_init(a, cfg):
    created = wk.init_world_ledger(cfg, force=a.force)
    if a.json:
        out(json.dumps({"ok": True, "created": created}, ensure_ascii=False, indent=1))
    else:
        out("v2 世界内核初始化完成：%s" % (", ".join(created) if created else "已存在（未覆盖）"))


def cmd_world_state(a, cfg):
    tick = a.tick if a.tick is not None else (wk.chapter_to_tick(cfg, a.volume, a.chapter) if a.chapter is not None else None)
    conn, violations, _ = wk.materialize(cfg, up_to_tick=tick)
    snap = wk.snapshot_dict(conn, tick=tick, pov=a.pov)
    conn.close()
    snap["violations"] = violations
    snap["ok"] = len(violations) == 0
    if a.json:
        out(json.dumps(snap, ensure_ascii=False, indent=1))
    else:
        out("MVCC 切面 tick=%s｜实体 %d｜道具 %d｜事实 %d｜伏笔 %d｜违规 %d" % (
            tick, len(snap["entities"]), len(snap["items"]), len(snap["facts"]), len(snap["foreshadowing"]), len(violations)))
        for v in violations[:20]:
            out("  ✗ " + v)
    sys.exit(0 if snap["ok"] else 2)


def cmd_world_event(a, cfg):
    payload = json.loads(Path(a.file).read_text(encoding="utf-8"))
    if isinstance(payload, dict) and ("require" in payload or "ensure" in payload):
        res = nc.dry_run_contract(cfg, payload)
        if a.commit and res["ok"] and res["risk_level"] != "RED":
            evs = nc.normalize_contract_events(cfg, payload)  # 补齐卷 / 章 / tick：落盘的必须是预演通过的那一份
            res["committed"] = wk.append_events(cfg, evs, volume=int(payload.get("volume", 1)))
        if a.json:
            out(json.dumps(res, ensure_ascii=False, indent=1))
        else:
            out("契约预演：%s｜风险=%s｜动作=%s" % ("PASS" if res["ok"] else "BLOCKED", res["risk_level"], res["merge_action"]))
            for v in res["violations"]:
                out("  ✗ " + v)
        sys.exit(0 if res["ok"] else 2)
    evs = payload if isinstance(payload, list) else [payload]
    # 只拿「本次提交新增的违规」定夺：materialize 返回的是全部违规，账本里只要有一条存量违规，
    # 与它无关的日常事件也会被永久拒绝。做法同 simulate_retcon_branch：先重放原账本取基线，再做差集。
    base_conn, base_violations, _ = wk.materialize(cfg)
    base_conn.close()
    baseline = set(base_violations)
    conn, all_violations, _ = wk.materialize(cfg, extra_events=evs)
    conn.close()
    violations = [v for v in all_violations if v not in baseline]
    res = {"violations": violations, "pre_existing_violations": len(baseline)}
    if a.dry_run:
        res.update(ok=not violations, dry_run=True)
    elif violations and not a.force:
        res.update(ok=False, committed=[])
    else:
        res.update(ok=True, committed=wk.append_events(cfg, evs))
    out(json.dumps(res, ensure_ascii=False, indent=1))
    sys.exit(0 if res["ok"] else 2)


def cmd_world_tick(a, cfg):
    gen = wk.run_offscreen_world_tick(cfg, a.tick, volume=a.volume, chapter=a.chapter, dry_run=a.dry_run)
    out(json.dumps({"ok": True, "tick": a.tick, "dry_run": a.dry_run, "generated": gen}, ensure_ascii=False, indent=1))


def cmd_retcon_impact(a, cfg):
    res = nc.analyze_retcon_impact(cfg, a.event)
    if a.json:
        out(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        if not res.get("ok"):
            sys.exit(res.get("error", "分析失败"))
        out("改纲蝴蝶效应 [%s]：波及 %d 章（安全免动 %d 章，波及比 %.1f%%）" % (
            a.event, len(res["affected_chapters"]), len(res["proven_safe_chapters"]), res["blast_radius_ratio"] * 100))
        for sp in res["surgical_plan"]:
            out("  → 卷%d 第%d章：%s" % (sp["volume"], sp["chapter"], ", ".join(sp["events"])))
    sys.exit(0 if res.get("ok") else 2)


def cmd_pacing(a, cfg):
    if a.to_ch is not None and a.to_ch < a.from_ch:
        param_error("pacing 参数错误：--from %d 大于 --to %d，请写升序区间；示例：--from %d --to %d" % (a.from_ch, a.to_ch, a.to_ch, a.from_ch), as_json=bool(a.json))
    pdir = cfg.prose_dir(a.volume)
    scanned = ctx_prose_review.scan_prose_dir(pdir)
    chs = sorted(c for c in scanned if c >= a.from_ch and (a.to_ch is None or c <= a.to_ch))
    sigs = []
    for c in chs:
        s = nt.measure_chapter_signals(scanned[c])
        s["chapter"] = c
        sigs.append(s)
    total_v = cfg.volume_total_chapters(a.volume)
    pid = nt.compute_pacing_pid(sigs, total_chapters=total_v)
    cur_tick = wk.chapter_to_tick(cfg, a.volume, chs[-1] if chs else 1)
    radar = nt.scan_foreshadowing_radar(cfg, cur_tick)
    lane = nt.route_chapter_lane(cfg, a.volume, (chs[-1] + 1) if chs else 1, pid.get("directives"), radar.get("alerts"))
    arc_check = {"ok": True, "alerts": []}
    if wk.has_world_ledger(cfg):
        conn, _, _ = wk.materialize(cfg)
        arc_rows = [
            dict(zip(("id", "volume", "act", "conflict_type", "win_mechanism", "arena_type", "emotional_core", "ending_valence"), r))
            for r in conn.execute("SELECT id, volume, act, conflict_type, win_mechanism, arena_type, emotional_core, ending_valence FROM arc_tags ORDER BY volume, act").fetchall()
        ]
        conn.close()
        if arc_rows:
            arc_check = nt.check_arc_repetition(arc_rows)
    res = {"volume": a.volume, "chapters_analyzed": len(sigs), "pid": pid, "foreshadowing_radar": radar, "arc_repetition": arc_check, "next_chapter_lane": lane, "signals": sigs[-10:]}
    if a.json:
        out(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        out("卷%s 节奏 PID（已分析 %d 章）：%s｜下章建议车道：Lane %s（%s）" % (
            num_to_cn(a.volume), len(sigs), pid.get("status"), lane["lane"], "；".join(lane["reasons"])))
        for d in pid.get("directives") or []:
            out("  [%s] %s → %s" % (d["code"], d["reason"], d["action"]))


def cmd_voice_test(a, cfg):
    if a.to_ch is not None and a.to_ch < a.from_ch:
        param_error("voice-test 参数错误：--from %d 大于 --to %d，请写升序区间；示例：--from %d --to %d" % (a.from_ch, a.to_ch, a.to_ch, a.from_ch), as_json=True)
    pdir = cfg.prose_dir(a.volume)
    scanned = ctx_prose_review.scan_prose_dir(pdir)
    files = [scanned[c] for c in sorted(scanned) if c >= a.from_ch and (a.to_ch is None or c <= a.to_ch)]
    cast = [x.strip() for x in re.split(r"[，,\s]+", a.cast) if x.strip()]
    res = nt.analyze_voices_and_build_blind_test(files, cast)
    out(json.dumps(res, ensure_ascii=False, indent=1))


def cmd_economy_sim(a, cfg):
    spec = json.loads(Path(a.spec).read_text(encoding="utf-8")) if a.spec else {"chapters": a.chapters, "trials": a.trials}
    res = nt.simulate_economy_power(spec)
    out(json.dumps(res, ensure_ascii=False, indent=1))
    sys.exit(0 if res["ok"] else 2)


def cmd_taste_mine(a, cfg):
    before_txt = Path(a.before).read_text(encoding="utf-8")
    after_txt = Path(a.after).read_text(encoding="utf-8")
    res = nt.mine_author_taste(cfg, before_txt, after_txt, source_label=Path(a.after).name, save=not a.dry_run)
    out(json.dumps(res, ensure_ascii=False, indent=1))


def cmd_wiki(a, cfg):
    res = living_artifacts.build_antispoiler_wiki(cfg, out_path=a.out)
    out(json.dumps(res, ensure_ascii=False, indent=1) if a.json else f"防剧透动态百科已编译：{res['path']}（{res['event_count']} 事件，最高进度 Ch.{res['max_tick']}）")


def cmd_companion(a, cfg):
    pf = a.file or ctx_prose_review.find_prose_file(cfg, a.volume, a.chapter)
    res = living_artifacts.export_companion_manifest(cfg, a.volume, a.chapter, prose_path=pf, out_path=a.out)
    out(json.dumps(res, ensure_ascii=False, indent=1) if a.json else f"多模态伴生资产已导出：{res['output_path']}（在场视觉卡 {len(res['visual_cast_state'])}，对白 {res['dialogue_cues_count']} 句）")


def cmd_beat_spec(a, cfg):
    broken = json.loads(Path(a.broken_asserts).read_text(encoding="utf-8")) if a.broken_asserts else None
    res = nc.compile_beat_spec(cfg, a.volume, a.chapter, pov=a.pov or "", broken_asserts=broken, save=a.save)
    out(json.dumps(res, ensure_ascii=False, indent=1))


def cmd_wargame(a, cfg):
    if a.lock:
        spec = json.loads(Path(a.lock).read_text(encoding="utf-8"))
        res = nc.validate_and_save_action_lock(cfg, a.volume, a.chapter, spec, save=not a.dry_run)
        out(json.dumps(res, ensure_ascii=False, indent=1))
        sys.exit(0 if res["ok"] else 2)
    actors = [x.strip() for x in re.split(r"[，,\s]+", a.actors or "") if x.strip()]
    stakes = json.loads(Path(a.stakes).read_text(encoding="utf-8")) if a.stakes else {}
    res = nc.compile_wargame_sandbox(cfg, a.volume, a.chapter, actors, conflict_scene=a.scene or "", stakes_map=stakes)
    out(json.dumps(res, ensure_ascii=False, indent=1))


def cmd_lsp_verify(a, cfg):
    pf = a.file or ctx_prose_review.find_prose_file(cfg, a.volume, a.chapter)
    contract = json.loads(Path(a.contract).read_text(encoding="utf-8")) if a.contract else None
    res = nc.emit_verified_ast(cfg, a.volume, a.chapter, pf or "", contract=contract)
    out(json.dumps(res, ensure_ascii=False, indent=1))
    sys.exit(0 if res["verified"] else 2)


def cmd_retcon_branch(a, cfg):
    rep = json.loads(Path(a.patch).read_text(encoding="utf-8")) if a.patch else None
    res = nc.simulate_retcon_branch(cfg, a.event, replacement_event=rep, delete_anchor=a.delete, export_branch_path=a.export_branch)
    out(json.dumps(res, ensure_ascii=False, indent=1))
    sys.exit(0 if res.get("ok") else 2)


def cmd_qc_sweep(a, cfg):
    res = mqc.sweep_manuscript(cfg, source=a.source, volumes=a.volumes, write_reports=not a.no_write)
    if a.json:
        out(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        st = res["length"].get("stats") or {}
        ac = res.get("ai_cliches") or {}
        out(
            "完本 0-Token 扫雷：%d 章 / %d 字｜模式=%s｜硬阻塞 %d｜提示 %d｜形近漂移 %d｜人物蒸发 %d｜AI句式 %d｜黄金10%% %d 章 → %s"
            % (
                st.get("total_chapters", 0), st.get("total_chars", 0), res["recommended_qc_mode"],
                res["hard_blocker_count"], res["advisory_count"], len(res["entity_drift"]),
                len(res["character_evaporation"]), ac.get("hit_count", 0),
                res["golden_10"]["golden_count"], res.get("report_md", "内存模式"),
            )
        )
    sys.exit(0 if res["ok_hard_gates"] else 2)


def cmd_polish_plan(a, cfg):
    res = mqc.build_length_deai_plan(
        cfg,
        source=a.source,
        volumes=a.volumes,
        min_chars=a.min_chars,
        target_buffer=a.target_buffer,
        out_json=a.out,
    )
    if a.json:
        out(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        top_ai = "、".join("%s×%d" % (k, v) for k, v in list((res.get("ai_by_type") or {}).items())[:6]) or "无"
        out(
            "精修清单生成完成（门槛 %d 字，目标 +%d）：短章 %d 章｜纯去AI %d 章｜合并 %d 章｜AI句式 %d 处（%s）%s"
            % (
                res["min_chars"], res["target_buffer"], res["short_count"], res["ai_only_count"],
                res["union_count"], res["ai_hit_count"], top_ai,
                (" → %s" % res["plan_path"]) if res.get("plan_path") else "",
            )
        )


def cmd_qc_chunk(a, cfg):
    loaded = mqc.load_manuscript_chapters(cfg, source=a.source, volumes=a.volumes)
    res = mqc.chunk_manuscript(cfg, loaded["chapters"], out_dir=a.out, target_chars=a.chunk_chars)
    if a.json:
        out(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        out("Map 切片完成：%d 章 / %d 字 → %d 批（每批约 %d 字）→ %s" % (
            res["total_chapters"], res["total_chars"], res["batch_count"], res["target_chars"], res["manifest_path"]))


def cmd_qc_prompts(a, cfg):
    tot_ch, tot_c, g_md = 0, 0, ""
    try:
        loaded = mqc.load_manuscript_chapters(cfg, source=a.source, volumes=a.volumes)
        tot_ch = len(loaded["chapters"])
        tot_c = sum(c["chars"] for c in loaded["chapters"])
        g_md = mqc.build_canonical_entity_glossary(cfg, loaded["chapters"])["markdown"]
    except Exception:
        pass
    res = mqc.export_qc_prompt_kit(cfg, out_dir=a.out, total_chars=tot_c, total_chapters=tot_ch, glossary_md=g_md)
    if a.json:
        out(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        out("完本质检提示词包已导出（%d 份）→ %s" % (len(res["files"]), res["output_dir"]))


def cmd_qc_grep(a, cfg):
    loaded = mqc.load_manuscript_chapters(cfg, source=a.source, volumes=a.volumes)
    kws = [x.strip() for x in re.split(r"[，,\s/]+", a.keywords) if x.strip()]
    res = mqc.verify_keywords_in_manuscript(loaded["chapters"], kws)
    if a.json:
        out(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        for item in res["results"]:
            out("「%s」：命中 %d 次 / %d 章｜章位：%s" % (
                item["keyword"], item["total_hits"], item["chapter_count"], ", ".join(item["chapters"][:10]) or "无"))


def cmd_import_prose(a, cfg):
    res = platform_sync.import_prose(cfg, source=a.source, calibrate_length=a.calibrate_length)
    if a.json:
        out(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        if not res.get("ok"):
            sys.exit(res.get("error", "导入失败"))
        msg = "存量正文导入完成：%d 章（字数 %d—%d）" % (
            res["imported_chapters"], res["min_chars"], res["max_chars"]
        )
        if res.get("calibrated_config"):
            msg += "｜已校准字数门=%s" % res["calibrated_config"]
        out(msg)
        for w in res.get("warnings") or []:  # 冲突 / 重复章号逐条提示，不藏在 JSON 里
            out("  ⚠ " + w)


def cmd_sync_export(a, cfg):
    res = platform_sync.sync_export(cfg, out_dir=a.out, full_name=a.full_name)
    if a.json:
        out(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        out("纯净 TXT 导出完成：%d 章 / %d 字 → %s（全本：%s）" % (
            res["chapters"], res["non_ws_chars"], res["output_dir"], res["full_txt"]
        ))


def cmd_platform_diff(a, cfg):
    res = platform_sync.diff_platform_export(
        cfg, export_file=a.export_file, git_base=a.git_base, txt_dir=a.txt_dir
    )
    if a.out_md and res.get("git_replacement"):
        mp = Path(a.out_md)
        if not mp.is_absolute():
            mp = cfg.root / mp
        mp.parent.mkdir(parents=True, exist_ok=True)
        mp.write_text(res["git_replacement"]["markdown_table"], encoding="utf-8", newline="\n")
        res["git_replacement"]["saved_md"] = cfg.rel_posix(mp)
    if a.json:
        out(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        if not res.get("ok"):
            sys.exit(res.get("error", "核对失败"))
        ec = res.get("export_check")
        if ec:
            out("导出稿核对：%d 章 vs 本地 %d 章｜完全一致=%s｜缺章=%d｜标题差=%d｜正文差=%d｜粘重段落=%d" % (
                ec["parsed_chapters"], ec["local_chapters"], ec["exact_match"],
                len(ec["missing_in_export"]), len(ec["title_diffs"]),
                len(ec["body_diffs"]), len(ec["duplicate_paragraph_chapters"]),
            ))
            for td in ec["title_diffs"][:10]:
                out("  [标题差] 第%d章：导出=[%s] vs 本地=[%s]" % (td["chapter"], td["export_title"], td["local_title"]))
            for bd in ec["body_diffs"][:10]:
                out("  [正文差] 第%d章（%s）：导出 %d 字 vs 本地 %d 字（%+d）" % (
                    bd["chapter"], bd["title"], bd["export_chars"], bd["local_chars"], bd["delta"]
                ))
        gr = res.get("git_replacement")
        if gr:
            out("草稿箱替换表（%s → HEAD）：共 %d 章%s" % (
                gr["git_base"], gr["changed_count"],
                " → " + gr["saved_md"] if gr.get("saved_md") else ""
            ))
            if not gr.get("saved_md"):
                out(gr["markdown_table"])


def cmd_clean_md(a, cfg):
    loaded = mqc.load_manuscript_chapters(cfg, volumes=a.volumes)
    changed_files = []
    tot_counts = Counter()
    for ch in loaded["chapters"]:
        fp = cfg.root / ch["file"]
        if not fp.exists():
            continue
        raw = fp.read_text(encoding="utf-8")
        cleaned, info = prose_guards.clean_markdown_prose(raw)
        if info["changed"]:
            changed_files.append(ch["file"])
            for k, v in (info.get("counts") or {}).items():
                tot_counts[k] += v
            if not a.dry_run:
                fp.write_text(cleaned, encoding="utf-8", newline="\n")
    res = {
        "dry_run": bool(a.dry_run),
        "scanned_chapters": len(loaded["chapters"]),
        "changed_chapters": len(changed_files),
        "counts": dict(tot_counts),
        "sample_files": changed_files[:20],
    }
    if a.json:
        out(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        mode = "预览（未写入）" if a.dry_run else "已清洗写回"
        out("正文 Markdown 清理%s：扫描 %d 章，变更 %d 章｜细目：%s" % (
            mode, res["scanned_chapters"], res["changed_chapters"],
            ", ".join(f"{k}={v}" for k, v in sorted(tot_counts.items())) or "无"))


def cmd_clean_openings(a, cfg):
    loaded = mqc.load_manuscript_chapters(cfg, volumes=a.volumes)
    changed_files = []
    mode_counts = Counter()
    samples = []
    for ch in loaded["chapters"]:
        fp = cfg.root / ch["file"]
        if not fp.exists():
            continue
        raw = fp.read_text(encoding="utf-8")
        cleaned, info = prose_guards.clean_time_opening(raw)
        if info["changed"]:
            changed_files.append(ch["file"])
            mode_counts[info["mode"]] += 1
            if len(samples) < 15:
                samples.append({"file": ch["file"], "mode": info["mode"], "before": info.get("before", ""), "after": info.get("after", "")})
            if not a.dry_run:
                fp.write_text(cleaned, encoding="utf-8", newline="\n")
    res = {
        "dry_run": bool(a.dry_run),
        "scanned_chapters": len(loaded["chapters"]),
        "changed_chapters": len(changed_files),
        "modes": dict(mode_counts),
        "samples": samples,
    }
    if a.json:
        out(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        mode_lbl = "预览（未写入）" if a.dry_run else "已清洗写回"
        out("章首报时开场清理%s：扫描 %d 章，变更 %d 章｜分布：%s" % (
            mode_lbl, res["scanned_chapters"], res["changed_chapters"],
            ", ".join(f"{k}={v}" for k, v in sorted(mode_counts.items())) or "无"))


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
    for _stream in (sys.stdout, sys.stderr):  # Windows 管道/重定向默认 GBK，中文报错走 stderr 会 UnicodeEncodeError
        try:
            _stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description="Novel Forge 按需上下文引擎与统一入口")
    ap.add_argument("--project", default=None, help="小说项目根目录（默认向上查找 novel.config.json）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init", help="初始化新项目目录与 novel.config.json")
    p.add_argument("--title", default=None, help="书名（不传：新项目用「未命名长篇」，已有项目沿用配置）")
    p.add_argument("--protagonist", default=None, help="主角名称（不传：新项目用「主角」，已有项目沿用配置）")
    p.add_argument("--volumes", type=int, default=None, help="规划卷数（不传：新项目默认 3，已有项目沿用配置）")
    p.add_argument("--acts", type=int, default=None, help="默认每卷幕数（不传：新项目默认 5，已有项目沿用配置）")
    p.add_argument("--chapters-per-act", type=int, default=None, help="默认每幕章数（不传：新项目默认 18，已有项目沿用配置）")
    p.add_argument("--start-year", type=int, default=None, help="故事起始年份（不传：新项目默认 2025，已有项目沿用配置）")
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
    p.add_argument("--skip-deep-qc", action="store_true", help="显式跳过深度质检签章校验（默认必须先完成完本深度质检且无 S/A 阻塞项）")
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

    # --- Novel Forge v2 Commands (0-Token World Kernel / Control Theory / Living Artifacts) ---
    p = sub.add_parser("world-init", help="[v2] 初始化事件溯源世界内核 ledger/events/ 与 world_rules.json")
    p.add_argument("--force", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_world_init)

    p = sub.add_parser("world-state", help="[v2] MVCC 时间旅行查询任意 tick 切面状态与 POV 三层认知图谱")
    p.add_argument("--tick", type=int, default=None)
    p.add_argument("--volume", type=int, default=1)
    p.add_argument("--chapter", type=int, default=None)
    p.add_argument("--pov", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_world_state)

    p = sub.add_parser("world-event", help="[v2] 预演/提交章节契约（REQUIRE/ENSURE）或原子事件 JSON")
    p.add_argument("file", help="契约或事件 JSON 文件路径")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--commit", action="store_true", help="契约预演通过且非 RED 时自动落盘追加到 events/*.jsonl")
    p.add_argument("--force", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_world_event)

    p = sub.add_parser("world-tick", help="[v2] 运行幕后世界时钟（推进到周期的势力 GOAP 议程）")
    p.add_argument("--tick", type=int, required=True)
    p.add_argument("--volume", type=int, default=1)
    p.add_argument("--chapter", type=int, default=None)
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(fn=cmd_world_tick)

    p = sub.add_parser("retcon-impact", help="[v2] Event DAG 改纲蝴蝶效应静态分析与安全章数学证明")
    p.add_argument("--event", required=True, help="拟修改的源事件 ID（如 E00005）")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_retcon_impact)

    p = sub.add_parser("pacing", help="[v2] 0-Token 分形节奏 PID 诊断 + 伏笔雷达 + 副本去重 + 下章三车道路由")
    p.add_argument("--volume", type=int, required=True)
    p.add_argument("--from", dest="from_ch", type=int, default=1)
    p.add_argument("--to", dest="to_ch", type=int, default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_pacing)

    p = sub.add_parser("voice-test", help="[v2] 0-Token 角色对白 JS 散度体检与去名盲测声纹题生成器")
    p.add_argument("--volume", type=int, required=True)
    p.add_argument("--cast", required=True, help="逗号分隔的角色名列表")
    p.add_argument("--from", dest="from_ch", type=int, default=1)
    p.add_argument("--to", dest="to_ch", type=int, default=None)
    p.set_defaults(fn=cmd_voice_test)

    p = sub.add_parser("economy-sim", help="[v2] 战力与经济防通胀蒙特卡洛仿真沙箱")
    p.add_argument("--spec", default=None, help="仿真参数 JSON 文件")
    p.add_argument("--chapters", type=int, default=300)
    p.add_argument("--trials", type=int, default=100)
    p.set_defaults(fn=cmd_economy_sim)

    p = sub.add_parser("taste-mine", help="[v2] 对比 AI 初稿与作者改稿沉淀味蕾偏好到 ledger/taste_bank.jsonl")
    p.add_argument("--before", required=True)
    p.add_argument("--after", required=True)
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(fn=cmd_taste_mine)

    p = sub.add_parser("wiki", help="[v2] 编译单文件离线防剧透动态读者百科 HTML")
    p.add_argument("--out", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_wiki)

    p = sub.add_parser("companion", help="[v2] 导出指定卷章的多模态伴生资产清单 JSON（视觉状态+配乐+对白分轨）")
    p.add_argument("--volume", type=int, required=True)
    p.add_argument("--chapter", type=int, required=True)
    p.add_argument("--file", default=None)
    p.add_argument("--out", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_companion)

    p = sub.add_parser("beat-spec", help="[v2.1] 01 节拍规划器：编译结构化 Beat Spec JSON（含疲劳阻尼/微回响/改纲补丁）")
    p.add_argument("--volume", type=int, required=True)
    p.add_argument("--chapter", type=int, required=True)
    p.add_argument("--pov", default="")
    p.add_argument("--broken-asserts", default=None, help="改纲模式下传入 Broken Asserts JSON 文件")
    p.add_argument("--save", action="store_true", help="落盘到 work/volN/ctx/beat_spec_chKKK.json 自动注入章包")
    p.set_defaults(fn=cmd_beat_spec)

    p = sub.add_parser("wargame", help="[v2.1] 03 零和博弈沙盘：编译各方情报硬隔离档案或校验落盘 Action Lock JSON")
    p.add_argument("--volume", type=int, required=True)
    p.add_argument("--chapter", type=int, required=True)
    p.add_argument("--actors", default="", help="逗号分隔的博弈角色列表")
    p.add_argument("--scene", default="", help="当前冲突场景简述")
    p.add_argument("--stakes", default=None, help="各方利益诉求 JSON 文件")
    p.add_argument("--lock", default=None, help="待校验并落盘的 Action Lock JSON 文件")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(fn=cmd_wargame)

    p = sub.add_parser("lsp-verify", help="[v2.1] 05 叙事静态检查器：输出行级 LSP 报错打回 04 或签发 Verified AST")
    p.add_argument("--volume", type=int, required=True)
    p.add_argument("--chapter", type=int, required=True)
    p.add_argument("--file", default=None)
    p.add_argument("--contract", default=None)
    p.set_defaults(fn=cmd_lsp_verify)

    p = sub.add_parser("retcon-branch", help="[v2.1] 四步改纲蝴蝶效应重构闭环（MVCC 分支→Event DAG→Broken Asserts→Outline Patch）")
    p.add_argument("--event", required=True, help="历史 Rewrite Anchor 事件 ID")
    p.add_argument("--patch", default=None, help="替换事件 JSON 文件")
    p.add_argument("--delete", action="store_true", help="模拟删除该历史锚点事件")
    p.add_argument("--export-branch", default=None, help="导出平行分支 JSONL 路径")
    p.set_defaults(fn=cmd_retcon_branch)

    p = sub.add_parser("qc-sweep", help="[v2.2] 完本全书 0-Token 扫雷（跳号/字数离群/形近漂移/口头禅热力图/POV/过度解释/人物蒸发/黄金10%%）")
    p.add_argument("--source", default=None, help="可选：独立完本 .txt/.md 或散章目录路径")
    p.add_argument("--volumes", default=None, help="卷范围，如 1-3")
    p.add_argument("--no-write", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_qc_sweep)

    p = sub.add_parser("qc-chunk", help="[v2.2] 百万字完本 2 万字章节边界确定性 Map 切片 + 全局规范实体词典（供建账续跑）")
    p.add_argument("--source", default=None)
    p.add_argument("--volumes", default=None)
    p.add_argument("--chunk-chars", type=int, default=None)
    p.add_argument("--out", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_qc_chunk)

    p = sub.add_parser("qc-prompts", help="[v2.2] 导出针对本作参数校准的三轮漏斗 + 四阶段 Map-Reduce 完本质检提示词包（含实体词典）")
    p.add_argument("--source", default=None)
    p.add_argument("--volumes", default=None)
    p.add_argument("--out", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_qc_prompts)

    p = sub.add_parser("qc-grep", help="[v2.2] 0-Token 全书关键词精确检索（Reduce 烂尾伏笔/人物蒸发前置排幻觉）")
    p.add_argument("--keywords", required=True, help="逗号/斜杠分隔的检索词列表")
    p.add_argument("--source", default=None)
    p.add_argument("--volumes", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_qc_grep)

    p = sub.add_parser("clean-md", help="[v2.2] 0-Token 批量清除正文中的 Markdown 排版语法（**/斜体/反引号/>/列表/分隔线/表格）")
    p.add_argument("--volumes", default=None, help="卷范围，如 1-5")
    p.add_argument("--dry-run", action="store_true", help="仅预览统计，不写回文件")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_clean_md)

    p = sub.add_parser("clean-openings", help="[v2.2] 0-Token 批量消除章首裸日期与警情日志式报时开场句")
    p.add_argument("--volumes", default=None, help="卷范围，如 1-5")
    p.add_argument("--dry-run", action="store_true", help="仅预览统计与前后对照，不写回文件")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_clean_openings)

    p = sub.add_parser("import-prose", help="[v2.3] 0-Token 存量散章/全本一键按卷导入 prose/ 并可选校准字数门")
    p.add_argument("--source", required=True, help="散章目录或单文件全本 .txt/.md 路径")
    p.add_argument("--calibrate-length", action="store_true", help="按实测章字数自动校准 novel.config.json 字数门")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_import_prose)

    p = sub.add_parser("sync-export", help="[v2.3] 0-Token 将 prose/ 导出为纯净分章 TXT、分卷 TXT 与全本合并 TXT")
    p.add_argument("--out", default="export", help="输出目录（默认 export/）")
    p.add_argument("--full-name", default=None, help="全本合并 TXT 文件名（可选）")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_sync_export)

    p = sub.add_parser("platform-diff", help="[v2.3] 0-Token 外部平台导出稿逐章核对 + 基于 git diff 生成草稿箱替换表")
    p.add_argument("--export-file", default=None, help="外部平台导出的全本 .txt 路径")
    p.add_argument("--git-base", default=None, help="Git 基线 commit（如 HEAD~1），用于生成草稿箱替换表")
    p.add_argument("--txt-dir", default=None, help="纯净分章 TXT 目录（用于生成直达链接，默认 正文/分章TXT）")
    p.add_argument("--out-md", default=None, help="将替换表写入指定 Markdown 文件")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_platform_diff)

    p = sub.add_parser("polish-plan", help="[v2.3] 0-Token 扫描全本短章缺口与高频AI句式，生成互斥分卷精修清单")
    p.add_argument("--source", default=None, help="可选：独立完本 .txt/.md 或散章目录路径")
    p.add_argument("--volumes", default=None, help="卷范围，如 1-3")
    p.add_argument("--min-chars", type=int, default=None, help="单章最小非空字数门槛（默认取配置 prose_chars_min）")
    p.add_argument("--target-buffer", type=int, default=120, help="扩写安全冗余字数（默认 +120）")
    p.add_argument("--out", default=None, help="输出清单 JSON 路径（可选）")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_polish_plan)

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
    if getattr(a, "json", False):
        sys.stderr = _DiagTap()  # --json：诊断不落 stderr（自测与 run_py 都是合并流后 json.loads）
    try:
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
    except ParamError as e:  # 参数错误（如反向卷区间）：一句中文提示并非零退出，不静默产出空结果
        param_error(str(e), as_json=bool(getattr(a, "json", False)))
    finally:
        sys.stderr = _REAL_STDERR
        for _ln in _DIAG:  # 没能并入 JSON 的诊断（非对象输出 / 中途异常）照常写回 stderr
            print(_ln, file=_REAL_STDERR)
        _DIAG.clear()


if __name__ == "__main__":
    main()
