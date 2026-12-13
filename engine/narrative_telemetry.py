# -*- coding: utf-8 -*-
"""Novel Forge v2 叙事控制论与防疲劳遥测引擎（Narrative Control Theory，0-Token 纯 Python stdlib）。

八大防崩坏核心算法：
1. 0-Token 计量文体学探针（measure_chapter_signals）：
   提取对话占比、句长均值与突发性（burstiness std）、短句爆发率、动作动词密度、感官密度、章末钩子烈度、6 维节拍向量；
2. 四频分形节奏 PID 反馈控制器（compute_pacing_pid）：
   对照微观(3章)+中观(幕)+宏观(卷)目标波形，自动下发 FORCE_DECOMPRESSION / MANDATE_ESCALATION_OR_PAYOFF / BOOST_BURSTINESS / REDUCE_EXPOSITION_DUMP 指令；
3. 副本骨架指纹去重器（check_arc_repetition）：
   对每幕 (conflict_type, win_mechanism, arena_type, emotional_core, ending_valence) 算加权相似度，拦截相邻 >60% 机械重复；
4. 契诃夫之枪半衰期雷达（scan_foreshadowing_radar）：
   基于指数衰减热度 exp(-age/ttl) 发出 CRITICAL_OVERDUE / WINDOW_OPEN / NEEDS_SUBTLE_ECHO 提示；
5. 声纹 JS 散度分析 + 盲测声纹图灵检验生成器（analyze_voices_and_build_blind_test）：
   计算同场角色对白的词频 Jensen-Shannon 散度，并生成去名盲测考题包（供低成本模型反猜，准确率 <80% 判声纹坍缩）；
6. 战力与经济防通胀蒙特卡洛沙箱（simulate_economy_power）：
   在定纲前仿真 100–1000 章货币产出/消耗与战力增长曲线，提前拦杀 HYPERINFLATION / POWER_CEILING_BREACH / RESOURCE_DROUGHT；
7. 三车道弹性路由（route_chapter_lane）：
   自动把章节分流到 Lane S（高潮精雕）/ Lane A（重点转折）/ Lane B（标准快跑）；
8. 作者味蕾自进化提取器（mine_author_taste）：
   基于 difflib 解析 AI 初稿 vs 作者手改终稿，自动沉淀删除套话与声纹改写对照样本到 `ledger/taste_bank.jsonl`
   （注意：消费闭环未接，沉淀数据暂未回流写作上下文，为已知待办；落盘按 500 条上限轮转保留最新）。
"""
import difflib
import json
import math
import random
import re
from collections import Counter
from pathlib import Path

import prose_guards
import world_kernel as wk
from config_loader import atomic_write_text  # noqa: E402

ACTION_VERBS_RE = re.compile(
    r"(?:劈|斩|刺|挡|跃|闪|扑|抓|握|扣|拔|掷|踹|撞|冲|退|翻|按|掀|砸|推|拉|拽|甩|截|踏|奔|掠|纵|抽|压)"
)
SENSORY_RE = re.compile(
    r"(?:听见|声响|铃|风声|脚步|气味|血腥|焦味|潮湿|冰冷|炽热|粗糙|刺眼|昏暗|微光|颤动|发麻|酸痛|苦涩|咸腥)"
)
HOOK_CUES_RE = re.compile(r"(?:[？?!！…]|突然|忽然|却见|竟|猛地|戛然而止|脚步声|门开了|黑影|低语|冷笑|不见了)")
QUOTE_RE = prose_guards.DIALOG_RE  # 与 check_prose / style_profiler 同一口径：弯引号与 ASCII 直引号都计
TASTE_BANK_MAX_LINES = 500  # taste_bank.jsonl 行数上限：超出时截断只保留最新，防止长期 taste-mine 无界膨胀


def _strip_header_and_end_state(text: str) -> str:
    cleaned = prose_guards.END_STATE_BLOCK_RE.sub("", text.replace("\r\n", "\n")).strip()
    lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip() and not ln.strip().startswith("#") and not ln.strip().startswith("<!--")]
    return "\n".join(lines)


def measure_chapter_signals(prose_path_or_text, is_text: bool = False) -> dict:
    """对单章正文执行 0-Token 计量文体学与 6 维节奏信号采样。"""
    if is_text:
        raw = str(prose_path_or_text or "")
    else:
        p = Path(prose_path_or_text)
        raw = p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""

    body = _strip_header_and_end_state(raw)
    paras = [p.strip() for p in body.split("\n") if p.strip()]
    compact = re.sub(r"\s+", "", body)
    n_chars = len(compact)
    if n_chars == 0:
        return {
            "chars": 0, "dialogue_ratio": 0.0, "sentence_len_mean": 0.0, "sentence_len_std": 0.0,
            "short_sent_ratio": 0.0, "action_per_1k": 0.0, "sensory_per_1k": 0.0, "max_para_chars": 0,
            "vector": {"tension": 0, "action_density": 0, "dialogue_intensity": 0, "info_density": 0, "breathing_room": 100, "hook_intensity": 0},
        }

    quotes = QUOTE_RE.findall(body)
    dialog_chars = sum(len(re.sub(r"\s+", "", q)) for q in quotes)
    dialog_ratio = dialog_chars / n_chars

    sents = [s.strip() for s in re.split(r"[。！？!?；;\n]+", body) if len(re.sub(r"\s+", "", s)) >= 2]
    slens = [len(re.sub(r"\s+", "", s)) for s in sents] or [n_chars]
    mean_s = sum(slens) / len(slens)
    var_s = sum((x - mean_s) ** 2 for x in slens) / len(slens)
    std_s = math.sqrt(var_s)
    short_ratio = sum(1 for x in slens if x <= 12) / len(slens)

    k = max(0.1, n_chars / 1000.0)
    action_per_1k = len(ACTION_VERBS_RE.findall(body)) / k
    sensory_per_1k = len(SENSORY_RE.findall(body)) / k
    exclam_q_per_1k = len(re.findall(r"[！？!?…]", body)) / k
    max_para = max((len(re.sub(r"\s+", "", p)) for p in paras), default=0)

    # Tail 3 paragraphs cliffhanger strength
    tail = "\n".join(paras[-3:])
    tail_cues = len(HOOK_CUES_RE.findall(tail))
    hook_intensity = min(100.0, round(25.0 + tail_cues * 18.0 + (15.0 if tail.endswith(("？", "！", "……", "。”")) else 0.0), 1))

    # Synthesize 6 normalized pacing dimensions (0..100)
    action_density = min(100.0, round(action_per_1k * 4.5, 1))
    dialogue_intensity = min(100.0, round(dialog_ratio * 160.0, 1))
    tension = min(100.0, round(action_density * 0.45 + short_ratio * 65.0 + exclam_q_per_1k * 2.2, 1))
    info_density = min(100.0, round(max(0.0, (1.0 - dialog_ratio) * 65.0 + max(0.0, mean_s - 18.0) * 1.8 - action_density * 0.2), 1))
    sensory_relief = min(12.0, sensory_per_1k * 0.6) if tension < 72.0 else 0.0
    breathing_room = max(0.0, min(100.0, round(100.0 - tension * 0.85 + sensory_relief - (10.0 if max_para > 260 else 0.0), 1)))

    return {
        "chars": n_chars,
        "paragraphs": len(paras),
        "dialogue_ratio": round(dialog_ratio, 3),
        "sentence_len_mean": round(mean_s, 2),
        "sentence_len_std": round(std_s, 2),
        "short_sent_ratio": round(short_ratio, 3),
        "action_per_1k": round(action_per_1k, 2),
        "sensory_per_1k": round(sensory_per_1k, 2),
        "exclam_q_per_1k": round(exclam_q_per_1k, 2),
        "max_para_chars": max_para,
        "vector": {
            "tension": tension,
            "action_density": action_density,
            "dialogue_intensity": dialogue_intensity,
            "info_density": info_density,
            "breathing_room": breathing_room,
            "hook_intensity": hook_intensity,
        },
    }


def _target_fractal_tension(ch_index: int, total_chapters: int, act_span: int = 18) -> float:
    """四频分形目标张力波形：微频(3章波动) + 中频(幕递增至幕末峰值) + 宏频(卷级渐强)。"""
    pos_in_act = ((ch_index - 1) % max(3, act_span)) / max(1, act_span - 1)
    pos_in_vol = (ch_index - 1) / max(1, total_chapters - 1)
    micro = 8.0 * math.sin(2.0 * math.pi * (ch_index % 3) / 3.0)
    meso = 38.0 + 38.0 * (pos_in_act ** 1.35)
    macro = 14.0 * pos_in_vol
    return round(max(20.0, min(95.0, meso + macro + micro)), 1)


def compute_pacing_pid(chapter_signals: list, total_chapters: int = 90, act_span: int = 18) -> dict:
    """基于连续章节信号运行多尺度节奏 PID 控制器，输出下一章刚性调控指令。"""
    if not chapter_signals:
        return {"status": "NO_DATA", "directives": [], "summary": {}}

    directives = []
    recent = chapter_signals[-5:]
    n_rec = len(recent)
    high_tension_streak = 0
    flat_streak = 0
    low_burst_streak = 0
    info_dump_streak = 0

    for s in reversed(chapter_signals):
        v = s["vector"]
        if v["tension"] >= 72.0 and (v["breathing_room"] <= 40.0 or v["tension"] >= 85.0):
            high_tension_streak += 1
        else:
            break
    for s in reversed(chapter_signals):
        v = s["vector"]
        if v["tension"] <= 35.0 and v["hook_intensity"] <= 42.0:
            flat_streak += 1
        else:
            break
    for s in reversed(chapter_signals):
        if s["sentence_len_std"] < 4.5 and s["chars"] >= 500:
            low_burst_streak += 1
        else:
            break
    for s in reversed(chapter_signals):
        v = s["vector"]
        if v["info_density"] >= 65.0 and v["dialogue_intensity"] <= 20.0 and v["action_density"] <= 20.0:
            info_dump_streak += 1
        else:
            break

    if high_tension_streak >= 4:
        directives.append({
            "code": "FORCE_DECOMPRESSION",
            "severity": "high",
            "reason": f"已连续 {high_tension_streak} 章处于高张力紧绷（tension>=72, breathing<=35），存在读者疲劳风险",
            "action": "下一章强制插入日常呼吸感、战利品盘点或人物私下对话降温",
        })
    if flat_streak >= 3:
        directives.append({
            "code": "MANDATE_ESCALATION_OR_PAYOFF",
            "severity": "high",
            "reason": f"已连续 {flat_streak} 章偏平淡（tension<=35, hook<=42），存在跳订风险",
            "action": "下一章必须引入实质冲突升级、兑现积压爽点或强化章末强钩子",
        })
    if info_dump_streak >= 2:
        directives.append({
            "code": "REDUCE_EXPOSITION_DUMP",
            "severity": "medium",
            "reason": f"连续 {info_dump_streak} 章叙述信息密度过高且缺乏动作/对白切分",
            "action": "将设定拆进人物博弈对白与具体器物动作中，杜绝整段背景说明书",
        })
    if low_burst_streak >= 3:
        directives.append({
            "code": "BOOST_BURSTINESS",
            "severity": "medium",
            "reason": f"连续 {low_burst_streak} 章句长标准差 < 4.5，呈机械均匀 AI 节律",
            "action": "拉大长短句反差，冲突段切 4–10 字短句，氛围段配长句",
        })

    # Compute PID error against fractal target at latest chapter
    last_idx = int(chapter_signals[-1].get("chapter", len(chapter_signals)))
    target_t = _target_fractal_tension(last_idx, total_chapters, act_span)
    actual_t = chapter_signals[-1]["vector"]["tension"]
    p_err = round(target_t - actual_t, 1)
    i_err = round(sum(_target_fractal_tension(int(s.get("chapter", i + 1)), total_chapters, act_span) - s["vector"]["tension"] for i, s in enumerate(recent)) / n_rec, 1)

    return {
        "status": "ACTION_REQUIRED" if directives else "BALANCED",
        "latest_chapter": last_idx,
        "target_tension": target_t,
        "actual_tension": actual_t,
        "pid_error": {"proportional": p_err, "integral_recent": i_err},
        "streaks": {
            "high_tension": high_tension_streak,
            "flat": flat_streak,
            "info_dump": info_dump_streak,
            "low_burstiness": low_burst_streak,
        },
        "directives": directives,
    }


ARC_AXES = ("conflict_type", "win_mechanism", "arena_type", "emotional_core", "ending_valence")
ARC_WEIGHTS = {
    "conflict_type": 0.25,
    "win_mechanism": 0.30,
    "arena_type": 0.15,
    "emotional_core": 0.15,
    "ending_valence": 0.15,
}
SUGGESTED_WIN_MECHANISMS = [
    "智谋设局", "正面碾压", "信息差反杀", "政治换利", "潜入窃密", "借刀杀人", "绝境惨胜", "谈判破局"
]


def check_arc_repetition(arc_tags: list, max_similarity: float = 0.60) -> dict:
    """副本骨架指纹去重器：拦截相邻两幕结构相似度超限及近 5 幕破局方式单一化。"""
    alerts = []
    for i in range(1, len(arc_tags)):
        prev_a, cur_a = arc_tags[i - 1], arc_tags[i]
        sim = 0.0
        matched = []
        for ax in ARC_AXES:
            v1 = str(prev_a.get(ax) or "").strip()
            v2 = str(cur_a.get(ax) or "").strip()
            if v1 and v2 and v1 == v2:
                sim += ARC_WEIGHTS[ax]
                matched.append(f"{ax}={v1}")
        if sim > max_similarity:
            alerts.append({
                "kind": "ADJACENT_FORMULA_REPEAT",
                "prev_arc": prev_a.get("id"),
                "curr_arc": cur_a.get("id"),
                "similarity": round(sim, 2),
                "matched_axes": matched,
                "message": f"相邻幕 {prev_a.get('id')} 与 {cur_a.get('id')} 骨架相似度 {sim:.0%} > {max_similarity:.0%}（重合：{', '.join(matched)}）",
            })

    used_wins = [str(a.get("win_mechanism") or "").strip() for a in arc_tags[-5:] if str(a.get("win_mechanism") or "").strip()]
    if len(used_wins) >= 4 and len(set(used_wins)) < 3:
        alerts.append({
            "kind": "MONOTONOUS_WIN_MECHANISM",
            "recent_wins": used_wins,
            "message": f"最近 {len(used_wins)} 幕仅使用 {len(set(used_wins))} 种破局机制（{used_wins}），建议切换变体",
        })

    underused = [w for w in SUGGESTED_WIN_MECHANISMS if w not in set(used_wins)]
    return {"ok": len(alerts) == 0, "alerts": alerts, "recommended_win_mechanisms": underused[:4]}


def scan_foreshadowing_radar(cfg, current_tick: int) -> dict:
    """契诃夫之枪半衰期雷达：基于物化世界内核扫描全部 OPEN 伏笔。"""
    if not wk.has_world_ledger(cfg):
        return {"tick": current_tick, "open_count": 0, "alerts": [], "all_open": []}
    conn, _, _ = wk.materialize(cfg, up_to_tick=current_tick)
    rows = conn.execute(
        "SELECT id, summary, planted_tick, last_echo_tick, target_min_tick, target_max_tick, ttl, weight FROM foreshadowing WHERE status='OPEN' ORDER BY weight DESC, planted_tick ASC"
    ).fetchall()
    conn.close()

    all_open, alerts = [], []
    for fid, summary, planted, last_echo, tmin, tmax, ttl, weight in rows:
        age = max(0, current_tick - int(last_echo))
        heat = round(math.exp(-age / max(1.0, float(ttl))), 3)
        if current_tick > int(tmax):
            state = "CRITICAL_OVERDUE"
        elif int(tmin) <= current_tick <= int(tmax):
            state = "WINDOW_OPEN"
        elif heat < 0.35:
            state = "NEEDS_SUBTLE_ECHO"
        else:
            state = "FRESH"
        rec = {
            "id": fid, "summary": summary, "planted_tick": planted, "last_echo_tick": last_echo,
            "age_since_echo": age, "heat": heat, "window": [tmin, tmax], "weight": weight, "state": state,
        }
        all_open.append(rec)
        if state != "FRESH":
            alerts.append(rec)
    return {"tick": current_tick, "open_count": len(all_open), "alerts": alerts, "all_open": all_open}


def _js_divergence(c1: Counter, c2: Counter) -> float:
    """计算两个离散分布的 Jensen-Shannon 散度（0=完全相同，1=完全正交，以 log2 归一化）。"""
    n1, n2 = sum(c1.values()), sum(c2.values())
    if n1 == 0 or n2 == 0:
        return 0.0
    vocab = set(c1.keys()) | set(c2.keys())
    kl1, kl2 = 0.0, 0.0
    for w in vocab:
        p = c1[w] / n1
        q = c2[w] / n2
        m = 0.5 * (p + q)
        if p > 0:
            kl1 += p * math.log2(p / m)
        if q > 0:
            kl2 += q * math.log2(q / m)
    return round(0.5 * (kl1 + kl2), 4)


def analyze_voices_and_build_blind_test(prose_paths: list, cast_names: list, max_blind_items: int = 16) -> dict:
    """声纹 JS 散度体检 + 生成去名盲测声纹图灵检验考题包（0-Token）。"""
    speaker_quotes = {name: [] for name in cast_names if str(name).strip()}
    names = list(speaker_quotes.keys())
    if not names:
        return {"ok": True, "speakers": {}, "collapse_warnings": [], "blind_challenge": []}

    name_pat = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    attr_re = re.compile(
        rf"({name_pat})[^。“”\n]{{0,24}}(?:道|说|答|回|问|喝|笑|叹|冷声|低声|轻声|淡淡|开口|传音|应)[^“”\n]{{0,6}}“([^”]+)”"
    )

    for fp in prose_paths:
        p = Path(fp)
        if not p.exists():
            continue
        text = _strip_header_and_end_state(p.read_text(encoding="utf-8", errors="replace"))
        for m in attr_re.finditer(text):
            sp, q = m.group(1), m.group(2).strip()
            if sp in speaker_quotes and len(q) >= 4:
                speaker_quotes[sp].append(q)

    speaker_stats = {}
    char_grams = {}
    for sp, qs in speaker_quotes.items():
        if not qs:
            continue
        lens = [len(re.sub(r"\s+", "", q)) for q in qs]
        grams = Counter()
        for q in qs:
            clean_q = re.sub(r"[^\u4e00-\u9fff]", "", q)
            for i in range(len(clean_q)):
                grams[clean_q[i]] += 1
                if i + 1 < len(clean_q):
                    grams[clean_q[i:i + 2]] += 1
        char_grams[sp] = grams
        speaker_stats[sp] = {
            "quote_count": len(qs),
            "avg_quote_chars": round(sum(lens) / len(lens), 1),
            "top_tokens": [w for w, _ in grams.most_common(6)],
        }

    # Pairwise JS divergence: warn if two active speakers collapse into near-identical vocabulary & sentence length
    collapse_warnings = []
    active = [sp for sp, st in speaker_stats.items() if st["quote_count"] >= 3]
    for i in range(len(active)):
        for j in range(i + 1, len(active)):
            a, b = active[i], active[j]
            jsd = _js_divergence(char_grams[a], char_grams[b])
            len_diff = abs(speaker_stats[a]["avg_quote_chars"] - speaker_stats[b]["avg_quote_chars"])
            if jsd < 0.22 and len_diff < 3.0:
                collapse_warnings.append({
                    "pair": [a, b],
                    "js_divergence": jsd,
                    "avg_len_diff": round(len_diff, 1),
                    "message": f"声纹趋同预警：「{a}」与「{b}」对白词频 JS 散度仅 {jsd:.3f} 且平均句长差 {len_diff:.1f} 字，疑似同腔",
                })

    # Build anonymized blind dialogue attribution challenge (strip speaker names)
    pool = []
    for sp, qs in speaker_quotes.items():
        for q in qs[:6]:
            pool.append({"quote": q, "answer": sp})
    rng = random.Random(42)
    rng.shuffle(pool)
    picked = pool[:max_blind_items]
    blind_items = [{"idx": i + 1, "quote": it["quote"]} for i, it in enumerate(picked)]
    answer_key = {str(i + 1): it["answer"] for i, it in enumerate(picked)}

    return {
        "ok": len(collapse_warnings) == 0,
        "speakers": speaker_stats,
        "collapse_warnings": collapse_warnings,
        "blind_challenge": {
            "candidates": active or names,
            "pass_threshold_accuracy": 0.80,
            "items": blind_items,
            "answer_key": answer_key,
        },
    }


def simulate_economy_power(spec: dict) -> dict:
    """战力与经济防通胀蒙特卡洛沙箱（纯 Python 确定性随机种子，0-Token）。"""
    chapters = max(10, int(spec.get("chapters", 300)))
    trials = max(10, min(500, int(spec.get("trials", 100))))
    seed = int(spec.get("seed", 2026))
    start_wealth = float(spec.get("start_wealth", 100.0))
    base_cost = max(1.0, float(spec.get("base_item_cost", 50.0)))
    inflow_mean = float(spec.get("inflow_per_ch_mean", 40.0))
    inflow_std = float(spec.get("inflow_per_ch_std", 15.0))
    sink_rate = max(0.0, min(1.0, float(spec.get("sink_rate", 0.12))))
    cost_growth_per_100ch = float(spec.get("cost_growth_per_100ch", 1.8))

    start_tier = float(spec.get("start_power_tier", 1.0))
    max_tier = float(spec.get("max_power_tier", 10.0))
    tier_gain_prob = max(0.0, min(1.0, float(spec.get("tier_gain_prob_per_ch", 0.04))))
    tier_gain_step = float(spec.get("tier_gain_step", 0.5))

    rng = random.Random(seed)
    inflation_hits = 0
    drought_hits = 0
    ceiling_early_hits = 0
    final_ratios = []
    ceiling_chapters = []

    for _ in range(trials):
        wealth = start_wealth
        tier = start_tier
        hit_inf = False
        hit_dr = False
        ceil_ch = None
        for ch in range(1, chapters + 1):
            inflow = max(0.0, rng.gauss(inflow_mean, inflow_std))
            wealth = wealth * (1.0 - sink_rate) + inflow
            cur_cost = base_cost * (cost_growth_per_100ch ** (ch / 100.0))
            ratio = wealth / cur_cost
            if ratio > 50.0:
                hit_inf = True
            if ratio < 0.2 and ch > 20:
                hit_dr = True
            if rng.random() < tier_gain_prob:
                tier = min(max_tier, tier + tier_gain_step)
            if ceil_ch is None and tier >= max_tier:
                ceil_ch = ch
        if hit_inf:
            inflation_hits += 1
        if hit_dr:
            drought_hits += 1
        if ceil_ch is not None and ceil_ch < int(chapters * 0.70):
            ceiling_early_hits += 1
        if ceil_ch is not None:
            ceiling_chapters.append(ceil_ch)
        final_cost = base_cost * (cost_growth_per_100ch ** (chapters / 100.0))
        final_ratios.append(wealth / final_cost)

    final_ratios.sort()
    alerts = []
    if inflation_hits / trials > 0.25:
        alerts.append({
            "code": "HYPERINFLATION",
            "prob": round(inflation_hits / trials, 2),
            "message": f"{inflation_hits}/{trials} 次仿真出现资源严重通胀（持有量 > 同期物价 50 倍），建议调高消耗回收率 sink_rate 或设置大额阶梯沉没成本",
        })
    if drought_hits / trials > 0.35:
        alerts.append({
            "code": "RESOURCE_DROUGHT",
            "prob": round(drought_hits / trials, 2),
            "message": f"{drought_hits}/{trials} 次仿真出现长期赤贫（持有量 < 同期物价 0.2 倍），建议提高基础产出或降低物价指数",
        })
    if ceiling_early_hits / trials > 0.25:
        avg_c = round(sum(ceiling_chapters) / max(1, len(ceiling_chapters)), 1)
        alerts.append({
            "code": "POWER_CEILING_BREACH",
            "prob": round(ceiling_early_hits / trials, 2),
            "avg_ceiling_chapter": avg_c,
            "message": f"{ceiling_early_hits}/{trials} 次仿真在 70% 篇幅前即触顶战力天花板（平均第 {avg_c} 章满级），后半程无处可升",
        })

    return {
        "ok": len(alerts) == 0,
        "chapters": chapters,
        "trials": trials,
        "median_final_purchasing_ratio": round(final_ratios[len(final_ratios) // 2], 2),
        "p90_final_purchasing_ratio": round(final_ratios[int(len(final_ratios) * 0.9)], 2),
        "early_ceiling_prob": round(ceiling_early_hits / trials, 2),
        "alerts": alerts,
    }


def route_chapter_lane(cfg, volume: int, chapter: int, pacing_directives=None, clue_alerts=None) -> dict:
    """三车道自适应路由：按叙事权重分流到 Lane S（高潮精雕）/ Lane A（重点转折）/ Lane B（标准快跑）。"""
    reasons = []
    act_ends, vol_end = cfg.act_end_chapters(volume)
    is_climax = prose_guards.is_climax_chapter(cfg, volume, chapter)
    overdue_major = [c for c in (clue_alerts or []) if (c.get("state") or c.get("level")) == "CRITICAL_OVERDUE" and float(c.get("weight", 1.0)) >= 1.5]
    high_pid = [d for d in (pacing_directives or []) if d.get("severity") == "high"]

    if is_climax or chapter == vol_end or overdue_major:
        lane = "S"
        if is_climax:
            reasons.append("命中 budget.climax_ranges 高潮章")
        if chapter == vol_end:
            reasons.append("卷末终章")
        if overdue_major:
            reasons.append(f"存在高权重到期伏笔 {[c['id'] for c in overdue_major]}")
        return {
            "lane": lane,
            "batch_size": 1,
            "writer_model": (cfg.budget or {}).get("climax_model", "pro"),
            "require_review": True,
            "enable_wargame": True,
            "enable_reader_swarm": True,
            "reasons": reasons,
        }

    if chapter in act_ends or high_pid or chapter <= 3:
        lane = "A"
        if chapter <= 3:
            reasons.append("开篇黄金三章")
        if chapter in act_ends:
            reasons.append("幕末转折章")
        if high_pid:
            reasons.append(f"触发高优节奏 PID 指令 {[d['code'] for d in high_pid]}")
        return {
            "lane": lane,
            "batch_size": min(2, int((cfg.budget or {}).get("batch_rotate_chapters", 3))),
            "writer_model": (cfg.budget or {}).get("writer_model", "inherit"),
            "require_review": True,
            "enable_wargame": False,
            "enable_reader_swarm": False,
            "reasons": reasons,
        }

    return {
        "lane": "B",
        "batch_size": int((cfg.budget or {}).get("batch_rotate_chapters", 3)),
        "writer_model": (cfg.budget or {}).get("writer_model", "inherit"),
        "require_review": True,
        "enable_wargame": False,
        "enable_reader_swarm": False,
        "reasons": ["常规推进/铺垫章，启用 KV 缓存对齐高速车道"],
    }


def _taste_line_ok(line: str) -> bool:
    """taste_bank.jsonl 的一行是否完整可解析（空行 / 含替换字符的坏行 / 半行 JSON 均为 False）。"""
    if not line.strip() or "\ufffd" in line:
        return False
    try:
        json.loads(line)
    except ValueError:
        return False
    return True


def mine_author_taste(cfg, before_text: str, after_text: str, source_label: str = "", save: bool = True) -> dict:
    """作者味蕾自进化提取器（0-Token）：对比 AI 初稿与作者手改稿，沉淀删词黑名单与句式/对白对照样本。"""
    b_lines = [ln.strip() for ln in before_text.replace("\r\n", "\n").splitlines() if ln.strip() and not ln.strip().startswith("#")]
    a_lines = [ln.strip() for ln in after_text.replace("\r\n", "\n").splitlines() if ln.strip() and not ln.strip().startswith("#")]

    deleted_phrases = []
    rewrite_pairs = []
    sm = difflib.SequenceMatcher(None, b_lines, a_lines)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "delete":
            for ln in b_lines[i1:i2]:
                if 2 <= len(ln) <= 60:
                    deleted_phrases.append(ln)
        elif tag == "replace":
            for bl, al in zip(b_lines[i1:i2], a_lines[j1:j2]):
                if bl != al:
                    kind = "dialogue" if ("“" in bl or "“" in al) else "narration"
                    rewrite_pairs.append({"kind": kind, "before": bl[:160], "after": al[:160]})
                    # Extract short deleted substrings inside the same edited line
                    char_sm = difflib.SequenceMatcher(None, bl, al)
                    for ctag, ci1, ci2, cj1, cj2 in char_sm.get_opcodes():
                        if ctag == "delete":
                            seg = bl[ci1:ci2].strip("，。！？；：、“” ")
                            if 3 <= len(seg) <= 18:
                                deleted_phrases.append(seg)

    b_sig = measure_chapter_signals(before_text, is_text=True)
    a_sig = measure_chapter_signals(after_text, is_text=True)
    rec = {
        "source": source_label,
        "deleted_phrase_candidates": list(dict.fromkeys(deleted_phrases))[:20],
        "rewrite_pairs": rewrite_pairs[:12],
        "style_delta": {
            "chars_delta": a_sig["chars"] - b_sig["chars"],
            "sent_mean_delta": round(a_sig["sentence_len_mean"] - b_sig["sentence_len_mean"], 2),
            "dialog_ratio_delta": round(a_sig["dialogue_ratio"] - b_sig["dialogue_ratio"], 3),
        },
    }
    if save:
        tpath = wk.ledger_dir(cfg) / "taste_bank.jsonl"
        tpath.parent.mkdir(parents=True, exist_ok=True)
        # 追加前轮转：超过 500 条上限时截断只保留最新（消费闭环未接，先防无界膨胀）。
        # 读取不得 fail-open：坏字节（上次写入被中断留下半个多字节字符）时按替换字符读入、轮转时丢弃坏行；
        # 否则读取异常被吞成「空文件」，轮转永远不触发、文件无界追加。重写走原子写，避免再留下半截文件。
        try:
            old_lines = tpath.read_text(encoding="utf-8", errors="replace").splitlines() if tpath.exists() else []
        except OSError:
            old_lines = []
        if len(old_lines) >= TASTE_BANK_MAX_LINES:
            keep = old_lines[-(TASTE_BANK_MAX_LINES - 1):]
            good = [ln for ln in keep if _taste_line_ok(ln)]
            rec["taste_bank_rotated"] = {"dropped_bad_lines": len(keep) - len(good)}
            keep = good
            atomic_write_text(tpath, "\n".join(keep) + ("\n" if keep else ""))
        with open(tpath, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        rec["saved_to"] = cfg.rel_posix(tpath)
    return rec
