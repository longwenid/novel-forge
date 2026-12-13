# -*- coding: utf-8 -*-
"""Novel Forge 存量完本接入、纯净导出与外部平台导出稿核对工具（0-Token，全题材中性）。

提供三项零模型额度能力：
1. import_prose：将已有散章目录或单文件全本 .txt/.md 按卷映射入 prose/第{vol_cn}卷/，并可选自动校准字数门；
2. sync_export：将 prose/ 同步导出为纯净分章 TXT、分卷 TXT 与全本合并 TXT（无 Markdown 标记）；
3. diff_platform_export：将外部平台导出的全本 .txt 与本地 prose/ 逐章核对（排查漏替换、错章、标题漏改、粘重段落），
   并支持基于 git diff <base> HEAD 生成真实磁盘路径的平台草稿箱替换表。
"""
import json
import re
import subprocess
from pathlib import Path

from config_loader import cn_to_num, num_to_cn
import ctx_prose_review
import manuscript_qc as mqc
import publish_release


CH_LINE_RE = re.compile(
    r"^\s*(?:#{1,3}\s*)?第\s*([〇零一二三四五六七八九十百千万两\d]+)\s*[章回节](?:\s*[:：\-—._]?\s*(.*))?$"
)
VOL_LINE_RE = re.compile(
    r"^\s*(?:#{1,2}\s*|={2,}\s*)?第\s*([〇零一二三四五六七八九十百\d]+)\s*卷(?:\s*[:：\-—]?\s*(.*?))?(?:\s*={2,})?$"
)
# 章头哨兵的历史常量（保留给外部引用）；实际判定见 manuscript_qc.looks_like_chapter_head：
# 带标点的真章名（「难道是他？」）是章头，「第三节车厢挤满了人，…」这类叙述句不是。
CH_HEAD_MAX_LEN = 40
SENT_END_CHARS = "。！？…；"
# 分章 TXT 导出根目录统一默认 export/；cfg.paths 配置了 export_dir 键时两处（sync_export 与
# platform-diff 替换表）都以配置为准。
DEFAULT_EXPORT_DIR = "export"


def _export_root(cfg) -> str:
    """分章 TXT 相关导出/链接的统一根目录：优先 cfg.paths.export_dir，默认 export/。"""
    return str(((getattr(cfg, "paths", None) or {}).get("export_dir")) or DEFAULT_EXPORT_DIR)


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _volume_ranges(cfg) -> list:
    """根据 novel.config.json 的 volume_count 与 volume_chapters 计算各卷全局章号区间 [(vol, vcn, lo, hi)]。"""
    vcount = int((cfg.book or {}).get("volume_count", 1))
    vmap = (cfg.book or {}).get("volume_chapters") or {}
    default_per = int((cfg.book or {}).get("default_acts_per_volume", 5)) * int(
        (cfg.book or {}).get("default_chapters_per_act", 18)
    )
    ranges = []
    cur = 1
    for v in range(1, vcount + 1):
        cnt = int(vmap.get(str(v), default_per))
        lo = cur
        hi = cur + max(1, cnt) - 1
        ranges.append((v, num_to_cn(v), lo, hi))
        cur = hi + 1
    return ranges


def _sanitize_filename(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', "_", (name or "").strip()).strip("_") or "无题"


def _find_identical(vdir: Path, base: str, content: str):
    """目标卷目录里与 content 逐字相同的章文件名（原名优先，其次编号最小的 _N 副本）；没有则 None。"""
    pat = re.compile(r"^" + re.escape(base) + r"(?:_(\d+))?\.md$")
    try:
        names = [fp.name for fp in vdir.iterdir() if pat.match(fp.name)]
    except OSError:
        return None
    for name in sorted(names, key=lambda n: int(pat.match(n).group(1) or 0)):
        try:
            if (vdir / name).read_text(encoding="utf-8", errors="replace") == content:
                return name
        except OSError:
            continue
    return None


def _export_clean_text(raw: str, ch_num: int = 0, fallback_title: str = "") -> str:
    """prose .md → 分章 TXT 正文：复用 publish_release 清洗逻辑，彻底剥离 END_STATE、HTML 注释与行内 Markdown。"""
    title, paras, _ = publish_release._clean_chapter_for_release(raw, ch_num, fallback_title)
    no_comments = re.sub(r"<!--.*?-->", "", raw.replace("\r\n", "\n"), flags=re.S)
    has_heading = any(ln.strip().startswith("# ") for ln in no_comments.split("\n"))
    parts = ([title] if (has_heading or ch_num > 0 or fallback_title) else []) + paras
    return "\n\n".join(parts).strip() + "\n"


def import_prose(cfg, source: str, calibrate_length: bool = False) -> dict:
    """将已有散章目录或单文件全本 .txt/.md 按卷导入 prose/第{vol_cn}卷/。

    防覆盖约定：目标章文件已存在且内容不同时不覆盖，落盘为带 _N 后缀的新文件（如 第001章_标题_1.md）；
    源内重复章号同样只保留首现原名、后续出现改后缀落盘；每个冲突逐条记入返回报告 warnings。
    """
    loaded = mqc.load_manuscript_chapters(cfg, source=source)
    chapters = list(loaded.get("chapters") or [])
    # 散章目录里同章号的其余文件不静默丢弃：一并交给下面的循环（按「源内重复章号」改名落盘并告警）
    for dup_no in sorted(loaded.get("duplicate_files") or {}, key=lambda x: int(x)):
        for dup_fp in loaded["duplicate_files"][dup_no]:
            chapters.append(mqc._chapter_from_scattered_file(Path(dup_fp), int(dup_no), len(chapters) + 1))
    if not chapters:
        return {"ok": False, "error": f"未在 {source} 中解析到任何章节"}

    ranges = _volume_ranges(cfg)
    imported = 0
    char_counts = []
    warnings = []
    seen_src = {}    # 源内已出现的全局章号 → 首现保留的文件名
    claimed = set()  # 本次运行已占用的 (卷, 文件名)，防止源内重名互相覆盖
    for idx, ch in enumerate(chapters, 1):
        gch = int(ch.get("chapter") or idx)
        # 按全局章号落入对应卷；若超出配置则归入最后一卷
        target_v = ranges[-1][0]
        for v, _, lo, hi in ranges:
            if lo <= gch <= hi:
                target_v = v
                break
        vdir = cfg.prose_dir(target_v)
        vdir.mkdir(parents=True, exist_ok=True)
        raw_title = str(ch.get("title") or f"第{gch}章").strip()
        # 去掉标题前重复的 "第K章"
        short_title = re.sub(r"^第\s*[〇零一二三四五六七八九十百千万两\d]+\s*[章回节]\s*", "", raw_title).strip()
        base = f"第{gch:03d}章_{_sanitize_filename(short_title)}" if short_title else f"第{gch:03d}章"
        header = f"# 第{gch}章 {short_title}".strip()
        body = str(ch.get("body") or "").strip()
        content = header + "\n\n" + body + "\n"

        fname = base + ".md"
        # 目标卷里已有逐字相同的章文件（原名或任一 _N 副本）→ 直接复用：重复导入幂等，不再每次多出一批副本
        same_name = _find_identical(vdir, base, content)
        conflict = ""
        if same_name is None:
            if gch in seen_src:
                # 源内重复章号：首现保留原名，本章改后缀落盘，绝不静默互相覆盖
                conflict = f"源内重复章号 {gch}（保留 {seen_src[gch]}）"
            elif (vdir / fname).exists():
                conflict = f"目标已存在且内容不同（保留 {fname}）"
        if conflict:
            n = 1
            while (vdir / f"{base}_{n}.md").exists() or (target_v, f"{base}_{n}.md") in claimed:
                n += 1
            fname = f"{base}_{n}.md"
            warnings.append(f"章{gch:03d}：{conflict}，本章改名落盘为 {fname}")
        elif same_name:
            # 内容已落盘：视为已导入，复用不重写
            fname = same_name
            seen_src.setdefault(gch, fname)
            claimed.add((target_v, fname))
            imported += 1
            char_counts.append(len(_norm_ws(body)))
            continue
        claimed.add((target_v, fname))
        seen_src.setdefault(gch, fname)
        (vdir / fname).write_text(content, encoding="utf-8", newline="\n")
        imported += 1
        char_counts.append(len(_norm_ws(body)))

    calibrated = None
    if calibrate_length and char_counts:
        cfg_path = cfg.root / "novel.config.json"
        if cfg_path.exists():
            raw_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            st = raw_cfg.setdefault("style", {})
            cur_min = int(st.get("prose_chars_min", 2000))
            cur_max = int(st.get("prose_chars_max", 8000))
            obs_min = min(char_counts)
            obs_max = max(char_counts)
            new_min = min(cur_min, max(800, (obs_min // 100) * 100))
            new_max = max(cur_max, ((obs_max // 500) + 1) * 500)
            if new_min != cur_min or new_max != cur_max:
                st["prose_chars_min"] = new_min
                st["prose_chars_max"] = new_max
                cfg_path.write_text(json.dumps(raw_cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
                calibrated = {"prose_chars_min": new_min, "prose_chars_max": new_max}

    return {
        "ok": True,
        "source": str(source),
        "imported_chapters": imported,
        "min_chars": min(char_counts) if char_counts else 0,
        "max_chars": max(char_counts) if char_counts else 0,
        "conflict_count": len(warnings),
        "warnings": warnings,
        "calibrated_config": calibrated,
    }


def sync_export(cfg, out_dir: str = None, full_name: str = None) -> dict:
    """将 prose/ 同步导出为纯净分章 TXT、分卷 TXT 与全本合并 TXT（剥离 Markdown 标题符）。"""
    # 默认导出根与 platform-diff 替换表保持同一目录（export/分章TXT）；cfg.paths 配置 export_dir 时读配置
    if not out_dir or str(out_dir).strip() in (".", DEFAULT_EXPORT_DIR):
        out_dir = _export_root(cfg)
    out_root = Path(out_dir)
    if not out_root.is_absolute():
        out_root = cfg.root / out_root
    ch_dir = out_root / "分章TXT"
    vol_dir = out_root / "分卷TXT"
    ch_dir.mkdir(parents=True, exist_ok=True)
    vol_dir.mkdir(parents=True, exist_ok=True)

    ranges = _volume_ranges(cfg)
    all_vols = []
    total_chs = 0
    total_chars = 0

    for v, vcn, lo, hi in ranges:
        pdir = cfg.prose_dir(v)
        if not pdir.exists():
            continue
        scanned = ctx_prose_review.scan_prose_dir(pdir)
        if not scanned:
            continue
        vol_chs = []
        for ch_num in sorted(scanned.keys()):
            f = scanned[ch_num]
            clean = _export_clean_text(f.read_text(encoding="utf-8", errors="replace"), ch_num=ch_num)
            (ch_dir / (f.stem + ".txt")).write_text(clean, encoding="utf-8", newline="\n")
            vol_chs.append(clean.strip())
            total_chs += 1
            total_chars += len(_norm_ws(clean))

        vol_body = f"第{vcn}卷\n\n" + "\n\n".join(vol_chs) + "\n"
        (vol_dir / f"{v:02d}-第{vcn}卷_Ch{lo:03d}-{hi:03d}.txt").write_text(
            vol_body, encoding="utf-8", newline="\n"
        )
        all_vols.append(vol_body.strip())

    title_clean = _sanitize_filename(str((cfg.book or {}).get("title") or "全本"))
    fname = full_name or f"全本合并_{title_clean}_{total_chs}章.txt"
    full_path = out_root / fname
    full_path.write_text("\n\n".join(all_vols) + "\n", encoding="utf-8", newline="\n")
    return {
        "ok": True,
        "chapters": total_chs,
        "non_ws_chars": total_chars,
        "output_dir": cfg.rel_posix(out_root),
        "full_txt": cfg.rel_posix(full_path),
    }


def _strip_trailing_vol_heading(body: str) -> str:
    """剔除单文件导出时附着在上一章末尾的下一卷卷标行（避免假阳性正文差异）。"""
    lines = [ln for ln in (body or "").replace("\r\n", "\n").split("\n")]
    while lines and not lines[-1].strip():
        lines.pop()
    if lines and VOL_LINE_RE.match(lines[-1]) and not CH_LINE_RE.match(lines[-1]):
        lines.pop()
    return "\n".join(lines).strip()


def diff_platform_export(cfg, export_file: str = None, git_base: str = None, txt_dir: str = None) -> dict:
    """核对外部平台导出全本 .txt 与本地 prose/，或基于 git diff 生成草稿箱替换表。"""
    result = {"ok": True}

    if export_file:
        ep = Path(export_file)
        if not ep.is_absolute():
            ep = cfg.root / ep
        if not ep.exists():
            return {"ok": False, "error": f"找不到导出文件：{ep}"}

        raw = ep.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
        lines = raw.split("\n")

        # 切分导出稿章节
        ext_chs = []
        cur_no, cur_title, cur_buf, cur_ln = None, "", [], 1
        for idx, ln in enumerate(lines, 1):
            m = CH_LINE_RE.match(ln)
            s_ln = ln.strip()
            if m and mqc.looks_like_chapter_head(ln, m, cur_no):  # 带标点的真章名是章头，「第N节…」叙述行不是
                if cur_no is not None:
                    ext_chs.append((cur_no, cur_title, cur_ln, _strip_trailing_vol_heading("\n".join(cur_buf))))
                num = cn_to_num(m.group(1))
                cur_no = num if num is not None else (len(ext_chs) + 1)
                cur_title = ln.strip()
                cur_buf = []
                cur_ln = idx
            else:
                if cur_no is not None:
                    cur_buf.append(ln)
        if cur_no is not None:
            ext_chs.append((cur_no, cur_title, cur_ln, _strip_trailing_vol_heading("\n".join(cur_buf))))

        # 读取本地 prose/ 映射
        local_loaded = mqc.load_manuscript_chapters(cfg)
        local_map = {}
        for c in local_loaded.get("chapters") or []:
            ch_no = int(c.get("chapter", 0))
            local_map[ch_no] = {
                "title": str(c.get("title") or "").strip(),
                "body_norm": _norm_ws(str(c.get("body") or "")),
                "file": c.get("file", ""),
            }

        seen = {}
        dup_nos, dup_para_chs, diff_titles, diff_bodies = [], [], [], []
        for ch_no, title, ln_no, body in ext_chs:
            if ch_no in seen:
                dup_nos.append({"chapter": ch_no, "first_line": seen[ch_no], "dup_line": ln_no})
            seen[ch_no] = ln_no
            # 章内粘重段落检测
            paras = [p.strip() for p in body.split("\n") if len(p.strip()) >= 30]
            p_set = set()
            for p in paras:
                if p in p_set:
                    dup_para_chs.append({"chapter": ch_no, "title": title, "snippet": p[:40]})
                    break
                p_set.add(p)
            if ch_no in local_map:
                lm = local_map[ch_no]
                if _norm_ws(title) != _norm_ws(lm["title"]):
                    diff_titles.append({"chapter": ch_no, "export_title": title, "local_title": lm["title"]})
                enorm = _norm_ws(body)
                if enorm != lm["body_norm"]:
                    diff_bodies.append({
                        "chapter": ch_no,
                        "title": title,
                        "export_chars": len(enorm),
                        "local_chars": len(lm["body_norm"]),
                        "delta": len(enorm) - len(lm["body_norm"]),
                    })

        missing = sorted(set(local_map.keys()) - set(seen.keys()))
        extra = sorted(set(seen.keys()) - set(local_map.keys()))
        result["export_check"] = {
            "export_file": cfg.rel_posix(ep) if ep.is_relative_to(cfg.root) else str(ep),
            "parsed_chapters": len(ext_chs),
            "local_chapters": len(local_map),
            "missing_in_export": missing,
            "extra_in_export": extra,
            "duplicate_chapter_nos": dup_nos,
            "duplicate_paragraph_chapters": dup_para_chs,
            "title_diffs": diff_titles,
            "body_diffs": diff_bodies,
            "exact_match": (
                not missing and not extra and not dup_nos
                and not dup_para_chs and not diff_titles and not diff_bodies
            ),
        }

    if git_base:
        r = subprocess.run(
            ["git", "-c", "core.quotepath=false", "diff", "--numstat", git_base, "HEAD", "--", "prose/"],
            cwd=str(cfg.root),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if r.returncode != 0:
            result["git_table_error"] = r.stderr.decode("utf-8", "replace").strip()
        else:
            txt_root = Path(txt_dir) if txt_dir else (cfg.root / _export_root(cfg) / "分章TXT")
            if not txt_root.is_absolute():
                txt_root = cfg.root / txt_root
            rows = []
            refreshed = 0  # 因陈旧而被按当前正文重导的分章 TXT 数
            for line in r.stdout.decode("utf-8", "replace").strip().splitlines():
                parts = line.split("\t")
                if len(parts) != 3:
                    continue
                ins, dels, rel = parts
                p = cfg.root / rel
                m = re.search(r"第(\d+)章", p.name)
                ch_no = int(m.group(1)) if m else 0
                cand_txt = txt_root / (p.stem + ".txt")
                link_path = p
                txt_state = "missing"  # 未导出过分章 TXT：回退正文源文件
                if cand_txt.exists():
                    link_path, txt_state = cand_txt, "current"
                    try:
                        want = _export_clean_text(p.read_text(encoding="utf-8", errors="replace")) if p.exists() else None
                        have = cand_txt.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        want = have = None
                    if want is not None and _norm_ws(have) != _norm_ws(want):
                        # 这份 TXT 是修订前的旧稿导出的：按当前正文重导该章。用户会照着替换表去平台草稿箱
                        # 「替换」，贴回去的绝不能是旧稿；写不进去时宁可回退到正文源文件。
                        try:
                            cand_txt.write_text(want, encoding="utf-8", newline="\n")
                            txt_state = "refreshed"
                            refreshed += 1
                        except OSError:
                            link_path, txt_state = p, "stale"
                rows.append({
                    "chapter": ch_no,
                    "prose_file": rel,
                    "link_name": link_path.name,
                    "link_uri": link_path.resolve().as_uri(),
                    "diff": f"+{ins}/-{dels}",
                    "txt_state": txt_state,
                })
            rows.sort(key=lambda x: x["chapter"])
            md_lines = [
                f"# 平台草稿箱替换表（`{git_base}` → `HEAD`｜共 {len(rows)} 章）",
                "",
                "| 序号 | 章号 | 改动行数 | 可直接打开的文件 |",
                "| :---: | :---: | :---: | :--- |",
            ]
            for idx, item in enumerate(rows, 1):
                md_lines.append(
                    f"| {idx} | 第{item['chapter']}章 | `{item['diff']}` | [{item['link_name']}]({item['link_uri']}) |"
                )
            result["git_replacement"] = {
                "git_base": git_base,
                "changed_count": len(rows),
                "stale_txt_refreshed": refreshed,
                "chapters": rows,
                "markdown_table": "\n".join(md_lines) + "\n",
            }
    return result
