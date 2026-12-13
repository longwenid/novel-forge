# -*- coding: utf-8 -*-
"""Novel Forge v2 活体衍生资产编译器（0-Token 纯 Python stdlib，100% 离线零外部 CDN）。

同一颗事件溯源世界内核，一源多端零幻觉编译输出：
1. 防剧透动态读者百科（build_antispoiler_wiki）：
   编译成单文件离线 HTML（`release/<书名>_防剧透百科.html`），内置「当前阅读进度：第 X 章」进度滑块。
   拖动滑块时，纯本地 JS 实时重放 `tick <= X` 的事件流，自动隐藏第 X+1 章之后出场的人物、死亡反转、道具易主与尚未向读者公开的秘密。
2. 多模态伴生资产清单（export_companion_manifest）：
   为指定卷章抽取 L1 实时外观/伤势/道具状态 + L3 情绪节奏曲线与建议配乐 BPM + 角色对白分轨表，
   可直接投喂有声书 TTS 或短剧/漫剧资产管线。
"""
import html
import json
import re
from pathlib import Path

import narrative_telemetry as nt
import world_kernel as wk


def _safe_filename(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|\r\n]+', "_", str(name or "未命名长篇")).strip(" .") or "未命名长篇"


def build_antispoiler_wiki(cfg, out_path=None) -> dict:
    """将 Event-Sourced 事件流编译为单文件离线防剧透读者百科 HTML（零外部 CDN）。"""
    title = str((cfg.book or {}).get("title") or "未命名长篇")
    events = wk.load_events(cfg)
    max_tick = max((int(e.get("tick", 0)) for e in events), default=1)
    max_tick = max(1, max_tick)

    # Strip internal leak_keywords from reader-facing bundle so future clues cannot leak even in page source
    safe_events = []
    for e in events:
        p = dict(e.get("payload") or {})
        p.pop("leak_keywords", None)
        safe_events.append({
            "event_id": e.get("event_id"),
            "tick": int(e.get("tick", 0)),
            "volume": int(e.get("volume", 1)),
            "chapter": int(e.get("chapter", 0)),
            "type": str(e.get("type") or "").upper(),
            "actor": e.get("actor", ""),
            "target": e.get("target", ""),
            "payload": p,
        })

    if out_path is None:
        rel_dir = cfg.path("release_dir") if "release_dir" in cfg.paths else (cfg.root / "release")
        out_path = rel_dir / f"{_safe_filename(title)}_防剧透百科.html"
    else:
        out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    events_json = json.dumps(safe_events, ensure_ascii=False).replace("</", "<\\/")
    esc_title = html.escape(title)

    html_doc = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>《{esc_title}》防剧透动态读者百科</title>
<style>
  :root {{ --bg:#0f1419; --card:#171f27; --border:#273340; --text:#e6edf3; --muted:#8b949e; --accent:#58a6ff; --warn:#d29922; --dead:#f85149; --ok:#3fb950; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif; background:var(--bg); color:var(--text); line-height:1.6; }}
  header {{ position:sticky; top:0; z-index:10; background:rgba(15,20,25,.95); border-bottom:1px solid var(--border); padding:14px 20px; display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:12px; }}
  h1 {{ margin:0; font-size:1.15rem; }}
  .slider-box {{ display:flex; align-items:center; gap:12px; background:var(--card); border:1px solid var(--border); padding:8px 14px; border-radius:10px; }}
  input[type=range] {{ width:220px; accent-color:var(--accent); }}
  .badge {{ display:inline-block; padding:2px 8px; border-radius:999px; font-size:.78rem; background:#1f2d3d; color:var(--accent); }}
  .badge.dead {{ background:#3d1f24; color:var(--dead); }}
  .badge.ok {{ background:#1b3324; color:var(--ok); }}
  main {{ max-width:1100px; margin:20px auto; padding:0 18px 40px; display:grid; grid-template-columns:repeat(auto-fit,minmax(310px,1fr)); gap:16px; }}
  section {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:16px; }}
  section h2 {{ margin:0 0 12px; font-size:1rem; border-bottom:1px solid var(--border); padding-bottom:8px; color:var(--accent); }}
  .item {{ padding:8px 10px; border:1px solid var(--border); border-radius:8px; margin-bottom:8px; background:#121820; }}
  .meta {{ color:var(--muted); font-size:.82rem; }}
  .empty {{ color:var(--muted); font-size:.9rem; font-style:italic; }}
</style>
</head>
<body>
<header>
  <div>
    <h1>《{esc_title}》防剧透动态读者百科</h1>
    <div class="meta">由 Novel Forge v2 事件溯源内核零剧透离线编译 · 拖动滑块锁定你的当前阅读章节</div>
  </div>
  <div class="slider-box">
    <label for="tickSlider">阅读进度：<strong>第 <span id="tickLabel">{max_tick}</span> 章</strong></label>
    <input id="tickSlider" type="range" min="0" max="{max_tick}" value="{max_tick}">
  </div>
</header>
<main>
  <section><h2>人物档案（进度内已出场）</h2><div id="entities"></div></section>
  <section><h2>关键器物与归属</h2><div id="items"></div></section>
  <section><h2>已揭晓情报与世界动态</h2><div id="facts"></div></section>
  <section><h2>人物关系网</h2><div id="relations"></div></section>
</main>
<script>
const EVENTS = {events_json};
function esc(s) {{ return String(s ?? "").replace(/[&<>"]/g, c => ({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}})[c]); }}
function mergeObj(prev, patch) {{
  return (patch && typeof patch === "object" && !Array.isArray(patch))
    ? {{ ...(prev && typeof prev === "object" && !Array.isArray(prev) ? prev : {{}}), ...patch }}
    : (prev && typeof prev === "object" && !Array.isArray(prev) ? prev : {{}});
}}
function mergeAliases(prev, patch) {{
  if (Array.isArray(patch)) {{
    const base = Array.isArray(prev) ? prev : [];
    return Array.from(new Set([...base, ...patch]));
  }}
  if (patch && typeof patch === "object") return mergeObj(prev, patch);
  return prev ?? [];
}}
function isReaderKnownState(raw) {{
  const st = String(raw || "BELIEVES_TRUE").trim().toUpperCase();
  return st === "BELIEVES_TRUE" || st === "KNOWN" || st === "CONFIRMED" || st === "TRUE";
}}
function replay(maxTick) {{
  const entities = {{}}, items = {{}}, facts = {{}}, readerKnown = {{}}, relations = {{}}, factions = {{}}, rumors = [];
  function ensureEntity(id, name) {{
    if (!id) return null;
    if (!entities[id]) {{
      entities[id] = {{
        id,
        name: name || id,
        kind: "character",
        alive: true,
        died_tick: null,
        location: "",
        power_tier: 0,
        injuries: [],
        resources: {{}},
        status: {{}},
        aliases: [],
        meta: {{}},
      }};
    }}
    return entities[id];
  }}
  for (const ev of EVENTS) {{
    if (ev.tick > maxTick) break;
    const t = ev.type, p = ev.payload || {{}};
    if (t === "ENTITY_UPSERT") {{
      const id = p.id || ev.actor || ev.target;
      if (!id) continue;
      const prev = ensureEntity(id, p.name || id);
      const nextAlive = p.alive !== undefined ? !!p.alive : prev.alive;
      const nextDiedTick = nextAlive ? prev.died_tick : (prev.died_tick !== null && prev.died_tick !== undefined ? prev.died_tick : ev.tick);
      entities[id] = {{
        ...prev,
        ...p,
        id,
        name: p.name || prev.name,
        kind: p.kind || prev.kind,
        alive: nextAlive,
        died_tick: nextDiedTick,
        location: p.location !== undefined ? p.location : prev.location,
        power_tier: p.power_tier !== undefined ? p.power_tier : prev.power_tier,
        resources: mergeObj(prev.resources, p.resources),
        status: mergeObj(prev.status, p.status),
        meta: mergeObj(prev.meta, p.meta),
        aliases: mergeAliases(prev.aliases, p.aliases),
        injuries: Array.isArray(p.injuries) ? [...p.injuries] : prev.injuries,
      }};
    }} else if (t === "ENTITY_MOVE") {{
      const id = ev.actor || ev.target;
      const newLoc = p.to || p.location || ev.target;
      if (id && newLoc) {{
        const ent = ensureEntity(id);
        ent.location = newLoc;
      }}
    }} else if (t === "ENTITY_DIE") {{
      const id = ev.target || ev.actor;
      const ent = ensureEntity(id);
      if (ent) {{ ent.alive = false; ent.died_tick = ev.tick; }}
    }} else if (t === "ENTITY_REVIVE") {{
      const id = ev.target || ev.actor;
      const ent = ensureEntity(id);
      if (ent) {{ ent.alive = true; ent.died_tick = null; }}
    }} else if (t === "POWER_SET") {{
      const id = ev.target || ev.actor;
      const ent = ensureEntity(id);
      if (ent && p.power_tier !== undefined) ent.power_tier = p.power_tier;
    }} else if (t === "RESOURCE_DELTA") {{
      const id = ev.actor || ev.target;
      const key = String(p.resource || p.key || "").trim();
      const delta = Number(p.delta || 0);
      if (id && key) {{
        const ent = ensureEntity(id);
        ent.resources = ent.resources || {{}};
        const nextVal = Number(ent.resources[key] || 0) + delta;
        ent.resources[key] = Number.isInteger(nextVal) ? nextVal : Math.round(nextVal * 10000) / 10000;
      }}
    }} else if (t === "INJURY_ADD") {{
      const id = ev.target || ev.actor;
      const lbl = String(p.injury || p.label || "负伤").trim();
      if (id && lbl) {{
        const ent = ensureEntity(id);
        ent.injuries = [...(ent.injuries || []), {{ label: lbl, severity: p.severity || "moderate", added_tick: ev.tick }}];
      }}
    }} else if (t === "INJURY_HEAL") {{
      const id = ev.target || ev.actor;
      const lbl = String(p.injury || p.label || "").trim();
      if (id && lbl) {{
        const ent = ensureEntity(id);
        ent.injuries = (ent.injuries || []).filter(x => (x && typeof x === "object" ? x.label : x) !== lbl);
      }}
    }} else if (t === "STATE_SET") {{
      const id = ev.target || ev.actor;
      const key = String(p.key || "").trim();
      if (id && key) {{
        const ent = ensureEntity(id);
        ent.status = ent.status || {{}};
        ent.status[key] = p.value;
      }}
    }} else if (t === "ITEM_UPSERT") {{
      const id = p.id || ev.target;
      if (id) items[id] = {{ id, name: p.name || id, owner: p.owner || ev.actor || "", consumed: !!p.consumed }};
    }} else if (t === "ITEM_TRANSFER") {{
      const id = p.item_id || ev.target;
      if (id) items[id] = {{ ...(items[id] || {{ id, name: p.name || id, consumed: false }}), owner: p.to_owner || "" }};
    }} else if (t === "ITEM_CONSUME") {{
      const id = p.item_id || ev.target;
      if (items[id]) items[id].consumed = true;
    }} else if (t === "FACT_ASSERT") {{
      const fid = p.fact_id || ev.target;
      if (fid) {{ facts[fid] = {{ id: fid, summary: p.summary || fid, tick: ev.tick }}; if (p.reader_knows) readerKnown[fid] = true; }}
    }} else if (t === "READER_LEARN") {{
      const fid = p.fact_id || ev.target;
      if (fid) readerKnown[fid] = isReaderKnownState(p.state);
    }} else if (t === "RELATION_DELTA") {{
      const src = ev.actor || p.src, dst = ev.target || p.dst;
      if (src && dst) {{
        const k = src + "->" + dst;
        const prev = relations[k] || {{ src, dst, score: 0, label: "" }};
        relations[k] = {{ src, dst, score: Math.round((prev.score + Number(p.delta || 0)) * 100) / 100, label: p.label || prev.label }};
      }}
    }} else if (t === "FACTION_UPSERT") {{
      const fid = p.id || ev.actor || ev.target;
      if (fid) {{
        factions[fid] = {{
          id: fid,
          name: p.name || fid,
          goal: p.goal || "",
          phase: Number(p.phase ?? 0),
          resources: Number(p.resources ?? 100),
          cadence: Math.max(1, Number(p.cadence ?? 10)),
          last_tick: Number(p.last_tick ?? ev.tick),
        }};
      }}
    }} else if (t === "OFFSCREEN_TICK") {{
      const fid = p.faction_id || ev.actor;
      if (fid) {{
        const prev = factions[fid] || {{ id: fid, name: fid, goal: "", phase: 0, resources: 100, cadence: 10, last_tick: ev.tick }};
        const nextPhase = p.new_phase !== undefined ? Number(p.new_phase) : (prev.phase + 1);
        const nextRes = Math.round((Number(prev.resources || 0) + Number(p.resource_delta || 0)) * 100) / 100;
        factions[fid] = {{ ...prev, phase: nextPhase, resources: nextRes, last_tick: ev.tick }};
      }}
      if (p.public_rumor) {{
        rumors.push({{ tick: ev.tick, faction: fid || "世界", text: p.public_rumor }});
      }}
    }}
  }}
  if (typeof document !== "undefined") {{
    render(entities, items, facts, readerKnown, relations, factions, rumors);
  }}
  return {{ entities, items, facts, readerKnown, relations, factions, rumors }};
}}
function render(entities, items, facts, readerKnown, relations, factions, rumors) {{
  const entEl = document.getElementById("entities");
  const entList = Object.values(entities);
  entEl.innerHTML = entList.length ? entList.map(e => {{
    const resPairs = Object.entries(e.resources || {{}}).map(([k, v]) => `${{k}}:${{v}}`);
    const stPairs = Object.entries(e.status || {{}}).map(([k, v]) => `${{k}}:${{v}}`);
    return `
    <div class="item">
      <strong>${{esc(e.name)}}</strong>
      <span class="badge ${{e.alive ? 'ok' : 'dead'}}">${{e.alive ? '存活' : ('已故 · Ch.' + e.died_tick)}}</span>
      <div class="meta">位置：${{esc(e.location || '未知')}} ｜ 境界/层级：${{esc(e.power_tier)}}</div>
      ${{resPairs.length ? `<div class="meta">资源：${{esc(resPairs.join('、'))}}</div>` : ''}}
      ${{stPairs.length ? `<div class="meta">状态：${{esc(stPairs.join('、'))}}</div>` : ''}}
      ${{(e.injuries && e.injuries.length) ? `<div class="meta">伤势：${{esc(e.injuries.map(x => (x && typeof x === 'object' ? x.label : x)).join('、'))}}</div>` : ''}}
    </div>`;
  }}).join("") : '<div class="empty">当前进度尚无已建档角色</div>';

  const itEl = document.getElementById("items");
  const itList = Object.values(items);
  itEl.innerHTML = itList.length ? itList.map(it => `
    <div class="item">
      <strong>${{esc(it.name)}}</strong>
      <span class="badge ${{it.consumed ? 'dead' : ''}}">${{it.consumed ? '已消耗' : '持有中'}}</span>
      <div class="meta">当前归属：${{esc(it.owner || '无主')}}</div>
    </div>`).join("") : '<div class="empty">当前进度尚无关键器物记录</div>';

  const fEl = document.getElementById("facts");
  const visFacts = Object.values(facts).filter(f => readerKnown[f.id]);
  const factCards = visFacts.map(f => `
    <div class="item">
      <strong>[${{esc(f.id)}}]</strong> ${{esc(f.summary)}}
      <div class="meta">揭示于第 ${{f.tick}} 章（后续反转已防剧透隐藏）</div>
    </div>`);
  const rumorCards = (rumors || []).map(rm => `
    <div class="item">
      <strong>[幕后动态 · ${{esc(rm.faction)}}]</strong> ${{esc(rm.text)}}
      <div class="meta">发生于第 ${{rm.tick}} 章</div>
    </div>`);
  const allFactCards = [...factCards, ...rumorCards];
  fEl.innerHTML = allFactCards.length ? allFactCards.join("") : '<div class="empty">当前进度暂无已向读者公开的核心秘密</div>';

  const rEl = document.getElementById("relations");
  const rList = Object.values(relations);
  rEl.innerHTML = rList.length ? rList.map(r => `
    <div class="item">
      <strong>${{esc(r.src)}} → ${{esc(r.dst)}}</strong>
      <span class="badge">${{r.score >= 0 ? '+' : ''}}${{r.score}} ${{esc(r.label)}}</span>
    </div>`).join("") : '<div class="empty">当前进度暂无关系变动记录</div>';
}}
if (typeof document !== "undefined") {{
  const slider = document.getElementById("tickSlider");
  const label = document.getElementById("tickLabel");
  slider.addEventListener("input", () => {{ label.textContent = slider.value; replay(Number(slider.value)); }});
  replay(Number(slider.value));
}}
</script>
</body>
</html>
"""
    out_path.write_text(html_doc, encoding="utf-8", newline="\n")
    return {
        "ok": True,
        "path": cfg.rel_posix(out_path),
        "bytes": out_path.stat().st_size,
        "event_count": len(safe_events),
        "max_tick": max_tick,
    }


def export_companion_manifest(cfg, volume: int, chapter: int, prose_path=None, out_path=None) -> dict:
    """导出多模态伴生资产清单 JSON（视觉状态外观锚点 + 情绪/BGM 节拍建议 + 角色对白分轨）。"""
    tick = wk.chapter_to_tick(cfg, volume, chapter)
    snap = {}
    if wk.has_world_ledger(cfg):
        conn, _, _ = wk.materialize(cfg, up_to_tick=tick)
        snap = wk.snapshot_dict(conn, tick=tick)
        conn.close()

    sig = nt.measure_chapter_signals(prose_path) if (prose_path and Path(prose_path).exists()) else None
    tension = sig["vector"]["tension"] if sig else 50.0
    if tension >= 75:
        bgm_mood, bpm = "高燃紧张/急促弦乐", [132, 152]
    elif tension >= 50:
        bgm_mood, bpm = "暗流悬疑/低音脉冲", [96, 118]
    else:
        bgm_mood, bpm = "克制日常/钢琴独奏留白", [68, 86]

    visual_cast = []
    items_by_owner = {}
    for it in (snap.get("items") or {}).values():
        if not it.get("consumed") and it.get("owner"):
            items_by_owner.setdefault(it["owner"], []).append(it["name"])
    for ent in (snap.get("entities") or {}).values():
        if not ent.get("alive"):
            continue
        inj = [x.get("label", str(x)) for x in (ent.get("injuries") or [])]
        visual_cast.append({
            "id": ent["id"],
            "name": ent["name"],
            "location": ent.get("location", ""),
            "power_tier": ent.get("power_tier", 0),
            "active_injuries_visual": inj,
            "carried_props": items_by_owner.get(ent["id"], []),
            "status_tags": ent.get("status") or {},
        })

    dialogue_cues = []
    if prose_path and Path(prose_path).exists():
        raw = Path(prose_path).read_text(encoding="utf-8", errors="replace")
        for idx, m in enumerate(re.finditer(r"“([^”]+)”", raw), 1):
            pre = raw[max(0, m.start() - 28): m.start()].replace("\n", " ").strip()
            dialogue_cues.append({"seq": idx, "context_prefix": pre, "line": m.group(1)})

    manifest = {
        "book": (cfg.book or {}).get("title", "未命名长篇"),
        "volume": volume,
        "chapter": chapter,
        "tick": tick,
        "audio_direction": {"mood": bgm_mood, "suggested_bpm_range": bpm, "pacing_vector": sig["vector"] if sig else {}},
        "visual_cast_state": visual_cast,
        "dialogue_cues_count": len(dialogue_cues),
        "dialogue_cues": dialogue_cues[:80],
    }
    if out_path is None:
        rel_dir = cfg.path("release_dir") if "release_dir" in cfg.paths else (cfg.root / "release")
        out_path = rel_dir / "companion" / f"vol{volume:02d}_ch{chapter:03d}_manifest.json"
    else:
        out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    manifest["output_path"] = cfg.rel_posix(out_path)
    return manifest
