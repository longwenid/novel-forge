# -*- coding: utf-8 -*-
"""Antigravity run_workflow 编排脚本：单章极低 Token 写稿流水线 (write_chapter)。

输入 Args:
  project (str, 可选): 小说项目根目录，默认 WORKSPACES[0]
  volume (int, 必填): 卷号
  chapter (int, 必填): 章号
  review (bool, 默认 True): 是否启用独立换人审稿
  force_pack (bool, 默认 False): 是否强制重建章包
  overwrite (bool, 默认 False): 是否覆盖已有成品重写（False=已完成章自动跳过断点续跑；force 为同义别名）
  engine_dir (str, 可选): novel-forge/engine 路径（自动探测）

极低 Token 设计：
1. 写手只做 Read(单章包) → Write(正文) → finish（2 次工具调用，零冗余往返）；
2. 机械门（check_prose + check_prose_ext --strict）由本脚本 0 token 执行，全绿直接跳过写手二轮；
3. 审稿员只读超精简审稿包（ctx.py prose-review，~4–6k 字，比全包省 ~60% 输入）+ 初稿；
4. 修订轮强制用 edit_file 局部替换（不整章重写），台账由脚本 0 token 落盘。
"""
import glob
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
    raise RuntimeError("找不到 novel-forge/engine/ctx.py，请在 Args 中传入 engine_dir 或安装 novel-forge 插件")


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
import prose_guards  # noqa: E402
import workshop_telemetry as wt  # noqa: E402
import world_kernel as wk  # noqa: E402


def _find_chapter_contract(cfg_obj, vol: int, ch: int):
    wdir = cfg_obj.volume_work_dir(vol)
    for cand in (
        wdir / "contracts" / f"ch{ch:03d}.json",
        wdir / "ctx" / f"contract-ch{ch:03d}.json",
    ):
        if cand.exists():
            try:
                data = json.loads(cand.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
    return None


def _commit_world_ledger_chapter(cfg_obj, vol: int, ch: int, prose_p: Path, meta: dict, end_state: str, ch_chars: int) -> dict:
    """v2 世界内核写闭环：正文过门后安全对账并落盘事件（无手写契约时提交 CHAPTER_COMMIT），出错优雅降级。"""
    if not wk.has_world_ledger(cfg_obj) or not prose_p or not prose_p.exists():
        return {"skipped": True}
    try:
        cur_tick = wk.chapter_to_tick(cfg_obj, vol, ch)
        prose_sha = hashlib.sha256(prose_p.read_bytes()).hexdigest()[:24]
        contract = _find_chapter_contract(cfg_obj, vol, ch)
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
                log(f"[v2世界内核] 卷{vol} ch{ch} 契约对账/预演未放行：{contract_status}，仅提交 CHAPTER_COMMIT")
        ast_res = nc.emit_verified_ast(cfg_obj, vol, ch, prose_p, contract=contract)
        already_committed = any(
            str(ev.get("type") or "").upper() == "CHAPTER_COMMIT"
            and int(ev.get("volume") or 0) == vol
            and int(ev.get("chapter") or 0) == ch
            and str((ev.get("payload") or {}).get("sha256") or "") == prose_sha
            for ev in wk.load_events(cfg_obj)
        )
        if not already_committed:
            events_to_commit.append({
                "type": "CHAPTER_COMMIT",
                "volume": vol,
                "chapter": ch,
                "tick": cur_tick,
                "actor": "",
                "target": f"v{vol}_ch{ch:03d}",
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
        log(f"[v2世界内核][降级] 卷{vol} ch{ch} 事件提交失败（不影响写稿主流程）：{exc}")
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
chapter = int(args["chapter"])
do_review = args.get("review", True) is not False
force_pack = bool(args.get("force_pack", False))
overwrite = bool(args.get("overwrite", args.get("force", False)))
writer_model = args.get("writer_model") or cfg.budget.get("writer_model", "inherit")
reviewer_model = args.get("reviewer_model") or cfg.budget.get("reviewer_model", "inherit")

o = Outline(volume, cfg)
if not o.ok or chapter not in o.chapters:
    raise RuntimeError(f"第 {volume} 卷细纲不存在或缺少第 {chapter} 章")
ch_meta = o.chapters[chapter]
target_path = cfg.prose_file_path(volume, chapter, ch_meta["name"])
target_rel = cfg.rel_posix(target_path)
pack_path = cfg.volume_work_dir(volume) / "ctx" / f"ch{chapter:03d}.md"

# 重入保护：已通过状态机验收的成品章拒绝覆盖重写（除非显式 overwrite/force），防止定稿被降级 drafted 并重复记账
existing = ctx_prose_review.find_prose_file(cfg, volume, chapter)
if not overwrite and prose_guards.is_chapter_completed(cfg, volume, chapter, existing, require_review=do_review):
    log(f"第 {chapter} 章已通过状态机验收（{existing.name}），跳过重写（断点续跑）；如需覆盖请传 overwrite=true 或 force=true")
    print(json.dumps({
        "volume": volume,
        "chapter": chapter,
        "path": cfg.rel_posix(existing),
        "skipped": "已完成（断点续跑，未重写）",
    }, ensure_ascii=False, indent=1))
    raise SystemExit(0)

tracker = wt.WorkshopTracker(cfg, "write_chapter")
dash_path = tracker.start_run(
    volume=volume,
    chapter=chapter,
    chapter_title=ch_meta["name"],
    ch_range=[chapter, chapter],
    run_total=1,
    phases=[
        ("按需章包", "0-token"),
        ("写手写稿", writer_model),
        ("机械门校验", "0-token"),
        ("精简审稿", reviewer_model if do_review else "0-token"),
        ("局部修订", writer_model if do_review else "0-token"),
        ("零耗台账", "0-token"),
    ],
    active_role="按需打包引擎",
    active_model="0-token",
)
log(f"工坊看板已就绪：{cfg.rel_posix(dash_path)}")

phase(f"1. 刷新第{num_to_cn(volume)}卷第 {chapter} 章按需包（0 Token）")
tracker.set_phase(1, "1. 按需章包生成", role="Python 打包引擎", model="0-token")
tracker.update_chapter(volume, chapter, status="packing", title=ch_meta["name"])
if wk.has_world_ledger(cfg):
    try:
        wk.run_offscreen_world_tick(cfg, wk.chapter_to_tick(cfg, volume, chapter), volume=volume, chapter=chapter, dry_run=False)
    except Exception as _wk_exc:
        log(f"[v2世界内核][降级] 幕后时钟推进失败（继续打包）：{_wk_exc}")
gen_args = ["--project", str(project_root), "chapter", "--volume", str(volume), "--chapter", str(chapter)]
if force_pack:
    gen_args.append("--force")
rc, out = run_py(engine / "ctx.py", gen_args, project_root)
log(out)
if rc != 0:
    tracker.finish_run("failed", f"第 {chapter} 章按需包生成失败")
    raise RuntimeError(f"章包生成失败：{out}")
pack_chars = len(pack_path.read_text(encoding="utf-8")) if pack_path.exists() else 0
tracker.record_zero_op(1)
tracker.update_chapter(volume, chapter, pack_chars=pack_chars, cache_hit=("命中增量缓存" in out))
tracker.log_event(f"卷{num_to_cn(volume)} ch{chapter:03d} 章包就绪（{pack_chars:,} 字）", level="ok", phase="按需章包")

phase("2. 写手写稿（严格 2 次工具调用：Read 章包 → Write 正文）")
tracker.set_phase(2, "2. 写手写稿", role=f"Writer v{volume}-ch{chapter}", model=writer_model)
tracker.update_chapter(volume, chapter, status="drafting")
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
_gate = ctx_style.prose_gate_clauses(cfg, run_conj=" 且")  # 硬门数字取自配置，与单章质检的判废口径同源（此前在这里写死）
WRITER_SYS = (
    "你是长篇小说正文写手。硬性纪律：\n"
    "1. 只读指派的单个章包，绝不读整卷细纲、全本守则、全本声纹手册或其他章包。\n"
    "2. 严格落实细纲「剧情」全部节拍且顺序不变；末段逐字落位「章末钩子」；严守视点限知、各人声纹与 §6 文风 DNA 及正反例锚点。\n"
    f"3. 首段不得以裸日期或纯景物慢热开头；对白一律中文弯引号{ctx_style.clause('、', _gate['dialog_rule'])}"
    f"{ctx_style.clause('；', _gate['para'], '适配手机阅读')}；{_gate['ending'] or '末段'}短句断章禁泄气收尾；忌高频 AI 套话；禁用总纲说明词；字数不够不硬凑。\n"
    "4. 写完直接 finish（不要自行跑终端自检），在返回 JSON 的 end_state 字段用 1 行简要记录本章结束时的硬状态（时间节点 | 关键伤势/物件 | 人员/资源变更），严禁把终态写进正文文件。"
)
writer = agent(WRITER_SYS, role=f"Writer v{volume}-ch{chapter}", model=writer_model)
draft = await writer(
    f"请阅读写作包 `{pack_path.as_posix()}`（一次读完），将第 {chapter} 章正文全文写入 `{target_path.as_posix()}`"
    f"（标题行必须为 `# 第 {chapter} 章 {ch_meta['name']}`）。写完直接调用 finish 返回 {{path, chars, gap_note, end_state}}，不要跑终端命令。",
    schema=DRAFT_SCHEMA,
)
stripped_es = prose_guards.strip_end_state_from_file(target_path)
ch_end_state = (draft.get("end_state") or "").strip() or stripped_es
if ch_end_state:
    prose_guards.save_end_state(cfg, volume, chapter, ch_end_state)
prose_guards.save_chapter_status(cfg, volume, chapter, "drafted", False, draft.get("chars", 0), target_path)
log(f"初稿落盘：{draft['path']}（自报 {draft['chars']} 字）")
draft_in_tok = wt.estimate_tokens(pack_chars) + 650
draft_out_tok = wt.estimate_tokens(draft.get("chars", 3000)) + 260
tracker.record_llm_call(writer_model, draft_in_tok, draft_out_tok, volume=volume, chapter=chapter)
tracker.log_event(f"初稿落盘（{draft.get('chars', 0)} 字）", level="info", phase="写手写稿", tokens_delta=draft_in_tok + draft_out_tok)

phase("3. 编排器机械门校验与定向局部修稿（0 Token 判定）")
tracker.set_phase(3, "3. 机械门校验", role="Python 机械门", model="0-token")
tracker.update_chapter(volume, chapter, status="gate", chars=draft.get("chars", 0))
def run_gate():
    tracker.record_zero_op(1)
    rc_g, raw_g = run_py(
        engine / "ctx.py",
        ["--project", str(project_root), "check", "--volume", str(volume), "--chapter", str(chapter),
         "--file", str(target_path), "--ext", "--strict", "--json"],
        project_root,
    )
    try:
        data = json.loads(raw_g)
    except Exception:
        data = {"ok": rc_g == 0, "prose_summary": raw_g, "supp_issues": [], "ext_summary": ""}
    return rc_g == 0 and bool(data.get("ok")), data

REPAIR_SYS = (
    "你是小说局部微创修稿员（短命独立窗口）。硬性纪律：\n"
    "1. 仅根据提供的报错/审稿意见与带行号局部原文切片，用 edit_file 做最小局部修改（严禁整章重写，不读无关文件）。\n"
    "2. 保持原有人物声纹、剧情主干、首行标题与中文全角弯引号；禁止引入高频 AI 套话。\n"
    "3. 改完立即 finish 返回 {path, chars, gap_note, end_state}，严禁把终态写进正文文件。"
)
gate_ok, gate_data = run_gate()
for fix_round in range(1, 3):
    if gate_ok:
        break
    issues_txt = "\n".join(
        [gate_data.get("prose_summary", "")]
        + ["补充项：" + x for x in gate_data.get("supp_issues", [])]
        + [gate_data.get("ext_summary", "")[-900:]]
    ).strip()
    numbered_ctx = prose_guards.build_numbered_repair_context(
        target_path, issues_txt, gate_data.get("issue_lines")
    )
    ctx_block = f"\n\n【带行号局部原文切片（对照上方行号定向修改）】\n{numbered_ctx}\n" if numbered_ctx else ""
    log(f"机械门第 {fix_round} 轮未过，启用全新轻量修稿员做带行号局部 edit_file 修正")
    tracker.set_phase(3, f"3. 机械门局部修正（第 {fix_round} 轮）", role=f"GateRepair v{volume}-ch{chapter}-r{fix_round}", model=writer_model)
    tracker.update_chapter(volume, chapter, status="revising")
    repair_prompt = (
        f"{REPAIR_SYS}\n\n"
        f"第 {chapter} 章机械自检未通过（第 {fix_round} 轮）：\n{issues_txt[:1500]}{ctx_block}\n"
        f"请仅用 edit_file 对 `{target_path.as_posix()}` 做最小局部修改以清零上述问题（严禁整章重写），"
        "改完立即 finish 返回 {path, chars, gap_note, end_state}。"
    )
    draft = await agent(
        repair_prompt,
        schema=DRAFT_SCHEMA,
        role=f"GateRepair v{volume}-ch{chapter}-r{fix_round}",
        model=writer_model,
    )
    stripped_fix_es = prose_guards.strip_end_state_from_file(target_path) if target_path.exists() else ""
    fix_es = (draft.get("end_state") or "").strip() or stripped_fix_es
    if fix_es:
        ch_end_state = fix_es
        prose_guards.save_end_state(cfg, volume, chapter, fix_es)
    f_in = wt.estimate_tokens(repair_prompt) + 320
    f_out = 420
    tracker.record_llm_call(writer_model, f_in, f_out, volume=volume, chapter=chapter)
    tracker.log_event(f"机械门第 {fix_round} 轮局部修正", level="warn", phase="机械门", tokens_delta=f_in + f_out)
    gate_ok, gate_data = run_gate()
del writer
log(f"机械门最终状态：{'清零通过' if gate_ok else '仍有残留'}")
tracker.log_event(f"机械门：{'清零通过' if gate_ok else '仍有残留'}", level="ok" if gate_ok else "warn", phase="机械门")

verdict = "未审（review=False）"
findings = []
if do_review:
    phase("4. 独立换人审稿（超精简审稿包）")
    tracker.set_phase(4, "4. 精简包独立审稿", role=f"Reviewer v{volume}-ch{chapter}", model=reviewer_model)
    tracker.update_chapter(volume, chapter, status="reviewing")
    tracker.record_zero_op(1)
    rc_rp, out_rp = run_py(
        engine / "ctx.py",
        ["--project", str(project_root), "prose-review", "--volume", str(volume), "--chapter", str(chapter), "--file", str(target_path)],
        project_root,
    )
    log(out_rp)
    review_pack = cfg.volume_work_dir(volume) / "ctx" / f"review-prose-ch{chapter:03d}.md"
    rpack_chars = len(review_pack.read_text(encoding="utf-8")) if review_pack.exists() else 0
    prose_chars_cur = len(target_path.read_text(encoding="utf-8")) if target_path.exists() else draft.get("chars", 3000)
    tracker.update_chapter(volume, chapter, review_pack_chars=rpack_chars)
    REVIEW_SCHEMA = {
        "type": "object",
        "properties": {
            "verdict": {"type": "string"},
            "findings": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "where": {"type": "string"},
                        "what": {"type": "string"},
                        "fix": {"type": "string"},
                    },
                    "required": ["where", "what", "fix"],
                },
            },
        },
        "required": ["verdict", "findings"],
    }
    REVIEWER_SYS = (
        "你是独立审稿员（不修改任何文件）。只读精简审稿包与待审正文，从四角度核查："
        "①细纲剧情逐句落实与顺序；②视点限知与信息边界；③人物声纹/称谓/区分度；④贴合本作文风 DNA 与正反例标杆（及章末钩子）。"
        "只列必须修改的实质缺陷（最多 5 条）；不提个人偏好润色，不重复判机械项。"
    )
    rv = await agent(
        REVIEWER_SYS + "\n\n"
        f"请阅读精简审稿包 `{review_pack.as_posix()}` 与待审正文 `{target_path.as_posix()}`（共 2 次 read_file），"
        "返回紧凑 JSON {verdict, findings}。",
        schema=REVIEW_SCHEMA,
        role=f"Reviewer v{volume}-ch{chapter}",
        model=reviewer_model,
    )
    verdict = rv["verdict"]
    findings = rv.get("findings") or []
    rv_in = wt.estimate_tokens(rpack_chars + prose_chars_cur) + 450
    rv_out = wt.estimate_tokens(json.dumps(rv, ensure_ascii=False)) + 160
    tracker.record_llm_call(reviewer_model, rv_in, rv_out, volume=volume, chapter=chapter)
    tracker.log_event(f"审稿结论：{verdict[:40]}（必改 {len(findings)} 条）", level="ok" if not findings else "info", phase="精简审稿", tokens_delta=rv_in + rv_out)
    log(f"审稿结论：{verdict[:60]}｜必改项 {len(findings)} 条")

    if findings:
        phase("5. 按审稿意见局部修订并复验")
        tracker.set_phase(5, "5. 按审稿局部修订", role=f"ReviewRepair v{volume}-ch{chapter}", model=writer_model)
        tracker.update_chapter(volume, chapter, status="revising")
        f_json = json.dumps(findings, ensure_ascii=False)
        rev_ctx = _build_review_repair_context(target_path, findings)
        rev_ctx_blk = f"\n\n【命中段落带行号局部原文切片】\n{rev_ctx}\n" if rev_ctx else ""
        rev_prompt = (
            f"{REPAIR_SYS}\n\n"
            f"独立审稿员列出第 {chapter} 章必改项（共 {len(findings)} 条）：\n{f_json}{rev_ctx_blk}\n"
            f"请仅用 edit_file 对 `{target_path.as_posix()}` 做最小局部修订（严禁整章重写；若切片未覆盖某处，可按需局部 read_file 定位）。"
            "改完直接 finish 返回 {path, chars, gap_note, end_state}（若本次修订改变了本章末时间/伤势/物件/人员等硬状态，务必在 end_state 返回最新 1 行终态）。"
        )
        draft = await agent(
            rev_prompt,
            schema=DRAFT_SCHEMA,
            role=f"ReviewRepair v{volume}-ch{chapter}",
            model=writer_model,
        )
        rev_in = wt.estimate_tokens(rev_prompt) + 380
        rev_out = 480
        tracker.record_llm_call(writer_model, rev_in, rev_out, volume=volume, chapter=chapter)
        stripped_rev_es = prose_guards.strip_end_state_from_file(target_path) if target_path.exists() else ""
        rev_es = (draft.get("end_state") or "").strip() or stripped_rev_es
        if rev_es:
            ch_end_state = rev_es
            prose_guards.save_end_state(cfg, volume, chapter, rev_es)
        gate_ok, gate_data = run_gate()
        verdict = f"已修订（原必改 {len(findings)}）"
        tracker.log_event(f"审稿修订完成，机械门={'清零' if gate_ok else '残留'}", level="ok" if gate_ok else "warn", phase="局部修订", tokens_delta=rev_in + rev_out)
        log(f"修订后机械门：{'清零通过' if gate_ok else '仍有残留'}")

phase("6. 零 Token 台账与 v2 世界内核落盘")
tracker.set_phase(6, "6. 零耗台账落盘", role="Python 台账", model="0-token")
tracker.record_zero_op(1)
actual_chars = len("".join(
    l.strip() for l in target_path.read_text(encoding="utf-8").splitlines()
    if l.strip() and not l.startswith("#")
)) if target_path.exists() else draft["chars"]
final_stage = ("reviewed" if do_review else "gate_passed") if gate_ok else "warning"
prose_guards.save_chapter_status(cfg, volume, chapter, final_stage, gate_ok, actual_chars, target_path)
world_commit = _commit_world_ledger_chapter(cfg, volume, chapter, target_path, ch_meta, ch_end_state, actual_chars) if gate_ok else {"skipped": True, "reason": "gate_not_ok"}
if world_commit.get("ok"):
    tracker.record_zero_op(1)
    log(f"[v2世界内核] 已提交 tick={world_commit['tick']}（事件 {world_commit['committed_count']} 条｜契约={world_commit['contract_status']}）")

ledger_path = cfg.prose_dir(volume) / "写作台账.md"
ledger_path.parent.mkdir(parents=True, exist_ok=True)
if not ledger_path.exists():
    ledger_path.write_text(
        f"# 《{cfg.book.get('title', '未命名')}》第{num_to_cn(volume)}卷写作台账\n\n"
        "| 章 | 字符 | 机械门 | 审稿结论 | 必改数 | 成品路径 |\n"
        "| --- | --- | --- | --- | --- | --- |\n",
        encoding="utf-8", newline="\n",
    )
ledger_prev = ledger_path.read_text(encoding="utf-8") if ledger_path.exists() else ""
if re.search(rf"^\|\s*第{chapter}章\s*\|", ledger_prev, flags=re.M):
    log(f"台账已有 第{chapter}章 记录，跳过追加（防重复记账）")
else:
    with open(ledger_path, "a", encoding="utf-8", newline="\n") as f:
        f.write(
            f"| 第{chapter}章 | {actual_chars} | {'清零' if gate_ok else '残留'} | "
            f"{verdict.replace('|', '／')[:28]} | {len(findings)} | {target_rel} |\n"
        )
    log(f"台账已追加：{cfg.rel_posix(ledger_path)}")
tracker.update_chapter(
    volume, chapter,
    status="done" if gate_ok else "warning",
    chars=actual_chars,
    gate="清零" if gate_ok else "残留",
    verdict=verdict[:28],
    findings=len(findings),
    increment_run_completed=True,
)
tracker.finish_run(
    "completed" if gate_ok else "warning",
    f"第{num_to_cn(volume)}卷第 {chapter} 章完成（{actual_chars} 字｜机械门={'清零' if gate_ok else '残留'}｜必改 {len(findings)}）",
)

print(json.dumps({
    "volume": volume,
    "chapter": chapter,
    "path": target_rel,
    "chars": actual_chars,
    "gate_ok": gate_ok,
    "verdict": verdict,
    "findings_count": len(findings),
    "world_commit": world_commit,
    "workshop": tracker.summary_dict(),
}, ensure_ascii=False, indent=1))
