# -*- coding: utf-8 -*-
"""Novel Forge 正文基础自检门（零模型额度，100% 配置驱动）。

修复原版致命漏洞：禁用词命中现在严格触发非零退出码 (exit 2)，杜绝门控漏网。
检查项：标题行、字数参考（不硬凑，仅提示）、对白占比、句长分布、禁用词（零命中门控）、章末钩子落位（末三段）。
"""
import argparse
import io
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_loader import load_config  # noqa: E402
import prose_guards  # noqa: E402

DIALOG = re.compile(r'[“"]([^”"]{1,400})[”"]')
SENT = re.compile(r"[^。！？…；]*[。！？…；]")


def check_file(path, banned, hook, cfg, min_c, max_c, enforce_chars=True):
    text = io.open(path, encoding="utf-8").read().replace("\r\n", "\n")
    lines = text.split("\n")
    title = next((l for l in lines if l.startswith("# ")), "")
    paras = [l.strip() for l in lines if l.strip() and not l.startswith("#") and not l.startswith("<!--")]
    body = "\n".join(paras)
    chars = len(re.sub(r"\s", "", body))
    dlg = sum(len(m) for m in DIALOG.findall(body))
    sents = [s for s in (x.strip() for x in SENT.findall(body)) if s]
    lens = [len(re.sub(r"\s", "", s)) for s in sents]
    warn_len = int(cfg.style.get("max_prose_sentence_warn", 40))
    alert_len = int(cfg.style.get("max_prose_sentence_alert", 60))
    long_sentences = [(i, n) for i, n in enumerate(lens) if n > alert_len]
    over_warn = sum(1 for n in lens if n > warn_len)
    hits = []
    for i, l in enumerate(lines, 1):
        for w in banned:
            if w and w in l:
                hits.append((i, w, l.strip()[:50]))
    hook_ok = None
    hook_core = ""
    hook_banned_conflict = []
    if hook:
        hook_core = re.sub(r"\s", "", hook)[:10]
        hook_banned_conflict = [w for w in banned if w and w in hook_core]
        tail = re.sub(r"\s", "", "".join(paras[-3:]))
        hook_ok = True if hook_banned_conflict else (hook_core in tail)
    md_hits = prose_guards.detect_markdown_leakage(lines) if bool(cfg.style.get("forbid_prose_markdown", True)) else []
    errors = []
    if not title:
        errors.append("缺标题行（# 第 N 章 章名）")
    if enforce_chars:
        if min_c > 0 and chars < min_c:
            errors.append("字数不足：%d < 固定下限 %d" % (chars, min_c))
        elif max_c > 0 and chars > max_c:
            errors.append("字数超限：%d > 固定上限 %d" % (chars, max_c))
    if hits:
        errors.append("禁用词命中 %d 处" % len(hits))
    if md_hits:
        errors.append("正文含 Markdown 排版语法 %d 处（请清除 **/`/>/列表/分隔线/表格）" % len(md_hits))
    if hook and not hook_ok:
        errors.append("最后三段未找到章末钩子前 10 字「%s」" % hook_core)
    return dict(
        path=str(path),
        title=title[2:] if title else "",
        chars=chars,
        paras=len(paras),
        dialog_pct=round((100.0 * dlg / chars) if chars else 0.0, 1),
        avg_para=round((float(chars) / len(paras)) if paras else 0.0, 1),
        short_para_pct=round((100.0 * sum(1 for q in paras if len(re.sub(r"\s", "", q)) <= 15) / len(paras)) if paras else 0.0, 1),
        sent_count=len(lens),
        avg_sent=(sum(lens) // len(lens)) if lens else 0,
        max_sent=max(lens) if lens else 0,
        over_warn=over_warn,
        long_sentences=long_sentences[:10],
        banned_hits=hits[:40],
        md_hits=md_hits[:40],
        hook_ok=hook_ok,
        hook_core=hook_core,
        errors=errors,
        ok=len(errors) == 0,
        min_chars=min_c,
        max_chars=max_c,
    )


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Novel Forge 正文基础自检门")
    ap.add_argument("files", nargs="+")
    ap.add_argument("--project", default=None)
    ap.add_argument("--words", help="附加禁用词文件（每行一词，支持 # 注释）")
    ap.add_argument("--hook", help="章末钩子原句")
    ap.add_argument("--min", type=int, default=None)
    ap.add_argument("--max", type=int, default=None)
    ap.add_argument("--no-char-gate", action="store_true", help="将字数超界降级为仅提示，不阻塞退出码")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    cfg = load_config(a.project)
    min_c = a.min if a.min is not None else int(cfg.style.get("prose_chars_min", 2000))
    max_c = a.max if a.max is not None else int(cfg.style.get("prose_chars_max", 8000))
    enforce_chars = (not a.no_char_gate) and bool(cfg.style.get("enforce_prose_chars", True))
    banned = list(cfg.style.get("outline_banned") or []) + list(cfg.style.get("prose_banned") or [])
    words_file = Path(a.words) if a.words else cfg.path("banned_words")
    if words_file.exists():
        for line in io.open(words_file, encoding="utf-8"):
            w = line.split("#", 1)[0].strip()
            if w:
                banned.append(w)
    banned = list(dict.fromkeys(banned))

    results = [check_file(p, banned, a.hook, cfg, min_c, max_c, enforce_chars=enforce_chars) for p in a.files]
    any_bad = any(not r["ok"] for r in results)

    if a.json:
        print(json.dumps({"ok": not any_bad, "results": results}, ensure_ascii=False, indent=1))
        sys.exit(2 if any_bad else 0)

    for r in results:
        print("文件：%s" % r["path"])
        print("  标题：%s" % (r["title"] or "（缺标题行）"))
        tip = ""
        if r["chars"] < min_c:
            tip = " ←低于参考下限（不硬凑，如实报缺口）"
        elif r["chars"] > max_c:
            tip = " ←高于参考上限（检查是否注水）"
        print("  字数：%d（参考 %d—%d）%s｜段落：%d｜对白：%.0f%%｜段均 %.0f 字｜≤15 字短段 %.0f%%" % (
            r["chars"], min_c, max_c, tip, r["paras"], r["dialog_pct"], r["avg_para"], r["short_para_pct"]))
        if r["sent_count"]:
            print("  句子：%d 句｜均 %d 字｜最长 %d 字｜超限提示 %d 句｜超长自查 %d 句" % (
                r["sent_count"], r["avg_sent"], r["max_sent"], r["over_warn"], len(r["long_sentences"])))
        if r["banned_hits"]:
            print("  禁用词命中：%d 处（不通过）" % len(r["banned_hits"]))
            for ln, w, snip in r["banned_hits"][:20]:
                print("    L%d 「%s」：%s" % (ln, w, snip))
        else:
            print("  禁用词：零命中")
        if a.hook:
            print("  章末钩子：%s" % ("最后三段内已落位" if r["hook_ok"] else "← 末三段未找到前 10 字「%s」" % r["hook_core"]))
    sys.exit(2 if any_bad else 0)


if __name__ == "__main__":
    main()
