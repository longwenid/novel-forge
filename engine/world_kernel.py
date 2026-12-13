# -*- coding: utf-8 -*-
"""Novel Forge v2 事件溯源世界内核（Event-Sourced World Kernel，0-Token 纯 Python stdlib）。

核心设计：
1. 纯文本 Git 友好真源：所有状态变更以追加事件流落盘在 `ledger/events/volNN.jsonl`（永不把二进制 SQLite 提交进 Git）；
2. 毫秒级 MVCC 时间旅行：任意时刻可从 JSONL 重放 `tick <= T` 物化为内存 SQLite 视图（sqlite3 标准库，零外部依赖）；
3. 三层认知图谱：
   - 客观真值层（facts）：世界真实发生了什么；
   - 角色主观信念层（beliefs）：UNKNOWN / SUSPECTED / BELIEVES_TRUE / BELIEVES_FALSE（支持误判与假情报博弈）；
   - 读者独立视角层（reader_knowledge）：独立追踪读者已知信息，精确区分悬疑藏匿与戏剧反讽；
4. 声明式世界观硬约束断言（World Invariant Assertions）：
   死人禁动、消耗品禁复用、物品所有权守恒、非负资源下限、跨章战力跃升上限、空间行程物理耗时、视角禁剧透；
5. 幕后世界时钟（Off-Screen World Clock）：
   主角不在场时，已登记势力/反派按节拍（cadence）自主推进议程并写入 OFFSCREEN_TICK 事件。
"""
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

from file_lock import FileLock  # noqa: E402

VALID_BELIEF_STATES = ("UNKNOWN", "SUSPECTED", "BELIEVES_TRUE", "BELIEVES_FALSE")

DEFAULT_WORLD_RULES = {
    "schema_version": 2,
    "max_power_jump_per_chapter": 2,
    "allow_negative_resources": [],
    "travel_matrix": {},
    "assertions": [],
}

SCHEMA_SQL = """
CREATE TABLE entities (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'character',
    alive INTEGER NOT NULL DEFAULT 1,
    location TEXT NOT NULL DEFAULT '',
    power_tier INTEGER NOT NULL DEFAULT 0,
    resources_json TEXT NOT NULL DEFAULT '{}',
    injuries_json TEXT NOT NULL DEFAULT '[]',
    status_json TEXT NOT NULL DEFAULT '{}',
    last_tick INTEGER NOT NULL DEFAULT 0,
    last_move_tick INTEGER NOT NULL DEFAULT 0, -- 最近一次位置变更 tick：行程物理守卫专用（资源/伤势/状态等事件只刷 last_tick，不算移动）
    died_tick INTEGER,
    meta_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE items (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    owner TEXT NOT NULL DEFAULT '',
    consumed INTEGER NOT NULL DEFAULT 0,
    durability INTEGER NOT NULL DEFAULT 100,
    location TEXT NOT NULL DEFAULT '',
    last_tick INTEGER NOT NULL DEFAULT 0,
    meta_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE facts (
    id TEXT PRIMARY KEY,
    summary TEXT NOT NULL,
    truth_value TEXT NOT NULL DEFAULT '',
    established_tick INTEGER NOT NULL DEFAULT 0,
    category TEXT NOT NULL DEFAULT 'plot',
    leak_keywords_json TEXT NOT NULL DEFAULT '[]',
    meta_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE beliefs (
    actor TEXT NOT NULL,
    fact_id TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'UNKNOWN',
    believed_value TEXT NOT NULL DEFAULT '',
    updated_tick INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (actor, fact_id)
);

CREATE TABLE reader_knowledge (
    fact_id TEXT PRIMARY KEY,
    state TEXT NOT NULL DEFAULT 'UNKNOWN',
    learned_tick INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE relations (
    src TEXT NOT NULL,
    dst TEXT NOT NULL,
    score REAL NOT NULL DEFAULT 0.0,
    label TEXT NOT NULL DEFAULT '',
    updated_tick INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (src, dst)
);

CREATE TABLE foreshadowing (
    id TEXT PRIMARY KEY,
    summary TEXT NOT NULL,
    planted_tick INTEGER NOT NULL DEFAULT 0,
    last_echo_tick INTEGER NOT NULL DEFAULT 0,
    target_min_tick INTEGER NOT NULL DEFAULT 0,
    target_max_tick INTEGER NOT NULL DEFAULT 0,
    ttl INTEGER NOT NULL DEFAULT 40,
    weight REAL NOT NULL DEFAULT 1.0,
    status TEXT NOT NULL DEFAULT 'OPEN',
    payoff_tick INTEGER,
    meta_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE factions (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    goal TEXT NOT NULL DEFAULT '',
    phase INTEGER NOT NULL DEFAULT 0,
    resources REAL NOT NULL DEFAULT 100.0,
    cadence INTEGER NOT NULL DEFAULT 10,
    last_tick INTEGER NOT NULL DEFAULT 0,
    agenda_json TEXT NOT NULL DEFAULT '[]',
    meta_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE arc_tags (
    id TEXT PRIMARY KEY,
    volume INTEGER NOT NULL DEFAULT 1,
    act INTEGER NOT NULL DEFAULT 1,
    start_tick INTEGER NOT NULL DEFAULT 0,
    end_tick INTEGER NOT NULL DEFAULT 0,
    conflict_type TEXT NOT NULL DEFAULT '',
    win_mechanism TEXT NOT NULL DEFAULT '',
    arena_type TEXT NOT NULL DEFAULT '',
    emotional_core TEXT NOT NULL DEFAULT '',
    ending_valence TEXT NOT NULL DEFAULT ''
);

CREATE TABLE event_log (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL,
    tick INTEGER NOT NULL,
    volume INTEGER NOT NULL DEFAULT 1,
    chapter INTEGER NOT NULL DEFAULT 1,
    etype TEXT NOT NULL,
    actor TEXT NOT NULL DEFAULT '',
    target TEXT NOT NULL DEFAULT '',
    depends_json TEXT NOT NULL DEFAULT '[]',
    payload_json TEXT NOT NULL DEFAULT '{}',
    source TEXT NOT NULL DEFAULT 'planned'
);
"""


def ledger_dir(cfg) -> Path:
    rel = (cfg.paths or {}).get("ledger_dir", "ledger")
    p = Path(rel)
    return p if p.is_absolute() else cfg.root / p


def events_dir(cfg) -> Path:
    return ledger_dir(cfg) / "events"


def world_rules_path(cfg) -> Path:
    rel = (cfg.paths or {}).get("world_rules", "ledger/world_rules.json")
    p = Path(rel)
    return p if p.is_absolute() else cfg.root / p


def has_world_ledger(cfg) -> bool:
    edir = events_dir(cfg)
    if not edir.exists():
        return False
    return any(edir.glob("*.jsonl"))


def world_ledger_coverage(cfg, expected_chapters: int = 0, min_ratio: float = 0.7) -> dict:
    """统计 ledger/events/*.jsonl 对真实正文（chapter>=1）的覆盖度，防止仅有 world-init 创世桩时误跳过 LLM Map。"""
    edir = events_dir(cfg)
    covered = set()
    real_events = 0
    total_events = 0
    if edir.exists():
        for fp in sorted(edir.glob("*.jsonl")):
            try:
                for raw in fp.read_text(encoding="utf-8", errors="ignore").splitlines():
                    raw = raw.strip()
                    if not raw:
                        continue
                    ev = json.loads(raw)
                    total_events += 1
                    ch = int(ev.get("chapter") or 0)
                    vol = int(ev.get("volume") or 1)
                    if ch >= 1:
                        real_events += 1
                        covered.add((vol, ch))
            except Exception:
                continue
    exp = max(0, int(expected_chapters or 0))
    cov_count = len(covered)
    ratio = (cov_count / exp) if exp > 0 else (1.0 if cov_count > 0 else 0.0)
    ready = cov_count > 0 and (exp == 0 or cov_count >= max(1, int(exp * min_ratio)))
    return {
        "has_files": has_world_ledger(cfg),
        "total_events": total_events,
        "real_events": real_events,
        "covered_chapters": cov_count,
        "expected_chapters": exp,
        "coverage_ratio": round(ratio, 4),
        "ready_for_audit": ready,
    }


def world_meta_path(cfg) -> Path:
    return ledger_dir(cfg) / "world_meta.json"


def _volume_totals_snapshot(cfg) -> dict:
    """抓取当前配置下各卷总章数（chapter_to_tick 的唯一决定因素），用于 world-init 时固化快照。"""
    return {str(v): int(cfg.volume_total_chapters(v)) for v in range(1, max(1, cfg.volume_count()) + 1)}


def tick_drift_report(cfg) -> dict:
    """对比 world-init 时固化的卷章区间快照（ledger/world_meta.json）与当前配置，检测 chapter_to_tick 整体漂移。

    中途调整前卷章数会使后续章 tick 整体平移，而已固化落盘的 tick 不会随之更新，
    此时必须醒目提示（快照缺失视为未漂移，兼容旧项目）。
    """
    report = {"tick_drift": False, "snapshot": None, "current": None, "drifted_volumes": []}
    meta_p = world_meta_path(cfg)
    if not meta_p.exists():
        return report
    try:
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
    except Exception:
        return report
    snap_totals = {int(k): int(v) for k, v in ((meta or {}).get("volume_total_chapters") or {}).items()}
    if not snap_totals:
        return report
    cur_totals = {v: int(cfg.volume_total_chapters(v)) for v in snap_totals}
    drifted = [v for v in sorted(snap_totals) if cur_totals.get(v) != snap_totals[v]]
    report.update({
        "snapshot": {str(k): snap_totals[k] for k in sorted(snap_totals)},
        "current": {str(k): cur_totals.get(k) for k in sorted(snap_totals)},
        "drifted_volumes": drifted,
        "tick_drift": bool(drifted),
    })
    return report


_TICK_DRIFT_WARNED = {"done": False}


def warn_tick_drift_once(cfg) -> dict:
    """进程内只警告一次的 tick 漂移检查（stderr 醒目提示），返回漂移报告供 materialize 打标记。"""
    report = tick_drift_report(cfg)
    if report["tick_drift"] and not _TICK_DRIFT_WARNED["done"]:
        _TICK_DRIFT_WARNED["done"] = True
        sys.stderr.write(
            "[TICK_DRIFT][WARNING] 卷章配置与 world-init 快照不一致（漂移卷：%s）｜快照=%s｜当前=%s。\n"
            "  chapter_to_tick 已整体平移，ledger 内已固化 tick 与新配置错位；请恢复原卷章配置，或修剪/重建事件流后重新 world-init。\n"
            % (report["drifted_volumes"] or "[]", report["snapshot"], report["current"])
        )
    return report


def init_world_ledger(cfg, force: bool = False):
    """初始化 ledger/ 目录、world_rules.json 与主角创世事件（0-Token）。"""
    ldir = ledger_dir(cfg)
    edir = events_dir(cfg)
    edir.mkdir(parents=True, exist_ok=True)
    created = []
    # 派生文件（物化快照、追加锁）随每章变化且是二进制 / 空文件：项目若在 git 里，别让它们刷屏。已存在就不动。
    gi = ldir / ".gitignore"
    if not gi.exists():
        try:
            gi.write_text("snapshot*.sqlite3\nsnapshot*.tmp\n.snapshot.lock\nevents/.append.lock\n", encoding="utf-8", newline="\n")
        except OSError:
            pass

    rpath = world_rules_path(cfg)
    if force or not rpath.exists():
        rpath.write_text(json.dumps(DEFAULT_WORLD_RULES, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        created.append(cfg.rel_posix(rpath))

    ev_file = edir / "vol01.jsonl"
    if force or not ev_file.exists():
        protag = str((cfg.book or {}).get("protagonist") or "主角").strip()
        genesis = {
            "event_id": "E00001",
            "tick": 0,
            "volume": 1,
            "chapter": 0,
            "type": "ENTITY_UPSERT",
            "actor": protag,
            "target": protag,
            "payload": {"id": protag, "name": protag, "kind": "protagonist", "alive": True, "location": "起点", "power_tier": 1},
            "depends_on": [],
            "source": "genesis",
        }
        ev_file.write_text(json.dumps(genesis, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
        created.append(cfg.rel_posix(ev_file))

    # 固化当时的卷章区间快照：chapter_to_tick 依赖各卷总章数累加，中途调整前卷章数会使
    # 已固化落盘的 tick 整体平移（tick drift），load_events/materialize 依据此快照检测并警告
    meta_p = world_meta_path(cfg)
    if force or not meta_p.exists():
        meta_p.write_text(
            json.dumps({"schema": "novel-forge.world_meta.v1", "volume_total_chapters": _volume_totals_snapshot(cfg)}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8", newline="\n",
        )
        created.append(cfg.rel_posix(meta_p))
    if force:  # 强制重建创世：派生的物化快照一并作废（内容指纹校验本会识别，这里直接清掉省一次全量重放）
        for _sp in _snapshot_paths(cfg):
            try:
                _sp.unlink()
            except OSError:
                pass

    return created


def load_world_rules(cfg) -> dict:
    rules = json.loads(json.dumps(DEFAULT_WORLD_RULES))
    cfg_rules = (getattr(cfg, "data", None) or {}).get("world_rules")
    if isinstance(cfg_rules, dict):
        rules.update(cfg_rules)
    rpath = world_rules_path(cfg)
    if rpath.exists():
        try:
            disk = json.loads(rpath.read_text(encoding="utf-8"))
            if isinstance(disk, dict):
                rules.update(disk)
        except Exception:
            pass
    return rules


def chapter_to_tick(cfg, volume: int, chapter: int) -> int:
    """将 (volume, chapter) 确定性映射为全书单调递增 chapter_tick。"""
    v = max(1, int(volume))
    ch = max(0, int(chapter))
    if v == 1:
        return ch
    offset = 0
    for prev_v in range(1, v):
        offset += cfg.volume_total_chapters(prev_v)
    return offset + ch


def _event_id_sort_key(eid: str) -> tuple:
    """事件号排序键：E+纯数字按数值比较（修复 E100000 排到 E99999 之前的 5 位定宽字典序错乱），其余回退字符串。"""
    m = re.fullmatch(r"E(\d+)", eid)
    if m:
        return (0, int(m.group(1)), "")
    return (1, 0, eid)


def load_events(cfg, up_to_tick=None) -> list:
    """按顺序加载所有 JSONL 事件流（可选截断到 up_to_tick）。

    容错语义：进程中断留下的半行 JSON（torn write）只跳过并告警，绝不让单行损坏瘫痪
    整个内核（否则章包生成全停且无修复入口）。
    """
    edir = events_dir(cfg)
    if not edir.exists():
        return []
    out = []
    for fp in sorted(edir.glob("*.jsonl")):
        out.extend(_parse_event_lines(fp.read_text(encoding="utf-8", errors="replace"), fp, cfg))
    out.sort(key=_event_order_key)
    if up_to_tick is not None:
        out = [e for e in out if int(e["tick"]) <= int(up_to_tick)]
    warn_tick_drift_once(cfg)
    return out


_EVENT_ID_NUM_RE = re.compile(r'"event_id"\s*:\s*"E(\d+)"')


def scan_max_event_no(cfg) -> int:
    """对原始 JSONL 文本做正则扫描取最大事件号（免去全量 JSON 解析的开销）。

    口径与逐行 json 解析一致：同样只认 E+纯数字的 event_id；若 payload 内伪造同名键
    会多算出空洞号——仅造成跳号，不影响事件号唯一性。
    """
    max_n = 0
    edir = events_dir(cfg)
    if not edir.exists():
        return max_n
    for fp in sorted(edir.glob("*.jsonl")):
        try:
            text = fp.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        for m in _EVENT_ID_NUM_RE.finditer(text):
            n = int(m.group(1))
            if n > max_n:
                max_n = n
    return max_n


def next_event_id(cfg) -> str:
    return f"E{scan_max_event_no(cfg) + 1:05d}"


def append_events(cfg, new_events: list, volume: int = None, allow_tick_drift: bool = False) -> list:
    """将新事件原子追加到对应卷的 ledger/events/volNN.jsonl。

    若检测到卷章配置相对 world-init 快照发生平移（tick_drift），默认拒绝写入并抛出 ValueError，
    防止新事件带着平移后的 tick 混入旧账本造成时间轴错位；仅在显式传 allow_tick_drift=True 时放行。
    """
    if not allow_tick_drift:
        drift = tick_drift_report(cfg)
        if drift.get("tick_drift"):
            raise ValueError(
                "[TICK_DRIFT] 拒绝追加事件：卷章配置与 world-init 快照不一致（漂移卷：%s｜快照=%s｜当前=%s）。"
                "请恢复原卷章配置、重建事件流后重新 world-init，或显式传 allow_tick_drift=True 覆盖。"
                % (drift.get("drifted_volumes"), drift.get("snapshot"), drift.get("current"))
            )
    edir = events_dir(cfg)
    edir.mkdir(parents=True, exist_ok=True)
    # 「扫描最大事件号—分配—追加」必须在同一把跨进程锁内：并行写同卷多章时两个 world-event 各自扫到同一个最大号，
    # 会提交出重复的 event_id（depends_on 指向歧义、事件 DAG 里后者覆盖前者）。
    with FileLock(edir / ".append.lock", timeout=15.0, label="世界事件账本"):
        return _append_events_locked(cfg, new_events, volume)


def _append_events_locked(cfg, new_events: list, volume: int = None) -> list:
    edir = events_dir(cfg)
    cur_n = scan_max_event_no(cfg)

    written = []
    by_vol = {}
    for raw in new_events:
        ev = dict(raw)
        if not ev.get("event_id"):
            cur_n += 1
            ev["event_id"] = f"E{cur_n:05d}"
        v = int(ev.get("volume") or volume or 1)
        ch = int(ev.get("chapter", ev.get("tick", 0)))
        ev["volume"] = v
        ev["chapter"] = ch
        if "tick" not in ev or ev["tick"] is None:
            ev["tick"] = chapter_to_tick(cfg, v, ch)
        ev.setdefault("actor", "")
        ev.setdefault("target", "")
        ev.setdefault("depends_on", [])
        ev.setdefault("payload", {})
        ev.setdefault("source", "planned")
        by_vol.setdefault(v, []).append(ev)
        written.append(ev)

    for v, evs in by_vol.items():
        fp = edir / f"vol{v:02d}.jsonl"
        with open(fp, "a", encoding="utf-8", newline="\n") as f:
            for ev in evs:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")
            # flush + fsync 落盘到位，缩小进程中断留下半行 JSON（torn write）的窗口
            f.flush()
            os.fsync(f.fileno())
    return written


def _travel_min_ticks(rules: dict, loc_a: str, loc_b: str):
    if not loc_a or not loc_b or loc_a == loc_b:
        return None
    tm = rules.get("travel_matrix") or {}
    for k in (f"{loc_a}->{loc_b}", f"{loc_a}<->{loc_b}", f"{loc_b}<->{loc_a}"):
        if k in tm:
            return int(tm[k])
    if isinstance(tm.get(loc_a), dict) and loc_b in tm[loc_a]:
        return int(tm[loc_a][loc_b])
    if isinstance(tm.get(loc_b), dict) and loc_a in tm[loc_b]:
        return int(tm[loc_b][loc_a])
    return None


def _ensure_entity(conn, eid: str, tick: int, name: str = ""):
    row = conn.execute("SELECT id FROM entities WHERE id=?", (eid,)).fetchone()
    if not row:
        conn.execute(
            "INSERT INTO entities(id, name, kind, alive, location, power_tier, last_tick) VALUES (?, ?, 'character', 1, '', 0, ?)",
            (eid, name or eid, tick),
        )


def apply_event_to_db(conn: sqlite3.Connection, ev: dict, rules: dict) -> list:
    """将单条事件应用到 SQLite 视图，并返回本次触发的世界观硬约束违规列表（0-Token）。"""
    violations = []
    eid = str(ev.get("event_id") or "")
    tick = int(ev.get("tick", 0))
    vol = int(ev.get("volume", 1))
    ch = int(ev.get("chapter", tick))
    etype = str(ev.get("type") or "").upper()
    actor = str(ev.get("actor") or "").strip()
    target = str(ev.get("target") or "").strip()
    p = ev.get("payload") or {}
    allow_neg = set(rules.get("allow_negative_resources") or [])
    max_jump = int(rules.get("max_power_jump_per_chapter", 2))

    # 1. Check dead-actor guard before executing active events
    if actor and etype not in ("ENTITY_UPSERT", "ENTITY_REVIVE", "FACT_ASSERT", "READER_LEARN", "FORESHADOW_PLANT", "FORESHADOW_ECHO", "FORESHADOW_PAYOFF", "ARC_TAG", "OFFSCREEN_TICK"):
        arow = conn.execute("SELECT alive, died_tick, name FROM entities WHERE id=?", (actor,)).fetchone()
        if arow and arow[0] == 0 and (arow[1] is None or tick > int(arow[1])):
            violations.append(
                f"[NO_DEAD_ACTOR] {eid}(tick={tick}): 已死亡实体「{arow[2]}」（死于 tick={arow[1]}）禁止执行 {etype}"
            )

    if etype == "ENTITY_UPSERT":
        ent_id = str(p.get("id") or actor or target).strip()
        if ent_id:
            row = conn.execute("SELECT name, kind, alive, location, power_tier, resources_json, injuries_json, status_json, died_tick, meta_json, last_move_tick FROM entities WHERE id=?", (ent_id,)).fetchone()
            if row:
                name = str(p.get("name") or row[0])
                kind = str(p.get("kind") or row[1])
                alive = int(bool(p["alive"])) if "alive" in p else row[2]
                loc = str(p["location"]) if "location" in p else row[3]
                tier = int(p["power_tier"]) if "power_tier" in p else row[4]
                res_d = json.loads(row[5])
                if isinstance(p.get("resources"), dict):
                    res_d.update(p["resources"])
                inj_l = json.loads(row[6])
                if isinstance(p.get("injuries"), list):
                    inj_l = list(p["injuries"])
                st_d = json.loads(row[7])
                if isinstance(p.get("status"), dict):
                    st_d.update(p["status"])
                meta_d = json.loads(row[9])
                if isinstance(p.get("meta"), dict):
                    meta_d.update(p["meta"])
                died_tick = row[8] if alive else (row[8] if row[8] is not None else tick)
                # 仅真实位置变更才刷新 last_move_tick（行程守卫依据）；普通面板补写不重置行程计时
                last_move = tick if ("location" in p and loc != row[3]) else int(row[10] or 0)
                conn.execute(
                    "UPDATE entities SET name=?, kind=?, alive=?, location=?, power_tier=?, resources_json=?, injuries_json=?, status_json=?, last_tick=?, last_move_tick=?, died_tick=?, meta_json=? WHERE id=?",
                    (name, kind, alive, loc, tier, json.dumps(res_d, ensure_ascii=False), json.dumps(inj_l, ensure_ascii=False), json.dumps(st_d, ensure_ascii=False), tick, last_move, died_tick, json.dumps(meta_d, ensure_ascii=False), ent_id),
                )
            else:
                alive = int(bool(p.get("alive", True)))
                conn.execute(
                    "INSERT INTO entities(id, name, kind, alive, location, power_tier, resources_json, injuries_json, status_json, last_tick, last_move_tick, died_tick, meta_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        ent_id,
                        str(p.get("name") or ent_id),
                        str(p.get("kind") or "character"),
                        alive,
                        str(p.get("location") or ""),
                        int(p.get("power_tier", 0)),
                        json.dumps(p.get("resources") or {}, ensure_ascii=False),
                        json.dumps(p.get("injuries") or [], ensure_ascii=False),
                        json.dumps(p.get("status") or {}, ensure_ascii=False),
                        tick,
                        tick if p.get("location") else 0,
                        None if alive else tick,
                        json.dumps(p.get("meta") or {}, ensure_ascii=False),
                    ),
                )

    elif etype == "ENTITY_MOVE":
        ent_id = actor or target
        new_loc = str(p.get("to") or p.get("location") or target).strip()
        if ent_id and new_loc:
            _ensure_entity(conn, ent_id, tick)
            old_loc, last_move_t = conn.execute("SELECT location, last_move_tick FROM entities WHERE id=?", (ent_id,)).fetchone()
            min_t = _travel_min_ticks(rules, old_loc, new_loc)
            # 行程耗时按最近一次「位置变更」起算（last_move_tick），而非 last_tick——
            # 受伤/资源/状态等事件会刷新 last_tick，若用其计时会把途中养伤误判为时空瞬移
            elapsed = max(0, tick - int(last_move_t or 0))
            if min_t is not None and elapsed < min_t:
                violations.append(
                    f"[TRAVEL_TIME_PHYSICS] {eid}(tick={tick}): 「{ent_id}」从「{old_loc}」到「{new_loc}」仅历 {elapsed} 章 < 物理最短 {min_t} 章"
                )
            conn.execute("UPDATE entities SET location=?, last_tick=?, last_move_tick=? WHERE id=?", (new_loc, tick, tick, ent_id))

    elif etype == "ENTITY_DIE":
        ent_id = target or actor
        if ent_id:
            _ensure_entity(conn, ent_id, tick)
            row = conn.execute("SELECT alive, died_tick FROM entities WHERE id=?", (ent_id,)).fetchone()
            if row and row[0] == 0:
                violations.append(f"[DOUBLE_DEATH] {eid}(tick={tick}): 「{ent_id}」已于 tick={row[1]} 死亡，重复死亡")
            conn.execute("UPDATE entities SET alive=0, died_tick=?, last_tick=? WHERE id=?", (tick, tick, ent_id))

    elif etype == "ENTITY_REVIVE":
        ent_id = target or actor
        if ent_id:
            _ensure_entity(conn, ent_id, tick)
            conn.execute("UPDATE entities SET alive=1, died_tick=NULL, last_tick=? WHERE id=?", (tick, ent_id))

    elif etype == "POWER_SET":
        ent_id = target or actor
        new_tier = int(p.get("power_tier", 0))
        if ent_id:
            _ensure_entity(conn, ent_id, tick)
            old_tier = int(conn.execute("SELECT power_tier FROM entities WHERE id=?", (ent_id,)).fetchone()[0])
            if new_tier - old_tier > max_jump and not p.get("allow_jump"):
                violations.append(
                    f"[POWER_JUMP_CEILING] {eid}(tick={tick}): 「{ent_id}」战力由 {old_tier} 跃升至 {new_tier}（单章增量 {new_tier - old_tier} > 上限 {max_jump}）"
                )
            conn.execute("UPDATE entities SET power_tier=?, last_tick=? WHERE id=?", (new_tier, tick, ent_id))

    elif etype == "RESOURCE_DELTA":
        ent_id = actor or target
        key = str(p.get("resource") or p.get("key") or "").strip()
        delta = float(p.get("delta", 0))
        if ent_id and key:
            _ensure_entity(conn, ent_id, tick)
            res_d = json.loads(conn.execute("SELECT resources_json FROM entities WHERE id=?", (ent_id,)).fetchone()[0])
            new_val = float(res_d.get(key, 0.0)) + delta
            if new_val < 0 and key not in allow_neg and not p.get("allow_debt"):
                violations.append(
                    f"[NON_NEGATIVE_RESOURCE] {eid}(tick={tick}): 「{ent_id}」资源「{key}」变更 {delta:+g} 后为 {new_val:g} < 0"
                )
            res_d[key] = int(new_val) if new_val.is_integer() else round(new_val, 4)
            conn.execute("UPDATE entities SET resources_json=?, last_tick=? WHERE id=?", (json.dumps(res_d, ensure_ascii=False), tick, ent_id))

    elif etype == "INJURY_ADD":
        ent_id = target or actor
        label = str(p.get("injury") or p.get("label") or "").strip()
        if ent_id and label:
            _ensure_entity(conn, ent_id, tick)
            inj_l = json.loads(conn.execute("SELECT injuries_json FROM entities WHERE id=?", (ent_id,)).fetchone()[0])
            inj_l.append({"label": label, "severity": str(p.get("severity") or "moderate"), "added_tick": tick, "heal_ttl": int(p.get("heal_ttl", 5))})
            conn.execute("UPDATE entities SET injuries_json=?, last_tick=? WHERE id=?", (json.dumps(inj_l, ensure_ascii=False), tick, ent_id))

    elif etype == "INJURY_HEAL":
        ent_id = target or actor
        label = str(p.get("injury") or p.get("label") or "").strip()
        if ent_id and label:
            _ensure_entity(conn, ent_id, tick)
            inj_l = json.loads(conn.execute("SELECT injuries_json FROM entities WHERE id=?", (ent_id,)).fetchone()[0])
            inj_l = [x for x in inj_l if x.get("label") != label]
            conn.execute("UPDATE entities SET injuries_json=?, last_tick=? WHERE id=?", (json.dumps(inj_l, ensure_ascii=False), tick, ent_id))

    elif etype == "STATE_SET":
        ent_id = target or actor
        key = str(p.get("key") or "").strip()
        if ent_id and key:
            _ensure_entity(conn, ent_id, tick)
            st_d = json.loads(conn.execute("SELECT status_json FROM entities WHERE id=?", (ent_id,)).fetchone()[0])
            st_d[key] = p.get("value")
            conn.execute("UPDATE entities SET status_json=?, last_tick=? WHERE id=?", (json.dumps(st_d, ensure_ascii=False), tick, ent_id))

    elif etype == "ITEM_UPSERT":
        iid = str(p.get("id") or target).strip()
        if iid:
            conn.execute(
                "INSERT INTO items(id, name, owner, consumed, durability, location, last_tick, meta_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET name=excluded.name, owner=excluded.owner, consumed=excluded.consumed, durability=excluded.durability, location=excluded.location, last_tick=excluded.last_tick, meta_json=excluded.meta_json",
                (iid, str(p.get("name") or iid), str(p.get("owner") or actor), int(bool(p.get("consumed", False))), int(p.get("durability", 100)), str(p.get("location") or ""), tick, json.dumps(p.get("meta") or {}, ensure_ascii=False)),
            )

    elif etype == "ITEM_TRANSFER":
        iid = str(p.get("item_id") or target).strip()
        from_owner = str(p.get("from_owner") or actor).strip()
        to_owner = str(p.get("to_owner") or "").strip()
        if iid:
            row = conn.execute("SELECT name, owner, consumed FROM items WHERE id=?", (iid,)).fetchone()
            if not row:
                conn.execute("INSERT INTO items(id, name, owner, consumed, durability, location, last_tick) VALUES (?, ?, ?, 0, 100, '', ?)", (iid, str(p.get("name") or iid), to_owner, tick))
            else:
                if row[2] == 1:
                    violations.append(f"[NO_CONSUMED_ITEM] {eid}(tick={tick}): 已消耗道具「{row[0]}」禁止再次流转")
                if from_owner and row[1] and row[1] != from_owner:
                    violations.append(f"[ITEM_OWNERSHIP_CONSERVATION] {eid}(tick={tick}): 道具「{row[0]}」实际归属「{row[1]}」，而非「{from_owner}」")
                conn.execute("UPDATE items SET owner=?, last_tick=? WHERE id=?", (to_owner, tick, iid))

    elif etype == "ITEM_CONSUME":
        iid = str(p.get("item_id") or target).strip()
        owner = str(p.get("owner") or actor).strip()
        if iid:
            row = conn.execute("SELECT name, owner, consumed FROM items WHERE id=?", (iid,)).fetchone()
            if not row:
                violations.append(f"[UNKNOWN_ITEM] {eid}(tick={tick}): 试图消耗未登记道具「{iid}」")
            else:
                if row[2] == 1:
                    violations.append(f"[NO_CONSUMED_ITEM] {eid}(tick={tick}): 道具「{row[0]}」已消耗，禁止重复使用")
                if owner and row[1] and row[1] != owner:
                    violations.append(f"[ITEM_OWNERSHIP_CONSERVATION] {eid}(tick={tick}): 「{owner}」不持有道具「{row[0]}」（当前归属「{row[1]}」）")
                conn.execute("UPDATE items SET consumed=1, durability=0, last_tick=? WHERE id=?", (tick, iid))

    elif etype == "FACT_ASSERT":
        fid = str(p.get("fact_id") or target).strip()
        if fid:
            conn.execute(
                "INSERT INTO facts(id, summary, truth_value, established_tick, category, leak_keywords_json, meta_json) VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET summary=excluded.summary, truth_value=excluded.truth_value, category=excluded.category, leak_keywords_json=excluded.leak_keywords_json, meta_json=excluded.meta_json",
                (fid, str(p.get("summary") or fid), str(p.get("truth_value") or ""), tick, str(p.get("category") or "plot"), json.dumps(p.get("leak_keywords") or [], ensure_ascii=False), json.dumps(p.get("meta") or {}, ensure_ascii=False)),
            )
            for k_actor in (p.get("known_by") or []):
                conn.execute(
                    "INSERT INTO beliefs(actor, fact_id, state, believed_value, updated_tick) VALUES (?, ?, 'BELIEVES_TRUE', ?, ?) "
                    "ON CONFLICT(actor, fact_id) DO UPDATE SET state='BELIEVES_TRUE', believed_value=excluded.believed_value, updated_tick=excluded.updated_tick",
                    (str(k_actor), fid, str(p.get("truth_value") or p.get("summary") or ""), tick),
                )
            if p.get("reader_knows"):
                conn.execute(
                    "INSERT INTO reader_knowledge(fact_id, state, learned_tick) VALUES (?, 'BELIEVES_TRUE', ?) "
                    "ON CONFLICT(fact_id) DO UPDATE SET state='BELIEVES_TRUE', learned_tick=excluded.learned_tick",
                    (fid, tick),
                )

    elif etype == "BELIEF_SET":
        b_actor = actor or str(p.get("actor") or "").strip()
        fid = str(p.get("fact_id") or target).strip()
        b_state = str(p.get("state") or "BELIEVES_TRUE").upper()
        if b_state not in VALID_BELIEF_STATES:
            violations.append(f"[INVALID_BELIEF_STATE] {eid}(tick={tick}): 非法认知状态 {b_state}")
            b_state = "UNKNOWN"
        if b_actor and fid:
            conn.execute(
                "INSERT INTO beliefs(actor, fact_id, state, believed_value, updated_tick) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(actor, fact_id) DO UPDATE SET state=excluded.state, believed_value=excluded.believed_value, updated_tick=excluded.updated_tick",
                (b_actor, fid, b_state, str(p.get("believed_value") or ""), tick),
            )

    elif etype == "READER_LEARN":
        fid = str(p.get("fact_id") or target).strip()
        r_state = str(p.get("state") or "BELIEVES_TRUE").upper()
        if fid:
            conn.execute(
                "INSERT INTO reader_knowledge(fact_id, state, learned_tick) VALUES (?, ?, ?) "
                "ON CONFLICT(fact_id) DO UPDATE SET state=excluded.state, learned_tick=excluded.learned_tick",
                (fid, r_state, tick),
            )

    elif etype == "RELATION_DELTA":
        src = actor or str(p.get("src") or "").strip()
        dst = target or str(p.get("dst") or "").strip()
        delta = float(p.get("delta", 0.0))
        if src and dst:
            row = conn.execute("SELECT score, label FROM relations WHERE src=? AND dst=?", (src, dst)).fetchone()
            score = (float(row[0]) if row else 0.0) + delta
            label = str(p.get("label") or (row[1] if row else ""))
            conn.execute(
                "INSERT INTO relations(src, dst, score, label, updated_tick) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(src, dst) DO UPDATE SET score=excluded.score, label=excluded.label, updated_tick=excluded.updated_tick",
                (src, dst, round(score, 2), label, tick),
            )

    elif etype == "FORESHADOW_PLANT":
        fid = str(p.get("id") or target).strip()
        if fid:
            conn.execute(
                "INSERT INTO foreshadowing(id, summary, planted_tick, last_echo_tick, target_min_tick, target_max_tick, ttl, weight, status, payoff_tick, meta_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', NULL, ?) "
                "ON CONFLICT(id) DO UPDATE SET summary=excluded.summary, target_min_tick=excluded.target_min_tick, target_max_tick=excluded.target_max_tick, ttl=excluded.ttl, weight=excluded.weight",
                (
                    fid,
                    str(p.get("summary") or fid),
                    tick,
                    tick,
                    int(p.get("target_min_tick", tick + 10)),
                    int(p.get("target_max_tick", tick + 80)),
                    max(1, int(p.get("ttl", 35))),
                    float(p.get("weight", 1.0)),
                    json.dumps(p.get("meta") or {}, ensure_ascii=False),
                ),
            )

    elif etype == "FORESHADOW_ECHO":
        fid = str(p.get("id") or target).strip()
        if fid:
            conn.execute("UPDATE foreshadowing SET last_echo_tick=? WHERE id=?", (tick, fid))

    elif etype == "FORESHADOW_PAYOFF":
        fid = str(p.get("id") or target).strip()
        if fid:
            row = conn.execute("SELECT status FROM foreshadowing WHERE id=?", (fid,)).fetchone()
            if row and row[0] == "PAID_OFF":
                violations.append(f"[DOUBLE_PAYOFF] {eid}(tick={tick}): 伏笔「{fid}」已回收，禁止重复回收")
            conn.execute("UPDATE foreshadowing SET status='PAID_OFF', payoff_tick=?, last_echo_tick=? WHERE id=?", (tick, tick, fid))

    elif etype == "FACTION_UPSERT":
        fid = str(p.get("id") or actor or target).strip()
        if fid:
            conn.execute(
                "INSERT INTO factions(id, name, goal, phase, resources, cadence, last_tick, agenda_json, meta_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET name=excluded.name, goal=excluded.goal, phase=excluded.phase, resources=excluded.resources, cadence=excluded.cadence, last_tick=excluded.last_tick, agenda_json=excluded.agenda_json, meta_json=excluded.meta_json",
                (
                    fid,
                    str(p.get("name") or fid),
                    str(p.get("goal") or ""),
                    int(p.get("phase", 0)),
                    float(p.get("resources", 100.0)),
                    max(1, int(p.get("cadence", 10))),
                    int(p.get("last_tick", tick)),
                    json.dumps(p.get("agenda") or [], ensure_ascii=False),
                    json.dumps(p.get("meta") or {}, ensure_ascii=False),
                ),
            )

    elif etype == "OFFSCREEN_TICK":
        fid = str(p.get("faction_id") or actor).strip()
        if fid:
            row = conn.execute("SELECT phase, resources FROM factions WHERE id=?", (fid,)).fetchone()
            if row:
                new_phase = int(p.get("new_phase", int(row[0]) + 1))
                new_res = float(row[1]) + float(p.get("resource_delta", 0.0))
                conn.execute("UPDATE factions SET phase=?, resources=?, last_tick=? WHERE id=?", (new_phase, round(new_res, 2), tick, fid))

    elif etype == "ARC_TAG":
        aid = str(p.get("id") or f"v{vol}_a{int(p.get('act', 1))}")
        conn.execute(
            "INSERT INTO arc_tags(id, volume, act, start_tick, end_tick, conflict_type, win_mechanism, arena_type, emotional_core, ending_valence) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET start_tick=excluded.start_tick, end_tick=excluded.end_tick, conflict_type=excluded.conflict_type, win_mechanism=excluded.win_mechanism, arena_type=excluded.arena_type, emotional_core=excluded.emotional_core, ending_valence=excluded.ending_valence",
            (
                aid, vol, int(p.get("act", 1)), int(p.get("start_tick", tick)), int(p.get("end_tick", tick)),
                str(p.get("conflict_type") or ""), str(p.get("win_mechanism") or ""),
                str(p.get("arena_type") or ""), str(p.get("emotional_core") or ""), str(p.get("ending_valence") or ""),
            ),
        )

    # Custom declarative assertions in world_rules.json
    for rule in (rules.get("assertions") or []):
        if not isinstance(rule, dict):
            continue
        rtype = str(rule.get("type") or "")
        if rtype == "entity_max_tier":
            ent_id = str(rule.get("entity") or "")
            max_t = int(rule.get("max_tier", 999))
            until_tick = rule.get("until_tick")
            if ent_id and (until_tick is None or tick <= int(until_tick)):
                row = conn.execute("SELECT power_tier FROM entities WHERE id=?", (ent_id,)).fetchone()
                if row and int(row[0]) > max_t:
                    violations.append(
                        f"[CUSTOM_ASSERTION:{rule.get('id', 'tier')}] {eid}(tick={tick}): 「{ent_id}」战力 {row[0]} 超过阶段上限 {max_t}"
                    )

    conn.execute(
        "INSERT INTO event_log(event_id, tick, volume, chapter, etype, actor, target, depends_json, payload_json, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            eid, tick, vol, ch, etype, actor, target,
            json.dumps(ev.get("depends_on") or [], ensure_ascii=False),
            json.dumps(p, ensure_ascii=False),
            str(ev.get("source") or "planned"),
        ),
    )
    return violations


# 进程内物化缓存：cache_key -> (sqlite serialize 字节, violations)。顺序生成模式下
# 同一 tick 往往会被 dry_run / reconcile / wargame 反复物化，命中时免全量重放。
_MATER_CACHE = {}
_MATER_CACHE_LIMIT = 4  # 只保留最近几个快照键，超出按插入序淘汰
_CAN_CLONE_SQLITE = hasattr(sqlite3.Connection, "serialize") and hasattr(sqlite3.Connection, "deserialize")


def _ledger_fingerprint(cfg, up_to_tick) -> str:
    """物化缓存键：ledger 目录全部文件的 (mtime_ns, size) 聚合 + 截断 tick + 影响 tick 映射的卷章配置。

    正确性优先：events/*.jsonl、world_rules.json、world_meta.json 任一文件变化都会换键；
    卷章配置（chapter_to_tick 依据）与世界规则覆盖项一并纳入，避免配置变更后命中陈旧快照。
    """
    ldir = ledger_dir(cfg)
    files = []
    if ldir.exists():
        for fp in sorted(ldir.rglob("*")):
            if fp.is_file() and not fp.name.startswith("snapshot."):  # 快照是派生缓存，不进指纹
                st = fp.stat()
                files.append([fp.relative_to(ldir).as_posix(), st.st_mtime_ns, st.st_size])
    vol_totals = {str(v): int(cfg.volume_total_chapters(v)) for v in range(1, max(1, cfg.volume_count()) + 1)}
    wr_override = (getattr(cfg, "data", None) or {}).get("world_rules")
    blob = json.dumps([files, up_to_tick, vol_totals, wr_override], ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()


def _event_order_key(e: dict) -> tuple:
    return (int(e["tick"]), _event_id_sort_key(str(e.get("event_id") or "")))


def _parse_event_lines(text: str, fp, cfg, first_lineno: int = 1, parse_errors: list = None) -> list:
    """把一段 JSONL 文本解析成规范化事件（全量加载与快照尾部增量共用同一口径）。

    半行 JSON（torn write）、合法 JSON 但不是对象、字段类型不合法的行一律跳过、计入 parse_errors（汇入 violations）并告警，
    绝不静默吞掉，也不让单行损坏瘫痪整个内核。
    """
    out = []
    for i, raw in enumerate(text.splitlines()):
        s = raw.strip()
        lineno = first_lineno + i
        if not s or s.startswith("#"):
            continue
        try:
            ev = json.loads(s)
            if not isinstance(ev, dict):
                raise ValueError("不是 JSON 对象")
            ev.setdefault("event_id", f"{fp.stem}_L{lineno}")
            ev.setdefault("volume", 1)
            ev.setdefault("chapter", int(ev.get("tick", 0)))
            ev.setdefault("tick", chapter_to_tick(cfg, ev["volume"], ev["chapter"]))
            ev.setdefault("actor", "")
            ev.setdefault("target", "")
            ev.setdefault("depends_on", [])
            ev.setdefault("payload", {})
            ev.setdefault("source", "planned")
        except Exception as ex:
            msg = f"[CORRUPT_EVENT_LINE] {fp.name}:{lineno}: 损坏事件行已跳过（{ex}｜原文截断：{s[:80]}）"
            if parse_errors is not None:
                parse_errors.append(msg)
            sys.stderr.write(
                "[LEDGER][WARNING] %s 第 %d 行损坏已跳过（原文截断：%s）。可手工修剪该行；卷1创世可用 `world-init --force` 重建。\n"
                % (fp.name, lineno, s[:80])
            )
            continue
        out.append(ev)
    return out


# ── 持久化物化快照 ────────────────────────────────────────────────────────────
# 进程内缓存 _MATER_CACHE 只对长驻进程有效；真实用法是「每条命令一个进程」，且每次追加事件后账本指纹必变，命中率为 0，
# 于是每次物化都要全量解析并重放整本事件流（每章固定开销随章数线性增长）。快照把「已重放前缀」的状态落到盘上：
# 单个 sqlite 文件 = 世界状态 + 一张 _nf_snapshot 表（前缀记录 / 违规列表 / 末尾事件键 / 代码与规则指纹）。
_SNAPSHOT_NAME = "snapshot.sqlite3"
_SNAPSHOT_PREV_NAME = "snapshot.prev.sqlite3"
_SNAPSHOT_SCHEMA = "novel-forge.world_snapshot.v1"
_KERNEL_CODE_ID = None


def _snapshot_path(cfg) -> Path:
    """最新一份快照的路径。"""
    return ledger_dir(cfg) / _SNAPSHOT_NAME


def _snapshot_paths(cfg) -> list:
    """快照候选，新 → 旧。只留两份：最新一份服务「最新状态」，上一份服务「回看上一 tick」——
    章包的 compile_light_cone 与契约预演都按 tick-1 取历史视角，只有最新快照时这类视图每次都得全量重放。"""
    return [ledger_dir(cfg) / _SNAPSHOT_NAME, ledger_dir(cfg) / _SNAPSHOT_PREV_NAME]


def _event_raw_key(e: dict) -> list:
    """快照里记录的末尾事件键 [tick, event_id]（JSON 友好，读回后再转排序键）。"""
    return [int(e["tick"]), str(e.get("event_id") or "")]


def _kernel_code_id() -> str:
    """本模块源码的指纹：重放逻辑 / 表结构 / 规则默认值只要改了一个字，旧快照自动作废（保守，但绝不会用到陈旧状态）。"""
    global _KERNEL_CODE_ID
    if _KERNEL_CODE_ID is None:
        try:
            _KERNEL_CODE_ID = hashlib.sha1(Path(__file__).read_bytes()).hexdigest()
        except OSError:
            _KERNEL_CODE_ID = ""
    return _KERNEL_CODE_ID


def _snapshot_identity(cfg, rules) -> tuple:
    """账本内容之外同样决定重放结果的三样：本模块代码（另行比较）、世界规则、卷章配置。"""
    rules_id = hashlib.sha1(json.dumps(rules, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()
    totals = {str(v): int(cfg.volume_total_chapters(v)) for v in range(1, max(1, cfg.volume_count()) + 1)}
    return rules_id, totals


def _parse_bytes_range(raw: bytes, start: int, fp, cfg, prefix_errors: list = None, tail_errors: list = None) -> tuple:
    """解析 raw[start:] 里的事件，返回 (events, 可计入快照前缀的结束偏移)。

    末尾没有换行的半行：能解析出事件（手工补写漏了换行）就计入前缀；解析不出（torn write）就不计入——
    之后它被补全、或与后续追加粘成一行时，落在下一次的尾部增量里被重新解析，口径与全量解析一致。
    """
    seg = raw[start:]
    cut = seg.rfind(b"\n") + 1
    line0 = raw.count(b"\n", 0, start) + 1
    head = _parse_event_lines(seg[:cut].decode("utf-8", "replace"), fp, cfg, first_lineno=line0, parse_errors=prefix_errors)
    rest_errs = []
    rest = _parse_event_lines(seg[cut:].decode("utf-8", "replace"), fp, cfg, first_lineno=line0 + seg[:cut].count(b"\n"), parse_errors=rest_errs)
    if rest:
        if prefix_errors is not None:
            prefix_errors.extend(rest_errs)
    else:
        if tail_errors is not None:
            tail_errors.extend(rest_errs)
    return head + rest, (start + len(seg) if rest else start + cut)


def _read_ledger(cfg) -> tuple:
    """一次性读取全部事件文件：返回 (events, files, prefix_errors, tail_errors)，四者严格同源。

    files = {文件名: {"size": 字节数, "sha256": 前缀哈希}} 记录的是「这次实际解析过的前缀」。快照落盘只能用这份记录，
    绝不能在落盘时重新 stat / 重新读文件：并发追加会让快照声称覆盖一条它其实没重放的事件，之后那条事件永远丢失。
    """
    edir = events_dir(cfg)
    events, files, prefix_errors, tail_errors = [], {}, [], []
    if not edir.exists():
        return events, files, prefix_errors, tail_errors
    for fp in sorted(edir.glob("*.jsonl")):
        raw = fp.read_bytes()
        evs, end = _parse_bytes_range(raw, 0, fp, cfg, prefix_errors=prefix_errors, tail_errors=tail_errors)
        files[fp.name] = {"size": end, "sha256": hashlib.sha256(raw[:end]).hexdigest()}
        events.extend(evs)
    events.sort(key=_event_order_key)
    return events, files, prefix_errors, tail_errors


def _load_snapshot(cfg, rules_id: str, totals: dict, sp):
    """读一份持久化快照并校验账本前缀。返回 None（不可用，走全量重放）或 (conn, meta, tails, files)。

    tails = 快照点之后新增的事件；files = 追平 tails 之后的新前缀记录（供回写快照）。
    """
    if not _CAN_CLONE_SQLITE or not _kernel_code_id():
        return None
    try:
        data = sp.read_bytes()
    except OSError:
        return None
    conn = None
    try:
        conn = sqlite3.connect(":memory:")
        conn.deserialize(data)
        row = conn.execute("SELECT value FROM _nf_snapshot WHERE key='meta'").fetchone()
        meta = json.loads(row[0])
        conn.execute("DROP TABLE IF EXISTS _nf_snapshot")  # 返回给调用方的连接只保留标准表
    except Exception:
        if conn is not None:
            conn.close()
        return None
    old_files = meta.get("files") if isinstance(meta, dict) else None
    if (not isinstance(meta, dict) or meta.get("schema") != _SNAPSHOT_SCHEMA or meta.get("code") != _kernel_code_id()
            or meta.get("rules") != rules_id or meta.get("vol_totals") != totals or not isinstance(old_files, dict)):
        conn.close()
        return None
    edir = events_dir(cfg)
    tails, files, prefix_errors, tail_errors = [], {}, [], []
    try:
        names = sorted(fp.name for fp in edir.glob("*.jsonl")) if edir.exists() else []
        if any(n not in names for n in old_files):
            conn.close()
            return None  # 快照覆盖过的文件被删 / 被改名
        for name in names:
            fp, rec = edir / name, old_files.get(name) or {}
            off = int(rec.get("size") or 0)
            with open(fp, "rb") as f:
                raw = f.read()
            head = raw[:off]
            if rec and (len(head) != off or hashlib.sha256(head).hexdigest() != rec.get("sha256") or (len(raw) > off and not head.endswith(b"\n"))):
                conn.close()
                return None  # 快照点之前的内容被改过 / 文件被截断 / 前缀停在半行上
            h = hashlib.sha256(head)
            if len(raw) > off:
                evs, end = _parse_bytes_range(raw, off, fp, cfg, prefix_errors=prefix_errors, tail_errors=tail_errors)
                h.update(raw[off:end])
            else:
                evs, end = [], off
            files[name] = {"size": end, "sha256": h.hexdigest()}
            tails.extend(evs)
    except OSError:
        conn.close()
        return None
    return conn, meta, tails, files, prefix_errors, tail_errors


def _snapshot_last_key(sp: Path):
    """读一份快照里记录的末尾事件键 [tick, event_id]；读不出返回 None。"""
    c = None
    try:
        c = sqlite3.connect(":memory:")
        c.deserialize(sp.read_bytes())
        return json.loads(c.execute("SELECT value FROM _nf_snapshot WHERE key='meta'").fetchone()[0]).get("last_key")
    except Exception:
        return None
    finally:
        try:
            c.close()
        except Exception:
            pass


def _atomic_write_bytes(dst: Path, data: bytes, tmp_path: Path):
    """通过临时文件 + fsync + os.replace 原子落盘（Windows 下遇短暂占用退避重试）。"""
    with open(tmp_path, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    for i in range(10):
        try:
            os.replace(tmp_path, dst)
            return
        except PermissionError:
            if i == 9:
                raise
            time.sleep(0.03 * (i + 1))


def _write_snapshot(cfg, conn, violations, last_key, files, rules_id: str, totals: dict) -> bool:
    """把当前世界状态连同前缀记录写成单个快照文件（持 FileLock + 原子轮转与替换）。失败只告警：快照是加速缓存，不影响本次物化结果。"""
    if not _CAN_CLONE_SQLITE or not _kernel_code_id():
        return False
    latest, prev = _snapshot_paths(cfg)
    snap = None
    tmp = latest.with_name("%s.%d.tmp" % (_SNAPSHOT_NAME, os.getpid()))
    prev_tmp = prev.with_name("%s.%d.tmp" % (_SNAPSHOT_PREV_NAME, os.getpid()))
    try:
        conn.commit()
        snap = sqlite3.connect(":memory:")
        snap.deserialize(conn.serialize())
        snap.execute("CREATE TABLE IF NOT EXISTS _nf_snapshot (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        meta = {
            "schema": _SNAPSHOT_SCHEMA, "code": _kernel_code_id(), "rules": rules_id, "vol_totals": totals,
            "last_key": list(last_key) if last_key else None,
            "files": files, "violations": list(violations),
        }
        snap.execute("INSERT OR REPLACE INTO _nf_snapshot(key, value) VALUES ('meta', ?)", (json.dumps(meta, ensure_ascii=False),))
        snap.commit()
        payload = snap.serialize()
        with FileLock(ledger_dir(cfg) / ".snapshot.lock", timeout=10.0, label="世界状态快照"):
            prev_key = _snapshot_last_key(latest) if latest.exists() else None
            if prev_key is not None and prev_key != last_key:
                # 原子轮转：旧快照通过临时文件 + os.replace 让位给「上一份」，避免并发写截断 snapshot.prev.sqlite3
                _atomic_write_bytes(prev, latest.read_bytes(), prev_tmp)
            _atomic_write_bytes(latest, payload, tmp)
        return True
    except (OSError, sqlite3.Error, ValueError) as ex:
        sys.stderr.write("[LEDGER][WARNING] 世界状态快照写入失败（不影响本次结果，下次全量重放）：%s\n" % ex)
        for t in (tmp, prev_tmp):
            try:
                if t.exists():
                    os.remove(t)
            except OSError:
                pass
        return False
    finally:
        if snap is not None:
            snap.close()


def _state_at(cfg, up_to_tick, rules):
    """物化「截至 up_to_tick（None = 最新）」的世界状态，返回 (conn, violations)。

    快路径：持久化快照 + 只重放快照点之后新增的事件，开销与账本总量无关。候选快照新 → 旧逐个试：
    最新快照的末尾 tick 已经超过要看的 tick 时（章包 / 契约预演按 tick-1 回看），用上一份快照。
    都用不上时退回全量重放（进程内按账本指纹缓存），并把最新状态写回快照。
    """
    rules_id, totals = _snapshot_identity(cfg, rules)
    for sp in _snapshot_paths(cfg):
        snap = _load_snapshot(cfg, rules_id, totals, sp)
        if snap is None:
            continue
        conn, meta, tails, files, prefix_errors, tail_errors = snap
        last = meta.get("last_key")
        last_key = (int(last[0]), _event_id_sort_key(str(last[1]))) if last else None
        tails.sort(key=_event_order_key)
        # 快照只保证「前 N 条事件」的顺序：新增事件若排在快照末尾之前（补录旧 tick 的事件、新出现的卷文件），只能整体重放
        in_order = last_key is None or all(_event_order_key(e) >= last_key for e in tails)
        if in_order and (last_key is None or up_to_tick is None or int(up_to_tick) >= last_key[0]):
            violations = list(meta.get("violations") or [])
            violations.extend(prefix_errors)
            applied = tails if up_to_tick is None else [e for e in tails if int(e["tick"]) <= int(up_to_tick)]
            for ev in applied:
                violations.extend(apply_event_to_db(conn, ev, rules))
            conn.commit()
            if len(applied) == len(tails) and (tails or prefix_errors or sp != _snapshot_path(cfg)):
                # 已追平账本：把新状态写回快照（用的是上一份、且没有新增时也回写，顺带修好损坏的最新快照）
                _write_snapshot(cfg, conn, violations, _event_raw_key(applied[-1]) if applied else last, files, rules_id, totals)
            return conn, violations + tail_errors
        conn.close()

    # 全量重放
    key = _ledger_fingerprint(cfg, up_to_tick)
    conn, violations, files, last_key = None, [], {}, None
    cached = _MATER_CACHE.get(key)
    if cached and _CAN_CLONE_SQLITE:
        try:
            conn = sqlite3.connect(":memory:")
            conn.deserialize(cached[0])
            violations = list(cached[1])
        except Exception:
            conn, violations = None, []
    if conn is None:
        events, files, prefix_errors, tail_errors = _read_ledger(cfg)
        violations.extend(prefix_errors)
        # 要看的 tick 已经覆盖账本里全部事件时，这份状态就是「最新状态」，照样写回快照：
        # 主流水线里每一步都带 up_to_tick（离屏推演 / 雷达按本章 tick，章包 / 契约预演按上一 tick），
        # 只在 up_to_tick=None 时落盘的话，真实流程里快照永远建不起来。
        is_latest = up_to_tick is None or all(int(e["tick"]) <= int(up_to_tick) for e in events)
        if up_to_tick is not None:
            events = [e for e in events if int(e["tick"]) <= int(up_to_tick)]
        conn = sqlite3.connect(":memory:")
        conn.executescript(SCHEMA_SQL)
        for ev in events:
            violations.extend(apply_event_to_db(conn, ev, rules))
        conn.commit()
        last_key = _event_raw_key(events[-1]) if events else None
        all_violations = violations + tail_errors
        if _CAN_CLONE_SQLITE:
            _MATER_CACHE[key] = (conn.serialize(), list(all_violations))
            while len(_MATER_CACHE) > _MATER_CACHE_LIMIT:
                _MATER_CACHE.pop(next(iter(_MATER_CACHE)))
        if is_latest:
            _write_snapshot(cfg, conn, violations, last_key, files, rules_id, totals)
        return conn, all_violations
    return conn, violations


def materialize(cfg, up_to_tick=None, extra_events=None):
    """从 JSONL 事件流在内存中物化 SQLite MVCC 快照，返回 (conn, violations, rules)。

    每次返回独立连接（不共享可变状态）。开销与账本总量无关：优先复用持久化快照 ledger/snapshot.sqlite3，
    只重放快照点之后新增的事件；快照不可用时全量重放并回填（见 _state_at）。
    携带 extra_events 时在「截至 up_to_tick 的账本状态」之上按给定顺序追加应用（不入快照，避免污染缓存）。
    """
    rules = load_world_rules(cfg)
    conn, violations = _state_at(cfg, up_to_tick, rules)
    for ev in (extra_events or []):
        violations.extend(apply_event_to_db(conn, ev, rules))
    conn.commit()
    drift = warn_tick_drift_once(cfg)
    rules["tick_drift"] = bool(drift.get("tick_drift"))  # 供上层展示的漂移标记
    return conn, violations, rules


def query_epistemic_view(conn: sqlite3.Connection, actor: str) -> dict:
    """提取指定视点人物在当前 MVCC 切面下的三层认知视图（已知 / 误判 / 盲区禁忌 / 读者戏剧反讽）。"""
    facts = conn.execute("SELECT id, summary, truth_value, established_tick, category, leak_keywords_json FROM facts ORDER BY established_tick, id").fetchall()
    beliefs = {
        r[0]: {"state": r[1], "believed_value": r[2], "updated_tick": r[3]}
        for r in conn.execute("SELECT fact_id, state, believed_value, updated_tick FROM beliefs WHERE actor=?", (actor,)).fetchall()
    }
    reader_k = {
        r[0]: {"state": r[1], "learned_tick": r[2]}
        for r in conn.execute("SELECT fact_id, state, learned_tick FROM reader_knowledge").fetchall()
    }
    known, suspected, false_beliefs, forbidden_secrets, dramatic_irony = [], [], [], [], []
    for fid, summary, truth, est_t, cat, lk_json in facts:
        b = beliefs.get(fid, {"state": "UNKNOWN", "believed_value": "", "updated_tick": 0})
        rk = reader_k.get(fid, {"state": "UNKNOWN", "learned_tick": 0})
        item = {
            "fact_id": fid,
            "summary": summary,
            "truth_value": truth,
            "established_tick": est_t,
            "category": cat,
            "leak_keywords": json.loads(lk_json or "[]"),
            "actor_state": b["state"],
            "believed_value": b["believed_value"],
            "reader_state": rk["state"],
        }
        if b["state"] == "BELIEVES_TRUE":
            known.append(item)
        elif b["state"] == "SUSPECTED":
            suspected.append(item)
        elif b["state"] == "BELIEVES_FALSE":
            false_beliefs.append(item)
            if rk["state"] == "BELIEVES_TRUE":
                dramatic_irony.append(item)
        else:
            forbidden_secrets.append(item)
            if rk["state"] == "BELIEVES_TRUE":
                dramatic_irony.append(item)
    return {
        "actor": actor,
        "known": known,
        "suspected": suspected,
        "false_beliefs": false_beliefs,
        "forbidden_secrets": forbidden_secrets,
        "dramatic_irony": dramatic_irony,
    }


def snapshot_dict(conn: sqlite3.Connection, tick=None, pov: str = None) -> dict:
    """将当前 SQLite MVCC 切面导出为可序列化字典。"""
    entities = {}
    for r in conn.execute("SELECT id, name, kind, alive, location, power_tier, resources_json, injuries_json, status_json, last_tick, died_tick, meta_json FROM entities ORDER BY id"):
        entities[r[0]] = {
            "id": r[0], "name": r[1], "kind": r[2], "alive": bool(r[3]), "location": r[4],
            "power_tier": r[5], "resources": json.loads(r[6]), "injuries": json.loads(r[7]),
            "status": json.loads(r[8]), "last_tick": r[9], "died_tick": r[10], "meta": json.loads(r[11]),
        }
    items = {}
    for r in conn.execute("SELECT id, name, owner, consumed, durability, location, last_tick, meta_json FROM items ORDER BY id"):
        items[r[0]] = {
            "id": r[0], "name": r[1], "owner": r[2], "consumed": bool(r[3]),
            "durability": r[4], "location": r[5], "last_tick": r[6], "meta": json.loads(r[7]),
        }
    facts = {}
    for r in conn.execute("SELECT id, summary, truth_value, established_tick, category, leak_keywords_json FROM facts ORDER BY established_tick, id"):
        facts[r[0]] = {
            "id": r[0], "summary": r[1], "truth_value": r[2],
            "established_tick": r[3], "category": r[4], "leak_keywords": json.loads(r[5]),
        }
    relations = [
        {"src": r[0], "dst": r[1], "score": r[2], "label": r[3], "updated_tick": r[4]}
        for r in conn.execute("SELECT src, dst, score, label, updated_tick FROM relations ORDER BY src, dst")
    ]
    foreshadowing = [
        {
            "id": r[0], "summary": r[1], "planted_tick": r[2], "last_echo_tick": r[3],
            "target_min_tick": r[4], "target_max_tick": r[5], "ttl": r[6], "weight": r[7],
            "status": r[8], "payoff_tick": r[9],
        }
        for r in conn.execute("SELECT id, summary, planted_tick, last_echo_tick, target_min_tick, target_max_tick, ttl, weight, status, payoff_tick FROM foreshadowing ORDER BY planted_tick, id")
    ]
    factions = [
        {
            "id": r[0], "name": r[1], "goal": r[2], "phase": r[3], "resources": r[4],
            "cadence": r[5], "last_tick": r[6], "agenda": json.loads(r[7]),
        }
        for r in conn.execute("SELECT id, name, goal, phase, resources, cadence, last_tick, agenda_json FROM factions ORDER BY id")
    ]
    out = {
        "tick": tick,
        "entities": entities,
        "items": items,
        "facts": facts,
        "relations": relations,
        "foreshadowing": foreshadowing,
        "factions": factions,
    }
    if pov:
        out["epistemic_view"] = query_epistemic_view(conn, pov)
    return out


def run_offscreen_world_tick(cfg, current_tick: int, volume: int = 1, chapter: int = None, dry_run: bool = False) -> list:
    """幕后世界时钟：推动已到周期（cadence）的幕后势力按议程（GOAP agenda）演化，生成 OFFSCREEN_TICK + FACT_ASSERT 事件。"""
    ch = current_tick if chapter is None else chapter
    conn, _, _ = materialize(cfg, up_to_tick=current_tick)
    generated = []
    rows = conn.execute("SELECT id, name, goal, phase, resources, cadence, last_tick, agenda_json FROM factions ORDER BY id").fetchall()
    for fid, fname, goal, phase, resources, cadence, last_t, agenda_json in rows:
        agenda = json.loads(agenda_json or "[]")
        if (current_tick - int(last_t)) < int(cadence):
            continue
        if int(phase) >= len(agenda):
            continue
        step = agenda[int(phase)]
        if not isinstance(step, dict):
            step = {"summary": str(step)}
        cost = float(step.get("resource_cost", 0.0))
        if resources < cost:
            continue
        new_phase = int(phase) + 1
        step_summary = str(step.get("summary") or f"{fname} 推进计划阶段 {new_phase}")
        generated.append({
            "tick": current_tick,
            "volume": volume,
            "chapter": ch,
            "type": "OFFSCREEN_TICK",
            "actor": fid,
            "target": fid,
            "payload": {
                "faction_id": fid,
                "faction_name": fname,
                "new_phase": new_phase,
                "resource_delta": -cost + float(step.get("resource_gain", 0.0)),
                "summary": step_summary,
                "public_rumor": str(step.get("public_rumor") or ""),
            },
            "depends_on": [],
            "source": "offscreen",
        })
        fact_id = str(step.get("fact_id") or f"OFF_{fid}_P{new_phase}")
        generated.append({
            "tick": current_tick,
            "volume": volume,
            "chapter": ch,
            "type": "FACT_ASSERT",
            "actor": fid,
            "target": fact_id,
            "payload": {
                "fact_id": fact_id,
                "summary": step_summary,
                "truth_value": step_summary,
                "category": "offscreen_world",
                "known_by": list(step.get("known_by") or [fid]),
                "reader_knows": bool(step.get("reader_knows", False)),
                "leak_keywords": list(step.get("leak_keywords") or []),
            },
            "depends_on": [],
            "source": "offscreen",
        })
    conn.close()
    if generated and not dry_run:
        return append_events(cfg, generated, volume=volume)
    return generated
