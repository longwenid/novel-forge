# -*- coding: utf-8 -*-
"""Novel Forge 按需加载·人物卡、截至本章前情、线索卡与同场区分键（零模型额度）。

只装「截至本章」的过去信息：在场人物声纹与截断轨迹、此前最近状态与同场经历、
本章线索历史落点；线索含义与回收只在到达加强/回收章之后才揭示，杜绝全知泄密。
"""
import re

from config_loader import num_to_cn
from ctx_lib import chapter_date, ch_notate, codes, match_key, name_keys, upto_k
from ctx_voice import events, load_stages, resolve, stage_text

VERBS = ("埋设", "埋下", "加强", "回收", "使用", "兑现", "落点", "首现", "埋", "收", "用")

TRAJECTORY_MAX_CHARS = 240
TRAJECTORY_KEEP_RECENT = 5


def _compact_trajectory(text, max_chars=TRAJECTORY_MAX_CHARS, keep_recent=TRAJECTORY_KEEP_RECENT):
    """附录 A 人物轨迹超过 max_chars 字时，保留首现节点 + 最近 keep_recent 个节点（中间用 … 省略）。"""
    s = str(text or "").strip()
    if len(s) <= max_chars:
        return s, False
    for sep in ("→", "；", ";", "。"):
        nodes = [x.strip() for x in s.split(sep) if x.strip()]
        if len(nodes) > keep_recent + 1:
            return sep.join([nodes[0], "…"] + nodes[-keep_recent:]), True
    head_len = max(30, max_chars // 4)
    tail_len = max(60, max_chars - head_len - 1)
    return s[:head_len].rstrip() + "…" + s[-tail_len:].lstrip(), True


def frags(ch, cid, prefixes="SCRU"):
    out = []
    for frag in re.split(r"[；;。]", ch["f"].get("线索", "")):
        frag = frag.strip()
        if frag and cid in codes(frag, prefixes):
            out.append(frag)
    return out


def frag_item(frag, cid, prefixes="SCRU"):
    px = re.escape(prefixes or "SCRU")
    m = re.search(re.escape(cid) + r"(?:[—–-](?:[%s])?\d+)*(（[^）]*）)?" % px, frag)
    head = frag[:m.start()] if m else frag
    verbs = re.findall("|".join(VERBS), head)
    return "%s %s%s" % (verbs[-1] if verbs else "提及", cid, m.group(1) if (m and m.group(1)) else "")


def nums(text):
    """单元格里的章号列表：chN 记法取 N，否则取全部整数；全/半角括号内的备注数字不是章号。"""
    text = re.sub(r"（[^（）]*）|\([^()]*\)", "", str(text))
    if "ch" in text:
        return [int(x) for x in re.findall(r"ch\s*(\d+)", text)]
    return [int(x) for x in re.findall(r"\d+", text)]


_HIDDEN_MEANING = "〔含义未揭：写到它的加强或回收章才给，本章不要解释它〕"


def _mask_content(content):
    """「名＝含义」只留名，其余整体换成遮蔽语。"""
    content = content.strip()
    return (content.split("＝")[0] + "＝" + _HIDDEN_MEANING) if "＝" in content else _HIDDEN_MEANING


def ledger_scoped(line, k, full=False, prefixes="SCRU"):
    """线索账本行按本章进度裁剪：未到加强/回收章则遮蔽真实含义。

    竖线表格行与附录 B.3 / D 的 bullet（`- R1 <含义>：ch2 埋→ch6 加强→ch11 收。`）同等对待：
    bullet 首段是埋设，其余段是加强/回收；未写到任一加强/回收章就遮蔽含义与后续章号。
    prefixes 与 ctx_lib.clue_row_re 同源（novel.config.json style.clue_prefixes，默认 SCRU），
    只遮蔽白名单前缀的行；未列入前缀（如旧配置仅 SC）的行原样放行。
    """
    px = re.escape(prefixes or "SCRU")
    s = line.strip()
    mb = re.match(r"^[-*]\s*([%s]\d+)\s*(.+?)\s*[：:]\s*(?=ch\s*\d)(.+)$" % px, s)
    if mb:
        segs = [x.strip() for x in mb.group(3).split("→")]
        later = [int(x) for x in re.findall(r"ch\s*(\d+)", "→".join(segs[1:]))]
        if full or any(x <= k for x in later):
            return s
        return "- %s %s：埋设 %s｜加强、回收：本章之前未到" % (mb.group(1), _mask_content(mb.group(2)), segs[0])
    c = [x.strip() for x in s.strip("|").split("|")]
    if len(c) < 4 or not re.match(r"^[%s]\d+$" % px, c[0]):
        return line
    if len(c) >= 6:
        plant, boost, pay = c[2], nums(c[3]), nums(c[4])
    else:
        plant, boost, pay = c[2], [], nums(c[3])
    if full or any(x <= k for x in boost + pay):
        return "| " + " | ".join(c) + " |"
    content = c[1]
    hidden = "〔含义未揭：写到它的加强或回收章才给，本章不要解释它〕"
    content = (content.split("＝")[0] + "＝" + hidden) if "＝" in content else hidden
    return "| %s | %s | 埋设 %s | 加强、回收：本章之前未到 |" % (c[0], content, plant)


def base_name(cell):
    return re.split(r"[（(〔「『]", str(cell))[0].strip(" *「」")


class Ctx:
    def __init__(self, volume, vols, manual, arch, cfg):
        self.cfg = cfg
        self.V, self.vols, self.manual, self.arch = int(volume), vols, manual, arch
        self.protagonist = cfg.book.get("protagonist", "主角")
        self.aliases = cfg.names.get("aliases") or {}
        self.ignore = set(cfg.names.get("ignore") or ())
        self.group_re = re.compile(cfg.names.get("group_regex") or r"(众人|士兵|守卫)")
        self.roles = set(cfg.names.get("roles") or ())
        self.prefixes = cfg.style.get("clue_prefixes", "SCRU")
        self.stages = load_stages(cfg)
        keydates = arch.parts.get("时间跨度与关键日期", "") if (arch is not None and arch.ok) else ""
        self.dates = {m.group(1): int(m.group(2)) for m in re.finditer(r"(\d\d-\d\d)（ch(\d+)", keydates)}

    def label(self, v, n):
        return self.vols[v].label(n)

    def upto(self, text, k):
        t0 = re.sub(
            r"\d\d-\d\d",
            lambda m: m.group(0) + "（ch%d）" % self.dates[m.group(0)] if m.group(0) in self.dates else m.group(0),
            str(text),
        )
        t0 = ch_notate(t0)  # 存量数据兼容：升级前落盘的「在场章 5—7、12」是裸数字，补成 ch 记法后才截得掉
        t = upto_k(t0, k)
        return t, t != t0

    def before(self, lo):
        """(本卷, lo) 之前的各章，由近及远 → [(卷, 章)]（动态章数，不写死 90）。"""
        out = []
        for v in range(self.V, 0, -1):
            o = self.vols.get(v)
            if not o or not o.ok or not o.chapters:
                continue
            hi = lo - 1 if v == self.V else max(o.chapters)
            out += [(v, n) for n in range(hi, 0, -1) if n in o.chapters]
        return out

    def find_person(self, piece):
        p = dict(
            piece=piece, display=base_name(piece), keys=[base_name(piece)],
            manual=None, addr=None, people=None, is_protagonist=False,
            score=0, kind="未建档", pieces=[],
        )
        if self.manual.ok:
            for r in self.manual.others:
                hit = match_key(piece, name_keys(r[0], self.ignore), self.aliases)
                if hit and len(hit) > p["score"]:
                    p.update(manual=r, score=len(hit), kind="有档")
            for r in self.manual.protagonist_rows:
                if match_key(piece, name_keys(r[0], self.ignore), self.aliases):
                    p.update(is_protagonist=True, kind="有档")
            for speaker, a in self.manual.address.items():
                if match_key(piece, name_keys(speaker, self.ignore), self.aliases):
                    p["addr"] = a
                    break
        cands = []
        for v in range(self.V, 0, -1):
            o = self.vols.get(v)
            if not o or not o.ok:
                continue
            for row in o.people:
                ks = name_keys(row[0], self.ignore)
                hit = match_key(piece, ks, self.aliases)
                if hit:
                    cands.append((len(hit), v, row, ks))
        if cands:
            score, v, row, ks = max(cands, key=lambda x: (x[0], x[1]))
            if score >= p["score"]:
                p.update(people=(v, row), keys=list(ks), score=score, kind="有档")
                if self.protagonist and self.protagonist in ks:
                    p["is_protagonist"] = True
        if p["manual"] is not None:
            p["keys"] += [k for k in name_keys(p["manual"][0], self.ignore) if k not in p["keys"]]
        if p["addr"] is not None:
            p["keys"] += [k for k in name_keys(p["addr"][0], self.ignore) if k not in p["keys"]]
        if p["kind"] == "未建档":
            p["keys"] = [p["display"]]
            if self.protagonist and match_key(piece, name_keys(self.protagonist, self.ignore), self.aliases):
                p["is_protagonist"] = True
        p["self_keys"] = [k for k in p["keys"] if match_key(piece, [k], self.aliases)] or p["keys"]
        p["display"] = (
            self.protagonist if p["is_protagonist"]
            else base_name(p["people"][1][0] if p["people"] else (p["manual"][0] if p["manual"] else piece))
        )
        return p

    def present(self, lo, hi, other_pov=False):
        o = self.vols[self.V]
        order, ident = [], {}
        if not other_pov and self.protagonist:
            p = self.find_person(self.protagonist)
            if p["kind"] == "有档":
                p["pieces"].append(self.protagonist)
                who = (p["people"][0], p["people"][1][0]) if p["people"] else ("protag", self.protagonist)
                ident[who] = p
                order.append(p)
        for n in range(lo, hi + 1):
            if n not in o.chapters:
                continue
            for piece in o.chapters[n]["names"]:
                p = self.find_person(piece)
                who = (
                    (p["people"][0], p["people"][1][0]) if p["people"]
                    else (("protag", self.protagonist) if p["is_protagonist"]
                          else (p["manual"][0] if p["manual"] else p["display"]))
                )
                if who in ident:
                    ident[who]["pieces"].append(piece)
                    continue
                if p["kind"] == "有档":
                    p["pieces"].append(piece)
                    ident[who] = p
                    order.append(p)
        return order

    def unmatched(self, pieces):
        named, groups = [], []
        for x in pieces:
            d = base_name(x)
            (groups if self.group_re.search(d) or len(d) < 2 or d in self.roles or d in self.ignore else named).append(x)
        return list(dict.fromkeys(named)), list(dict.fromkeys(groups))

    def card_text(self, p, k, present, compact=False):
        L = ["### %s%s" % (p["display"], "〔视点人物〕" if p["is_protagonist"] else "")]
        alias = [x for x in p["pieces"] if base_name(x) != p["display"]]
        if alias:
            L[0] += "（在场栏写作：%s）" % "、".join(dict.fromkeys(alias))
        if p["people"]:
            v, row = p["people"]
            L.append("- **身份／定位**（卷%s%s）：%s｜首现：%s" % (
                num_to_cn(v), row[5] if len(row) > 5 else "附录 A", row[1], row[2]))
            if row[3] and not compact:
                t, cut = self.upto(row[3], k)
                t, trimmed = _compact_trajectory(t)
                notes = []
                if cut:
                    notes.append("截至本章；晚于本章的分句已略")
                if trimmed:
                    notes.append("中段已略，留首现与近5节点")
                tag = ("〔%s〕" % "；".join(notes)) if notes else ""
                L.append("- **轨迹**%s：%s" % (tag, t or "本章之前无记录"))
            if row[4]:
                t, cut = self.upto(row[4], k)
                lab = "〔卷级口径；晚于本章的分句已略〕" if cut else "〔卷级口径〕"
                if "知" in row[4]:
                    lab += "〔「知／不知」为卷末状态，本章知情边界以细纲为准〕"
                L.append("- **声纹、所知与欲望**%s：%s" % (lab, t))
        if p["is_protagonist"]:
            stage_rows = self.manual.protagonist_stage_rows(self.V, k)
            if stage_rows:
                for r in stage_rows:
                    L.append("- **主角声纹·%s**：" % r[0])
                    L.append("  - 专属词与口癖：%s" % r[2])
                    L.append("  - 句法：%s" % r[3])
                    L.append("  - 情绪三档：%s" % r[4])
                    if not compact and len(r) > 5 and r[5].strip("—"):
                        L.append("  - 定稿正例：%s" % r[5])
            elif self.manual.periods and self.manual.protagonist_rows:
                # 章号早于第一期或落在分期间隙：不回退后期声纹，改为占位提示
                L.append("- **主角声纹**：〔本章所在期没有分期记录：沿用基础档〕")
        elif p["manual"]:
            r = p["manual"]
            L.append("- **基础档声纹**（手册表二；带章号标记已按本章落实）：")
            L.append("  - 称谓：%s" % resolve(r[1], self.V, k))
            L.append("  - 专属词与口癖：%s" % r[2])
            L.append("  - 句法：%s" % r[3])
            L.append("  - 情绪三档：%s" % r[4])
            if not compact and len(r) > 5 and r[5].strip("—"):
                L.append("  - 定稿正例：%s" % r[5])
        st, state = stage_text(p, self.V, k, self.stages, self.aliases)
        if state != "未分期":
            L.append("- **本期声纹（相对上一期变化）**：%s" % st)
        elif not p["is_protagonist"] and not compact:
            L.append("- **成长提示**：此人声纹尚未分期。心境按细纲「人物状态」与「最近经历」取，口癖句法沿基础档，不自行新增。")
        if not p["is_protagonist"] and not compact:
            ev = events(self, p, k)
            if ev:
                L.append("- **最近经历**（本章之前，至多两章）：" + "；".join(ev))
        if p["addr"] is not None:
            a = p["addr"]
            others, filtered = a[3] if len(a) > 3 else "—", False
            if others and others.strip("—- "):
                parts = [e.strip() for e in re.split(r"[；;]", others) if e.strip()]
                if len(present) > 1:
                    ents = [
                        e for e in parts
                        if any(
                            name in e for q in present if q is not p
                            for name in [q["display"]] + [x for x in q["keys"] if len(x) >= 2][:3]
                        )
                    ]
                    if ents:
                        others, filtered = "；".join(ents), True
                    elif not p["is_protagonist"] and len(parts) > 1:
                        others, filtered = "—（表列他人本章均不在场，已略）", True
                elif not p["is_protagonist"] and len(parts) > 1:
                    others, filtered = "—（表列他人本章均不在场，已略）", True
            L.append("- **称谓**（手册表一%s）：自称「%s」｜称%s：%s｜称其他人：%s" % (
                "，只列本章在场者" if filtered else "",
                resolve(a[1] if len(a) > 1 else "—", self.V, k),
                self.protagonist,
                resolve(a[2] if len(a) > 2 else "—", self.V, k),
                resolve(others, self.V, k),
            ))
        if p["kind"] == "未建档":
            L.append("- **无档**：手册与人物表均未收录。只按本章细纲写，不新增口癖与设定；需要台词先按声纹手册补建档。")
        return "\n".join(L)

    def state_text(self, lo, present):
        before = self.before(lo)
        L = []
        if before:
            v, n = before[0]
            ch = self.vols[v].chapters[n]
            L.append("- **上一章末**（%s，%s）：钩子「%s」" % (
                self.label(v, n), chapter_date(ch["f"].get("时间地点")), ch["f"].get("章末钩子", "—")))
            L.append("  （下章承接上章钩子时换写法、不逐字重出。）")
        st = []
        for v, n in before:
            ch = self.vols[v].chapters[n]
            if ch["f"].get("人物状态"):
                st.append("ch%d（%s）%s" % (n, chapter_date(ch["f"].get("时间地点")), ch["f"]["人物状态"]))
            if len(st) >= 3:
                break
        L.append(
            "- **主角状态线**（本章之前最近三次「人物状态」，由近及远）：" + "｜".join(st)
            if st else "- **主角状态线**：开卷第一章，此前无；以本章细纲与人物卡为准。"
        )
        for p in present:
            if p["is_protagonist"]:
                continue
            recent, total = [], 0
            for v, n in before:
                ch = self.vols[v].chapters[n]
                if any(match_key(tok, p.get("self_keys") or p["keys"], self.aliases) for tok in ch["names"]):
                    total += 1
                    if len(recent) < 3:
                        recent.append("ch%d（%s）" % (n, chapter_date(ch["f"].get("时间地点"))))
            L.append("- **%s**·此前同场：%s" % (
                p["display"],
                ("、".join(recent) + ("等共 %d 章" % total if total > 3 else "")) if total else "此前在场栏未见同场",
            ))
        return "\n".join(L)

    def clue_text(self, ids, lo, hi, full=False):
        o = self.vols[self.V]
        order = self.prefixes
        L = []

        def sort_key(cid):
            idx = order.index(cid[0]) if cid[0] in order else 99
            return (idx, int(cid[1:]))

        for cid in sorted(ids, key=sort_key):
            line = None
            for v in range(self.V, 0, -1):
                ov = self.vols.get(v)
                if ov and ov.ok and cid in ov.clues:
                    line = (v, ov.clues[cid])
                    break
            if line is None:
                L.append("- **%s**｜账本未收录（细纲附录未见此行；可查卷架构「四 线索账本」）" % cid)
            else:
                L.append("- **%s**｜账本（卷%s附录）：%s" % (cid, num_to_cn(line[0]), ledger_scoped(line[1], lo, full, self.prefixes)))
            hist, total = [], 0
            for v, n in self.before(lo):
                ch = self.vols[v].chapters[n]
                for frag in frags(ch, cid, self.prefixes):
                    total += 1
                    if len(hist) < 4:
                        hist.append("  - %s（%s）%s｜在场：%s" % (
                            self.label(v, n),
                            chapter_date(ch["f"].get("时间地点")),
                            frag_item(frag, cid, self.prefixes),
                            ch["f"].get("在场人物", "—"),
                        ))
            if total:
                L.append("  此前落点（由近及远，至多 4 条；共 %d 处；是否知情以原章为准）：" % total)
                L += hist
            now = [
                frag_item(frag, cid, self.prefixes)
                for n in range(lo, hi + 1) if n in o.chapters
                for frag in frags(o.chapters[n], cid, self.prefixes)
            ]
            L.append("  本章：%s" % ("；".join(now) if now else "线索栏未提"))
        return "\n".join(L)

    def pairs_text(self, present):
        if not self.manual.ok:
            return ""

        def who(side):
            ks = name_keys(side, self.ignore)
            for p in present:
                if p["kind"] == "有档" and (match_key(p["display"], ks, self.aliases) or match_key(side, p["keys"], self.aliases)):
                    return p
            return None

        out = []
        for r in self.manual.pairs:
            sides = [s.strip() for s in re.split(r"\s*[×x]\s*", r[0])]
            if len(sides) != 2:
                continue
            a, b = who(sides[0]), who(sides[1])
            if a is not None and b is not None and a is not b:
                out.append("- **%s**：用词——%s；句法——%s；称呼——%s；最小区分键——%s" % (r[0], r[1], r[2], r[3], r[4]))
        for l in self.manual.cross:
            m = re.match(r"^- (.+?) × (.+?)（[^）]*）：(.*)$", l)
            if not m:
                continue
            a, b = who(m.group(1)), who(m.group(2))
            if a is not None and b is not None and a is not b:
                out.append("- **%s × %s**（同场提醒）：%s" % (m.group(1), m.group(2), m.group(3)))
        return "\n".join(out)
