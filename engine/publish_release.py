# -*- coding: utf-8 -*-
"""Novel Forge 完本整体质检放行门与正式版编译发布引擎（0-Token 纯 Python）。

全链路最后两环：
1. 完本整体质检（--check-only 或发布前自动执行）：
   - 配置强类型校验（validate_config）
   - 逐卷正文盘点：缺章（MISSING）、重复章号（DUPS）、标题行、硬字数门控（2000-8000）、禁用词、prose_guards（死人复活/声纹/算术/旧称）
   - 落盘 work/reports/final-release-qc.md 与 final-release-qc.json
2. 发布正式版（质检 0 阻塞项自动放行，或显式 --force）：
   - 编译 release/<书名>_正式版.md（含封面、总目录、分卷卷标、清洗后正文）
   - 编译 release/<书名>_正式版.txt（主流网文平台/阅读器纯净 TXT）
   - 落盘 release/release-manifest.json（总卷数/总章数/总字数/各产物 SHA-256/质检放行回执）
"""
import argparse
import datetime
import hashlib
import html
import json
import re
import shutil
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_loader import expand_volume_spec, load_config, num_to_cn, validate_config  # noqa: E402
from ctx_lib import Outline, read_text  # noqa: E402
import check_prose  # noqa: E402
import ctx_prose_review  # noqa: E402
import living_artifacts  # noqa: E402
import manuscript_qc  # noqa: E402
import prose_guards  # noqa: E402
import world_kernel as wk  # noqa: E402


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _safe_filename(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|\r\n]+', "_", str(name or "未命名长篇")).strip(" .") or "未命名长篇"


def _compress_vol_ranges(vols) -> str:
    """把卷号列表压缩为紧凑范围串：[1,2,3]→'1-3'，[1,2,5]→'1-2_5'，[4]→'4'。"""
    vs = sorted(set(int(x) for x in vols))
    runs = []
    start = prev = vs[0]
    for x in vs[1:]:
        if x == prev + 1:
            prev = x
        else:
            runs.append((start, prev))
            start = prev = x
    runs.append((start, prev))
    return "_".join(f"{a}-{b}" if b > a else str(a) for a, b in runs)


EMBEDDED_CH_HEAD_RE = re.compile(
    r"^\s*#{1,3}\s*第\s*[〇零一二三四五六七八九十百千万两\d]+\s*[章回节](?:\s|$|[:：\-—._])"
)


def detect_embedded_chapter_headings(raw_text: str) -> list:
    """检测正文非首行中误合并的 `# 第N章` 章节标题行，防止两章误合并被静默吞掉。"""
    text = prose_guards.END_STATE_BLOCK_RE.sub("", raw_text.replace("\r\n", "\n"))
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    hits = []
    seen_first_nonempty = False
    for idx, ln in enumerate(text.split("\n"), 1):
        s = ln.strip()
        if not s:
            continue
        if not seen_first_nonempty:
            seen_first_nonempty = True
            continue
        if EMBEDDED_CH_HEAD_RE.match(s):
            hits.append((idx, s))
    return hits


def _clean_chapter_for_release(raw_text: str, ch_num: int, fallback_title: str):
    """清洗单章正文用于正式版发布：剥离 END_STATE、行内/跨行 HTML 注释与 Markdown 排版语法，提取标题与干净段落。"""
    text = prose_guards.END_STATE_BLOCK_RE.sub("", raw_text.replace("\r\n", "\n")).strip()
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S).strip()
    text, _ = prose_guards.clean_markdown_prose(text)
    lines = text.split("\n")
    title = ""
    body_paras = []
    for ln in lines:
        s = ln.strip()
        if not s or s.startswith("<!--"):
            continue
        if not title and s.startswith("# "):
            title = s[2:].strip()
            continue
        if s.startswith("#"):
            body_paras.append(s.lstrip("#").strip())
            continue
        body_paras.append(s)
    if not title:
        title = f"第 {ch_num} 章 {fallback_title}".strip()
    chars = sum(len(re.sub(r"\s+", "", p)) for p in body_paras)
    return title, body_paras, chars


def verify_deep_qc_signoff(cfg, vol_list, current_sha256: str) -> dict:
    """0-Token 校验完本深度质检报告是否已完结、覆盖目标卷、正文指纹一致且无阻塞级已核实硬伤。"""
    master_p = cfg.path("reports_dir") / "manuscript-qc-master.json"
    block_sevs = [str(x).upper() for x in ((cfg.qc or {}).get("block_release_severities") or ["S", "A"])]
    block_set = set(block_sevs)
    res = {
        "ok": False,
        "required": True,
        "skipped": False,
        "report_path": cfg.rel_posix(master_p),
        "status": "missing",
        "manuscript_sha256": current_sha256,
        "audited_sha256": "",
        "verified_s_count": 0,
        "verified_a_count": 0,
        "blocking_verified_count": 0,
        "blockers": [],
    }
    if not master_p.exists():
        res["blockers"].append(
            f"[深度质检未执行] 未找到完本深度质检总报告 {cfg.rel_posix(master_p)}，"
            "严禁在完本质检结束前发布正式版（请先运行 workflows/manuscript_audit.py，或显式传 --skip-deep-qc / --force）。"
        )
        return res
    try:
        data = json.loads(master_p.read_text(encoding="utf-8"))
    except Exception as ex:
        res["status"] = "corrupt"
        res["blockers"].append(f"[深度质检报告损坏] 无法解析 {cfg.rel_posix(master_p)}：{ex}")
        return res

    status = str(data.get("status") or ("completed" if "reduce_verified_sa" in data else "incomplete")).lower()
    res["status"] = status
    if status != "completed":
        res["blockers"].append(
            f"[深度质检未结束] {cfg.rel_posix(master_p)} 当前状态为「{status}」（质检尚未结束或中途中断），禁止提前发布正式版！"
        )
        return res

    phases = data.get("phases_completed")
    if isinstance(phases, list) and "reduce_verify" not in phases:
        res["blockers"].append(
            f"[深度质检不完整] {cfg.rel_posix(master_p)} 未完成 Reduce 全局对账与原文核实阶段（phases={phases}），禁止发布正式版！"
        )

    audited_vols = [int(x) for x in (data.get("volumes") or [])]
    if audited_vols:
        missing_vols = [int(v) for v in vol_list if int(v) not in audited_vols]
        if missing_vols:
            res["blockers"].append(
                f"[深度质检覆盖不全] 报告仅覆盖卷 {audited_vols}，缺少待发布卷 {missing_vols}，请全量复检后再发布。"
            )

    audited_sha = str(data.get("manuscript_sha256") or "")
    res["audited_sha256"] = audited_sha
    if not audited_sha:
        res["blockers"].append(
            f"[深度质检缺少指纹] {cfg.rel_posix(master_p)} 缺少 manuscript_sha256 正文指纹，无法证明覆盖当前稿件，请重跑 workflows/manuscript_audit.py。"
        )
    elif current_sha256 and audited_sha != current_sha256:
        res["blockers"].append(
            f"[深度质检已过期] 质检后正文已修改（报告指纹 {audited_sha[:12]} ≠ 当前正文 {current_sha256[:12]}），请重跑 workflows/manuscript_audit.py 复检后再发布。"
        )

    verified_list = data.get("verified_reduce_findings") or []
    s_cnt = int(data.get("verified_s_count", sum(1 for x in verified_list if str(x.get("severity", "")).upper() == "S")))
    a_cnt = int(data.get("verified_a_count", sum(1 for x in verified_list if str(x.get("severity", "")).upper() == "A")))
    if verified_list:
        blk_cnt = sum(1 for x in verified_list if str(x.get("severity", "")).upper() in block_set)
    else:
        blk_cnt = int(data.get("blocking_verified_count", (s_cnt if "S" in block_set else 0) + (a_cnt if "A" in block_set else 0)))
    res["verified_s_count"] = s_cnt
    res["verified_a_count"] = a_cnt
    res["blocking_verified_count"] = blk_cnt

    if blk_cnt > 0:
        res["blockers"].append(
            f"[深度质检未通过] 存在 {blk_cnt} 条经原文核实成立的 {'/'.join(block_sevs)} 级硬伤（S={s_cnt}, A={a_cnt}），"
            f"请先按 work/reports/manuscript-qc-master.md 修补并复检清零后再发布正式版！"
        )
    elif data.get("release_ready") is False:
        res["blockers"].append(
            f"[深度质检未签发放行] {cfg.rel_posix(master_p)} 标记 release_ready=false（可能存在扫雷硬阻塞），请先复检清零。"
        )

    res["ok"] = len(res["blockers"]) == 0
    return res


def run_final_qc(cfg, vol_list, require_deep_qc=None):
    """执行完本全书 0-Token 整体质检与深度质检签章校验，返回结构化报告与待发布章节数据。"""
    blockers = []
    warnings = []
    volumes_report = []
    collected_volumes = []
    fp_chapters = []  # 复用编译循环已加载的正文原文派生指纹条目，避免指纹计算第三次读盘（TOCTOU）

    # 0. Active QC workflow lock guard: block publishing if a QC workflow is currently running
    ws_state_p = cfg.path("reports_dir") / "workshop-state.json"
    if ws_state_p.exists():
        try:
            ws_st = json.loads(ws_state_p.read_text(encoding="utf-8"))
            ar = ws_st.get("active_run") or {}
            if str(ar.get("status") or "").lower() == "running" and str(ar.get("workflow") or "") in (
                "manuscript_audit", "consistency_audit", "volume_outline_check"
            ):
                blockers.append(
                    f"[质检工作流运行中] 检测到质检工作流「{ar.get('workflow_label') or ar.get('workflow')}」仍在运行"
                    f"（当前阶段：{ar.get('current_phase') or '执行中'}），必须等待质检完全结束后才允许发布正式版！"
                )
        except Exception:
            pass

    # 1. Config schema check
    cfg_path = cfg.root / "novel.config.json"
    if cfg_path.exists():
        try:
            raw_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            cfg_errs = validate_config(raw_cfg)
            for e in cfg_errs:
                blockers.append(f"[配置校验] {e}")
        except Exception as ex:
            blockers.append(f"[配置校验] JSON 解析失败：{ex}")

    min_c = int(cfg.style.get("prose_chars_min", 2000))
    max_c = int(cfg.style.get("prose_chars_max", 8000))
    enforce_chars = bool(cfg.style.get("enforce_prose_chars", True))
    banned = list(cfg.style.get("outline_banned") or []) + list(cfg.style.get("prose_banned") or [])
    words_file = cfg.path("banned_words")
    if words_file.exists():
        for ln in words_file.read_text(encoding="utf-8").splitlines():
            w = ln.split("#", 1)[0].strip()
            if w:
                banned.append(w)
    banned = list(dict.fromkeys(banned))

    total_chapters = 0
    total_chars = 0
    outlineless_vols = False  # 存在无细纲的卷（存量导入场景）

    for v in vol_list:
        vcn = num_to_cn(v)
        o = Outline(v, cfg)
        guard_cfg = prose_guards.load_guard_config(cfg, v)
        ch_status_map = {}
        ch_status_map = prose_guards.load_chapter_status(cfg, v)  # 主文件损坏时同样回退到 .bak，口径与断点续跑一致
        if o.ok and o.chapters:
            expected_chs = sorted(o.chapters.keys())
        else:
            outlineless_vols = True
            scanned = ctx_prose_review.scan_prose_dir(cfg.prose_dir(v))
            expected_chs = sorted(scanned.keys())
            if not expected_chs:
                blockers.append(f"[卷{vcn}] 未找到细纲且正文目录为空")
                continue

        missing = []
        dups = {}
        vol_chapters_data = []
        vol_chars = 0
        vol_blockers = 0

        # 双向对称门（ORPHAN）：细纲缺行/改号导致「正文存在但细纲无对应章」的成品章必须阻塞。
        # 否则下方编译循环只遍历细纲 expected 集合，这些章既不进质检也不进编译，正式版会静默缺章。
        orphan = []
        if o.ok and o.chapters:
            expected_set = set(expected_chs)
            orphan = [c for c in sorted(ctx_prose_review.scan_prose_dir(cfg.prose_dir(v)).keys()) if c not in expected_set]
            for c in orphan:
                blockers.append(f"[卷{vcn} ch{c:03d}] 正文存在但细纲无对应章行（ORPHAN），须补齐细纲或归档成品章后再发布")
                vol_blockers += 1

        for ch in expected_chs:
            found = ctx_prose_review.find_prose_files(cfg, v, ch)
            if not found:
                missing.append(ch)
                blockers.append(f"[卷{vcn} ch{ch:03d}] 缺失正文文件（MISSING）")
                vol_blockers += 1
                continue
            if len(found) > 1:
                dups[str(ch)] = [p.name for p in found]
                blockers.append(f"[卷{vcn} ch{ch:03d}] 重复章号文件（DUPS）：{'、'.join(p.name for p in found)}")
                vol_blockers += 1

            pf = ctx_prose_review.pick_prose_file(found)
            hook = o.chapters[ch]["f"].get("章末钩子", "") if (o.ok and ch in o.chapters) else ""
            ch_title_fallback = o.chapters[ch]["name"] if (o.ok and ch in o.chapters) else ""
            res = check_prose.check_file(pf, banned, hook, cfg, min_c, max_c, enforce_chars=enforce_chars)
            if not res["ok"]:
                for err in res["errors"]:
                    blockers.append(f"[卷{vcn} ch{ch:03d}] {err}（{pf.name}）")
                    vol_blockers += 1

            raw_text = read_text(pf)
            for emb_ln, emb_title in detect_embedded_chapter_headings(raw_text):
                blockers.append(
                    f"[卷{vcn} ch{ch:03d} 疑似合并双章] 正文第 {emb_ln} 行出现章节标题「{emb_title[:40]}」（{pf.name}），请核查是否两章误合并"
                )
                vol_blockers += 1
            # 用本次已读入的原文派生指纹条目：body 与 load_manuscript_chapters 项目模式同走
            # manuscript_qc._clean_body_lines，保证与 compute_manuscript_fingerprint(cfg, vol_list=…)
            # 逐字节一致（契约：两处 body 派生保持同步），从而消除发布门控的第三次读盘。
            _fp_lines, _fp_paras = manuscript_qc._clean_body_lines(raw_text)
            fp_chapters.append({
                "volume": v,
                "chapter": ch,
                "file": pf.name,
                "body": "\n".join(_fp_paras),
                "chars": manuscript_qc._cjk_char_count(_fp_paras),
            })
            raw_lines = raw_text.split("\n")
            g_issues, _g_lines = prose_guards.run_guards(raw_lines, ch, guard_cfg)
            if g_issues:
                for gi in g_issues:
                    blockers.append(f"[卷{vcn} ch{ch:03d} 守卫] {gi}")
                    vol_blockers += 1

            st_rec = ch_status_map.get(str(ch))
            if isinstance(st_rec, dict):
                st_stage = str(st_rec.get("stage") or "")
                # 门控判据：写入方 prose_guards.save_chapter_status 落盘的键是 gate_ok；旧键 gate_passed 仅向后兼容
                st_gate = bool(st_rec.get("gate_ok", st_rec.get("gate_passed", True)))
                if st_stage in ("drafted", "warning") or not st_gate:
                    blockers.append(
                        f"[卷{vcn} ch{ch:03d} 质检未完结] 章节终态为「{st_stage or '未定稿'}」（gate_ok={st_gate}），须完成门控与审稿后再发布"
                    )
                    vol_blockers += 1

            title, paras, chars = _clean_chapter_for_release(raw_text, ch, ch_title_fallback)
            vol_chars += chars
            total_chars += chars
            total_chapters += 1
            vol_chapters_data.append(dict(chapter=ch, title=title, paras=paras, chars=chars, file=pf.name))

        volumes_report.append(dict(
            volume=v,
            volume_cn=vcn,
            expected=len(expected_chs),
            present=len(vol_chapters_data),
            missing=missing,
            orphan=orphan,
            dups=dups,
            chars=vol_chars,
            blockers=vol_blockers,
        ))
        collected_volumes.append(dict(volume=v, volume_cn=vcn, chapters=vol_chapters_data))

    # 2. v2 Event-Sourced World Kernel full-timeline invariant verification (0-Token, optional when ledger exists)
    if wk.has_world_ledger(cfg):
        conn, w_violations, _ = wk.materialize(cfg)
        conn.close()
        for wv in w_violations:
            blockers.append(f"[世界内核不变量] {wv}")

    # 3. v2.2 完本全书深度 0-Token 扫雷摘要（形近漂移/口头禅热力图/POV/Tell-Don't-Show/字数离群/人物蒸发/黄金10%队列）
    sweep_summary = {}
    if total_chapters > 0:
        vol_spec_str = ",".join(str(v) for v in vol_list)
        sw = manuscript_qc.sweep_manuscript(cfg, volumes=vol_spec_str, write_reports=True)
        typo_blockers = (sw.get("micro_signals") or {}).get("typography_blockers") or []
        seq_jumps = (sw.get("sequence") or {}).get("sequence_jumps") or []
        sweep_summary = {
            "recommended_qc_mode": sw["recommended_qc_mode"],
            "report_md": sw.get("report_md", ""),
            "entity_drift_count": len(sw["entity_drift"]),
            "tic_hot_chapters": sw["tic_heatmap"]["hot_chapter_count"],
            "pov_drift_count": sw["micro_signals"]["pov_drift_count"],
            "tell_dont_show_count": sw["micro_signals"]["tell_dont_show_count"],
            "typography_blocker_count": sw["micro_signals"].get("typography_blocker_count", len(typo_blockers)),
            "sequence_jump_count": len(seq_jumps),
            "length_outliers": len(sw["length"]["statistical_outliers"]),
            "total_platform_chars": (sw["length"].get("stats") or {}).get("total_platform_chars", 0),
            "platform_under_min_count": (sw["length"].get("stats") or {}).get("platform_under_min_count", 0),
            "character_evaporation_count": len(sw["character_evaporation"]),
            "golden_10_chapters": sw["golden_10"]["golden_count"],
            "filler_suspect_count": sw["golden_10"]["filler_suspect_count"],
        }
        for tb in typo_blockers:
            tb_v = num_to_cn(int(tb.get("volume", 1)))
            tb_ch = int(tb.get("chapter", 0))
            blockers.append(
                f"[排版标点硬伤] 卷{tb_v} ch{tb_ch:03d}（{tb.get('file', '')}）{tb.get('message', tb.get('code', ''))}"
            )
        for sj in seq_jumps:
            sj_v = num_to_cn(int(sj.get("volume", 1)))
            blockers.append(
                f"[章号跳号断层] 卷{sj_v} ch{int(sj.get('after', 0)):03d}→ch{int(sj.get('before', 0)):03d} "
                f"缺失 {int(sj.get('missing_count', 0))} 章（无细纲卷缺章）"
            )
        for d in sw["entity_drift"][:12]:
            warnings.append(f"[形近漂移嫌疑] {d['canonical']}({d['canonical_count']}次) ↔ {d['suspect']}({d['suspect_count']}次｜{d['kind']})")
        for ev in sw["character_evaporation"][:8]:
            warnings.append(f"[人物蒸发预警] {ev['name']} 前中期出场 {ev['chapter_count']} 章，末尾 {ev['silent_tail_pct']}% 消失（末见 {ev['last_seen']}）")
        for o_item in sw["length"]["statistical_outliers"][:8]:
            warnings.append(f"[字数离群] 卷{o_item['volume']} ch{o_item['chapter']} {o_item['chars']} 字（全书中位 {o_item['median']}｜{o_item['kind']}）")
        if sw["micro_signals"]["pov_drift_count"]:
            warnings.append(f"[POV 偏移嫌疑] 共 {sw['micro_signals']['pov_drift_count']} 处，详见 {sw.get('report_md', 'manuscript-sweep.md')}")
        if sw["micro_signals"]["tell_dont_show_count"]:
            warnings.append(f"[抽象情绪过度解释] 共 {sw['micro_signals']['tell_dont_show_count']} 处，详见 {sw.get('report_md', 'manuscript-sweep.md')}")
        if sw["tic_heatmap"]["hot_chapter_count"]:
            warnings.append(f"[单章口头禅热力] 共 {sw['tic_heatmap']['hot_chapter_count']} 章命中阈值，详见 {sw.get('report_md', 'manuscript-sweep.md')}")

    # 4. 完本深度质检签章与全书正文 SHA-256 指纹强门控（杜绝“质检未结束/过期/仍有 S·A 硬伤就发布正式版”）
    # 指纹复用编译循环已加载的正文内容计算（chapters= 入参），消除第三次读盘导致的
    # 「manifest 指纹与编译产物不一致」TOCTOU 窗口；sweep 的中间重读无法避免，予以保留。
    # 例外：无细纲的存量卷无法从循环侧重建 audit 侧章集合（load_manuscript_chapters 的回退扫描
    # 只认阿拉伯数字章名），此时回退官方函数重读一次，保证与深度质检报告指纹可比。
    if total_chapters <= 0:
        fp_info = {"manuscript_sha256": ""}
    elif outlineless_vols:
        fp_info = manuscript_qc.compute_manuscript_fingerprint(cfg, vol_list=vol_list)
    else:
        fp_info = manuscript_qc.compute_manuscript_fingerprint(cfg, chapters=fp_chapters)
    cur_sha = fp_info.get("manuscript_sha256", "")
    need_deep = bool((cfg.qc or {}).get("require_deep_audit_before_release", True)) if require_deep_qc is None else bool(require_deep_qc)
    if need_deep and total_chapters > 0:
        deep_qc = verify_deep_qc_signoff(cfg, vol_list, cur_sha)
        for db in deep_qc.get("blockers") or []:
            blockers.append(db)
    else:
        deep_qc = {
            "ok": True,
            "required": False,
            "skipped": True,
            "report_path": cfg.rel_posix(cfg.path("reports_dir") / "manuscript-qc-master.json"),
            "status": "skipped",
            "manuscript_sha256": cur_sha,
            "audited_sha256": "",
            "verified_s_count": 0,
            "verified_a_count": 0,
            "blocking_verified_count": 0,
            "blockers": [],
        }

    qc = dict(
        ok=len(blockers) == 0 and total_chapters > 0,
        title=cfg.book.get("title", "未命名长篇"),
        volumes=vol_list,
        total_chapters=total_chapters,
        total_chars=total_chars,
        manuscript_sha256=cur_sha,
        blocker_count=len(blockers),
        warning_count=len(warnings),
        blockers=blockers,
        warnings=warnings,
        volume_stats=volumes_report,
        manuscript_sweep=sweep_summary,
        deep_qc=deep_qc,
    )
    return qc, collected_volumes


def write_qc_reports(cfg, qc):
    rdir = cfg.path("reports_dir")
    rdir.mkdir(parents=True, exist_ok=True)
    json_path = rdir / "final-release-qc.json"
    md_path = rdir / "final-release-qc.md"
    json_path.write_text(json.dumps(qc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

    lines = [
        f"# 《{qc['title']}》完本整体质检与发布放行报告",
        "",
        f"- 放行状态：**{'PASS（允许发布正式版）' if qc['ok'] else 'BLOCKED（存在阻塞项，禁止发布）'}**",
        f"- 覆盖卷次：{qc['volumes']}｜总章数：{qc['total_chapters']}｜总字数：{qc['total_chars']:,}",
        f"- 阻塞项：{qc['blocker_count']} 条｜提示项：{qc['warning_count']} 条",
        "",
        "## 分卷统计",
        "",
        "| 卷 | 规划章 | 实到章 | 缺章 | 细纲缺行(多出章) | 重复章 | 净字数 | 阻塞数 |",
        "| --- | ---: | ---: | --- | --- | --- | ---: | ---: |",
    ]
    for vs in qc["volume_stats"]:
        lines.append(
            f"| 第{vs['volume_cn']}卷 | {vs['expected']} | {vs['present']} | "
            f"{vs['missing'] or '无'} | {vs.get('orphan') or '无'} | {list(vs['dups'].keys()) or '无'} | {vs['chars']:,} | {vs['blockers']} |"
        )
    if qc["blockers"]:
        lines += ["", "## 阻塞项清单（须清零后再发布）", ""]
        for b in qc["blockers"][:80]:
            lines.append(f"- {b}")
    dq = qc.get("deep_qc") or {}
    if dq:
        lines += [
            "",
            "## 完本深度质检签章门控",
            "",
            f"- 签章状态：**{dq.get('status', 'unknown')}**｜是否必需：`{dq.get('required', True)}`｜是否通过：`{dq.get('ok', False)}`",
            f"- 正文 SHA-256 指纹：`{(dq.get('manuscript_sha256') or '')[:16]}`｜报告指纹：`{(dq.get('audited_sha256') or '无')[:16]}`",
            f"- 核实成立硬伤：S={dq.get('verified_s_count', 0)} / A={dq.get('verified_a_count', 0)}｜阻断项={dq.get('blocking_verified_count', 0)}",
        ]
    sw = qc.get("manuscript_sweep") or {}
    if sw:
        lines += [
            "",
            "## 完本全书深度 0-Token 体检摘要（提示层，不阻塞发布）",
            "",
            f"- 推荐深审模式：`{sw.get('recommended_qc_mode', '')}`｜完整扫雷报告：`{sw.get('report_md', '')}`",
            f"- 人名形近漂移：{sw.get('entity_drift_count', 0)} 组｜人物蒸发预警：{sw.get('character_evaporation_count', 0)} 人｜字数离群：{sw.get('length_outliers', 0)} 章",
            f"- POV 偏移嫌疑：{sw.get('pov_drift_count', 0)} 处｜抽象情绪过度解释：{sw.get('tell_dont_show_count', 0)} 处｜单章口头禅热力：{sw.get('tic_hot_chapters', 0)} 章",
            f"- 二八分层黄金 10% 精修队列：{sw.get('golden_10_chapters', 0)} 章｜低密度灌水嫌疑：{sw.get('filler_suspect_count', 0)} 章",
        ]
    if qc.get("warnings"):
        lines += ["", "## 提示项清单（供精修与主编审读参考）", ""]
        for w in qc["warnings"][:60]:
            lines.append(f"- {w}")
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return md_path, json_path


def _build_epub3(epub_path: Path, book_title: str, version: str, now_iso: str, collected: list, total_chapters: int, total_chars: int):
    """纯 Python 标准库零依赖编译 EPUB 3 电子书（支持微信读书/Kindle/Apple Books 直接打开）。"""
    book_id = f"urn:uuid:novel-forge-{hashlib.sha256((book_title + version).encode('utf-8')).hexdigest()[:24]}"
    esc_title = html.escape(book_title)

    container_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
        '  <rootfiles>\n'
        '    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>\n'
        '  </rootfiles>\n'
        '</container>\n'
    )
    css = (
        'body { font-family: "Songti SC", "SimSun", serif; line-height: 1.85; margin: 1.2em; color: #1f2328; }\n'
        'h1, h2 { font-weight: 700; margin: 1.2em 0 0.8em; }\n'
        'p { text-indent: 2em; margin: 0.55em 0; }\n'
        '.meta { text-indent: 0; color: #57606a; font-size: 0.9em; }\n'
    )
    cover_xhtml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE html>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="zh-CN">\n'
        f'<head><title>{esc_title}</title><link rel="stylesheet" type="text/css" href="style.css"/></head>\n'
        '<body>\n'
        f'  <h1>{esc_title}</h1>\n'
        f'  <p class="meta">版本：{html.escape(version)} ｜ 总章数：{total_chapters} ｜ 总字数：{total_chars:,}</p>\n'
        f'  <p class="meta">发布时间：{html.escape(now_iso)}</p>\n'
        '</body></html>\n'
    )

    manifest_items = [
        '    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
        '    <item id="css" href="style.css" media-type="text/css"/>',
        '    <item id="cover" href="cover.xhtml" media-type="application/xhtml+xml"/>',
    ]
    spine_items = ['    <itemref idref="cover"/>']
    nav_lis = []
    chap_files = []
    seq = 0
    for vol in collected:
        vol_label = f"第{vol['volume_cn']}卷"
        vol_sub = []
        for c in vol["chapters"]:
            seq += 1
            cid = f"ch{seq:04d}"
            fname = f"{cid}.xhtml"
            manifest_items.append(f'    <item id="{cid}" href="{fname}" media-type="application/xhtml+xml"/>')
            spine_items.append(f'    <itemref idref="{cid}"/>')
            esc_ct = html.escape(c["title"])
            vol_sub.append(f'        <li><a href="{fname}">{esc_ct}</a></li>')
            p_tags = "\n".join(f"  <p>{html.escape(p)}</p>" for p in c["paras"])
            xhtml = (
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<!DOCTYPE html>\n'
                '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="zh-CN">\n'
                f'<head><title>{esc_ct}</title><link rel="stylesheet" type="text/css" href="style.css"/></head>\n'
                '<body>\n'
                f'  <h2>{esc_ct}</h2>\n'
                f'{p_tags}\n'
                '</body></html>\n'
            )
            chap_files.append((f"OEBPS/{fname}", xhtml))
        if vol_sub:
            first_href = f"ch{seq - len(vol_sub) + 1:04d}.xhtml"
            nav_lis.append(
                f'      <li><a href="{first_href}">{html.escape(vol_label)}</a>\n'
                f'        <ol>\n' + "\n".join(vol_sub) + '\n        </ol>\n      </li>'
            )

    nav_xhtml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE html>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="zh-CN">\n'
        f'<head><title>目录 - {esc_title}</title><link rel="stylesheet" type="text/css" href="style.css"/></head>\n'
        '<body>\n'
        '  <nav epub:type="toc" id="toc">\n'
        '    <h1>目录</h1>\n'
        '    <ol>\n' + "\n".join(nav_lis) + '\n    </ol>\n'
        '  </nav>\n'
        '</body></html>\n'
    )
    content_opf = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid">\n'
        '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        f'    <dc:identifier id="bookid">{book_id}</dc:identifier>\n'
        f'    <dc:title>{esc_title}</dc:title>\n'
        '    <dc:language>zh-CN</dc:language>\n'
        f'    <meta property="dcterms:modified">{now_iso}</meta>\n'
        '  </metadata>\n'
        '  <manifest>\n' + "\n".join(manifest_items) + '\n  </manifest>\n'
        '  <spine>\n' + "\n".join(spine_items) + '\n  </spine>\n'
        '</package>\n'
    )

    with zipfile.ZipFile(epub_path, "w") as zf:
        # EPUB 3 spec: mimetype MUST be first entry and stored uncompressed
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", container_xml, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/style.css", css, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/cover.xhtml", cover_xhtml, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/nav.xhtml", nav_xhtml, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/content.opf", content_opf, compress_type=zipfile.ZIP_DEFLATED)
        for path_in_zip, content in chap_files:
            zf.writestr(path_in_zip, content, compress_type=zipfile.ZIP_DEFLATED)


def _is_txt_heading(para: str) -> bool:
    """判断段落是否已是卷标或章节标题行（用于移动端紧凑 TXT 排版跳过首行缩进）。"""
    s = para.strip()
    if not s:
        return False
    if manuscript_qc.VOL_HEAD_RE.match(s):
        return True
    m = manuscript_qc.CHAPTER_HEAD_RE.match(s)
    if m and manuscript_qc.looks_like_chapter_head(s, m):
        return True
    return False


def _format_txt_para(para: str, txt_indent: bool = False) -> str:
    """移动端紧凑 TXT 段落格式化：开启时为非标题且未缩进的正文段首加两个全角空格。"""
    if not txt_indent or not para:
        return para
    if para.startswith(("\u3000", "  ", "\t")) or _is_txt_heading(para):
        return para
    return "\u3000\u3000" + para


def _export_split_chapters(split_dir: Path, collected: list, txt_indent: bool = False) -> dict:
    """按卷分文件夹导出单章纯文本文件（release/分章正文/第X卷/第NNNN章_章名.txt），便于逐章投稿与归档。"""
    if split_dir.exists():
        shutil.rmtree(split_dir)
    split_dir.mkdir(parents=True, exist_ok=True)
    all_chs = [int(c.get("chapter", 0)) for vol in collected for c in vol.get("chapters", [])]
    pad = max(3, len(str(max(all_chs)))) if all_chs else 3
    total_written = 0
    vol_counts = {}
    for vol in collected:
        vname = f"第{vol['volume_cn']}卷"
        vdir = split_dir / vname
        vdir.mkdir(parents=True, exist_ok=True)
        vcnt = 0
        for c in vol.get("chapters", []):
            ch_num = int(c.get("chapter", 0))
            raw_title = str(c.get("title") or "").strip()
            # Strip leading "第N章" prefix so filename is "第0001章_章名.txt" without duplication
            suffix = re.sub(r"^第\s*[〇零一二三四五六七八九十百千万两\d]+\s*[章回节]\s*[:：\-—._]?\s*", "", raw_title).strip()
            safe_suffix = _safe_filename(suffix)[:60].strip(" _.") if suffix else ""
            fname = f"第{ch_num:0{pad}d}章_{safe_suffix}.txt" if safe_suffix else f"第{ch_num:0{pad}d}章.txt"
            if txt_indent:
                lines = [raw_title] + [_format_txt_para(p, True) for p in c.get("paras", [])]
            else:
                lines = [raw_title, ""]
                for p in c.get("paras", []):
                    lines += [p, ""]
            (vdir / fname).write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8", newline="\n")
            vcnt += 1
            total_written += 1
        vol_counts[vname] = vcnt
    return {"chapters": total_written, "volumes": len(collected), "volume_counts": vol_counts}


def publish_book(cfg, vol_list, check_only=False, force=False, version="v1.0.0", skip_deep_qc=False, txt_indent=False):
    require_deep = False if skip_deep_qc else None
    qc, collected = run_final_qc(cfg, vol_list, require_deep_qc=require_deep)
    qc_md, qc_json = write_qc_reports(cfg, qc)

    if check_only:
        return dict(
            published=False,
            check_only=True,
            qc_passed=qc["ok"],
            blocker_count=qc["blocker_count"],
            total_chapters=qc["total_chapters"],
            total_chars=qc["total_chars"],
            manuscript_sha256=qc.get("manuscript_sha256", ""),
            deep_qc=qc.get("deep_qc") or {},
            qc_report=cfg.rel_posix(qc_md),
            qc_json=cfg.rel_posix(qc_json),
            blockers=qc["blockers"][:30],
        )

    if not qc["ok"] and not force:
        return dict(
            published=False,
            check_only=False,
            qc_passed=False,
            blocker_count=qc["blocker_count"],
            total_chapters=qc["total_chapters"],
            total_chars=qc["total_chars"],
            manuscript_sha256=qc.get("manuscript_sha256", ""),
            deep_qc=qc.get("deep_qc") or {},
            qc_report=cfg.rel_posix(qc_md),
            qc_json=cfg.rel_posix(qc_json),
            blockers=qc["blockers"][:30],
            message="完本质检未结束或存在未清零阻塞项，已硬阻断正式版发布（请先完成质检并清零阻塞项，或显式 --skip-deep-qc / --force）。",
        )

    rel_dir = cfg.path("release_dir") if "release_dir" in cfg.paths else (cfg.root / "release")
    rel_dir.mkdir(parents=True, exist_ok=True)
    book_title = cfg.book.get("title", "未命名长篇")
    safe_title = _safe_filename(book_title)
    now_iso = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # 子集发布（vol_list 非全卷）时产物名追加卷范围后缀，避免子集发布静默覆盖全本产物；全集发布保持原文件名
    full_vols = list(range(1, int(cfg.volume_count()) + 1))
    vol_tag = f"_v{_compress_vol_ranges(vol_list)}" if vol_list and sorted(set(int(x) for x in vol_list)) != full_vols else ""

    md_path = rel_dir / f"{safe_title}_正式版{vol_tag}.md"
    txt_path = rel_dir / f"{safe_title}_正式版{vol_tag}.txt"
    epub_path = rel_dir / f"{safe_title}_正式版{vol_tag}.epub"
    split_dir = rel_dir / ("分章正文" if not vol_tag else f"分章正文{vol_tag}")
    manifest_path = rel_dir / ("release-manifest.json" if not vol_tag else f"release-manifest{vol_tag}.json")

    # Build Markdown release
    md_lines = [
        f"# 《{book_title}》",
        "",
        f"> 版本：{version}｜总卷数：{len(collected)}｜总章数：{qc['total_chapters']}｜总字数：{qc['total_chars']:,}｜发布时间：{now_iso}",
        "",
        "## 目录",
        "",
    ]
    for vol in collected:
        md_lines.append(f"- **第{vol['volume_cn']}卷**（共 {len(vol['chapters'])} 章）")
        for c in vol["chapters"]:
            md_lines.append(f"  - {c['title']}")
    md_lines.append("")

    # Build clean TXT release (platform-ready)
    txt_lines = [
        f"《{book_title}》",
        f"版本：{version}  总章数：{qc['total_chapters']}  总字数：{qc['total_chars']:,}",
        "=" * 40,
        "",
    ]

    for vol in collected:
        md_lines += [f"## 第{vol['volume_cn']}卷", ""]
        txt_lines += [f"=== 第{vol['volume_cn']}卷 ===", ""]
        for c in vol["chapters"]:
            md_lines += [f"### {c['title']}", ""]
            for p in c["paras"]:
                md_lines += [p, ""]
            if txt_indent:
                txt_lines.append(c["title"])
                for p in c["paras"]:
                    txt_lines.append(_format_txt_para(p, True))
                txt_lines.append("")
            else:
                txt_lines += [c["title"], ""]
                for p in c["paras"]:
                    txt_lines += [p, ""]
                txt_lines.append("")

    md_path.write_text("\n".join(md_lines).rstrip() + "\n", encoding="utf-8", newline="\n")
    txt_path.write_text("\n".join(txt_lines).rstrip() + "\n", encoding="utf-8", newline="\n")
    _build_epub3(epub_path, book_title, version, now_iso, collected, qc["total_chapters"], qc["total_chars"])
    split_info = _export_split_chapters(split_dir, collected, txt_indent=txt_indent)

    artifacts = {
        "markdown": {"path": cfg.rel_posix(md_path), "bytes": md_path.stat().st_size, "sha256": _sha256_file(md_path)},
        "txt": {"path": cfg.rel_posix(txt_path), "bytes": txt_path.stat().st_size, "sha256": _sha256_file(txt_path), "txt_indent": bool(txt_indent)},
        "epub": {"path": cfg.rel_posix(epub_path), "bytes": epub_path.stat().st_size, "sha256": _sha256_file(epub_path)},
        "split_chapters": {
            "path": cfg.rel_posix(split_dir),
            "volumes": split_info["volumes"],
            "chapters": split_info["chapters"],
            "volume_counts": split_info["volume_counts"],
        },
        "qc_report": {"path": cfg.rel_posix(qc_md), "sha256": _sha256_file(qc_md)},
    }
    wiki_rel = None
    if wk.has_world_ledger(cfg):
        wiki_res = living_artifacts.build_antispoiler_wiki(cfg)
        wiki_p = cfg.root / wiki_res["path"]
        wiki_rel = wiki_res["path"]
        artifacts["antispoiler_wiki"] = {"path": wiki_rel, "bytes": wiki_p.stat().st_size, "sha256": _sha256_file(wiki_p)}

    manifest = dict(
        title=book_title,
        version=version,
        published_at=now_iso,
        qc_passed=qc["ok"],
        forced=bool(force and not qc["ok"]),
        manuscript_sha256=qc.get("manuscript_sha256", ""),
        deep_qc=qc.get("deep_qc") or {},
        total_volumes=len(collected),
        total_chapters=qc["total_chapters"],
        total_chars=qc["total_chars"],
        volume_stats=qc["volume_stats"],
        artifacts=artifacts,
    )
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

    out_res = dict(
        published=True,
        check_only=False,
        qc_passed=qc["ok"],
        forced=bool(force and not qc["ok"]),
        version=version,
        total_chapters=qc["total_chapters"],
        total_chars=qc["total_chars"],
        markdown=cfg.rel_posix(md_path),
        txt=cfg.rel_posix(txt_path),
        epub=cfg.rel_posix(epub_path),
        split_chapters=cfg.rel_posix(split_dir),
        manifest=cfg.rel_posix(manifest_path),
        qc_report=cfg.rel_posix(qc_md),
    )
    if wiki_rel:
        out_res["wiki"] = wiki_rel
    return out_res


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Novel Forge 完本整体质检与正式版发布引擎")
    ap.add_argument("--project", default=None)
    ap.add_argument("--volumes", default=None, help="卷范围，如 1-3（默认全卷）")
    ap.add_argument("--version", default="v1.0.0", help="发布版本号，默认 v1.0.0")
    ap.add_argument("--check-only", action="store_true", help="仅运行完本整体质检，不输出正式版文件")
    ap.add_argument("--skip-deep-qc", action="store_true", help="显式跳过深度质检签章校验（仅做 0-Token 机械门检查，默认必须先完成 manuscript_audit）")
    ap.add_argument("--force", action="store_true", help="即使存在质检阻塞项仍强制发布正式版")
    ap.add_argument("--txt-indent", action="store_true", help="TXT 导出启用移动端紧凑排版（段落间单换行无多余空行，正文段首加两个全角空格）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    cfg = load_config(a.project)
    vol_spec = a.volumes or f"1-{cfg.volume_count()}"
    try:
        vol_list = expand_volume_spec(vol_spec, max_vol=999)
    except ValueError as e:  # 反向区间等参数错误：不静默当成空集
        if a.json:
            print(json.dumps({"ok": False, "published": False, "error": str(e)}, ensure_ascii=False))
        else:
            print(str(e), file=sys.stderr)
        sys.exit(2)
    res = publish_book(
        cfg,
        vol_list,
        check_only=a.check_only,
        force=a.force,
        version=a.version,
        skip_deep_qc=a.skip_deep_qc,
        txt_indent=a.txt_indent,
    )

    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        if a.check_only:
            print("完本整体质检：%s（%d 章，%d 字，阻塞 %d 条）→ %s" % (
                "通过" if res["qc_passed"] else "未通过",
                res["total_chapters"], res["total_chars"], res["blocker_count"], res["qc_report"]))
        elif res["published"]:
            print("正式版发布成功（%s｜%d 章｜%d 字）：\n  MD  : %s\n  TXT : %s\n  EPUB: %s\n  清单: %s" % (
                res["version"], res["total_chapters"], res["total_chars"],
                res["markdown"], res["txt"], res["epub"], res["manifest"]))
        else:
            print("正式版发布被阻断（阻塞 %d 条）→ 详见 %s" % (res["blocker_count"], res["qc_report"]))
            for b in res.get("blockers", [])[:15]:
                print("  ✗ " + b)
    ok = res["qc_passed"] if a.check_only else res["published"]
    sys.exit(0 if ok else 2)


if __name__ == "__main__":
    main()
