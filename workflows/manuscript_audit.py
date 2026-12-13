# -*- coding: utf-8 -*-
"""Antigravity run_workflow 编排脚本：百万—四百万字完本小说「Map-Reduce + 三轮漏斗」工业级质检 (manuscript_audit)。

完整落位四大阶段与三条避坑铁律（独立窗口防顺从偏见 / 独立核实防 AI 幻觉 / 微观精修保留作者毛边感、绝不自动改正文）：
  Phase 1 (0-Token) ：全书正文扫雷（跳号/字数离群/形近漂移/口头禅热力图/POV/过度解释/人物蒸发）+ 2 万字边界 Map 切片 + 二八分层黄金 10% 队列 + 校准提示词包导出；
  Phase 2 (Map)     ：每批 ~2 万字切片由低成本长文本模型（flash）降维提取 5 节《状态账本》（按批 SHA-256 断点续跑），汇总为《全书状态总账》；
  Phase 3 (Reduce)  ：独立高推理窗口审计全书总账 6 大超长篇绝症 + ≤300 字最致命 3 硬伤（总账 >14 万字自动双流拆分），再由独立核实员按章回查原文排幻觉；
  Phase 4 (中观抽检)：每卷独立窗口输入「单卷账本 + 开篇 3 章 + 高潮 3 章」，查黄金三章留存、砍 30% 注水测试、高潮兑现、人物弧光/OOC、反派立体度、1-10 分与 3 个最高性价比改法；
  Phase 5 (微观精修)：二八分层仅精修黄金 10%（前 30 章 / 各卷收尾高潮 / 大结局后 20 章），每次 3-5 章独立窗口输出 `[原文摘录]→[问题类型]→[修改示范]`，保留作者毛边感；
  Phase 6 (0-Token) ：汇总《完本全书终审总报告》与 JSON 索引。

输入 Args:
  project (str, 可选)          : 项目根目录，默认 WORKSPACES[0]
  source (str, 可选)           : 独立完本单文件 .txt/.md 或散章目录路径（省略则扫描项目 prose/）
  volumes (str, 可选)          : 卷范围如 "1-6"（默认配置全卷）
  chunk_chars (int, 可选)      : Map 切片目标字数（默认取 config=20000）
  run_map_reduce (bool, 默认 True)  : 是否运行 Phase 2-3 Map-Reduce 宏观逻辑终审
  run_volume_exam (bool, 默认 True) : 是否运行 Phase 4 单卷体验与黄金三章体检
  run_micro_polish (bool, 默认 True): 是否运行 Phase 5 黄金 10% 微观精修（3-5 章/批）
  max_micro_batches (int, 默认 20)  : Phase 5 最多运行的黄金精修批数（0=跳过，999=全跑）
  map_model (str, 默认 flash)       : Phase 2 切片建账模型
  reduce_model (str, 默认 inherit)  : Phase 3 全局对账与 Phase 4 单卷体检模型
  verify_model (str, 默认 flash)    : Phase 3 独立原文核实员模型
  micro_model (str, 默认 inherit)   : Phase 5 黄金 10% 微观文字编辑模型
"""
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path


def _filter_glossary_for_batch(glossary_md: str, batch_abs_path: str, top_n: int = 50) -> str:
    """0-Token 按单批正文预过滤规范实体词典：仅注入本批正文命中的规范名/别名，并做 Top-N 截断。"""
    text = str(glossary_md or "")
    if not text.strip():
        return ""
    try:
        batch_txt = Path(batch_abs_path).read_text(encoding="utf-8", errors="replace") if batch_abs_path else ""
    except OSError:
        batch_txt = ""
    lines = text.split("\n")
    head = [ln for ln in lines if not ln.startswith("  - `")]
    ents = [ln for ln in lines if ln.startswith("  - `")]
    if not ents:
        return mqc.glossary_prompt_brief(text)
    matched = []
    for ln in ents:
        m_nm = re.search(r"`([^`]+)`", ln)
        keys = [m_nm.group(1).strip()] if m_nm else []
        m_al = re.search(r"（别名：([^）]+)）", ln)
        if m_al:
            keys.extend(x.strip() for x in re.split(r"[／/,、|]", m_al.group(1)) if x.strip())
        if not batch_txt or any(k and k in batch_txt for k in keys):
            matched.append(ln)
    total_matched = len(matched)
    kept = matched[:max(1, int(top_n))]
    out = list(head) + kept
    omitted = len(ents) - len(kept)
    if omitted > 0:
        out.append(
            f"  - ……本批正文命中 {total_matched}/{len(ents)} 个实体（已注入 Top-{len(kept)}，其余 {omitted} 个未命中或低频实体按正文原名稳定登记）"
        )
    return mqc.glossary_prompt_brief("\n".join(out))


_STREAM_SECTION_RULES = {
    "规则数值时间线": {
        "slug": "rules_timeline",
        "h3_pats": (r"^###\s*1\b", r"^###\s*3\b", r"^###\s*5\b", r"主线|时间线|设定|规则|数值|道具|异常|冲突"),
        "v2_h2_keep": ("原子事件流",),
        "v2_ev_types": ("RESOURCE_DELTA", "ITEM_", "FACT_", "RULE", "OFFSCREEN_", "WORLD_"),
    },
    "人物身份伏笔": {
        "slug": "chars_foreshadow",
        "h3_pats": (r"^###\s*2\b", r"^###\s*4\b", r"^###\s*5\b", r"人物|角色|身份|伏笔|悬念|异常|冲突"),
        "v2_h2_keep": ("未回收伏笔", "已退场", "原子事件流"),
        "v2_ev_types": ("ENTITY_", "FORESHADOW_", "BELIEF_", "RELATION_", "DEATH"),
    },
    "结构伦理结局": {
        "slug": "structure_ending",
        "h3_pats": (r"^###\s*1\b", r"^###\s*4\b", r"^###\s*5\b", r"主线|时间线|伏笔|悬念|异常|冲突|结局"),
        "v2_h2_keep": ("未回收伏笔", "原子事件流"),
        "v2_ev_types": ("FACT_", "FORESHADOW_", "FACTION_", "OFFSCREEN_", "BELIEF_"),
    },
}


def _slice_ledger_for_stream(ledger_text: str, stream_name: str) -> str:
    """0-Token 按 Reduce 审计维度切片《全书状态总账》，避免 3 路 Reduce 重复灌入整份总账。"""
    spec = _STREAM_SECTION_RULES.get(stream_name)
    if not spec or not ledger_text:
        return ledger_text
    lines = ledger_text.split("\n")
    is_v2 = any("原子事件流" in ln for ln in lines[:40])
    out = []
    if is_v2:
        cur_h2 = ""
        keep_h2 = True
        ev_types = spec["v2_ev_types"]
        for ln in lines:
            if ln.startswith("## "):
                cur_h2 = ln
                keep_h2 = any(k in ln for k in spec["v2_h2_keep"])
                if keep_h2:
                    out.append(ln)
            elif not cur_h2:
                out.append(ln)
            elif keep_h2:
                if "原子事件流" in cur_h2 and ln.startswith("- [卷"):
                    if any(et in ln for et in ev_types):
                        out.append(ln)
                else:
                    out.append(ln)
    else:
        h3_re = re.compile("|".join(spec["h3_pats"]))
        in_h3 = False
        keep_h3 = True
        for ln in lines:
            if ln.startswith("## ") or ln.strip() == "---":
                in_h3 = False
                keep_h3 = True
                out.append(ln)
            elif ln.startswith("### "):
                in_h3 = True
                keep_h3 = bool(h3_re.search(ln))
                if keep_h3:
                    out.append(ln)
            elif not in_h3 or keep_h3:
                out.append(ln)
    sliced = "\n".join(out).strip() + "\n"
    return sliced if len(sliced) >= 120 or len(ledger_text) < 200 else ledger_text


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
import manuscript_qc as mqc  # noqa: E402
import workshop_telemetry as wt  # noqa: E402
import world_kernel as wk  # noqa: E402

cfg = load_config(str(project_root))
source_arg = args.get("source")
vol_spec = args.get("volumes")
chunk_chars = int(args.get("chunk_chars") or (cfg.qc or {}).get("map_chunk_chars", 20000))
force_map = bool(args.get("force_map", False))
do_map_reduce = args.get("run_map_reduce", True) is not False
do_volume_exam = args.get("run_volume_exam", True) is not False
do_micro_polish = args.get("run_micro_polish", True) is not False
max_micro_batches = int(args.get("max_micro_batches", 20))

map_model = args.get("map_model") or cfg.budget.get("act_review_model", "flash")
reduce_model = args.get("reduce_model") or cfg.budget.get("reviewer_model", "inherit")
verify_model = args.get("verify_model") or cfg.budget.get("verify_model", "flash")
micro_model = args.get("micro_model") or cfg.budget.get("reviewer_model", "inherit")

reports_dir = cfg.path("reports_dir")
qc_dir = reports_dir / "qc"
ledgers_dir = qc_dir / "ledgers"
vol_exam_dir = qc_dir / "vol_exam"
micro_dir = qc_dir / "micro_polish"
for d in (reports_dir, qc_dir, ledgers_dir, vol_exam_dir, micro_dir):
    d.mkdir(parents=True, exist_ok=True)

book_title = str((cfg.book or {}).get("title") or "未命名长篇")
genre = str((cfg.qc or {}).get("genre") or "通用长篇")
audience = str((cfg.qc or {}).get("target_audience") or "核心目标读者")
selling = str((cfg.qc or {}).get("core_selling_points") or "核心冲突与人物弧光")
tone = str((cfg.qc or {}).get("reader_risk_tone") or "克制写实、逻辑自洽")

tracker = wt.WorkshopTracker(cfg, "manuscript_audit")
dash_path = tracker.start_run(
    volume=1,
    chapter=0,
    chapter_title=f"《{book_title}》完本全书 Map-Reduce 质检",
    ch_range=[1, 6],
    run_total=6,
    phases=[
        ("0-Token 扫雷切片", "0-token"),
        ("Map 2万字建账", map_model if do_map_reduce else "0-token"),
        ("Reduce+0耗检索核实", reduce_model if do_map_reduce else "0-token"),
        ("单卷4拼体验体检", reduce_model if do_volume_exam else "0-token"),
        ("黄金10%微观精修", micro_model if do_micro_polish else "0-token"),
        ("终审汇总落盘", "0-token"),
    ],
    active_role="完本质检总控",
    active_model="0-token",
)
log(f"工坊看板已就绪：{cfg.rel_posix(dash_path)}")

# ==============================================================================
# Phase 1: 0-Token 全书扫雷 + 2万字确定性切片（含全局规范实体词典）+ 校准提示词导出
# ==============================================================================
phase("1. 零 Token 完本扫雷、2 万字边界切片（含规范实体词典）与提示词工厂")
tracker.set_phase(1, "1. 0-Token 扫雷与切片", role="Python 扫雷引擎", model="0-token")
loaded = mqc.load_manuscript_chapters(cfg, source=source_arg, volumes=vol_spec)
chapters = loaded["chapters"]
manuscript_fp = mqc.compute_manuscript_fingerprint(cfg, chapters=chapters)
master_json_path = reports_dir / "manuscript-qc-master.json"
master_md_path = reports_dir / "manuscript-qc-master.md"
# 质检开跑前即原子写入 running 锁，防止质检未结束前任何发布命令误放行正式版
wt.atomic_replace_text(
    master_json_path,
    json.dumps({
        "status": "running",
        "release_ready": False,
        "started_at": wt.now_iso(),
        "title": book_title,
        "volumes": manuscript_fp["volumes"],
        "total_chapters": len(chapters),
        "manuscript_sha256": manuscript_fp["manuscript_sha256"],
        "phases_completed": [],
        "message": "完本深度质检正在进行中，质检结束并清零阻塞项前禁止发布正式版。",
    }, ensure_ascii=False, indent=2) + "\n",
)
sweep = mqc.sweep_manuscript(cfg, source=source_arg, volumes=vol_spec, write_reports=True)
chunks = mqc.chunk_manuscript(cfg, chapters, target_chars=chunk_chars)
glossary_path = cfg.root / chunks["glossary_md"]
glossary_md_text = glossary_path.read_text(encoding="utf-8") if glossary_path.exists() else ""
prompts_info = mqc.export_qc_prompt_kit(
    cfg,
    total_chars=sweep["length"].get("stats", {}).get("total_chars", 0),
    total_chapters=len(chapters),
    glossary_md=glossary_md_text,
)
tracker.record_zero_op(3)
tracker.state["active_run"]["run_completed"] = 1
tracker.log_event(
    f"0-Token 扫雷完成：{len(chapters)} 章 / {sweep['length'].get('stats', {}).get('total_chars', 0):,} 字｜切片 {chunks['batch_count']} 批｜黄金精修 {sweep['golden_10']['golden_count']} 章",
    level="ok",
    phase="扫雷切片",
)
log(f"扫雷报告：{sweep.get('report_md')}｜切片：{chunks['batch_count']} 批｜模式：{sweep['recommended_qc_mode']}")

# ==============================================================================
# Phase 2: Map 阶段 — 按 chunk_chars（qc.map_chunk_chars，默认 2 万字）切片降维建账（按批 SHA-256 缓存断点续跑）
# ==============================================================================
MAP_SCHEMA = {
    "type": "object",
    "properties": {
        "batch_range": {"type": "string"},
        "ledger_markdown": {"type": "string"},
        "local_anomaly_count": {"type": "integer"},
    },
    "required": ["batch_range", "ledger_markdown"],
}

full_ledger_path = qc_dir / "full-book-ledger.md"
ledger_parts = []
ledger_by_vol = defaultdict(list)
map_cached_hits = 0

if do_map_reduce and (chunks["batches"] or wk.has_world_ledger(cfg)):
    wl_cov = wk.world_ledger_coverage(cfg, expected_chapters=len(chapters))
    if wl_cov["ready_for_audit"] and not force_map and not source_arg:
        phase(f"2. 原生 v2 事件流 0-Token 直出《全书状态总账》（覆盖 {wl_cov['covered_chapters']}/{len(chapters)} 章，跳过 LLM Map 反推，零失真）")
        tracker.set_phase(2, "2. v2 事件流直出总账", role="World-Kernel 0-Token", model="0-token")
        wl_res = mqc.export_world_ledger_as_audit_md(cfg, out_path=full_ledger_path)
        for v_k, v_txt in (wl_res.get("vol_ledgers") or {}).items():
            ledger_by_vol[int(v_k)].append(v_txt)
        tracker.record_zero_op(1)
        tracker.log_event(f"原生 v2 事件流直出总账：{wl_res.get('event_count', 0)} 条原子事件（0 Token）", level="ok", phase="Map 建账")
    elif chunks["batches"]:
        if wl_cov["has_files"] and not force_map and not source_arg:
            log(f"⚠️ 检测到 ledger/events 仅覆盖 {wl_cov['covered_chapters']}/{len(chapters)} 章（真实事件 {wl_cov['real_events']} 条，未达 70% 覆盖门槛），自动回退至 LLM Map 逐批建账。")
        phase(f"2. Map 切片建账（共 {chunks['batch_count']} 批，每批约 {chunk_chars:,} 字，已注入规范实体词典，模型={map_model}，支持断点续跑）")
        tracker.set_phase(2, f"2. Map 切片建账（{chunks['batch_count']} 批）", role="Archivist-Map", model=map_model)

        to_run = []
        batch_files_map = {}
        for b in chunks["batches"]:
            lpath = ledgers_dir / f"batch_{b['batch_id']:03d}_{b['sha256'][:12]}.md"
            batch_files_map[b["batch_id"]] = lpath
            if lpath.exists() and lpath.stat().st_size > 80:
                map_cached_hits += 1
            else:
                to_run.append((b, lpath))

        tracker.record_cache(hits=map_cached_hits, misses=len(to_run))
        if to_run:
            # Process in parallel windows of 4 to avoid rate spikes while maximizing speed
            for i in range(0, len(to_run), 4):
                win = to_run[i:i + 4]

                async def _map_one(pair):
                    b_info, out_p = pair
                    batch_glossary_brief = _filter_glossary_for_batch(glossary_md_text, b_info["abs_path"], top_n=50)
                    prompt = (
                        "你是一名极其严谨的小说档案管理员，负责将长篇正文转化为零遗漏的结构化状态账本（供后续全局逻辑查错）。\n"
                        f"请读取切片文件：`{b_info['abs_path']}`（卷{b_info['start']['volume']}第{b_info['start']['chapter']}章 至 卷{b_info['end']['volume']}第{b_info['end']['chapter']}章）。\n"
                        "核心原则：绝对忠于原文严禁脑补；每条必须标注精确章号如 `[卷1 第142章]`；"
                        "人物/组织/道具一律按下方【全局规范实体词典】折算为规范名（杜绝跨批别名分裂）；忽略纯打斗水字数，只提状态变化与硬设定。\n"
                        f"\n{batch_glossary_brief}\n\n"
                        "输出标准 5 节 Markdown 到 ledger_markdown：\n"
                        "### 1. 主线事件与时间线（[章号] 时间锚点｜地点｜1句话因果）\n"
                        "### 2. 核心人物状态变更（实力/境界/职位、身体/生死、关系变动、关键道具/资产）\n"
                        "### 3. 新抛出/被改写的核心设定（规则、限制、代价、冷却、数值）\n"
                        "### 4. 伏笔与悬念追踪（[新埋伏笔] 与 [回收伏笔]，每条必附 `检索词: 词1/词2` 供 0-Token grep 核实）\n"
                        "### 5. 本批次疑似局部异常（前后矛盾、人名笔误、时间错乱）\n"
                        "返回 JSON {batch_range, ledger_markdown, local_anomaly_count}。"
                    )
                    res = await agent(prompt, schema=MAP_SCHEMA, role=f"Archivist-B{b_info['batch_id']:03d}", model=map_model)
                    md = f"## 批次 #{b_info['batch_id']:03d}：{res.get('batch_range', '')}\n\n" + (res.get("ledger_markdown") or "").strip() + "\n"
                    out_p.write_text(md, encoding="utf-8", newline="\n")
                    return b_info, len(md), len(batch_glossary_brief)

                done_win = await parallel(win, _map_one)
                for b_info, out_len, g_len in done_win:
                    tracker.record_llm_call(map_model, wt.estimate_tokens(b_info["chars"] + g_len) + 600, wt.estimate_tokens(out_len) + 200)

        for b in chunks["batches"]:
            lpath = batch_files_map[b["batch_id"]]
            txt = lpath.read_text(encoding="utf-8") if lpath.exists() else ""
            ledger_parts.append(txt)
            for v_num in range(b["start"]["volume"], b["end"]["volume"] + 1):
                ledger_by_vol[v_num].append(txt)

        full_ledger_text = f"# 《{book_title}》全书状态总账（Map 汇总｜{len(chapters)} 章）\n\n" + "\n---\n\n".join(ledger_parts)
        full_ledger_path.write_text(full_ledger_text, encoding="utf-8", newline="\n")
        tracker.log_event(f"Map 建账完成：{len(chunks['batches'])} 批（缓存命中 {map_cached_hits}）→ {len(full_ledger_text):,} 字总账", level="ok", phase="Map 建账")
        # 登记传统全书无 Map-Reduce 逐章重读基线，避免 savings_pct 退化为 0.0%
        tracker.record_zero_op(0, baseline_saved=max(1, len(chapters)) * wt.TRADITIONAL_BASELINE_TOKENS_PER_CHAPTER)
tracker.state["active_run"]["run_completed"] = 2

# ==============================================================================
# Phase 3: Reduce 全局对账排雷（6 大超长篇绝症）+ 独立核实员回查原文防幻觉
# ==============================================================================
REDUCE_FINDING = {
    "type": "object",
    "properties": {
        "ref": {"type": "string"},
        "dimension": {"type": "string"},
        "severity": {"type": "string", "enum": ["S", "A", "B"]},
        "chapters": {"type": "string"},
        "conflict_detail": {"type": "string"},
        "min_cost_fix": {"type": "string"},
        "verify_keywords": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["ref", "dimension", "severity", "chapters", "conflict_detail", "min_cost_fix", "verify_keywords"],
}
REDUCE_SCHEMA = {
    "type": "object",
    "properties": {
        "findings": {"type": "array", "items": REDUCE_FINDING},
        "top3_fatal_summary": {"type": "string"},
    },
    "required": ["findings", "top3_fatal_summary"],
}
VERIFY_SCHEMA = {
    "type": "object",
    "properties": {"ref": {"type": "string"}, "holds": {"type": "boolean"}, "evidence_note": {"type": "string"}},
    "required": ["ref", "holds", "evidence_note"],
}

reduce_findings = []
verified_reduce = []
top3_fatal_notes = []
checked_refs = set()  # 已进入独立核实环节的发现 ref（区分「核实后否决」与「名额限制未核实」）

if do_map_reduce and full_ledger_path.exists():
    ledger_text = full_ledger_path.read_text(encoding="utf-8")
    ledger_chars = len(ledger_text)
    phase(f"3. Reduce 全局逻辑与六大绝症终审（模型={reduce_model}）+ 独立核实原文防幻觉（模型={verify_model}）")
    tracker.set_phase(3, "3. Reduce 全局终审+原文核实", role="Reduce-Auditor", model=reduce_model)

    reduce_streams = (
        [
            ("规则数值时间线", "聚焦：①战力阶位、能力倍率（如400%与四百倍混写）与大额百分比/资产算术核对；②时间线、倒计时、术后/冷却窗口与人物年龄算术错乱；③核心道具/样本的存放地点与回述错位。"),
            ("人物身份伏笔", "聚焦：①人物姓名、性别、头衔/职位串写与身份摇摆；②人物“蒸发”与“诈尸”/伤势时空逻辑；③烂尾伏笔清单（区分为确认烂尾 vs 合理留白，须给精确检索词）。"),
            ("结构伦理结局", "聚焦：①“换地图复读机”与免单-奖励复用节奏；②主角救助伦理失信、延迟救援、涉案资产归属与 OOC 风险；③核心设定与大结局自洽性、剧情因果与机械降神。"),
        ]
        if (len(chapters) >= 100 or ledger_chars > 120000)
        else [
            ("全书六大绝症", "逐项审计：①战力与数值通胀/世界观吃书；②人物“蒸发”与“诈尸”/身份串写；③烂尾伏笔清单；④时间线与年龄算术错乱；⑤“换地图复读机”与伦理OOC；⑥核心设定与大结局自洽性、剧情因果与机械降神。"),
        ]
    )

    # 3 路 Reduce 时先做 0-Token 维度切片，每路仅读各自对应节（消除 3 倍重复灌入整份总账）
    stream_inputs = []
    for stream_name, stream_focus in reduce_streams:
        if len(reduce_streams) > 1 and stream_name in _STREAM_SECTION_RULES:
            sliced_txt = _slice_ledger_for_stream(ledger_text, stream_name)
            slug = _STREAM_SECTION_RULES[stream_name]["slug"]
            slice_path = qc_dir / f"full-book-ledger.{slug}.md"
            slice_path.write_text(sliced_txt, encoding="utf-8", newline="\n")
            tracker.record_zero_op(1)
            stream_inputs.append((stream_name, stream_focus, slice_path, sliced_txt))
        else:
            stream_inputs.append((stream_name, stream_focus, full_ledger_path, ledger_text))

    async def _reduce_one(s_item):
        stream_name, stream_focus, s_path, s_txt = s_item
        r_prompt = (
            f"你是专攻百万字超长篇的逻辑审计总监（独立新窗口，严禁客套、严禁空泛夸奖、无硬伤的维度切勿凑数）。\n"
            f"请通盘审阅《{book_title}》维度切片状态总账：`{s_path.as_posix()}`，并参考 0-Token 扫雷报告：`{(qc_dir / 'manuscript-sweep.md').as_posix()}`。\n"
            f"你的审查重点（{stream_name}）：{stream_focus}\n"
            "纪律：\n"
            "1. 每条 conflict_detail 必须并列写出前后矛盾点与章号锚点；\n"
            "2. 每条必须给出 1–4 个精确正文关键词写入 verify_keywords（如伏笔核心词、角色名、道具名），供下游 0-Token 全文检索先排幻觉；\n"
            "3. min_cost_fix 必须遵循最小修改成本原则（优先局部加 1-2 段补丁或微调台词圆回，除非无解勿建议重写整卷）；\n"
            "4. top3_fatal_summary 用 ≤300 字总结最致命的 3 个结构硬伤。\n"
            "至多输出 18 条按 S→A→B 排序的发现。返回 JSON {findings, top3_fatal_summary}。"
        )
        r_res = await agent(r_prompt, schema=REDUCE_SCHEMA, role=f"Reduce-{stream_name}", model=reduce_model)
        return stream_name, s_txt, r_res

    reduce_outs = await parallel(stream_inputs, _reduce_one)
    for stream_name, s_txt, r_res in reduce_outs:
        reduce_findings.extend(r_res.get("findings") or [])
        if r_res.get("top3_fatal_summary"):
            top3_fatal_notes.append(f"【{stream_name}】{r_res['top3_fatal_summary']}")
        tracker.record_llm_call(reduce_model, wt.estimate_tokens(s_txt) + 1500, wt.estimate_tokens(json.dumps(r_res, ensure_ascii=False)) + 400)

    # Independent verbatim source verification on S, A, and B factual findings (0-Token full-book grep FIRST, then ephemeral parallel LLM verify!)
    # 按严重度配额核实：S 级全核（超额也必须核，绝不静默漏检），A/B 级共用剩余名额；
    # 名额外的条目不再误标为幻觉，而是「未核实(名额限制)」并单列为需人工确认项（存在未核实 S 级时不自动放行）
    sev_order = {"S": 0, "A": 1, "B": 2}
    verify_quota = 25
    sev_sorted = sorted(
        [f for f in reduce_findings if f.get("severity") in ("S", "A", "B")],
        key=lambda x: sev_order.get(x.get("severity", "B"), 9),
    )
    s_findings = [f for f in sev_sorted if f.get("severity") == "S"]
    ab_findings = [f for f in sev_sorted if f.get("severity") != "S"]
    to_check = s_findings + ab_findings[:max(0, verify_quota - len(s_findings))]
    checked_refs = {f["ref"] for f in to_check}
    if to_check:
        tracker.set_phase(3, "3. 0-Token 检索前置 + 短命并行核实排幻觉", role="Source-Verifier", model=verify_model)
        # 短命独立并行 agent 逐条核实并销毁，消除单会话 O(N^2) 滚雪球
        _SRC_VERIFY_SYS = (
            f"你是独立原文核实员（只读不改文件）。项目根目录：`{project_root.as_posix()}`；切片目录：`{(qc_dir / 'chunks').as_posix()}`。"
            "你会同时收到 Python 0-Token 全文检索结果（若检索显示某所谓“烂尾伏笔/蒸发人物”在后文其实出现并回收了，必须果断判 holds=false，彻底拦截 Map 漏记导致的假阳性）。\n"
        )
        # 先 0-Token 全文检索预处理，再每 4 条并发短命独立 agent 核实
        prepared_checks = []
        for item in to_check:
            kws = item.get("verify_keywords") or []
            grep_res = mqc.verify_keywords_in_manuscript(chapters, kws, max_hits_per_kw=8) if kws else {"keyword_count": 0, "results": []}
            tracker.record_zero_op(1)
            prepared_checks.append((item, grep_res))

        for i_v in range(0, len(prepared_checks), 4):
            v_win = prepared_checks[i_v:i_v + 4]

            async def _verify_one(pair):
                item, grep_res = pair
                v_prompt = (
                    _SRC_VERIFY_SYS
                    + "核实条目：\n"
                    + json.dumps(item, ensure_ascii=False)
                    + "\n\nPython 0-Token 全书精确检索回执（以此为硬事实基线，必要时再读切片确认）：\n"
                    + json.dumps(grep_res, ensure_ascii=False)[:3500]
                    + "\n至多 3 次读文件，返回 {ref, holds, evidence_note}。"
                )
                v_res = await agent(v_prompt, schema=VERIFY_SCHEMA, role=f"Source-Verifier-{item['ref']}", model=verify_model)
                return item, grep_res, v_prompt, v_res

            done_v = await parallel(v_win, _verify_one)
            for item, grep_res, v_prompt, v_res in done_v:
                tracker.record_llm_call(
                    verify_model,
                    wt.estimate_tokens(v_prompt) + 900,
                    wt.estimate_tokens(json.dumps(v_res, ensure_ascii=False)) + 200,
                )
                if v_res.get("holds"):
                    enriched = dict(item)
                    enriched["grep_summary"] = grep_res.get("results") or []
                    enriched["verified_note"] = v_res.get("evidence_note", "")
                    verified_reduce.append(enriched)
    tracker.log_event(
        f"Reduce 终审：候选 {len(reduce_findings)} 条｜核实 {len(to_check)} 条（S 级全核）｜成立 {len(verified_reduce)}｜超名额未核实 {len(reduce_findings) - len(to_check)} 条",
        level="ok",
        phase="Reduce 对账",
    )
tracker.state["active_run"]["run_completed"] = 3

# ==============================================================================
# Phase 4: 单卷节奏与阅读体验体检（含第 1 卷黄金三章留存测试，每卷独立窗口）
# ==============================================================================
VOL_EXAM_SCHEMA = {
    "type": "object",
    "properties": {
        "volume": {"type": "integer"},
        "score_1_to_10": {"type": "number"},
        "top2_deductions": {"type": "array", "items": {"type": "string"}},
        "golden_first3_verdict": {"type": "string"},
        "cut_30pct_filler_ranges": {"type": "array", "items": {"type": "string"}},
        "climax_payoff_verdict": {"type": "string"},
        "character_arcs": {"type": "array", "items": {"type": "string"}},
        "ooc_and_risk_points": {"type": "array", "items": {"type": "string"}},
        "antagonist_verdict": {"type": "string"},
        "top3_high_roi_fixes": {"type": "array", "items": {"type": "string"}},
        "cut_or_add_checklist": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["volume", "score_1_to_10", "top2_deductions", "climax_payoff_verdict", "top3_high_roi_fixes"],
}

volume_exam_results = []
if do_volume_exam and chapters:
    by_vol = defaultdict(list)
    for c in chapters:
        by_vol[c["volume"]].append(c)
    vol_keys = sorted(by_vol.keys())
    phase(f"4. 单卷体验与黄金三章留存体检（共 {len(vol_keys)} 卷，每卷独立窗口，模型={reduce_model}）")
    tracker.set_phase(4, f"4. 单卷体检（{len(vol_keys)} 卷）", role="Chief-Editor-Volume", model=reduce_model)

    for v in vol_keys:
        v_chs = by_vol[v]
        open_chs = v_chs[:3]
        open_keys = {(c["volume"], c["chapter"]) for c in open_chs}
        mid_troughs = mqc.pick_volume_mid_troughs(v_chs, count=2)
        mid_keys = {(mt["chapter_obj"]["volume"], mt["chapter_obj"]["chapter"]) for mt in mid_troughs}
        climax_chs = [c for c in (v_chs[-3:] if len(v_chs) > 3 else []) if (c["volume"], c["chapter"]) not in open_keys and (c["volume"], c["chapter"]) not in mid_keys]
        pack_parts_desc = "账本 + 开篇正文" + (" + 中段最低张力抽样" if mid_troughs else "") + (" + 收尾高潮正文" if climax_chs else "")
        v_pack = vol_exam_dir / f"vol{v}_exam_pack.md"
        v_lines = [
            f"# 《{book_title}》第{num_to_cn(v)}卷 体验体检材料包（共 {len(v_chs)} 章｜{pack_parts_desc}）",
            "",
            f"- 题材：{genre}｜目标读者：{audience}｜核心卖点：{selling}｜叙事基调：{tone}",
            "",
            "## 一、本卷状态账本摘录",
            "",
            ("\n\n".join(ledger_by_vol.get(v) or []))[:80000] or "（未跑 Map 账本，以下结合抽样正文体检）",
            "",
            f"## 二、本卷开篇正文（前 {len(open_chs)} 章）",
            "",
        ]
        for c in open_chs:
            v_lines += [f"### {c['title']}", "", c["body"][:6000], ""]
        if mid_troughs:
            v_lines += ["## 三、本卷中段低谷/疑似灌水抽样正文（0-Token 张力最低 1–2 章，专查中段盲区）", ""]
            for mt in mid_troughs:
                mc = mt["chapter_obj"]
                v_lines += [
                    f"### {mc['title']}（驱动分 {mt['drive_score']}｜张力 {mt['tension']}｜钩子 {mt['hook_intensity']}｜信息密度 {mt['info_density']}）",
                    "",
                    mc["body"][:6000],
                    "",
                ]
        if climax_chs:
            sec_no = "四" if mid_troughs else "三"
            v_lines += [f"## {sec_no}、本卷收尾/高潮正文（去重后 {len(climax_chs)} 章）", ""]
            for c in climax_chs:
                v_lines += [f"### {c['title']}", "", c["body"][:6000], ""]
        v_pack_text = "\n".join(v_lines) + "\n"
        v_pack.write_text(v_pack_text, encoding="utf-8", newline="\n")

        v_sha = hashlib.sha256(v_pack_text.encode("utf-8")).hexdigest()[:16]
        v_cache_path = vol_exam_dir / f"vol{v}_exam_{v_sha}.json"
        if not force_map and v_cache_path.exists():
            try:
                vres = json.loads(v_cache_path.read_text(encoding="utf-8"))
                volume_exam_results.append(vres)
                tracker.record_cache(hits=1, misses=0)
                continue
            except Exception:
                pass
        tracker.record_cache(hits=0, misses=1)

        first3_clause = "（第 1 卷必查：黄金前 3 章是否迅速立住核心悬念与主角魅力、入戏是否太慢、设定抛得是否过密劝退）" if v == vol_keys[0] else ""
        mid_clause = (
            "明确判断第③节中段抽样究竟是“健康呼吸留白”还是“无效注水/弃书低谷”"
            if mid_troughs
            else "本卷篇幅较短未单列中段抽样，请直接结合全卷已附正文与账本判断节奏紧凑度及是否存在冗余段落"
        )
        vp = (
            f"你是深谙读者心理的毒舌出版/网文主编（独立新窗口，严禁废话，每条批评须定位具体章回并说明为何让读者出戏/弃书）。\n"
            f"请阅读第{num_to_cn(v)}卷体检包：`{v_pack.as_posix()}`（含{pack_parts_desc}，已自动去重）。\n"
            f"作品基线：题材={genre}｜目标读者={audience}｜卖点={selling}｜基调={tone}（勿用无关题材套路误杀）。\n"
            f"诊断维度：\n"
            f"1. 开篇留存{first3_clause}；\n"
            f"2. 本卷存在价值与中段检视（砍掉 30% 是否伤主线？{mid_clause}）；\n"
            f"3. 期待感与高潮兑现（铺垫 vs 爆发力，有无泄气）；\n"
            f"4. 人物弧光（开局→核心转折→卷末）与 OOC/强行降智/圣母/黑化及潜在雷点；\n"
            f"5. 单卷反派压迫感与配角立体度；\n"
            f"6. 给出 1-10 评分、最致命 2 扣分项、3 个最低成本最高性价比修改建议与删减/增补清单。\n"
            "返回严格 JSON。"
        )
        vres = await agent(vp, schema=VOL_EXAM_SCHEMA, role=f"VolumeEditor-v{v}", model=reduce_model)
        wt.atomic_replace_text(v_cache_path, json.dumps(vres, ensure_ascii=False, indent=2) + "\n")
        volume_exam_results.append(vres)
        tracker.record_llm_call(reduce_model, wt.estimate_tokens(v_pack_text) + 900, wt.estimate_tokens(json.dumps(vres, ensure_ascii=False)) + 300)
    tracker.log_event(f"单卷体验体检完成：{len(volume_exam_results)} 卷", level="ok", phase="单卷体检")
tracker.state["active_run"]["run_completed"] = 4

# ==============================================================================
# Phase 5: 二八分层微观精修（仅黄金 10%，每次 3-5 章独立窗口，保留作者毛边感）
# ==============================================================================
MICRO_SCHEMA = {
    "type": "object",
    "properties": {
        "chapters": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "chapter_label": {"type": "string"},
                    "issues": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "excerpt": {"type": "string"},
                                "issue_type": {"type": "string"},
                                "rewrite_demo": {"type": "string"},
                            },
                            "required": ["excerpt", "issue_type", "rewrite_demo"],
                        },
                    },
                    "pacing_and_hook_note": {"type": "string"},
                },
                "required": ["chapter_label", "issues", "pacing_and_hook_note"],
            },
        },
    },
    "required": ["chapters"],
}

micro_results = []
micro_batches = (sweep["golden_10"].get("micro_batches") or [])[:max(0, max_micro_batches)]
if do_micro_polish and micro_batches:
    phase(f"5. 黄金 10% 微观逐章精修（{len(micro_batches)} 批 × 3-5 章，只出建议示范、保留作者毛边感，模型={micro_model}）")
    tracker.set_phase(5, f"5. 黄金10%微观精修（{len(micro_batches)} 批）", role="LineEditor-Micro", model=micro_model)

    ch_by_gidx = {c["global_idx"]: c for c in chapters}
    for b_idx, batch_items in enumerate(micro_batches, 1):
        b_pack = micro_dir / f"golden_batch_{b_idx:02d}.md"
        b_lines = [f"# 黄金 10% 微观精修批次 #{b_idx:02d}（共 {len(batch_items)} 章）", ""]
        for it in batch_items:
            c_obj = ch_by_gidx.get(it["global_idx"])
            if not c_obj:
                continue
            b_lines += [
                f"## [卷{c_obj['volume']} 第{c_obj['chapter']}章] {c_obj['title']}（入选：{','.join(it['reasons'])}）",
                "",
                c_obj["body"],
                "",
            ]
        b_pack_text = "\n".join(b_lines) + "\n"
        b_pack.write_text(b_pack_text, encoding="utf-8", newline="\n")

        b_sha = hashlib.sha256(b_pack_text.encode("utf-8")).hexdigest()[:16]
        b_cache_path = micro_dir / f"golden_batch_{b_idx:02d}_{b_sha}.json"
        if not force_map and b_cache_path.exists():
            try:
                mres = json.loads(b_cache_path.read_text(encoding="utf-8"))
                micro_results.append({"batch_id": b_idx, "chapters": mres.get("chapters") or []})
                tracker.record_cache(hits=1, misses=0)
                continue
            except Exception:
                pass
        tracker.record_cache(hits=0, misses=1)

        mp = (
            "你是文字洁癖极重的资深文字编辑（独立新窗口，只读不改原文件）。\n"
            f"请逐章精查 `{b_pack.as_posix()}`（每章聚焦 6 项：POV 视角偏移、Tell-Don't-Show 过度解释情绪、对话同质化与播音腔/翻译腔、高频词与句式重复、冗余注水、错别字/标点/称呼笔误）。\n"
            "**核心铁律：保留作者个人“毛边感”与辨识度**——只挑确凿的硬伤、干瘪抽象句与重复词给出修改示范，切勿把有个人风格的句子洗成四平八稳的模板腔。\n"
            "每章列出至多 6 条最高价值修改点 `{excerpt, issue_type, rewrite_demo}`，并用 2-3 句话写 `pacing_and_hook_note` 评价节奏感与章末钩子。返回 JSON {chapters}。"
        )
        mres = await agent(mp, schema=MICRO_SCHEMA, role=f"LineEditor-B{b_idx:02d}", model=micro_model)
        wt.atomic_replace_text(b_cache_path, json.dumps(mres, ensure_ascii=False, indent=2) + "\n")
        micro_results.append({"batch_id": b_idx, "chapters": mres.get("chapters") or []})
        tracker.record_llm_call(micro_model, wt.estimate_tokens(b_pack_text) + 700, wt.estimate_tokens(json.dumps(mres, ensure_ascii=False)) + 300)
    tracker.log_event(f"黄金 10% 微观精修完成：{len(micro_results)} 批", level="ok", phase="微观精修")
tracker.state["active_run"]["run_completed"] = 5

# ==============================================================================
# Phase 6: 0-Token 终审总报告汇总落盘（含发布门控签章与全书正文 SHA-256 指纹）
# ==============================================================================
phase("6. 零 Token 完本质检总报告与索引落盘")
tracker.set_phase(6, "6. 终审汇总落盘", role="Python 报告引擎", model="0-token")
tracker.record_zero_op(1)

phases_completed = ["sweep"]
if do_map_reduce:
    phases_completed += ["map", "reduce_verify"]
if do_volume_exam:
    phases_completed.append("volume_exam")
if do_micro_polish:
    phases_completed.append("micro_polish")
phases_completed.append("master_report")

block_sevs = {str(x).upper() for x in ((cfg.qc or {}).get("block_release_severities") or ["S", "A"])}
verified_s_count = sum(1 for x in verified_reduce if str(x.get("severity", "")).upper() == "S")
verified_a_count = sum(1 for x in verified_reduce if str(x.get("severity", "")).upper() == "A")
blocking_verified_count = sum(1 for x in verified_reduce if str(x.get("severity", "")).upper() in block_sevs)
# 超出核实名额未逐条核实的发现（报告单列需人工确认；其中存在 S 级时不自动放行）
unverified_findings = [f for f in reduce_findings if f["ref"] not in checked_refs]
unverified_s_count = sum(1 for f in unverified_findings if str(f.get("severity", "")).upper() == "S")
vol_scores = [float(v.get("score_1_to_10", 0)) for v in volume_exam_results if v.get("score_1_to_10") is not None]
min_vol_score = min(vol_scores) if vol_scores else None
release_ready = bool(
    sweep.get("ok_hard_gates")
    and do_map_reduce
    and blocking_verified_count == 0
    and unverified_s_count == 0
)

master_payload = {
    "status": "completed",
    "completed_at": wt.now_iso(),
    "release_ready": release_ready,
    "block_release_severities": sorted(block_sevs),
    "title": book_title,
    "volumes": manuscript_fp["volumes"],
    "manuscript_sha256": manuscript_fp["manuscript_sha256"],
    "phases_completed": phases_completed,
    "recommended_qc_mode": sweep["recommended_qc_mode"],
    "total_chapters": len(chapters),
    "total_chars": sweep["length"].get("stats", {}).get("total_chars", 0),
    "hard_blocker_count": sweep["hard_blocker_count"],
    "sweep_report": sweep.get("report_md", ""),
    "chunks_manifest": chunks.get("manifest_path", ""),
    "prompts_dir": prompts_info.get("output_dir", ""),
    "full_ledger": cfg.rel_posix(full_ledger_path) if full_ledger_path.exists() else "",
    "reduce_candidates": len(reduce_findings),
    "reduce_verified_sa": len(verified_reduce),
    "verified_s_count": verified_s_count,
    "verified_a_count": verified_a_count,
    "blocking_verified_count": blocking_verified_count,
    "unverified_quota_count": len(unverified_findings),
    "unverified_s_count": unverified_s_count,
    "min_volume_score": min_vol_score,
    "top3_fatal_summary": top3_fatal_notes,
    "verified_reduce_findings": verified_reduce,
    "all_reduce_findings": reduce_findings,
    "volume_exams": volume_exam_results,
    "micro_polish_batches": micro_results,
}
wt.atomic_replace_text(master_json_path, json.dumps(master_payload, ensure_ascii=False, indent=2) + "\n")

blocked_reason = (
    f"存在 {blocking_verified_count} 条核实成立的 {sorted(block_sevs)} 级硬伤或机械阻塞"
    + (f"，另有 {unverified_s_count} 条 S 级发现因核实名额限制未核实（需人工确认）" if unverified_s_count else "")
    + "，禁止发布正式版"
)
md = [
    f"# 《{book_title}》完本全书工业级质检终审总报告",
    "",
    f"- 放行签章：**{'PASS（全部质检已结束且零阻塞，允许发布正式版）' if release_ready else f'BLOCKED（{blocked_reason}）'}**",
    f"- 作品规模：{len(chapters)} 章 / {master_payload['total_chars']:,} 字｜覆盖卷：{manuscript_fp['volumes']}｜执行模式：**{sweep['recommended_qc_mode']}**",
    f"- 正文校验指纹：`{manuscript_fp['manuscript_sha256'][:16]}…`（改稿后须重跑复检）",
    f"- 0-Token 扫雷报告：`{sweep.get('report_md', '')}`（硬阻塞 {sweep['hard_blocker_count']}｜形近漂移 {len(sweep['entity_drift'])}｜人物蒸发 {len(sweep['character_evaporation'])}｜黄金10% {sweep['golden_10']['golden_count']} 章）",
    f"- 全书状态总账：`{master_payload['full_ledger'] or '未生成'}`｜定制提示词包：`{prompts_info.get('output_dir', '')}`",
    "",
]
if top3_fatal_notes:
    md += ["## 一、全书结构最致命硬伤摘要（≤300 字）", ""] + [f"- {x}" for x in top3_fatal_notes] + [""]

md += [
    f"## 二、全局对账排雷（六大绝症｜候选 {len(reduce_findings)} 条｜原文核实成立 S/A {len(verified_reduce)} 条）",
    "",
    "| 严重度 | 维度 | 涉及章节 | 冲突详情 | 最小成本修补方案 | 原文核实 |",
    "| --- | --- | --- | --- | --- | --- |",
]
ver_map = {x["ref"]: x.get("verified_note", "成立") for x in verified_reduce}
for f in reduce_findings:
    if f["ref"] in ver_map:
        vtag = f"✓ {ver_map[f['ref']][:40]}"
    elif f["ref"] in checked_refs:
        vtag = "未过核实/幻觉剔除"
    else:
        vtag = "未核实(名额限制)"
    md.append(
        f"| {f['severity']} | {f['dimension']} | {f['chapters']} | "
        f"{f['conflict_detail'].replace('|', '｜')} | {f['min_cost_fix'].replace('|', '｜')} | {vtag.replace('|', '｜')} |"
    )

if unverified_findings:
    md += [
        "",
        f"### 需人工确认（核实名额限制，未逐条核实 {len(unverified_findings)} 条，其中 S 级 {unverified_s_count} 条；存在未核实 S 级时不自动放行）",
        "",
    ]
    for f in unverified_findings:
        md.append(
            f"- [{f['severity']}] {f['dimension']}｜{f['chapters']}｜{f['conflict_detail'].replace('|', '｜')[:120]}"
        )

if volume_exam_results:
    md += ["", "## 三、单卷阅读体验与黄金三章体检", ""]
    for vr in volume_exam_results:
        md += [
            f"### 第{num_to_cn(vr['volume'])}卷（评分：{vr['score_1_to_10']}/10）",
            f"- 最致命 2 扣分项：{'；'.join(vr.get('top2_deductions') or [])}",
            f"- 高潮兑现：{vr.get('climax_payoff_verdict', '')}",
        ]
        if vr.get("golden_first3_verdict"):
            md.append(f"- 黄金三章留存：{vr['golden_first3_verdict']}")
        if vr.get("cut_30pct_filler_ranges"):
            md.append(f"- 砍 30% 注水候选：{'、'.join(vr['cut_30pct_filler_ranges'])}")
        if vr.get("top3_high_roi_fixes"):
            md.append("- 3 个最高性价比低成本改法：" + "；".join(vr["top3_high_roi_fixes"]))
        md.append("")

if micro_results:
    md += ["## 四、黄金 10% 微观逐章精修示范（保留作者毛边感，仅建议不自动覆盖）", ""]
    for mb in micro_results:
        for ch_r in mb["chapters"]:
            md += [f"### {ch_r['chapter_label']}", f"- 节奏与钩子：{ch_r['pacing_and_hook_note']}"]
            for iss in ch_r.get("issues") or []:
                md.append(f"  - `[{iss['issue_type']}]` `{iss['excerpt'][:40]}` → {iss['rewrite_demo']}")
            md.append("")

wt.atomic_replace_text(master_md_path, "\n".join(md) + "\n")
tracker.state["active_run"]["run_completed"] = 6
tracker.finish_run(
    "completed" if release_ready else "warning",
    f"完本质检结束：{len(chapters)} 章｜核实 S/A 硬伤 {len(verified_reduce)} 条（S={verified_s_count}/A={verified_a_count}）｜超名额未核实 {len(unverified_findings)} 条（S={unverified_s_count}）｜放行={'PASS' if release_ready else 'BLOCKED'}",
)
print(json.dumps({
    "status": "completed",
    "release_ready": release_ready,
    "manuscript_sha256": manuscript_fp["manuscript_sha256"],
    "report": cfg.rel_posix(master_md_path),
    "json": cfg.rel_posix(master_json_path),
    "sweep_report": sweep.get("report_md", ""),
    "prompts_dir": prompts_info.get("output_dir", ""),
    "verified_s_count": verified_s_count,
    "verified_a_count": verified_a_count,
    "verified_sa_count": len(verified_reduce),
    "blocking_verified_count": blocking_verified_count,
    "unverified_quota_count": len(unverified_findings),
    "unverified_s_count": unverified_s_count,
    "volume_exams": len(volume_exam_results),
    "micro_batches": len(micro_results),
    "workshop": tracker.summary_dict(),
}, ensure_ascii=False, indent=1))
