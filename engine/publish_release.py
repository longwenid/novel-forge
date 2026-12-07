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


def _clean_chapter_for_release(raw_text: str, ch_num: int, fallback_title: str):
    """清洗单章正文用于正式版发布：剥离 END_STATE、HTML 注释，提取标题与干净段落。"""
    text = prose_guards.END_STATE_BLOCK_RE.sub("", raw_text.replace("\r\n", "\n")).strip()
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


def run_final_qc(cfg, vol_list):
    """执行完本全书 0-Token 整体质检，返回结构化报告与待发布章节数据。"""
    blockers = []
    warnings = []
    volumes_report = []
    collected_volumes = []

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

    for v in vol_list:
        vcn = num_to_cn(v)
        o = Outline(v, cfg)
        guard_cfg = prose_guards.load_guard_config(cfg, v)
        if o.ok and o.chapters:
            expected_chs = sorted(o.chapters.keys())
        else:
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

            pf = found[0]
            hook = o.chapters[ch]["f"].get("章末钩子", "") if (o.ok and ch in o.chapters) else ""
            ch_title_fallback = o.chapters[ch]["name"] if (o.ok and ch in o.chapters) else ""
            res = check_prose.check_file(pf, banned, hook, cfg, min_c, max_c, enforce_chars=enforce_chars)
            if not res["ok"]:
                for err in res["errors"]:
                    blockers.append(f"[卷{vcn} ch{ch:03d}] {err}（{pf.name}）")
                    vol_blockers += 1

            raw_text = read_text(pf)
            raw_lines = raw_text.split("\n")
            g_issues, _g_lines = prose_guards.run_guards(raw_lines, ch, guard_cfg)
            if g_issues:
                for gi in g_issues:
                    blockers.append(f"[卷{vcn} ch{ch:03d} 守卫] {gi}")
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
        sweep_summary = {
            "recommended_qc_mode": sw["recommended_qc_mode"],
            "report_md": sw.get("report_md", ""),
            "entity_drift_count": len(sw["entity_drift"]),
            "tic_hot_chapters": sw["tic_heatmap"]["hot_chapter_count"],
            "pov_drift_count": sw["micro_signals"]["pov_drift_count"],
            "tell_dont_show_count": sw["micro_signals"]["tell_dont_show_count"],
            "length_outliers": len(sw["length"]["statistical_outliers"]),
            "character_evaporation_count": len(sw["character_evaporation"]),
            "golden_10_chapters": sw["golden_10"]["golden_count"],
            "filler_suspect_count": sw["golden_10"]["filler_suspect_count"],
        }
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

    qc = dict(
        ok=len(blockers) == 0 and total_chapters > 0,
        title=cfg.book.get("title", "未命名长篇"),
        volumes=vol_list,
        total_chapters=total_chapters,
        total_chars=total_chars,
        blocker_count=len(blockers),
        warning_count=len(warnings),
        blockers=blockers,
        warnings=warnings,
        volume_stats=volumes_report,
        manuscript_sweep=sweep_summary,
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
        "| 卷 | 规划章 | 实到章 | 缺章 | 重复章 | 净字数 | 阻塞数 |",
        "| --- | ---: | ---: | --- | --- | ---: | ---: |",
    ]
    for vs in qc["volume_stats"]:
        lines.append(
            f"| 第{vs['volume_cn']}卷 | {vs['expected']} | {vs['present']} | "
            f"{vs['missing'] or '无'} | {list(vs['dups'].keys()) or '无'} | {vs['chars']:,} | {vs['blockers']} |"
        )
    if qc["blockers"]:
        lines += ["", "## 阻塞项清单（须清零后再发布）", ""]
        for b in qc["blockers"][:80]:
            lines.append(f"- {b}")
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


def publish_book(cfg, vol_list, check_only=False, force=False, version="v1.0.0"):
    qc, collected = run_final_qc(cfg, vol_list)
    qc_md, qc_json = write_qc_reports(cfg, qc)

    if check_only:
        return dict(
            published=False,
            check_only=True,
            qc_passed=qc["ok"],
            blocker_count=qc["blocker_count"],
            total_chapters=qc["total_chapters"],
            total_chars=qc["total_chars"],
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
            qc_report=cfg.rel_posix(qc_md),
            qc_json=cfg.rel_posix(qc_json),
            blockers=qc["blockers"][:30],
            message="完本整体质检未通过，已阻断正式版发布（清零阻塞项后重试，或显式 --force）。",
        )

    rel_dir = cfg.path("release_dir") if "release_dir" in cfg.paths else (cfg.root / "release")
    rel_dir.mkdir(parents=True, exist_ok=True)
    book_title = cfg.book.get("title", "未命名长篇")
    safe_title = _safe_filename(book_title)
    now_iso = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    md_path = rel_dir / f"{safe_title}_正式版.md"
    txt_path = rel_dir / f"{safe_title}_正式版.txt"
    epub_path = rel_dir / f"{safe_title}_正式版.epub"
    manifest_path = rel_dir / "release-manifest.json"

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
            txt_lines += [c["title"], ""]
            for p in c["paras"]:
                txt_lines += [p, ""]
            txt_lines.append("")

    md_path.write_text("\n".join(md_lines).rstrip() + "\n", encoding="utf-8", newline="\n")
    txt_path.write_text("\n".join(txt_lines).rstrip() + "\n", encoding="utf-8", newline="\n")
    _build_epub3(epub_path, book_title, version, now_iso, collected, qc["total_chapters"], qc["total_chars"])

    artifacts = {
        "markdown": {"path": cfg.rel_posix(md_path), "bytes": md_path.stat().st_size, "sha256": _sha256_file(md_path)},
        "txt": {"path": cfg.rel_posix(txt_path), "bytes": txt_path.stat().st_size, "sha256": _sha256_file(txt_path)},
        "epub": {"path": cfg.rel_posix(epub_path), "bytes": epub_path.stat().st_size, "sha256": _sha256_file(epub_path)},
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
    ap.add_argument("--force", action="store_true", help="即使存在质检阻塞项仍强制发布正式版")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    cfg = load_config(a.project)
    vol_spec = a.volumes or f"1-{cfg.volume_count()}"
    vol_list = expand_volume_spec(vol_spec, max_vol=999)
    res = publish_book(cfg, vol_list, check_only=a.check_only, force=a.force, version=a.version)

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
