# -*- coding: utf-8 -*-
"""Antigravity run_workflow 标准编排：全本短章有机补齐与高频 AI 句式并行清洗 (length_deai_polish)。

工作流严格按互斥分组、局部微创原则执行（不动章号、不改标题、不整章重写）：
  1. 0-Token 扫描全本，将待处理章节拆分为完全互斥的两组：
     - short_chapters：正文非空字数 < min_chars 的短章（有机扩写至 min_chars + target_buffer 以上，并同步清除本章 AI 句式）；
     - ai_only_chapters：字数已达标但命中高频 AI 常用句式的章节（仅做局部微创改句）。
  2. Phase 1：按卷内分批并发（默认每组 3 章、并发 6 组）执行短章有机扩写与同步去 AI 句式。
  3. Phase 2：按卷内分批并发（默认每组 6 章、并发 6 组）执行长章局部去 AI 句式（Python 0-Token 预内联命中行前后 2 段上下文）。
  4. Phase 3：自动对所有被修改章节逐章复跑 `ctx.py check --ext --strict` 并刷新 `end_states.json` 与 `chapter_status.json`，最后运行 0-Token 复检。

输入 Args:
  project (str, 可选)          : 项目根目录，默认 WORKSPACES[0]
  volumes (str, 可选)          : 卷范围如 "1-4"（默认全卷）
  min_chars (int, 可选)        : 单章最小非空字数门槛（默认取 novel.config.json 的 style.prose_chars_min）
  target_buffer (int, 默认 120): 扩写安全冗余字数，防止卡在门槛边缘
  chunk_short (int, 默认 3)    : 每个短章扩写子代理负责的章节数
  chunk_ai (int, 默认 6)       : 每个纯去 AI 子代理负责的章节数
  concurrency (int, 默认 6)    : 单批最大并行子代理数
  model (str, 默认 flash)      : 精修子代理模型
"""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path


def locate_engine(project_root, explicit=None):
    cands = [Path(explicit)] if explicit else []
    cands += [
        project_root / "novel-forge" / "engine",
        project_root / ".agents" / "plugins" / "novel-forge" / "engine",
        Path.home() / ".zcode" / "skills" / "novel-forge" / "engine",
        Path.home() / ".gemini" / "config" / "plugins" / "novel-forge" / "engine",
    ]
    for p in cands:
        if (p / "ctx.py").exists():
            return p.resolve()
    raise RuntimeError("找不到 novel-forge/engine/ctx.py")


def run_py(script_path, cli_args, cwd):
    r = subprocess.run(
        [sys.executable, "-X", "utf8", str(script_path)] + list(cli_args),
        cwd=str(cwd),
        env=dict(os.environ, PYTHONIOENCODING="utf-8"),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    return r.returncode, r.stdout.decode("utf-8", "replace").strip()


project_root = Path(args.get("project") or (WORKSPACES[0] if WORKSPACES else ".")).resolve()
engine = locate_engine(project_root, args.get("engine_dir"))
sys.path.insert(0, str(engine))
from config_loader import load_config, num_to_cn  # noqa: E402
from ctx_lib import Outline  # noqa: E402
import manuscript_qc as mqc  # noqa: E402
import prose_guards  # noqa: E402
import workshop_telemetry as wt  # noqa: E402

cfg = load_config(str(project_root))
volumes_spec = args.get("volumes")
min_chars = args.get("min_chars")
target_buffer = int(args.get("target_buffer", 120))
chunk_short = max(1, int(args.get("chunk_short", 3)))
chunk_ai = max(1, int(args.get("chunk_ai", 6)))
concurrency = max(1, int(args.get("concurrency", 6)))
edit_model = args.get("model") or cfg.budget.get("act_review_model", "flash")
title = str((cfg.book or {}).get("title") or "未命名长篇")
genre = str((cfg.qc or {}).get("genre") or "通用长篇")
tone = str((cfg.qc or {}).get("reader_risk_tone") or "克制写实、逻辑自洽")

tracker = wt.WorkshopTracker(cfg, "length_deai_polish")

plan_out = cfg.path("reports_dir") / "qc" / "length-deai-plan.json"
plan = mqc.build_length_deai_plan(
    cfg,
    volumes=volumes_spec,
    min_chars=min_chars,
    target_buffer=target_buffer,
    out_json=str(plan_out),
)

schema = {
    "type": "object",
    "properties": {
        "role": {"type": "string"},
        "edited_count": {"type": "integer"},
        "summary": {"type": "string"},
    },
    "required": ["role", "edited_count", "summary"],
}

DEAI_RULES = f"""【需清除且严禁新增的高频 AI 常用句式/套话】
1. 否定+转折 AI 腔：不是X，而是Y / 不是X，是Y / 不是X。是Y / 不是X。而是Y / 并非X，而是Y / 并非X，是Y / 不再是X，而是Y / 不只是X，更是Y / 既不是X，也不是Y / 与其说X，不如说Y。
2. 排比否定 AI 腔：没有X，只有Y（尽量改写为直接的感官/场景正面描写）。
3. 抒情/翻译腔套话：那一刻、这一刻（抒情停顿腔，可改用具体动作承接或自然时间副词）、仿佛在/仿佛要/仿佛连、宛如一道/座/把、无声地、悄无声息、像一道/一把无形的、一种难以/近乎/莫名……的、某种近乎/难以/意义上……。
4. 廉价微动作套话：瞳孔骤缩/猛地一缩、微微一震、心头一凛、倒吸一口凉气、嘴角勾起/扬起一抹、眼中/眼底闪过一丝、深吸一口气、喉结微动/滚动。
改写要求：改为直接、克制、有画面感的中文动作或正面陈述句，贴合《{title}》（题材：{genre}｜基调：{tone}）的文风与人物声纹。"""

short_jobs = []
ai_jobs = []
all_planned_items = []
for v_key, bucket in sorted(plan["volumes"].items(), key=lambda kv: kv[1]["volume"]):
    v_num = bucket["volume"]
    v_label = f"第{num_to_cn(v_num)}卷"
    s_items = bucket["short_chapters"]
    all_planned_items.extend(s_items)
    for idx in range(0, len(s_items), chunk_short):
        short_jobs.append({
            "role": f"{v_label}短章扩写组{idx // chunk_short + 1}",
            "volume": v_num,
            "vol_label": v_label,
            "items": s_items[idx:idx + chunk_short],
        })
    a_items = bucket["ai_only_chapters"]
    all_planned_items.extend(a_items)
    for idx in range(0, len(a_items), chunk_ai):
        ai_jobs.append({
            "role": f"{v_label}去AI句式组{idx // chunk_ai + 1}",
            "volume": v_num,
            "vol_label": v_label,
            "items": a_items[idx:idx + chunk_ai],
        })


def _file_sha256(p: Path) -> str:
    try:
        return hashlib.sha256(p.read_bytes()).hexdigest()
    except OSError:
        return ""


def _last_body_paragraph(abs_path: Path) -> str:
    try:
        raw_lines = abs_path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n").splitlines()
    except OSError:
        return ""
    clean = prose_guards.strip_end_state_lines(raw_lines)
    for ln in reversed(clean):
        s = ln.strip()
        if s and not s.startswith("#"):
            return s
    return ""


_outline_cache = {}


def _get_outline(vol: int):
    if vol not in _outline_cache:
        _outline_cache[vol] = Outline(vol, cfg)
    return _outline_cache[vol]


def _chapter_anchor_block(vol: int, ch: int, abs_path: Path) -> str:
    """0-Token 摘出细纲核心目标与章末钩子锚点，防止扩写/改句把剧情事实或钩子改漂。"""
    parts = []
    o = _get_outline(vol)
    if o.ok and ch in o.chapters:
        flds = o.chapters[ch].get("f") or {}
        goal = (flds.get("剧情") or flds.get("核心冲突") or flds.get("概要") or "").strip().replace("\n", " ")
        hook = (flds.get("章末钩子") or flds.get("钩子") or "").strip().replace("\n", " ")
        if goal:
            parts.append(f"  细纲核心目标（严禁改漂）：{goal[:160]}")
        if hook:
            parts.append(f"  细纲章末钩子（严禁削弱/改向）：{hook[:120]}")
    tail_para = _last_body_paragraph(abs_path)
    if tail_para:
        parts.append(f"  现有末段锚点（须保悬念余韵）：{tail_para[:120]}")
    return "\n".join(parts)


def _build_ai_hit_context(abs_path: Path, ai_hits: list, para_radius: int = 2, max_lines: int = 80) -> str:
    """0-Token 预内联命中行前后各 para_radius 段带行号原文切片，避免子代理整章 read_file。"""
    if not abs_path.exists() or not ai_hits:
        return ""
    lines = abs_path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n").splitlines()
    if not lines:
        return ""

    # 按空行切分为自然段，每段记录其 1-based 行号列表
    paras = []
    cur = []
    for idx, ln in enumerate(lines, 1):
        if ln.strip():
            cur.append(idx)
        elif cur:
            paras.append(cur)
            cur = []
    if cur:
        paras.append(cur)
    if not paras:
        return ""

    line_to_para = {}
    for p_idx, p_lines in enumerate(paras):
        for ln_no in p_lines:
            line_to_para[ln_no] = p_idx

    hit_types_by_line = {}
    picked_paras = set()
    for h in ai_hits:
        ln_no = int(h.get("line") or 0)
        if ln_no <= 0 or ln_no > len(lines):
            continue
        hit_types_by_line.setdefault(ln_no, []).append(str(h.get("type") or "AI"))
        p_idx = line_to_para.get(ln_no)
        if p_idx is None:
            # 命中行若恰为空行，就近找相邻非空段
            p_idx = min(range(len(paras)), key=lambda i: min(abs(x - ln_no) for x in paras[i]))
        for k in range(max(0, p_idx - para_radius), min(len(paras), p_idx + para_radius + 1)):
            picked_paras.add(k)

    picked_lines = []
    for p_idx in sorted(picked_paras):
        picked_lines.extend(paras[p_idx])
    ordered = sorted(set(picked_lines))[:max_lines]
    if not ordered:
        return ""

    out = []
    prev = None
    for ln_no in ordered:
        if prev is not None and ln_no > prev + 1:
            out.append("    ...")
        mark = ""
        if ln_no in hit_types_by_line:
            types_s = "/".join(dict.fromkeys(hit_types_by_line[ln_no]))
            mark = f" <<< 命中[{types_s}]"
        out.append(f"    L{ln_no:03d}: {lines[ln_no - 1]}{mark}")
        prev = ln_no
    return "\n".join(out)


before_hashes = {}
for it in all_planned_items:
    p_abs = (project_root / it["file"]).resolve()
    before_hashes[(it["volume"], it["chapter"])] = _file_sha256(p_abs)

# 工坊遥测：按真实 API 注册本次运行（4 阶段进度，run_total=精修子代理分组数）
plan_vols = sorted(b["volume"] for b in plan["volumes"].values())
dash_path = tracker.start_run(
    volume=plan_vols[0] if plan_vols else 1,
    chapter=0,
    chapter_title=f"《{title}》短章补齐与去AI精修",
    ch_range=[plan_vols[0] if plan_vols else 1, plan_vols[-1] if plan_vols else 1],
    run_total=max(1, len(short_jobs) + len(ai_jobs)),
    phases=[
        ("0-Token 扫描与分组", "0-token"),
        ("短章有机扩写", edit_model),
        ("长章去AI句式", edit_model),
        ("逐章门禁与终检复验", "0-token"),
    ],
    active_role="精修编排器",
    active_model="0-token",
)
log(f"工坊看板已就绪：{cfg.rel_posix(dash_path)}")
tracker.record_zero_op(1)
tracker.log_event(
    f"0-Token 扫描：{plan['short_count']} 短章 / {plan['ai_only_count']} 纯去AI章 / {plan['ai_hit_count']} 处AI句式",
    level="ok",
    phase="0-Token 扫描",
)


def make_short_worker(j):
    lines = []
    for it in j["items"]:
        abs_path = (project_root / it["file"]).resolve()
        line = (
            f"- 第{it['chapter']}章 | 文件：{abs_path} | 当前非空字数：{it['chars']} "
            f"| 至少净增：{it['need']}字（改后务必达 {it['target_min']} 字以上）"
        )
        anchor = _chapter_anchor_block(it["volume"], it["chapter"], abs_path)
        if anchor:
            line += f"\n{anchor}"
        if it["ai_hits"]:
            ai_desc = "；".join(f"L{h['line']}[{h['type']}]「{h['snippet']}」" for h in it["ai_hits"])
            line += f"\n  本章待清 AI 句式：{ai_desc}"
        lines.append(line)
    chapters_block = "\n".join(lines)
    prompt = f"""你负责《{title}》{j['vol_label']}的短章有机扩写与去 AI 句式精修（共 {len(j['items'])} 章）。

待处理章节清单：
{chapters_block}

{DEAI_RULES}

【短章扩写硬性规范】
1. 逐章先用 read_file 读取全文，再用 edit_file（可用 Edits 列表一次提交多处修改）在原章中**有机丰满 3~5 处关键段落**，严禁整章重写。
2. 严禁注水、严禁凑心理说教、严禁堆砌后台台账/家当报菜名，必须从已有场景有机补充：
   - 具体动作与物理/感官/环境受力反馈；
   - 配角微反应与贴合人物声纹的短对白交锋；
   - 现场紧张度铺垫、承上启下与章末悬念余韵。
3. **字数底线**：每章修改后的正文（不含首行 `# 第K章 ...`）非空字符数必须稳超目标字数（至少达到 `target_min` 以上），避免卡在门槛边缘返工。
4. **同步清除本章所有 AI 句式**：清单列出的 AI 句式必须全部改写，且**新增文字中绝不允许出现任何一条上述 AI 句式**。
5. **锚点与不可改动红线**：严格守住上方「细纲核心目标」与「章末钩子锚点」，绝不把剧情事实或章末悬念改漂/改弱；严禁改动首行 `# 第K章 章名`、时间线、设定数值与人物生死；保持中文全角标点与成对弯引号 `“”`。
6. 全部改完后调用 finish 返回 JSON 结果。"""
    j["_prompt_chars"] = len(prompt)
    return agent(prompt=prompt, schema=schema, role=j["role"], model=edit_model)


def make_ai_worker(j):
    lines = []
    for it in j["items"]:
        abs_path = (project_root / it["file"]).resolve()
        ai_desc = "；".join(f"L{h['line']}[{h['type']}]「{h['snippet']}」" for h in it["ai_hits"])
        entry = f"- 第{it['chapter']}章 | 文件：{abs_path}\n  命中：{ai_desc}"
        anchor = _chapter_anchor_block(it["volume"], it["chapter"], abs_path)
        if anchor:
            entry += f"\n{anchor}"
        ctx_snip = _build_ai_hit_context(abs_path, it["ai_hits"], para_radius=2, max_lines=80)
        if ctx_snip:
            entry += f"\n  【命中行前后 2 段带行号上下文（已由 Python 预内联，直接据此 edit_file）】\n{ctx_snip}"
        lines.append(entry)
    chapters_block = "\n".join(lines)
    prompt = f"""你负责《{title}》{j['vol_label']}的精准去 AI 句式局部微创精修（共 {len(j['items'])} 章，字数已达标，只需微创改句）。

待处理章节、锚点与预内联上下文：
{chapters_block}

{DEAI_RULES}

【局部微创要求】
1. 每章已预内联命中行前后 2 段带行号原文，**直接根据上方预内联上下文用 edit_file 精准改写对应句子，不要调用 read_file 读取全文**（仅当上下文不足以唯一匹配时才允许按行号局部 read_file），不改动无关段落。
2. 若同段内顺眼发现其他明显否定转折 AI 腔，一并自然改写。
3. 严禁把上方「细纲核心目标」或「章末钩子锚点」改漂/削弱；严禁缩短字数导致章节跌破 {plan['min_chars']} 字；严禁改动首行标题、剧情事实、设定数值与人名；保持全角中文标点与成对弯引号 `“”`。
4. 全部改完后调用 finish 返回 JSON 结果。"""
    j["_prompt_chars"] = len(prompt)
    return agent(prompt=prompt, schema=schema, role=j["role"], model=edit_model)


short_results = []
if short_jobs:
    tracker.set_phase(2, f"2. 短章有机扩写（{plan['short_count']} 章 / {len(short_jobs)} 组）", role="短章扩写组", model=edit_model)
    phase(f"阶段一：并行扩写 {plan['short_count']} 个短章（共 {len(short_jobs)} 组，并发 {concurrency}）")
    for i in range(0, len(short_jobs), concurrency):
        batch_jobs = short_jobs[i:i + concurrency]
        res = await parallel(batch_jobs, make_short_worker)
        short_results.extend(res)
        tracker.state["active_run"]["run_completed"] = int(tracker.state["active_run"].get("run_completed", 0)) + len(res)
        for j, r in zip(batch_jobs, res):
            in_tok = wt.estimate_tokens(j.get("_prompt_chars", 0) + sum(it["chars"] for it in j["items"])) + 400
            out_tok = wt.estimate_tokens(sum(it["need"] for it in j["items"]) + len(r.get("summary", ""))) + 300
            tracker.record_llm_call(edit_model, in_tok, out_tok, volume=j["volume"])
            log(f"[{r['role']}] 完成 {r['edited_count']} 章：{r['summary']}")
        tracker.flush(render_html=False)
else:
    tracker.set_phase(2, "2. 短章有机扩写（无低于门槛短章，跳过）", role="精修编排器", model="0-token")

ai_results = []
if ai_jobs:
    tracker.set_phase(3, f"3. 长章精准去AI句式（{plan['ai_only_count']} 章 / {len(ai_jobs)} 组）", role="去AI句式组", model=edit_model)
    phase(f"阶段二：并行清洗 {plan['ai_only_count']} 个长章的 AI 句式（共 {len(ai_jobs)} 组，并发 {concurrency}）")
    for i in range(0, len(ai_jobs), concurrency):
        batch_jobs = ai_jobs[i:i + concurrency]
        res = await parallel(batch_jobs, make_ai_worker)
        ai_results.extend(res)
        tracker.state["active_run"]["run_completed"] = int(tracker.state["active_run"].get("run_completed", 0)) + len(res)
        for j, r in zip(batch_jobs, res):
            in_tok = wt.estimate_tokens(j.get("_prompt_chars", 0)) + 350
            hit_cnt = sum(len(it.get("ai_hits") or []) for it in j["items"])
            out_tok = wt.estimate_tokens(hit_cnt * 60 + len(r.get("summary", ""))) + 200
            tracker.record_llm_call(edit_model, in_tok, out_tok, volume=j["volume"])
            log(f"[{r['role']}] 完成 {r['edited_count']} 章：{r['summary']}")
        tracker.flush(render_html=False)
else:
    tracker.set_phase(3, "3. 长章精准去AI句式（无长章 AI 句式命中，跳过）", role="精修编排器", model="0-token")

tracker.set_phase(4, "4. 逐章门禁复验与状态机回写", role="Python 复检引擎", model="0-token")
modified_items = []
gate_failures = []
for it in all_planned_items:
    v_num = int(it["volume"])
    ch_num = int(it["chapter"])
    abs_path = (project_root / it["file"]).resolve()
    if not abs_path.exists():
        continue
    if _file_sha256(abs_path) == before_hashes.get((v_num, ch_num)):
        continue
    modified_items.append(it)
    stripped_es = prose_guards.strip_end_state_from_file(abs_path)
    # 刷新 end_states.json：有剥离终态则直接落盘；否则保留既有终态或写入末段锚点兜底
    es_path = prose_guards.end_states_path(cfg, v_num)
    existing_es = ""
    if es_path.exists():
        try:
            existing_es = str(json.loads(es_path.read_text(encoding="utf-8")).get(str(ch_num)) or "").strip()
        except Exception:
            existing_es = ""
    if stripped_es:
        prose_guards.save_end_state(cfg, v_num, ch_num, stripped_es)
    elif existing_es:
        prose_guards.save_end_state(cfg, v_num, ch_num, existing_es)
    else:
        tail_anchor = _last_body_paragraph(abs_path)
        if tail_anchor:
            prose_guards.save_end_state(cfg, v_num, ch_num, f"精修终态锚点：{tail_anchor[:120]}")

    rc_g, raw_g = run_py(
        engine / "ctx.py",
        ["--project", str(project_root), "check", "--volume", str(v_num), "--chapter", str(ch_num),
         "--file", str(abs_path), "--ext", "--strict", "--json"],
        project_root,
    )
    tracker.record_zero_op(1)
    try:
        g_data = json.loads(raw_g)
    except Exception:
        g_data = {"ok": rc_g == 0, "prose_summary": raw_g[:400], "supp_issues": [], "ext_summary": ""}
    g_ok = (rc_g == 0) and bool(g_data.get("ok"))

    raw_body_lines = prose_guards.strip_end_state_lines(
        abs_path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n").splitlines()
    )
    actual_chars = len("".join(
        ln.strip() for ln in raw_body_lines if ln.strip() and not ln.strip().startswith("#")
    ))
    prev_st = prose_guards.load_chapter_status(cfg, v_num).get(str(ch_num)) or {}
    if g_ok:
        new_stage = "reviewed" if prev_st.get("stage") == "reviewed" else "gate_passed"
    else:
        new_stage = "warning"
        issues_s = " | ".join(
            x for x in [
                str(g_data.get("prose_summary") or "").strip(),
                "；".join(g_data.get("supp_issues") or []),
                str(g_data.get("ext_summary") or "").strip()[-300:],
            ] if x
        )[:600]
        gate_failures.append({
            "volume": v_num,
            "chapter": ch_num,
            "file": it["file"],
            "chars": actual_chars,
            "issues": issues_s,
            "action_required": "需人工或局部复修",
        })
        log(f"[门禁失败] 卷{v_num} ch{ch_num}（{it['file']}）精修后未通过 strict 门禁，需人工/局部复修：{issues_s[:180]}")
    prose_guards.save_chapter_status(cfg, v_num, ch_num, new_stage, g_ok, actual_chars, abs_path)

after_plan = mqc.build_length_deai_plan(
    cfg,
    volumes=volumes_spec,
    min_chars=min_chars,
    target_buffer=target_buffer,
)
tracker.record_zero_op(1)
all_clean = (after_plan["short_count"] == 0 and after_plan["ai_hit_count"] == 0 and len(gate_failures) == 0)
tracker.log_event(
    f"0-Token 复检：已验改稿 {len(modified_items)} 章（门禁失败 {len(gate_failures)}）｜剩余短章 {after_plan['short_count']}｜剩余AI句式 {after_plan['ai_hit_count']} 处",
    level="ok" if all_clean else "warn",
    phase="终检复验",
)
tracker.finish_run(
    status="completed" if all_clean else "warning",
    summary=(
        f"短章 {plan['short_count']}→{after_plan['short_count']}｜"
        f"AI句式 {plan['ai_hit_count']}→{after_plan['ai_hit_count']}｜"
        f"改稿复验 {len(modified_items)} 章（门禁失败 {len(gate_failures)}）"
    ),
)
print(
    json.dumps(
        {
            "before": {"short_count": plan["short_count"], "ai_hit_count": plan["ai_hit_count"]},
            "after": {"short_count": after_plan["short_count"], "ai_hit_count": after_plan["ai_hit_count"]},
            "short_groups": len(short_results),
            "ai_groups": len(ai_results),
            "checked_modified_count": len(modified_items),
            "gate_failures": gate_failures,
        },
        ensure_ascii=False,
    )
)
