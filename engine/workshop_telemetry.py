# -*- coding: utf-8 -*-
"""Novel Forge 零 Token 工坊遥测引擎（workshop_telemetry）。

职责：
1. 维护原子落盘的 `<reports_dir>/workshop-state.json`（先写 `.tmp` 再 `os.replace`，避免并发轮询读到半截 JSON）；
2. 扫描真实项目磁盘状态（`novel.config.json`、各卷细纲、已完成正文、写作台账、章包大小与缓存命中），
   即使在工作流开跑前或跨会话续跑时也能精准还原全书整体进度；
3. 记录当前工作流运行进度（阶段步进、活跃卷/章、活跃角色与模型分级、耗时与 ETA）以及
   本次/累计 Token 消耗与省耗对比（按 0-Token Python / flash_lite / flash / inherit 分层核算）；
4. 自动同步渲染离线自包含像素编辑部 3D 实时工坊与 v2 拓扑看板快照 `<reports_dir>/workshop-dashboard.html`。
"""
import argparse
import copy
import datetime
import io
import json
import os
import re
import sys
import time
from pathlib import Path

ENGINE_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = ENGINE_DIR.parent
sys.path.insert(0, str(ENGINE_DIR))

from config_loader import BookConfig, load_config, num_to_cn  # noqa: E402
from ctx_lib import Outline  # noqa: E402
import ctx_prose_review  # noqa: E402
import narrative_telemetry as nt  # noqa: E402
import world_kernel as wk  # noqa: E402

SCHEMA_VERSION = 1
TRADITIONAL_BASELINE_TOKENS_PER_CHAPTER = 480000  # 传统整卷反复喂入上下文均章基准估算
MAX_EVENTS = 48
MAX_CHAPTER_HISTORY = 60

WORKFLOW_LABELS = {
    "write_chapter": "单章极低耗写稿",
    "write_volume": "整卷循环写稿",
    "volume_outline_check": "卷级大纲全面体检",
    "consistency_audit": "跨卷一致性与雷区体检",
    "manuscript_audit": "完本全书 Map-Reduce 质检",
    "book_pipeline": "多卷完本总流水线",
    "idle": "工坊待命中",
}


def now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def now_hms():
    return datetime.datetime.now().strftime("%H:%M:%S")


def estimate_tokens(text_or_chars):
    """确定性中英混合 Token 估算器（零网络/零模型调用）。

    - 传入 int：按中文长篇均值 0.72 tok/字 估算；
    - 传入 str：CJK 字符 0.72、ASCII/标点 0.30。
    """
    if isinstance(text_or_chars, (int, float)):
        return max(0, int(round(float(text_or_chars) * 0.72)))
    if not text_or_chars:
        return 0
    s = str(text_or_chars)
    cjk = len(re.findall(r"[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]", s))
    other = max(0, len(s) - cjk)
    return max(1, int(round(cjk * 0.72 + other * 0.30)))


def normalize_tier(model_name):
    m = str(model_name or "inherit").strip().lower()
    if m in ("0-token", "zero", "zero_token", "python", "none"):
        return "zero_token"
    if "lite" in m:
        return "flash_lite"
    if "flash" in m:
        return "flash"
    return "inherit"


def _empty_tiers():
    return {
        "zero_token": {"label": "0-Token Python", "ops": 0, "calls": 0, "input": 0, "output": 0, "tokens": 0},
        "flash_lite": {"label": "flash_lite", "ops": 0, "calls": 0, "input": 0, "output": 0, "tokens": 0},
        "flash": {"label": "flash", "ops": 0, "calls": 0, "input": 0, "output": 0, "tokens": 0},
        "inherit": {"label": "主模型 (inherit)", "ops": 0, "calls": 0, "input": 0, "output": 0, "tokens": 0},
    }


def _default_state(project_root=""):
    return {
        "schema_version": SCHEMA_VERSION,
        "demo_mode": False,
        "updated_at": now_iso(),
        "project_root": str(project_root),
        "book": {
            "title": "未命名长篇",
            "protagonist": "主角",
            "volume_count": 1,
            "planned_chapters": 0,
            "completed_chapters": 0,
            "total_chars": 0,
            "overall_progress_pct": 0.0,
            "style_tone": "",
            "style_pacing": "",
        },
        "active_run": {
            "run_id": "",
            "workflow": "idle",
            "workflow_label": WORKFLOW_LABELS["idle"],
            "status": "idle",
            "volume": 1,
            "chapter": 0,
            "chapter_title": "",
            "range": [0, 0],
            "run_completed": 0,
            "run_total": 0,
            "run_progress_pct": 0.0,
            "current_phase": "等待启动工作流",
            "phase_index": 0,
            "phase_total": 0,
            "phases": [],
            "active_role": "待命",
            "active_model": "0-token",
            "started_at": "",
            "elapsed_sec": 0,
            "eta_sec": None,
            "summary": "",
        },
        "volumes": [],
        "tokens": {
            "accounting_mode": "deterministic_estimate",
            "run_total": 0,
            "run_input": 0,
            "run_output": 0,
            "cumulative_total": 0,
            "cumulative_input": 0,
            "cumulative_output": 0,
            "avg_per_chapter": 0,
            "traditional_baseline_per_chapter": TRADITIONAL_BASELINE_TOKENS_PER_CHAPTER,
            "traditional_baseline_total": 0,
            "saved_tokens": 0,
            "savings_pct": 0.0,
            "cache_hits": 0,
            "cache_misses": 0,
            "cache_hit_pct": 0.0,
            "avg_pack_chars": 0,
            "avg_review_pack_chars": 0,
            "zero_token_ops": 0,
            "tiers": _empty_tiers(),
            "chapter_history": [],
        },
        "events": [],
        "server_url": "",
    }


def atomic_replace_text(path: Path, text: str, retries: int = 8):
    """Windows/POSIX 并发安全的原子写盘（MCP 实时轮询并发读句柄时自动短暂退避重试，绝不击穿主工作流）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.{time.monotonic_ns() % 1000000}.tmp")
    try:
        with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        for attempt in range(max(1, retries)):
            try:
                os.replace(tmp, path)
                return True
            except PermissionError:
                if attempt + 1 < retries:
                    time.sleep(0.015 * (attempt + 1))
                else:
                    # 最终退回原地覆写（共享读句柄下 Windows 允许覆盖打开或容忍本次瞬时丢帧，绝不炸停工作流）
                    try:
                        with io.open(path, "w", encoding="utf-8", newline="\n") as f:
                            f.write(text)
                        return True
                    except OSError:
                        return False
            except OSError:
                return False
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
    return False


def _atomic_write_json(path: Path, data: dict):
    text = json.dumps(data, ensure_ascii=False, indent=2)
    atomic_replace_text(path, text)


def _count_prose_chars(fp: Path):
    try:
        lines = fp.read_text(encoding="utf-8").splitlines()
    except Exception:
        return 0
    return len("".join(ln.strip() for ln in lines if ln.strip() and not ln.startswith("#")))


def _parse_ledger(ledger_path: Path):
    """解析写作台账（返回 {ch: {gate, verdict, findings}}）。"""
    out = {}
    if not ledger_path.exists():
        return out
    try:
        text = ledger_path.read_text(encoding="utf-8")
    except Exception:
        return out
    for line in text.splitlines():
        m = re.match(r"^\|\s*第(\d+)章\s*\|\s*(\d+)\s*\|\s*([^|]+)\|\s*([^|]+)\|\s*(\d+)\s*\|", line.strip())
        if m:
            ch = int(m.group(1))
            out[ch] = {
                "chars": int(m.group(2)),
                "gate": m.group(3).strip(),
                "verdict": m.group(4).strip(),
                "findings": int(m.group(5)),
            }
    return out


def state_path_for(cfg: BookConfig) -> Path:
    return cfg.path("reports_dir") / "workshop-state.json"


def dashboard_path_for(cfg: BookConfig) -> Path:
    return cfg.path("reports_dir") / "workshop-dashboard.html"


def server_meta_path_for(cfg: BookConfig) -> Path:
    return cfg.path("reports_dir") / "workshop-server.json"


def _read_existing_state(path: Path):
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("schema_version") == SCHEMA_VERSION:
            return data
    except Exception:
        pass
    return None


def scan_project_state(cfg: BookConfig, existing: dict = None) -> dict:
    """从磁盘真实状态刷新项目全局进度，并与既有遥测统计无损融合。"""
    st = copy.deepcopy(existing) if isinstance(existing, dict) else _default_state(cfg.root.as_posix())
    st["schema_version"] = SCHEMA_VERSION
    st["demo_mode"] = False
    st["project_root"] = cfg.root.as_posix()
    st["updated_at"] = now_iso()

    # 读取已有章节级遥测索引（保留单章 token、drift、实时活跃状态）
    prev_ch_map = {}
    for vobj in st.get("volumes") or []:
        vn = int(vobj.get("volume", 0))
        for cobj in vobj.get("chapters") or []:
            prev_ch_map[(vn, int(cobj.get("ch", 0)))] = cobj

    dna = cfg.style.get("dna") or {}
    vol_count = max(1, cfg.volume_count())
    volumes = []
    total_planned = 0
    total_completed = 0
    total_chars = 0
    pack_sizes = []
    rpack_sizes = []

    prose_dir_cache = {}
    for v in range(1, vol_count + 1):
        o = Outline(v, cfg)
        act_tuples = cfg.volume_acts(v)
        act_ranges = [(lo, hi) for _, lo, hi in act_tuples]
        ch_lo, ch_hi = cfg.volume_chapter_range(v)
        if o.ok and o.chapters:
            ch_lo = min(ch_lo, min(o.chapters.keys()))
            ch_hi = max(ch_hi, max(o.chapters.keys()))
        planned = max(1, ch_hi - ch_lo + 1)
        ledger = _parse_ledger(cfg.prose_dir(v) / "写作台账.md")
        ctx_dir = cfg.volume_work_dir(v) / "ctx"

        pdir_key = str(cfg.prose_dir(v).resolve())
        if pdir_key not in prose_dir_cache:
            prose_dir_cache[pdir_key] = ctx_prose_review.scan_prose_dir(cfg.prose_dir(v))
        prose_map = prose_dir_cache[pdir_key]

        ch_list = []
        v_completed = 0
        v_chars = 0
        for ch in range(ch_lo, ch_hi + 1):
            prev = prev_ch_map.get((v, ch), {})
            ch_meta = o.chapters.get(ch) if (o.ok and o.chapters) else None
            title = (ch_meta.get("name") if ch_meta else "") or prev.get("title") or f"第{ch}章"

            act_num = 1
            for idx, (lo, hi) in enumerate(act_ranges, 1):
                if lo <= ch <= hi:
                    act_num = idx
                    break

            pf = prose_map.get(ch)
            file_exists = bool(pf and pf.exists())
            # 复用已有字数缓存（若未变）或读取最新字数
            chars = _count_prose_chars(pf) if file_exists else int(prev.get("chars", 0))
            led = ledger.get(ch, {})
            gate = led.get("gate") or prev.get("gate") or ("清零" if file_exists else "")
            verdict = led.get("verdict") or prev.get("verdict") or ""
            findings = int(led.get("findings", prev.get("findings", 0)))

            # 确定状态：若当前活跃运行正在处理该章，保留其活跃状态
            prev_status = prev.get("status", "pending")
            if prev_status in ("packing", "drafting", "gate", "reviewing", "revising"):
                status = prev_status
            elif file_exists:
                status = "warning" if gate == "残留" else "done"
            else:
                status = "pending"

            if file_exists:
                v_completed += 1
                v_chars += chars

            pk = ctx_dir / f"ch{ch:03d}.md"
            rpk = ctx_dir / f"review-prose-ch{ch:03d}.md"
            pack_chars = pk.stat().st_size if pk.exists() else int(prev.get("pack_chars", 0))
            rpack_chars = rpk.stat().st_size if rpk.exists() else int(prev.get("review_pack_chars", 0))
            if pk.exists():
                try:
                    pack_chars = len(pk.read_text(encoding="utf-8"))
                except Exception:
                    pass
                pack_sizes.append(pack_chars)
            if rpk.exists():
                try:
                    rpack_chars = len(rpk.read_text(encoding="utf-8"))
                except Exception:
                    pass
                rpack_sizes.append(rpack_chars)

            ch_list.append({
                "ch": ch,
                "act": act_num,
                "title": title,
                "status": status,
                "chars": chars,
                "gate": gate,
                "verdict": verdict,
                "findings": findings,
                "drift": int(prev.get("drift", 0)),
                "pack_chars": pack_chars,
                "review_pack_chars": rpack_chars,
                "tokens": int(prev.get("tokens", 0)),
            })

        total_planned += planned
        total_completed += v_completed
        total_chars += v_chars
        volumes.append({
            "volume": v,
            "label": f"第{num_to_cn(v)}卷",
            "planned": planned,
            "completed": v_completed,
            "chars": v_chars,
            "progress_pct": round((v_completed / planned * 100.0) if planned else 0.0, 1),
            "acts": [list(x) for x in act_ranges],
            "chapters": ch_list,
        })

    st["volumes"] = volumes
    st["book"] = {
        "title": cfg.book.get("title", "未命名长篇"),
        "protagonist": cfg.book.get("protagonist", "主角"),
        "volume_count": vol_count,
        "planned_chapters": total_planned,
        "completed_chapters": total_completed,
        "total_chars": total_chars,
        "overall_progress_pct": round((total_completed / total_planned * 100.0) if total_planned else 0.0, 1),
        "style_tone": dna.get("tone", ""),
        "style_pacing": dna.get("pacing", ""),
    }

    tok = st.setdefault("tokens", _default_state()["tokens"])
    if pack_sizes:
        tok["avg_pack_chars"] = int(round(sum(pack_sizes) / len(pack_sizes)))
    if rpack_sizes:
        tok["avg_review_pack_chars"] = int(round(sum(rpack_sizes) / len(rpack_sizes)))
    _recompute_token_derived(st)

    # 补充存活本地服务 URL（若有）
    smeta = server_meta_path_for(cfg)
    if smeta.exists():
        try:
            sm = json.loads(smeta.read_text(encoding="utf-8"))
            st["server_url"] = sm.get("url", "")
        except Exception:
            pass
    st["v2"] = _collect_v2_telemetry(cfg, st)
    return st


def _map_active_v2_node(st: dict) -> int:
    run = st.get("active_run") or {}
    ph = str(run.get("current_phase") or "")
    if any(k in ph for k in ("台账", "发布", "完本", "差分", "蝴蝶")):
        return 6
    if any(k in ph for k in ("门", "审稿", "质检", "复核", "LSP")):
        return 5
    if any(k in ph for k in ("写稿", "精写", "修订", "渲染")):
        return 4
    if any(k in ph for k in ("博弈", "沙盘")):
        return 3
    if any(k in ph for k in ("章包", "光锥", "打包", "记忆")):
        return 2
    return 1


def _collect_v2_telemetry(cfg: BookConfig, st: dict) -> dict:
    """0-Token 收集 v2 事件溯源内核、分形节奏 PID 与伏笔半衰期雷达快照。"""
    has_ledger = wk.has_world_ledger(cfg)
    world_info = {
        "enabled": has_ledger,
        "events": 0, "entities": 0, "items": 0, "facts": 0,
        "foreshadow_open": 0, "factions": 0, "violations": 0, "violations_sample": [],
    }
    radar_alerts = []
    latest_vol = int((st.get("active_run") or {}).get("volume") or 1)
    latest_ch = max(1, int((st.get("active_run") or {}).get("chapter") or 1))

    if has_ledger:
        try:
            evs = wk.load_events(cfg)
            conn, viols, _ = wk.materialize(cfg)
            snap = wk.snapshot_dict(conn)
            conn.close()
            world_info.update({
                "events": len(evs),
                "entities": len(snap.get("entities") or {}),
                "items": len(snap.get("items") or {}),
                "facts": len(snap.get("facts") or {}),
                "foreshadow_open": sum(1 for f in (snap.get("foreshadowing") or []) if f.get("status") == "OPEN"),
                "factions": len(snap.get("factions") or []),
                "violations": len(viols),
                "violations_sample": viols[:5],
            })
            cur_tick = max([int(e.get("tick", 0)) for e in evs] + [wk.chapter_to_tick(cfg, latest_vol, latest_ch)])
            radar_alerts = nt.scan_foreshadowing_radar(cfg, cur_tick).get("alerts") or []
        except Exception:
            pass

    # Sample up to last 15 prose chapters in active volume for live tension waveform
    tension_curve = []
    pid_info = {"status": "NO_DATA", "actual_tension": 0, "target_tension": 50, "directives": []}
    next_lane = {"lane": "B", "reasons": ["常规推进"]}
    try:
        scanned = ctx_prose_review.scan_prose_dir(cfg.prose_dir(latest_vol))
        chs = sorted(scanned.keys())[-15:]
        if chs:
            sigs = [dict(nt.measure_chapter_signals(scanned[c]), chapter=c) for c in chs]
            tension_curve = [
                {"ch": s["chapter"], "tension": s["vector"]["tension"], "breathing": s["vector"]["breathing_room"], "hook": s["vector"]["hook_intensity"]}
                for s in sigs
            ]
            pid_info = nt.compute_pacing_pid(sigs, total_chapters=cfg.volume_total_chapters(latest_vol))
            next_lane = nt.route_chapter_lane(cfg, latest_vol, chs[-1] + 1, pid_info.get("directives"), radar_alerts)
    except Exception:
        pass

    return {
        "active_node": _map_active_v2_node(st),
        "world": world_info,
        "pacing": {
            "status": pid_info.get("status", "NO_DATA"),
            "actual_tension": pid_info.get("actual_tension", 0),
            "target_tension": pid_info.get("target_tension", 50),
            "directives": pid_info.get("directives") or [],
            "tension_curve": tension_curve,
        },
        "radar": radar_alerts[:6],
        "next_lane": next_lane,
    }


def _recompute_token_derived(st: dict):
    tok = st.setdefault("tokens", _default_state()["tokens"])
    tiers = tok.setdefault("tiers", _empty_tiers())
    for k, dv in _empty_tiers().items():
        if k not in tiers:
            tiers[k] = copy.deepcopy(dv)

    hits = int(tok.get("cache_hits", 0))
    misses = int(tok.get("cache_misses", 0))
    tok["cache_hit_pct"] = round((hits / (hits + misses) * 100.0) if (hits + misses) else 0.0, 1)

    hist = tok.get("chapter_history") or []
    completed = int(st.get("book", {}).get("completed_chapters", 0))
    cum = int(tok.get("cumulative_total", 0))
    denom_chs = max(len(hist), completed)
    if hist:
        tok["avg_per_chapter"] = int(round(sum(int(h.get("tokens", 0)) for h in hist) / len(hist)))
    elif denom_chs > 0 and cum > 0:
        tok["avg_per_chapter"] = int(round(cum / denom_chs))
    else:
        tok["avg_per_chapter"] = 0

    base_per_ch = int(tok.get("traditional_baseline_per_chapter", TRADITIONAL_BASELINE_TOKENS_PER_CHAPTER))
    # 对比基准：基于历史处理章数（或活跃工作流累计对比基准）
    baseline_chs = max(len(hist), 1 if cum > 0 else 0)
    explicit_base = int(tok.get("explicit_baseline_total", 0))
    baseline_total = max(explicit_base, baseline_chs * base_per_ch)
    tok["traditional_baseline_total"] = baseline_total
    if baseline_total > 0 and cum > 0:
        saved = max(0, baseline_total - cum)
        tok["saved_tokens"] = saved
        tok["savings_pct"] = round(min(99.5, saved / baseline_total * 100.0), 1)
    else:
        tok["saved_tokens"] = 0
        tok["savings_pct"] = 0.0


def build_demo_state() -> dict:
    """无 novel.config.json 时返回的示例预览态，保证侧栏/全局视图开箱即赏心悦目。"""
    st = _default_state("(未打开小说项目 · 示例预览)")
    st["demo_mode"] = True
    st["book"] = {
        "title": "星穹墨坊 · 演示工程",
        "protagonist": "林砚",
        "volume_count": 3,
        "planned_chapters": 54,
        "completed_chapters": 21,
        "total_chars": 67420,
        "overall_progress_pct": 38.9,
        "style_tone": "克制写实、画面具象、动作驱动",
        "style_pacing": "长短句交替；冲突紧凑，日常留白",
    }
    st["active_run"] = {
        "run_id": "demo-preview",
        "workflow": "write_volume",
        "workflow_label": "整卷循环写稿（演示态）",
        "status": "running",
        "volume": 2,
        "chapter": 4,
        "chapter_title": "青灯旧账",
        "range": [1, 18],
        "run_completed": 3,
        "run_total": 18,
        "run_progress_pct": 16.7,
        "current_phase": "2. 写手写稿（微批次轮换）",
        "phase_index": 2,
        "phase_total": 6,
        "phases": [
            {"name": "按需章包", "status": "done", "model": "0-token"},
            {"name": "写手写稿", "status": "active", "model": "inherit"},
            {"name": "机械门校验", "status": "pending", "model": "0-token"},
            {"name": "精简审稿", "status": "pending", "model": "inherit"},
            {"name": "局部修订", "status": "pending", "model": "inherit"},
            {"name": "零耗台账", "status": "pending", "model": "0-token"},
        ],
        "active_role": "Writer v2-b2",
        "active_model": "inherit",
        "started_at": now_iso(),
        "elapsed_sec": 248,
        "eta_sec": 1240,
        "summary": "运行 ctx.py init 或打开含 novel.config.json 的小说目录后将自动切换为真实项目实时遥测。",
    }
    vols = []
    specs = [(1, "第一卷", 18, 18), (2, "第二卷", 18, 3), (3, "第三卷", 18, 0)]
    for v, lbl, plan, comp in specs:
        chs = []
        for c in range(1, plan + 1):
            if v == 2 and c == 4:
                status, chars, gate, tok_c = "drafting", 1850, "", 16200
            elif c <= comp:
                status = "warning" if (v == 1 and c == 14) else "done"
                chars = 3050 + ((c * 137) % 420)
                gate = "残留" if status == "warning" else "清零"
                tok_c = 25800 + ((c * 811) % 6400)
            else:
                status, chars, gate, tok_c = "pending", 0, "", 0
            chs.append({
                "ch": c,
                "act": ((c - 1) // 6) + 1,
                "title": f"示例第{c}章" if not (v == 2 and c == 4) else "青灯旧账",
                "status": status,
                "chars": chars,
                "gate": gate,
                "verdict": "通过" if status == "done" else ("待局部复核" if status == "warning" else ""),
                "findings": 1 if status == "warning" else 0,
                "drift": 0,
                "pack_chars": 11200 if c <= comp + (1 if v == 2 else 0) else 0,
                "review_pack_chars": 4650 if c <= comp else 0,
                "tokens": tok_c,
            })
        vols.append({
            "volume": v,
            "label": lbl,
            "planned": plan,
            "completed": comp,
            "chars": sum(x["chars"] for x in chs if x["status"] in ("done", "warning")),
            "progress_pct": round(comp / plan * 100.0, 1),
            "acts": [[1, 6], [7, 12], [13, 18]],
            "chapters": chs,
        })
    st["volumes"] = vols
    hist = [
        {"key": f"v1-c{i}", "label": f"V1·{i:03d}", "tokens": 25800 + ((i * 811) % 6400), "pack_chars": 11200, "chars": 3180}
        for i in range(1, 19)
    ] + [
        {"key": f"v2-c{i}", "label": f"V2·{i:03d}", "tokens": 27400 + i * 900, "pack_chars": 11600, "chars": 3240}
        for i in range(1, 4)
    ]
    cum = sum(h["tokens"] for h in hist)
    st["tokens"] = {
        "accounting_mode": "demo_preview",
        "run_total": 87600,
        "run_input": 64800,
        "run_output": 22800,
        "cumulative_total": cum,
        "cumulative_input": int(cum * 0.74),
        "cumulative_output": cum - int(cum * 0.74),
        "avg_per_chapter": int(cum / len(hist)),
        "traditional_baseline_per_chapter": TRADITIONAL_BASELINE_TOKENS_PER_CHAPTER,
        "traditional_baseline_total": len(hist) * TRADITIONAL_BASELINE_TOKENS_PER_CHAPTER,
        "saved_tokens": len(hist) * TRADITIONAL_BASELINE_TOKENS_PER_CHAPTER - cum,
        "savings_pct": round((1 - cum / (len(hist) * TRADITIONAL_BASELINE_TOKENS_PER_CHAPTER)) * 100.0, 1),
        "cache_hits": 14,
        "cache_misses": 8,
        "cache_hit_pct": 63.6,
        "avg_pack_chars": 11350,
        "avg_review_pack_chars": 4650,
        "zero_token_ops": 112,
        "tiers": {
            "zero_token": {"label": "0-Token Python", "ops": 112, "calls": 0, "input": 0, "output": 0, "tokens": 0},
            "flash_lite": {"label": "flash_lite", "ops": 0, "calls": 4, "input": 11200, "output": 2400, "tokens": 13600},
            "flash": {"label": "flash", "ops": 0, "calls": 9, "input": 78000, "output": 11500, "tokens": 89500},
            "inherit": {"label": "主模型 (inherit)", "ops": 0, "calls": 42, "input": int(cum * 0.62), "output": cum - 13600 - 89500 - int(cum * 0.62), "tokens": cum - 13600 - 89500},
        },
        "chapter_history": hist,
    }
    st["events"] = [
        {"ts": now_hms(), "level": "info", "phase": "写手写稿", "message": "示例预览：未检测到 novel.config.json，当前展示三卷星轨工坊演示态", "tokens_delta": 0},
        {"ts": now_hms(), "level": "ok", "phase": "按需章包", "message": "卷二 ch004 命中增量缓存（11,600 字，含上章末 4 段衔接窗）", "tokens_delta": 0},
        {"ts": now_hms(), "level": "ok", "phase": "机械门", "message": "卷二 ch003 机械门清零｜审稿通过（0 必改｜29.2k tok）", "tokens_delta": 29200},
    ]
    st["v2"] = {
        "active_node": 4,
        "world": {"enabled": True, "events": 86, "entities": 14, "items": 19, "facts": 23, "foreshadow_open": 7, "factions": 3, "violations": 0, "violations_sample": []},
        "pacing": {
            "status": "BALANCED",
            "actual_tension": 64.5,
            "target_tension": 62.0,
            "directives": [],
            "tension_curve": [{"ch": i, "tension": 42 + ((i * 19) % 46), "breathing": 58 - ((i * 13) % 30), "hook": 55 + ((i * 11) % 35)} for i in range(1, 13)],
        },
        "radar": [
            {"id": "C_04", "summary": "港口旧账本缺页暗线", "state": "NEEDS_SUBTLE_ECHO", "heat": 0.29, "age_since_echo": 24},
            {"id": "S_11", "summary": "副官密信封蜡纹样", "state": "WINDOW_OPEN", "heat": 0.62, "age_since_echo": 8},
        ],
        "next_lane": {"lane": "A", "reasons": ["幕末转折章"]},
    }
    return st


class WorkshopTracker:
    """工作流内零 Token 遥测追踪器：负责更新状态并同步刷新 Three.js 看板快照。"""

    def __init__(self, cfg: BookConfig, workflow: str, auto_render: bool = True):
        self.cfg = cfg
        self.workflow = workflow
        self.auto_render = auto_render
        self.state_file = state_path_for(cfg)
        self.dashboard_file = dashboard_path_for(cfg)
        self._start_ts = time.time()
        self._ch_tokens = {}  # (vol, ch) -> tokens in current run
        existing = _read_existing_state(self.state_file)
        self.state = scan_project_state(cfg, existing)

    def _find_ch(self, volume: int, chapter: int):
        for vobj in self.state.get("volumes") or []:
            if int(vobj.get("volume", 0)) == int(volume):
                for cobj in vobj.get("chapters") or []:
                    if int(cobj.get("ch", 0)) == int(chapter):
                        return vobj, cobj
        return None, None

    def flush(self, render_html: bool = False):
        self.state["updated_at"] = now_iso()
        run = self.state["active_run"]
        if run.get("status") == "running":
            elapsed = max(0, int(time.time() - self._start_ts))
            run["elapsed_sec"] = elapsed
            rc = int(run.get("run_completed", 0))
            rt = int(run.get("run_total", 0))
            if rt > 0:
                run["run_progress_pct"] = round(min(100.0, rc / rt * 100.0), 1)
                if rc > 0 and rt > rc:
                    run["eta_sec"] = int(round(elapsed / rc * (rt - rc)))
                elif rc >= rt:
                    run["eta_sec"] = 0
        _recompute_token_derived(self.state)
        _atomic_write_json(self.state_file, self.state)
        if render_html and self.auto_render:
            try:
                import workshop_dashboard  # noqa: E402
                workshop_dashboard.render_dashboard_html(self.cfg, self.state)
            except Exception:
                pass

    def start_run(self, volume=1, chapter=0, chapter_title="", ch_range=None,
                  run_total=1, phases=None, active_role="编排器", active_model="0-token"):
        self._start_ts = time.time()
        self._ch_tokens = {}
        # 重置本次 run 计数，保留全书累计计数
        tok = self.state["tokens"]
        tok["run_total"] = 0
        tok["run_input"] = 0
        tok["run_output"] = 0
        # 清理上次遗留的半途活跃章节状态
        for vobj in self.state.get("volumes") or []:
            for cobj in vobj.get("chapters") or []:
                if cobj.get("status") in ("packing", "drafting", "gate", "reviewing", "revising"):
                    cobj["status"] = "done" if cobj.get("chars", 0) > 0 else "pending"

        phase_objs = []
        for idx, ph in enumerate(phases or []):
            if isinstance(ph, tuple):
                nm, md = ph[0], ph[1]
            elif isinstance(ph, dict):
                nm, md = ph.get("name", ""), ph.get("model", "0-token")
            else:
                nm, md = str(ph), "0-token"
            phase_objs.append({"name": nm, "status": "active" if idx == 0 else "pending", "model": md})

        self.state["active_run"] = {
            "run_id": f"{datetime.datetime.now().strftime('%Y%m%d-%H%M%S')}-{self.workflow}",
            "workflow": self.workflow,
            "workflow_label": WORKFLOW_LABELS.get(self.workflow, self.workflow),
            "status": "running",
            "volume": int(volume or 1),
            "chapter": int(chapter or 0),
            "chapter_title": str(chapter_title or ""),
            "range": list(ch_range) if ch_range else [int(chapter or 0), int(chapter or 0)],
            "run_completed": 0,
            "run_total": max(1, int(run_total or 1)),
            "run_progress_pct": 0.0,
            "current_phase": phase_objs[0]["name"] if phase_objs else "初始化",
            "phase_index": 1 if phase_objs else 0,
            "phase_total": len(phase_objs),
            "phases": phase_objs,
            "active_role": active_role,
            "active_model": active_model,
            "started_at": now_iso(),
            "elapsed_sec": 0,
            "eta_sec": None,
            "summary": "",
        }
        self.log_event(
            f"启动工作流「{WORKFLOW_LABELS.get(self.workflow, self.workflow)}」",
            level="info", phase="启动", flush=False,
        )
        self.flush(render_html=True)
        return self.dashboard_file

    def set_phase(self, index: int, name: str = None, role: str = None, model: str = None,
                  volume: int = None, chapter: int = None, chapter_title: str = None):
        run = self.state["active_run"]
        phases = run.get("phases") or []
        idx1 = max(1, int(index))
        for i, p in enumerate(phases, 1):
            if i < idx1:
                p["status"] = "done"
            elif i == idx1:
                p["status"] = "active"
                if name:
                    p["name"] = name
                if model:
                    p["model"] = model
            else:
                p["status"] = "pending"
        run["phase_index"] = idx1
        if name:
            run["current_phase"] = name
        elif 1 <= idx1 <= len(phases):
            run["current_phase"] = phases[idx1 - 1]["name"]
        if role is not None:
            run["active_role"] = role
        if model is not None:
            run["active_model"] = model
        if volume is not None:
            run["volume"] = int(volume)
        if chapter is not None:
            run["chapter"] = int(chapter)
        if chapter_title is not None:
            run["chapter_title"] = str(chapter_title)
        self.flush(render_html=False)

    def update_chapter(self, volume: int, chapter: int, status: str = None, title: str = None,
                       chars: int = None, gate: str = None, verdict: str = None,
                       findings: int = None, drift: int = None, pack_chars: int = None,
                       review_pack_chars: int = None, cache_hit: bool = None,
                       increment_run_completed: bool = False, render_html: bool = False):
        vobj, cobj = self._find_ch(volume, chapter)
        if cobj is not None:
            if status is not None:
                cobj["status"] = status
            if title is not None:
                cobj["title"] = title
            if chars is not None:
                cobj["chars"] = int(chars)
            if gate is not None:
                cobj["gate"] = gate
            if verdict is not None:
                cobj["verdict"] = verdict
            if findings is not None:
                cobj["findings"] = int(findings)
            if drift is not None:
                cobj["drift"] = int(drift)
            if pack_chars is not None:
                cobj["pack_chars"] = int(pack_chars)
            if review_pack_chars is not None:
                cobj["review_pack_chars"] = int(review_pack_chars)

            # 实时刷新该卷与全书完成度
            v_comp = sum(1 for x in vobj["chapters"] if x.get("status") in ("done", "warning"))
            v_chars = sum(int(x.get("chars", 0)) for x in vobj["chapters"] if x.get("status") in ("done", "warning"))
            vobj["completed"] = v_comp
            vobj["chars"] = v_chars
            vobj["progress_pct"] = round((v_comp / vobj["planned"] * 100.0) if vobj["planned"] else 0.0, 1)

            b_plan = sum(int(vo["planned"]) for vo in self.state["volumes"])
            b_comp = sum(int(vo["completed"]) for vo in self.state["volumes"])
            b_chars = sum(int(vo["chars"]) for vo in self.state["volumes"])
            self.state["book"]["planned_chapters"] = b_plan
            self.state["book"]["completed_chapters"] = b_comp
            self.state["book"]["total_chars"] = b_chars
            self.state["book"]["overall_progress_pct"] = round((b_comp / b_plan * 100.0) if b_plan else 0.0, 1)

        tok = self.state["tokens"]
        if cache_hit is True:
            tok["cache_hits"] = int(tok.get("cache_hits", 0)) + 1
        elif cache_hit is False:
            tok["cache_misses"] = int(tok.get("cache_misses", 0)) + 1

        if increment_run_completed:
            self.state["active_run"]["run_completed"] = int(self.state["active_run"].get("run_completed", 0)) + 1
            ch_tok = self._ch_tokens.get((int(volume), int(chapter)), 0)
            if cobj is not None and ch_tok > 0:
                cobj["tokens"] = ch_tok
            if ch_tok > 0:
                hist = tok.setdefault("chapter_history", [])
                key = f"v{volume}-c{chapter}"
                entry = {
                    "key": key,
                    "label": f"V{volume}·{chapter:03d}",
                    "tokens": ch_tok,
                    "pack_chars": int(cobj.get("pack_chars", 0)) if cobj else 0,
                    "chars": int(cobj.get("chars", 0)) if cobj else 0,
                }
                hist = [h for h in hist if h.get("key") != key] + [entry]
                tok["chapter_history"] = hist[-MAX_CHAPTER_HISTORY:]

        self.flush(render_html=render_html)

    def record_zero_op(self, ops: int = 1, baseline_saved: int = 0):
        tok = self.state["tokens"]
        tok["zero_token_ops"] = int(tok.get("zero_token_ops", 0)) + int(ops)
        tiers = tok.setdefault("tiers", _empty_tiers())
        tiers["zero_token"]["ops"] = int(tiers["zero_token"].get("ops", 0)) + int(ops)
        if baseline_saved > 0:
            tok["explicit_baseline_total"] = int(tok.get("explicit_baseline_total", 0)) + int(baseline_saved)

    def record_llm_call(self, model: str, input_tokens: int, output_tokens: int,
                        volume: int = None, chapter: int = None, calls: int = 1,
                        baseline_tokens: int = 0):
        tier = normalize_tier(model)
        inp = max(0, int(input_tokens))
        outp = max(0, int(output_tokens))
        tot = inp + outp

        tok = self.state["tokens"]
        tok["run_input"] = int(tok.get("run_input", 0)) + inp
        tok["run_output"] = int(tok.get("run_output", 0)) + outp
        tok["run_total"] = int(tok.get("run_total", 0)) + tot
        tok["cumulative_input"] = int(tok.get("cumulative_input", 0)) + inp
        tok["cumulative_output"] = int(tok.get("cumulative_output", 0)) + outp
        tok["cumulative_total"] = int(tok.get("cumulative_total", 0)) + tot
        if baseline_tokens > 0:
            tok["explicit_baseline_total"] = int(tok.get("explicit_baseline_total", 0)) + int(baseline_tokens)

        tiers = tok.setdefault("tiers", _empty_tiers())
        td = tiers[tier]
        td["calls"] = int(td.get("calls", 0)) + int(calls)
        td["input"] = int(td.get("input", 0)) + inp
        td["output"] = int(td.get("output", 0)) + outp
        td["tokens"] = int(td.get("tokens", 0)) + tot

        if volume is not None and chapter is not None:
            k = (int(volume), int(chapter))
            self._ch_tokens[k] = self._ch_tokens.get(k, 0) + tot
            _, cobj = self._find_ch(volume, chapter)
            if cobj is not None:
                cobj["tokens"] = self._ch_tokens[k]

    def log_event(self, message: str, level: str = "info", phase: str = "", tokens_delta: int = 0, flush: bool = True):
        ev = {
            "ts": now_hms(),
            "level": level,
            "phase": phase or self.state["active_run"].get("current_phase", ""),
            "message": str(message)[:220],
            "tokens_delta": int(tokens_delta),
        }
        evs = self.state.setdefault("events", [])
        evs.insert(0, ev)
        self.state["events"] = evs[:MAX_EVENTS]
        if flush:
            self.flush(render_html=False)

    def finish_run(self, status: str = "completed", summary: str = ""):
        run = self.state["active_run"]
        run["status"] = status
        run["summary"] = summary
        run["elapsed_sec"] = max(0, int(time.time() - self._start_ts))
        run["eta_sec"] = 0
        if status == "completed":
            for p in run.get("phases") or []:
                p["status"] = "done"
            if run.get("run_total", 0) > 0:
                run["run_completed"] = max(int(run.get("run_completed", 0)), int(run["run_total"]))
                run["run_progress_pct"] = 100.0
        self.log_event(
            summary or f"工作流「{run.get('workflow_label', self.workflow)}」已结束（{status}）",
            level="ok" if status == "completed" else "warn",
            phase="完成",
            flush=False,
        )
        self.flush(render_html=True)

    def summary_dict(self):
        tok = self.state["tokens"]
        book = self.state["book"]
        return {
            "dashboard_html": self.cfg.rel_posix(self.dashboard_file),
            "state_json": self.cfg.rel_posix(self.state_file),
            "overall_progress_pct": book["overall_progress_pct"],
            "completed_chapters": book["completed_chapters"],
            "planned_chapters": book["planned_chapters"],
            "run_tokens": tok["run_total"],
            "cumulative_tokens": tok["cumulative_total"],
            "savings_pct": tok["savings_pct"],
            "zero_token_ops": tok["zero_token_ops"],
        }


def _refresh_running_elapsed(st: dict) -> dict:
    """对正在运行中的状态在内存中顺延计算最新 elapsed_sec（不写盘）。"""
    run = st.get("active_run") or {}
    if run.get("status") == "running" and run.get("started_at"):
        try:
            dt = datetime.datetime.fromisoformat(run["started_at"])
            now = datetime.datetime.now(dt.tzinfo) if dt.tzinfo else datetime.datetime.now()
            elapsed = max(int(run.get("elapsed_sec", 0)), int((now - dt).total_seconds()))
            run["elapsed_sec"] = elapsed
            rc = int(run.get("run_completed", 0))
            rt = int(run.get("run_total", 0))
            if rc > 0 and rt > rc:
                run["eta_sec"] = int(round(elapsed / rc * (rt - rc)))
        except Exception:
            pass
    return st


def read_live_state(project_dir=None) -> tuple:
    """只读快路径（供 MCP 轮询与实时面板调用）：严禁写盘、严禁与运行中工作流产生竞态覆盖！"""
    try:
        cfg = load_config(project_dir)
    except SystemExit:
        return None, build_demo_state()
    if not getattr(cfg, "has_config", False):
        return None, build_demo_state()
    sf = state_path_for(cfg)
    existing = _read_existing_state(sf)
    if existing is not None:
        return cfg, _refresh_running_elapsed(existing)
    # 尚无 state 文件时仅做一次初始扫描并落盘
    st = scan_project_state(cfg, None)
    _atomic_write_json(sf, st)
    return cfg, st


def load_or_scan_state(project_dir=None) -> tuple:
    """加载或刷新项目状态；若已有活跃运行态则保留不覆盖；无 novel.config.json 返回 demo_state。"""
    try:
        cfg = load_config(project_dir)
    except SystemExit:
        return None, build_demo_state()
    if not getattr(cfg, "has_config", False):
        return None, build_demo_state()
    sf = state_path_for(cfg)
    existing = _read_existing_state(sf)
    if existing is not None and (existing.get("active_run") or {}).get("status") == "running":
        # 工作流运行期间严禁外部扫描覆盖写入 workshop-state.json（防竞态抹零 Token/阶段）
        return cfg, _refresh_running_elapsed(existing)
    st = scan_project_state(cfg, existing)
    _atomic_write_json(sf, st)
    return cfg, st


def main():
    ap = argparse.ArgumentParser(description="Novel Forge 零 Token 遥测扫描与状态导出")
    ap.add_argument("--project", default=None)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    cfg, st = load_or_scan_state(a.project)
    sys.stdout.reconfigure(encoding="utf-8")
    if a.json:
        print(json.dumps(st, ensure_ascii=False, indent=2))
    else:
        b = st["book"]
        t = st["tokens"]
        print(f"《{b['title']}》整体进度：{b['completed_chapters']}/{b['planned_chapters']} 章（{b['overall_progress_pct']}%｜{b['total_chars']} 字）")
        print(f"Token 累计：{t['cumulative_total']:,}｜本次：{t['run_total']:,}｜较传统省耗：{t['savings_pct']}%｜0-Token 操作：{t['zero_token_ops']} 次")
        if cfg:
            print(f"状态文件：{cfg.rel_posix(state_path_for(cfg))}")


if __name__ == "__main__":
    main()
