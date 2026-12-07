# -*- coding: utf-8 -*-
"""Novel Forge 分期声纹、时间标记落实与最近经历提取（零模型额度，100% 配置驱动）。"""
import re

from config_loader import cn_to_num, load_config
from ctx_lib import Doc, _split_top, chapter_date, match_key, name_keys, table_rows

RANGE_RE = re.compile(
    r"卷\s*([〇零一二三四五六七八九十百\d]+)\s*ch\s*(\d+)"
    r"(?:\s*[—–\-～]\s*(?:卷\s*([〇零一二三四五六七八九十百\d]+)\s*)?(?:ch)?\s*(\d+))?"
)


def load_stages(cfg=None):
    """分期表 → [{keys, label, a, b, range, delta, src, who}]（a/b = 卷×10000 + 章）。"""
    cfg = cfg or load_config()
    if not cfg.features.get("voice_stages", True):
        return []
    doc = Doc(cfg.path("voice_stages"))
    out = []
    if not doc.exists:
        return out
    ign = cfg.names.get("ignore")
    for r in table_rows(doc.lines):
        if len(r) >= 5 and r[0] != "角色":
            m = RANGE_RE.search(r[2])
            if not m:
                continue
            v1 = cn_to_num(m.group(1))
            if v1 is None:
                continue
            v2 = cn_to_num(m.group(3)) if m.group(3) else v1
            if v2 is None:
                v2 = v1
            ch1 = int(m.group(2))
            ch2 = int(m.group(4)) if m.group(4) else cfg.volume_total_chapters(v2)
            out.append(dict(
                keys=name_keys(r[0], ign),
                label=r[1],
                a=v1 * 10000 + ch1,
                b=v2 * 10000 + ch2,
                range=r[2],
                delta=r[3],
                src=r[4],
                who=r[0],
            ))
    return out


def mine(p, stages, aliases=None):
    return [
        s for s in stages
        if match_key(s["who"], p["keys"], aliases) or match_key(p["display"], s["keys"], aliases)
    ]


def stage_text(p, volume, k, stages, aliases=None):
    """→ (写进卡片的一行或 '', 状态∈{分期, 沿用基础档, 未分期})。"""
    rows = mine(p, stages, aliases)
    if not rows:
        return "", "未分期"
    pos = volume * 10000 + k
    cur = [s for s in rows if s["a"] <= pos <= s["b"]]
    if not cur:
        return "〔本章所在期没有分期记录：沿用基础档〕", "沿用基础档"
    out = []
    for s in cur:
        prev = [q for q in rows if q["b"] < s["a"]]
        t = "「%s」（%s）%s：%s" % (s["label"], s["range"], "〔刚进入本期〕" if pos - s["a"] <= 3 else "", s["delta"])
        if prev:
            t += "｜上一期：「%s」" % max(prev, key=lambda q: q["a"])["label"]
        out.append(t + "（依据：%s）" % s["src"])
    return "｜".join(out), "分期"


def resolve(text, volume, k, base_vol=1):
    """带章号条件的说法按本章章位落实；落实不了的原样保留。"""
    def reached(n, v=None):
        return (volume, k) >= (v or base_vol, n)

    def one(s):
        s = s.strip()
        m = re.match(r"^(.*?)[（(]ch\s*(\d+)\s*起[；;，,]\s*此前(.*?)[）)](.*)$", s)
        if m:
            n = int(m.group(2))
            return m.group(1) + "〔ch%d 起〕" % n + m.group(4) if reached(n) else "（ch%d 前）%s" % (n, m.group(3).strip())
        m = re.match(r"^(.*?)[（(]ch\s*(\d+)\s*前[）)]\s*[→>]\s*(.*?)[（(]ch\s*(\d+)\s*起[，,；;]?\s*([^）)]*)[）)](.*)$", s)
        if m:
            n, mm = int(m.group(2)), int(m.group(4))
            if not reached(n):
                return m.group(1) + "〔ch%d 前〕" % n
            if reached(mm):
                return m.group(3) + "〔ch%d 起〕" % mm + ("，" + m.group(5) if m.group(5) else "") + m.group(6)
            return s + "〔过渡期，以细纲为准〕"
        m = re.match(r"^(.*?)[（(]ch\s*(\d+)\s*[—–\-～]\s*(\d+)([^）)]*)[）)](.*)$", s)
        if m:
            n, mm = int(m.group(2)), int(m.group(3))
            inside = reached(n) and (volume, k) <= (base_vol, mm)
            return s if inside else ""
        m = re.match(r"^(.*?)[（(]ch\s*(\d+)\s*起[，,；;]?\s*([^）)]*)[）)](.*)$", s)
        if m:
            n = int(m.group(2))
            return m.group(1) + ("〔" + m.group(3) + "〕" if m.group(3) else "") + m.group(4) if reached(n) else ""
        m = re.match(r"^(.*?)[（(]ch\s*(\d+)\s*(?:后|以后)([^）)]*)[）)](.*)$", s)
        if m:
            n = int(m.group(2))
            return m.group(1) + "〔ch%d 后%s〕" % (n, m.group(3)) + m.group(4) if reached(n + 1) else m.group(1) + m.group(4)
        m = re.match(r"^(.*?)[，,]\s*ch\s*(\d+)\s*(?:后|以后)(.*)$", s)
        if m:
            return s if reached(int(m.group(2)) + 1) else m.group(1)
        return s

    return "；".join(x for x in (one(y) for y in _split_top(str(text), "；;")) if x)


def mentions(sentence, keys, one_char_tail=None):
    tail = one_char_tail or {}
    for kk in keys:
        if len(kk) >= 2 and kk in sentence:
            return True
        if len(kk) == 1:
            ban = tail.get(kk, "")
            pat = re.escape(kk) + ("(?![%s])" % re.escape(ban) if ban else "")
            if re.search(pat, sentence):
                return True
    return False


def events(ctx, p, lo, n_ch=2, n_sent=2):
    """本章之前，此人最近 n_ch 次同场或有戏的章：章名、日期、与他有关的至多 n_sent 句。"""
    out = []
    ks = p.get("self_keys") or p["keys"]
    aliases = ctx.cfg.names.get("aliases")
    one_tail = ctx.cfg.names.get("one_char_tail")
    for v, n in ctx.before(lo):
        ch = ctx.vols[v].chapters[n]
        present = any(match_key(tok, ks, aliases) for tok in ch["names"])
        sents = []
        for s in re.split(r"。", ch["f"].get("剧情", "")):
            s = s.strip().lstrip("」』”）)")
            if s.count("「") > s.count("」"):
                s += "」"
            if s and mentions(s, ks, one_tail):
                sents.append(s[:96] + ("…" if len(s) > 96 else ""))
        if present or sents:
            out.append("%s（%s）：%s" % (
                ctx.label(v, n),
                chapter_date(ch["f"].get("时间地点")),
                "／".join(sents[:n_sent]) if sents else "在场",
            ))
            if len(out) >= n_ch:
                break
    return out
