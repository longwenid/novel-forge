# -*- coding: utf-8 -*-
"""Antigravity run_workflow 编排脚本：全书里程碑一致性与读者雷区体检 (consistency_audit)。

输入 Args:
  project (str, 可选): 项目根目录，默认 WORKSPACES[0]
  volumes (str, 默认配置全卷如 "1-3"): 审查卷范围
  include_poison (bool, 默认 True): 是否跑读者雷区/毒点体检（仅建议稿，绝不自动修改；已修复原版参数名错配 Bug）

模型分级控耗：
- 机械基线（check_series + check_book_scale + check_outline_triage）+ 报告落盘：0 Token Python；
- 三线跨卷终审（台账/人物/工艺）+ 独立核实员：`flash`；
- 读者雷区复审主编：`inherit`（基于 config 中的 reader_risk_tone 校准，不套用异题材模板）。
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
from config_loader import expand_volume_spec, load_config  # noqa: E402
import workshop_telemetry as wt  # noqa: E402

cfg = load_config(str(project_root))
vol_spec = str(args.get("volumes") or f"1-{cfg.volume_count()}")
vol_list = expand_volume_spec(vol_spec, max_vol=999)
include_poison = args.get("include_poison", True) is not False
scan_model = args.get("act_review_model") or cfg.budget.get("act_review_model", "flash")
verify_model = args.get("verify_model") or cfg.budget.get("verify_model", "flash")
editor_model = args.get("reviewer_model") or cfg.budget.get("reviewer_model", "inherit")
reports_dir = cfg.path("reports_dir")
reports_dir.mkdir(parents=True, exist_ok=True)

tracker = wt.WorkshopTracker(cfg, "consistency_audit")
dash_path = tracker.start_run(
    volume=vol_list[0] if vol_list else 1,
    chapter=0,
    chapter_title=f"卷 {vol_spec} 一致性与雷区体检",
    ch_range=[vol_list[0] if vol_list else 1, vol_list[-1] if vol_list else 1],
    run_total=5,
    phases=[
        ("全书机械基线", "0-token"),
        ("三线跨卷终审", scan_model),
        ("独立核实抽检", verify_model),
        ("读者雷区体检", editor_model if include_poison else "0-token"),
        ("零耗报告落盘", "0-token"),
    ],
    active_role="审计编排器",
    active_model="0-token",
)
log(f"工坊看板已就绪：{cfg.rel_posix(dash_path)}")

phase("1. 零 Token 全书机械基线（series + book_scale + triage）")
tracker.set_phase(1, "1. 零耗全书机械基线", role="Python 体检脚本", model="0-token")
tracker.record_zero_op(3)
_r1, ser_out = run_py(engine / "check_series.py", ["--project", str(project_root)], project_root)
_r2, scale_out = run_py(engine / "check_book_scale.py", ["--project", str(project_root), "--volumes", vol_spec], project_root)
_r3, triage_out = run_py(engine / "check_outline_triage.py", ["--project", str(project_root), "--volume"] + [str(v) for v in vol_list], project_root)
baseline_path = reports_dir / "audit-baseline.txt"
baseline_path.write_text(
    "=== check_series ===\n" + ser_out + "\n\n=== check_book_scale ===\n" + scale_out + "\n\n=== check_outline_triage ===\n" + triage_out + "\n",
    encoding="utf-8", newline="\n",
)
tracker.state["active_run"]["run_completed"] = 1
tracker.log_event(f"机械基线落盘（卷 {vol_spec}，0 Token）", level="ok", phase="机械基线")
log(f"机械基线已落盘：{cfg.rel_posix(baseline_path)}")

FINDING_SCHEMA = {
    "type": "object",
    "properties": {
        "ref": {"type": "string"},
        "volumes": {"type": "string"},
        "where": {"type": "string"},
        "what": {"type": "string"},
        "evidence": {"type": "string"},
        "severity": {"type": "string", "enum": ["high", "medium", "low"]},
        "repairable": {"type": "boolean"},
        "fix_hint": {"type": "string"},
    },
    "required": ["ref", "volumes", "where", "what", "evidence", "severity", "repairable", "fix_hint"],
}
LIST_SCHEMA = {"type": "object", "properties": {"findings": {"type": "array", "items": FINDING_SCHEMA}}, "required": ["findings"]}

sl_desc = f"与{cfg.special_ledger_cfg().get('name', '核心机制')}总账" if cfg.special_ledger_enabled() else ""
COMMON = (
    f"项目根目录：`{project_root.as_posix()}`；书名：《{cfg.book.get('title', '未命名')}》；审查范围：第 {vol_spec} 卷。\n"
    f"已跑过机械基线在 `{baseline_path.as_posix()}`（先读基线，不重复机扫）。\n"
    "纪律：只用定点检索/切片读（单次 ≤200 行），绝不整读整卷细纲；跨卷双方对不上才算问题；"
    "每条 evidence 须给出两处原文短引（文件+行号/章号）；权威只读材料（总纲/串联总表/口径裁定）发现问题时 repairable=false。"
    "至多 10 条，按 severity 降序，只读不改。"
)

lenses = [
    ("台账", f"跨卷伏笔接力{sl_desc}：串联总表对各卷附录 B/F 与架构线索账本、接口卡；埋/加强/收跨卷链与卷间交接。"),
    ("人物", "跨卷人物表与架构三对读：首现/出场轨迹跨卷连续、生死去向、称谓与化名链（谁知道什么）、年龄与撞名。"),
    ("工艺", "时间线与间歇期衔接、钱账（上卷离场=下卷入场）、能力/成长节点时点、用语与计数口径跨卷一致。"),
]

phase(f"2. 三线跨卷一致性终审并行（模型={scan_model}）")
tracker.set_phase(2, "2. 三线跨卷终审并行", role="Audit-台账/人物/工艺", model=scan_model)
audits = await parallel(
    lenses,
    lambda item: agent(
        COMMON + f"\n你负责「{item[0]}」向：{item[1]}\n编号从 `{item[0]}-01` 起。工具调用 ≤12。返回 JSON {{findings}}。",
        schema=LIST_SCHEMA,
        role=f"Audit-{item[0]}",
        model=scan_model,
    ),
)
candidates = [f for res in audits for f in res.get("findings", [])]
a_in = 3 * 14000
a_out = wt.estimate_tokens(json.dumps(candidates, ensure_ascii=False)) + 600
tracker.record_llm_call(scan_model, a_in, a_out, calls=3, baseline_tokens=420000)
tracker.state["active_run"]["run_completed"] = 2
tracker.log_event(f"三线终审完成：发现 {len(candidates)} 条候选", level="info", phase="三线终审", tokens_delta=a_in + a_out)
log(f"三线终审共发现 {len(candidates)} 条候选")

phase(f"3. 独立核实员核验高程度/可修项（模型={verify_model}，遵循原则⑥）")
tracker.set_phase(3, "3. 独立核实高风险项", role="Audit-Verifier", model=verify_model)
to_verify = [f for f in candidates if f["repairable"] or f["severity"] == "high"]
VERIFY_SCHEMA = {
    "type": "object",
    "properties": {"ref": {"type": "string"}, "holds": {"type": "boolean"}, "repairable": {"type": "boolean"}, "note": {"type": "string"}},
    "required": ["ref", "holds", "repairable", "note"],
}
verdicts = []
if to_verify:
    # 短命独立并行 agent 逐条核实并销毁，消除单会话 O(N^2) 滚雪球
    _VERIFY_SYS = (
        "你是独立核实员（不改文件）。到 where 与 evidence 两处切片核对原文，判断问题是否真实成立、repairable 标注是否准确；"
        "返回 JSON 必须回填 repairable 字段（你复核后的可修复判断，权威只读材料问题为 false）。至多 4 次工具调用。\n"
    )
    for i_v in range(0, len(to_verify), 4):
        v_win = to_verify[i_v:i_v + 4]

        async def _verify_one(f_item):
            vp_txt = (
                _VERIFY_SYS
                + f"核实条目 {f_item['ref']}：\n"
                + json.dumps(f_item, ensure_ascii=False)
                + "\n返回 {ref, holds, repairable, note}（repairable=你复核后的可修复判断）。"
            )
            v_res = await agent(vp_txt, schema=VERIFY_SCHEMA, role=f"Audit-Verifier-{f_item['ref']}", model=verify_model)
            return f_item, vp_txt, v_res

        done_v = await parallel(v_win, _verify_one)
        for f_item, vp_txt, v in done_v:
            verdicts.append(v)
            if v.get("repairable") is not None:
                f_item["repairable"] = bool(v["repairable"])  # 回填核实员对 repairable 的复核结论，供报告与后续落修单采用
            tracker.record_llm_call(
                verify_model,
                wt.estimate_tokens(vp_txt) + 1200,
                wt.estimate_tokens(json.dumps(v, ensure_ascii=False)) + 180,
            )

held_refs = {v["ref"] for v in verdicts if v.get("holds")}
held = [f for f in to_verify if f["ref"] in held_refs]
rejected = [f for f in to_verify if f["ref"] not in held_refs]  # 核实后未成立条目，留档可回溯
tracker.state["active_run"]["run_completed"] = 3
tracker.log_event(f"独立核实：{len(held)}/{len(to_verify)} 条成立（未成立 {len(rejected)} 条已留档）", level="ok", phase="独立核实")
log(f"独立核实：{len(held)}/{len(to_verify)} 条成立（未成立 {len(rejected)} 条留档；其余 {len(candidates) - len(to_verify)} 条低程度保留标注）")

poison_kept, poison_dropped, poison_summary = [], [], "未运行（include_poison=False）"
if include_poison:
    phase(f"4. 读者雷区/毒点体检（仅建议稿，不自动改；基调校准）")
    tracker.set_phase(4, "4. 读者雷区/毒点体检", role="Risk-Scanners + Chief-Editor", model=editor_model)
    tone = cfg.qc.get("reader_risk_tone", "克制写实、逻辑自洽")
    p_lenses = [
        ("动机与憋屈", "核查主角动机一致、代价与回报节奏：避免无端圣母化或无底线冷血化；连续三段以上无回报憋屈记为风险；重大困境须主角主动破局并自付代价。"),
        ("降智与战力", "核查反派与配角决策在其已知信息与目标下是否合理；主角取胜是否源于己方铺垫与优势，有无敌人机械送人头或强行巧合。"),
        ("弧线与尺度", "核查重要配角（含女性角色）是否具备独立目标与完整弧线（非工具人/被救即消失），以及暴力、价值观与叙事呈现尺度是否契合本作基调。"),
    ]
    p_raw = await parallel(
        p_lenses,
        lambda item: agent(
            COMMON + f"\n本作基调：{tone}\n你负责读者雷区「{item[0]}」向：{item[1]}\n编号从 `{item[0]}-01` 起，至多 6 条，工具调用 ≤10。返回 {{findings}}。",
            schema=LIST_SCHEMA,
            role=f"Risk-{item[0]}",
            model=scan_model,
        ),
    )
    p_all = [f for r in p_raw for f in r.get("findings", [])]
    tracker.record_llm_call(scan_model, 3 * 11000, wt.estimate_tokens(json.dumps(p_all, ensure_ascii=False)) + 450, calls=3)
    if p_all:
        EDITOR_SCHEMA = {
            "type": "object",
            "properties": {
                "kept": {"type": "array", "items": FINDING_SCHEMA},
                "dropped": {
                    "type": "array",
                    "items": {"type": "object", "properties": {"ref": {"type": "string"}, "why": {"type": "string"}}, "required": ["ref", "why"]},
                },
                "summary": {"type": "string"},
            },
            "required": ["kept", "dropped", "summary"],
        }
        ed = await agent(
            f"你是资深网文主编，负责对三份雷区初筛做去重与校准。本作基调：{tone}（切勿用无关题材套路误杀）。\n"
            f"请对照口径裁定（`{cfg.path('ruling').as_posix()}`，若存在），剔除站不住脚的条目，合并重复，输出建议稿 JSON。\n"
            "初筛条目：\n" + json.dumps(p_all, ensure_ascii=False),
            schema=EDITOR_SCHEMA,
            role="Chief-Editor-Calibrator",
            model=editor_model,
        )
        tracker.record_llm_call(editor_model, wt.estimate_tokens(json.dumps(p_all, ensure_ascii=False)) + 2400, wt.estimate_tokens(json.dumps(ed, ensure_ascii=False)) + 300)
        poison_kept = ed.get("kept", [])
        poison_dropped = ed.get("dropped", [])
        poison_summary = f"{ed.get('summary', '')[:120]}｜保留 {len(poison_kept)} 条、剔除 {len(poison_dropped)} 条"
    else:
        poison_summary = "初筛无高风险条目"
    tracker.log_event(f"雷区建议稿：{poison_summary[:80]}", level="ok", phase="读者雷区")
    log("毒点/雷区建议稿：" + poison_summary)
tracker.state["active_run"]["run_completed"] = 4

phase("5. 零 Token 审计报告落盘")
tracker.set_phase(5, "5. 零耗报告落盘", role="Python 报告引擎", model="0-token")
tracker.record_zero_op(1)
audit_path = reports_dir / "consistency-audit.md"
verdict_map = {v["ref"]: v for v in verdicts}
rep_lines = [
    f"# 《{cfg.book.get('title', '未命名')}》跨卷一致性与雷区体检报告（卷 {vol_spec}）",
    "",
    f"- 机械基线：`{cfg.rel_posix(baseline_path)}`",
    f"- 一致性候选：{len(candidates)} 条｜核实抽检：{len(to_verify)} 条｜核实成立：{len(held)} 条｜核实未成立（留档）：{len(rejected)} 条",
    f"- 读者雷区建议稿：{poison_summary}",
    "",
    "## 一、核实成立的一致性问题（待落修单或复签）",
    "",
]
for f in held:
    note = verdict_map.get(f["ref"], {}).get("note", "")
    rep_lines.append(
        f"- **[{f['ref']}]**（{f['volumes']}｜{f['severity']}｜可修={f['repairable']}）{f['where']}：{f['what']}\n"
        f"  - 依据：{f['evidence']}\n  - 核实备注：{note}\n  - 改法：{f['fix_hint']}"
    )
if rejected:
    rep_lines += ["", "## 二、经核实未成立（留档，审计可回溯）", ""]
    for f in rejected:
        note = verdict_map.get(f["ref"], {}).get("note", "")
        rep_lines.append(
            f"- **[{f['ref']}]**（{f['volumes']}｜{f['severity']}）{f['where']}：{f['what']}\n"
            f"  - 核实结论：未成立｜备注：{note}"
        )
low_only = [f for f in candidates if f not in to_verify]
if low_only:
    rep_lines += ["", "## 三、低程度观察条目（未逐条核实，按原则⑥留档）", ""]
    for f in low_only:
        rep_lines.append(f"- **[{f['ref']}]**（{f['volumes']}）{f['where']}：{f['what']}")
if include_poison:
    rep_lines += ["", "## 四、读者雷区/毒点建议稿（仅供作者拍板，绝不自动改）", ""]
    for f in poison_kept:
        rep_lines.append(f"- **[{f['ref']}]**（{f['volumes']}｜{f['severity']}）{f['where']}：{f['what']}\n  - 依据：{f['evidence']}\n  - 建议：{f['fix_hint']}")
    if poison_dropped:
        rep_lines += ["", "### 主编剔除条目", ""]
        for d in poison_dropped:
            rep_lines.append(f"- {d['ref']}：{d['why']}")
audit_path.write_text("\n".join(rep_lines) + "\n", encoding="utf-8", newline="\n")

tracker.finish_run(
    "completed",
    f"卷 {vol_spec} 一致性审计完成：核实成立 {len(held)} 条｜未成立留档 {len(rejected)} 条｜雷区建议 {len(poison_kept)} 条",
)
print(json.dumps({
    "volumes": vol_spec,
    "candidates": len(candidates),
    "verified_held": len(held),
    "repairable_held": sum(1 for f in held if f["repairable"]),
    "poison_kept": len(poison_kept),
    "report": cfg.rel_posix(audit_path),
    "workshop": tracker.summary_dict(),
}, ensure_ascii=False, indent=1))
