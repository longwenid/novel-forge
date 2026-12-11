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
import prose_guards  # noqa: E402
import workshop_telemetry as wt  # noqa: E402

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
WRITER_SYS = (
    "你是长篇小说正文写手。硬性纪律：\n"
    "1. 只读指派的单个章包，绝不读整卷细纲、全本守则、全本声纹手册或其他章包。\n"
    "2. 严格落实细纲「剧情」全部节拍且顺序不变；末段逐字落位「章末钩子」；严守视点限知、各人声纹与 §6 文风 DNA 及正反例锚点。\n"
    "3. 首段不得以裸日期或纯景物慢热开头；对白一律中文弯引号、一话一段不粘连、单章对话比例 ≥20% 且连续无对白 ≤650 字；单段 ≤220 字适配手机阅读；末段 ≤150 字短句断章禁泄气收尾；忌高频 AI 套话；禁用总纲说明词；字数不够不硬凑。\n"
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
    log(f"机械门第 {fix_round} 轮未过，退回写手做带行号局部 edit_file 修正")
    tracker.set_phase(3, f"3. 机械门局部修正（第 {fix_round} 轮）", role=f"Writer v{volume}-ch{chapter}", model=writer_model)
    tracker.update_chapter(volume, chapter, status="revising")
    draft = await writer(
        f"编排器机械自检未通过（第 {fix_round} 轮）：\n{issues_txt[:1500]}{ctx_block}\n"
        f"请仅用 edit_file 对 `{target_path.as_posix()}` 做最小局部修改以清零上述问题（严禁整章重写），改完立即 finish 返回 {{path, chars, gap_note, end_state}}。",
        schema=DRAFT_SCHEMA,
    )
    prose_guards.strip_end_state_from_file(target_path)
    if (draft.get("end_state") or "").strip():
        prose_guards.save_end_state(cfg, volume, chapter, draft["end_state"])
    f_in = wt.estimate_tokens(issues_txt[:1500]) + 1800
    f_out = 480
    tracker.record_llm_call(writer_model, f_in, f_out, volume=volume, chapter=chapter)
    tracker.log_event(f"机械门第 {fix_round} 轮局部修正", level="warn", phase="机械门", tokens_delta=f_in + f_out)
    gate_ok, gate_data = run_gate()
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
        tracker.set_phase(5, "5. 按审稿局部修订", role=f"Writer v{volume}-ch{chapter}", model=writer_model)
        tracker.update_chapter(volume, chapter, status="revising")
        f_json = json.dumps(findings, ensure_ascii=False)
        draft = await writer(
            f"独立审稿员列出以下必改项（共 {len(findings)} 条）：\n"
            + f_json
            + f"\n\n请仅用 edit_file 对 `{target_path.as_posix()}` 做最小局部修订（严禁整章重写），改完直接 finish 返回 {{path, chars, gap_note}}。",
            schema=DRAFT_SCHEMA,
        )
        rev_in = wt.estimate_tokens(f_json) + 2100
        rev_out = 560
        tracker.record_llm_call(writer_model, rev_in, rev_out, volume=volume, chapter=chapter)
        if target_path.exists():
            prose_guards.strip_end_state_from_file(target_path)
        gate_ok, gate_data = run_gate()
        verdict = f"已修订（原必改 {len(findings)}）"
        tracker.log_event(f"审稿修订完成，机械门={'清零' if gate_ok else '残留'}", level="ok" if gate_ok else "warn", phase="局部修订", tokens_delta=rev_in + rev_out)
        log(f"修订后机械门：{'清零通过' if gate_ok else '仍有残留'}")

del writer

phase("6. 零 Token 台账落盘")
tracker.set_phase(6, "6. 零耗台账落盘", role="Python 台账", model="0-token")
tracker.record_zero_op(1)
actual_chars = len("".join(
    l.strip() for l in target_path.read_text(encoding="utf-8").splitlines()
    if l.strip() and not l.startswith("#")
)) if target_path.exists() else draft["chars"]
final_stage = ("reviewed" if do_review else "gate_passed") if gate_ok else "warning"
prose_guards.save_chapter_status(cfg, volume, chapter, final_stage, gate_ok, actual_chars, target_path)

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
    "workshop": tracker.summary_dict(),
}, ensure_ascii=False, indent=1))
