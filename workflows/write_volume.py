# -*- coding: utf-8 -*-
"""Antigravity run_workflow 编排脚本：整卷/区间极低 Token 循环写作 (write_volume)。

输入 Args:
  project (str, 可选): 项目根目录，默认 WORKSPACES[0]
  volume (int, 必填): 卷号
  from_ch (int, 默认 1): 起始章号
  to_ch (int, 默认整卷末章): 结束章号
  batch (int, 默认取 config budget.batch_rotate_chapters=3): 每几章重置写手上下文防雪球膨胀（1=每章全新最低峰值）
  review (bool, 默认 True): 是否每章独立审稿
  overwrite (bool, 默认 False): 是否覆盖已有成品（False=自动断点续跑）
  continuity_interval (int, 默认取 config=10): 每 N 章自动跑一次零 Token 多章连续性体检

极低 Token 设计亮点：
- 自动断点续跑（已有成品直接跳过）；
- 微批次轮换 + 显式 `del writer` 斩断二次方上下文滚雪球；
- 上一章衔接已由 `ctx.py chapter` 自动嵌入末 4 段（≤500 字），写手绝不再读 3500 字整章旧稿；
- 机械门与台账写入 100% 由 Python 零 token 执行。
"""
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path


def locate_engine(project_root, explicit=None):
    cands = []
    if explicit:
        cands.append(Path(explicit))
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
import ctx_prose_review  # noqa: E402
import ctx_style  # noqa: E402
import narrative_compiler as nc  # noqa: E402
import narrative_telemetry as nt  # noqa: E402
import prose_guards  # noqa: E402
import workshop_telemetry as wt  # noqa: E402
import world_kernel as wk  # noqa: E402


def _find_chapter_contract(cfg_obj, vol: int, ch_no: int):
    wdir = cfg_obj.volume_work_dir(vol)
    for cand in (
        wdir / "contracts" / f"ch{ch_no:03d}.json",
        wdir / "ctx" / f"contract-ch{ch_no:03d}.json",
    ):
        if cand.exists():
            try:
                data = json.loads(cand.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
    return None


def _commit_world_ledger_chapter(cfg_obj, vol: int, ch_no: int, prose_p: Path, meta: dict, end_state: str, ch_chars: int) -> dict:
    """v2 世界内核写闭环：正文过门后安全对账并落盘事件（无手写契约时提交 CHAPTER_COMMIT），出错优雅降级。"""
    if not wk.has_world_ledger(cfg_obj) or not prose_p or not prose_p.exists():
        return {"skipped": True}
    try:
        cur_tick = wk.chapter_to_tick(cfg_obj, vol, ch_no)
        prose_sha = hashlib.sha256(prose_p.read_bytes()).hexdigest()[:24]
        contract = _find_chapter_contract(cfg_obj, vol, ch_no)
        events_to_commit = []
        contract_status = "none"
        if contract:
            rec = nc.reconcile_prose_contract(cfg_obj, prose_p, contract)
            dry = nc.dry_run_contract(cfg_obj, contract)
            if rec.get("ok") and dry.get("ok") and dry.get("risk_level") != "RED":
                events_to_commit.extend(nc.normalize_contract_events(cfg_obj, contract))
                contract_status = f"committed({dry.get('risk_level', 'GREEN')})"
            else:
                contract_status = f"blocked(rec_ok={rec.get('ok')},risk={dry.get('risk_level')})"
                log(f"[v2世界内核] 卷{vol} ch{ch_no} 契约对账/预演未放行：{contract_status}，仅提交 CHAPTER_COMMIT")
        ast_res = nc.emit_verified_ast(cfg_obj, vol, ch_no, prose_p, contract=contract)
        already_committed = any(
            str(ev.get("type") or "").upper() == "CHAPTER_COMMIT"
            and int(ev.get("volume") or 0) == vol
            and int(ev.get("chapter") or 0) == ch_no
            and str((ev.get("payload") or {}).get("sha256") or "") == prose_sha
            for ev in wk.load_events(cfg_obj)
        )
        if not already_committed:
            events_to_commit.append({
                "type": "CHAPTER_COMMIT",
                "volume": vol,
                "chapter": ch_no,
                "tick": cur_tick,
                "actor": "",
                "target": f"v{vol}_ch{ch_no:03d}",
                "payload": {
                    "title": meta.get("name", "") if isinstance(meta, dict) else "",
                    "chars": int(ch_chars),
                    "end_state": (end_state or "").strip()[:300],
                    "sha256": prose_sha,
                    "verified_ast": bool(ast_res.get("verified")),
                    "contract_status": contract_status,
                },
                "source": "workflow_commit",
            })
        committed = wk.append_events(cfg_obj, events_to_commit, volume=vol) if events_to_commit else []
        return {
            "ok": True,
            "tick": cur_tick,
            "committed_count": len(committed),
            "contract_status": contract_status,
            "verified_ast": bool(ast_res.get("verified")),
        }
    except Exception as exc:
        log(f"[v2世界内核][降级] 卷{vol} ch{ch_no} 事件提交失败（不影响写稿主流程）：{exc}")
        return {"ok": False, "error": str(exc)}


def _build_review_repair_context(prose_p: Path, review_findings: list, max_lines: int = 60) -> str:
    """0-Token 按审稿意见定位命中行与前后切片，供全新轻量修稿 agent 直接 edit_file。"""
    if not prose_p or not prose_p.exists() or not review_findings:
        return ""
    f_js = json.dumps(review_findings, ensure_ascii=False)
    matched = set(prose_guards.extract_issue_lines(f_js))
    lines = prose_p.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n").splitlines()
    if lines:
        non_empty = [idx for idx, ln in enumerate(lines, 1) if ln.strip() and not ln.strip().startswith("#")]
        for fi in review_findings:
            where = str(fi.get("where") or "")
            what = str(fi.get("what") or "")
            for m in re.finditer(r"第\s*(\d+)\s*段", where):
                p_no = int(m.group(1))
                if 1 <= p_no <= len(non_empty):
                    matched.add(non_empty[p_no - 1])
            for m in re.finditer(r"[“「『\"]([^”」』\"\n]{4,24})[”」』\"]", where + " " + what):
                needle = m.group(1).strip()
                for idx, ln in enumerate(lines, 1):
                    if needle in ln:
                        matched.add(idx)
                        break
    return prose_guards.build_numbered_repair_context(
        prose_p, f_js, issue_lines=sorted(matched), context_radius=3, max_lines=max_lines
    )

cfg = load_config(str(project_root))
volume = int(args["volume"])
o = Outline(volume, cfg)
if not o.ok or not o.chapters:
    raise RuntimeError(f"第 {volume} 卷细纲不存在或为空")
from_ch = int(args.get("from_ch", min(o.chapters)))
to_ch = int(args.get("to_ch", max(o.chapters)))
batch = max(1, int(args.get("batch", cfg.budget.get("batch_rotate_chapters", 3))))
do_review = args.get("review", True) is not False
overwrite = bool(args.get("overwrite", False))
cont_interval = int(args.get("continuity_interval", cfg.budget.get("continuity_audit_interval", 10)))
strict_continuity = bool(args.get("strict_continuity", False))
writer_model = args.get("writer_model") or cfg.budget.get("writer_model", "inherit")
climax_model = args.get("climax_model") or cfg.budget.get("climax_model", "pro")
reviewer_model = args.get("reviewer_model") or cfg.budget.get("reviewer_model", "inherit")

DRAFT_SCHEMA = {
    "type": "object",
    "properties": {
        "path": {"type": "string"},
        "chars": {"type": "integer"},
        "gap_note": {"type": "string"},
        "end_state": {"type": "string"},
    },
    "required": ["path", "chars"],
}
REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string"},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"where": {"type": "string"}, "what": {"type": "string"}, "fix": {"type": "string"}},
                "required": ["where", "what", "fix"],
            },
        },
    },
    "required": ["verdict", "findings"],
}
_gate = ctx_style.prose_gate_clauses(cfg, run_conj=" 且")  # 硬门数字取自配置，与单章质检的判废口径同源（此前在这里写死）
WRITER_SYS = (
    "你是长篇小说正文写手（微批次连续写稿，保持语感与称谓连贯）。硬性纪律：\n"
    "1. 只读单章写作包（包内 §2 已嵌入上一章末段衔接窗与终态核对，绝不再读上一章全文或整卷细纲）。\n"
    f"2. 逐句落实细纲「剧情」且顺序不变；{_gate['ending'] or '末段'}逐字落位「章末钩子」且禁泄气收尾；贴合 §6 文风 DNA 与正反例标杆；首段禁裸日期与纯景物慢热起手；"
    f"弯引号{_gate['dialog_rule']}；{ctx_style.clause('', _gate['para'], '防文字墙；')}忌高频 AI 套话；零总纲说明词。\n"
    "3. 写完直接 finish，在返回 JSON 的 end_state 字段用 1 行记录本章终态（时间节点 | 伤势/关键物件 | 人员/资源变更），不写入正文；不自行跑终端自检；修订时仅用 edit_file 局部修改。"
)
REVIEWER_SYS = (
    "你是独立审稿员（不改文件）。只读精简审稿包与待审正文，核查六字段落实、视点限知、声纹区分、本作文风 DNA 贴合度与钩子；"
    "只列必须修改的实质问题（≤5 条），不提风格偏好，不重复判机械项。"
)
REPAIR_SYS = (
    "你是小说局部微创修稿员（短命独立窗口）。硬性纪律：\n"
    "1. 仅根据提供的报错/审稿意见与带行号局部原文切片，用 edit_file 做最小局部修改（严禁整章重写，不读无关文件）。\n"
    "2. 保持原有人物声纹、剧情主干、首行标题与中文全角弯引号；禁止引入高频 AI 套话。\n"
    "3. 改完立即 finish 返回 {path, chars, gap_note, end_state}，严禁把终态写进正文文件。"
)

phase(f"第{num_to_cn(volume)}卷正文循环（ch{from_ch}—{to_ch}，batch={batch}）")
target_chs = [c for c in range(from_ch, to_ch + 1) if c in o.chapters]
tracker = wt.WorkshopTracker(cfg, "write_volume")
dash_path = tracker.start_run(
    volume=volume,
    chapter=from_ch,
    chapter_title=o.chapters.get(from_ch, {}).get("name", ""),
    ch_range=[from_ch, to_ch],
    run_total=max(1, len(target_chs)),
    phases=[
        ("按需章包", "0-token"),
        ("微批次写稿", writer_model),
        ("机械门校验", "0-token"),
        ("精简审稿", reviewer_model if do_review else "0-token"),
        ("连续性体检", "0-token"),
        ("零耗台账", "0-token"),
    ],
    active_role="整卷编排器",
    active_model="0-token",
)
log(f"工坊看板已就绪：{cfg.rel_posix(dash_path)}")

writer = None
written_in_batch = 0
batch_idx = 0
rows = []
skipped = []
v_signals = []
continuity_alerts = []
halted_by_continuity = False

for ch in range(from_ch, to_ch + 1):
    if ch not in o.chapters:
        log(f"跳过 ch{ch}（细纲无此章）")
        continue
    existing = ctx_prose_review.find_prose_file(cfg, volume, ch)
    if not overwrite and prose_guards.is_chapter_completed(cfg, volume, ch, existing, require_review=do_review):
        skipped.append(ch)
        if existing and existing.exists():
            _sig = nt.measure_chapter_signals(existing)
            _sig["chapter"] = ch
            v_signals.append(_sig)
        tracker.state["active_run"]["run_completed"] = int(tracker.state["active_run"].get("run_completed", 0)) + 1
        tracker.record_zero_op(1)
        tracker.flush(render_html=False)
        log(f"ch{ch:03d} 已通过状态机验收 {existing.name}，跳过（断点续跑）")
        continue

    ch_meta = o.chapters[ch]
    cur_tick = wk.chapter_to_tick(cfg, volume, ch)
    if wk.has_world_ledger(cfg):
        wk.run_offscreen_world_tick(cfg, cur_tick, volume=volume, chapter=ch, dry_run=False)
    pid_now = nt.compute_pacing_pid(v_signals, total_chapters=cfg.volume_total_chapters(volume)) if v_signals else {"directives": []}
    radar_now = nt.scan_foreshadowing_radar(cfg, cur_tick) if wk.has_world_ledger(cfg) else {"alerts": []}
    lane_info = nt.route_chapter_lane(cfg, volume, ch, pid_now.get("directives"), radar_now.get("alerts"))
    is_climax = (lane_info["lane"] == "S")
    cur_writer_model = climax_model if is_climax else writer_model
    cur_batch_limit = min(batch, int(lane_info["batch_size"]))

    # 1. 0-token 增量生成章包（自动带上一章最新末 4 段衔接窗 + v2 世界内核因果光锥）
    tracker.set_phase(1, f"1. 章包生成（ch{ch:03d} Lane {lane_info['lane']}）", role="Python 打包引擎", model="0-token", volume=volume, chapter=ch, chapter_title=ch_meta["name"])
    tracker.update_chapter(volume, ch, status="packing", title=ch_meta["name"])
    rc, out_p = run_py(engine / "ctx.py", ["--project", str(project_root), "chapter", "--volume", str(volume), "--chapter", str(ch)], project_root)
    tracker.record_zero_op(1)
    if rc != 0:
        log(f"ch{ch:03d} 章包生成失败：{out_p}")
        tracker.update_chapter(volume, ch, status="warning", gate="章包失败")
        tracker.log_event(f"ch{ch:03d} 章包失败", level="warn", phase="按需章包")
        rows.append(dict(ch=ch, chars=0, gate="章包失败", verdict="跳过", findings=0, path=""))
        continue

    if writer is None or written_in_batch >= cur_batch_limit or is_climax:
        if writer is not None:
            del writer
        batch_idx += 1
        written_in_batch = 0
        writer = agent(WRITER_SYS, role=f"Writer v{volume}-L{lane_info['lane']}-b{batch_idx}", model=cur_writer_model)
        log(f"启用新写手上下文（Lane {lane_info['lane']}，批 {batch_idx}，上限 {cur_batch_limit} 章）")

    target_path = cfg.prose_file_path(volume, ch, ch_meta["name"])
    pack_path = cfg.volume_work_dir(volume) / "ctx" / f"ch{ch:03d}.md"
    pack_chars = len(pack_path.read_text(encoding="utf-8")) if pack_path.exists() else 0
    tracker.update_chapter(volume, ch, status="drafting", pack_chars=pack_chars, cache_hit=("命中增量缓存" in out_p))
    tracker.set_phase(2, f"2. 写手写稿（ch{ch:03d} Lane {lane_info['lane']}）", role=f"Writer v{volume}-L{lane_info['lane']}-b{batch_idx}", model=cur_writer_model, volume=volume, chapter=ch, chapter_title=ch_meta["name"])

    pid_hint = (" 本章节奏 PID 调控指令：" + "；".join(f"[{d['code']}]{d['action']}" for d in pid_now["directives"][:2]) + "。") if pid_now.get("directives") else ""
    draft = await writer(
        f"请阅读章包 `{pack_path.as_posix()}`，将第 {ch} 章正文写入 `{target_path.as_posix()}`"
        f"（标题行：`# 第 {ch} 章 {ch_meta['name']}`）。{pid_hint}写完直接 finish 返回 {{path, chars, gap_note, end_state}}，不跑终端。",
        schema=DRAFT_SCHEMA,
    )
    stripped_es = prose_guards.strip_end_state_from_file(target_path)
    ch_end_state = (draft.get("end_state") or "").strip() or stripped_es
    if ch_end_state:
        prose_guards.save_end_state(cfg, volume, ch, ch_end_state)
    prose_guards.save_chapter_status(cfg, volume, ch, "drafted", False, draft.get("chars", 0), target_path)
    written_in_batch += 1
    d_in = wt.estimate_tokens(pack_chars) + 650 + (written_in_batch - 1) * 1400
    d_out = wt.estimate_tokens(draft.get("chars", 3000)) + 260
    tracker.record_llm_call(cur_writer_model, d_in, d_out, volume=volume, chapter=ch)

    # 2. 0-token 机械门 + 局部修正（至多 2 轮）
    tracker.set_phase(3, f"3. 机械门校验（ch{ch:03d}）", role="Python 机械门", model="0-token", volume=volume, chapter=ch)
    tracker.update_chapter(volume, ch, status="gate", chars=draft.get("chars", 0))
    def gate():
        tracker.record_zero_op(1)
        rc_g, raw_g = run_py(
            engine / "ctx.py",
            ["--project", str(project_root), "check", "--volume", str(volume), "--chapter", str(ch),
             "--file", str(target_path), "--ext", "--strict", "--json"],
            project_root,
        )
        try:
            d_ = json.loads(raw_g)
        except Exception:
            d_ = {"ok": rc_g == 0, "prose_summary": raw_g, "supp_issues": [], "ext_summary": ""}
        return rc_g == 0 and bool(d_.get("ok")), d_

    gate_ok, gate_data = gate()
    for r_i in range(1, 3):
        if gate_ok:
            break
        err_s = "\n".join(
            [gate_data.get("prose_summary", "")]
            + ["补充：" + x for x in gate_data.get("supp_issues", [])]
            + [gate_data.get("ext_summary", "")[-800:]]
        ).strip()
        numbered_ctx = prose_guards.build_numbered_repair_context(
            target_path, err_s, gate_data.get("issue_lines")
        )
        ctx_blk = f"\n\n【带行号局部原文切片】\n{numbered_ctx}\n" if numbered_ctx else ""
        tracker.update_chapter(volume, ch, status="revising")
        repair_prompt = (
            f"{REPAIR_SYS}\n\n"
            f"第 {ch} 章机械自检未过（第 {r_i} 轮）：\n{err_s[:1400]}{ctx_blk}\n"
            f"仅用 edit_file 局部修改 `{target_path.as_posix()}` 清零问题后 finish 返回 {{path, chars, gap_note, end_state}}。"
        )
        draft = await agent(
            repair_prompt,
            schema=DRAFT_SCHEMA,
            role=f"GateRepair v{volume}-ch{ch}-r{r_i}",
            model=cur_writer_model,
        )
        stripped_fix_es = prose_guards.strip_end_state_from_file(target_path) if target_path.exists() else ""
        fix_es = (draft.get("end_state") or "").strip() or stripped_fix_es
        if fix_es:
            ch_end_state = fix_es
            prose_guards.save_end_state(cfg, volume, ch, fix_es)
        tracker.record_llm_call(cur_writer_model, wt.estimate_tokens(repair_prompt) + 320, 420, volume=volume, chapter=ch)
        gate_ok, gate_data = gate()

    # 3. 独立单章精简审稿
    verdict, findings = "未审", []
    if do_review:
        tracker.set_phase(4, f"4. 精简审稿（ch{ch:03d}）", role=f"Reviewer v{volume}-ch{ch}", model=reviewer_model, volume=volume, chapter=ch)
        tracker.update_chapter(volume, ch, status="reviewing")
        tracker.record_zero_op(1)
        run_py(engine / "ctx.py", ["--project", str(project_root), "prose-review", "--volume", str(volume), "--chapter", str(ch), "--file", str(target_path)], project_root)
        rpack = cfg.volume_work_dir(volume) / "ctx" / f"review-prose-ch{ch:03d}.md"
        rpack_chars = len(rpack.read_text(encoding="utf-8")) if rpack.exists() else 0
        pchars_now = len(target_path.read_text(encoding="utf-8")) if target_path.exists() else draft.get("chars", 3000)
        tracker.update_chapter(volume, ch, review_pack_chars=rpack_chars)
        rv = await agent(
            REVIEWER_SYS + "\n\n"
            f"阅读精简审稿包 `{rpack.as_posix()}` 与正文 `{target_path.as_posix()}`，返回 {{verdict, findings}}。",
            schema=REVIEW_SCHEMA,
            role=f"Reviewer v{volume}-ch{ch}",
            model=reviewer_model,
        )
        verdict, findings = rv["verdict"], rv.get("findings") or []
        tracker.record_llm_call(reviewer_model, wt.estimate_tokens(rpack_chars + pchars_now) + 450, wt.estimate_tokens(json.dumps(rv, ensure_ascii=False)) + 160, volume=volume, chapter=ch)
        if findings:
            tracker.update_chapter(volume, ch, status="revising")
            f_js = json.dumps(findings, ensure_ascii=False)
            rev_ctx = _build_review_repair_context(target_path, findings)
            rev_ctx_blk = f"\n\n【命中段落带行号局部原文切片】\n{rev_ctx}\n" if rev_ctx else ""
            rev_prompt = (
                f"{REPAIR_SYS}\n\n"
                f"第 {ch} 章审稿必改项：\n{f_js}{rev_ctx_blk}\n"
                f"仅用 edit_file 局部修订 `{target_path.as_posix()}`（若切片未覆盖某处，可按需局部 read_file 定位），"
                "改完 finish 返回 {path, chars, gap_note, end_state}（若本次修订改变了本章末硬状态，务必返回最新 1 行 end_state）。"
            )
            draft = await agent(
                rev_prompt,
                schema=DRAFT_SCHEMA,
                role=f"ReviewRepair v{volume}-ch{ch}",
                model=cur_writer_model,
            )
            tracker.record_llm_call(cur_writer_model, wt.estimate_tokens(rev_prompt) + 380, 480, volume=volume, chapter=ch)
            stripped_rev_es = prose_guards.strip_end_state_from_file(target_path) if target_path.exists() else ""
            rev_es = (draft.get("end_state") or "").strip() or stripped_rev_es
            if rev_es:
                ch_end_state = rev_es
                prose_guards.save_end_state(cfg, volume, ch, rev_es)
            gate_ok, gate_data = gate()
            verdict = f"已修订（原必改 {len(findings)}）"

    actual_chars = len("".join(
        l.strip() for l in target_path.read_text(encoding="utf-8").splitlines()
        if l.strip() and not l.startswith("#")
    )) if target_path.exists() else draft["chars"]
    if target_path.exists():
        _sig = nt.measure_chapter_signals(target_path)
        _sig["chapter"] = ch
        v_signals.append(_sig)
    final_stage = ("reviewed" if do_review else "gate_passed") if gate_ok else "warning"
    prose_guards.save_chapter_status(cfg, volume, ch, final_stage, gate_ok, actual_chars, target_path)
    if gate_ok:
        _wc = _commit_world_ledger_chapter(cfg, volume, ch, target_path, ch_meta, ch_end_state, actual_chars)
        if _wc.get("ok"):
            tracker.record_zero_op(1)
    if is_climax and writer is not None:
        del writer
        writer = None
        written_in_batch = 0
    row = dict(ch=ch, chars=actual_chars, gate="清零" if gate_ok else "残留", verdict=verdict[:28], findings=len(findings), path=cfg.rel_posix(target_path))
    rows.append(row)
    tracker.update_chapter(
        volume, ch,
        status="done" if gate_ok else "warning",
        chars=actual_chars,
        gate=row["gate"],
        verdict=row["verdict"],
        findings=len(findings),
        increment_run_completed=True,
        render_html=True,
    )
    ch_tok_used = tracker._ch_tokens.get((volume, ch), 0)
    tracker.log_event(
        f"卷{num_to_cn(volume)} ch{ch:03d} 落稿 {actual_chars} 字｜机械门={row['gate']}｜必改 {len(findings)}",
        level="ok" if gate_ok else "warn", phase="章节完成", tokens_delta=ch_tok_used,
    )
    log(f"ch{ch:03d} 完成：{actual_chars} 字｜机械门={row['gate']}｜审稿={verdict[:36]}（必改 {len(findings)}）")

    # 4. 每 N 章零 Token 连续性批量体检（不再丢弃退出码与输出，解析 check_prose_continuity --json 检出阻断/告警）
    if cont_interval > 0 and len(rows) % cont_interval == 0:
        lo_c = max(from_ch, ch - cont_interval + 1)
        tracker.set_phase(5, f"5. 周期连续性体检（ch{lo_c}—{ch}）", role="Python 连续性引擎", model="0-token")
        tracker.record_zero_op(2)
        rc_br, br_out = run_py(
            engine / "ctx.py",
            ["--project", str(project_root), "batch-review", "--volume", str(volume), "--from", str(lo_c), "--to", str(ch)],
            project_root,
        )
        if rc_br != 0:
            log(f"[告警] 周期连续性复核包生成失败（ch{lo_c}—{ch}, exit={rc_br}）：{br_out[:300]}")
        rc_cont, cont_raw = run_py(
            engine / "check_prose_continuity.py",
            ["--project", str(project_root), "--volume", str(volume), "--from", str(lo_c), "--to", str(ch), "--json"],
            project_root,
        )
        try:
            cont_data = json.loads(cont_raw)
        except Exception:
            cont_data = {"parse_error": cont_raw[:300]}
        g_viols = cont_data.get("guard_violations") or []
        ext_blks = cont_data.get("ext_blocking") or []
        has_cont_issue = (rc_cont != 0) or bool(g_viols) or bool(ext_blks) or ("parse_error" in cont_data)
        if has_cont_issue:
            alert_item = {
                "range": [lo_c, ch],
                "rc": rc_cont,
                "guard_violations": g_viols,
                "ext_blocking": ext_blks,
                "missing_chapters": cont_data.get("missing_chapters") or [],
                "duplicate_chapters": cont_data.get("duplicate_chapters") or {},
            }
            if "parse_error" in cont_data:
                alert_item["parse_error"] = cont_data["parse_error"]
            continuity_alerts.append(alert_item)
            msg_c = f"周期连续性体检告警（ch{lo_c}—{ch}）：guard_violations={len(g_viols)}｜ext_blocking={len(ext_blks)}｜rc={rc_cont}"
            tracker.log_event(msg_c, level="warn", phase="连续性体检")
            log(f"[连续性告警] {msg_c}")
            if strict_continuity:
                halted_by_continuity = True
                log(f"[连续性阻断] strict_continuity=True，已在 ch{ch} 停线，请先修复连续性阻断项")
                break
        else:
            tracker.log_event(f"周期连续性体检通过（ch{lo_c}—{ch}，0 守卫违规 / 0 格式阻塞）", level="ok", phase="连续性体检")
            log(f"周期连续性体检通过（ch{lo_c}—{ch}）：{br_out[:200]}")

if writer is not None:
    del writer

phase("零 Token 台账落盘")
tracker.set_phase(6, "6. 零耗台账落盘", role="Python 台账", model="0-token")
tracker.record_zero_op(1)
ledger_path = cfg.prose_dir(volume) / "写作台账.md"
ledger_path.parent.mkdir(parents=True, exist_ok=True)
if not ledger_path.exists():
    ledger_path.write_text(
        f"# 《{cfg.book.get('title', '未命名')}》第{num_to_cn(volume)}卷写作台账\n\n"
        "| 章 | 字符 | 机械门 | 审稿结论 | 必改数 | 成品路径 |\n"
        "| --- | --- | --- | --- | --- | --- |\n",
        encoding="utf-8", newline="\n",
    )
with open(ledger_path, "a", encoding="utf-8", newline="\n") as f:
    for r in rows:
        f.write(f"| 第{r['ch']}章 | {r['chars']} | {r['gate']} | {r['verdict'].replace('|', '／')} | {r['findings']} | {r['path']} |\n")

failed = [r for r in rows if r["gate"] != "清零"]
has_warn = bool(failed) or bool(continuity_alerts)
tracker.finish_run(
    "completed" if not has_warn else "warning",
    f"第{num_to_cn(volume)}卷完成：新写 {len(rows)} 章，续跑跳过 {len(skipped)} 章，残留 {len(failed)} 章，连续性告警 {len(continuity_alerts)} 次",
)
print(json.dumps({
    "volume": volume,
    "range": [from_ch, to_ch],
    "written": len(rows),
    "skipped_resume": len(skipped),
    "failed_gate": [r["ch"] for r in failed],
    "continuity_alerts": continuity_alerts,
    "halted_by_continuity": halted_by_continuity,
    "ledger": cfg.rel_posix(ledger_path),
    "workshop": tracker.summary_dict(),
}, ensure_ascii=False, indent=1))
