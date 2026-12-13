# -*- coding: utf-8 -*-
"""Novel Forge 正文多章连续性与声纹/数字抽验（零模型额度，补齐原版缺口）。

每批 5—10 章自动扫描：
1. 数字一致性抽对：细纲里带币制/人数/日期的数字是否在对应正文出现，缺项标出；
2. 跨章复读疲劳（8 字级）与开头句式同型；
3. 对白句长趋势与对白占比波动（定位声纹趋同/注水风险）；
4. 角色称谓与别名漂移初筛（同一角色是否在同批正文中被混写）；
5. 批量文风量化基线漂移追踪（均句长、对白占比、「的/了」与标点节奏 vs 校准基线）。
"""
import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_loader import load_config, num_to_cn  # noqa: E402
from ctx_lib import Outline, read_text  # noqa: E402
import check_prose_ext  # noqa: E402
import ctx_prose_review  # noqa: E402
import prose_guards  # noqa: E402

DIALOG_RE = prose_guards.DIALOG_RE  # 对白统计统一口径（弯+直引号都计，与 check_prose 等共用同一正则）

_CN_DIGIT_MAP = {"〇": 0, "零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNIT_MAP = {"十": 10, "百": 100, "千": 1000, "万": 10000, "亿": 100000000}


def _cn_num_to_int(s):
    """中文数字串转 int（支持 十/百/千/万/亿 组合，如 三千／两万四千／三万五千五百）；失败返回 None。"""
    s = (s or "").strip()
    if not s:
        return None
    total, section, cur, seen = 0, 0, 0, False
    for ch in s:
        if ch in _CN_DIGIT_MAP:
            cur, seen = _CN_DIGIT_MAP[ch], True
        elif ch in _CN_UNIT_MAP:
            u = _CN_UNIT_MAP[ch]
            if u >= 10000:
                # 万/亿：把当前段并入高位后再清零（十万=10×10000，三亿五千万=3.5亿）
                section = (section + cur) * u
                total += section
                section, cur, seen = 0, 0, False
            else:
                section += (cur if seen else 1) * u
                cur, seen = 0, False
        else:
            return None
    return total + section + cur if (total > 0 or seen or section) else None


def _fmt_num(f):
    """浮点数转紧凑键值（整数值去小数点，如 35000.0→"35000"、1.5→"1.5"）。"""
    return str(int(f)) if f == int(f) else ("%g" % f)


# 中文数字里不是「硬数量」的形态：正文不会把它们写成「数字 + 单位」，抽成数量键只会制造假缺项
_VAGUE_ONE_UNITS = {"步", "件", "份", "把", "句", "次", "回", "眼", "声"}  # 一 + 动量：各让一步 / 第一件包裹 / 有一把年纪
_VAGUE_ONE_TIME = {"天", "日", "夜", "小时", "分钟", "里", "米"}  # 不带「第」的：平常的一天 / 有一天 / 一路
_LIANG_FOLLOW = set("句话语音声字样种个件人次杯壶滴点")  # 「三两句」「三两声」是概数，不是币制


def _is_vague_cn_number(iv: int, unit: str, di: bool, next_ch: str) -> bool:
    if iv == 1 and (unit in _VAGUE_ONE_UNITS or (unit in _VAGUE_ONE_TIME and not di)):
        return True
    if unit in ("人", "名") and not di and iv < 10:  # 两人 / 三人：叙述白描；带十百千万的（三千人）才是实数
        return True
    if unit == "两" and next_ch in _LIANG_FOLLOW:
        return True
    return False


def extract_numbers(text, currency_units):
    """抽取「数字+量词/币制」对，阿拉伯与中文数字统一归一化为阿拉伯键，便于细纲↔正文两侧对齐：
    - 中文数字支持 〇零一二三四五六七八九十百千万两 组合（三千人／三千两／第三日）；
    - 支持「数字+万+单位」形态（3万人）与序数「第X+单位」（第三日 与 3日 归一为同键）。
    """
    cu = "|".join(re.escape(u) for u in (currency_units or ["元", "两"]))
    # 两 兼作常见币制单位，固定纳入，避免调用方配置缺「两」时两侧提取口径不一致
    units = r"(?:%s|两|人|名|日|天|夜|小时|分钟|里|米|步|件|份|把|艘|辆)" % cu
    pat = re.compile(
        r"(第)?("
        r"\d[\d,，]*(?:\.\d+)?"
        r"|[〇零一二三四五六七八九十百千万两][〇零一二三四五六七八九十百千万]*"
        r")(万)?\s*(%s)" % units
    )
    out = set()
    for m in pat.finditer(text or ""):
        num, wan, unit, di = m.group(2), m.group(3), m.group(4), bool(m.group(1))
        if num[0].isdigit():
            s_val = num.replace(",", "").replace("，", "")
            if wan:
                s_val = _fmt_num(float(s_val) * 10000.0)
        else:
            iv = _cn_num_to_int(num)
            if iv is None:
                continue
            if _is_vague_cn_number(iv, unit, di, (text or "")[m.end():m.end() + 1]):
                continue  # 虚指 / 习语 / 序数 / 白描：不是需要与正文核对的硬数量
            s_val = str(iv)
        out.add(s_val + unit)
    return out


def run_check(cfg, volume, lo, hi):
    o = Outline(volume, cfg)
    currencies = cfg.style.get("currency_units") or ["元"]
    files, missing_ch = [], []
    duplicate_ch = {}
    guard_violations = []
    guard_cfg = prose_guards.load_guard_config(cfg, volume)
    num_mismatches = []
    dialog_stats = []
    alias_hits = defaultdict(lambda: defaultdict(int))
    aliases = cfg.names.get("aliases") or {}

    for ch in range(lo, hi + 1):
        found = ctx_prose_review.find_prose_files(cfg, volume, ch)
        if not found:
            missing_ch.append(ch)
            continue
        if len(found) > 1:
            duplicate_ch[str(ch)] = [p.name for p in found]
        pf = ctx_prose_review.pick_prose_file(found)  # 与 scan_prose_dir 同一取舍，两套索引解析到同一个文件
        files.append(str(pf))
        raw_text = read_text(pf)
        raw_lines = raw_text.split("\n")
        g_issues, g_lines = prose_guards.run_guards(raw_lines, ch, guard_cfg)
        if g_issues:
            guard_violations.append(dict(chapter=ch, file=pf.name, issues=g_issues, issue_lines=sorted(g_lines)))
        body = "\n".join(check_prose_ext.body_lines(prose_guards.END_STATE_BLOCK_RE.sub("\n", raw_text)))  # 终态核对块不是正文

        # 1. 数字抽对（细纲 vs 正文）
        if o.ok and ch in o.chapters:
            oc = o.chapters[ch]["f"]
            outline_nums = extract_numbers(oc.get("剧情", "") + " " + oc.get("人物状态", ""), currencies)
            prose_nums = extract_numbers(body, currencies)
            missing_nums = sorted(outline_nums - prose_nums)
            if missing_nums:
                num_mismatches.append(dict(chapter=ch, missing_in_prose=missing_nums[:8]))

        # 2. 对白句长统计
        dlgs = [m.group(1) for m in DIALOG_RE.finditer(body)]
        avg_dlg = round(sum(len(x) for x in dlgs) / len(dlgs), 1) if dlgs else 0.0
        dialog_stats.append(dict(chapter=ch, file=pf.name, dialog_lines=len(dlgs), avg_dialog_len=avg_dlg))

        # 3. 别名与全名同现统计（先数全名并从文本中扣除命中段，再数短别名，避免别名是全名子串时重复计数）
        for al, full in aliases.items():
            c2 = body.count(full)
            rest = body.replace(full, "\x00") if c2 else body
            c1 = rest.count(al)
            if c1:
                alias_hits[full][al] += c1
            if c2:
                alias_hits[full][full] += c2

    ext = check_prose_ext.analyze(files, cfg) if files else dict(ok=True, blocking=[], style_drift=[], warnings=[], openers=[], repeats=[], per_file=[])
    dlg_lens = [d["avg_dialog_len"] for d in dialog_stats if d["dialog_lines"] >= 5]
    dlg_drift = round(max(dlg_lens) - min(dlg_lens), 1) if len(dlg_lens) >= 2 else 0.0
    sent_avgs = [pf["avg_sent"] for pf in ext.get("per_file", []) if pf.get("chars", 0) > 0]
    sent_drift = round(max(sent_avgs) - min(sent_avgs), 1) if len(sent_avgs) >= 2 else 0.0

    has_blocking = bool(
        guard_violations
        or missing_ch
        or duplicate_ch
        or ext["blocking"]
    )

    return dict(
        ok=not has_blocking,
        volume=volume,
        range=[lo, hi],
        checked_chapters=len(files),
        missing_chapters=missing_ch,
        duplicate_chapters=duplicate_ch,
        guard_violations=guard_violations,
        numeric_mismatches=num_mismatches,
        dialog_stats=dialog_stats,
        dialog_avg_len_span=dlg_drift,
        sent_avg_len_span=sent_drift,
        alias_usage={k: dict(v) for k, v in alias_hits.items()},
        ext_blocking=ext["blocking"],
        style_drift=ext.get("style_drift", []),
        ext_repeats=ext["repeats"][:12],
        ext_openers=ext["openers"],
    )


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Novel Forge 正文多章连续性与声纹/数字抽验")
    ap.add_argument("--project", default=None)
    ap.add_argument("--volume", type=int, required=True)
    ap.add_argument("--from", dest="from_ch", type=int, required=True)
    ap.add_argument("--to", dest="to_ch", type=int, required=True)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    cfg = load_config(a.project)
    if a.to_ch < a.from_ch:  # 反向区间是传参错序：报参数错误，不回「全清」
        msg = "参数错误：--from %d 大于 --to %d，请写升序区间；示例：--from %d --to %d" % (a.from_ch, a.to_ch, a.to_ch, a.from_ch)
        print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False) if a.json else msg)
        sys.exit(2)
    res = run_check(cfg, a.volume, a.from_ch, a.to_ch)
    has_blocking = bool(
        res["guard_violations"]
        or res["missing_chapters"]
        or res["duplicate_chapters"]
        or res["ext_blocking"]
    )
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
        if has_blocking:
            sys.exit(2)
        return

    print("======== 卷%s ch%d—%d 正文批量连续性体检（实测 %d 章）========" % (
        num_to_cn(a.volume), a.from_ch, a.to_ch, res["checked_chapters"]))
    if res["missing_chapters"]:
        print("缺正文成品章（MISSING）：%s" % res["missing_chapters"])
    if res["duplicate_chapters"]:
        print("重复章号文件（DUPS）：%s" % json.dumps(res["duplicate_chapters"], ensure_ascii=False))
    if res["guard_violations"]:
        print("硬守卫违规（死人复活/声纹/算术/旧称残留，共 %d 章）：" % len(res["guard_violations"]))
        for gv in res["guard_violations"]:
            print("  ✗ ch%d（%s）：%s" % (gv["chapter"], gv["file"], "；".join(gv["issues"])))
    print("① 细纲↔正文数字抽对（未在正文原样出现的细纲数字，供核对是否换写法或漏写）：")
    if res["numeric_mismatches"]:
        for item in res["numeric_mismatches"]:
            print("  · ch%d：%s" % (item["chapter"], "、".join(item["missing_in_prose"])))
    else:
        print("  无明显缺项")
    print("② 对白平均句长跨度：%.1f 字（各章：%s）" % (
        res["dialog_avg_len_span"],
        "｜".join("ch%d:%d句/%.0f字" % (d["chapter"], d["dialog_lines"], d["avg_dialog_len"]) for d in res["dialog_stats"]),
    ))
    if res["alias_usage"]:
        print("③ 角色称谓/别名频次（检查称谓漂移）：")
        for full, cnts in res["alias_usage"].items():
            print("  · %s：%s" % (full, "、".join("%s×%d" % kv for kv in cnts.items())))
    print("④ 格式阻塞项（标点/半角/开场日期）：%d 条" % len(res["ext_blocking"]))
    for x in res["ext_blocking"][:20]:
        print("  ✗ " + x)
    print("⑤ 文风量化漂移（章间均句长跨度 %.1f 字｜基线偏离 %d 条）：" % (res["sent_avg_len_span"], len(res["style_drift"])))
    for x in res["style_drift"][:20]:
        print("  ~ " + x)
    if res["ext_repeats"]:
        print("⑥ 跨章 8 字级复读（前 10）：")
        for r in res["ext_repeats"][:10]:
            print("  ×%d「%s」（%s）" % (r["count"], r["phrase"], "、".join(r["files"])))
    if res["ext_openers"]:
        print("⑦ 开头同型：%s" % "；".join("「%s…」×%d" % (k, n) for k, n in res["ext_openers"]))
    if has_blocking:
        sys.exit(2)


if __name__ == "__main__":
    main()
