# -*- coding: utf-8 -*-
"""Antigravity run_workflow 端到端全链路总流水线 (book_pipeline)。

完整串联 6 大阶段（任何质检未结束或存在阻塞项时硬拦截发布，严禁提前出正式版）：
  Stage 1 · 大纲开始质检：validate-config + check_arch + check_arch_series + check_outline_qc + check_outline_triage + check_series
  Stage 2 · 细纲拼装与质检：finalize_volume（若存在 parts/act*.md）+ check_fidelity + ctx.py audit
  Stage 3 · 正文撰写闭环：断点续跑 + 按需章包（Lookahead + 上章 END_STATE）+ 微批次写稿 + 硬门控（2000-8000/DUPS/守卫）+ Lxxx 定向修复 + 精简审稿
  Stage 4 · 完本机械质检：全书 check_series + check_book_scale + 逐卷 check_prose_continuity + publish_release --check-only --skip-deep-qc + 单章微创自愈
  Stage 5 · 完本深度质检门（默认开启，发布前必过）：Map/v2事件流建账 + Reduce 六大绝症 + 0-Token grep 前置 + 独立核实员 + 落盘带 SHA-256 指纹的 manuscript-qc-master.json 签章
  Stage 6 · 发布正式版（仅当 Stage 4 机械质检与 Stage 5 深度质检全部完结且零阻塞放行后执行）：编译 release/<书名>_正式版.md/.txt/.epub + release-manifest.json

输入 Args:
  project (str, 可选): 项目根目录，默认 WORKSPACES[0]
  volumes (str, 默认配置全卷如 "1-3"): 处理卷范围
  from_ch (int, 默认 1): 每卷起始章
  to_ch (int, 可选): 每卷结束章（默认至该卷末章）
  batch (int, 默认取 config=3): 写手上下文轮换步长
  review (bool, 默认 True): 是否每章独立精简审稿
  outline_qc (bool, 默认 True): 是否执行 Stage 1 大纲质检
  detail_qc (bool, 默认 True): 是否执行 Stage 2 细纲拼装与体例质检
  write_prose (bool, 默认 True): 是否执行 Stage 3 正文撰写
  final_qc (bool, 默认 True): 是否执行 Stage 4 完本机械整体质检
  deep_qc (bool, 默认 True): 是否在发布前执行 Stage 5 完本深度质检签章门
  skip_deep_qc (bool, 默认 False): 显式跳过 Stage 5 深度质检签章（仅做机械放行）
  publish (bool, 默认 True): 是否执行 Stage 6 发布正式版（质检未结束/有阻塞时自动硬阻断）
  strict_gates (bool, 默认 False): Stage 1/2 发现阻塞时是否立刻停线（Stage 4/5 默认对发布严格硬阻断）
  force_publish (bool, 默认 False): 忽略 Stage 4/5 阻塞项强制发布正式版
  release_version (str, 默认 "v1.0.0"): 正式版版本号
"""
import hashlib
import json
import os
import re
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
from config_loader import expand_volume_spec, load_config, num_to_cn  # noqa: E402
from ctx_lib import Outline  # noqa: E402
import ctx_prose_review  # noqa: E402
import ctx_style  # noqa: E402
import manuscript_qc as mqc  # noqa: E402
import narrative_compiler as nc  # noqa: E402
import narrative_telemetry as nt  # noqa: E402
import prose_guards  # noqa: E402
import publish_release as pr  # noqa: E402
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
vol_spec = str(args.get("volumes") or f"1-{cfg.volume_count()}")
vol_list = expand_volume_spec(vol_spec, max_vol=999)
batch = max(1, int(args.get("batch", cfg.budget.get("batch_rotate_chapters", 3))))
do_review = args.get("review", True) is not False
do_snapshot = args.get("snapshot", True) is not False
do_outline_qc = args.get("outline_qc", True) is not False
do_detail_qc = args.get("detail_qc", True) is not False
do_write_prose = args.get("write_prose", True) is not False
do_final_qc = args.get("final_qc", True) is not False
skip_deep_qc = bool(args.get("skip_deep_qc", False))
do_deep_qc = (args.get("deep_qc", True) is not False) and (not skip_deep_qc)
force_map = bool(args.get("force_map", False))
do_publish = args.get("publish", True) is not False
strict_gates = bool(args.get("strict_gates", False))
auto_fix_outline = args.get("auto_fix_outline", True) is not False
auto_repair_final = args.get("auto_repair_final", True) is not False
force_publish = bool(args.get("force_publish", False))
release_version = str(args.get("release_version") or "v1.0.0")
cont_interval = int(args.get("continuity_interval", cfg.budget.get("continuity_audit_interval", 10)))
writer_model = args.get("writer_model") or cfg.budget.get("writer_model", "inherit")
climax_model = args.get("climax_model") or cfg.budget.get("climax_model", "pro")
reviewer_model = args.get("reviewer_model") or cfg.budget.get("reviewer_model", "inherit")
act_review_model = args.get("act_review_model") or cfg.budget.get("act_review_model", "flash")
verify_model = args.get("verify_model") or cfg.budget.get("verify_model", "flash")
reports_dir = cfg.path("reports_dir")
reports_dir.mkdir(parents=True, exist_ok=True)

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
_gate = ctx_style.prose_gate_clauses(cfg)  # 硬门数字取自配置，与单章质检的判废口径同源（此前在这里写死）
WRITER_SYS = (
    "你是长篇小说正文写手。只读单章按需写作包（已含上一章末段衔接窗与下章预告）；逐句落实剧情与顺序；"
    f"绝不抢写下章预告内容；{_gate['ending'] or '末段'}逐字落位章末钩子且禁泄气收尾；贴合 §6 文风 DNA 与正反例标杆；首段禁裸日期与纯景物慢热；"
    f"弯引号{ctx_style.clause('', _gate['dialog_rule'])}{ctx_style.clause('、', _gate['para'], '防文字墙')}、忌高频 AI 套话；"
    "写完直接 finish 并在 JSON 的 end_state 字段返回 1 行本章末状态（不写入正文文件）；修订仅用 edit_file。"
)
REVIEWER_SYS = (
    "你是独立审稿员（不改文件）。只读精简审稿包与初稿，核查六字段、限知视角、声纹区分、本作文风 DNA 贴合度与钩子；只列必改项（≤5 条）。"
)
REPAIR_SYS = (
    "你是小说局部微创修稿员（短命独立窗口）。硬性纪律：\n"
    "1. 仅根据提供的报错/审稿意见与带行号局部原文切片，用 edit_file 做最小局部修改（严禁整章重写，不读无关文件）。\n"
    "2. 保持原有人物声纹、剧情主干、首行标题与中文全角弯引号；禁止引入高频 AI 套话。\n"
    "3. 改完立即 finish 返回 {path, chars, gap_note, end_state}，严禁把终态写进正文文件。"
)

total_planned_run = 0
for _v in vol_list:
    _o = Outline(_v, cfg)
    if _o.ok and _o.chapters:
        _lo = int(args.get("from_ch", min(_o.chapters)))
        _hi = int(args.get("to_ch", max(_o.chapters)))
        total_planned_run += sum(1 for _c in range(_lo, _hi + 1) if _c in _o.chapters)

tracker = wt.WorkshopTracker(cfg, "book_pipeline")
dash_path = tracker.start_run(
    volume=vol_list[0] if vol_list else 1,
    chapter=int(args.get("from_ch", 1)),
    chapter_title=f"全链路出版流水线（卷 {vol_spec}）",
    ch_range=[int(args.get("from_ch", 1)), int(args.get("to_ch", 0) or total_planned_run)],
    run_total=max(1, total_planned_run),
    phases=[
        ("大纲质检", "0-token"),
        ("细纲拼装质检", "0-token"),
        ("正文撰写", writer_model if do_write_prose else "0-token"),
        ("完本机械质检", "0-token"),
        ("完本深度质检门", reviewer_model if do_deep_qc else "0-token"),
        ("发布正式版", "0-token"),
    ],
    active_role="全链路出版编排器",
    active_model="0-token",
)
log(f"工坊看板已就绪：{cfg.rel_posix(dash_path)}")

pipeline_stages = {}

# ==============================================================================
# Stage 1: 大纲开始质检 (0-Token)
# ==============================================================================
if do_outline_qc:
    phase("1. 大纲开始质检（配置校验 + 卷架构 + 结构层 + 分诊 + 全书连贯性，0 Token）")
    tracker.set_phase(1, "1. 大纲开始质检", role="Python 大纲质检", model="0-token")
    s1_sections = []
    s1_errors = []

    rc_cfg, out_cfg = run_py(engine / "ctx.py", ["--project", str(project_root), "validate-config"], project_root)
    tracker.record_zero_op(1)
    s1_sections.append(("validate-config", rc_cfg, out_cfg))
    if rc_cfg != 0:
        s1_errors.append(f"配置校验未通过：{out_cfg[:200]}")

    for v in vol_list:
        arch_p = cfg.volume_arch_path(v)
        if arch_p.exists():
            rc_a, out_a = run_py(engine / "check_arch.py", ["--project", str(project_root), "--volume", str(v), str(arch_p)], project_root)
            rc_as, out_as = run_py(engine / "check_arch_series.py", ["--project", str(project_root), "--volume", str(v)], project_root)
            tracker.record_zero_op(2)
            s1_sections.append((f"check_arch v{v}", rc_a, out_a))
            s1_sections.append((f"check_arch_series v{v}", rc_as, out_as))
            if rc_a != 0:
                s1_errors.append(f"卷{v} 架构体例未过")
            if rc_as != 0:
                s1_errors.append(f"卷{v} 架构全书对表（check_arch_series）未过")

    rc_oqc, out_oqc = run_py(engine / "check_outline_qc.py", ["--project", str(project_root), "--volume"] + [str(v) for v in vol_list], project_root)
    rc_tri, out_tri = run_py(engine / "check_outline_triage.py", ["--project", str(project_root), "--volume"] + [str(v) for v in vol_list], project_root)
    rc_ser, out_ser = run_py(engine / "check_series.py", ["--project", str(project_root)], project_root)
    tracker.record_zero_op(3)
    s1_sections += [("check_outline_qc", rc_oqc, out_oqc), ("check_outline_triage", rc_tri, out_tri), ("check_series", rc_ser, out_ser)]
    if rc_oqc != 0:
        s1_errors.append("卷纲结构层质检（check_outline_qc）未过")
    if rc_tri != 0:
        s1_errors.append("结构层分诊（check_outline_triage）未过")
    if rc_ser != 0:
        s1_errors.append("全书连贯性核对（check_series）未过")

    s1_rep = reports_dir / "stage1-outline-qc.md"
    s1_rep.write_text(
        "# Stage 1 · 大纲开始质检报告\n\n"
        + "\n\n".join(f"## {name} (exit={rc})\n\n```text\n{txt[:4000]}\n```" for name, rc, txt in s1_sections)
        + "\n",
        encoding="utf-8", newline="\n",
    )
    pipeline_stages["stage1_outline_qc"] = {"ok": len(s1_errors) == 0, "errors": s1_errors, "report": cfg.rel_posix(s1_rep)}
    tracker.log_event(f"Stage 1 大纲质检完成（阻塞 {len(s1_errors)} 项）", level="ok" if not s1_errors else "warn", phase="大纲质检")
    log(f"Stage 1 大纲质检落盘：{cfg.rel_posix(s1_rep)}（阻塞 {len(s1_errors)} 项）")
    if strict_gates and s1_errors:
        tracker.finish_run("warning", "Stage 1 大纲质检未通过，已按 strict_gates 停线")
        print(json.dumps({"stopped_at": "stage1_outline_qc", "stages": pipeline_stages}, ensure_ascii=False, indent=1))
        raise SystemExit(2)

# ==============================================================================
# Stage 2: 细纲拼装与体例质检 (0-Token)
# ==============================================================================
if do_detail_qc:
    phase("2. 细纲拼装与体例质检（finalize_volume + check_fidelity + ctx audit，0 Token）")
    tracker.set_phase(2, "2. 细纲拼装与质检", role="Python 细纲门控", model="0-token")
    s2_sections = []
    s2_errors = []
    for v in vol_list:
        parts_dir = cfg.volume_work_dir(v) / "parts"
        if parts_dir.exists() and list(parts_dir.glob("act*.md")):
            rc_fin, out_fin = run_py(engine / "finalize_volume.py", ["--project", str(project_root), "--volume", str(v)], project_root)
            tracker.record_zero_op(1)
            s2_sections.append((f"finalize_volume v{v}", rc_fin, out_fin))
            if rc_fin != 0:
                s2_errors.append(f"卷{v} 细纲拼卷/体例门未过")
        ol_p = cfg.volume_outline_path(v)
        if ol_p.exists():
            rc_fid, out_fid = run_py(engine / "check_fidelity.py", ["--project", str(project_root), "--volume", str(v)], project_root)
            tracker.record_zero_op(1)
            if rc_fid != 0 and auto_fix_outline and parts_dir.exists() and list(parts_dir.glob("act*.md")):
                # 0-Token 自动机械自愈（日期年份 + 钩子对齐）
                for mode in ("date", "hook"):
                    order_p = cfg.volume_work_dir(v) / f"_auto_{mode}_fixes.py"
                    rc_gf, _ = run_py(engine / "gen_fixes.py", [mode, "--project", str(project_root), "--volume", str(v), "--out", str(order_p)], project_root)
                    if rc_gf == 0 and order_p.exists():
                        rc_af, out_af = run_py(engine / "apply_fixes.py", [str(order_p), "--project", str(project_root), "--apply", "--backup", f"auto-s2-{mode}"], project_root)
                        tracker.record_zero_op(2)
                        s2_sections.append((f"auto-fix {mode} v{v}", rc_af, out_af))
                run_py(engine / "finalize_volume.py", ["--project", str(project_root), "--volume", str(v)], project_root)
                rc_fid, out_fid = run_py(engine / "check_fidelity.py", ["--project", str(project_root), "--volume", str(v)], project_root)
                tracker.record_zero_op(2)
            rc_aud, out_aud = run_py(engine / "ctx.py", ["--project", str(project_root), "audit", "--volume", str(v)], project_root)
            tracker.record_zero_op(1)
            s2_sections.append((f"check_fidelity v{v}", rc_fid, out_fid))
            s2_sections.append((f"ctx audit v{v}", rc_aud, out_aud))
            if rc_fid != 0:
                s2_errors.append(f"卷{v} 细纲体例核对未过")
            if rc_aud != 0:
                s2_errors.append(f"卷{v} 细纲审计（ctx audit）未过")
        else:
            s2_errors.append(f"卷{v} 缺失细纲文件：{cfg.rel_posix(ol_p)}")

    s2_rep = reports_dir / "stage2-detail-qc.md"
    s2_rep.write_text(
        "# Stage 2 · 细纲拼装与体例质检报告\n\n"
        + "\n\n".join(f"## {name} (exit={rc})\n\n```text\n{txt[:4000]}\n```" for name, rc, txt in s2_sections)
        + "\n",
        encoding="utf-8", newline="\n",
    )
    pipeline_stages["stage2_detail_qc"] = {"ok": len(s2_errors) == 0, "errors": s2_errors, "report": cfg.rel_posix(s2_rep)}
    tracker.log_event(f"Stage 2 细纲质检完成（阻塞 {len(s2_errors)} 项）", level="ok" if not s2_errors else "warn", phase="细纲质检")
    log(f"Stage 2 细纲质检落盘：{cfg.rel_posix(s2_rep)}（阻塞 {len(s2_errors)} 项）")
    if strict_gates and s2_errors:
        tracker.finish_run("warning", "Stage 2 细纲质检未通过，已按 strict_gates 停线")
        print(json.dumps({"stopped_at": "stage2_detail_qc", "stages": pipeline_stages}, ensure_ascii=False, indent=1))
        raise SystemExit(2)

# ==============================================================================
# Stage 3: 正文撰写与逐章闭环
# ==============================================================================
summary_volumes = []
if do_write_prose:
    for v in vol_list:
        vcn = num_to_cn(v)
        o = Outline(v, cfg)
        if not o.ok or not o.chapters:
            log(f"卷{vcn}细纲不存在，跳过正文撰写")
            continue
        lo = int(args.get("from_ch", min(o.chapters)))
        hi = int(args.get("to_ch", max(o.chapters)))
        phase(f"3. 卷{vcn} 正文撰写（ch{lo}—{hi}，断点续跑）")
        writer = None
        in_batch = 0
        b_idx = 0
        v_rows = []
        v_skipped = 0
        v_signals = []

        for ch in range(lo, hi + 1):
            if ch not in o.chapters:
                continue
            existing = ctx_prose_review.find_prose_file(cfg, v, ch)
            if prose_guards.is_chapter_completed(cfg, v, ch, existing, require_review=do_review):
                v_skipped += 1
                if existing and existing.exists():
                    _sig = nt.measure_chapter_signals(existing)
                    _sig["chapter"] = ch
                    v_signals.append(_sig)
                tracker.state["active_run"]["run_completed"] = int(tracker.state["active_run"].get("run_completed", 0)) + 1
                tracker.record_zero_op(1)
                tracker.flush(render_html=False)
                continue
            ch_meta = o.chapters[ch]
            cur_tick = wk.chapter_to_tick(cfg, v, ch)
            if wk.has_world_ledger(cfg):
                wk.run_offscreen_world_tick(cfg, cur_tick, volume=v, chapter=ch, dry_run=False)
            pid_now = nt.compute_pacing_pid(v_signals, total_chapters=cfg.volume_total_chapters(v)) if v_signals else {"directives": []}
            radar_now = nt.scan_foreshadowing_radar(cfg, cur_tick) if wk.has_world_ledger(cfg) else {"alerts": []}
            lane_info = nt.route_chapter_lane(cfg, v, ch, pid_now.get("directives"), radar_now.get("alerts"))
            is_climax = (lane_info["lane"] == "S")
            cur_writer_model = climax_model if is_climax else writer_model
            cur_batch_limit = min(batch, int(lane_info["batch_size"]))
            tracker.set_phase(3, f"卷{vcn} ch{ch:03d} [Lane {lane_info['lane']}]", role="Python 打包引擎", model="0-token", volume=v, chapter=ch, chapter_title=ch_meta["name"])
            tracker.update_chapter(v, ch, status="packing", title=ch_meta["name"])
            rc, out_p = run_py(engine / "ctx.py", ["--project", str(project_root), "chapter", "--volume", str(v), "--chapter", str(ch)], project_root)
            tracker.record_zero_op(1)
            if rc != 0:
                log(f"卷{vcn} ch{ch} 章包失败：{out_p}")
                tracker.update_chapter(v, ch, status="warning", gate="章包失败")
                # 计入失败账：否则 failed 列表看不到该章，发布预门会误判全绿
                v_rows.append(dict(ch=ch, chars=0, gate="章包失败", verdict="跳过", findings=0, path=""))
                continue
            if writer is None or in_batch >= cur_batch_limit or is_climax:
                if writer is not None:
                    del writer
                b_idx += 1
                in_batch = 0
                writer = agent(WRITER_SYS, role=f"Writer v{v}-L{lane_info['lane']}-b{b_idx}", model=cur_writer_model)

            target_path = cfg.prose_file_path(v, ch, ch_meta["name"])
            pack_path = cfg.volume_work_dir(v) / "ctx" / f"ch{ch:03d}.md"
            pack_chars = len(pack_path.read_text(encoding="utf-8")) if pack_path.exists() else 0
            tracker.update_chapter(v, ch, status="drafting", pack_chars=pack_chars, cache_hit=("命中增量缓存" in out_p))
            tracker.set_phase(3, f"卷{vcn} ch{ch:03d} [Lane {lane_info['lane']}]", role=f"Writer v{v}-L{lane_info['lane']}-b{b_idx}", model=cur_writer_model, volume=v, chapter=ch, chapter_title=ch_meta["name"])
            pid_hint = ""
            if pid_now.get("directives"):
                pid_hint = " 本章节奏 PID 调控指令：" + "；".join(f"[{d['code']}]{d['action']}" for d in pid_now["directives"][:2]) + "。"
            draft = await writer(
                f"阅读 `{pack_path.as_posix()}`，将第 {ch} 章正文写入 `{target_path.as_posix()}`（首行 `# 第 {ch} 章 {ch_meta['name']}`）。{pid_hint}直接 finish。",
                schema=DRAFT_SCHEMA,
            )
            in_batch += 1
            tracker.record_llm_call(cur_writer_model, wt.estimate_tokens(pack_chars) + 650 + (in_batch - 1) * 1400, wt.estimate_tokens(draft.get("chars", 3000)) + 260, volume=v, chapter=ch)

            extracted_es = prose_guards.strip_end_state_from_file(target_path) if target_path.exists() else ""
            es_text = (draft.get("end_state") or "").strip() or extracted_es
            if es_text:
                prose_guards.save_end_state(cfg, v, ch, es_text)
            prose_guards.save_chapter_status(cfg, v, ch, "drafted", False, draft.get("chars", 0), target_path)

            tracker.set_phase(4, f"卷{vcn} ch{ch:03d} 门控/审稿", role="Python 机械门", model="0-token", volume=v, chapter=ch)
            tracker.update_chapter(v, ch, status="gate", chars=draft.get("chars", 0))

            def run_gate():
                tracker.record_zero_op(1)
                rc_g, raw_g = run_py(
                    engine / "ctx.py",
                    ["--project", str(project_root), "check", "--volume", str(v), "--chapter", str(ch),
                     "--file", str(target_path), "--ext", "--strict", "--json"],
                    project_root,
                )
                try:
                    d_ = json.loads(raw_g)
                except Exception:
                    d_ = {"ok": rc_g == 0, "prose_summary": raw_g, "supp_issues": [], "issue_lines": [], "ext_summary": ""}
                return rc_g == 0 and bool(d_.get("ok")), d_

            gate_ok, gd = run_gate()
            for r_i in range(1, 3):
                if gate_ok:
                    break
                err_s = "\n".join([gd.get("prose_summary", "")] + gd.get("supp_issues", []) + [gd.get("ext_summary", "")[-700:]])
                numbered_ctx = prose_guards.build_numbered_repair_context(
                    target_path, err_s, issue_lines=gd.get("issue_lines") or [], context_radius=3, max_lines=48
                ) if target_path.exists() else ""
                ctx_hint = f"\n\n涉错行带行号上下文：\n{numbered_ctx}" if numbered_ctx else ""
                tracker.update_chapter(v, ch, status="revising")
                repair_prompt = (
                    f"{REPAIR_SYS}\n\n"
                    f"卷{vcn}第{ch}章机械自检未过（第{r_i}轮）：\n{err_s[:1300]}{ctx_hint}\n"
                    f"仅用 edit_file 局部修改 `{target_path.as_posix()}` 清零后 finish 返回 {{path, chars, gap_note, end_state}}。"
                )
                draft = await agent(
                    repair_prompt,
                    schema=DRAFT_SCHEMA,
                    role=f"GateRepair v{v}-ch{ch}-r{r_i}",
                    model=cur_writer_model,
                )
                tracker.record_llm_call(cur_writer_model, wt.estimate_tokens(repair_prompt) + 320, 420, volume=v, chapter=ch)
                stripped_fix_es = prose_guards.strip_end_state_from_file(target_path) if target_path.exists() else ""
                fix_es = (draft.get("end_state") or "").strip() or stripped_fix_es
                if fix_es:
                    es_text = fix_es
                    prose_guards.save_end_state(cfg, v, ch, fix_es)
                gate_ok, gd = run_gate()

            verdict, findings = "未审", []
            if do_review:
                tracker.set_phase(4, f"卷{vcn} ch{ch:03d} 审稿", role=f"Reviewer v{v}-ch{ch}", model=reviewer_model, volume=v, chapter=ch)
                tracker.update_chapter(v, ch, status="reviewing")
                tracker.record_zero_op(1)
                run_py(engine / "ctx.py", ["--project", str(project_root), "prose-review", "--volume", str(v), "--chapter", str(ch), "--file", str(target_path)], project_root)
                rpack = cfg.volume_work_dir(v) / "ctx" / f"review-prose-ch{ch:03d}.md"
                rpack_chars = len(rpack.read_text(encoding="utf-8")) if rpack.exists() else 0
                pchars_now = len(target_path.read_text(encoding="utf-8")) if target_path.exists() else draft.get("chars", 3000)
                tracker.update_chapter(v, ch, review_pack_chars=rpack_chars)
                rv = await agent(
                    REVIEWER_SYS + "\n\n"
                    f"阅读 `{rpack.as_posix()}` 与 `{target_path.as_posix()}`，返回 {{verdict, findings}}。",
                    schema=REVIEW_SCHEMA,
                    role=f"Reviewer v{v}-ch{ch}",
                    model=reviewer_model,
                )
                verdict, findings = rv["verdict"], rv.get("findings") or []
                tracker.record_llm_call(reviewer_model, wt.estimate_tokens(rpack_chars + pchars_now) + 450, wt.estimate_tokens(json.dumps(rv, ensure_ascii=False)) + 160, volume=v, chapter=ch)
                if findings:
                    tracker.update_chapter(v, ch, status="revising")
                    f_js = json.dumps(findings, ensure_ascii=False)
                    rev_ctx = _build_review_repair_context(target_path, findings)
                    rev_ctx_blk = f"\n\n【命中段落带行号局部原文切片】\n{rev_ctx}\n" if rev_ctx else ""
                    rev_prompt = (
                        f"{REPAIR_SYS}\n\n"
                        f"卷{vcn}第{ch}章审稿必改项：{f_js}{rev_ctx_blk}\n"
                        f"仅用 edit_file 局部修订 `{target_path.as_posix()}`（若切片未覆盖某处，可按需局部 read_file 定位），"
                        "改完 finish 返回 {path, chars, gap_note, end_state}（若本次修订改变了本章末硬状态，务必返回最新 1 行 end_state）。"
                    )
                    draft = await agent(
                        rev_prompt,
                        schema=DRAFT_SCHEMA,
                        role=f"ReviewRepair v{v}-ch{ch}",
                        model=cur_writer_model,
                    )
                    tracker.record_llm_call(cur_writer_model, wt.estimate_tokens(rev_prompt) + 380, 480, volume=v, chapter=ch)
                    stripped_rev_es = prose_guards.strip_end_state_from_file(target_path) if target_path.exists() else ""
                    rev_es = (draft.get("end_state") or "").strip() or stripped_rev_es
                    if rev_es:
                        es_text = rev_es
                        prose_guards.save_end_state(cfg, v, ch, rev_es)
                    gate_ok, gd = run_gate()

            chars = len("".join(l.strip() for l in target_path.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#"))) if target_path.exists() else draft["chars"]
            if target_path.exists():
                _sig = nt.measure_chapter_signals(target_path)
                _sig["chapter"] = ch
                v_signals.append(_sig)
            final_stage = ("reviewed" if do_review else "gate_passed") if gate_ok else "warning"
            prose_guards.save_chapter_status(cfg, v, ch, final_stage, gate_ok, chars, target_path)
            if gate_ok:
                _wc = _commit_world_ledger_chapter(cfg, v, ch, target_path, ch_meta, es_text, chars)
                if _wc.get("ok"):
                    tracker.record_zero_op(1)
            if is_climax and writer is not None:
                del writer
                writer = None
                in_batch = 0
            v_rows.append(dict(ch=ch, chars=chars, gate="清零" if gate_ok else "残留", verdict=verdict[:26], findings=len(findings), path=cfg.rel_posix(target_path)))
            tracker.update_chapter(
                v, ch,
                status="done" if gate_ok else "warning",
                chars=chars,
                gate="清零" if gate_ok else "残留",
                verdict=verdict[:26],
                findings=len(findings),
                increment_run_completed=True,
                render_html=True,
            )
            tracker.log_event(f"卷{vcn} ch{ch:03d}：{chars} 字｜门={'过' if gate_ok else '残'}｜必改={len(findings)}", level="ok" if gate_ok else "warn", phase="章节完成", tokens_delta=tracker._ch_tokens.get((v, ch), 0))
            log(f"卷{vcn} ch{ch:03d}：{chars}字｜门={'过' if gate_ok else '残'}｜必改={len(findings)}")
            if cont_interval > 0 and len(v_rows) % cont_interval == 0:
                lo_c = max(lo, ch - cont_interval + 1)
                tracker.record_zero_op(1)
                run_py(engine / "ctx.py", ["--project", str(project_root), "batch-review", "--volume", str(v), "--from", str(lo_c), "--to", str(ch)], project_root)
                bpack = cfg.volume_work_dir(v) / "ctx" / f"batch-review-ch{lo_c:03d}-{ch:03d}.md"
                if bpack.exists():
                    brv = await agent(
                        f"你是每 {cont_interval} 章跨章连续性独立审稿员（不改文件）。只读 `{bpack.as_posix()}`，列出确凿跨章漂移/衔接断裂/数字矛盾项（≤5 条，无则空数组）。返回 {{verdict, findings}}。",
                        schema=REVIEW_SCHEMA,
                        role=f"BatchReviewer v{v}-{lo_c}-{ch}",
                        model=act_review_model,
                    )
                    bpack_c = len(bpack.read_text(encoding="utf-8"))
                    tracker.record_llm_call(act_review_model, wt.estimate_tokens(bpack_c) + 400, wt.estimate_tokens(json.dumps(brv, ensure_ascii=False)) + 150, volume=v, chapter=ch)
                    brep = reports_dir / f"batch-review-v{v}-ch{lo_c:03d}-{ch:03d}.md"
                    blines = [f"# 卷{vcn} ch{lo_c}–{ch} 批量连续性审读结论", "", f"- 结论：{brv.get('verdict', '')}", ""]
                    for fi in brv.get("findings") or []:
                        blines.append(f"- **{fi['where']}**：{fi['what']} → 建议：{fi['fix']}")
                    brep.write_text("\n".join(blines) + "\n", encoding="utf-8", newline="\n")
                    tracker.log_event(f"卷{vcn} ch{lo_c}-{ch} 批量复核：{len(brv.get('findings') or [])} 项", level="ok" if not brv.get("findings") else "warn", phase="批量连续性")

        if writer is not None:
            del writer

        ledger_path = cfg.prose_dir(v) / "写作台账.md"
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        if not ledger_path.exists():
            ledger_path.write_text(
                f"# 《{cfg.book.get('title', '未命名')}》第{vcn}卷写作台账\n\n| 章 | 字符 | 机械门 | 审稿结论 | 必改数 | 成品路径 |\n| --- | --- | --- | --- | --- | --- |\n",
                encoding="utf-8", newline="\n",
            )
        with open(ledger_path, "a", encoding="utf-8", newline="\n") as f:
            for r in v_rows:
                f.write(f"| 第{r['ch']}章 | {r['chars']} | {r['gate']} | {r['verdict'].replace('|', '／')} | {r['findings']} | {r['path']} |\n")
        summary_volumes.append(dict(volume=v, written=len(v_rows), skipped=v_skipped, failed=[r["ch"] for r in v_rows if r["gate"] != "清零"]))

pipeline_stages["stage3_write_prose"] = {"volumes": summary_volumes}

# ==============================================================================
# Stage 4: 完本机械整体质检 (0-Token + 单章微创自愈)
# ==============================================================================
stage3_has_failed = any(s.get("failed") for s in summary_volumes)
final_qc_res = {"qc_passed": not stage3_has_failed, "blocker_count": 0 if not stage3_has_failed else 1, "blockers": []}
snap_out = ""
if do_final_qc:
    phase("4. 完本后全书机械质检（连贯性 + 规模病 + 全卷连续性与守卫 + 单章微创自愈，0 Token）")
    tracker.set_phase(4, "4. 完本机械质检", role="Python 终检引擎", model="0-token")
    rc_ser_end, ser_end = run_py(engine / "check_series.py", ["--project", str(project_root)], project_root)
    rc_scale_end, scale_end = run_py(engine / "check_book_scale.py", ["--project", str(project_root), "--volumes", vol_spec], project_root)
    tracker.record_zero_op(2)
    cont_reports = []
    for v in vol_list:
        o = Outline(v, cfg)
        # 起止章号语义与 Stage3 一致取绝对章号：跨卷连续编号时 volume_chapter_range 返回的 (lo, hi) 即本卷绝对区间
        lo_v = min(o.chapters) if (o.ok and o.chapters) else cfg.volume_chapter_range(v)[0]
        hi_v = max(o.chapters) if (o.ok and o.chapters) else cfg.volume_chapter_range(v)[1]
        _, c_out = run_py(
            engine / "check_prose_continuity.py",
            ["--project", str(project_root), "--volume", str(v), "--from", str(lo_v), "--to", str(hi_v), "--json"],
            project_root,
        )
        tracker.record_zero_op(1)
        try:
            cont_reports.append(json.loads(c_out))
        except Exception:
            cont_reports.append({"volume": v, "raw": c_out[:400]})
    (reports_dir / "stage4-continuity-all.json").write_text(json.dumps(cont_reports, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

    rc_fqc, raw_fqc = run_py(
        engine / "publish_release.py",
        ["--project", str(project_root), "--volumes", vol_spec, "--check-only", "--skip-deep-qc", "--json"],
        project_root,
    )
    tracker.record_zero_op(1)
    try:
        final_qc_res = json.loads(raw_fqc)
    except Exception:
        final_qc_res = {"qc_passed": rc_fqc == 0, "blocker_count": 0 if rc_fqc == 0 else 1, "raw": raw_fqc[:400]}

    # Stage 4 自愈闭环：若存在可微创修复的单章机械阻塞项，自动派写手做 edit_file 定向修复（最多 2 轮）
    if auto_repair_final and not final_qc_res.get("qc_passed"):
        import re as _re

        def gate_ch(vv_k, cc_k, pf_k):
            # 与 Stage 3 逐章门禁同参（ctx check --ext --strict --json），顺带统计正文字数供状态机落账
            tracker.record_zero_op(1)
            rc_g, raw_g = run_py(
                engine / "ctx.py",
                ["--project", str(project_root), "check", "--volume", str(vv_k), "--chapter", str(cc_k),
                 "--file", str(pf_k), "--ext", "--strict", "--json"],
                project_root,
            )
            try:
                d_ = json.loads(raw_g)
            except Exception:
                d_ = {"ok": rc_g == 0, "prose_summary": raw_g, "supp_issues": [], "issue_lines": [], "ext_summary": ""}
            chars_g = len("".join(l.strip() for l in pf_k.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#"))) if pf_k.exists() else 0
            return rc_g == 0 and bool(d_.get("ok")), chars_g

        for rep_round in range(1, 3):
            by_ch = {}
            for blk in final_qc_res.get("blockers") or []:
                m = _re.match(r"^\[卷([〇零一二三四五六七八九十百千\d]+)\s+ch(\d+)", str(blk))
                if not m:
                    continue
                if "MISSING" in blk:
                    log(f"自愈无法处理（缺失正文文件，须先补稿，edit_file 无法修复）：{blk}")
                    continue
                if "DUPS" in blk:
                    log(f"自愈无法处理（重复章号文件，须人工清理重名）：{blk}")
                    continue
                by_ch.setdefault((m.group(1), int(m.group(2))), []).append(blk)
            if not by_ch:
                break
            repaired_any = False
            for (vcn_k, ch_k), errs_k in list(by_ch.items())[:10]:
                v_num = next((vv for vv in vol_list if num_to_cn(vv) == vcn_k or str(vv) == vcn_k), None)
                if v_num is None:
                    log(f"自愈跳过：卷「{vcn_k}」ch{ch_k} 无法映射到本次处理卷范围（{vol_spec}），请核对卷号")
                    continue
                pf_k = ctx_prose_review.find_prose_file(cfg, v_num, ch_k)
                if not pf_k or not pf_k.exists():
                    log(f"自愈跳过：卷{v_num} ch{ch_k} 找不到正文文件，无法微创修复")
                    continue
                g_ok, g_chars = gate_ch(v_num, ch_k, pf_k)
                if g_ok:
                    # 正文本身已过门（如「质检未完结」类状态机残档）：0 Token 直接翻正状态，不再派写手烧 Token
                    heal_stage = "reviewed" if do_review else "gate_passed"
                    prose_guards.save_chapter_status(cfg, v_num, ch_k, heal_stage, True, g_chars, pf_k)
                    log(f"卷{v_num} ch{ch_k} 门禁复检已清零，状态机更新为 {heal_stage}（免写手修复）")
                    repaired_any = True
                    continue
                err_txt = "\n".join(errs_k)
                num_ctx = prose_guards.build_numbered_repair_context(pf_k, err_txt, context_radius=3, max_lines=48)
                ctx_blk = f"\n\n涉错行带行号上下文：\n{num_ctx}" if num_ctx else ""
                await agent(
                    f"完本终检第 {rep_round} 轮微创自愈：请仅用 edit_file 局部修改 `{pf_k.as_posix()}` 修复以下阻塞项（不得改剧情主干，字数须在 {cfg.style.get('prose_chars_min', 2000)}–{cfg.style.get('prose_chars_max', 8000)} 之间）：\n{err_txt}{ctx_blk}",
                    schema=DRAFT_SCHEMA,
                    role=f"FinalRepair v{v_num}-ch{ch_k}",
                    model=act_review_model,
                )
                prose_guards.strip_end_state_from_file(pf_k)
                tracker.record_llm_call(act_review_model, wt.estimate_tokens(err_txt + ctx_blk) + 1200, 450, volume=v_num, chapter=ch_k)
                # 修复后重跑该章门禁并同步状态机：否则 publish_release 对 drafted/warning 终态永远再次阻塞，自愈形同虚设
                g_ok, g_chars = gate_ch(v_num, ch_k, pf_k)
                heal_stage = ("reviewed" if do_review else "gate_passed") if g_ok else "warning"
                prose_guards.save_chapter_status(cfg, v_num, ch_k, heal_stage, g_ok, g_chars, pf_k)
                if g_ok:
                    log(f"卷{v_num} ch{ch_k} 第 {rep_round} 轮自愈后门禁清零，状态机更新为 {heal_stage}")
                else:
                    log(f"卷{v_num} ch{ch_k} 第 {rep_round} 轮自愈后门禁仍残留，状态机记为 warning（该章需人工介入，不再盲目重修）")
                repaired_any = True
            if not repaired_any:
                break
            rc_fqc, raw_fqc = run_py(
                engine / "publish_release.py",
                ["--project", str(project_root), "--volumes", vol_spec, "--check-only", "--skip-deep-qc", "--json"],
                project_root,
            )
            tracker.record_zero_op(1)
            try:
                final_qc_res = json.loads(raw_fqc)
            except Exception:
                final_qc_res = {"qc_passed": rc_fqc == 0, "blocker_count": 0 if rc_fqc == 0 else 1}
            if final_qc_res.get("qc_passed"):
                break
    # check_series/check_book_scale 为全书级缺陷，自愈只修单章无法覆盖：退出码非 0 计入 Stage4 阻塞保持硬拦截
    if rc_ser_end != 0:
        final_qc_res["qc_passed"] = False
        final_qc_res["blockers"] = list(final_qc_res.get("blockers") or []) + [f"[check_series] 全书连贯性核对未过（exit={rc_ser_end}），详见 {ser_end[:200]}"]
    if rc_scale_end != 0:
        final_qc_res["qc_passed"] = False
        final_qc_res["blockers"] = list(final_qc_res.get("blockers") or []) + [f"[check_book_scale] 全书规模质检未过（exit={rc_scale_end}），详见 {scale_end[:200]}"]
    if rc_ser_end != 0 or rc_scale_end != 0:
        final_qc_res["blocker_count"] = len(final_qc_res.get("blockers") or [])
    if do_snapshot:
        _, snap_out = run_py(engine / "check_series.py", ["--project", str(project_root), "--snapshot"], project_root)
        tracker.record_zero_op(1)
    pipeline_stages["stage4_final_qc"] = final_qc_res
    tracker.log_event(
        f"Stage 4 完本机械质检：{'PASS' if final_qc_res.get('qc_passed') else 'BLOCKED'}（阻塞 {final_qc_res.get('blocker_count', 0)} 条）",
        level="ok" if final_qc_res.get("qc_passed") else "warn",
        phase="完本机械质检",
    )
    log(f"Stage 4 完本机械质检：{'通过' if final_qc_res.get('qc_passed') else '阻断'}（报告：{final_qc_res.get('qc_report', '')}）")

# ==============================================================================
# Stage 5: 完本深度质检放行门（必须先于 Stage 6 发布完成并签章，严禁质检未完就发布）
# ==============================================================================
deep_qc_signoff = {"ok": skip_deep_qc, "skipped": skip_deep_qc, "status": "skipped" if skip_deep_qc else "not_run", "blockers": []}
if not skip_deep_qc and not do_deep_qc:
    # deep_qc=False 且未显式授权跳过：区别于合法跳过，签章保持不通过并给出可诊断条目，避免 blocker_count=0 的『质检未通过』
    deep_qc_signoff["blockers"].append("深度质检未运行：需设 deep_qc=true 重跑，或显式 skip_deep_qc=true 承担跳过责任")
if do_deep_qc:
    if (stage3_has_failed or not final_qc_res.get("qc_passed")) and not force_publish:
        deep_qc_signoff = {
            "ok": False,
            "skipped": False,
            "status": "blocked_by_stage4",
            "blockers": ["Stage 3/4 机械质检未通过，已阻断进入深度质检与正式版发布。"],
        }
        pipeline_stages["stage5_deep_qc"] = deep_qc_signoff
        log("Stage 5 深度质检跳过：Stage 3/4 机械质检未清零，已阻断发布。")
    else:
        phase("5. 完本深度质检放行门（Map/v2建账 → Reduce六大绝症 → 0-Token检索前置+独立核实 → 签章指纹）")
        tracker.set_phase(5, "5. 完本深度质检门", role="Deep-QC-Gate", model=reviewer_model)
        loaded_q = mqc.load_manuscript_chapters(cfg, volumes=vol_spec)
        q_chapters = loaded_q["chapters"]
        q_fp = mqc.compute_manuscript_fingerprint(cfg, chapters=q_chapters)
        existing_signoff = pr.verify_deep_qc_signoff(cfg, vol_list, q_fp["manuscript_sha256"])
        tracker.record_zero_op(1)

        if existing_signoff.get("status") == "completed" and existing_signoff.get("audited_sha256") == q_fp["manuscript_sha256"]:
            deep_qc_signoff = existing_signoff
            log(f"Stage 5 复用已完结同指纹深度质检签章：ok={deep_qc_signoff['ok']}｜S={deep_qc_signoff['verified_s_count']} / A={deep_qc_signoff['verified_a_count']}")
        else:
            qc_dir = reports_dir / "qc"
            ledgers_dir = qc_dir / "ledgers"
            qc_dir.mkdir(parents=True, exist_ok=True)
            ledgers_dir.mkdir(parents=True, exist_ok=True)
            master_json_p = reports_dir / "manuscript-qc-master.json"
            master_md_p = reports_dir / "manuscript-qc-master.md"
            book_title = str((cfg.book or {}).get("title") or "未命名长篇")

            # 开跑前先写入 running 锁，杜绝质检期间任何并发发布越权放行
            wt.atomic_replace_text(
                master_json_p,
                json.dumps({
                    "status": "running",
                    "release_ready": False,
                    "started_at": wt.now_iso(),
                    "title": book_title,
                    "volumes": q_fp["volumes"],
                    "total_chapters": len(q_chapters),
                    "manuscript_sha256": q_fp["manuscript_sha256"],
                    "phases_completed": [],
                    "message": "book_pipeline Stage 5 深度质检运行中，结束前禁止发布正式版。",
                }, ensure_ascii=False, indent=2) + "\n",
            )

            sw_q = mqc.sweep_manuscript(cfg, volumes=vol_spec, write_reports=True)
            ch_target = int((cfg.qc or {}).get("map_chunk_chars", 20000))
            chunks_q = mqc.chunk_manuscript(cfg, q_chapters, target_chars=ch_target)
            gloss_p = cfg.root / chunks_q["glossary_md"]
            gloss_txt = gloss_p.read_text(encoding="utf-8") if gloss_p.exists() else ""
            gloss_brief = mqc.glossary_prompt_brief(gloss_txt)  # 按整条实体行注入，入典实体都进得了提示词
            full_ledger_p = qc_dir / "full-book-ledger.md"
            tracker.record_zero_op(2)

            if wk.has_world_ledger(cfg) and not force_map:
                mqc.export_world_ledger_as_audit_md(cfg, out_path=full_ledger_p)
                tracker.record_zero_op(1)
            elif chunks_q["batches"]:
                bp_map_schema = {
                    "type": "object",
                    "properties": {"batch_range": {"type": "string"}, "ledger_markdown": {"type": "string"}},
                    "required": ["batch_range", "ledger_markdown"],
                }
                parts_md = []
                for b in chunks_q["batches"]:
                    lp = ledgers_dir / f"batch_{b['batch_id']:03d}_{b['sha256'][:12]}.md"
                    if not (lp.exists() and lp.stat().st_size > 80):
                        tracker.record_cache(misses=1)
                        m_res = await agent(
                            "你是严谨小说档案管理员。只提状态变化、硬设定与伏笔（每条附章号与 `检索词: 词1/词2`），按词典统一规范名，禁脑补。\n"
                            f"读取切片：`{b['abs_path']}`\n{gloss_brief}\n返回 JSON {{batch_range, ledger_markdown}}。",
                            schema=bp_map_schema,
                            role=f"Archivist-B{b['batch_id']:03d}",
                            model=act_review_model,
                        )
                        out_md = f"## 批次 #{b['batch_id']:03d}：{m_res.get('batch_range', '')}\n\n{(m_res.get('ledger_markdown') or '').strip()}\n"
                        lp.write_text(out_md, encoding="utf-8", newline="\n")
                        tracker.record_llm_call(act_review_model, wt.estimate_tokens(b["chars"] + len(gloss_brief)) + 600, wt.estimate_tokens(out_md) + 200)
                    else:
                        tracker.record_cache(hits=1)
                    parts_md.append(lp.read_text(encoding="utf-8"))
                full_ledger_p.write_text(f"# 《{book_title}》全书状态总账（{len(q_chapters)} 章）\n\n" + "\n---\n\n".join(parts_md), encoding="utf-8", newline="\n")

            bp_reduce_schema = {
                "type": "object",
                "properties": {
                    "findings": {
                        "type": "array",
                        "items": {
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
                        },
                    },
                    "top3_fatal_summary": {"type": "string"},
                },
                "required": ["findings", "top3_fatal_summary"],
            }
            bp_verify_schema = {
                "type": "object",
                "properties": {"ref": {"type": "string"}, "holds": {"type": "boolean"}, "evidence_note": {"type": "string"}},
                "required": ["ref", "holds", "evidence_note"],
            }
            r_res = await agent(
                f"你是超长篇逻辑审计总监（独立窗口，禁客套、无硬伤不凑数）。请审阅《{book_title}》状态总账 `{full_ledger_p.as_posix()}` 与扫雷报告 `{(qc_dir / 'manuscript-sweep.md').as_posix()}`。\n"
                "审查六大绝症（战力吃书/人物蒸发与伤势时空/烂尾伏笔/时间线算术/换地图复读/结局自洽）。每条给精确前后矛盾章号、1-4 个 verify_keywords 与最小成本补丁。返回 JSON {findings, top3_fatal_summary}。",
                schema=bp_reduce_schema,
                role="DeepQC-Reduce",
                model=reviewer_model,
            )
            red_findings = r_res.get("findings") or []
            ledger_txt_for_tok = full_ledger_p.read_text(encoding="utf-8") if full_ledger_p.exists() else ""
            tracker.record_llm_call(reviewer_model, wt.estimate_tokens(ledger_txt_for_tok) + 1200, wt.estimate_tokens(json.dumps(r_res, ensure_ascii=False)) + 300)

            ver_sa = []
            sa_cands = [f for f in red_findings if str(f.get("severity", "")).upper() in ("S", "A")][:15]
            if sa_cands:
                verify_jobs = []
                for idx_v, item in enumerate(sa_cands, 1):
                    kws = item.get("verify_keywords") or []
                    grep_r = mqc.verify_keywords_in_manuscript(q_chapters, kws, max_hits_per_kw=8) if kws else {"results": []}
                    tracker.record_zero_op(1)
                    vp_txt = (
                        f"你是独立原文核实员（只读不改文件，单条短命独立窗口）。项目根目录：`{project_root.as_posix()}`。"
                        "结合 Python 0-Token 全文检索回执核实以下单条 S/A 硬伤，若为误报/Map漏记果断判 holds=false。\n\n"
                        "核实条目：\n" + json.dumps(item, ensure_ascii=False)
                        + "\n\n0-Token 全文检索回执：\n" + json.dumps(grep_r, ensure_ascii=False)[:3200]
                        + "\n至多读 3 次切片，返回 {ref, holds, evidence_note}。"
                    )
                    verify_jobs.append({"idx": idx_v, "item": item, "prompt": vp_txt})

                def make_verify_worker(job):
                    return agent(
                        job["prompt"],
                        schema=bp_verify_schema,
                        role=f"DeepQC-Verifier-{job['idx']}",
                        model=verify_model,
                    )

                ver_conc = max(1, int(args.get("verify_concurrency", 5)))
                for i_v in range(0, len(verify_jobs), ver_conc):
                    b_jobs = verify_jobs[i_v:i_v + ver_conc]
                    b_res = await parallel(b_jobs, make_verify_worker)
                    for job, vr in zip(b_jobs, b_res):
                        tracker.record_llm_call(
                            verify_model,
                            wt.estimate_tokens(job["prompt"]) + 450,
                            wt.estimate_tokens(json.dumps(vr, ensure_ascii=False)) + 180,
                        )
                        if vr.get("holds"):
                            enr = dict(job["item"])
                            enr["verified_note"] = vr.get("evidence_note", "")
                            ver_sa.append(enr)

            blk_sevs = {str(x).upper() for x in ((cfg.qc or {}).get("block_release_severities") or ["S", "A"])}
            s_cnt = sum(1 for x in ver_sa if str(x.get("severity", "")).upper() == "S")
            a_cnt = sum(1 for x in ver_sa if str(x.get("severity", "")).upper() == "A")
            blk_cnt = sum(1 for x in ver_sa if str(x.get("severity", "")).upper() in blk_sevs)
            rel_ready = bool(sw_q.get("ok_hard_gates") and blk_cnt == 0)

            master_obj = {
                "status": "completed",
                "completed_at": wt.now_iso(),
                "release_ready": rel_ready,
                "block_release_severities": sorted(blk_sevs),
                "title": book_title,
                "volumes": q_fp["volumes"],
                "manuscript_sha256": q_fp["manuscript_sha256"],
                "phases_completed": ["sweep", "map", "reduce_verify", "master_report"],
                "recommended_qc_mode": sw_q["recommended_qc_mode"],
                "total_chapters": len(q_chapters),
                "total_chars": sw_q["length"].get("stats", {}).get("total_chars", 0),
                "hard_blocker_count": sw_q["hard_blocker_count"],
                "sweep_report": sw_q.get("report_md", ""),
                "full_ledger": cfg.rel_posix(full_ledger_p) if full_ledger_p.exists() else "",
                "reduce_candidates": len(red_findings),
                "reduce_verified_sa": len(ver_sa),
                "verified_s_count": s_cnt,
                "verified_a_count": a_cnt,
                "blocking_verified_count": blk_cnt,
                "top3_fatal_summary": [r_res.get("top3_fatal_summary") or ""],
                "verified_reduce_findings": ver_sa,
                "all_reduce_findings": red_findings,
            }
            wt.atomic_replace_text(master_json_p, json.dumps(master_obj, ensure_ascii=False, indent=2) + "\n")
            md_q = [
                f"# 《{book_title}》完本深度质检签章报告（book_pipeline Stage 5）",
                "",
                f"- 放行签章：**{'PASS（允许发布正式版）' if rel_ready else f'BLOCKED（核实成立 {blk_cnt} 条 {sorted(blk_sevs)} 级硬伤，已阻断发布）'}**",
                f"- 正文校验指纹：`{q_fp['manuscript_sha256'][:16]}…`｜覆盖卷：{q_fp['volumes']}",
                f"- 核实硬伤：S={s_cnt} / A={a_cnt}（候选 {len(red_findings)} 条）",
                "",
                f"- 致命摘要：{r_res.get('top3_fatal_summary') or '无'}",
                "",
            ]
            for vf in ver_sa:
                md_q.append(f"- **[{vf['severity']}] {vf['dimension']} ({vf['chapters']})**：{vf['conflict_detail']} → 修补：{vf['min_cost_fix']}")
            wt.atomic_replace_text(master_md_p, "\n".join(md_q) + "\n")
            deep_qc_signoff = pr.verify_deep_qc_signoff(cfg, vol_list, q_fp["manuscript_sha256"])

        pipeline_stages["stage5_deep_qc"] = deep_qc_signoff
        tracker.log_event(
            f"Stage 5 深度质检门：{'PASS 签章放行' if deep_qc_signoff.get('ok') else 'BLOCKED 阻断发布'}（S={deep_qc_signoff.get('verified_s_count', 0)}/A={deep_qc_signoff.get('verified_a_count', 0)}）",
            level="ok" if deep_qc_signoff.get("ok") else "warn",
            phase="深度质检门",
        )
        log(f"Stage 5 深度质检门：{'通过' if deep_qc_signoff.get('ok') else '阻断'}（阻塞 {len(deep_qc_signoff.get('blockers') or [])} 项）")

# ==============================================================================
# Stage 6: 发布正式版（强依赖 Stage 4 机械质检 + Stage 5 深度质检全部完结通过）
# ==============================================================================
publish_res = {"published": False, "skipped": not do_publish}
if do_publish:
    qc_gate_ok = (not stage3_has_failed) and bool(final_qc_res.get("qc_passed")) and (skip_deep_qc or bool(deep_qc_signoff.get("ok")))
    if not qc_gate_ok and not force_publish:
        blk_reasons = list(final_qc_res.get("blockers") or []) + list(deep_qc_signoff.get("blockers") or [])
        if stage3_has_failed:
            blk_reasons.insert(0, "Stage 3 存在未清零机械门章节")
        publish_res = {
            "published": False,
            "check_only": False,
            "qc_passed": False,
            "blocked_by": "stage4_final_qc" if not final_qc_res.get("qc_passed") else "stage5_deep_qc",
            "blocker_count": len(blk_reasons),
            "blockers": blk_reasons[:30],
            "message": "质检尚未全部通过（存在机械或深度质检阻塞项），已硬阻断 Stage 6 正式版发布！请先修补并复检清零后再发布。",
        }
        pipeline_stages["stage6_publish"] = publish_res
        tracker.log_event("Stage 6 正式版发布已硬阻断（质检未全部清零）", level="warn", phase="发布正式版")
        log(f"Stage 6 正式版发布已硬阻断：{publish_res['message']}")
    else:
        phase(f"6. 编译发布正式版（{release_version}，0 Token）")
        tracker.set_phase(6, "6. 发布正式版", role="Python 发布引擎", model="0-token")
        pub_cli = ["--project", str(project_root), "--volumes", vol_spec, "--version", release_version, "--json"]
        if skip_deep_qc:
            pub_cli.append("--skip-deep-qc")
        if force_publish:
            pub_cli.append("--force")
        rc_pub, raw_pub = run_py(engine / "publish_release.py", pub_cli, project_root)
        tracker.record_zero_op(1)
        try:
            publish_res = json.loads(raw_pub)
        except Exception:
            publish_res = {"published": rc_pub == 0, "raw": raw_pub[:400]}
        pipeline_stages["stage6_publish"] = publish_res
        tracker.log_event(
            f"Stage 6 正式版发布：{'成功 ' + str(publish_res.get('markdown', '')) if publish_res.get('published') else '已阻断（请先清零阻塞项）'}",
            level="ok" if publish_res.get("published") else "warn",
            phase="发布正式版",
        )

rep_path = reports_dir / "book-pipeline-summary.md"
rep_lines = [
    f"# 《{cfg.book.get('title', '未命名')}》端到端出版流水线运行记录",
    "",
    f"- 处理卷次：{vol_spec}｜版本号：{release_version}",
    f"- 基线快照：{snap_out or '未更新'}",
    f"- Stage 4 完本机械质检：{'PASS' if final_qc_res.get('qc_passed') else 'BLOCKED'}（阻塞 {final_qc_res.get('blocker_count', 0)} 条）",
    f"- Stage 5 完本深度质检门：{'PASS' if deep_qc_signoff.get('ok') else 'BLOCKED'}（状态 {deep_qc_signoff.get('status', 'unknown')}｜S={deep_qc_signoff.get('verified_s_count', 0)} / A={deep_qc_signoff.get('verified_a_count', 0)}）",
    f"- Stage 6 正式版发布：{'已发布 → ' + str(publish_res.get('markdown', '')) + ' / ' + str(publish_res.get('txt', '')) if publish_res.get('published') else '已阻断/未发布（见 final-release-qc.md 与 manuscript-qc-master.md）'}",
    "",
    "| 卷 | 本次新写 | 续跑跳过 | 机械门残留章 |",
    "| --- | ---: | ---: | --- |",
] + [f"| 第{num_to_cn(s['volume'])}卷 | {s['written']} | {s['skipped']} | {s['failed'] or '无'} |" for s in summary_volumes]
rep_path.write_text("\n".join(rep_lines) + "\n", encoding="utf-8", newline="\n")

any_fail = stage3_has_failed or (do_final_qc and not final_qc_res.get("qc_passed")) or (do_deep_qc and not deep_qc_signoff.get("ok")) or (do_publish and not publish_res.get("published"))
tracker.finish_run(
    "warning" if any_fail else "completed",
    f"全链路流水线结束（卷 {vol_spec}｜正式版={'已发布' if publish_res.get('published') else '未发布'}）",
)
print(json.dumps({
    "stages": pipeline_stages,
    "report": cfg.rel_posix(rep_path),
    "workshop": tracker.summary_dict(),
}, ensure_ascii=False, indent=1))
