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
import math
import os
import re
import sys
import tempfile
import time
from collections import deque
from pathlib import Path

ENGINE_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = ENGINE_DIR.parent
sys.path.insert(0, str(ENGINE_DIR))

from config_loader import BookConfig, load_config, num_to_cn  # noqa: E402
from ctx_lib import Outline  # noqa: E402
import ctx_prose_review  # noqa: E402
import narrative_compiler as nc  # noqa: E402
import narrative_telemetry as nt  # noqa: E402
import world_kernel as wk  # noqa: E402

SCHEMA_VERSION = 1
TRADITIONAL_BASELINE_TOKENS_PER_CHAPTER = 480000  # 传统整卷反复喂入上下文均章基准估算
MAX_EVENTS = 48
MAX_CHAPTER_HISTORY = 60
STALE_RUNNING_TIMEOUT_SEC = 1800  # 30 分钟无心跳更新视为意外中断，避免旧任务永远卡在 running


def active_project_pointer_path() -> Path:
    """跨进程共享的当前活跃小说项目指针（供全局看板自动跟随新任务，零污染项目目录）。"""
    env_p = os.environ.get("NOVEL_FORGE_ACTIVE_POINTER")
    if env_p:
        return Path(env_p)
    return Path(tempfile.gettempdir()) / "novel-forge-active-project.json"


def record_active_project(cfg_or_dir, run_id: str = "", workflow: str = ""):
    """记录最近启动/打开的小说项目根目录，使已打开的 MCP 看板能自动切至新任务。"""
    try:
        root = cfg_or_dir.root if hasattr(cfg_or_dir, "root") else Path(str(cfg_or_dir))
        rp = root.resolve()
        if not (rp / "novel.config.json").exists():
            return
        payload = {
            "project_root": rp.as_posix(),
            "run_id": str(run_id or ""),
            "workflow": str(workflow or ""),
            "updated_at": now_iso(),
            "epoch": time.time(),
        }
        _atomic_write_json(active_project_pointer_path(), payload)
    except Exception:
        pass


def read_active_project() -> str:
    """读取最近活跃的小说项目根目录（无效或不存在则返回空串）。"""
    try:
        p = active_project_pointer_path()
        if not p.exists():
            return ""
        data = json.loads(p.read_text(encoding="utf-8"))
        pr = str(data.get("project_root") or "").strip()
        if pr and (Path(pr) / "novel.config.json").exists():
            return str(Path(pr).resolve())
    except Exception:
        pass
    return ""

WORKFLOW_LABELS = {
    "write_chapter": "单章极低耗写稿",
    "write_volume": "整卷循环写稿",
    "volume_outline_check": "卷级大纲全面体检",
    "consistency_audit": "跨卷一致性与雷区体检",
    "manuscript_audit": "完本全书 Map-Reduce 质检",
    "reader_eval": "商业读者四维评分",
    "length_deai_polish": "短章补齐与去AI精修",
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
    if "lite" in m or "nano" in m:
        return "flash_lite"
    if any(k in m for k in ("flash", "hydrogen", "mini", "haiku")):
        return "flash"
    return "inherit"


def _empty_tiers():
    return {
        "zero_token": {"label": "0-Token Python", "ops": 0, "calls": 0, "input": 0, "cache_read": 0, "output": 0, "tokens": 0},
        "flash_lite": {"label": "flash_lite", "ops": 0, "calls": 0, "input": 0, "cache_read": 0, "output": 0, "tokens": 0},
        "flash": {"label": "flash", "ops": 0, "calls": 0, "input": 0, "cache_read": 0, "output": 0, "tokens": 0},
        "inherit": {"label": "主模型 (inherit)", "ops": 0, "calls": 0, "input": 0, "cache_read": 0, "output": 0, "tokens": 0},
    }


def _find_antigravity_brain_dir():
    """定位 Antigravity 会话日志根目录（不存在则返回 None，平滑降级为确定性估算）。"""
    env_dir = os.environ.get("ANTIGRAVITY_BRAIN_DIR")
    if env_dir:
        p = Path(env_dir)
        if p.is_dir():
            return p
    cand = Path.home() / ".gemini" / "antigravity" / "brain"
    return cand if cand.is_dir() else None


_WORKFLOW_AGENT_MARKERS = (
    "独立新窗口",
    "档案管理员",
    "原文核实员",
    "逻辑审计总监",
    "毒舌出版",
    "资深文字编辑",
    "返回严格 json",
    "返回 json",
    "work/qc/",
    "work/volumes/",
    "work\\qc\\",
    "work\\volumes\\",
    "/ctx/ch",
    "\\ctx\\ch",
    "manuscript-ledger",
    "writing_pack",
    "章包",
    "审稿包",
)


def _project_path_needles(cfg: BookConfig) -> list:
    """生成用于精确识别本项目子 Agent transcript 的路径指纹（归一化小写）。"""
    needles = []
    try:
        rp = cfg.root.resolve()
        for s in (rp.as_posix(), str(rp)):
            sl = s.lower()
            if sl and sl not in needles:
                needles.append(sl)
    except Exception:
        pass
    name = cfg.root.name.lower() if cfg and cfg.root else ""
    return needles, name


def _is_project_workflow_transcript(first_content: str, path_needles: list, proj_name: str) -> bool:
    """判断 transcript 首行是否属于本小说项目的 workflow 子 Agent（排除普通主对话）。"""
    if not first_content:
        return False
    low = first_content.lower().replace("\\\\", "\\")
    has_full_path = any(n in low or n.replace("/", "\\") in low for n in path_needles)
    has_marker = any(m in low for m in _WORKFLOW_AGENT_MARKERS)
    if has_full_path and has_marker:
        return True
    # 某些极简 prompt 可能只包含项目目录名 + 明确工作流指令标记，排除 /novel-forge 入口对话
    if proj_name and len(proj_name) >= 3 and proj_name in low and has_marker:
        if "/novel-forge" not in low[:120] and "<context_summary>" not in low[:200]:
            return True
    return False


_TR_SCAN_CACHE = {}  # (path, needles, proj_name) -> {"mtime","size","offset","ours","usage"}：transcript 增量解析缓存
_DIR_LISTING_CACHE = {}  # brain 目录路径 -> {"dir_mtime","dirs"}：目录级 mtime 无变化直接短路复用上次列表


def _read_transcript_usage(tr_path: Path, path_needles: list, proj_name: str):
    """读取单个 transcript.jsonl 的真实 Token 账单（增量缓存版）；非本项目子 Agent 返回 None。"""
    try:
        st_stat = tr_path.stat()
    except OSError:
        return None
    return _read_transcript_usage_cached(tr_path, st_stat, path_needles, proj_name)


def _accumulate_transcript_usage(acc: dict, lines: list):
    """把一批 transcript 记录行的 Token 账单累加进 acc（与原全量解析同口径）。"""
    for raw in lines:
        if b'"input_tokens"' not in raw and b'"output_tokens"' not in raw:
            continue
        try:
            o = json.loads(raw.decode("utf-8", errors="replace"))
        except Exception:
            continue
        if "input_tokens" not in o and "output_tokens" not in o:
            continue
        i_t = int(o.get("input_tokens") or 0)
        c_t = int(o.get("cache_read_tokens") or 0)
        o_t = int(o.get("output_tokens") or 0)
        t_name = normalize_tier(o.get("model") or "inherit")
        if t_name == "zero_token":
            t_name = "inherit"
        acc["input"] += i_t
        acc["cache_read"] += c_t
        acc["output"] += o_t
        acc["calls"] += 1
        acc["tokens"] = acc["input"] + acc["output"]
        tu = acc["tiers"].setdefault(t_name, {"calls": 0, "input": 0, "cache_read": 0, "output": 0, "tokens": 0})
        tu["calls"] += 1
        tu["input"] += i_t
        tu["cache_read"] += c_t
        tu["output"] += o_t
        tu["tokens"] += i_t + o_t


def _copy_usage_snapshot(acc: dict, mtime: float):
    """返回缓存账单的浅拷贝（tiers 逐层拷贝），避免调用方意外改写缓存。"""
    return {**acc, "mtime": mtime, "tiers": {k: dict(v) for k, v in acc["tiers"].items()}}


def _read_transcript_usage_cached(tr_path: Path, st_stat, path_needles: list, proj_name: str):
    """增量解析 transcript.jsonl：记录 (mtime, size, 已读 offset)，未变直接复用缓存，新增字节只追加解析。"""
    key = (str(tr_path), tuple(path_needles), proj_name)
    size = int(st_stat.st_size)
    mtime = float(st_stat.st_mtime)
    cached = _TR_SCAN_CACHE.get(key)
    if cached is not None and cached["mtime"] == mtime and cached["size"] == size:
        # (mtime, size) 均未变化：跳过全文重读，直接复用上次解析结果
        u = cached.get("usage")
        if u is None or not u.get("calls"):
            return None
        return _copy_usage_snapshot(u, mtime)
    if cached is not None and cached.get("ours") is False:
        # 首行已判定非本项目 transcript（首行内容固定）：文件增长也无需重读
        cached.update({"mtime": mtime, "size": size, "offset": size})
        return None

    acc = None
    offset = 0
    ours = False
    if cached is not None and cached.get("ours") and size >= cached.get("offset", 0) > 0:
        # 只追加解析新增字节（文件被截断/轮转导致 size < offset 时回退全量重建）
        acc = cached.get("usage")
        offset = int(cached.get("offset", 0))
        ours = True
    try:
        with tr_path.open("rb") as f:
            if acc is None:
                first_line = f.readline()
                if not first_line:
                    _TR_SCAN_CACHE[key] = {"mtime": mtime, "size": size, "offset": size, "ours": False, "usage": None}
                    return None
                try:
                    o0 = json.loads(first_line.decode("utf-8", errors="replace"))
                except Exception:
                    o0 = {}
                if not _is_project_workflow_transcript(str(o0.get("content", "")), path_needles, proj_name):
                    _TR_SCAN_CACHE[key] = {"mtime": mtime, "size": size, "offset": size, "ours": False, "usage": None}
                    return None
                acc = {
                    "cid": tr_path.parent.parent.parent.name,
                    "mtime": mtime,
                    "created_at": o0.get("created_at") or "",
                    "calls": 0, "input": 0, "cache_read": 0, "output": 0, "tokens": 0,
                    "tiers": {},
                }
                ours = True
            else:
                f.seek(offset)
            pos0 = f.tell()
            data = f.read()
    except OSError:
        if acc is not None:
            return _copy_usage_snapshot(acc, mtime)
        return None
    if not data.endswith(b"\n"):
        nl = data.rfind(b"\n")
        data = data[:nl + 1] if nl >= 0 else b""  # 尾行不完整：本次不消费，留待下次追加解析
    if data:
        _accumulate_transcript_usage(acc, data.split(b"\n")[:-1])
    _TR_SCAN_CACHE[key] = {"mtime": mtime, "size": size, "offset": pos0 + len(data), "ours": ours, "usage": acc if ours else None}
    if not ours or acc["calls"] == 0:
        return None
    return _copy_usage_snapshot(acc, mtime)


def scan_project_transcripts(cfg: BookConfig, min_mtime: float = 0.0, brain_dir: Path = None) -> list:
    """扫描 Antigravity brain 目录中属于本项目的子 Agent 真实 Token 消耗（目录 mtime 短路 + 单文件增量解析）。"""
    bdir = brain_dir or _find_antigravity_brain_dir()
    if not bdir or not bdir.is_dir():
        return []
    path_needles, proj_name = _project_path_needles(cfg)
    if not path_needles and not proj_name:
        return []
    out = []
    try:
        dkey = str(bdir)
        dir_mtime = bdir.stat().st_mtime
        snap = _DIR_LISTING_CACHE.get(dkey)
        if snap is not None and snap.get("dir_mtime") == dir_mtime:
            entries = snap["dirs"]  # 目录 mtime 无变化：复用上次会话目录列表，省去 iterdir + 逐项 is_dir
        else:
            entries = [d for d in bdir.iterdir() if d.is_dir()]
            _DIR_LISTING_CACHE[dkey] = {"dir_mtime": dir_mtime, "dirs": entries}
    except OSError:
        return []
    for d in entries:
        tr = d / ".system_generated" / "logs" / "transcript.jsonl"
        try:
            st_stat = tr.stat()
        except OSError:
            continue
        if min_mtime > 0.0 and st_stat.st_mtime < min_mtime:
            continue
        u = _read_transcript_usage_cached(tr, st_stat, path_needles, proj_name)
        if u is not None:
            out.append(u)
    return out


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
            "run_cache_read": 0,
            "run_output": 0,
            "run_gross_total": 0,
            "cumulative_total": 0,
            "cumulative_input": 0,
            "cumulative_cache_read": 0,
            "cumulative_output": 0,
            "cumulative_gross_total": 0,
            "prompt_cache_hit_pct": 0.0,
            "avg_per_chapter": 0,
            "tracked_chapters_total": 0,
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
            "reconciled_transcripts": 0,
            "tiers": _empty_tiers(),
            "chapter_history": [],
        },
        "events": [],
        "server_url": "",
    }


def atomic_replace_text(path: Path, text: str, retries: int = 8):
    """Windows/POSIX 并发安全的原子写盘（MCP 实时轮询并发读句柄时自动短暂退避重试，绝不击穿主工作流）。

    替换彻底失败时绝不退化为原地 "w" 截断覆写（非原子窗口会让并发读者看到空/半截 JSON）：
    保留 .tmp 中的完整副本供 _read_existing_state 恢复，stderr 告警后返回 False。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.{time.monotonic_ns() % 1000000}.tmp")
    try:
        with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    except OSError:
        # tmp 本身写失败：清理残缺临时文件后原样抛出，主文件不受任何影响
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    for attempt in range(max(1, retries)):
        try:
            os.replace(tmp, path)
            return True
        except PermissionError:
            if attempt + 1 < retries:
                time.sleep(0.015 * (attempt + 1))
        except OSError:
            break
    # 最终失败：绝不删 tmp（内含唯一完整副本），绝不原地截断覆写旧文件
    try:
        print(f"[workshop_telemetry] 原子替换失败（目标长期被占用），完整副本已保留于：{tmp}", file=sys.stderr)
    except Exception:
        pass
    return False


def _atomic_write_json(path: Path, data: dict):
    text = json.dumps(data, ensure_ascii=False, indent=2)
    atomic_replace_text(path, text)


try:
    import msvcrt  # Windows 文件范围锁
except ImportError:
    msvcrt = None
try:
    import fcntl  # POSIX 文件锁
except ImportError:
    fcntl = None


class _StateWriteLock:
    """workshop-state.json 跨进程写锁：保护「重读-合并-写」窗口（msvcrt.locking / fcntl.flock，超时降级为无锁继续，绝不阻断工作流）。"""

    def __init__(self, state_file: Path, timeout: float = 5.0):
        self.lock_path = state_file.with_name(state_file.name + ".lock")
        self.timeout = max(0.0, float(timeout))
        self._fh = None

    def __enter__(self):
        try:
            self.lock_path.parent.mkdir(parents=True, exist_ok=True)
            self._fh = io.open(self.lock_path, "a+b")
            self._fh.seek(0)
            deadline = time.time() + self.timeout
            while True:
                try:
                    if msvcrt is not None:
                        msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
                    elif fcntl is not None:
                        fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break  # 成功拿到锁
                except OSError:
                    if time.time() >= deadline:
                        break  # 超时降级：放弃锁继续（写盘本身仍是原子的，最坏退化为后写覆盖语义）
                    time.sleep(0.02)
        except Exception:
            self._fh = None  # 锁文件不可用：降级为无锁
        return self

    def __exit__(self, *exc):
        try:
            if self._fh is not None:
                try:
                    self._fh.seek(0)
                    if msvcrt is not None:
                        msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
                    elif fcntl is not None:
                        fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
                self._fh.close()
        except Exception:
            pass
        self._fh = None
        return False


# 累加型 token 计数键：flush 键级合并时按「磁盘值 + 本会话增量」加法合并，保证并发会话双方增量都不丢
_ADDITIVE_TOKEN_KEYS = {
    "cumulative_input", "cumulative_cache_read", "cumulative_output", "cumulative_total",
    "cache_hits", "cache_misses", "zero_token_ops", "explicit_baseline_total",
    "tracked_chapters_total",
}


def _replace_chapter_obj(st: dict, volume: int, chapter: int, cobj: dict) -> None:
    """把合并后的单章对象写回 state 卷章结构（找不到对应卷/章时静默跳过）。"""
    for vobj in st.get("volumes") or []:
        if int(vobj.get("volume", 0)) == int(volume):
            for i, c in enumerate(vobj.get("chapters") or []):
                if int(c.get("ch", 0)) == int(chapter):
                    vobj["chapters"][i] = cobj
                    return


def _recompute_volume_aggregates(st: dict) -> None:
    """按合并后的章状态重算卷/书聚合（统计口径与 update_chapter 一致）。"""
    b_plan = b_comp = b_chars = 0
    for vobj in st.get("volumes") or []:
        chs = vobj.get("chapters") or []
        v_comp = sum(1 for x in chs if x.get("status") in ("done", "warning"))
        v_chars = sum(int(x.get("chars", 0)) for x in chs if x.get("status") in ("done", "warning"))
        vobj["completed"] = v_comp
        vobj["chars"] = v_chars
        planned = int(vobj.get("planned", 0)) or max(1, len(chs))
        vobj["progress_pct"] = round((v_comp / planned * 100.0) if planned else 0.0, 1)
        b_plan += planned
        b_comp += v_comp
        b_chars += v_chars
    book = st.get("book")
    if isinstance(book, dict):
        book["planned_chapters"] = b_plan
        book["completed_chapters"] = b_comp
        book["total_chars"] = b_chars
        book["overall_progress_pct"] = round((b_comp / b_plan * 100.0) if b_plan else 0.0, 1)


def _merge_tiers_additive(mem_tiers: dict, disk_tiers: dict, base_tiers: dict) -> dict:
    """tiers 加法合并：每层每数值字段 = 磁盘值 + (内存 − 构造基线)；内存倒退的字段以磁盘为准。"""
    out = copy.deepcopy(disk_tiers) if isinstance(disk_tiers, dict) else {}
    for tk, tv in (mem_tiers or {}).items():
        td = out.setdefault(tk, {"label": (tv or {}).get("label", tk), "ops": 0, "calls": 0, "input": 0, "cache_read": 0, "output": 0, "tokens": 0})
        bv = (base_tiers or {}).get(tk) or {}
        for f in ("ops", "calls", "input", "cache_read", "output", "tokens"):
            delta = int(tv.get(f, 0) or 0) - int(bv.get(f, 0) or 0)
            if delta > 0:
                td[f] = int(td.get(f, 0) or 0) + delta
        td.setdefault("label", (tv or {}).get("label", tk))
    return out


def _merge_chapter_history(mem_hist: list, disk_hist: list) -> list:
    """chapter_history 按 key（v-c）合并：同 key 内存为准，双方各自追踪的章目都保留（最多保留最新 60 条）。"""
    merged = [copy.deepcopy(h) for h in (disk_hist or [])]
    idx = {h.get("key"): i for i, h in enumerate(merged)}
    for h in (mem_hist or []):
        i = idx.get(h.get("key"))
        if i is None:
            merged.append(copy.deepcopy(h))
            idx[h.get("key")] = len(merged) - 1
        else:
            merged[i] = copy.deepcopy(h)
    return merged[-MAX_CHAPTER_HISTORY:]


def _count_prose_chars(fp: Path):
    try:
        return _count_prose_chars_text(fp.read_text(encoding="utf-8"))
    except Exception:
        return 0


def _count_prose_chars_text(text: str):
    """从已读取的正文文本统计净字数（与 _count_prose_chars 同口径，供单次读文复用派生，避免每章重复读盘）。"""
    lines = text.splitlines()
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
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("schema_version") == SCHEMA_VERSION:
                return data
        except Exception:
            pass
    # 主文件缺失或半截损坏时：尝试从原子写残留的同名 .tmp 完整副本恢复（schema 合法才采用），避免整个 token 账本静默清零
    try:
        cands = sorted(path.parent.glob(path.name + ".*.tmp"), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        cands = []
    for cand in cands[:3]:
        try:
            data = json.loads(cand.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("schema_version") == SCHEMA_VERSION:
                try:
                    print(f"[workshop_telemetry] 主状态文件缺失/损坏，已从临时副本恢复：{cand.name}", file=sys.stderr)
                except Exception:
                    pass
                return data
        except Exception:
            continue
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
    prose_signals = {}  # {(v, ch): 计量信号}——每章正文只读一次，chars 与节奏信号从同一份文本派生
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
            # 每章正文只读一次：净字数与 6 维节奏信号从同一份文本派生（避免逐章 2~3 次全量重读）
            sig = None
            if file_exists:
                try:
                    raw_prose = pf.read_text(encoding="utf-8")
                except Exception:
                    raw_prose = ""
                chars = _count_prose_chars_text(raw_prose)
                try:
                    sig = nt.measure_chapter_signals(raw_prose, is_text=True)
                    prose_signals[(v, ch)] = sig
                except Exception:
                    sig = None
            else:
                # 复用已有字数缓存（若未变）
                chars = int(prev.get("chars", 0))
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
            # pack 长度直接取 stat().st_size（原 stat//3 为死代码、read_text 全文只为取长度，均删除）
            if pk.exists():
                try:
                    pack_chars = pk.stat().st_size
                except OSError:
                    pack_chars = int(prev.get("pack_chars", 0))
                pack_sizes.append(pack_chars)
            else:
                pack_chars = int(prev.get("pack_chars", 0))
            if rpk.exists():
                try:
                    rpack_chars = rpk.stat().st_size
                except OSError:
                    rpack_chars = int(prev.get("review_pack_chars", 0))
                rpack_sizes.append(rpack_chars)
            else:
                rpack_chars = int(prev.get("review_pack_chars", 0))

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
    st["v2"] = _collect_v2_telemetry(cfg, st, prose_signals)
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


def _summarize_dag_event(ev: dict) -> str:
    et = str(ev.get("type") or "EVENT").upper()
    actor = str(ev.get("actor") or "").strip()
    target = str(ev.get("target") or "").strip()
    p = ev.get("payload") or {}
    if p.get("summary"):
        return str(p["summary"])[:42]
    if et == "RESOURCE_DELTA":
        return f"{actor} {p.get('resource', '')} {float(p.get('delta', 0)):+g}"
    if et == "ENTITY_UPSERT":
        loc = p.get("location") or ""
        return f"建档 {actor or target}" + (f" @ {loc}" if loc else "")
    if et == "ENTITY_MOVE":
        return f"{actor} 移至 {p.get('to') or p.get('location') or target}"
    if et == "ENTITY_DIE":
        return f"{target or actor} 阵亡/退场"
    if et == "BELIEF_SET":
        return f"{actor} 对 {p.get('fact_id') or target}: {p.get('state', '')}"
    if et == "FORESHADOW_PLANT":
        return f"埋设伏笔 {p.get('id') or target}"
    if et == "FORESHADOW_PAYOFF":
        return f"回收伏笔 {p.get('id') or target}"
    if et == "FACTION_UPSERT":
        return f"势力 {p.get('name') or actor}"
    if et == "OFFSCREEN_TICK":
        return f"幕后推进 {p.get('faction_name') or actor} P{p.get('new_phase', '')}"
    return f"{et} {actor or target}".strip()[:42]


def _build_epistemic_matrix(conn, snap: dict, protagonist: str = "") -> dict:
    """从 SQLite MVCC 切面编译三层认知迷雾矩阵（事实 × 角色 + 读者视角）。"""
    facts_map = snap.get("facts") or {}
    entities_map = snap.get("entities") or {}
    belief_rows = conn.execute(
        "SELECT actor, fact_id, state, believed_value, updated_tick FROM beliefs ORDER BY updated_tick, actor"
    ).fetchall()
    reader_map = {
        r[0]: str(r[1] or "UNKNOWN").upper()
        for r in conn.execute("SELECT fact_id, state FROM reader_knowledge").fetchall()
    }
    belief_grid = {}
    belief_actors = []
    for b_actor, fid, b_state, b_val, _ut in belief_rows:
        belief_grid[(str(b_actor), str(fid))] = {
            "state": str(b_state or "UNKNOWN").upper(),
            "believed_value": str(b_val or ""),
        }
        if str(b_actor) not in belief_actors:
            belief_actors.append(str(b_actor))

    # 角色排序：主角优先 → 已建档角色 → 认知表中出现的其余角色（最多 7 列）
    actors = []
    if protagonist and (protagonist in entities_map or protagonist in belief_actors):
        actors.append(protagonist)
    for eid, ed in entities_map.items():
        if eid not in actors:
            actors.append(eid)
    for ba in belief_actors:
        if ba not in actors:
            actors.append(ba)
    actors = actors[:7]

    facts_out = []
    asymmetry_cells = 0
    irony_facts = 0
    for fid, fobj in list(facts_map.items())[-10:]:
        r_state = reader_map.get(fid, "UNKNOWN")
        cells = {}
        fog_cnt = 0
        false_cnt = 0
        for ac in actors:
            cell = belief_grid.get((ac, fid), {"state": "UNKNOWN", "believed_value": ""})
            cells[ac] = cell
            if cell["state"] == "UNKNOWN":
                fog_cnt += 1
                asymmetry_cells += 1
            elif cell["state"] == "BELIEVES_FALSE":
                false_cnt += 1
                asymmetry_cells += 1
            elif cell["state"] == "SUSPECTED":
                asymmetry_cells += 1
        has_irony = (r_state == "BELIEVES_TRUE") and (fog_cnt > 0 or false_cnt > 0)
        if has_irony:
            irony_facts += 1
        facts_out.append({
            "id": fid,
            "summary": str(fobj.get("summary") or fid),
            "truth_value": str(fobj.get("truth_value") or ""),
            "category": str(fobj.get("category") or "general"),
            "tick": int(fobj.get("established_tick", 0)),
            "reader_state": r_state,
            "cells": cells,
            "fog_count": fog_cnt,
            "false_count": false_cnt,
            "dramatic_irony": has_irony,
        })
    return {
        "actors": actors,
        "facts": facts_out,
        "total_facts": len(facts_map),
        "asymmetry_cells": asymmetry_cells,
        "irony_facts": irony_facts,
    }


def _build_foreshadow_radar(snap: dict, cur_tick: int) -> dict:
    """编译完整伏笔衰减雷达（含活跃健康、回收窗开、需微回响、临界逾期与已回收项）。"""
    items = []
    open_cnt = paid_cnt = crit_cnt = echo_cnt = 0
    for f in (snap.get("foreshadowing") or []):
        status = str(f.get("status") or "OPEN").upper()
        ttl = max(1, int(f.get("ttl", 35)))
        planted = int(f.get("planted_tick", 0))
        last_echo = int(f.get("last_echo_tick", planted))
        tmin = int(f.get("target_min_tick", planted + 10))
        tmax = int(f.get("target_max_tick", planted + 80))
        age = max(0, cur_tick - last_echo)
        if status == "PAID_OFF":
            paid_cnt += 1
            state = "PAID_OFF"
            heat = 1.0
        else:
            open_cnt += 1
            half_life = max(4.0, ttl * 0.65)
            heat = round(math.exp(-math.log(2.0) * age / half_life), 3)
            if cur_tick > tmax or age >= ttl:
                state = "CRITICAL_OVERDUE"
                crit_cnt += 1
            elif heat < 0.35 or age >= int(ttl * 0.65):
                state = "NEEDS_SUBTLE_ECHO"
                echo_cnt += 1
            elif cur_tick >= tmin:
                state = "WINDOW_OPEN"
            else:
                state = "HEALTHY"
        items.append({
            "id": str(f.get("id") or ""),
            "summary": str(f.get("summary") or f.get("id") or ""),
            "status": status,
            "state": state,
            "heat": heat,
            "ttl": ttl,
            "age_since_echo": age,
            "remaining_ttl": max(0, ttl - age) if status != "PAID_OFF" else 0,
            "planted_tick": planted,
            "last_echo_tick": last_echo,
            "target_min_tick": tmin,
            "target_max_tick": tmax,
            "payoff_tick": f.get("payoff_tick"),
        })
    rank = {"CRITICAL_OVERDUE": 0, "NEEDS_SUBTLE_ECHO": 1, "WINDOW_OPEN": 2, "HEALTHY": 3, "PAID_OFF": 4}
    items.sort(key=lambda x: (rank.get(x["state"], 9), x["heat"], x["id"]))
    return {
        "cur_tick": cur_tick,
        "open_count": open_cnt,
        "paid_off_count": paid_cnt,
        "critical_count": crit_cnt,
        "echo_needed_count": echo_cnt,
        "items": items[:16],
    }


def _build_event_dag(evs: list) -> dict:
    """0-Token 构建事件因果有向无环图（含显式 depends_on + 读写数据流边及每节点改纲波及半径）。"""
    if not evs:
        return {"total_events": 0, "total_chapters": 0, "nodes": [], "edges": []}
    ev_list = list(evs)
    ev_ids = [str(e.get("event_id") or "") for e in ev_list if e.get("event_id")]
    ev_map = {str(e["event_id"]): e for e in ev_list if e.get("event_id")}

    adj = {eid: set() for eid in ev_ids}
    rev = {eid: set() for eid in ev_ids}
    edge_kind = {}
    last_writers = {}
    for ev in ev_list:
        eid = str(ev.get("event_id") or "")
        if not eid:
            continue
        for dep in (ev.get("depends_on") or []):
            dep = str(dep)
            if dep in adj and dep != eid:
                adj[dep].add(eid)
                rev[eid].add(dep)
                edge_kind[(dep, eid)] = "explicit"
        reads, writes = nc._event_resource_keys(ev)
        for k in reads | writes:
            for prev_w in last_writers.get(k, [])[-1:]:
                if prev_w != eid:
                    adj[prev_w].add(eid)
                    rev[eid].add(prev_w)
                    edge_kind.setdefault((prev_w, eid), "dataflow")
        for k in writes:
            last_writers.setdefault(k, []).append(eid)

    all_chapters = sorted({
        (int(e.get("volume", 1)), int(e.get("chapter", 0)))
        for e in ev_list
        if int(e.get("chapter", 0)) > 0
    })

    def _bfs(graph, start):
        seen = set()
        q = deque([start])
        while q:
            u = q.popleft()
            for v in graph.get(u, ()):
                if v not in seen:
                    seen.add(v)
                    q.append(v)
        return sorted(seen)

    # 最多展示最近 24 条关键事件节点，保证 SVG 清爽可读
    shown_ids = ev_ids[-24:]
    shown_set = set(shown_ids)
    nodes = []
    for eid in shown_ids:
        ev = ev_map[eid]
        down = _bfs(adj, eid)
        up = _bfs(rev, eid)
        aff_set = {
            (int(ev_map[x].get("volume", 1)), int(ev_map[x].get("chapter", 0)))
            for x in ([eid] + down)
            if x in ev_map and int(ev_map[x].get("chapter", 0)) > 0
        }
        aff_list = [{"volume": v, "chapter": c} for v, c in sorted(aff_set)]
        safe_list = [{"volume": v, "chapter": c} for v, c in all_chapters if (v, c) not in aff_set]
        ratio = round(len(aff_set) / max(1, len(all_chapters)), 3) if all_chapters else 0.0
        nodes.append({
            "id": eid,
            "tick": int(ev.get("tick", 0)),
            "volume": int(ev.get("volume", 1)),
            "chapter": int(ev.get("chapter", 0)),
            "type": str(ev.get("type") or "EVENT").upper(),
            "actor": str(ev.get("actor") or ""),
            "target": str(ev.get("target") or ""),
            "source": str(ev.get("source") or "planned"),
            "summary": _summarize_dag_event(ev),
            "depends_on": [str(x) for x in (ev.get("depends_on") or [])],
            "upstream_ids": [x for x in up if x in shown_set],
            "downstream_ids": [x for x in down if x in shown_set],
            "affected_chapters": aff_list,
            "safe_chapters": safe_list,
            "blast_radius_ratio": ratio,
        })

    edges = [
        {"from": u, "to": v, "kind": k}
        for (u, v), k in sorted(edge_kind.items())
        if u in shown_set and v in shown_set
    ]
    return {
        "total_events": len(ev_ids),
        "total_chapters": len(all_chapters),
        "nodes": nodes,
        "edges": edges,
    }


_WORLD_TELEMETRY_CACHE = {"key": None, "world": None, "radar": None, "foreshadow": None, "dag": None}


def _world_ledger_signature(cfg) -> tuple:
    """ledger/events/*.jsonl 与 world_rules 的 (mtime, size) 签名（世界事件物化缓存键）。"""
    sig = []
    for fp in sorted(wk.events_dir(cfg).glob("*.jsonl")) + [wk.world_rules_path(cfg)]:
        try:
            fst = fp.stat()
            sig.append((fp.name, round(fst.st_mtime, 3), fst.st_size))
        except OSError:
            continue
    return tuple(sig)


def _collect_v2_telemetry(cfg: BookConfig, st: dict, prose_signals: dict = None) -> dict:
    """0-Token 收集 v2 四块实时雷达快照（张力心电图、伏笔衰减雷达、认知迷雾矩阵、Event DAG 因果图）。

    prose_signals：scan_project_state 单次读文派生的 {(volume, chapter): 信号}，传入则张力心电图不再逐章重读正文。
    """
    has_ledger = wk.has_world_ledger(cfg)
    world_info = {
        "enabled": has_ledger,
        "events": 0, "entities": 0, "items": 0, "facts": 0,
        "foreshadow_open": 0, "factions": 0, "violations": 0, "violations_sample": [],
    }
    radar_alerts = []
    foreshadow_radar = {"cur_tick": 0, "open_count": 0, "paid_off_count": 0, "critical_count": 0, "echo_needed_count": 0, "items": []}
    epistemic_matrix = {"actors": [], "facts": [], "total_facts": 0, "asymmetry_cells": 0, "irony_facts": 0}
    event_dag = {"total_events": 0, "total_chapters": 0, "nodes": [], "edges": []}
    latest_vol = int((st.get("active_run") or {}).get("volume") or 1)
    latest_ch = max(1, int((st.get("active_run") or {}).get("chapter") or 1))
    protagonist = str((cfg.book or {}).get("protagonist") or "")

    if has_ledger:
        try:
            wkey = (_world_ledger_signature(cfg), latest_vol, latest_ch)
            if _WORLD_TELEMETRY_CACHE["key"] == wkey:
                # 世界事件流 (mtime,size) 签名未变且活跃卷/章未推进：直接复用上次物化结果，省去全量重物化
                world_info = _WORLD_TELEMETRY_CACHE["world"]
                foreshadow_radar = _WORLD_TELEMETRY_CACHE["foreshadow"]
                radar_alerts = _WORLD_TELEMETRY_CACHE["radar"]
                event_dag = _WORLD_TELEMETRY_CACHE["dag"]
            else:
                evs = wk.load_events(cfg)
                conn, viols, _ = wk.materialize(cfg)
                snap = wk.snapshot_dict(conn)
                cur_tick = max([int(e.get("tick", 0)) for e in evs] + [wk.chapter_to_tick(cfg, latest_vol, latest_ch)])
                epistemic_matrix = _build_epistemic_matrix(conn, snap, protagonist=protagonist)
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
                foreshadow_radar = _build_foreshadow_radar(snap, cur_tick)
                radar_alerts = nt.scan_foreshadowing_radar(cfg, cur_tick).get("alerts") or []
                event_dag = _build_event_dag(evs)
                _WORLD_TELEMETRY_CACHE.update({"key": wkey, "world": world_info, "foreshadow": foreshadow_radar, "radar": radar_alerts, "dag": event_dag})
        except Exception:
            pass

    # 跨卷采集近 18 章成品正文生成连续张力心电图，并对当前活跃卷运行分形 PID 诊断
    tension_curve = []
    pid_info = {"status": "NO_DATA", "actual_tension": 0, "target_tension": 50, "directives": [], "pid_error": {}, "streaks": {}}
    next_lane = {"lane": "B", "reasons": ["常规推进"]}
    try:
        all_sigs = []
        v_sigs_map = {}
        vol_cnt = max(latest_vol, cfg.volume_count())
        if prose_signals is not None:
            # 复用单次读文派生的章节信号（键集合等价于各卷 scan_prose_dir 的已落稿章），避免二次全量读盘
            by_vol = {}
            for (sv, sc) in sorted(prose_signals.keys()):
                if 1 <= sv <= vol_cnt:
                    by_vol.setdefault(sv, []).append(sc)
            for v in range(1, vol_cnt + 1):
                v_chs = by_vol.get(v) or []
                if not v_chs:
                    continue
                v_tot = cfg.volume_total_chapters(v)
                v_sigs = []
                for c in v_chs:
                    s = dict(prose_signals[(v, c)], volume=v, chapter=c)
                    s["target"] = nt._target_fractal_tension(c, v_tot)
                    v_sigs.append(s)
                    all_sigs.append(s)
                v_sigs_map[v] = v_sigs
        else:
            for v in range(1, vol_cnt + 1):
                scanned = ctx_prose_review.scan_prose_dir(cfg.prose_dir(v))
                if not scanned:
                    continue
                v_tot = cfg.volume_total_chapters(v)
                v_sigs = []
                for c in sorted(scanned.keys()):
                    s = dict(nt.measure_chapter_signals(scanned[c]), volume=v, chapter=c)
                    s["target"] = nt._target_fractal_tension(c, v_tot)
                    v_sigs.append(s)
                    all_sigs.append(s)
                v_sigs_map[v] = v_sigs

        recent_sigs = all_sigs[-18:]
        tension_curve = [
            {
                "vol": s["volume"],
                "ch": s["chapter"],
                "label": f"V{s['volume']}·{s['chapter']:02d}",
                "tension": s["vector"]["tension"],
                "target": s["target"],
                "breathing": s["vector"]["breathing_room"],
                "hook": s["vector"]["hook_intensity"],
                "action": s["vector"]["action_density"],
                "dialogue": s["vector"]["dialogue_intensity"],
                "info": s["vector"]["info_density"],
            }
            for s in recent_sigs
        ]
        pid_vol = latest_vol if latest_vol in v_sigs_map else (max(v_sigs_map.keys()) if v_sigs_map else latest_vol)
        if pid_vol in v_sigs_map and v_sigs_map[pid_vol]:
            cur_v_sigs = v_sigs_map[pid_vol]
            pid_info = nt.compute_pacing_pid(cur_v_sigs, total_chapters=cfg.volume_total_chapters(pid_vol))
            next_lane = nt.route_chapter_lane(cfg, pid_vol, cur_v_sigs[-1]["chapter"] + 1, pid_info.get("directives"), radar_alerts)
    except Exception:
        pass

    return {
        "active_node": _map_active_v2_node(st),
        "world": world_info,
        "pacing": {
            "status": pid_info.get("status", "NO_DATA"),
            "actual_tension": pid_info.get("actual_tension", 0),
            "target_tension": pid_info.get("target_tension", 50),
            "pid_error": pid_info.get("pid_error") or {},
            "streaks": pid_info.get("streaks") or {},
            "directives": pid_info.get("directives") or [],
            "tension_curve": tension_curve,
        },
        "radar": radar_alerts[:6],
        "foreshadow_radar": foreshadow_radar,
        "epistemic_matrix": epistemic_matrix,
        "event_dag": event_dag,
        "next_lane": next_lane,
    }


def _recompute_token_derived(st: dict):
    tok = st.setdefault("tokens", _default_state()["tokens"])
    tiers = tok.setdefault("tiers", _empty_tiers())
    for k, dv in _empty_tiers().items():
        if k not in tiers:
            tiers[k] = copy.deepcopy(dv)
        else:
            tiers[k].setdefault("cache_read", 0)

    tok.setdefault("run_cache_read", 0)
    tok.setdefault("cumulative_cache_read", 0)
    tok["run_gross_total"] = int(tok.get("run_input", 0)) + int(tok.get("run_cache_read", 0)) + int(tok.get("run_output", 0))
    tok["cumulative_gross_total"] = int(tok.get("cumulative_input", 0)) + int(tok.get("cumulative_cache_read", 0)) + int(tok.get("cumulative_output", 0))
    cum_in = int(tok.get("cumulative_input", 0))
    cum_cache = int(tok.get("cumulative_cache_read", 0))
    tok["prompt_cache_hit_pct"] = round((cum_cache / (cum_in + cum_cache) * 100.0) if (cum_in + cum_cache) > 0 else 0.0, 1)

    hits = int(tok.get("cache_hits", 0))
    misses = int(tok.get("cache_misses", 0))
    tok["cache_hit_pct"] = round((hits / (hits + misses) * 100.0) if (hits + misses) else 0.0, 1)

    hist = tok.get("chapter_history") or []
    completed = int(st.get("book", {}).get("completed_chapters", 0))
    tracked_chs = max(int(tok.get("tracked_chapters_total", 0)), len(hist))
    tok["tracked_chapters_total"] = tracked_chs
    cum = int(tok.get("cumulative_total", 0))
    denom_chs = max(tracked_chs, completed)
    if hist and tracked_chs <= len(hist):
        tok["avg_per_chapter"] = int(round(sum(int(h.get("tokens", 0)) for h in hist) / len(hist)))
    elif denom_chs > 0 and cum > 0:
        tok["avg_per_chapter"] = int(round(cum / denom_chs))
    else:
        tok["avg_per_chapter"] = 0

    base_per_ch = int(tok.get("traditional_baseline_per_chapter", TRADITIONAL_BASELINE_TOKENS_PER_CHAPTER))
    # 对比基准：优先显式基准，其次按已追踪章数（突破 60 章历史上限），若全书审计无 chapter_history 则按已完成章数折算
    wf_name = str((st.get("active_run") or {}).get("workflow") or "")
    fallback_chs = max(tracked_chs, completed if (wf_name in ("manuscript_audit", "consistency_audit", "book_pipeline") and completed > 0) else 0, 1 if cum > 0 else 0)
    explicit_base = int(tok.get("explicit_baseline_total", 0))
    baseline_total = max(explicit_base, fallback_chs * base_per_ch)
    tok["traditional_baseline_total"] = baseline_total
    if baseline_total > 0 and cum > 0:
        saved = max(0, baseline_total - cum)
        tok["saved_tokens"] = saved
        tok["savings_pct"] = round(min(99.5, saved / baseline_total * 100.0), 1)
    else:
        tok["saved_tokens"] = 0
        tok["savings_pct"] = 0.0


def reconcile_project_transcripts(cfg: BookConfig, st: dict, brain_dir: Path = None) -> dict:
    """用 Antigravity 真实 transcript.jsonl 校准项目累计与当次 Token 账单（0-Token 离线/实时通用）。"""
    items = scan_project_transcripts(cfg, min_mtime=0.0, brain_dir=brain_dir)
    if not items:
        return {"ok": False, "matched": 0, "reason": "no_matching_transcripts"}

    tok = st.setdefault("tokens", _default_state(cfg.root.as_posix())["tokens"])
    zero_ops = int(tok.get("zero_token_ops", 0))
    tiers = _empty_tiers()
    tiers["zero_token"]["ops"] = zero_ops

    # 判定当前 run 起始时间戳（用于拆分 run_* 与 cumulative_*）
    run_start_epoch = 0.0
    started_iso = (st.get("active_run") or {}).get("started_at") or ""
    if started_iso:
        try:
            run_start_epoch = datetime.datetime.fromisoformat(started_iso).timestamp() - 5.0
        except Exception:
            run_start_epoch = 0.0

    cum_in = cum_cache = cum_out = 0
    run_in = run_cache = run_out = 0
    run_matched = 0
    for it in items:
        cum_in += it["input"]
        cum_cache += it["cache_read"]
        cum_out += it["output"]
        if run_start_epoch > 0.0 and it["mtime"] >= run_start_epoch:
            run_in += it["input"]
            run_cache += it["cache_read"]
            run_out += it["output"]
            run_matched += 1
        for tk, tv in (it.get("tiers") or {}).items():
            td = tiers.setdefault(tk, {"label": tk, "ops": 0, "calls": 0, "input": 0, "cache_read": 0, "output": 0, "tokens": 0})
            td["calls"] += tv["calls"]
            td["input"] += tv["input"]
            td["cache_read"] += tv["cache_read"]
            td["output"] += tv["output"]
            td["tokens"] += tv["tokens"]

    tok["accounting_mode"] = "transcript_actual"
    tok["cumulative_input"] = cum_in
    tok["cumulative_cache_read"] = cum_cache
    tok["cumulative_output"] = cum_out
    tok["cumulative_total"] = cum_in + cum_out
    if run_matched > 0:
        tok["run_input"] = run_in
        tok["run_cache_read"] = run_cache
        tok["run_output"] = run_out
        tok["run_total"] = run_in + run_out
    else:
        tok["run_input"] = cum_in
        tok["run_cache_read"] = cum_cache
        tok["run_output"] = cum_out
        tok["run_total"] = cum_in + cum_out
    tok["tiers"] = tiers
    tok["reconciled_transcripts"] = len(items)
    tok["reconciled_at"] = now_iso()
    _recompute_token_derived(st)
    return {
        "ok": True,
        "matched": len(items),
        "run_matched": run_matched,
        "cumulative_input": cum_in,
        "cumulative_cache_read": cum_cache,
        "cumulative_output": cum_out,
        "cumulative_total": cum_in + cum_out,
        "prompt_cache_hit_pct": tok["prompt_cache_hit_pct"],
        "savings_pct": tok["savings_pct"],
    }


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
            "pid_error": {"proportional": -2.5, "integral_recent": 1.4},
            "streaks": {"high_tension": 1, "flat": 0, "info_dump": 0, "low_burstiness": 0},
            "directives": [],
            "tension_curve": [
                {
                    "vol": 1 if i <= 9 else 2,
                    "ch": i if i <= 9 else i - 9,
                    "label": f"V{1 if i <= 9 else 2}·{(i if i <= 9 else i - 9):02d}",
                    "tension": 42 + ((i * 19) % 46),
                    "target": 48 + ((i * 11) % 32),
                    "breathing": 58 - ((i * 13) % 30),
                    "hook": 55 + ((i * 11) % 35),
                    "action": 44 + ((i * 17) % 42),
                    "dialogue": 36 + ((i * 9) % 34),
                    "info": 32 + ((i * 7) % 30),
                }
                for i in range(1, 13)
            ],
        },
        "radar": [
            {"id": "C_04", "summary": "港口旧账本缺页暗线", "state": "NEEDS_SUBTLE_ECHO", "heat": 0.29, "age_since_echo": 24},
            {"id": "S_11", "summary": "副官密信封蜡纹样", "state": "WINDOW_OPEN", "heat": 0.62, "age_since_echo": 8},
        ],
        "foreshadow_radar": {
            "cur_tick": 21,
            "open_count": 4,
            "paid_off_count": 1,
            "critical_count": 1,
            "echo_needed_count": 1,
            "items": [
                {"id": "C_01", "summary": "旧灯塔地下闸门密钥", "status": "OPEN", "state": "CRITICAL_OVERDUE", "heat": 0.14, "ttl": 20, "age_since_echo": 20, "remaining_ttl": 0, "planted_tick": 1, "last_echo_tick": 1, "target_min_tick": 12, "target_max_tick": 19, "payoff_tick": None},
                {"id": "C_04", "summary": "港口旧账本缺页暗线", "status": "OPEN", "state": "NEEDS_SUBTLE_ECHO", "heat": 0.29, "ttl": 30, "age_since_echo": 18, "remaining_ttl": 12, "planted_tick": 3, "last_echo_tick": 3, "target_min_tick": 16, "target_max_tick": 35, "payoff_tick": None},
                {"id": "S_11", "summary": "副官密信封蜡纹样", "status": "OPEN", "state": "WINDOW_OPEN", "heat": 0.62, "ttl": 25, "age_since_echo": 8, "remaining_ttl": 17, "planted_tick": 13, "last_echo_tick": 13, "target_min_tick": 18, "target_max_tick": 32, "payoff_tick": None},
                {"id": "S_15", "summary": "三号仓校准钟慢拍", "status": "OPEN", "state": "HEALTHY", "heat": 0.86, "ttl": 24, "age_since_echo": 3, "remaining_ttl": 21, "planted_tick": 18, "last_echo_tick": 18, "target_min_tick": 24, "target_max_tick": 40, "payoff_tick": None},
                {"id": "S_02", "summary": "码头假提单暗印", "status": "PAID_OFF", "state": "PAID_OFF", "heat": 1.0, "ttl": 18, "age_since_echo": 0, "remaining_ttl": 0, "planted_tick": 2, "last_echo_tick": 14, "target_min_tick": 8, "target_max_tick": 18, "payoff_tick": 14},
            ],
        },
        "epistemic_matrix": {
            "actors": ["林砚", "苏岚", "陆监察", "周老匠"],
            "facts": [
                {
                    "id": "F_LEDGER_KEY", "summary": "旧账本缺页藏于东岸灯塔", "truth_value": "灯塔暗库二层", "category": "secret", "tick": 5, "reader_state": "BELIEVES_TRUE",
                    "cells": {
                        "林砚": {"state": "BELIEVES_TRUE", "believed_value": "灯塔暗库二层"},
                        "苏岚": {"state": "BELIEVES_TRUE", "believed_value": "灯塔暗库二层"},
                        "陆监察": {"state": "UNKNOWN", "believed_value": ""},
                        "周老匠": {"state": "BELIEVES_TRUE", "believed_value": "灯塔暗库二层"},
                    },
                    "fog_count": 1, "false_count": 0, "dramatic_irony": True,
                },
                {
                    "id": "F_DECOY_STUB", "summary": "城南三号仓真假存根调包", "truth_value": "存根为假诱饵", "category": "deception", "tick": 16, "reader_state": "BELIEVES_TRUE",
                    "cells": {
                        "林砚": {"state": "BELIEVES_TRUE", "believed_value": "假诱饵"},
                        "苏岚": {"state": "BELIEVES_TRUE", "believed_value": "假诱饵"},
                        "陆监察": {"state": "BELIEVES_FALSE", "believed_value": "误信为真存根"},
                        "周老匠": {"state": "SUSPECTED", "believed_value": "疑有圈套"},
                    },
                    "fog_count": 0, "false_count": 1, "dramatic_irony": True,
                },
                {
                    "id": "F_CUSTOMS_MOB", "summary": "稽查科幕后调防计划", "truth_value": "午夜封锁三号泊位", "category": "offscreen_world", "tick": 19, "reader_state": "UNKNOWN",
                    "cells": {
                        "林砚": {"state": "UNKNOWN", "believed_value": ""},
                        "苏岚": {"state": "SUSPECTED", "believed_value": "察觉换班异常"},
                        "陆监察": {"state": "BELIEVES_TRUE", "believed_value": "亲自签署调令"},
                        "周老匠": {"state": "UNKNOWN", "believed_value": ""},
                    },
                    "fog_count": 2, "false_count": 0, "dramatic_irony": False,
                },
            ],
            "total_facts": 3, "asymmetry_cells": 5, "irony_facts": 2,
        },
        "event_dag": {
            "total_events": 6, "total_chapters": 5,
            "nodes": [
                {"id": "E00010", "tick": 1, "volume": 1, "chapter": 1, "type": "ENTITY_UPSERT", "actor": "林砚", "target": "林砚", "source": "planned", "summary": "建档 林砚 @ 老码头", "depends_on": [], "upstream_ids": [], "downstream_ids": ["E00012", "E00015", "E00018", "E00021"], "affected_chapters": [{"volume": 1, "chapter": 1}, {"volume": 1, "chapter": 5}, {"volume": 1, "chapter": 12}, {"volume": 2, "chapter": 3}], "safe_chapters": [{"volume": 1, "chapter": 8}], "blast_radius_ratio": 0.8},
                {"id": "E00012", "tick": 5, "volume": 1, "chapter": 5, "type": "FACT_ASSERT", "actor": "林砚", "target": "F_LEDGER_KEY", "source": "planned", "summary": "旧账本缺页藏于东岸灯塔", "depends_on": ["E00010"], "upstream_ids": ["E00010"], "downstream_ids": ["E00015", "E00021"], "affected_chapters": [{"volume": 1, "chapter": 5}, {"volume": 1, "chapter": 12}, {"volume": 2, "chapter": 3}], "safe_chapters": [{"volume": 1, "chapter": 1}, {"volume": 1, "chapter": 8}], "blast_radius_ratio": 0.6},
                {"id": "E00014", "tick": 8, "volume": 1, "chapter": 8, "type": "FACTION_UPSERT", "actor": "F_CUSTOMS", "target": "F_CUSTOMS", "source": "planned", "summary": "势力 稽查科启动巡查", "depends_on": [], "upstream_ids": [], "downstream_ids": ["E00019"], "affected_chapters": [{"volume": 1, "chapter": 8}, {"volume": 2, "chapter": 3}], "safe_chapters": [{"volume": 1, "chapter": 1}, {"volume": 1, "chapter": 5}, {"volume": 1, "chapter": 12}], "blast_radius_ratio": 0.4},
                {"id": "E00015", "tick": 12, "volume": 1, "chapter": 12, "type": "FORESHADOW_PLANT", "actor": "林砚", "target": "C_04", "source": "planned", "summary": "埋设伏笔 C_04 账本缺页", "depends_on": ["E00012"], "upstream_ids": ["E00010", "E00012"], "downstream_ids": ["E00021"], "affected_chapters": [{"volume": 1, "chapter": 12}, {"volume": 2, "chapter": 3}], "safe_chapters": [{"volume": 1, "chapter": 1}, {"volume": 1, "chapter": 5}, {"volume": 1, "chapter": 8}], "blast_radius_ratio": 0.4},
                {"id": "E00018", "tick": 16, "volume": 2, "chapter": 2, "type": "RESOURCE_DELTA", "actor": "林砚", "target": "林砚", "source": "planned", "summary": "林砚 银盾 -15", "depends_on": ["E00010"], "upstream_ids": ["E00010"], "downstream_ids": [], "affected_chapters": [{"volume": 2, "chapter": 2}], "safe_chapters": [{"volume": 1, "chapter": 1}, {"volume": 1, "chapter": 5}, {"volume": 1, "chapter": 8}, {"volume": 1, "chapter": 12}], "blast_radius_ratio": 0.2},
                {"id": "E00019", "tick": 19, "volume": 2, "chapter": 3, "type": "OFFSCREEN_TICK", "actor": "F_CUSTOMS", "target": "F_CUSTOMS", "source": "offscreen", "summary": "幕后推进 稽查科 P1", "depends_on": ["E00014"], "upstream_ids": ["E00014"], "downstream_ids": [], "affected_chapters": [{"volume": 2, "chapter": 3}], "safe_chapters": [{"volume": 1, "chapter": 1}, {"volume": 1, "chapter": 5}, {"volume": 1, "chapter": 8}, {"volume": 1, "chapter": 12}], "blast_radius_ratio": 0.2},
                {"id": "E00021", "tick": 21, "volume": 2, "chapter": 3, "type": "BELIEF_SET", "actor": "陆监察", "target": "F_DECOY_STUB", "source": "planned", "summary": "陆监察 误信假存根", "depends_on": ["E00015"], "upstream_ids": ["E00010", "E00012", "E00015"], "downstream_ids": [], "affected_chapters": [{"volume": 2, "chapter": 3}], "safe_chapters": [{"volume": 1, "chapter": 1}, {"volume": 1, "chapter": 5}, {"volume": 1, "chapter": 8}, {"volume": 1, "chapter": 12}], "blast_radius_ratio": 0.2},
            ],
            "edges": [
                {"from": "E00010", "to": "E00012", "kind": "explicit"},
                {"from": "E00012", "to": "E00015", "kind": "explicit"},
                {"from": "E00010", "to": "E00018", "kind": "explicit"},
                {"from": "E00014", "to": "E00019", "kind": "dataflow"},
                {"from": "E00015", "to": "E00021", "kind": "explicit"},
            ],
        },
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
        self._run_actual_mode = False
        self._pre_run_snapshot = None
        self._pre_run_cids = set()
        self._last_transcript_sync_ts = 0.0
        existing = _read_existing_state(self.state_file)
        self.state = scan_project_state(cfg, existing)
        # 多会话并发保护：记录构造时刻基线与本会话 dirty 键集合（flush 时「写过的键以内存为准，其余以磁盘为准」）
        self._dirty_keys = set()
        self._tok_base = copy.deepcopy(self.state.get("tokens") or {})
        self._tok_flushed = {}  # 累加型 token 键：本会话已落盘的增量水位（同一会话多次 flush 只补新增量，不重复入账）
        self._tok_flushed_tiers = None  # tiers：上次落盘时的内存快照，作为下次加法合并的基线
        self._base_events = [copy.deepcopy(e) for e in (self.state.get("events") or [])]

    def _touch(self, *keys: str):
        """登记本会话实际写过的状态键（flush 键级合并时这些键以内存为准，防止后写者整体回退他人账本）。"""
        self._dirty_keys.update(keys)

    def _snapshot_pre_run_tokens(self):
        tok = self.state["tokens"]
        self._pre_run_snapshot = {
            "cumulative_input": int(tok.get("cumulative_input", 0)),
            "cumulative_cache_read": int(tok.get("cumulative_cache_read", 0)),
            "cumulative_output": int(tok.get("cumulative_output", 0)),
            "cumulative_total": int(tok.get("cumulative_total", 0)),
            "tiers": copy.deepcopy(tok.get("tiers") or _empty_tiers()),
        }

    def _capture_pre_run_cids(self, brain_dir: Path = None):
        """记录启动瞬间已存在的 transcript cid 集合，彻底避免 5 秒内连续启动新任务串入旧任务 Token。"""
        bdir = brain_dir or _find_antigravity_brain_dir()
        cids = set()
        if bdir and bdir.is_dir():
            try:
                for d in bdir.iterdir():
                    if d.is_dir():
                        tr = d / ".system_generated" / "logs" / "transcript.jsonl"
                        if tr.exists():
                            cids.add(d.name)
            except OSError:
                pass
        self._pre_run_cids = cids

    def sync_live_transcripts(self, force: bool = False, brain_dir: Path = None) -> bool:
        """从 Antigravity 真实 transcript.jsonl 同步本次 run 实测账单（防双重计数，无 transcript 自动保持估算）。"""
        now_t = time.time()
        if not force and (now_t - self._last_transcript_sync_ts) < 1.5:
            return self._run_actual_mode
        self._last_transcript_sync_ts = now_t
        if self._pre_run_snapshot is None:
            self._snapshot_pre_run_tokens()

        raw_items = scan_project_transcripts(self.cfg, min_mtime=max(0.0, self._start_ts - 2.0), brain_dir=brain_dir)
        # 仅计入本次 run 启动之后新建的子 Agent transcript（避免刚结束的旧任务污染本次 run_total）
        items = [it for it in raw_items if it.get("cid") not in self._pre_run_cids]
        if not items:
            return False

        self._run_actual_mode = True
        run_in = sum(it["input"] for it in items)
        run_cache = sum(it["cache_read"] for it in items)
        run_out = sum(it["output"] for it in items)
        run_tot = run_in + run_out

        snap = self._pre_run_snapshot
        tok = self.state["tokens"]
        tok["accounting_mode"] = "transcript_actual"
        tok["run_input"] = run_in
        tok["run_cache_read"] = run_cache
        tok["run_output"] = run_out
        tok["run_total"] = run_tot
        tok["cumulative_input"] = snap["cumulative_input"] + run_in
        tok["cumulative_cache_read"] = snap["cumulative_cache_read"] + run_cache
        tok["cumulative_output"] = snap["cumulative_output"] + run_out
        tok["cumulative_total"] = snap["cumulative_total"] + run_tot
        tok["reconciled_transcripts"] = len(items)
        self._touch("tok:accounting_mode", "tok:run_input", "tok:run_cache_read", "tok:run_output",
                    "tok:run_total", "tok:cumulative_input", "tok:cumulative_cache_read",
                    "tok:cumulative_output", "tok:cumulative_total", "tok:reconciled_transcripts", "tok:tiers")

        tiers = copy.deepcopy(snap["tiers"])
        for k, dv in _empty_tiers().items():
            tiers.setdefault(k, copy.deepcopy(dv))
            tiers[k].setdefault("cache_read", 0)
        # 保留当前 run 的 zero_token ops 增量
        tiers["zero_token"]["ops"] = int(tok.get("zero_token_ops", tiers["zero_token"].get("ops", 0)))
        for it in items:
            for tk, tv in (it.get("tiers") or {}).items():
                td = tiers.setdefault(tk, {"label": tk, "ops": 0, "calls": 0, "input": 0, "cache_read": 0, "output": 0, "tokens": 0})
                td["calls"] = int(td.get("calls", 0)) + tv["calls"]
                td["input"] = int(td.get("input", 0)) + tv["input"]
                td["cache_read"] = int(td.get("cache_read", 0)) + tv["cache_read"]
                td["output"] = int(td.get("output", 0)) + tv["output"]
                td["tokens"] = int(td.get("tokens", 0)) + tv["tokens"]
        tok["tiers"] = tiers
        return True

    def _find_ch(self, volume: int, chapter: int):
        for vobj in self.state.get("volumes") or []:
            if int(vobj.get("volume", 0)) == int(volume):
                for cobj in vobj.get("chapters") or []:
                    if int(cobj.get("ch", 0)) == int(chapter):
                        return vobj, cobj
        return None, None

    def _merged_atomic_write(self):
        """多会话安全落盘：写锁保护下重读磁盘 state 做键级合并后再原子写（后写者不再把 state 整体回退到自己快照）。"""
        merged = self.state
        with _StateWriteLock(self.state_file):
            disk = _read_existing_state(self.state_file)
            if isinstance(disk, dict):
                merged = self._merge_state(disk)
            written = _atomic_write_json(self.state_file, merged)
        if written is not False:
            self._mark_tokens_flushed()

    def _mark_tokens_flushed(self):
        """落盘成功后把「已落盘增量」水位推进到当前内存值；下次加法合并只补这之后的新增部分。"""
        tok_m = self.state.get("tokens") or {}
        tok_b = self._tok_base or {}
        for k in _ADDITIVE_TOKEN_KEYS:
            mv = tok_m.get(k)
            if isinstance(mv, (int, float)) and not isinstance(mv, bool):
                self._tok_flushed[k] = max(0, int(mv) - int(tok_b.get(k, 0) or 0))
        if isinstance(tok_m.get("tiers"), dict):
            self._tok_flushed_tiers = copy.deepcopy(tok_m["tiers"])

    def _merge_state(self, disk: dict) -> dict:
        """键级合并：本会话 dirty 键以内存为准，其余以磁盘为准；卷/书聚合与派生指标按合并结果重算。

        - active_run 按 run_id：同一 run 以内存为准；磁盘持有他人仍在运行的 run 且本会话已结束时保留磁盘；
        - chapters 按「卷:章」：dirty 章以内存为准，其余保留磁盘；
        - tokens 按 section 键：累加型计数做「磁盘值 + 本会话增量」加法合并，tiers 逐层逐字段加法合并；
        - events：本会话事件优先，并保留磁盘上基线之后他人新增的事件。
        """
        merged = copy.deepcopy(disk)
        if "run" in self._dirty_keys:
            mem_run = self.state.get("active_run") or {}
            dsk_run = merged.get("active_run") or {}
            same_run = mem_run.get("run_id") and mem_run.get("run_id") == dsk_run.get("run_id")
            # 心跳超时以磁盘自身 updated_at 判定（他人会话的最后心跳），不能用本会话新刷的时间戳
            other_live = (dsk_run.get("status") == "running" and not _is_stale_running(disk) and not same_run)
            if not (other_live and mem_run.get("status") != "running"):
                merged["active_run"] = copy.deepcopy(mem_run)
        merged["updated_at"] = self.state.get("updated_at") or now_iso()
        for vobj in self.state.get("volumes") or []:
            v = int(vobj.get("volume", 0))
            for cobj in vobj.get("chapters") or []:
                ch = int(cobj.get("ch", 0))
                if f"ch:{v}:{ch}" in self._dirty_keys:
                    _replace_chapter_obj(merged, v, ch, copy.deepcopy(cobj))
        tok_m = self.state.get("tokens") or {}
        tok_d = merged.setdefault("tokens", {})
        tok_b = self._tok_base or {}
        for k, mv in tok_m.items():
            if f"tok:{k}" not in self._dirty_keys:
                continue  # 本会话未写过的 token section 以磁盘为准
            if k in _ADDITIVE_TOKEN_KEYS and isinstance(mv, (int, float)) and not isinstance(mv, bool):
                # 内存值 − 构造基线 = 本会话至今增量；再减去已落盘水位才是本次要补的新增量
                delta = int(mv) - int(tok_b.get(k, 0) or 0) - int(self._tok_flushed.get(k, 0) or 0)
                if delta > 0:
                    tok_d[k] = int(tok_d.get(k, 0) or 0) + delta
                # delta<=0（内存倒退/未增）时保持磁盘值，避免回退他人增量
            elif k == "tiers":
                base_tiers = self._tok_flushed_tiers
                if base_tiers is None:
                    base_tiers = tok_b.get("tiers") or {}
                tok_d[k] = _merge_tiers_additive(mv, tok_d.get(k) or {}, base_tiers)
            elif k == "chapter_history":
                tok_d[k] = _merge_chapter_history(mv, tok_d.get("chapter_history") or [])
            else:
                tok_d[k] = copy.deepcopy(mv)
        if "events" in self._dirty_keys:
            def _ev_id(e):
                return (e.get("ts"), e.get("phase"), e.get("message"))
            mem_evs = [copy.deepcopy(e) for e in (self.state.get("events") or [])]
            mem_ids = {_ev_id(e) for e in mem_evs}
            base_ids = {_ev_id(e) for e in self._base_events}
            disk_new = [e for e in (merged.get("events") or []) if _ev_id(e) not in base_ids and _ev_id(e) not in mem_ids]
            merged["events"] = (mem_evs + disk_new)[:MAX_EVENTS]
        _recompute_volume_aggregates(merged)
        _recompute_token_derived(merged)
        return merged

    def flush(self, render_html: bool = False):
        self.state["updated_at"] = now_iso()
        run = self.state["active_run"]
        if run.get("status") == "running":
            self._touch("run")
            self.sync_live_transcripts(force=render_html)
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
        self._merged_atomic_write()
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
        self._run_actual_mode = False
        self._last_transcript_sync_ts = 0.0
        self._snapshot_pre_run_tokens()
        self._capture_pre_run_cids()
        # 重置本次 run 计数与事件流，保留全书累计计数
        tok = self.state["tokens"]
        tok["run_total"] = 0
        tok["run_input"] = 0
        tok["run_cache_read"] = 0
        tok["run_output"] = 0
        tok["run_gross_total"] = 0
        tok["reconciled_transcripts"] = 0
        self.state["events"] = []
        self._touch("run", "events", "tok:run_total", "tok:run_input", "tok:run_cache_read",
                    "tok:run_output", "tok:run_gross_total", "tok:reconciled_transcripts")
        # 清理上次遗留的半途活跃章节状态
        for vobj in self.state.get("volumes") or []:
            for cobj in vobj.get("chapters") or []:
                if cobj.get("status") in ("packing", "drafting", "gate", "reviewing", "revising"):
                    cobj["status"] = "done" if cobj.get("chars", 0) > 0 else "pending"
                    self._touch(f"ch:{vobj.get('volume')}:{cobj.get('ch')}")

        phase_objs = []
        for idx, ph in enumerate(phases or []):
            if isinstance(ph, tuple):
                nm, md = ph[0], ph[1]
            elif isinstance(ph, dict):
                nm, md = ph.get("name", ""), ph.get("model", "0-token")
            else:
                nm, md = str(ph), "0-token"
            phase_objs.append({"name": nm, "status": "active" if idx == 0 else "pending", "model": md})

        now_dt = datetime.datetime.now()
        run_id = f"{now_dt.strftime('%Y%m%d-%H%M%S')}-{int(now_dt.microsecond // 1000):03d}-{self.workflow}"
        self.state["active_run"] = {
            "run_id": run_id,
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
        record_active_project(self.cfg, run_id=run_id, workflow=self.workflow)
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
        self._touch("run")
        self.flush(render_html=False)

    def update_chapter(self, volume: int, chapter: int, status: str = None, title: str = None,
                       chars: int = None, gate: str = None, verdict: str = None,
                       findings: int = None, drift: int = None, pack_chars: int = None,
                       review_pack_chars: int = None, cache_hit: bool = None,
                       increment_run_completed: bool = False, render_html: bool = False):
        vobj, cobj = self._find_ch(volume, chapter)
        if cobj is not None:
            self._touch(f"ch:{int(volume)}:{int(chapter)}")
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
            self._touch("tok:cache_hits")
        elif cache_hit is False:
            tok["cache_misses"] = int(tok.get("cache_misses", 0)) + 1
            self._touch("tok:cache_misses")

        if increment_run_completed:
            self._touch("run", "tok:chapter_history", "tok:tracked_chapters_total")
            self.state["active_run"]["run_completed"] = int(self.state["active_run"].get("run_completed", 0)) + 1
            ch_tok = self._ch_tokens.get((int(volume), int(chapter)), 0)
            if cobj is not None and ch_tok > 0:
                cobj["tokens"] = ch_tok
            if ch_tok > 0:
                hist = tok.setdefault("chapter_history", [])
                key = f"v{volume}-c{chapter}"
                existed = any(h.get("key") == key for h in hist)
                if not existed:
                    tok["tracked_chapters_total"] = int(tok.get("tracked_chapters_total", len(hist))) + 1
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

    def record_cache(self, hits: int = 0, misses: int = 0):
        """显式登记磁盘/切片缓存命中与未命中次数（供 Map-Reduce 等非单章流使用）。"""
        tok = self.state["tokens"]
        if hits > 0:
            tok["cache_hits"] = int(tok.get("cache_hits", 0)) + int(hits)
            self._touch("tok:cache_hits")
        if misses > 0:
            tok["cache_misses"] = int(tok.get("cache_misses", 0)) + int(misses)
            self._touch("tok:cache_misses")

    def record_zero_op(self, ops: int = 1, baseline_saved: int = 0):
        tok = self.state["tokens"]
        tok["zero_token_ops"] = int(tok.get("zero_token_ops", 0)) + int(ops)
        tiers = tok.setdefault("tiers", _empty_tiers())
        tiers["zero_token"]["ops"] = int(tiers["zero_token"].get("ops", 0)) + int(ops)
        self._touch("tok:zero_token_ops", "tok:tiers")
        if baseline_saved > 0:
            tok["explicit_baseline_total"] = int(tok.get("explicit_baseline_total", 0)) + int(baseline_saved)
            self._touch("tok:explicit_baseline_total")

    def record_llm_call(self, model: str, input_tokens: int, output_tokens: int,
                        volume: int = None, chapter: int = None, calls: int = 1,
                        baseline_tokens: int = 0, cache_read_tokens: int = 0):
        tier = normalize_tier(model)
        inp = max(0, int(input_tokens))
        cache_r = max(0, int(cache_read_tokens))
        outp = max(0, int(output_tokens))
        tot = inp + outp

        tok = self.state["tokens"]
        if baseline_tokens > 0:
            tok["explicit_baseline_total"] = int(tok.get("explicit_baseline_total", 0)) + int(baseline_tokens)
            self._touch("tok:explicit_baseline_total")

        if volume is not None and chapter is not None:
            k = (int(volume), int(chapter))
            self._ch_tokens[k] = self._ch_tokens.get(k, 0) + tot
            _, cobj = self._find_ch(volume, chapter)
            if cobj is not None:
                cobj["tokens"] = self._ch_tokens[k]
                self._touch(f"ch:{int(volume)}:{int(chapter)}")

        # 若当前 run 已接入 Antigravity 真实 transcript 账单，跳过估算累加防止双重计数
        if self._run_actual_mode:
            return

        self._touch("tok:run_input", "tok:run_cache_read", "tok:run_output", "tok:run_total",
                    "tok:cumulative_input", "tok:cumulative_cache_read", "tok:cumulative_output",
                    "tok:cumulative_total", "tok:tiers")
        tok["run_input"] = int(tok.get("run_input", 0)) + inp
        tok["run_cache_read"] = int(tok.get("run_cache_read", 0)) + cache_r
        tok["run_output"] = int(tok.get("run_output", 0)) + outp
        tok["run_total"] = int(tok.get("run_total", 0)) + tot
        tok["cumulative_input"] = int(tok.get("cumulative_input", 0)) + inp
        tok["cumulative_cache_read"] = int(tok.get("cumulative_cache_read", 0)) + cache_r
        tok["cumulative_output"] = int(tok.get("cumulative_output", 0)) + outp
        tok["cumulative_total"] = int(tok.get("cumulative_total", 0)) + tot

        tiers = tok.setdefault("tiers", _empty_tiers())
        td = tiers[tier]
        td["calls"] = int(td.get("calls", 0)) + int(calls)
        td["input"] = int(td.get("input", 0)) + inp
        td["cache_read"] = int(td.get("cache_read", 0)) + cache_r
        td["output"] = int(td.get("output", 0)) + outp
        td["tokens"] = int(td.get("tokens", 0)) + tot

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
        self._touch("events")
        if flush:
            self.flush(render_html=False)

    def finish_run(self, status: str = "completed", summary: str = ""):
        self.sync_live_transcripts(force=True)
        run = self.state["active_run"]
        run["status"] = status
        self._touch("run")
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


def _is_stale_running(st: dict) -> bool:
    """判断 running 状态是否已超过心跳超时阈值（如工作流异常中断/宿主重启）。"""
    run = st.get("active_run") or {}
    if run.get("status") != "running":
        return False
    ts_str = st.get("updated_at") or run.get("started_at") or ""
    if not ts_str:
        return False
    try:
        dt = datetime.datetime.fromisoformat(ts_str)
        now = datetime.datetime.now(dt.tzinfo) if dt.tzinfo else datetime.datetime.now()
        return (now - dt).total_seconds() > STALE_RUNNING_TIMEOUT_SEC
    except Exception:
        return False


def _refresh_running_elapsed(st: dict) -> dict:
    """对正在运行中的状态在内存中顺延计算最新 elapsed_sec（不写盘）；超时失活则停止递增。"""
    run = st.get("active_run") or {}
    if run.get("status") == "running" and run.get("started_at"):
        if _is_stale_running(st):
            run["status"] = "interrupted"
            run["eta_sec"] = 0
            if not run.get("summary"):
                run["summary"] = "上次任务已中断或超时无心跳，启动新任务将自动重置。"
            return st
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


def read_chapter_prose(project_dir=None, volume: int = 1, chapter: int = 1) -> dict:
    """只读读取单章正文（供工坊看板沉浸式阅读器按需拉取，0-Token）。"""
    import prose_guards

    try:
        v = max(1, int(volume))
        ch = max(1, int(chapter))
    except (TypeError, ValueError):
        return {"ok": False, "missing": True, "message": "无效的卷号或章号", "paragraphs": []}

    try:
        cfg = load_config(project_dir)
    except SystemExit as ex:  # 配置存在但损坏：如实报错，不拿演示段落冒充正文
        return {"ok": False, "missing": True, "message": "项目配置损坏，无法读取正文：%s" % ex, "paragraphs": []}

    if not getattr(cfg, "has_config", False):
        # 演示预览模式：返回排版示例段落，方便体验书本阅读器
        demo_title = f"第{ch}章 墨香示例"
        demo_paras = [
            f"（当前处于演示预览模式，尚未挂载真实小说项目。以下为第 {v} 卷 · 第 {ch} 章的书卷排版示例。）",
            "暮色沉入檐角，案头的铜灯芯轻轻爆出一粒细小的灯花。纸页翻动时带着陈年松烟的气息，墨迹在暖黄的灯晕里显得格外沉静。",
            "“把这一卷的旧档都调出来。”他指节轻叩桌面，声音不高，却让整间书房骤然安静下来，“凡是经手过的字句，总得留痕。”",
            "---",
            "窗外风起，竹影在窗棂上摇晃成零碎的墨点。打开任意一个包含 novel.config.json 的 Novel Forge 真实项目后，点击书架中的章节即可在此直接阅读磁盘上的最新正文，并支持翻页、护眼纸质配色、字号调节与全书目录跳转。",
        ]
        demo_chars = sum(len(re.sub(r"\s+", "", p)) for p in demo_paras if p != "---")
        return {
            "ok": True,
            "demo_mode": True,
            "volume": v,
            "volume_label": f"第{num_to_cn(v)}卷",
            "chapter": ch,
            "title": demo_title,
            "book_title": "示例长篇",
            "chars": demo_chars,
            "paragraphs": demo_paras,
            "file_path": "",
            "missing": False,
            "message": "",
        }

    vol_label = f"第{num_to_cn(v)}卷"
    book_title = (cfg.book or {}).get("title") or "未命名长篇"
    fallback_title = ""
    try:
        o = Outline(v, cfg)
        if o.ok and o.chapters and ch in o.chapters:
            fallback_title = o.chapters[ch].get("name") or ""
    except Exception:
        pass

    pf = ctx_prose_review.find_prose_file(cfg, v, ch)
    if not pf or not pf.exists():
        display_title = f"第{ch}章 {fallback_title}".strip() if fallback_title else f"第{ch}章"
        return {
            "ok": True,
            "demo_mode": False,
            "volume": v,
            "volume_label": vol_label,
            "chapter": ch,
            "title": display_title,
            "book_title": book_title,
            "chars": 0,
            "paragraphs": [],
            "file_path": "",
            "missing": True,
            "message": "本章尚未落稿，暂无正文可阅读。",
        }

    try:
        raw_text = pf.read_text(encoding="utf-8")
    except Exception as ex:
        return {
            "ok": False,
            "demo_mode": False,
            "volume": v,
            "volume_label": vol_label,
            "chapter": ch,
            "title": f"第{ch}章 {fallback_title}".strip(),
            "book_title": book_title,
            "chars": 0,
            "paragraphs": [],
            "file_path": cfg.rel_posix(pf),
            "missing": True,
            "message": f"读取正文失败：{ex}",
        }

    text = prose_guards.END_STATE_BLOCK_RE.sub("", raw_text.replace("\r\n", "\n")).strip()
    lines = text.split("\n")
    title = ""
    paragraphs = []
    for ln in lines:
        s = ln.strip()
        if not s or s.startswith("<!--"):
            continue
        if not title and s.startswith("# "):
            title = s[2:].strip()
            continue
        if re.match(r"^([-*_])\1{2,}$", s.replace(" ", "")):
            paragraphs.append("---")
            continue
        if s.startswith("#"):
            paragraphs.append("## " + s.lstrip("#").strip())
            continue
        paragraphs.append(s)

    if not title:
        title = f"第{ch}章 {fallback_title}".strip() if fallback_title else f"第{ch}章"

    chars = sum(
        len(re.sub(r"\s+", "", p[3:] if p.startswith("## ") else p))
        for p in paragraphs
        if p != "---"
    )
    return {
        "ok": True,
        "demo_mode": False,
        "volume": v,
        "volume_label": vol_label,
        "chapter": ch,
        "title": title,
        "book_title": book_title,
        "chars": chars,
        "paragraphs": paragraphs,
        "file_path": cfg.rel_posix(pf),
        "missing": False,
        "message": "",
    }


def read_live_state(project_dir=None) -> tuple:
    """只读快路径（供 MCP 轮询与实时面板调用）：严禁写盘、严禁与运行中工作流产生竞态覆盖！"""
    cfg = load_config(project_dir)  # 配置存在但损坏时让 SystemExit（中文原因）上抛：真实项目不得被静默换成演示工程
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
    cfg = load_config(project_dir)  # 配置存在但损坏时让 SystemExit（中文原因）上抛：真实项目不得被静默换成演示工程
    if not getattr(cfg, "has_config", False):
        return None, build_demo_state()
    sf = state_path_for(cfg)
    existing = _read_existing_state(sf)
    if existing is not None and (existing.get("active_run") or {}).get("status") == "running" and not _is_stale_running(existing):
        # 工作流运行期间严禁外部扫描覆盖写入 workshop-state.json（防竞态抹零 Token/阶段）
        return cfg, _refresh_running_elapsed(existing)
    if existing is not None and _is_stale_running(existing):
        _refresh_running_elapsed(existing)
    st = scan_project_state(cfg, existing)
    _atomic_write_json(sf, st)
    return cfg, st


def main():
    ap = argparse.ArgumentParser(description="Novel Forge 零 Token 遥测扫描与状态导出")
    ap.add_argument("--project", default=None)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--reconcile", "--reconcile-transcripts", dest="reconcile", action="store_true",
                    help="用 Antigravity 真实 transcript.jsonl 校准项目 Token 账单并刷新看板快照")
    a = ap.parse_args()
    cfg, st = load_or_scan_state(a.project)
    rec_info = None
    if a.reconcile and cfg is not None:
        rec_info = reconcile_project_transcripts(cfg, st)
        if rec_info.get("ok"):
            # 与 MCP 端同款契约：工作流运行中严禁写回 state，避免读取时刻的旧快照覆盖 tracker 最新 flush
            if (st.get("active_run") or {}).get("status") != "running":
                _atomic_write_json(state_path_for(cfg), st)
            try:
                import workshop_dashboard  # noqa: E402
                workshop_dashboard.render_dashboard_html(cfg, st)
            except Exception:
                pass
    sys.stdout.reconfigure(encoding="utf-8")
    if a.json:
        print(json.dumps(st, ensure_ascii=False, indent=2))
    else:
        b = st["book"]
        t = st["tokens"]
        mode_lbl = "实测账单" if t.get("accounting_mode") == "transcript_actual" else "确定性估算"
        print(f"《{b['title']}》整体进度：{b['completed_chapters']}/{b['planned_chapters']} 章（{b['overall_progress_pct']}%｜{b['total_chars']} 字）")
        print(
            f"Token 累计({mode_lbl})：{t['cumulative_total']:,}（新入 {t['cumulative_input']:,} / 缓存读 {t.get('cumulative_cache_read', 0):,} / 出 {t['cumulative_output']:,}）"
            f"｜本次：{t['run_total']:,}｜较传统省耗：{t['savings_pct']}%｜0-Token 操作：{t['zero_token_ops']} 次"
        )
        if rec_info is not None:
            print(f"Transcript 校准：{rec_info}")
        if cfg:
            print(f"状态文件：{cfg.rel_posix(state_path_for(cfg))}")


if __name__ == "__main__":
    main()
