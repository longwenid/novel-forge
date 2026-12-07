# -*- coding: utf-8 -*-
"""Antigravity run_workflow 编排脚本：多卷/完本端到端总流水线 (book_pipeline)。

输入 Args:
  project (str, 可选): 项目根目录，默认 WORKSPACES[0]
  volumes (str, 默认 "1-1"): 要处理的卷范围（建议逐卷分批跑，跑完一卷看台账再续）
  from_ch (int, 默认 1): 每卷起始章
  to_ch (int, 可选): 每卷结束章（默认至该卷末章）
  batch (int, 默认取 config=3): 写手上下文轮换步长（防滚雪球）
  review (bool, 默认 True): 是否每章独立精简审稿
  snapshot (bool, 默认 True): 每卷结束是否刷新 SHA-256 权威基线快照

注：大纲体检与跨卷一致性体检建议在开写前单独运行 `volume_outline_check.py` 与 `consistency_audit.py`
并经作者拍板后再启动本流水线，确保 Token 零浪费在返工上。
"""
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
from config_loader import expand_volume_spec, load_config, num_to_cn  # noqa: E402
from ctx_lib import Outline  # noqa: E402
import ctx_prose_review  # noqa: E402
import workshop_telemetry as wt  # noqa: E402

cfg = load_config(str(project_root))
vol_spec = str(args.get("volumes") or "1")
vol_list = expand_volume_spec(vol_spec, max_vol=999)
batch = max(1, int(args.get("batch", cfg.budget.get("batch_rotate_chapters", 3))))
do_review = args.get("review", True) is not False
do_snapshot = args.get("snapshot", True) is not False
cont_interval = int(args.get("continuity_interval", cfg.budget.get("continuity_audit_interval", 10)))
writer_model = args.get("writer_model") or cfg.budget.get("writer_model", "inherit")
reviewer_model = args.get("reviewer_model") or cfg.budget.get("reviewer_model", "inherit")

DRAFT_SCHEMA = {
    "type": "object",
    "properties": {"path": {"type": "string"}, "chars": {"type": "integer"}, "gap_note": {"type": "string"}},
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
WRITER_SYS = (
    "你是长篇小说正文写手。只读单章按需写作包（已含上一章末段衔接窗）；逐句落实剧情与顺序；"
    "末段逐字落位章末钩子；贴合 §6 文风 DNA 与正反例标杆；首段禁裸日期；弯引号；零总纲说明词；写完直接 finish，修订仅用 edit_file。"
)
REVIEWER_SYS = (
    "你是独立审稿员（不改文件）。只读精简审稿包与初稿，核查六字段、限知视角、声纹区分、本作文风 DNA 贴合度与钩子；只列必改项（≤5 条）。"
)

total_planned_run = 0
for _v in vol_list:
    _o = Outline(_v, cfg)
    if _o.ok and _o.chapters:
        _lo = int(args.get("from_ch", 1))
        _hi = int(args.get("to_ch", max(_o.chapters)))
        total_planned_run += sum(1 for _c in range(_lo, _hi + 1) if _c in _o.chapters)

tracker = wt.WorkshopTracker(cfg, "book_pipeline")
dash_path = tracker.start_run(
    volume=vol_list[0] if vol_list else 1,
    chapter=int(args.get("from_ch", 1)),
    chapter_title=f"多卷流水线（卷 {vol_spec}）",
    ch_range=[int(args.get("from_ch", 1)), int(args.get("to_ch", 0) or total_planned_run)],
    run_total=max(1, total_planned_run),
    phases=[
        ("全书机械基线", "0-token"),
        ("按需章包", "0-token"),
        ("微批次写稿", writer_model),
        ("机械门校验", "0-token"),
        ("精简审稿", reviewer_model if do_review else "0-token"),
        ("收尾快照报告", "0-token"),
    ],
    active_role="完本总编排器",
    active_model="0-token",
)
log(f"工坊看板已就绪：{cfg.rel_posix(dash_path)}")

phase("0. 开跑前全书机械基线检查（0 Token）")
tracker.set_phase(1, "0. 开跑前机械基线", role="Python 基线检查", model="0-token")
tracker.record_zero_op(1)
_r0, ser0 = run_py(engine / "check_series.py", ["--project", str(project_root), "--json"], project_root)
log("基线 check_series：" + ser0[:300])

summary_volumes = []
for v in vol_list:
    vcn = num_to_cn(v)
    o = Outline(v, cfg)
    if not o.ok or not o.chapters:
        log(f"卷{vcn}细纲不存在，跳过")
        continue
    lo = int(args.get("from_ch", 1))
    hi = int(args.get("to_ch", max(o.chapters)))
    phase(f"卷{vcn} 正文生产（ch{lo}—{hi}，断点续跑）")
    writer = None
    in_batch = 0
    b_idx = 0
    v_rows = []
    v_skipped = 0

    for ch in range(lo, hi + 1):
        if ch not in o.chapters:
            continue
        existing = ctx_prose_review.find_prose_file(cfg, v, ch)
        if existing and existing.exists():
            v_skipped += 1
            tracker.state["active_run"]["run_completed"] = int(tracker.state["active_run"].get("run_completed", 0)) + 1
            tracker.record_zero_op(1)
            tracker.flush(render_html=False)
            continue
        ch_meta = o.chapters[ch]
        tracker.set_phase(2, f"卷{vcn} ch{ch:03d} 章包", role="Python 打包引擎", model="0-token", volume=v, chapter=ch, chapter_title=ch_meta["name"])
        tracker.update_chapter(v, ch, status="packing", title=ch_meta["name"])
        rc, out_p = run_py(engine / "ctx.py", ["--project", str(project_root), "chapter", "--volume", str(v), "--chapter", str(ch)], project_root)
        tracker.record_zero_op(1)
        if rc != 0:
            log(f"卷{vcn} ch{ch} 章包失败：{out_p}")
            tracker.update_chapter(v, ch, status="warning", gate="章包失败")
            continue
        if writer is None or in_batch >= batch:
            if writer is not None:
                del writer
            b_idx += 1
            in_batch = 0
            writer = agent(WRITER_SYS, role=f"Writer v{v}-b{b_idx}", model=writer_model)

        target_path = cfg.prose_file_path(v, ch, ch_meta["name"])
        pack_path = cfg.volume_work_dir(v) / "ctx" / f"ch{ch:03d}.md"
        pack_chars = len(pack_path.read_text(encoding="utf-8")) if pack_path.exists() else 0
        tracker.update_chapter(v, ch, status="drafting", pack_chars=pack_chars, cache_hit=("命中增量缓存" in out_p))
        tracker.set_phase(3, f"卷{vcn} ch{ch:03d} 写稿", role=f"Writer v{v}-b{b_idx}", model=writer_model, volume=v, chapter=ch, chapter_title=ch_meta["name"])
        draft = await writer(
            f"阅读 `{pack_path.as_posix()}`，将第 {ch} 章正文写入 `{target_path.as_posix()}`（首行 `# 第 {ch} 章 {ch_meta['name']}`），直接 finish。",
            schema=DRAFT_SCHEMA,
        )
        in_batch += 1
        tracker.record_llm_call(writer_model, wt.estimate_tokens(pack_chars) + 650 + (in_batch - 1) * 1400, wt.estimate_tokens(draft.get("chars", 3000)) + 260, volume=v, chapter=ch)

        tracker.set_phase(4, f"卷{vcn} ch{ch:03d} 机械门", role="Python 机械门", model="0-token", volume=v, chapter=ch)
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
                d_ = {"ok": rc_g == 0, "prose_summary": raw_g, "supp_issues": [], "ext_summary": ""}
            return rc_g == 0 and bool(d_.get("ok")), d_

        gate_ok, gd = run_gate()
        for r_i in range(1, 3):
            if gate_ok:
                break
            err_s = "\n".join([gd.get("prose_summary", "")] + gd.get("supp_issues", []) + [gd.get("ext_summary", "")[-700:]])
            tracker.update_chapter(v, ch, status="revising")
            draft = await writer(
                f"卷{vcn}第{ch}章机械自检未过（第{r_i}轮）：\n{err_s[:1300]}\n仅用 edit_file 局部修改 `{target_path.as_posix()}` 清零后 finish。",
                schema=DRAFT_SCHEMA,
            )
            tracker.record_llm_call(writer_model, wt.estimate_tokens(err_s[:1300]) + 1800, 480, volume=v, chapter=ch)
            gate_ok, gd = run_gate()

        verdict, findings = "未审", []
        if do_review:
            tracker.set_phase(5, f"卷{vcn} ch{ch:03d} 审稿", role=f"Reviewer v{v}-ch{ch}", model=reviewer_model, volume=v, chapter=ch)
            tracker.update_chapter(v, ch, status="reviewing")
            tracker.record_zero_op(1)
            run_py(engine / "ctx.py", ["--project", str(project_root), "prose-review", "--volume", str(v), "--chapter", str(ch), "--file", str(target_path)], project_root)
            rpack = cfg.volume_work_dir(v) / "ctx" / f"review-prose-ch{ch:03d}.md"
            rpack_chars = len(rpack.read_text(encoding="utf-8")) if rpack.exists() else 0
            pchars_now = len(target_path.read_text(encoding="utf-8")) if target_path.exists() else draft.get("chars", 3000)
            tracker.update_chapter(v, ch, review_pack_chars=rpack_chars)
            rv = await agent(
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
                draft = await writer(
                    f"审稿必改项：{f_js}\n仅用 edit_file 局部修订 `{target_path.as_posix()}` 后 finish。",
                    schema=DRAFT_SCHEMA,
                )
                tracker.record_llm_call(writer_model, wt.estimate_tokens(f_js) + 2100, 560, volume=v, chapter=ch)
                gate_ok, gd = run_gate()

        chars = len("".join(l.strip() for l in target_path.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#"))) if target_path.exists() else draft["chars"]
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

phase("收尾快照与运行总结（0 Token）")
tracker.set_phase(6, "收尾快照与总结", role="Python 快照/报告", model="0-token")
tracker.record_zero_op(2)
snap_out = ""
if do_snapshot:
    _, snap_out = run_py(engine / "check_series.py", ["--project", str(project_root), "--snapshot"], project_root)
    log(snap_out)

rep_path = cfg.path("reports_dir") / "book-pipeline-summary.md"
rep_path.parent.mkdir(parents=True, exist_ok=True)
rep_lines = [
    f"# 《{cfg.book.get('title', '未命名')}》完本流水线运行记录",
    "",
    f"- 处理卷次：{vol_spec}",
    f"- 基线快照：{snap_out or '未更新'}",
    "",
    "| 卷 | 本次新写 | 续跑跳过 | 机械门残留章 |",
    "| --- | --- | --- | --- |",
] + [f"| 第{num_to_cn(s['volume'])}卷 | {s['written']} | {s['skipped']} | {s['failed'] or '无'} |" for s in summary_volumes]
rep_path.write_text("\n".join(rep_lines) + "\n", encoding="utf-8", newline="\n")

any_fail = any(s["failed"] for s in summary_volumes)
tracker.finish_run("warning" if any_fail else "completed", f"多卷流水线完成（卷 {vol_spec}，新写 {sum(s['written'] for s in summary_volumes)} 章）")
print(json.dumps({"volumes": summary_volumes, "report": cfg.rel_posix(rep_path), "workshop": tracker.summary_dict()}, ensure_ascii=False, indent=1))
