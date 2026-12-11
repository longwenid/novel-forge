# -*- coding: utf-8 -*-
"""Novel Forge 零 Token 文风采样、量化校准与漂移检测器（100% 配置驱动）。

取代僵硬的「AI 腔禁词黑名单」，用真实的文体计量指纹 + 试写/标杆校准机制管控文风：
  python style_profiler.py scan <样章...> [--project <DIR>] [--json]
  python style_profiler.py calibrate <样章...> [--project <DIR>] [--apply] [--write-card] [--json]
  python style_profiler.py drift <待检章...> [--project <DIR>] [--json]
"""
import argparse
import glob as _glob
import io
import json
import re
import shutil
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_loader import CONFIG_FILENAME, load_config  # noqa: E402
import prose_guards  # noqa: E402

SENT_RE = re.compile(r"[^。！？…；\n]+[。！？…；]?")
DIALOG_RE = prose_guards.DIALOG_RE  # 对白统计统一口径（弯+直引号都计，与 check_prose 等共用同一正则）
CLEAN_RE = re.compile(r"[，。！？；：、—…「」『』（）“”\"'\s\u3000]")


def _body_paras(text):
    # 先剥离章末 END_STATE 终态块，避免作者回执行混入文体计量样本
    return [l.strip() for l in prose_guards.strip_end_state_lines(text.replace("\r\n", "\n").split("\n")) if l.strip() and not l.startswith(("#", ">", "<!--"))]


def measure_text(text, cfg):
    """单篇文本零 Token 文体计量提取。"""
    paras = _body_paras(text)
    body = "\n".join(paras)
    non_ws = re.sub(r"\s+", "", body)
    chars = len(non_ws)
    if chars == 0:
        return dict(
            chars=0, paras=0, avg_para=0.0, short_para_pct=0.0, over_max_para=0,
            sents=0, avg_sent=0.0, p50_sent=0, p90_sent=0, short_sent_pct=0.0, long_sent_pct=0.0,
            dialog_pct=0.0, avg_dialog_len=0.0, dialog_lines=0,
            de_per_1k=0.0, le_per_1k=0.0, exclam_per_1k=0.0, quest_per_1k=0.0,
            ellipsis_per_1k=0.0, dash_per_1k=0.0, senses={}, top_4grams=[],
        )

    max_para = int((cfg.style.get("metrics") or {}).get("max_para_chars", 300))
    para_lens = [len(re.sub(r"\s+", "", p)) for p in paras]
    short_paras = sum(1 for n in para_lens if n <= 15)
    over_max_para = sum(1 for n in para_lens if n > max_para)

    sents = [re.sub(r"\s+", "", s) for s in SENT_RE.findall(body) if len(re.sub(r"\s+", "", s)) >= 2]
    slens = sorted(len(s) for s in sents)
    n_s = len(slens)
    avg_sent = round(sum(slens) / n_s, 1) if n_s else 0.0
    p50_sent = slens[n_s // 2] if n_s else 0
    p90_sent = slens[min(n_s - 1, int(n_s * 0.9))] if n_s else 0
    short_sent_pct = round(100.0 * sum(1 for n in slens if n <= 12) / n_s, 1) if n_s else 0.0
    long_sent_pct = round(100.0 * sum(1 for n in slens if n > 40) / n_s, 1) if n_s else 0.0

    dlgs = [m.group(1) for m in DIALOG_RE.finditer(body)]
    dlg_chars = sum(len(re.sub(r"\s+", "", d)) for d in dlgs)
    dialog_pct = round(100.0 * dlg_chars / chars, 1)
    avg_dlg_len = round(dlg_chars / len(dlgs), 1) if dlgs else 0.0

    scale = 1000.0 / chars
    de_per_1k = round(non_ws.count("的") * scale, 1)
    le_per_1k = round(non_ws.count("了") * scale, 1)
    exclam_per_1k = round(non_ws.count("！") * scale, 1)
    quest_per_1k = round(non_ws.count("？") * scale, 1)
    # 省略号/破折号按单字符计数再折半：……/—— 各由两个相同字符构成，
    # 旧式 count("……")+count("…")/2 会把成组省略号翻倍双计（count("…") 已全数过一遍）
    ellipsis_per_1k = round(non_ws.count("…") / 2.0 * scale, 1)
    dash_per_1k = round(non_ws.count("—") / 2.0 * scale, 1)

    senses_cfg = cfg.style.get("senses") or {}
    senses = {k: round(sum(non_ws.count(w) for w in ws) * scale, 1) for k, ws in senses_cfg.items()}

    clean = CLEAN_RE.sub("", body)
    grams = Counter(clean[i:i + 4] for i in range(max(0, len(clean) - 3)))
    top_4grams = [(g, c) for g, c in grams.most_common(12) if c >= 3]

    return dict(
        chars=chars,
        paras=len(paras),
        avg_para=round(chars / len(paras), 1),
        short_para_pct=round(100.0 * short_paras / len(paras), 1),
        over_max_para=over_max_para,
        sents=n_s,
        avg_sent=avg_sent,
        p50_sent=p50_sent,
        p90_sent=p90_sent,
        short_sent_pct=short_sent_pct,
        long_sent_pct=long_sent_pct,
        dialog_pct=dialog_pct,
        avg_dialog_len=avg_dlg_len,
        dialog_lines=len(dlgs),
        de_per_1k=de_per_1k,
        le_per_1k=le_per_1k,
        exclam_per_1k=exclam_per_1k,
        quest_per_1k=quest_per_1k,
        ellipsis_per_1k=ellipsis_per_1k,
        dash_per_1k=dash_per_1k,
        senses=senses,
        top_4grams=top_4grams,
    )


def scan_files(paths, cfg):
    per_file = []
    combined = []
    for p in paths:
        txt = io.open(p, encoding="utf-8").read().replace("\r\n", "\n")
        combined.append(txt)
        m = measure_text(txt, cfg)
        m["file"] = Path(p).name
        per_file.append(m)
    agg = measure_text("\n\n".join(combined), cfg)
    agg["files_count"] = len(per_file)
    return agg, per_file


def derive_calibrated_metrics(agg, per_file):
    """由实测样章推算带合理容差的文风量化基线（写回 novel.config.json style.metrics）。"""
    dlgs = [f["dialog_pct"] for f in per_file if f["chars"] > 0]
    d_lo = max(0, int(round(min(dlgs) - 12))) if dlgs else 10
    d_hi = min(85, int(round(max(dlgs) + 15))) if dlgs else 55
    s_avg = agg["avg_sent"] or 18.0
    return {
        "enabled": True,
        "avg_sent_min": max(8, int(round(s_avg - 5))),
        "avg_sent_max": min(42, int(round(s_avg + 6))),
        "dialog_pct_min": d_lo,
        "dialog_pct_max": max(d_lo + 15, d_hi),
        "max_para_chars": max(200, int(round(max(agg["avg_para"] * 3.0, 260)))),
        "de_per_1k_max": max(25, int(round(agg["de_per_1k"] + 12))),
        "le_per_1k_max": max(18, int(round(agg["le_per_1k"] + 10))),
        "exclam_per_1k_max": max(6, int(round(agg["exclam_per_1k"] + 5))),
        "ellipsis_per_1k_max": max(5, int(round(agg["ellipsis_per_1k"] + 5))),
    }


def evaluate_drift(metrics_dict, cfg):
    """按 novel.config.json 的 style.metrics 检查单篇/汇总文风漂移，返回提示条目列表。"""
    target = cfg.style.get("metrics") or {}
    if not target.get("enabled", True) or metrics_dict.get("chars", 0) < 200:
        return []
    alerts = []
    s_min = float(target.get("avg_sent_min", 12))
    s_max = float(target.get("avg_sent_max", 28))
    if metrics_dict["avg_sent"] < s_min:
        alerts.append("均句长 %.1f 字偏碎（基线 %.0f—%.0f）" % (metrics_dict["avg_sent"], s_min, s_max))
    elif metrics_dict["avg_sent"] > s_max:
        alerts.append("均句长 %.1f 字偏长拖沓（基线 %.0f—%.0f）" % (metrics_dict["avg_sent"], s_min, s_max))
    d_min = float(target.get("dialog_pct_min", 10))
    d_max = float(target.get("dialog_pct_max", 55))
    if metrics_dict["dialog_pct"] < d_min:
        alerts.append("对白占比 %.1f%% 偏低（基线 %.0f%%—%.0f%%）" % (metrics_dict["dialog_pct"], d_min, d_max))
    elif metrics_dict["dialog_pct"] > d_max:
        alerts.append("对白占比 %.1f%% 偏高（基线 %.0f%%—%.0f%%）" % (metrics_dict["dialog_pct"], d_min, d_max))
    if metrics_dict["de_per_1k"] > float(target.get("de_per_1k_max", 48)):
        alerts.append("「的」密度 %.1f‰ 偏高（上限 %.0f‰，检查冗余定语/翻译腔）" % (metrics_dict["de_per_1k"], float(target.get("de_per_1k_max", 48))))
    if metrics_dict["le_per_1k"] > float(target.get("le_per_1k_max", 32)):
        alerts.append("「了」密度 %.1f‰ 偏高（上限 %.0f‰，检查流水账叙事）" % (metrics_dict["le_per_1k"], float(target.get("le_per_1k_max", 32))))
    if metrics_dict["exclam_per_1k"] > float(target.get("exclam_per_1k_max", 12)):
        alerts.append("感叹号 %.1f‰ 偏密（上限 %.0f‰，防止情绪过载）" % (metrics_dict["exclam_per_1k"], float(target.get("exclam_per_1k_max", 12))))
    if metrics_dict["ellipsis_per_1k"] > float(target.get("ellipsis_per_1k_max", 10)):
        alerts.append("省略号 %.1f‰ 偏密（上限 %.0f‰，防止拖泥带水）" % (metrics_dict["ellipsis_per_1k"], float(target.get("ellipsis_per_1k_max", 10))))
    return alerts


def format_fingerprint_card(cfg, agg, calibrated, sources):
    lines = [
        "# 《%s》文风指纹卡（0-Token 采样校准）" % cfg.book.get("title", "未命名长篇"),
        "",
        "> 采样来源：%s（共 %d 份，合计 %d 字）" % ("、".join(Path(s).name for s in sources[:8]), len(sources), agg["chars"]),
        "",
        "## 一、实测文体指纹",
        "",
        "| 指标 | 实测值 | 校准目标带 |",
        "| --- | --- | --- |",
        "| 平均句长 / P50 / P90 | %.1f / %d / %d 字 | %d—%d 字 |" % (agg["avg_sent"], agg["p50_sent"], agg["p90_sent"], calibrated["avg_sent_min"], calibrated["avg_sent_max"]),
        "| 短句占比（≤12字） / 长句占比（>40字） | %.1f%% / %.1f%% | 视场面波动 |" % (agg["short_sent_pct"], agg["long_sent_pct"]),
        "| 段均字数 / 短段占比（≤15字） | %.1f 字 / %.1f%% | 单段 ≤%d 字 |" % (agg["avg_para"], agg["short_para_pct"], calibrated["max_para_chars"]),
        "| 对白占比 / 对白均长 | %.1f%% / %.1f 字 | %d%%—%d%% |" % (agg["dialog_pct"], agg["avg_dialog_len"], calibrated["dialog_pct_min"], calibrated["dialog_pct_max"]),
        "| 「的」/「了」密度 | %.1f‰ / %.1f‰ | ≤%d‰ / ≤%d‰ |" % (agg["de_per_1k"], agg["le_per_1k"], calibrated["de_per_1k_max"], calibrated["le_per_1k_max"]),
        "| 标点节奏（！/？/…/—— 每千字） | %.1f / %.1f / %.1f / %.1f | ！≤%d‰，…≤%d‰ |" % (
            agg["exclam_per_1k"], agg["quest_per_1k"], agg["ellipsis_per_1k"], agg["dash_per_1k"],
            calibrated["exclam_per_1k_max"], calibrated["ellipsis_per_1k_max"],
        ),
        "| 感官密度（每千字） | %s | 均衡落点 |" % ("、".join("%s %.1f" % kv for kv in agg["senses"].items()) or "—"),
    ]
    if agg["top_4grams"]:
        lines += ["", "## 二、高频 4 字短语（自检惯用表达与口癖）", "", "、".join("「%s」×%d" % kv for kv in agg["top_4grams"])]
    return "\n".join(lines) + "\n"


def expand_inputs(patterns, root):
    paths = []
    for pat in patterns:
        p = Path(pat)
        if not p.is_absolute():
            matched = sorted(_glob.glob(str(root / pat)))
            if not matched:
                matched = sorted(_glob.glob(pat))
        else:
            matched = sorted(_glob.glob(pat))
        paths.extend(matched if matched else ([str(p)] if p.exists() else []))
    return list(dict.fromkeys(paths))


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Novel Forge 零 Token 文风采样、校准与漂移检测器")
    ap.add_argument("--project", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)

    for name in ("scan", "drift"):
        p = sub.add_parser(name)
        p.add_argument("files", nargs="+")
        p.add_argument("--json", action="store_true")

    p = sub.add_parser("calibrate")
    p.add_argument("files", nargs="+")
    p.add_argument("--apply", action="store_true", help="将校准后的 style.metrics 写回 novel.config.json")
    p.add_argument("--write-card", action="store_true", help="生成 docs/文风指纹卡.md")
    p.add_argument("--json", action="store_true")

    a = ap.parse_args()
    cfg = load_config(a.project)
    paths = expand_inputs(a.files, cfg.root)
    if not paths:
        sys.exit("未匹配到任何样章/正文文件")

    agg, per_file = scan_files(paths, cfg)
    if a.cmd == "scan":
        if a.json:
            print(json.dumps({"aggregate": agg, "per_file": per_file}, ensure_ascii=False, indent=1))
            return
        print("== 文风采样（%d 份，共 %d 字）" % (len(per_file), agg["chars"]))
        print("  句长：均 %.1f 字（P50=%d / P90=%d｜≤12字 %.1f%%｜>40字 %.1f%%）" % (
            agg["avg_sent"], agg["p50_sent"], agg["p90_sent"], agg["short_sent_pct"], agg["long_sent_pct"]))
        print("  段落：段均 %.1f 字｜≤15字短段 %.1f%%｜对白 %.1f%%（均 %.1f 字/句）" % (
            agg["avg_para"], agg["short_para_pct"], agg["dialog_pct"], agg["avg_dialog_len"]))
        print("  密度：的 %.1f‰｜了 %.1f‰｜！ %.1f‰｜？ %.1f‰｜… %.1f‰｜—— %.1f‰" % (
            agg["de_per_1k"], agg["le_per_1k"], agg["exclam_per_1k"], agg["quest_per_1k"], agg["ellipsis_per_1k"], agg["dash_per_1k"]))
        if agg["senses"]:
            print("  感官（每千字）：" + "｜".join("%s %.1f" % kv for kv in agg["senses"].items()))
        return

    if a.cmd == "calibrate":
        cal = derive_calibrated_metrics(agg, per_file)
        applied, card_path = False, ""
        if a.apply and cfg.config_path.exists():
            # 写盘前先备份现有 novel.config.json 到 backups_dir（文件名带时间戳后缀，重名序号递增，不覆盖）
            backup_dir = cfg.path("backups_dir")
            backup_dir.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%d_%H%M%S")
            backup_path = backup_dir / ("%s.%s" % (cfg.config_path.name, stamp))
            seq = 1
            while backup_path.exists():
                backup_path = backup_dir / ("%s.%s.%02d" % (cfg.config_path.name, stamp, seq))
                seq += 1
            shutil.copyfile(cfg.config_path, backup_path)
            raw = json.loads(cfg.config_path.read_text(encoding="utf-8"))
            raw.setdefault("style", {})["metrics"] = cal
            cfg.config_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            applied = True
        if a.write_card:
            cp = cfg.path("style_fingerprint")
            cp.parent.mkdir(parents=True, exist_ok=True)
            cp.write_text(format_fingerprint_card(cfg, agg, cal, paths), encoding="utf-8", newline="\n")
            card_path = cfg.rel_posix(cp)
        if a.json:
            print(json.dumps({"calibrated": cal, "applied": applied, "card": card_path, "aggregate": agg}, ensure_ascii=False, indent=1))
            return
        print("文风校准完成（基于 %d 份样本，%d 字）：" % (len(per_file), agg["chars"]))
        print("  校准基线：%s" % json.dumps(cal, ensure_ascii=False))
        if applied:
            print("  已写回：%s" % CONFIG_FILENAME)
        if card_path:
            print("  指纹卡：%s" % card_path)
        return

    if a.cmd == "drift":
        report = []
        for f in per_file:
            al = evaluate_drift(f, cfg)
            report.append({"file": f["file"], "chars": f["chars"], "avg_sent": f["avg_sent"], "dialog_pct": f["dialog_pct"], "de_per_1k": f["de_per_1k"], "le_per_1k": f["le_per_1k"], "alerts": al})
        if a.json:
            print(json.dumps({"per_file": report, "aggregate_alerts": evaluate_drift(agg, cfg)}, ensure_ascii=False, indent=1))
            return
        print("== 文风基线漂移检测（%d 篇）" % len(report))
        for r in report:
            tag = "；".join(r["alerts"]) if r["alerts"] else "吻合基线"
            print("  %s（均句 %.1f｜对白 %.0f%%｜的 %.0f‰｜了 %.0f‰）：%s" % (r["file"], r["avg_sent"], r["dialog_pct"], r["de_per_1k"], r["le_per_1k"], tag))


if __name__ == "__main__":
    main()
