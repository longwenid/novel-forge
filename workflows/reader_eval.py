# -*- coding: utf-8 -*-
"""Antigravity run_workflow 标准编排：全书分卷商业读者四维体验评分 (reader_eval)。

按 novel.config.json 配置的卷数，自动抽取每卷开篇/中段/高潮/尾声锚点章，并行调用独立评审员
以真实付费读者视角给出：
  1. 情节趣味度评分（fun_score, 0–10）
  2. 整体节奏评分（pacing_score, 0–10）
  3. 追读意愿评分（retention_score, 0–10）
  4. 综合评分、最高光钩子章、最大弃书高危区、其他隐蔽问题排查（台账入侵/三件套复读/主角冷感/平台高敏词等）

输入 Args:
  project (str, 可选)    : 项目根目录，默认 WORKSPACES[0]
  volumes (str, 可选)    : 卷范围如 "1-4"（默认全卷）
  model (str, 默认 flash): 分卷评审模型
  samples_per_vol (int, 默认 6): 每卷抽样锚点章数
"""
import json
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


project_root = Path(args.get("project") or (WORKSPACES[0] if WORKSPACES else ".")).resolve()
engine = locate_engine(project_root, args.get("engine_dir"))
sys.path.insert(0, str(engine))
from config_loader import expand_volume_spec, load_config, num_to_cn  # noqa: E402
import ctx_prose_review  # noqa: E402
import workshop_telemetry as wt  # noqa: E402

cfg = load_config(str(project_root))
# 卷参数契约：expand_volume_spec(spec, max_vol) 第二参为卷数上界；不传卷时默认按配置卷数展开全部卷
vol_list = expand_volume_spec(str(args.get("volumes") or f"1-{cfg.volume_count()}"), max_vol=cfg.volume_count())
eval_model = args.get("model") or cfg.budget.get("act_review_model", "flash")
k_samples = max(3, int(args.get("samples_per_vol", 6)))

book_title = str((cfg.book or {}).get("title") or "未命名长篇")
genre = str((cfg.qc or {}).get("genre") or "通用长篇")
audience = str((cfg.qc or {}).get("target_audience") or "核心目标读者")
selling = str((cfg.qc or {}).get("core_selling_points") or "剧情张力与人物弧光")

tracker = wt.WorkshopTracker(cfg, "reader_eval")
dash_path = tracker.start_run(
    volume=vol_list[0] if vol_list else 1,
    chapter=0,
    chapter_title=f"《{book_title}》商业读者四维体验评分",
    ch_range=[1, len(vol_list)],
    run_total=len(vol_list),
    phases=[
        ("分卷锚点抽样", "0-token"),
        ("商业读者四维并行评审", eval_model),
        ("评分矩阵落盘", "0-token"),
    ],
    active_role="读者体验总评",
    active_model=eval_model,
)
log(f"工坊看板已就绪：{cfg.rel_posix(dash_path)}")

phase("1. 0-Token 分卷锚点抽样")
tracker.set_phase(1, "1. 分卷锚点抽样", role="抽样器", model="0-token")

vol_tasks = []
for v in vol_list:
    pdir = cfg.prose_dir(v)
    scanned = ctx_prose_review.scan_prose_dir(pdir)
    chs = sorted(scanned.keys())
    if not chs:
        continue
    # 等距 + 首尾锁定抽样（开篇前2章 + 中段均匀 + 高潮/尾声末2章）
    if len(chs) <= k_samples:
        picked = chs
    else:
        idxs = {0, 1, len(chs) - 2, len(chs) - 1}
        mid_need = k_samples - len(idxs)
        for j in range(1, mid_need + 1):
            idxs.add(int(round(j * (len(chs) - 1) / (mid_need + 1))))
        picked = [chs[i] for i in sorted(idxs)]
    vol_tasks.append({
        "vol": v,
        "vcn": num_to_cn(v),
        "lo": chs[0],
        "hi": chs[-1],
        "count": len(chs),
        "samples": [str(scanned[c]) for c in picked],
    })

tracker.record_zero_op(len(vol_tasks))

phase(f"2. 分卷商业读者四维并行评审（共 {len(vol_tasks)} 卷，模型={eval_model}）")
tracker.set_phase(2, "2. 商业读者四维评审", role="资深读者/主编", model=eval_model)

schema = {
    "type": "object",
    "properties": {
        "volume": {"type": "integer"},
        "fun_score": {"type": "number"},
        "pacing_score": {"type": "number"},
        "retention_score": {"type": "number"},
        "overall_score": {"type": "number"},
        "fun_verdict": {"type": "string"},
        "pacing_verdict": {"type": "string"},
        "retention_verdict": {"type": "string"},
        "top_hook_chapter": {"type": "string"},
        "biggest_drop_risk": {"type": "string"},
        "other_issues": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "volume", "fun_score", "pacing_score", "retention_score", "overall_score",
        "fun_verdict", "pacing_verdict", "retention_verdict",
        "top_hook_chapter", "biggest_drop_risk", "other_issues",
    ],
}

def make_reviewer(item):
    slist = "\n".join(f"- {p}" for p in item["samples"])
    prompt = f"""你是资深网文/出版主编兼付费老书虫，现在独立评审《{book_title}》第{item['vcn']}卷（第{item['lo']}—{item['hi']}章，共{item['count']}章）。
- 题材：{genre}｜目标读者：{audience}｜核心卖点：{selling}

请用 read_file 抽读本卷以下核心锚点章（每章读前 120 行或关键段即可）：
{slist}

请严格按真实付费读者体验打分（0–10 分，保留 1 位小数，7.5=良草、8.0=精品、8.5=强推爆款，严禁虚高）：
1. **fun_score & fun_verdict（情节趣味度）**：核心卖点够不够新颖？智斗/反转有没有惊喜？有无套路复读？
2. **pacing_score & pacing_verdict（整体节奏）**：开篇切入脆不脆？高潮前蓄力是否拖沓？卷末收尾有无泄气？
3. **retention_score & retention_verdict（追读意愿）**：黄金开篇转化率、章末钩子牵引力与最大弃书高危区。
4. **other_issues（隐蔽问题排查，2–4 条）**：重点关注后台台账/家当报菜名入侵正文、标志物动作宏复读、主角冷感过重、专业术语门槛与平台合规风险。

完成后调用 finish 返回结构化 JSON（返回 JSON 中的 volume 字段仅作占位，实际卷号以编排器按任务分配的为准并自动回填覆盖）。
"""
    res = agent(prompt=prompt, schema=schema, role=f"读者体验评审-V{item['vol']}", model=eval_model)
    # 编排器按任务回填卷号，不信任模型自填，防止全书评分矩阵静默串卷（与顺序无关，直接取本任务分配的卷号）
    res["volume"] = item["vol"]
    return res

results = await parallel(vol_tasks, make_reviewer) if vol_tasks else []
results.sort(key=lambda r: r["volume"])

phase("3. 0-Token 评分矩阵与总报告落盘")
tracker.set_phase(3, "3. 评分矩阵落盘", role="汇总引擎", model="0-token")

reports_dir = cfg.path("reports_dir")
reports_dir.mkdir(parents=True, exist_ok=True)
jpath = reports_dir / "reader-experience-eval.json"
mpath = reports_dir / "reader-experience-eval.md"
jpath.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

avg_fun = round(sum(r["fun_score"] for r in results) / len(results), 2) if results else 0.0
avg_pac = round(sum(r["pacing_score"] for r in results) / len(results), 2) if results else 0.0
avg_ret = round(sum(r["retention_score"] for r in results) / len(results), 2) if results else 0.0
avg_all = round(sum(r["overall_score"] for r in results) / len(results), 2) if results else 0.0

md = [
    f"# 《{book_title}》商业读者四维体验评分报告",
    "",
    f"- 全书均分：趣味度 **{avg_fun}** ｜ 节奏 **{avg_pac}** ｜ 追读意愿 **{avg_ret}** ｜ 综合 **{avg_all}**",
    "",
    "| 卷次 | 趣味度 | 节奏 | 追读意愿 | 综合 | 最高光钩子章 | 最大弃书高危区 |",
    "| :---: | :---: | :---: | :---: | :---: | :--- | :--- |",
]
for r in results:
    md.append(
        f"| 第{num_to_cn(r['volume'])}卷 | {r['fun_score']} | {r['pacing_score']} | {r['retention_score']} | **{r['overall_score']}** | {r['top_hook_chapter']} | {r['biggest_drop_risk'][:60]} |"
    )
for r in results:
    md += [
        "",
        f"## 第{num_to_cn(r['volume'])}卷详细诊断（综合 {r['overall_score']}）",
        f"- **情节趣味度（{r['fun_score']}）**：{r['fun_verdict']}",
        f"- **整体节奏（{r['pacing_score']}）**：{r['pacing_verdict']}",
        f"- **追读意愿（{r['retention_score']}）**：{r['retention_verdict']}",
        "- **其他隐蔽问题排查**：",
    ]
    for oi in r["other_issues"]:
        md.append(f"  - {oi}")

mpath.write_text("\n".join(md) + "\n", encoding="utf-8", newline="\n")
tracker.finish_run(status="completed", summary=f"读者四维均分：趣味 {avg_fun} / 节奏 {avg_pac} / 追读 {avg_ret} / 综合 {avg_all}")
log(f"评分报告已落盘：{cfg.rel_posix(mpath)}")
print(json.dumps({
    "ok": True,
    "volumes_evaluated": len(results),
    "avg_fun": avg_fun,
    "avg_pacing": avg_pac,
    "avg_retention": avg_ret,
    "avg_overall": avg_all,
    "report_md": cfg.rel_posix(mpath),
    "report_json": cfg.rel_posix(jpath),
}, ensure_ascii=False, indent=1))
