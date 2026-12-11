# -*- coding: utf-8 -*-
"""Antigravity run_workflow 标准编排：全本短章有机补齐与高频 AI 句式并行清洗 (length_deai_polish)。

工作流严格按互斥分组、局部微创原则执行（不动章号、不改标题、不整章重写）：
  1. 0-Token 扫描全本，将待处理章节拆分为完全互斥的两组：
     - short_chapters：正文非空字数 < min_chars 的短章（有机扩写至 min_chars + target_buffer 以上，并同步清除本章 AI 句式）；
     - ai_only_chapters：字数已达标但命中高频 AI 常用句式的章节（仅做局部微创改句）。
  2. Phase 1：按卷内分批并发（默认每组 9 章、并发 6 组）执行短章有机扩写与同步去 AI 句式。
  3. Phase 2：按卷内分批并发（默认每组 18 章、并发 6 组）执行长章局部去 AI 句式。
  4. Phase 3：自动运行 0-Token 复检，输出最终字数底线达标率与 AI 句式残留统计。

输入 Args:
  project (str, 可选)          : 项目根目录，默认 WORKSPACES[0]
  volumes (str, 可选)          : 卷范围如 "1-4"（默认全卷）
  min_chars (int, 可选)        : 单章最小非空字数门槛（默认取 novel.config.json 的 style.prose_chars_min）
  target_buffer (int, 默认 120): 扩写安全冗余字数，防止卡在门槛边缘
  chunk_short (int, 默认 9)    : 每个短章扩写子代理负责的章节数
  chunk_ai (int, 默认 18)      : 每个纯去 AI 子代理负责的章节数
  concurrency (int, 默认 6)    : 单批最大并行子代理数
  model (str, 默认 flash)      : 精修子代理模型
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
from config_loader import load_config, num_to_cn  # noqa: E402
import manuscript_qc as mqc  # noqa: E402
import workshop_telemetry as wt  # noqa: E402

cfg = load_config(str(project_root))
volumes_spec = args.get("volumes")
min_chars = args.get("min_chars")
target_buffer = int(args.get("target_buffer", 120))
chunk_short = max(1, int(args.get("chunk_short", 9)))
chunk_ai = max(1, int(args.get("chunk_ai", 18)))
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
for v_key, bucket in sorted(plan["volumes"].items(), key=lambda kv: kv[1]["volume"]):
    v_num = bucket["volume"]
    v_label = f"第{num_to_cn(v_num)}卷"
    s_items = bucket["short_chapters"]
    for idx in range(0, len(s_items), chunk_short):
        short_jobs.append({
            "role": f"{v_label}短章扩写组{idx // chunk_short + 1}",
            "vol_label": v_label,
            "items": s_items[idx:idx + chunk_short],
        })
    a_items = bucket["ai_only_chapters"]
    for idx in range(0, len(a_items), chunk_ai):
        ai_jobs.append({
            "role": f"{v_label}去AI句式组{idx // chunk_ai + 1}",
            "vol_label": v_label,
            "items": a_items[idx:idx + chunk_ai],
        })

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
        ("0-Token 终检复验", "0-token"),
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
        abs_path = str((project_root / it["file"]).resolve())
        line = (
            f"- 第{it['chapter']}章 | 文件：{abs_path} | 当前非空字数：{it['chars']} "
            f"| 至少净增：{it['need']}字（改后务必达 {it['target_min']} 字以上）"
        )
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
5. **不可改动**：首行 `# 第K章 章名`、剧情走向、时间线、设定数值与人物生死；保持中文全角标点与成对弯引号 `“”`。
6. 全部改完后调用 finish 返回 JSON 结果。"""
    return agent(prompt=prompt, schema=schema, role=j["role"], model=edit_model)


def make_ai_worker(j):
    lines = []
    for it in j["items"]:
        abs_path = str((project_root / it["file"]).resolve())
        ai_desc = "；".join(f"L{h['line']}[{h['type']}]「{h['snippet']}」" for h in it["ai_hits"])
        lines.append(f"- 第{it['chapter']}章 | 文件：{abs_path}\n  命中：{ai_desc}")
    chapters_block = "\n".join(lines)
    prompt = f"""你负责《{title}》{j['vol_label']}的精准去 AI 句式局部微创精修（共 {len(j['items'])} 章，字数已达标，只需微创改句）。

待处理章节及精确命中行：
{chapters_block}

{DEAI_RULES}

【局部微创要求】
1. 逐章用 read_file 查看命中行所在段落，再用 edit_file 精准改写对应句子，不改动无关段落。
2. 若顺眼发现同段内其他明显否定转折 AI 腔，一并自然改写。
3. 严禁缩短字数导致章节跌破 {plan['min_chars']} 字；严禁改动首行标题、剧情事实、设定数值与人名；保持全角中文标点与成对弯引号 `“”`。
4. 全部改完后调用 finish 返回 JSON 结果。"""
    return agent(prompt=prompt, schema=schema, role=j["role"], model=edit_model)


short_results = []
if short_jobs:
    tracker.set_phase(2, f"2. 短章有机扩写（{plan['short_count']} 章 / {len(short_jobs)} 组）", role="短章扩写组", model=edit_model)
    phase(f"阶段一：并行扩写 {plan['short_count']} 个短章（共 {len(short_jobs)} 组，并发 {concurrency}）")
    for i in range(0, len(short_jobs), concurrency):
        res = await parallel(short_jobs[i:i + concurrency], make_short_worker)
        short_results.extend(res)
        tracker.state["active_run"]["run_completed"] = int(tracker.state["active_run"].get("run_completed", 0)) + len(res)
        for r in res:
            log(f"[{r['role']}] 完成 {r['edited_count']} 章：{r['summary']}")
        tracker.flush(render_html=False)
else:
    tracker.set_phase(2, "2. 短章有机扩写（无低于门槛短章，跳过）", role="精修编排器", model="0-token")

ai_results = []
if ai_jobs:
    tracker.set_phase(3, f"3. 长章精准去AI句式（{plan['ai_only_count']} 章 / {len(ai_jobs)} 组）", role="去AI句式组", model=edit_model)
    phase(f"阶段二：并行清洗 {plan['ai_only_count']} 个长章的 AI 句式（共 {len(ai_jobs)} 组，并发 {concurrency}）")
    for i in range(0, len(ai_jobs), concurrency):
        res = await parallel(ai_jobs[i:i + concurrency], make_ai_worker)
        ai_results.extend(res)
        tracker.state["active_run"]["run_completed"] = int(tracker.state["active_run"].get("run_completed", 0)) + len(res)
        for r in res:
            log(f"[{r['role']}] 完成 {r['edited_count']} 章：{r['summary']}")
        tracker.flush(render_html=False)
else:
    tracker.set_phase(3, "3. 长章精准去AI句式（无长章 AI 句式命中，跳过）", role="精修编排器", model="0-token")

tracker.set_phase(4, "4. 0-Token 终检复验", role="Python 复检引擎", model="0-token")
after_plan = mqc.build_length_deai_plan(
    cfg,
    volumes=volumes_spec,
    min_chars=min_chars,
    target_buffer=target_buffer,
)
tracker.record_zero_op(1)
tracker.log_event(
    f"0-Token 复检：剩余短章 {after_plan['short_count']}｜剩余AI句式 {after_plan['ai_hit_count']} 处",
    level="ok" if (after_plan["short_count"] == 0 and after_plan["ai_hit_count"] == 0) else "warn",
    phase="终检复验",
)
tracker.finish_run(
    status="completed" if (after_plan["short_count"] == 0 and after_plan["ai_hit_count"] == 0) else "warning",
    summary=(
        f"短章 {plan['short_count']}→{after_plan['short_count']}｜"
        f"AI句式 {plan['ai_hit_count']}→{after_plan['ai_hit_count']}"
    ),
)
print(
    json.dumps(
        {
            "before": {"short_count": plan["short_count"], "ai_hit_count": plan["ai_hit_count"]},
            "after": {"short_count": after_plan["short_count"], "ai_hit_count": after_plan["ai_hit_count"]},
            "short_groups": len(short_results),
            "ai_groups": len(ai_results),
        },
        ensure_ascii=False,
    )
)
