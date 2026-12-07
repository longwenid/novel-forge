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
4. KV-Cache 双区对齐 + 最小因果光锥（compile_light_cone）：
   - 冻结前缀区（带稳定 SHA-256，全卷字节一致以吃满 Prompt Cache 折扣）；
   - 最小因果光锥后缀区（仅裁取本场在场角色面板 + POV 三层认知雾 + 到期伏笔微回响 + 幕后世界传闻）；
5. 改纲蝴蝶效应静态分析与安全章数学证明（analyze_retcon_impact）：
   基于显式 depends_on + 实体/道具/事实读写因果边构建 Event DAG，计算受影响最小章节集合并证明其余章节零因果耦合。
"""
import hashlib
import json
import math
import re
from collections import deque
from pathlib import Path

import world_kernel as wk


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
    """编译 KV-Cache 双区对齐包：冻结前缀哈希 + 最小因果光锥动态切片（0-Token）。"""
    tick = wk.chapter_to_tick(cfg, volume, chapter)
    pov = str(pov or (cfg.book or {}).get("protagonist") or "").strip()
    conn, hist_v, rules = wk.materialize(cfg, up_to_tick=max(0, tick - 1))

    # 1. Frozen Prefix Zone (canonicalized & deterministic across an entire volume -> maximizes KV-Cache hits)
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
            res_s = "、".join(f"{k}:{v}" for k, v in ap["resources"].items()) or "无"
            inj_s = "、".join(ap["injuries"]) or "无"
            inv_s = "、".join(ap["inventory"]) or "无"
            md.append(f"  - `{ap['name']}`（{st_tag}｜位置：{ap['location'] or '未知'}｜战力：{ap['power_tier']}｜资源：{res_s}｜伤势：{inj_s}｜持有：{inv_s}）")
    if rel_lines:
        md.append("- **同场关系量化**：" + "；".join(rel_lines))
    if epi.get("known"):
        md.append("- **POV 已知事实**：" + "；".join(f"`{x['fact_id']}` {x['summary']}" for x in epi["known"][-6:]))
    if epi.get("false_beliefs"):
        md.append("- **POV 当前误判（按此误判演，切勿写穿）**：" + "；".join(f"`{x['fact_id']}` 误信「{x['believed_value'] or x['summary']}」" for x in epi["false_beliefs"]))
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
    """提取单条事件读写的因果键（reads, writes）用于自动构图。"""
    et = str(ev.get("type") or "").upper()
    actor = str(ev.get("actor") or "").strip()
    target = str(ev.get("target") or "").strip()
    p = ev.get("payload") or {}
    reads, writes = set(), set()

    if actor:
        reads.add(f"entity:{actor}")
    if et in ("ENTITY_UPSERT", "ENTITY_MOVE", "ENTITY_DIE", "ENTITY_REVIVE", "POWER_SET", "RESOURCE_DELTA", "INJURY_ADD", "INJURY_HEAL", "STATE_SET"):
        ent = str(p.get("id") or target or actor).strip()
        if ent:
            writes.add(f"entity:{ent}")
            reads.add(f"entity:{ent}")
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
    for ev in events:
        eid = str(ev["event_id"])
        for dep in (ev.get("depends_on") or []):
            dep = str(dep)
            if dep in adj and dep != eid:
                adj[dep].add(eid)
        reads, writes = _event_resource_keys(ev)
        for k in reads | writes:
            for prev_w in last_writers.get(k, []):
                if prev_w != eid:
                    adj[prev_w].add(eid)
        for k in writes:
            last_writers.setdefault(k, []).append(eid)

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
    affected_chapters = sorted({(int(e["volume"]), int(e["chapter"])) for e in affected_events if int(e["chapter"]) > 0})
    affected_set = set(affected_chapters)
    proven_safe_chapters = [c for c in all_chapters if c not in affected_set]

    return {
        "ok": True,
        "target_event": ev_map[target_event_id],
        "direct_dependents": direct,
        "affected_event_ids": [e["event_id"] for e in affected_events],
        "affected_chapters": [{"volume": v, "chapter": c} for v, c in affected_chapters],
        "proven_safe_chapters": [{"volume": v, "chapter": c} for v, c in proven_safe_chapters],
        "blast_radius_ratio": round(len(affected_chapters) / max(1, len(all_chapters)), 4),
        "surgical_plan": [
            {
                "volume": v,
                "chapter": c,
                "events": [e["event_id"] for e in affected_events if int(e["volume"]) == v and int(e["chapter"]) == c],
                "action": "生成局部 fix_order 并执行接缝连贯性回归",
            }
            for v, c in affected_chapters
        ],
    }
