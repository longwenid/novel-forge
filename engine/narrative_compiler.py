# -*- coding: utf-8 -*-
"""Novel Forge v2 契约先行叙事编译器、KV-Cache 最小因果光锥打包器与 Event DAG 改纲蝴蝶效应分析器（0-Token）。

核心能力：
1. 契约先行预演（dry_run_contract）：
   在消耗任何写稿 Token 之前，在内存 SQLite 上对 Chapter IR（REQUIRE 前置断言 + ENSURE 预期状态变更）做 5ms 预演，
   拦截死人复动、已耗道具复用、视角穿帮、战力跳级与时空瞬移；
2. 风险分级自动合入（classify_commit_risk）：
   GREEN（绿灯自动 Commit）/ YELLOW（黄灯入卷末摘要异步审）/ RED（红灯硬阻断叫作者）；
3. 写后双向对账（reconcile_prose_contract）：
   核对正文是否落地 ENSURE 契约，并扫描视点人物禁知秘密的 leak_keywords 物理防剧透（精确到 Lxxx 行号）；
4. 规范指纹 + 最小因果光锥（compile_light_cone）——"冻结前缀哈希"是风格/世界规则规范化后的确定性指纹（审计与比对用途，不保证供应商 KV/prefix caching 命中：章包头部含章号等逐章可变内容）：
   - 冻结前缀区（带稳定 SHA-256，全卷字节一致以吃满 Prompt Cache 折扣）；
   - 最小因果光锥后缀区（仅裁取本场在场角色面板 + POV 三层认知雾 + 到期伏笔微回响 + 幕后世界传闻）；
5. 改纲蝴蝶效应静态分析与安全章数学证明（analyze_retcon_impact）：
   基于显式 depends_on + 实体/道具/事实读写因果边构建 Event DAG，计算受影响最小章节集合并证明其余章节零因果耦合。
"""
import hashlib
import json
import math
import re
import sys
from collections import deque
from pathlib import Path

import world_kernel as wk

# 每个因果键最多连边到最近 100 个历史写者：超出部分跳过（保持「最近写者优先」语义），
# 防止同键海量事件（如主角实体键每章都被读写）下因果边 O(N²) 爆炸。
CAUSAL_WRITER_CAP = 100

# 长篇后期面板字段确定性 Top-N 上限，防止 500+ 章时每章章包固定慢膨胀
PANEL_INVENTORY_LIMIT = 15
PANEL_RESOURCES_LIMIT = 12
PANEL_INJURIES_LIMIT = 8
PANEL_FALSE_BELIEFS_LIMIT = 10


def _format_capped(items: list, limit: int, sep: str = "、", empty: str = "无") -> str:
    """确定性 Top-N 截断格式化：超出 limit 时追加 `…(+N 项)` 提示。"""
    if not items:
        return empty
    if len(items) <= limit:
        return sep.join(items)
    extra = len(items) - limit
    return sep.join(items[:limit]) + f"{sep}…(+{extra} 项)"


def _eval_require(conn, req: dict, pov: str = "") -> str:
    """校验单条 REQUIRE 前置断言；通过返回空串，失败返回原因。"""
    if not isinstance(req, dict):
        return ""
    kind = str(req.get("kind") or req.get("type") or "").lower()
    actor = str(req.get("actor") or req.get("entity") or pov).strip()

    if kind == "alive":
        row = conn.execute("SELECT alive, died_tick FROM entities WHERE id=?", (actor,)).fetchone()
        if not row:
            return f"[REQUIRE:alive] 实体「{actor}」尚未建档"
        if row[0] == 0:
            return f"[REQUIRE:alive] 实体「{actor}」已于 tick={row[1]} 死亡"

    elif kind == "dead":
        row = conn.execute("SELECT alive FROM entities WHERE id=?", (actor,)).fetchone()
        if not row or row[0] == 1:
            return f"[REQUIRE:dead] 实体「{actor}」当前仍存活"

    elif kind == "location":
        want = str(req.get("location") or req.get("value") or "").strip()
        row = conn.execute("SELECT location FROM entities WHERE id=?", (actor,)).fetchone()
        actual = row[0] if row else ""
        if actual != want:
            return f"[REQUIRE:location] 「{actor}」当前位于「{actual or '未知'}」，而非前置要求的「{want}」"

    elif kind == "owns_item":
        iid = str(req.get("item_id") or req.get("item") or "").strip()
        row = conn.execute("SELECT owner, consumed, name FROM items WHERE id=?", (iid,)).fetchone()
        if not row:
            return f"[REQUIRE:owns_item] 道具「{iid}」不存在"
        if row[1] == 1:
            return f"[REQUIRE:owns_item] 道具「{row[2]}」已被消耗"
        if row[0] != actor:
            return f"[REQUIRE:owns_item] 道具「{row[2]}」当前归属「{row[0]}」，而非「{actor}」"

    elif kind == "resource_min":
        rkey = str(req.get("resource") or req.get("key") or "").strip()
        min_v = float(req.get("min", 0))
        row = conn.execute("SELECT resources_json FROM entities WHERE id=?", (actor,)).fetchone()
        cur_v = float(json.loads(row[0]).get(rkey, 0.0)) if row else 0.0
        if cur_v < min_v:
            return f"[REQUIRE:resource_min] 「{actor}」的「{rkey}」当前 {cur_v:g} < 前置最低 {min_v:g}"

    elif kind == "power_min":
        min_t = int(req.get("min_tier", 0))
        row = conn.execute("SELECT power_tier FROM entities WHERE id=?", (actor,)).fetchone()
        cur_t = int(row[0]) if row else 0
        if cur_t < min_t:
            return f"[REQUIRE:power_min] 「{actor}」当前战力 {cur_t} < 前置最低 {min_t}"

    elif kind == "knows_fact":
        fid = str(req.get("fact_id") or "").strip()
        row = conn.execute("SELECT state, believed_value FROM beliefs WHERE actor=? AND fact_id=?", (actor, fid)).fetchone()
        state = row[0] if row else "UNKNOWN"
        if state != "BELIEVES_TRUE":
            return f"[REQUIRE:knows_fact] 视点/角色「{actor}」对事实「{fid}」认知状态为 {state}（尚未得知真相，禁止未卜先知）"

    elif kind == "believes_false":
        fid = str(req.get("fact_id") or "").strip()
        row = conn.execute("SELECT state FROM beliefs WHERE actor=? AND fact_id=?", (actor, fid)).fetchone()
        state = row[0] if row else "UNKNOWN"
        if state != "BELIEVES_FALSE":
            return f"[REQUIRE:believes_false] 「{actor}」对事实「{fid}」当前并非误判状态（实为 {state}）"

    elif kind == "forbid_knows":
        fid = str(req.get("fact_id") or "").strip()
        row = conn.execute("SELECT state FROM beliefs WHERE actor=? AND fact_id=?", (actor, fid)).fetchone()
        if row and row[0] == "BELIEVES_TRUE":
            return f"[REQUIRE:forbid_knows] 「{actor}」已提前知晓事实「{fid}」，破坏悬念前置"

    return ""


def classify_commit_risk(planned_events: list, emergent_events: list, violations: list, extra_warnings=None) -> dict:
    """CI/CD 风险分级自动合入分类器：GREEN（自动合入）/ YELLOW（入卷末摘要）/ RED（硬中断）。"""
    reasons = []
    level = "GREEN"

    if violations:
        level = "RED"
        reasons.extend(violations)

    for ev in (emergent_events or []):
        et = str(ev.get("type") or "").upper()
        if et in ("ENTITY_DIE", "POWER_SET"):
            level = "RED"
            reasons.append(f"计划外高风险即兴变更（{et}：{ev.get('target') or ev.get('actor')}），须人工确认")
        elif level != "RED":
            level = "YELLOW"
            reasons.append(f"计划外即兴增量（{et}：{ev.get('target') or ev.get('actor')}），已记入卷末抽检摘要")

    for ev in (planned_events or []):
        if str(ev.get("type") or "").upper() == "ENTITY_DIE" and ev.get("require_human_ack"):
            level = "RED"
            reasons.append(f"核心角色死亡事件（{ev.get('target') or ev.get('actor')}）标记为须作者确认")

    for w in (extra_warnings or []):
        if level == "GREEN":
            level = "YELLOW"
        reasons.append(str(w))

    action = {
        "GREEN": "AUTO_COMMIT",
        "YELLOW": "COMMIT_AND_QUEUE_DIGEST",
        "RED": "HALT_FOR_AUTHOR",
    }[level]
    return {"risk_level": level, "action": action, "reasons": reasons}


def contract_tick(cfg, contract: dict) -> int:
    """契约对应的章节 tick：显式给了 tick 就用它，否则按（卷, 章）换算。"""
    vol = int(contract.get("volume", 1))
    ch = int(contract.get("chapter", 1))
    return int(contract.get("tick") if contract.get("tick") is not None else wk.chapter_to_tick(cfg, vol, ch))


def normalize_contract_events(cfg, contract: dict) -> list:
    """契约里将要落盘的事件（ensure + emergent），按预演的同一口径补齐 volume / chapter / tick / source。

    此前 ctx.py world-event --commit 把它们原样追加：事件不带章号，world_kernel.append_events 按缺省值记成第 0 章，
    tick 落在卷起点（第一卷是 0）。落盘的账本和预演通过的那份并不是一回事——历史视角会提前看到未来章节才确立的事实，
    伏笔时间窗与行程耗时也全部错位。
    """
    vol = int(contract.get("volume", 1))
    ch = int(contract.get("chapter", 1))
    tick = contract_tick(cfg, contract)
    out = []
    for key in ("ensure", "emergent"):
        for raw in (contract.get(key) or []):
            ev = dict(raw) if isinstance(raw, dict) else {"type": str(raw)}
            ev.setdefault("volume", vol)
            ev.setdefault("chapter", ch)
            ev["tick"] = tick
            ev.setdefault("source", "planned")
            out.append(ev)
    return out


def dry_run_contract(cfg, contract: dict) -> dict:
    """契约先行 0-Token 预演：在 tick-1 切面上检验 REQUIRE 与 ENSURE，不写磁盘。"""
    vol = int(contract.get("volume", 1))
    ch = int(contract.get("chapter", 1))
    tick = int(contract.get("tick") if contract.get("tick") is not None else wk.chapter_to_tick(cfg, vol, ch))
    pov = str(contract.get("pov") or (cfg.book or {}).get("protagonist") or "").strip()

    conn, hist_violations, rules = wk.materialize(cfg, up_to_tick=max(0, tick - 1))
    req_violations = []
    for req in (contract.get("require") or []):
        err = _eval_require(conn, req, pov=pov)
        if err:
            req_violations.append(err)

    ensure_events = []
    ens_violations = []
    for i, raw in enumerate(contract.get("ensure") or [], 1):
        ev = dict(raw)
        ev.setdefault("event_id", f"DRY_{vol}_{ch}_{i}")
        ev.setdefault("volume", vol)
        ev.setdefault("chapter", ch)
        ev["tick"] = tick
        ev.setdefault("source", "planned")
        ensure_events.append(ev)
        ens_violations.extend(wk.apply_event_to_db(conn, ev, rules))

    all_violations = req_violations + ens_violations
    risk = classify_commit_risk(ensure_events, contract.get("emergent") or [], all_violations)
    after_epistemic = wk.query_epistemic_view(conn, pov) if pov else {}
    conn.close()

    return {
        "ok": len(all_violations) == 0,
        "volume": vol,
        "chapter": ch,
        "tick": tick,
        "pov": pov,
        "history_violations": hist_violations,
        "require_violations": req_violations,
        "ensure_violations": ens_violations,
        "violations": all_violations,
        "risk_level": risk["risk_level"],
        "merge_action": risk["action"],
        "risk_reasons": risk["reasons"],
        "predicted_known_facts": len(after_epistemic.get("known") or []),
        "predicted_false_beliefs": len(after_epistemic.get("false_beliefs") or []),
    }


def reconcile_prose_contract(cfg, prose_path, contract: dict) -> dict:
    """写后双向对账（0-Token）：检测 POV 认知泄漏（Lxxx 行号）+ ENSURE 履约关键词覆盖。"""
    p = Path(prose_path)
    if not p.exists():
        return {"ok": False, "errors": [f"正文文件不存在：{p}"], "issue_lines": [], "fulfilled": [], "unverified": []}

    vol = int(contract.get("volume", 1))
    ch = int(contract.get("chapter", 1))
    tick = int(contract.get("tick") if contract.get("tick") is not None else wk.chapter_to_tick(cfg, vol, ch))
    pov = str(contract.get("pov") or (cfg.book or {}).get("protagonist") or "").strip()
    lines = p.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n").splitlines()
    body = "\n".join(lines[1:]) if len(lines) > 1 else "\n".join(lines)

    # Check POV epistemic leaks against facts forbidden at tick - 1 (unless explicitly learned in this chapter's ensure)
    learned_this_ch = set()
    for ev in (contract.get("ensure") or []):
        et = str(ev.get("type") or "").upper()
        ep = ev.get("payload") or {}
        if et == "BELIEF_SET" and (ev.get("actor") == pov or ep.get("actor") == pov) and str(ep.get("state", "")).upper() in ("BELIEVES_TRUE", "SUSPECTED"):
            learned_this_ch.add(str(ep.get("fact_id") or ev.get("target") or ""))
        elif et == "FACT_ASSERT" and pov in (ep.get("known_by") or []):
            learned_this_ch.add(str(ep.get("fact_id") or ev.get("target") or ""))

    conn, _, _ = wk.materialize(cfg, up_to_tick=max(0, tick - 1))
    epi = wk.query_epistemic_view(conn, pov) if pov else {"forbidden_secrets": [], "false_beliefs": []}
    conn.close()

    leaks = []
    issue_lines = set()
    for secret in (epi.get("forbidden_secrets") or []) + (epi.get("false_beliefs") or []):
        fid = secret["fact_id"]
        if fid in learned_this_ch:
            continue
        for kw in (secret.get("leak_keywords") or []):
            kw = str(kw).strip()
            if not kw:
                continue
            for idx, ln in enumerate(lines, 1):
                if idx == 1 and ln.strip().startswith("#"):
                    continue
                if kw in ln:
                    issue_lines.add(idx)
                    leaks.append(
                        f"L{idx:03d}: [EPISTEMIC_LEAK] 视点人物「{pov}」对秘密「{fid}」处于 {secret['actor_state']}，正文疑似泄密命中「{kw}」：「{ln.strip()[:44]}」"
                    )

    fulfilled, unverified = [], []
    for i, ev in enumerate(contract.get("ensure") or [], 1):
        ep = ev.get("payload") or {}
        kws = [str(k).strip() for k in (ep.get("verify_keywords") or []) if str(k).strip()]
        label = f"{ev.get('type', 'EVENT')}:{ev.get('target') or ev.get('actor') or i}"
        if not kws:
            fulfilled.append({"item": label, "mode": "no_keyword_required"})
        elif any(k in body for k in kws):
            fulfilled.append({"item": label, "matched": [k for k in kws if k in body]})
        else:
            unverified.append({"item": label, "expected_any": kws})

    errors = list(leaks)
    if unverified:
        for u in unverified:
            errors.append(f"[CONTRACT_UNFULFILLED] 预期变更 {u['item']} 未在正文命中任何落地词 {u['expected_any']}")

    return {
        "ok": len(errors) == 0,
        "pov": pov,
        "epistemic_leaks": leaks,
        "fulfilled": fulfilled,
        "unverified": unverified,
        "errors": errors,
        "issue_lines": sorted(issue_lines),
    }


def compile_light_cone(cfg, volume: int, chapter: int, pov: str = "", present_actors=None, location: str = "") -> dict:
    """编译规范指纹对齐包：冻结前缀哈希（确定性指纹，非 KV 缓存保证）+ 最小因果光锥动态切片（0-Token）。"""
    tick = wk.chapter_to_tick(cfg, volume, chapter)
    pov = str(pov or (cfg.book or {}).get("protagonist") or "").strip()
    conn, hist_v, rules = wk.materialize(cfg, up_to_tick=max(0, tick - 1))

    # 1. Frozen Prefix Zone（全书卷级规范化确定性指纹；注意：仅作哈希指纹输出，章包头部逐章可变，不构成供应商 KV/prefix 缓存命中保证）
    dna = (cfg.style or {}).get("dna") or {}
    frozen_obj = {
        "book_title": (cfg.book or {}).get("title", ""),
        "volume": volume,
        "pov_mode": (cfg.book or {}).get("pov_mode", "third_limited"),
        "style_dna": dna,
        "world_rules": {
            "max_power_jump_per_chapter": rules.get("max_power_jump_per_chapter", 2),
            "travel_matrix": rules.get("travel_matrix") or {},
            "assertions": rules.get("assertions") or [],
        },
    }
    frozen_text = json.dumps(frozen_obj, ensure_ascii=False, sort_keys=True)
    frozen_prefix_sha256 = hashlib.sha256(frozen_text.encode("utf-8")).hexdigest()[:24]

    # 2. Minimal Causal Light-Cone Suffix Zone (ONLY entities/items/beliefs/foreshadowing causally touching this scene)
    actors = list(dict.fromkeys([a for a in ([pov] + list(present_actors or [])) if str(a).strip()]))
    actor_panels = []
    held_items = []
    for a in actors:
        row = conn.execute(
            "SELECT id, name, alive, location, power_tier, resources_json, injuries_json, status_json, died_tick FROM entities WHERE id=? OR name=?",
            (a, a),
        ).fetchone()
        if row:
            ent_id = row[0]
            items_rows = conn.execute("SELECT id, name, durability FROM items WHERE owner=? AND consumed=0 ORDER BY id", (ent_id,)).fetchall()
            inv = [f"{ir[1]}(耐久{ir[2]})" for ir in items_rows]
            held_items.extend([ir[0] for ir in items_rows])
            inj = [x.get("label", str(x)) for x in json.loads(row[6] or "[]")]
            res = json.loads(row[5] or "{}")
            actor_panels.append({
                "id": ent_id,
                "name": row[1],
                "alive": bool(row[2]),
                "died_tick": row[8],
                "location": row[3],
                "power_tier": row[4],
                "resources": res,
                "injuries": inj,
                "inventory": inv,
                "status": json.loads(row[7] or "{}"),
            })

    # Active relations ONLY among present actors
    rel_lines = []
    actor_ids = {p["id"] for p in actor_panels} | set(actors)
    for src, dst, score, label in conn.execute("SELECT src, dst, score, label FROM relations ORDER BY src, dst").fetchall():
        if src in actor_ids and dst in actor_ids:
            rel_lines.append(f"{src}→{dst}：{score:+g}" + (f"（{label}）" if label else ""))

    # Epistemic fog view strictly for POV
    epi = wk.query_epistemic_view(conn, pov) if pov else {
        "known": [], "suspected": [], "false_beliefs": [], "forbidden_secrets": [], "dramatic_irony": []
    }

    # Chekhov's Gun TTL & Subtle Echo alerts at current tick
    clue_alerts = []
    for fid, summary, planted, last_echo, tmin, tmax, ttl, weight, status in conn.execute(
        "SELECT id, summary, planted_tick, last_echo_tick, target_min_tick, target_max_tick, ttl, weight, status FROM foreshadowing WHERE status='OPEN' ORDER BY weight DESC, planted_tick ASC"
    ).fetchall():
        age = max(0, tick - int(last_echo))
        heat = math.exp(-age / max(1.0, float(ttl)))
        if tick > int(tmax):
            clue_alerts.append({"id": fid, "level": "CRITICAL_OVERDUE", "heat": round(heat, 2), "summary": summary, "hint": f"已超预计回收窗（{tmin}-{tmax}），须尽快回收或显式延期"})
        elif int(tmin) <= tick <= int(tmax):
            clue_alerts.append({"id": fid, "level": "WINDOW_OPEN", "heat": round(heat, 2), "summary": summary, "hint": f"处于回收窗口（{tmin}-{tmax}）"})
        elif heat < 0.35:
            clue_alerts.append({"id": fid, "level": "NEEDS_SUBTLE_ECHO", "heat": round(heat, 2), "summary": summary, "hint": f"已沉寂 {age} 章（热度 {heat:.2f}），建议插入 1 句侧面微回响防读者遗忘"})

    # Public off-screen rumors from recent ticks
    rumors = []
    for ev_t, pl_json in conn.execute(
        "SELECT tick, payload_json FROM event_log WHERE etype='OFFSCREEN_TICK' AND tick>=? ORDER BY tick DESC LIMIT 5",
        (max(0, tick - 20),),
    ).fetchall():
        pl = json.loads(pl_json or "{}")
        if pl.get("public_rumor"):
            rumors.append(f"[tick={ev_t}] {pl['public_rumor']}")

    conn.close()

    # Format compact markdown block for direct injection into ctx.py chapter pack
    md = [
        f"> **世界内核 MVCC 切面（tick={tick - 1}｜KV 冻结前缀 `{frozen_prefix_sha256}`｜历史违规 {len(hist_v)}）**",
    ]
    if actor_panels:
        md.append("- **在场角色确定性面板**：")
        for ap in actor_panels:
            st_tag = "存活" if ap["alive"] else f"已故(tick={ap['died_tick']})"
            res_items = [f"{k}:{v}" for k, v in sorted(ap["resources"].items(), key=lambda kv: str(kv[0]))]
            res_s = _format_capped(res_items, PANEL_RESOURCES_LIMIT)
            inj_s = _format_capped(list(ap["injuries"]), PANEL_INJURIES_LIMIT)
            inv_s = _format_capped(list(ap["inventory"]), PANEL_INVENTORY_LIMIT)
            md.append(f"  - `{ap['name']}`（{st_tag}｜位置：{ap['location'] or '未知'}｜战力：{ap['power_tier']}｜资源：{res_s}｜伤势：{inj_s}｜持有：{inv_s}）")
    if rel_lines:
        md.append("- **同场关系量化**：" + "；".join(rel_lines))
    if epi.get("known"):
        md.append("- **POV 已知事实**：" + "；".join(f"`{x['fact_id']}` {x['summary']}" for x in epi["known"][-6:]))
    if epi.get("false_beliefs"):
        _fb = [x for x in epi["false_beliefs"] if x.get("believed_value")]  # 缺 believed_value 不得回退成客观真值（与 compile_wargame_sandbox 同口径）
        if _fb:
            fb_items = [f"`{x['fact_id']}` 误信「{x['believed_value']}」" for x in _fb]
            md.append("- **POV 当前误判（按此误判演，切勿写穿）**：" + _format_capped(fb_items, PANEL_FALSE_BELIEFS_LIMIT, sep="；"))
    if epi.get("forbidden_secrets"):
        md.append("- **POV 认知迷雾禁区（绝对未知，严禁猜中/说漏）**：" + "；".join(
            f"`{x['fact_id']}`（禁词：{'/'.join(x['leak_keywords']) if x['leak_keywords'] else '勿泄底'}）" for x in epi["forbidden_secrets"][:8]
        ))
    if epi.get("dramatic_irony"):
        md.append("- **读者已知而主角不知（可做戏剧反讽）**：" + "；".join(f"`{x['fact_id']}` {x['summary']}" for x in epi["dramatic_irony"][:4]))
    if clue_alerts:
        md.append("- **契诃夫之枪雷达**：")
        for ca in clue_alerts[:5]:
            md.append(f"  - [{ca['level']}] `{ca['id']}`（{ca['summary']}）→ {ca['hint']}")
    if rumors:
        md.append("- **幕后世界动态传闻**：" + "；".join(rumors[:3]))

    return {
        "tick": tick,
        "pov": pov,
        "frozen_prefix_sha256": frozen_prefix_sha256,
        "history_violations": hist_v,
        "actor_panels": actor_panels,
        "relations": rel_lines,
        "epistemic": epi,
        "clue_alerts": clue_alerts,
        "offscreen_rumors": rumors,
        "markdown": "\n".join(md),
    }


def _event_resource_keys(ev: dict) -> tuple:
    """提取单条事件读写的因果键（reads, writes）用于自动构图。

    键的粒度决定改纲波及面还能不能用：主角的每条 STATE_SET / RESOURCE_DELTA / INJURY_* 若都写同一个粗键
    entity:主角，那么改主角任意一条事件，其后所有主角事件都会被串进同一条因果链，「零因果耦合安全章」恒为 0。
    因此：
      - 细粒度状态各成一键：state:<实体>:<键>、resource:<实体>:<资源>、injury:<实体>:<伤名>、power:<实体>、location:<实体>；
      - 粗键 entity:<实体> 只表示「存在 / 存亡」（ENTITY_UPSERT / ENTITY_DIE / ENTITY_REVIVE）；
      - actor 只读粗键——一个人还能不能行动取决于他是否活着，而不取决于别人给他设过哪些状态。
    """
    et = str(ev.get("type") or "").upper()
    actor = str(ev.get("actor") or "").strip()
    target = str(ev.get("target") or "").strip()
    p = ev.get("payload") or {}
    reads, writes = set(), set()

    def _rw(key):
        if key:
            reads.add(key)
            writes.add(key)

    if actor:
        reads.add(f"entity:{actor}")
    if et in ("ENTITY_UPSERT", "ENTITY_DIE", "ENTITY_REVIVE"):
        _rw(f"entity:{str(p.get('id') or target or actor).strip()}")
    elif et == "ENTITY_MOVE":
        _rw(f"location:{actor or target}")
    elif et == "POWER_SET":
        _rw(f"power:{target or actor}")
    elif et == "RESOURCE_DELTA":
        res_key = str(p.get("resource") or p.get("key") or "").strip()
        _rw(f"resource:{actor or target}" + (f":{res_key}" if res_key else ""))
    elif et in ("INJURY_ADD", "INJURY_HEAL"):
        label = str(p.get("injury") or p.get("label") or "").strip()
        _rw(f"injury:{target or actor}" + (f":{label}" if label else ""))
    elif et == "STATE_SET":
        state_key = str(p.get("key") or "").strip()
        _rw(f"state:{target or actor}" + (f":{state_key}" if state_key else ""))
    elif et in ("ITEM_UPSERT", "ITEM_TRANSFER", "ITEM_CONSUME"):
        iid = str(p.get("item_id") or p.get("id") or target).strip()
        if iid:
            writes.add(f"item:{iid}")
            reads.add(f"item:{iid}")
        for ow in (p.get("from_owner"), p.get("to_owner"), p.get("owner")):
            if ow:
                writes.add(f"entity:{ow}")
                reads.add(f"entity:{ow}")
    elif et in ("FACT_ASSERT", "BELIEF_SET", "READER_LEARN"):
        fid = str(p.get("fact_id") or target).strip()
        if fid:
            writes.add(f"fact:{fid}")
            reads.add(f"fact:{fid}")
    elif et in ("FORESHADOW_PLANT", "FORESHADOW_ECHO", "FORESHADOW_PAYOFF"):
        fid = str(p.get("id") or target).strip()
        if fid:
            writes.add(f"clue:{fid}")
            reads.add(f"clue:{fid}")
    elif et == "RELATION_DELTA":
        src = actor or str(p.get("src") or "").strip()
        dst = target or str(p.get("dst") or "").strip()
        if src and dst:
            writes.add(f"rel:{src}->{dst}")
            reads.add(f"rel:{src}->{dst}")
    elif et in ("FACTION_UPSERT", "OFFSCREEN_TICK"):
        fid = str(p.get("faction_id") or p.get("id") or actor).strip()
        if fid:
            writes.add(f"faction:{fid}")
            reads.add(f"faction:{fid}")
    return reads, writes


def _depends_on_list(ev: dict) -> list:
    """事件的 depends_on 规范成字符串列表。

    手写成单个字符串（"E00003" 或 "E00003,E00004"）时按分隔符拆开——直接迭代字符串会把每个字符
    都当成一条「目标不存在的悬空引用」，并把该事件所在章无条件并入波及；其它非列表写法视为无依赖。
    """
    deps = ev.get("depends_on")
    if deps is None or deps == "":
        return []
    if isinstance(deps, str):
        return [x for x in re.split(r"[,，;；\s]+", deps.strip()) if x]
    if isinstance(deps, (list, tuple, set)):
        return [str(x).strip() for x in deps if str(x).strip()]
    return []


def _prose_chapters_without_events(cfg, event_chapters: set) -> list:
    """复用 ctx_prose_review.scan_prose_dir 扫描各卷正文目录，返回有正文但 ledger 无事件的 (卷, 章) 列表。"""
    try:
        import ctx_prose_review
    except Exception:
        return []
    prose_set = set()
    for v in range(1, max(1, cfg.volume_count()) + 1):
        for ch in ctx_prose_review.scan_prose_dir(cfg.prose_dir(v)):
            prose_set.add((int(v), int(ch)))
    return sorted(prose_set - set(event_chapters))


def analyze_retcon_impact(cfg, target_event_id: str) -> dict:
    """Event DAG 改纲蝴蝶效应静态分析 + 安全章数学证明（0-Token）。"""
    events = wk.load_events(cfg)
    ev_map = {str(e["event_id"]): e for e in events}
    if target_event_id not in ev_map:
        return {"ok": False, "error": f"找不到事件 ID：{target_event_id}"}

    # Build directed causal graph:
    # 1) explicit depends_on edges
    # 2) implicit temporal dataflow edges: earlier write(K) -> later read/write(K)
    adj = {str(e["event_id"]): set() for e in events}
    last_writers = {}
    cap_warned = False
    dangling_refs = []  # (event_id, 悬空目标)：depends_on 指向不存在的事件，不静默丢弃
    for ev in events:
        eid = str(ev["event_id"])
        for dep in _depends_on_list(ev):
            if dep in adj and dep != eid:
                adj[dep].add(eid)
            elif dep not in adj:
                dangling_refs.append((eid, dep))
        reads, writes = _event_resource_keys(ev)
        for k in reads | writes:
            writers = last_writers.setdefault(k, deque(maxlen=CAUSAL_WRITER_CAP))
            if len(writers) >= writers.maxlen and not cap_warned:
                cap_warned = True
                sys.stderr.write(
                    f"[RETCON_DAG][WARNING] 存在超过 {CAUSAL_WRITER_CAP} 个历史写者的因果键，"
                    f"已截断连边至最近 {CAUSAL_WRITER_CAP} 个写者（保持最近写者优先，更早写者不再连边，波及范围为近似）。\n"
                )
            for prev_w in writers:
                if prev_w != eid:
                    adj[prev_w].add(eid)
        for k in writes:
            last_writers.setdefault(k, deque(maxlen=CAUSAL_WRITER_CAP)).append(eid)

    # BFS forward propagation from target_event_id
    visited = {target_event_id}
    direct = sorted(adj.get(target_event_id, set()))
    q = deque([target_event_id])
    while q:
        cur = q.popleft()
        for nxt in sorted(adj.get(cur, set())):
            if nxt not in visited:
                visited.add(nxt)
                q.append(nxt)

    affected_events = [ev_map[eid] for eid in visited]
    affected_events.sort(key=lambda e: (int(e["tick"]), str(e["event_id"])))
    all_chapters = sorted({(int(e["volume"]), int(e["chapter"])) for e in events if int(e["chapter"]) > 0})
    events_by_chapter = {}  # 按章分组一次，避免 surgical_plan 里「波及章数 × 波及事件数」的嵌套推导
    for e in affected_events:
        if int(e["chapter"]) > 0:
            events_by_chapter.setdefault((int(e["volume"]), int(e["chapter"])), []).append(e["event_id"])
    affected_chapters = sorted(events_by_chapter)

    # 悬空 depends_on 不静默丢弃：输出警告并把引用方所在章视为受影响
    if dangling_refs:
        preview = "；".join(f"{e_id}->{dep}" for e_id, dep in dangling_refs[:8])
        more = f"（等共 {len(dangling_refs)} 条）" if len(dangling_refs) > 8 else ""
        sys.stderr.write(f"[RETCON_DAG][WARNING] 检测到悬空 depends_on 引用（目标事件不存在）：{preview}{more}\n")
    dangling_chs = set()
    for ref_eid, _dep in dangling_refs:
        ref_ev = ev_map.get(ref_eid)
        if ref_ev and int(ref_ev.get("chapter", 0)) > 0:
            dangling_chs.add((int(ref_ev["volume"]), int(ref_ev["chapter"])))
    affected_chapters = sorted(set(affected_chapters) | dangling_chs)

    # Ledger 覆盖检查（口径同 world_kernel.world_ledger_coverage / manuscript_audit Map 阶段用法）：
    # 有正文但 ledger 无事件的章不纳入 proven_safe——仅有创世桩或部分章漏写事件时，安全证明不成立，须警告列出
    uncovered_prose = _prose_chapters_without_events(cfg, set(all_chapters))
    if uncovered_prose:
        preview = ", ".join(f"卷{v}第{c}章" for v, c in uncovered_prose[:12])
        more = f" 等共 {len(uncovered_prose)} 章" if len(uncovered_prose) > 12 else ""
        sys.stderr.write(
            f"[RETCON_COVERAGE][WARNING] 以下章节有正文但 ledger 无事件，不纳入安全证明（防止静默误判安全）：{preview}{more}；"
            "请先补建事件流（如 manuscript_audit 的 Map 阶段）后重新分析。\n"
        )
    affected_set = set(affected_chapters)
    proven_safe_chapters = [c for c in all_chapters if c not in affected_set and c not in set(uncovered_prose)]

    return {
        "ok": True,
        "target_event": ev_map[target_event_id],
        "direct_dependents": direct,
        "affected_event_ids": [e["event_id"] for e in affected_events],
        "affected_chapters": [{"volume": v, "chapter": c} for v, c in affected_chapters],
        "proven_safe_chapters": [{"volume": v, "chapter": c} for v, c in proven_safe_chapters],
        "uncovered_prose_chapters": [{"volume": v, "chapter": c} for v, c in uncovered_prose],
        "dangling_depends_on": [{"event_id": e_id, "missing_target": dep} for e_id, dep in dangling_refs],
        "blast_radius_ratio": round(len(affected_chapters) / max(1, len(all_chapters)), 4),
        "surgical_plan": [
            {
                "volume": v,
                "chapter": c,
                "events": events_by_chapter.get((v, c), []),
                "action": "生成局部 fix_order 并执行接缝连贯性回归",
            }
            for v, c in affected_chapters
        ],
    }


# ==============================================================================
# v2.1 六模块闭环边载荷协议：
#   01 Beat Spec JSON / 03 Wargame Action Lock / 05 Verified AST / 4-Step MVCC Retcon Loop
# ==============================================================================


def beat_spec_path(cfg, volume: int, chapter: int) -> Path:
    return cfg.volume_work_dir(volume) / "ctx" / f"beat_spec_ch{int(chapter):03d}.json"


def action_lock_path(cfg, volume: int, chapter: int) -> Path:
    return cfg.volume_work_dir(volume) / "ctx" / f"action_lock_ch{int(chapter):03d}.json"


def compile_beat_spec(
    cfg,
    volume: int,
    chapter: int,
    pov: str = "",
    present_actors=None,
    pacing_directives=None,
    clue_alerts=None,
    broken_asserts=None,
    save: bool = False,
) -> dict:
    """01 · 节拍与张力规划器：编译标准 Beat Spec JSON（常规正向模式 或 改纲 Outline Patch 模式）。"""
    import ctx_prose_review
    import narrative_telemetry as nt
    from ctx_lib import Outline

    tick = wk.chapter_to_tick(cfg, volume, chapter)
    pov = str(pov or (cfg.book or {}).get("protagonist") or "").strip()
    o = Outline(volume, cfg)
    ch_meta = o.chapters.get(chapter) if (o.ok and chapter in o.chapters) else None
    ch_title = ch_meta["name"] if ch_meta else f"第{chapter}章"
    plot_raw = (ch_meta["f"].get("剧情") or "").strip() if ch_meta else ""
    hook_raw = (ch_meta["f"].get("章末钩子") or "").strip() if ch_meta else ""
    actors = list(dict.fromkeys([a for a in ([pov] + list(present_actors or (ch_meta["names"] if ch_meta else []))) if str(a).strip()]))

    # Auto-compute recent 15-chapter pacing PID & Chekhov radar if not explicitly supplied
    if pacing_directives is None:
        scanned = ctx_prose_review.scan_prose_dir(cfg.prose_dir(volume))
        prev_chs = sorted(c for c in scanned if max(1, chapter - 15) <= c < chapter)
        sigs = [dict(nt.measure_chapter_signals(scanned[c]), chapter=c) for c in prev_chs]
        pid = nt.compute_pacing_pid(sigs, total_chapters=cfg.volume_total_chapters(volume)) if sigs else {"directives": []}
        pacing_directives = pid.get("directives") or []
    if clue_alerts is None:
        clue_alerts = nt.scan_foreshadowing_radar(cfg, tick).get("alerts") if wk.has_world_ledger(cfg) else []

    lane_info = nt.route_chapter_lane(cfg, volume, chapter, pacing_directives, clue_alerts)
    min_c = int((cfg.style or {}).get("prose_chars_min", 2000))
    max_c = int((cfg.style or {}).get("prose_chars_max", 8000))
    target_c = min(max_c, max(min_c, 4200 if lane_info["lane"] == "S" else (3400 if lane_info["lane"] == "A" else 3000)))

    mode = "retcon" if broken_asserts else "forward"
    need_decomp = any(d.get("code") == "FORCE_DECOMPRESSION" for d in pacing_directives)
    need_escalate = any(d.get("code") == "MANDATE_ESCALATION_OR_PAYOFF" for d in pacing_directives)
    echoes = [c for c in (clue_alerts or []) if c.get("state") in ("NEEDS_SUBTLE_ECHO", "CRITICAL_OVERDUE") or c.get("level") in ("NEEDS_SUBTLE_ECHO", "CRITICAL_OVERDUE")]

    # Split chapter into 4 structured dramatic beats with explicit per-beat char budgets
    b1_budget = int(target_c * 0.22)
    b2_budget = int(target_c * 0.30)
    b3_budget = int(target_c * 0.28)
    b4_budget = max(400, target_c - b1_budget - b2_budget - b3_budget)

    beats = [
        {
            "seq": 1,
            "role": "日常缓冲切入" if need_decomp else "起手冲突与场景锚定",
            "max_chars": b1_budget,
            "objective": f"以动作/感官切入（禁裸日期），落实细纲前半：{plot_raw[:90] or '建立当下处境与人物动机'}",
            "locks": ["首段禁裸日期", f"严格锁死 POV={pov}"],
        },
        {
            "seq": 2,
            "role": "改纲断言修补节拍" if mode == "retcon" else ("信息博弈与阻力升级" if not need_decomp else "人物私下对话与线索盘点"),
            "max_chars": b2_budget,
            "objective": (
                "修复失效断言：" + "；".join(str(x.get("violation", x))[:80] for x in (broken_asserts or [])[:3])
                if mode == "retcon"
                else (plot_raw[90:200] or "推进核心冲突，呈现具体代价与信息差博弈")
            ),
            "locks": ["不泄露 POV 未知秘密", "人物对白贴合声纹卡"],
        },
        {
            "seq": 3,
            "role": "高潮反转/兑现爽点" if need_escalate else "局部转折与伏笔微回响",
            "max_chars": b3_budget,
            "objective": (
                (plot_raw[200:320] or "制造局面反转或情感落点")
                + (f"；插入微回响：{echoes[0]['id']}({echoes[0]['summary']})" if echoes else "")
            ),
            "locks": [f"微回响注入:{echoes[0]['id']}" for _ in range(1) if echoes] + ["句长突发性拉开反差"],
        },
        {
            "seq": 4,
            "role": "收束与章末钩子落地",
            "max_chars": b4_budget,
            "objective": f"完成本章闭环并在末段逐字落位章末钩子：{hook_raw or '留出悬念或未决动作'}",
            "locks": ["严禁抢写下章预告", "逐字落位章末钩子"] if hook_raw else ["严禁抢写下章预告"],
        },
    ]

    spec = {
        "schema": "novel-forge.beat_spec.v1",
        "mode": mode,
        "volume": volume,
        "chapter": chapter,
        "tick": tick,
        "title": ch_title,
        "pov": pov,
        "present_actors": actors,
        "lane": lane_info["lane"],
        "lane_routing": lane_info,
        "char_budget": {"min": min_c, "max": max_c, "target": target_c},
        "beats": beats,
        "anti_collapse_locks": {
            "fatigue_damper_active": need_decomp,
            "escalation_mandate_active": need_escalate,
            "pacing_directives": pacing_directives,
            "mandatory_subtle_echoes": echoes[:3],
            "broken_asserts_to_repair": list(broken_asserts or []),
        },
    }
    if save:
        p = beat_spec_path(cfg, volume, chapter)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        spec["saved_to"] = cfg.rel_posix(p)
    return spec


def compile_wargame_sandbox(
    cfg,
    volume: int,
    chapter: int,
    actors: list,
    conflict_scene: str = "",
    stakes_map: dict = None,
) -> dict:
    """03 · 零和博弈推演沙盘：按角色内存级硬隔离私有情报子集（严禁反派读取主角底牌/大纲剧透）。"""
    tick = wk.chapter_to_tick(cfg, volume, chapter)
    conn, _, _ = wk.materialize(cfg, up_to_tick=max(0, tick - 1))
    stakes_map = stakes_map or {}
    dossiers = {}

    for raw_actor in actors:
        actor = str(raw_actor).strip()
        if not actor:
            continue
        row = conn.execute(
            "SELECT id, name, alive, location, power_tier, resources_json, injuries_json, status_json FROM entities WHERE id=? OR name=?",
            (actor, actor),
        ).fetchone()
        ent_id = row[0] if row else actor
        inv = [
            {"id": ir[0], "name": ir[1], "durability": ir[2]}
            for ir in conn.execute("SELECT id, name, durability FROM items WHERE owner=? AND consumed=0 ORDER BY id", (ent_id,)).fetchall()
        ]
        epi = wk.query_epistemic_view(conn, ent_id)
        # HARD ISOLATION: Only known + suspected + actor's own believed_value for false beliefs!
        # NEVER include forbidden_secrets, ground truth of false beliefs, or other actors' inventory/secrets!
        # false_beliefs 绝不允许回退到 summary——summary 是客观真值，回退等于把真值以 assumed_true 塞进对手情报包泄密；
        # believed_value 缺失说明该角色对误判事实没有主观版本，直接跳过整条以守住上方硬隔离承诺。
        private_knowledge = (
            [{"fact_id": x["fact_id"], "info": x["summary"], "certainty": "known"} for x in epi["known"]]
            + [{"fact_id": x["fact_id"], "info": x["summary"], "certainty": "suspected"} for x in epi["suspected"]]
            + [{"fact_id": x["fact_id"], "info": x["believed_value"], "certainty": "assumed_true"}
               for x in epi["false_beliefs"] if x.get("believed_value")]
        )
        rels = [
            {"target": r[0], "score": r[1], "label": r[2]}
            for r in conn.execute("SELECT dst, score, label FROM relations WHERE src=? ORDER BY dst", (ent_id,)).fetchall()
        ]
        dossiers[ent_id] = {
            "actor": ent_id,
            "alive": bool(row[2]) if row else True,
            "location": row[3] if row else "",
            "power_tier": row[4] if row else 0,
            "resources": json.loads(row[5]) if row else {},
            "injuries": json.loads(row[6]) if row else [],
            "inventory": inv,
            "relations": rels,
            "private_knowledge": private_knowledge,
            "stake_and_goal": str(stakes_map.get(ent_id) or stakes_map.get(actor) or "在当前有限情报下争取己方最大利益"),
            "isolation_guarantee": "HARD_EPISTEMIC_ISOLATED",
        }
    conn.close()

    return {
        "schema": "novel-forge.wargame_sandbox.v1",
        "volume": volume,
        "chapter": chapter,
        "tick": tick,
        "conflict_scene": conflict_scene,
        "actors": list(dossiers.keys()),
        "isolated_dossiers": dossiers,
        "expected_output_schema": {
            "locked_actions": [{"actor": "str", "action": "str", "cost": "str", "info_exposed": ["fact_id"]}],
            "info_exposure_boundaries": ["不得提前暴露的底牌说明"],
            "planned_events": ["遵循 world_kernel 事件格式的原子事务列表"],
        },
    }


def validate_and_save_action_lock(cfg, volume: int, chapter: int, lock_spec: dict, save: bool = True) -> dict:
    """校验并落盘 03→04 Action Lock JSON（纳什均衡剧情定稿指令，0-Token 预演不变量）。"""
    tick = wk.chapter_to_tick(cfg, volume, chapter)
    planned_evs = list(lock_spec.get("planned_events") or [])
    dry = dry_run_contract(cfg, {
        "volume": volume,
        "chapter": chapter,
        "tick": tick,
        "pov": lock_spec.get("pov") or (cfg.book or {}).get("protagonist") or "",
        "require": lock_spec.get("require") or [],
        "ensure": planned_evs,
    })
    res = {
        "schema": "novel-forge.action_lock.v1",
        "ok": dry["ok"],
        "volume": volume,
        "chapter": chapter,
        "tick": tick,
        "locked_actions": list(lock_spec.get("locked_actions") or []),
        "info_exposure_boundaries": list(lock_spec.get("info_exposure_boundaries") or []),
        "planned_events": planned_evs,
        "violations": dry["violations"],
        "risk_level": dry["risk_level"],
    }
    if save and dry["ok"]:
        p = action_lock_path(cfg, volume, chapter)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        res["saved_to"] = cfg.rel_posix(p)
    return res


def format_action_lock_markdown(lock_data: dict) -> str:
    """将落盘的 Action Lock 转为紧致 Markdown 块供主笔强制遵从。"""
    lines = [f"> **Action Lock 博弈定稿指令（风险={lock_data.get('risk_level', 'GREEN')}｜主笔必须严格执行以下交互与代价边界）**"]
    for i, act in enumerate(lock_data.get("locked_actions") or [], 1):
        if isinstance(act, dict):
            cost = f"（代价：{act['cost']}）" if act.get("cost") else ""
            lines.append(f"- 动作 {i} · `{act.get('actor', '')}`：{act.get('action', '')}{cost}")
        else:
            lines.append(f"- 动作 {i}：{act}")
    for b in (lock_data.get("info_exposure_boundaries") or []):
        lines.append(f"- 信息暴露红线：{b}")
    return "\n".join(lines)


def emit_verified_ast(cfg, volume: int, chapter: int, prose_path, contract: dict = None) -> dict:
    """05 · 叙事静态检查器（Narrative LSP）：输出红线（阻塞打回 04）与黄线（文风/POV/过度解释/口头禅提示），放行 Verified AST。"""
    import manuscript_qc as mqc
    import narrative_telemetry as nt
    import prose_guards
    import style_profiler

    p = Path(prose_path)
    if not p.exists():
        return {"verified": False, "route": "LSP_REJECT_TO_04", "diagnostics": [{"line": 1, "severity": "error", "code": "MISSING_FILE", "message": f"找不到正文：{p}"}], "ast": None}

    raw = p.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
    lines = raw.splitlines()
    title = lines[0].lstrip("#").strip() if lines and lines[0].startswith("#") else f"第 {chapter} 章"

    diagnostics = []
    guard_cfg = prose_guards.load_guard_config(cfg, volume)
    g_issues, _ = prose_guards.run_guards(lines, chapter, guard_cfg)
    for gi in g_issues:
        m = re.match(r"^L0*(\d+):\s*(.*)$", gi)
        diagnostics.append({"line": int(m.group(1)) if m else 1, "severity": "error", "code": "PROSE_GUARD", "message": m.group(2) if m else gi})

    rec = None
    if contract:
        rec = reconcile_prose_contract(cfg, p, contract)
        for err in rec.get("errors") or []:
            m = re.match(r"^L0*(\d+):\s*(.*)$", err)
            code = "EPISTEMIC_LEAK" if "EPISTEMIC_LEAK" in err else "CONTRACT_UNFULFILLED"
            diagnostics.append({"line": int(m.group(1)) if m else 1, "severity": "error", "code": code, "message": m.group(2) if m else err})

    sig = nt.measure_chapter_signals(p)
    min_c = int((cfg.style or {}).get("prose_chars_min", 2000))
    max_c = int((cfg.style or {}).get("prose_chars_max", 8000))
    if bool((cfg.style or {}).get("enforce_prose_chars", True)) and not (min_c <= sig["chars"] <= max_c):
        diagnostics.append({"line": 1, "severity": "error", "code": "WORD_COUNT_GATE", "message": f"净字数 {sig['chars']} 超出 [{min_c}, {max_c}] 区间"})

    # Yellow-line advisory diagnostics (non-blocking): POV drift, Tell-Don't-Show, intra-chapter tics, style baseline drift
    raw_lines, body_paras = mqc._clean_body_lines(raw)
    ch_obj = {
        "global_idx": 1, "volume": volume, "chapter": chapter, "title": title,
        "file": p.name, "lines": raw_lines, "body_paras": body_paras,
        "body": "\n".join(body_paras), "chars": sig["chars"],
    }
    reg_names, mined_names, _, _ = mqc._collect_registered_entities(cfg, [ch_obj])
    pov_name = str((contract or {}).get("pov") or (cfg.book or {}).get("protagonist") or "")
    micro = mqc.detect_micro_prose_signals(
        [ch_obj],
        pov_mode=str((cfg.book or {}).get("pov_mode") or "third_limited"),
        default_pov=pov_name,
        known_cast=reg_names | mined_names,
        alias_map=mqc._alias_to_canon_map(cfg),  # 按角色比对：非视点角色的别名越界同样报，视点人物自己的别名不误报
    )
    for pa in micro["pov_drift_alerts"][:10]:
        diagnostics.append({
            "line": pa["line"], "severity": "warning", "code": "POV_HEAD_HOP",
            "message": f"疑似限知视角偏移：非视点「{pa['actor']}」直连内心词「{pa['trigger']}」",
        })
    for ta in micro["tell_dont_show_alerts"][:10]:
        diagnostics.append({
            "line": ta["line"], "severity": "warning", "code": "TELL_DONT_SHOW",
            "message": f"抽象情绪过度解释「{ta['phrase']}」，建议改为动作/神态/感官呈现",
        })
    tic_res = mqc.detect_tic_heatmap(
        [ch_obj],
        watch_words=(cfg.qc or {}).get("tic_watch_words"),
        threshold=int((cfg.qc or {}).get("tic_repeat_threshold", 5)),
        entity_names=reg_names | mined_names,
    )
    if tic_res["hot_chapters"]:
        for hs in tic_res["hot_chapters"][0]["hotspots"][:5]:
            diagnostics.append({
                "line": 1, "severity": "warning", "code": "TIC_HOTSPOT",
                "message": f"单章高频口头禅/水词「{hs['term']}」重复 {hs['count']} 次",
            })
    for da in style_profiler.evaluate_drift(style_profiler.measure_text(raw, cfg), cfg):
        diagnostics.append({"line": 1, "severity": "warning", "code": "STYLE_DRIFT", "message": da})

    has_error = any(d["severity"] == "error" for d in diagnostics)
    if has_error:
        return {
            "schema": "novel-forge.lsp_result.v1",
            "verified": False,
            "route": "LSP_REJECT_TO_04",
            "diagnostics": diagnostics,
            "ast": None,
        }

    return {
        "schema": "novel-forge.verified_ast.v1",
        "verified": True,
        "route": "FORWARD_TO_06_DIFF_COMMIT",
        "diagnostics": diagnostics,
        "ast": {
            "volume": volume,
            "chapter": chapter,
            "tick": wk.chapter_to_tick(cfg, volume, chapter),
            "title": title,
            "chars": sig["chars"],
            "paragraphs": sig["paragraphs"],
            "pacing_vector": sig["vector"],
            "contract_fulfilled": rec.get("fulfilled", []) if rec else [],
            "sha256": hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24],
        },
    }


def simulate_retcon_branch(
    cfg,
    anchor_event_id: str,
    replacement_event: dict = None,
    delete_anchor: bool = False,
    export_branch_path=None,
) -> dict:
    """四步改纲蝴蝶效应重构闭环（0-Token）：
      Step 1 (06→02 MVCC Branch)：克隆平行事件分支，在 Rewrite Anchor 替换/删除而不污染主干；
      Step 2 (02→05 Event DAG)：计算因果依赖波及范围与零耦合安全章；
      Step 3 (05→01 Broken Asserts)：在平行分支真实重放下游事件并跑全套 Narrative LSP 断言（先重放原时间线收集基线违规做差集，只报新增破坏），精准分离“真正崩溃章”与“仅关联但仍合法章”；
      Step 4 (01→02 Outline Patch)：仅为 Broken Asserts 章节自动编译最小改动 Beat Spec 修补单。
    """
    orig_events = wk.load_events(cfg)
    anchor_idx = next((i for i, e in enumerate(orig_events) if str(e.get("event_id")) == anchor_event_id), None)
    if anchor_idx is None:
        return {"ok": False, "error": f"找不到 Rewrite Anchor 事件：{anchor_event_id}"}

    anchor_ev = orig_events[anchor_idx]

    # Step 1: Clone MVCC parallel branch in memory
    branch_events = []
    for i, ev in enumerate(orig_events):
        if i == anchor_idx:
            if delete_anchor:
                continue
            if replacement_event is not None:
                rep = dict(anchor_ev)
                rep.update(replacement_event)
                rep["event_id"] = anchor_event_id
                rep["source"] = "retcon"
                branch_events.append(rep)
            else:
                branch_events.append(dict(ev))
        else:
            branch_events.append(dict(ev))

    exported_to = None
    if export_branch_path:
        bp = Path(export_branch_path)
        if not bp.is_absolute():
            bp = cfg.root / bp
        bp.parent.mkdir(parents=True, exist_ok=True)
        bp.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in branch_events) + "\n", encoding="utf-8", newline="\n")
        exported_to = cfg.rel_posix(bp)

    # Step 2: Event DAG static analysis on original timeline
    dag_info = analyze_retcon_impact(cfg, anchor_event_id)

    # Step 3: Replay parallel branch through Narrative LSP (SQLite + World Invariants) to capture exact Broken Asserts
    # 先重放原时间线收集基线违规集合：存量违规（原时间线本来就有）不算本次改纲的破坏，
    # 分支违规与基线做差集后才是 broken_asserts——否则 inspect 模式（零改动）也会把存量违规误报为 broken_chapters。
    import sqlite3
    rules = wk.load_world_rules(cfg)
    base_conn = sqlite3.connect(":memory:")
    base_conn.executescript(wk.SCHEMA_SQL)
    baseline_violations = set()
    for ev in orig_events:
        for vmsg in wk.apply_event_to_db(base_conn, ev, rules):
            baseline_violations.add(vmsg)
    base_conn.close()

    conn = sqlite3.connect(":memory:")
    conn.executescript(wk.SCHEMA_SQL)
    broken_asserts = []
    for ev in branch_events:
        vs = wk.apply_event_to_db(conn, ev, rules)
        for vmsg in vs:
            if vmsg in baseline_violations:
                continue  # 与原时间线逐字相同的存量违规，非本次改纲新增
            broken_asserts.append({
                "event_id": ev.get("event_id"),
                "volume": int(ev.get("volume", 1)),
                "chapter": int(ev.get("chapter", 0)),
                "tick": int(ev.get("tick", 0)),
                "violation": vmsg,
            })
    conn.close()

    broken_by_ch = {}
    for ba in broken_asserts:
        broken_by_ch.setdefault((ba["volume"], ba["chapter"]), []).append(ba)

    # Step 4: Compile Outline Patch (Beat Spec in retcon mode) ONLY for truly broken downstream chapters
    outline_patches = []
    for (v_num, c_num), ch_asserts in sorted(broken_by_ch.items()):
        if c_num <= 0:
            continue
        bs = compile_beat_spec(cfg, v_num, c_num, broken_asserts=ch_asserts, save=False)
        outline_patches.append({
            "volume": v_num,
            "chapter": c_num,
            "broken_count": len(ch_asserts),
            "broken_asserts": ch_asserts,
            "beat_spec_patch": bs,
        })

    broken_ch_set = {(v, c) for v, c in broken_by_ch if c > 0}
    dag_aff_set = {(c["volume"], c["chapter"]) for c in dag_info.get("affected_chapters") or []}
    soft_review_chs = sorted(dag_aff_set - broken_ch_set)

    # 差集为空（如 inspect 模式零改动）时明确输出「无新增断言破坏」，不再让上层把存量违规当修补依据
    retcon_note = "本次改纲无新增断言破坏" if not broken_asserts else f"检测到 {len(broken_asserts)} 条新增断言破坏"

    return {
        "schema": "novel-forge.retcon_branch.v1",
        "ok": True,
        "mode": "retcon_4step",
        "retcon_note": retcon_note,
        "anchor_event": anchor_ev,
        "operation": "delete" if delete_anchor else ("replace" if replacement_event is not None else "inspect"),
        "mvcc_branch": {"event_count": len(branch_events), "exported_to": exported_to},
        "event_dag": {
            "affected_chapters": dag_info.get("affected_chapters", []),
            "proven_safe_chapters": dag_info.get("proven_safe_chapters", []),
            "blast_radius_ratio": dag_info.get("blast_radius_ratio", 0.0),
            # 账本覆盖缺口与悬空依赖必须进 JSON：只消费 JSON 的调用方（MCP / 工作流）看不到 stderr 警告，
            # 「5 章正文零账本覆盖」与「账本完整」的输出不能一模一样
            "uncovered_prose_chapters": dag_info.get("uncovered_prose_chapters", []),
            "dangling_depends_on": dag_info.get("dangling_depends_on", []),
        },
        "broken_asserts": broken_asserts,
        "broken_chapters": [{"volume": v, "chapter": c} for v, c in sorted(broken_ch_set)],
        "soft_review_chapters": [{"volume": v, "chapter": c} for v, c in soft_review_chs],
        "outline_patches": outline_patches,
    }
