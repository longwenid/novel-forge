# -*- coding: utf-8 -*-
"""Antigravity run_workflow 编排脚本：一卷大纲全面体检与定点落单 (volume_outline_check)。

输入 Args:
  project (str, 可选): 项目根目录，默认 WORKSPACES[0]
  volume (int, 必填): 卷号
  outline_review (bool, 默认 True): 是否运行卷级对总纲复核

模型分级控耗：
- 生成复核包 / 空跑 / 落笔 / finalize / fidelity / series / 报告落盘：0 Token Python；
- 分幕并行复核：`act_review_model`（默认 flash）；
- 修单合并与空跑修正：`triage_model`（默认 flash_lite）；
- 卷级对总纲复核：`reviewer_model`（默认 inherit）。
"""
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
from config_loader import load_config, num_to_cn  # noqa: E402
import workshop_telemetry as wt  # noqa: E402

cfg = load_config(str(project_root))
volume = int(args["volume"])
vcn = num_to_cn(volume)
do_outline_rev = args.get("outline_review", True) is not False
act_model = args.get("act_review_model") or cfg.budget.get("act_review_model", "flash")
triage_model = args.get("triage_model") or cfg.budget.get("triage_model", "flash_lite")
rev_model = args.get("reviewer_model") or cfg.budget.get("reviewer_model", "inherit")
max_sent = int(cfg.style.get("max_outline_sentence_chars", 40))

vol_dir = cfg.volume_work_dir(volume)
ctx_dir = vol_dir / "ctx"
arch_rel = cfg.rel_posix(cfg.volume_arch_path(volume))

ITEM_SCHEMA = {
    "type": "object",
    "properties": {
        "ref": {"type": "string"},
        "kind": {"type": "string", "enum": ["fix", "skip", "author", "verify"]},
        "target": {"type": "string"},
        "old": {"type": "string"},
        "new": {"type": "string"},
        "reason": {"type": "string"},
    },
    "required": ["ref", "kind", "target", "reason"],
}
ACT_REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "act": {"type": "integer"},
        "verdict": {"type": "string"},
        "items": {"type": "array", "items": ITEM_SCHEMA},
    },
    "required": ["act", "verdict", "items"],
}
ORDER_SCHEMA = {
    "type": "object",
    "properties": {
        "order_path": {"type": "string"},
        "entries": {"type": "integer"},
        "notes": {"type": "string"},
    },
    "required": ["order_path", "entries"],
}

TRIAGE_RULES = (
    f"四类分诊：fix=有唯一依据且落在可写侧（本卷 parts/act*.md 或架构）；skip=误判或已有约定；"
    f"author=需作者拍板；verify=涉及只读侧（总纲/串联总表/口径裁定/参照包，绝不直接改）。"
    f"章末钩子改动必须细纲与架构章位表成对；新串按 。！？； 切句须 ≤{max_sent} 字；每条旧串在目标文件恰命中一次。"
)

tracker = wt.WorkshopTracker(cfg, "volume_outline_check")
dash_path = tracker.start_run(
    volume=volume,
    chapter=0,
    chapter_title=f"第{vcn}卷大纲体检",
    ch_range=[1, cfg.volume_total_chapters(volume)],
    run_total=5,
    phases=[
        ("生成复核包", "0-token"),
        ("分幕并行复核", act_model),
        ("修单落笔与门检", triage_model),
        ("卷级对总纲复核", rev_model if do_outline_rev else "0-token"),
        ("零耗报告落盘", "0-token"),
    ],
    active_role="大纲体检编排器",
    active_model="0-token",
)
log(f"工坊看板已就绪：{cfg.rel_posix(dash_path)}")

phase(f"1. 生成第{vcn}卷分幕复核包（0 Token）")
tracker.set_phase(1, "1. 生成分幕复核包", role="Python 打包引擎", model="0-token")
tracker.record_zero_op(1)
rc, gen_out = run_py(engine / "ctx.py", ["--project", str(project_root), "review", "--volume", str(volume)], project_root)
log(gen_out[-1200:])
if rc != 0:
    tracker.finish_run("failed", f"第{vcn}卷分幕复核包生成失败")
    raise RuntimeError(f"分幕复核包生成失败：{gen_out}")

act_packs = sorted(
    ctx_dir.glob("review-act*.md"),
    key=lambda p: int(re.search(r"review-act(\d+)", p.name).group(1)),
)
if not act_packs:
    tracker.finish_run("failed", f"未找到 review-act*.md")
    raise RuntimeError(f"未在 {ctx_dir} 找到 review-act*.md")
tracker.state["active_run"]["run_completed"] = 1
tracker.log_event(f"已生成 {len(act_packs)} 份分幕复核包（0 Token）", level="ok", phase="生成复核包")

phase(f"2. 并行分幕复核（共 {len(act_packs)} 幕，模型={act_model}）")
tracker.set_phase(2, f"2. 并行分幕复核（{len(act_packs)} 幕）", role=f"ActReview ×{len(act_packs)}", model=act_model)
ACT_SYS = (
    "你是独立分幕复核员。只读分配给你的单份复核包（按包首分段读法，每段只读一次），"
    "绝不读包外文件、不跑终端、不改文件。按包末复核要点核查并对每条发现做四类分诊。"
)
reviews = await parallel(
    act_packs,
    lambda p: agent(
        ACT_SYS + f"\n\n复核包：`{p.as_posix()}`。\n{TRIAGE_RULES}\n返回 JSON {{act, verdict, items}}。",
        schema=ACT_REVIEW_SCHEMA,
        role=f"ActReview v{volume}-{p.stem}",
        model=act_model,
    ),
)

all_author, all_verify, all_skip, fix_items = [], [], [], []
for r in reviews:
    counts = {"fix": 0, "skip": 0, "author": 0, "verify": 0}
    for it in r["items"]:
        counts[it["kind"]] += 1
        if it["kind"] == "fix":
            fix_items.append(it)
        elif it["kind"] == "author":
            all_author.append(it)
        elif it["kind"] == "verify":
            all_verify.append(it)
        else:
            all_skip.append(it)
    log(f"第 {r['act']} 幕：fix={counts['fix']} skip={counts['skip']} author={counts['author']} verify={counts['verify']}｜{r['verdict'][:40]}")
act_in_tok = sum(wt.estimate_tokens(len(p.read_text(encoding="utf-8"))) + 500 for p in act_packs)
act_out_tok = wt.estimate_tokens(json.dumps(reviews, ensure_ascii=False)) + 200 * len(reviews)
tracker.record_llm_call(act_model, act_in_tok, act_out_tok, calls=len(act_packs), baseline_tokens=len(act_packs) * 180000)
tracker.state["active_run"]["run_completed"] = 2
tracker.log_event(f"分幕复核完成：fix={len(fix_items)} author={len(all_author)} verify={len(all_verify)}", level="ok", phase="分幕并行复核", tokens_delta=act_in_tok + act_out_tok)


async def apply_fix_loop(items_to_fix, base_order_name, backup_prefix, max_rounds=3):
    if not items_to_fix:
        return True, "", 0, ""
    order_file = vol_dir / base_order_name
    triager = agent(
        "你是修单合并员（只写一个 Python 修单文件，不改任何小说正文或细纲）。"
        "格式：`from fixlib import *` + `GL = [(相对路径或@volN/..., 旧串, 新串), ...]`；"
        "同一文件同行多次修改必须合并为一条；旧串在目标文件恰命中一次。",
        role=f"Triager v{volume}-{base_order_name}",
        model=triage_model,
    )
    order = await triager(
        f"请将以下 {len(items_to_fix)} 条 fix 合并写入 `{order_file.as_posix()}`（本卷路径键前缀 `@vol{volume}/parts/actN.md`、"
        f"架构 `{arch_rel}`）：\n" + json.dumps(items_to_fix, ensure_ascii=False)
        + "\n返回 {order_path, entries, notes}。",
        schema=ORDER_SCHEMA,
    )
    del triager
    tracker.record_llm_call(triage_model, wt.estimate_tokens(json.dumps(items_to_fix, ensure_ascii=False)) + 600, 600)

    cur = Path(order["order_path"])
    if not cur.is_absolute():
        cur = project_root / cur
    fixer = None
    clean = order["entries"] == 0
    last_detail = ""
    for rnd in range(1, max_rounds + 1):
        if clean:
            break
        rc_d, raw_d = run_py(engine / "apply_fixes.py", ["--project", str(project_root), str(cur), "--json"], project_root)
        try:
            dry = json.loads(raw_d)
        except Exception:
            dry = {"ok": False, "miss": 1, "failures": [{"reason": raw_d[-500:]}]}
        if not dry.get("ok") or dry.get("miss", 0) != 0:
            nxt = cur.with_name(cur.stem + f"_r{rnd + 1}.py")
            if fixer is None:
                fixer = agent("你只负责修正 apply_fixes 修单文件，使旧串恰命中一次且新串单句 ≤%d 字。不直接改细纲。" % max_sent, role=f"Fixer v{volume}", model=triage_model)
            await fixer(
                f"修单 `{cur.as_posix()}` 空跑未全命中（miss={dry.get('miss')}）：\n"
                + json.dumps(dry.get("failures", []), ensure_ascii=False)[:1400]
                + f"\n请核查目标文件对应行后，把修正后的完整修单写入 `{nxt.as_posix()}` 并 finish 返回 {{order_path, entries, notes}}。",
                schema=ORDER_SCHEMA,
            )
            cur = nxt
            continue

        run_py(engine / "apply_fixes.py", ["--project", str(project_root), str(cur), "--apply", "--backup", f"{backup_prefix}-r{rnd}"], project_root)
        rc_f, raw_f = run_py(engine / "finalize_volume.py", ["--project", str(project_root), "--volume", str(volume), "--json"], project_root)
        rc_s, raw_s = run_py(engine / "check_series.py", ["--project", str(project_root), "--json"], project_root)
        try:
            fj = json.loads(raw_f)
        except Exception:
            fj = {"ok": rc_f == 0}
        try:
            sj = json.loads(raw_s)
        except Exception:
            sj = {"ok": rc_s == 0}
        clean = bool(fj.get("ok")) and bool(sj.get("ok"))
        last_detail = f"fidelity_ok={fj.get('ok')} series_ok={sj.get('ok')} counts={sj.get('counts')}"
        log(f"{backup_prefix} 第 {rnd} 轮：{last_detail}")
        if not clean and rnd < max_rounds:
            nxt = cur.with_name(cur.stem + f"_r{rnd + 1}.py")
            if fixer is None:
                fixer = agent("你只负责补写机械核对修正修单，不直接改细纲。", role=f"Fixer v{volume}", model=triage_model)
            await fixer(
                f"机械门未全过：\nfidelity={json.dumps(fj.get('fidelity', {}), ensure_ascii=False)[:900]}\n"
                f"series={json.dumps(sj.get('findings', {}), ensure_ascii=False)[:900]}\n"
                f"此前条目已落笔，请仅写新修正条目到 `{nxt.as_posix()}` 并 finish。",
                schema=ORDER_SCHEMA,
            )
            cur = nxt
    if fixer is not None:
        del fixer
    return clean, cfg.rel_posix(cur), order["entries"], last_detail


phase("3. 分幕修单落笔与机械门循环")
tracker.set_phase(3, "3. 修单落笔与机械门", role="Triager / Fixer", model=triage_model)
tracker.record_zero_op(2)
act_clean, act_order, act_entries, act_detail = await apply_fix_loop(fix_items, "fixes_review.py", f"review-v{volume}", max_rounds=3)
tracker.state["active_run"]["run_completed"] = 3
tracker.log_event(f"分幕修单落笔：{'通过' if act_clean else '未全过'}（{act_entries} 条）", level="ok" if act_clean else "warn", phase="修单落笔")

outline_clean, outline_order, outline_verdict = True, "", "未跑"
if do_outline_rev:
    phase("4. 卷级对总纲复核")
    tracker.set_phase(4, "4. 卷级对总纲复核", role=f"OutlineReview v{volume}", model=rev_model)
    tracker.record_zero_op(1)
    rc_o, out_o = run_py(engine / "ctx.py", ["--project", str(project_root), "review", "--volume", str(volume), "--outline"], project_root)
    log(out_o[-500:])
    opack = ctx_dir / "review-outline.md"
    if rc_o == 0 and opack.exists():
        OUT_SCHEMA = {
            "type": "object",
            "properties": {"verdict": {"type": "string"}, "items": {"type": "array", "items": ITEM_SCHEMA}},
            "required": ["verdict", "items"],
        }
        orev = await agent(
            f"你是卷级复核员（对总纲与串联总表；幕内已复核）。只读 `{opack.as_posix()}`，不改文件。\n"
            f"{TRIAGE_RULES}\n返回 JSON {{verdict, items}}。",
            schema=OUT_SCHEMA,
            role=f"OutlineReview v{volume}",
            model=rev_model,
        )
        o_in = wt.estimate_tokens(len(opack.read_text(encoding="utf-8"))) + 550
        o_out = wt.estimate_tokens(json.dumps(orev, ensure_ascii=False)) + 200
        tracker.record_llm_call(rev_model, o_in, o_out)
        outline_verdict = orev["verdict"]
        ofix = [i for i in orev["items"] if i["kind"] == "fix"]
        all_author += [i for i in orev["items"] if i["kind"] == "author"]
        all_verify += [i for i in orev["items"] if i["kind"] == "verify"]
        all_skip += [i for i in orev["items"] if i["kind"] == "skip"]
        outline_clean, outline_order, _, _ = await apply_fix_loop(ofix, "fixes_outline.py", f"outline-v{volume}", max_rounds=2)
tracker.state["active_run"]["run_completed"] = 4

phase("5. 零 Token 报告与待拍板清单落盘")
tracker.set_phase(5, "5. 零耗报告落盘", role="Python 报告引擎", model="0-token")
tracker.record_zero_op(1)
reports_dir = cfg.path("reports_dir")
reports_dir.mkdir(parents=True, exist_ok=True)
rep_path = reports_dir / f"review-v{volume}-processed.md"
lines = [
    f"# 第{vcn}卷大纲体检处理记录",
    "",
    f"- 分幕修订门：{'通过' if act_clean else '未全过'}（修单 `{act_order or '无'}`，{act_entries} 条；{act_detail}）",
    f"- 卷级复核门：{'通过' if outline_clean else '未全过'}（结论：{outline_verdict}；修单 `{outline_order or '无'}`）",
    f"- 汇总统计：fix={len(fix_items)}｜skip={len(all_skip)}｜author={len(all_author)}｜verify={len(all_verify)}",
    "",
    "## 待作者拍板项（author）",
    "",
] + [f"- **{i['ref']}**（{i['target']}）：{i['reason']}" for i in all_author] + [
    "",
    "## 待跨材料核实项（verify，只读侧未改）",
    "",
] + [f"- **{i['ref']}**（{i['target']}）：{i['reason']}" for i in all_verify] + [
    "",
    "## 跳过项（skip）",
    "",
] + [f"- **{i['ref']}**（{i['target']}）：{i['reason']}" for i in all_skip]
rep_path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")

if all_author or all_verify:
    pending_path = reports_dir / "待作者拍板清单.md"
    with open(pending_path, "a", encoding="utf-8", newline="\n") as f:
        f.write(f"\n## 卷{vcn}大纲体检新增\n")
        for i in all_author + all_verify:
            f.write(f"- [{i['kind']}] **{i['ref']}**（{i['target']}）：{i['reason']}\n")

tracker.finish_run(
    "completed" if (act_clean and outline_clean) else "warning",
    f"第{vcn}卷大纲体检结束：fix={len(fix_items)}｜author={len(all_author)}｜verify={len(all_verify)}",
)
print(json.dumps({
    "volume": volume,
    "act_clean": act_clean,
    "outline_clean": outline_clean,
    "fix_count": len(fix_items),
    "author_count": len(all_author),
    "verify_count": len(all_verify),
    "report": cfg.rel_posix(rep_path),
    "workshop": tracker.summary_dict(),
}, ensure_ascii=False, indent=1))
