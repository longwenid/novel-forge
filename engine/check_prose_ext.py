# -*- coding: utf-8 -*-
"""Novel Forge 正文扩展质检（第二层，零模型额度，100% 配置驱动）。

已彻底移除僵硬的 AI 腔禁词黑名单，改由真实文体计量基线（style.metrics）管控文风：
- 阻塞项（--strict 下非零退出）：书名号/圆括号/直角引号/弯引号不成对、中文旁半角标点、开场即裸日期/报时（若配置开启，与 ctx.py 同用 detect_time_opening 口径）。
- 文风与节奏提示项（不机械阻塞，供审稿与校准参考）：均句长/对白占比/「的」「了」/感叹号/省略号偏离校准基线、
  单句超阈值、跨章 8 字级复读疲劳、开头 12 字同型、超长段、感官零命中。
"""
import argparse
import glob as _glob
import io
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_loader import load_config  # noqa: E402
import prose_guards  # noqa: E402
import style_profiler  # noqa: E402

STOP_SHINGLE = re.compile(r"^[，。！？；：、—…「」『』（）\s]+$")
HALF_PUNCT = re.compile(r"[\u4e00-\u9fff][,;:!?()]|[,;:!?()][\u4e00-\u9fff]")
SPAM_PUNCT = re.compile(r"[！!]{2,}|[？?]{2,}|！？！|？！\?")


def read(p):
    return io.open(p, encoding="utf-8").read().replace("\r\n", "\n")


def body_lines(text):
    return [l for l in text.split("\n") if l.strip() and not l.startswith(("#", ">", "<!--"))]


def bracket_check(text, short, blocking):
    for opener, closer, name in (("《", "》", "书名号"), ("（", "）", "圆括号"), ("「", "」", "直角引号"), ("‘", "’", "弯单引号")):
        if text.count(opener) != text.count(closer):
            blocking.append("%s：%s不成对（%d／%d）" % (short, name, text.count(opener), text.count(closer)))
    # 弯双引号跨段配对状态机（carry 计数，所选规则如下，语义歧义处取宽容侧以保证行为可解释）：
    # - carry 为全文累计未闭合 “ 数，carry > 0 视为延续状态（上一段对白未收口）；
    # - 延续状态下段首装饰性 “（多段对白每段重开引号的排版习惯）不计新开，仅扣除；
    # - 段首装饰性 ”：延续状态下随 carry 自然归零闭合；非延续状态下只有前面攒有「被扣除的段首装饰性 “」
    #   额度时才扣除——跨段对白（如「“先生，您曾说——／“路要自己走。”／”这句话我记了十年。」）
    #   不再误报多闭；没有额度却以 ” 起头（全文 “×1 ”×2）是真·多闭，照样计入文末 carry<0 的结论；
    # - 全文结束 carry > 0 报未闭合；carry < 0 报多闭（并给出首个失衡段位）。
    carry = 0
    first_neg = 0
    deco_credit = 0  # 段首装饰性 “ 被扣除后攒下的额度：之后段首的 ” 只有在有额度时才可扣除
    paras_q = [x for x in text.split("\n") if x.strip()]
    for i, para in enumerate(paras_q, 1):
        o, c = para.count("“"), para.count("”")
        if carry > 0 and para.startswith("“"):
            o -= 1
            deco_credit += 1
        elif carry <= 0 and para.startswith("”"):
            if deco_credit > 0:
                c -= 1
                deco_credit -= 1
        carry += o - c
        if carry < 0 and not first_neg:
            first_neg = i
    if carry > 0:
        blocking.append("%s：全文结束仍有未闭合弯引号（%d 个未配对）" % (short, carry))
    elif carry < 0:
        blocking.append("%s：弯引号多闭（第 %d 段起净多 %d 个收口）" % (short, first_neg, -carry))


def halfwidth_check(text, short, blocking):
    for m in HALF_PUNCT.finditer(text):
        a = max(0, m.start() - 8)
        blocking.append("%s：疑似半角标点「%s」" % (short, text[a:m.end() + 8].replace("\n", " ")))


def analyze(paths, cfg):
    senses_cfg = cfg.style.get("senses") or {}
    warn_sent = int(cfg.style.get("max_prose_sentence_warn", 40))
    max_para = int((cfg.style.get("metrics") or {}).get("max_para_chars", 300))
    forbid_date = bool(cfg.style.get("forbid_date_opening", True))

    blocking, warnings, style_drift, per_file = [], [], [], []
    opener_counter = Counter()
    shingle_files = defaultdict(set)
    shingle_count = Counter()

    for p in paths:
        t = prose_guards.END_STATE_BLOCK_RE.sub("\n", read(p))  # 章末 END_STATE 终态核对块是机器对账不是正文：字数 / 标点 / 句长一概不计
        short = Path(p).name
        body = "\n".join(body_lines(t))
        bracket_check(t, short, blocking)
        halfwidth_check(body, short, blocking)

        overs = [s.strip() for s in re.split(r"[。！？；…「」]", body) if len(s.strip()) > warn_sent]
        if overs:
            warnings.append("%s：单句超 %d 字 ×%d，首例「%s…」" % (short, warn_sent, len(overs), overs[0][:28]))

        spams = SPAM_PUNCT.findall(body)
        if spams:
            warnings.append("%s：连续感叹/问号 ×%d（首例「%s」）" % (short, len(spams), spams[0]))

        tic_words = (cfg.qc or {}).get("tic_watch_words") or []
        tic_thresh = int((cfg.qc or {}).get("tic_repeat_threshold", 5))
        tic_hits = [(w, body.count(w)) for w in tic_words if w and body.count(w) >= tic_thresh]
        if tic_hits:
            tic_hits.sort(key=lambda x: -x[1])
            warnings.append("%s：单章高频口头禅/水词 %s" % (short, "、".join("「%s」×%d" % kv for kv in tic_hits[:6])))

        # 开场即裸日期/报时：复用 prose_guards.detect_time_opening 判定（只拦真报时/裸日期，
        # 与 ctx.py 同一开关同一口径），不再用自造宽正则误伤「十年之后」「十二月的风」类自然叙事开场。
        if forbid_date:
            t_hit = prose_guards.detect_time_opening(t.split("\n"))
            if t_hit:
                blocking.append("%s：开场即日期/报时「%s…」——时间应融进叙事" % (short, t_hit["snippet"]))

        # 真实文体计量与基线漂移体检
        m = style_profiler.measure_text(t, cfg)
        drift_alerts = style_profiler.evaluate_drift(m, cfg)
        for da in drift_alerts:
            style_drift.append("%s：%s" % (short, da))

        paras = [x.strip() for x in body.split("\n") if x.strip()]
        longs = [len(x) for x in paras if len(x) > max_para]
        dia = sum(len(re.sub(r"\s+", "", mm.group(1))) for x in paras for mm in prose_guards.DIALOG_RE.finditer(x))
        total = len(re.sub(r"\s+", "", body))
        senses = {k: sum(body.count(w) for w in ws) for k, ws in senses_cfg.items()}
        missing = [k for k, v in senses.items() if v == 0]
        per_file.append(dict(
            file=short, chars=total, dialog_chars=dia,
            dialog_pct=(dia * 100 // total) if total else 0,
            avg_sent=m["avg_sent"], de_per_1k=m["de_per_1k"], le_per_1k=m["le_per_1k"],
            longest_para=len(max(paras, key=len)) if paras else 0,
            over_max_paras=len(longs), missing_senses=missing,
            drift_alerts=drift_alerts,
        ))
        clean = re.sub(r"[，。！？；：、—…「」『』（）“”\s]", "", body)
        if clean:
            opener_counter[clean[:12]] += 1
        for i in range(len(clean) - 7):
            sh = clean[i:i + 8]
            if STOP_SHINGLE.match(sh):
                continue
            shingle_files[sh].add(short)
            shingle_count[sh] += 1

    openers = [(k, n) for k, n in opener_counter.most_common() if n >= 2]
    repeats = [
        dict(phrase=k, count=n, files=sorted(shingle_files[k]))
        for k, n in shingle_count.most_common(60)
        if len(shingle_files[k]) >= 2 or n >= 3
    ][:20]
    return dict(
        ok=len(blocking) == 0,
        per_file=per_file,
        blocking=blocking,
        style_drift=style_drift,
        warnings=warnings,
        openers=openers,
        repeats=repeats,
    )


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Novel Forge 正文扩展质检（格式阻塞 + 文风量化基线）")
    ap.add_argument("patterns", nargs="+", help="正文文件或通配符路径")
    ap.add_argument("--project", default=None)
    ap.add_argument("--strict", action="store_true", help="阻塞项（标点/半角/开场日期）命中时返回退出码 2")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    cfg = load_config(a.project)
    paths = []
    for pat in a.patterns:
        matched = sorted(_glob.glob(pat))
        paths.extend(matched if matched else ([pat] if Path(pat).exists() else []))
    if not paths:
        print("无输入文件")
        sys.exit(1)

    res = analyze(paths, cfg)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
        sys.exit(2 if (a.strict and not res["ok"]) else 0)

    print("== 逐文件（字数／均句长／对白占比／的‰／了‰／最长段／缺感官）")
    for pf in res["per_file"]:
        flag = (
            ("｜缺感官：" + "、".join(pf["missing_senses"]) if pf["missing_senses"] else "")
            + ("｜超长段 %d" % pf["over_max_paras"] if pf["over_max_paras"] else "")
        )
        print("  %s：%d 字｜均句 %.1f｜对白 %d%%｜的 %.0f‰｜了 %.0f‰｜最长段 %d%s" % (
            pf["file"], pf["chars"], pf["avg_sent"], pf["dialog_pct"], pf["de_per_1k"], pf["le_per_1k"], pf["longest_para"], flag))
    if res["openers"]:
        print("== 开头同型（前 12 字相同 ≥2 章）")
        for k, n in res["openers"]:
            print("  ×%d：「%s…」" % (n, k))
    if res["repeats"]:
        print("== 重复片段（8 字级，≥2 章或 ≥3 次）")
        for r in res["repeats"]:
            print("  ×%d「%s」（%s）" % (r["count"], r["phrase"], "、".join(r["files"])))
    print("== 阻塞项（%d 条）" % len(res["blocking"]))
    for x in res["blocking"][:30]:
        print("  ✗ " + x)
    print("== 文风基线偏离提示（%d 条）" % len(res["style_drift"]))
    for x in res["style_drift"][:30]:
        print("  ~ " + x)
    print("== 节奏提示项（%d 条）" % len(res["warnings"]))
    for x in res["warnings"][:30]:
        print("  · " + x)
    sys.exit(2 if (a.strict and not res["ok"]) else 0)


if __name__ == "__main__":
    main()
