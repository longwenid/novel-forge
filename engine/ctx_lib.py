# -*- coding: utf-8 -*-
"""Novel Forge 共用解析库（零模型额度，100% 配置驱动，无特定小说耦合）。

原则：单一事实源只读不改；一切按需上下文由脚本机械摘出，不另存副本。
支持任意卷数、任意幕数/章数，缺失可选文档时优雅降级不崩溃。
"""
import io
import re
from pathlib import Path

from config_loader import BookConfig, cn_to_num, load_config, num_to_cn

HEAD = re.compile(r"^(#+)\s*(.*?)\s*$")
CHAPTER = re.compile(r"^###\s*第\s*(\d+)\s*章\s*《([^》]+)》\s*(（[^）]*）)?")
ACT = re.compile(r"^##\s*第\s*([〇零一二三四五六七八九十百\d]+)\s*幕[「『\"“]([^」』\"”]+)[」』\"”][（(]\s*第?\s*(\d+)\s*[—\-–～至]+\s*(\d+)\s*章?[）)]")
DATE = re.compile(r"(?:(\d{4})-)?(\d{1,2})-(\d{1,2})")
SEP = re.compile(r"^:?-{2,}:?$")
OPEN, CLOSE = "（(〔[「『", "）)〕]」』"


def read_text(p):
    with io.open(p, encoding="utf-8") as f:
        return f.read().replace("\r\n", "\n")


def read_lines(p):
    return read_text(p).split("\n")


def norm(s):
    """标题归一：去空白；阿拉伯编号去掉点（3.1→31）；中文编号后的标点去掉。"""
    s = re.sub(r"[\s　]+", "", str(s))
    m = re.match(r"^\d+(?:\.\d+)*", s)
    if m:
        s = m.group(0).replace(".", "") + s[m.end():]
    return re.sub(r"^[〇一二三四五六七八九十百]+[、.．:：]", lambda mm: mm.group(0)[:-1], s)


def make_code_regexes(prefixes="SCRU"):
    px = re.escape(prefixes or "SCRU")
    code_re = re.compile(r"([%s])(\d+)(?!\d)" % px)
    range_re = re.compile(r"([%s])(\d+)\s*[—\-–～]\s*(?:([%s]))?(\d+)" % (px, px))
    return code_re, range_re


def codes(text, prefixes="SCRU"):
    """文本里出现的线索编号集合（区间展开）。"""
    code_re, range_re = make_code_regexes(prefixes)
    out = set()

    def rep(m):
        p, q = int(m.group(2)), int(m.group(4))
        if q >= p and q - p < 200:
            out.update("%s%d" % (m.group(1), k) for k in range(p, q + 1))
        return " "

    range_re.sub(rep, str(text or ""))
    out.update(m.group(1) + m.group(2) for m in code_re.finditer(str(text or "")))
    return out


class Doc:
    """Markdown 文档按标题精确取节。"""

    def __init__(self, path):
        self.path = Path(path) if path else Path("__missing__")
        self.exists = self.path.exists() and self.path.is_file()
        self.lines = read_lines(self.path) if self.exists else []
        self.heads = [
            (i, len(m.group(1)), m.group(2))
            for i, l in enumerate(self.lines)
            for m in [HEAD.match(l)]
            if m
        ]

    def find(self, level, *keys, lo=0, hi=None):
        ks = [norm(k) for k in keys]
        hi = len(self.lines) if hi is None else hi
        return [
            h for h in self.heads
            if h[1] == level and lo <= h[0] < hi and all(k in norm(h[2]) for k in ks)
        ]

    def span(self, level, *keys, lo=0, hi=None):
        hits = self.find(level, *keys, lo=lo, hi=hi)
        if len(hits) != 1:
            cand = [
                "L%d %s" % (h[0] + 1, h[2][:30])
                for h in self.heads
                if h[1] == level and lo <= h[0] < (hi or len(self.lines))
            ][:14]
            raise KeyError(
                "%s：第 %d 级标题按 %s 命中 %d 处（应恰 1 处）；候选：%s"
                % (self.path.name, level, "/".join(keys), len(hits), "；".join(cand))
            )
        i = hits[0][0]
        j = next((h[0] for h in self.heads if h[0] > i and h[1] <= level), len(self.lines))
        return i, j

    def section(self, level, *keys, lo=0, hi=None):
        if not self.exists:
            return ""
        i, j = self.span(level, *keys, lo=lo, hi=hi)
        return "\n".join(self.lines[i:j]).strip("\n")

    def section_optional(self, level, *keys, lo=0, hi=None):
        try:
            return self.section(level, *keys, lo=lo, hi=hi)
        except KeyError:
            return ""

    def subsections(self, level, *parent_keys):
        if not self.exists:
            return []
        try:
            a, b = self.span(level - 1, *parent_keys)
        except KeyError:
            return []
        out = []
        for h in (x for x in self.heads if a < x[0] < b and x[1] == level):
            e = next((x[0] for x in self.heads if x[0] > h[0] and x[1] <= level), b)
            out.append((h[2], "\n".join(self.lines[h[0]:e]).strip("\n")))
        return out


def table_rows(lines):
    """Markdown 表格行 → [[格, …], …]（去分隔行）。"""
    rows = []
    for l in lines:
        s = l.strip()
        if s.startswith("|") and s.endswith("|") and len(s) > 1:
            c = [x.strip() for x in s[1:-1].split("|")]
            if c and all(SEP.match(x) for x in c if x):
                continue
            rows.append(c)
    return rows


def _split_top(cell, seps):
    out, buf, depth = [], "", 0
    for ch in cell:
        if ch in OPEN:
            depth += 1
        elif ch in CLOSE:
            depth = max(0, depth - 1)
        if depth == 0 and ch in seps:
            out.append(buf)
            buf = ""
        else:
            buf += ch
    out.append(buf)
    return out


def split_names(cell):
    """在场人物栏 → 人名片段：括注内不拆；按标点及连词拆开。"""
    cell = re.sub(r"\s", "", cell or "")
    out = []
    for t in _split_top(cell, "、，,；;／/"):
        out.extend(_split_top(t, "与和及等"))
    return [t.strip("。．.；;，,、") for t in out if t.strip("。．.；;，,、")]


def name_keys(cell, ignore=None):
    """姓名／角色栏 → 匹配键（全名、姓、名、带引号别名）。"""
    ign = set(ignore or ("等", "众人", "若干", "—", "–", "·"))
    keys = []
    main, _, rest = str(cell).partition("（")
    for part in re.split(r"[／/、]", main):
        part = re.split(r"[「『\[〔]", part)[0].strip(" *「」")
        if not part or part in ign:
            continue
        keys.append(part)
        if "·" in part:
            keys.extend(p for p in part.split("·") if p)
    full = main + "（" + rest if rest else main
    for q in re.findall(r"[「“『]([^」”』]{2,12})[」”』]", full):
        keys.append(q)
        keys.extend(p for p in q.split("·") if p)
    return list(dict.fromkeys(keys))


def _whole(k, t):
    if k == t:
        return True
    if "·" in t:
        return k in t.split("·")
    return t.endswith(k) and len(t) <= len(k) + 2


def match_key(token, keys, aliases=None):
    """片段是否指向 keys 所指人物；返回命中的最长键或 None。"""
    al = aliases or {}
    t = re.sub(r"[（(〔\[「『].*$", "", str(token)).strip()
    t = al.get(t, t)
    if "／" in t or "/" in t:
        return next((m for m in (match_key(p, keys, al) for p in re.split(r"[／/]", t) if p.strip()) if m), None)
    fulls = [k for k in keys if "·" in k]
    best = None
    for k in keys:
        if len(k) >= 2 and (_whole(k, t) or (len(t) >= 2 and _whole(t, k))):
            tp = t.split("·")
            if (
                len(tp) > 1
                and "·" not in k
                and any(x.split("·")[-1] == tp[-1] for x in fulls)
                and not any(x.split("·")[0] == tp[0] for x in fulls)
            ):
                continue
            if best is None or len(k) > len(best):
                best = k
        elif len(k) == 1 and best is None and (
            t == k
            or ("·" not in t and len(t) == 2 and t.endswith(k))
            or ("·" in t and t.split("·")[-1] == k)
        ):
            best = k
    return best


def display_name(token):
    return re.sub(r"[（(〔\[「『].*$", "", str(token)).strip() or str(token)


_CH_NUM_CLS = r"〇零一二三四五六七八九十百千两\d"
# 轨迹里的章号记法：ch40 / ch9-40｜第40章 / 第四十章 / 第40—42章｜40章 / 40—42章
CH_REF_RES = (
    re.compile(r"ch\s*(\d+)(?:\s*[—–\-~～至到]\s*(?:ch\s*)?(\d+))?", re.IGNORECASE),
    re.compile(r"第\s*([%s]+)\s*(?:[—–\-~～至到]\s*(?:第\s*)?([%s]+)\s*)?[章回]" % (_CH_NUM_CLS, _CH_NUM_CLS)),
    re.compile(r"(?<![A-Za-z0-9])(\d+)\s*(?:[—–\-~～至到]\s*(\d+)\s*)?章"),
)
CH_REF_RE = CH_REF_RES[0]  # 兼容旧名


def _ch_refs(text):
    """片段中出现的全部章号（区间两端都算）。

    记法认不全等于 fail-open：「第四十章」「第40—42章」「40章后」识别不到就会整句原样保留，
    把未来章位泄给写手章包。"""
    out = []
    for rx in CH_REF_RES:
        for m in rx.finditer(str(text)):
            for g in m.groups():
                if g:
                    v = cn_to_num(g)
                    if v is not None:
                        out.append(v)
    return out


def upto_k(text, k):
    """轨迹「截至第 k 章」机械截取：含晚于 k 的章号分句去掉。"""
    out = []
    for seg in re.split(r"[；;。]", str(text)):
        seg = seg.strip()
        if not seg:
            continue
        refs = _ch_refs(seg)
        if refs and max(refs) > k:
            pieces = [p.strip() for p in re.split(r"[、，,]", seg) if p.strip()]
            if len(pieces) > 1 and any(_ch_refs(p) for p in pieces):
                keep = [p for p in pieces if _ch_refs(p) and max(_ch_refs(p)) <= k]
                if keep:
                    out.append("、".join(keep))
            continue
        out.append(seg)
    return "；".join(out)


_LABELED_CH_LIST_RE = re.compile(
    r"(在场章|架构出场章|出场章|首现章|首现|末见)\s*[:：]?\s*"
    r"(\d[\d\s]*(?:[—–\-~～至到]\s*\d+)?(?:\s*[、，,]\s*\d+(?:\s*[—–\-~～至到]\s*\d+)?)*)"
)


def ch_notate(text):
    """轨迹 / 账本文本里跟在「在场章」「架构出场章」「首现」等标签后的裸数字章位 → ch 记法。

    升级前落盘的附录 A 行（「在场章 5—7、12」）不会被重新生成（ctx_integ.build 对已存在的 _附录.part*.md
    不覆盖），而 upto_k 只认带前缀的章号；在消费方读入时补前缀，这些章位才能按本章进度截断。
    """
    return _LABELED_CH_LIST_RE.sub(
        lambda m: m.group(1) + " " + re.sub(r"\d+", lambda x: "ch" + x.group(0), m.group(2)), str(text or "")
    )


def chapter_date(text):
    m = DATE.search(text or "")
    return "%s-%02d-%02d" % (m.group(1) or "····", int(m.group(2)), int(m.group(3))) if m else "—"


def y_blocks(text):
    """守则语域小节 → {Y1: 文本, …}。"""
    blocks, cur = {}, None
    for l in text.split("\n"):
        m = re.match(r"^\*\*(Y\d+)", l)
        if m:
            cur = m.group(1)
            blocks[cur] = [l]
        elif cur:
            blocks[cur].append(l)
    return {k: "\n".join(v).strip("\n") for k, v in blocks.items()}


def filter_bullets(text, wanted, intro=True):
    """「- **键**：…」列表只留 wanted 前缀匹配项。"""
    out = []
    for l in text.split("\n"):
        m = re.match(r"^- \*\*([^*]+)\*\*", l)
        if m:
            if any(m.group(1).startswith(w) for w in wanted):
                out.append(l)
        elif intro:
            out.append(l)
    return "\n".join(out).strip("\n")


class Outline:
    """某卷细纲：chapters[n]、acts[m]、people、clues、glossary、preamble。"""

    def __init__(self, volume, cfg=None):
        self.cfg = cfg or load_config()
        self.volume = int(volume)
        self.path = self.cfg.volume_outline_path(self.volume)
        self.doc = Doc(self.path)
        self.ok = self.doc.exists
        self.chapters, self.acts, self.appendix, self.people, self.clues = {}, {}, {}, [], {}
        self.glossary = ""
        self.preamble = ""
        if not self.ok:
            return
        fields = self.cfg.style["outline_fields"]
        field_re = re.compile(r"^- \*\*(%s)\*\*：(.*)$" % "|".join(re.escape(f) for f in fields))
        inline_ch_re = re.compile(
            r"^-\s+\*\*第\s*(\d+)\s*章\s*《(.+?)》\*\*\s*(?:〔([^〕]+)〕)?\s*[：:]\s*(.+)$"
        )
        prefixes = self.cfg.style.get("clue_prefixes", "SCRU")
        L = self.doc.lines
        act, cur = 0, None
        seen_act_heading = False
        for i, l in enumerate(L):
            m = ACT.match(l)
            if m:
                act_num = cn_to_num(m.group(1)) or (len(self.acts) + 1)
                act = act_num
                seen_act_heading = True
                self.acts[act] = dict(title=l.strip()[3:], lo=int(m.group(3)), hi=int(m.group(4)), line=i)
                cur = None
                continue
            if l.startswith("## "):
                act, cur = 0, None
                continue
            m = CHAPTER.match(l)
            if m and (act or not seen_act_heading):
                chn = int(m.group(1))
                eff_act = act or self.cfg.act_of_chapter(self.volume, chn)
                cur = dict(n=chn, name=m.group(2), suffix=(m.group(3) or "").strip("（）"), act=eff_act, line=i, f={})
                self.chapters[chn] = cur
                continue
            # 兼容单行紧凑细纲：- **第891章《标题》**〔时间〕：剧情；**钩子**：...；**台账**：...
            mi = inline_ch_re.match(l.strip())
            if mi:
                chn = int(mi.group(1))
                eff_act = act or self.cfg.act_of_chapter(self.volume, chn)
                body_str = mi.group(4).strip()
                time_loc = (mi.group(3) or "").strip()
                hook_txt, ledger_txt, plot_txt = "", "", body_str
                hm = re.search(r"[；;！!。]?\s*\*\*(?:章末)?钩子\*\*\s*[：:]\s*(.+)", body_str)
                if hm:
                    plot_txt = body_str[:hm.start()].strip("；;。 ")
                    rest = hm.group(1).strip()
                    lm = re.search(r"[；;！!。]?\s*\*\*(?:台账|人物状态)\*\*\s*[：:]\s*(.+)", rest)
                    if lm:
                        hook_txt = rest[:lm.start()].strip("；;。 ")
                        ledger_txt = lm.group(1).strip("。 ")
                    else:
                        hook_txt = rest.strip("。 ")
                else:
                    lm = re.search(r"[；;！!。]?\s*\*\*(?:台账|人物状态)\*\*\s*[：:]\s*(.+)", body_str)
                    if lm:
                        plot_txt = body_str[:lm.start()].strip("；;。 ")
                        ledger_txt = lm.group(1).strip("。 ")
                cur = dict(
                    n=chn, name=mi.group(2).strip(), suffix="", act=eff_act, line=i, inline=True,
                    f={
                        "时间地点": time_loc,
                        "在场人物": self.cfg.book.get("protagonist", ""),
                        "剧情": plot_txt,
                        "线索": "",
                        "人物状态": ledger_txt,
                        "章末钩子": hook_txt,
                    },
                )
                self.chapters[chn] = cur
                continue
            m = field_re.match(l)
            if m and cur is not None:
                cur["f"][m.group(1)] = m.group(2).strip()
        for n, ch in self.chapters.items():
            if ch.get("inline"):
                ch["raw"] = L[ch["line"]].strip()
            else:
                end = next((h[0] for h in self.doc.heads if h[0] > ch["line"]), len(L))
                while end > ch["line"] + 1 and not L[end - 1].strip():
                    end -= 1
                ch["raw"] = "\n".join(L[ch["line"]:end]).strip("\n")
            ch["codes"] = codes(ch["f"].get("线索", ""), prefixes)
            ch["names"] = split_names(ch["f"].get("在场人物", ""))
        for h in self.doc.heads:
            if h[1] == 2 and norm(h[2]).startswith("附录"):
                m = re.match(r"附录\s*([A-Z])", h[2])
                if m:
                    j = next((x[0] for x in self.doc.heads if x[0] > h[0] and x[1] <= 2), len(L))
                    self.appendix[m.group(1)] = (h[0], j)
        if "A" in self.appendix:
            a, b = self.appendix["A"]
            self.people = [(r + [""] * 6)[:6] for r in table_rows(L[a:b]) if len(r) >= 4 and r[0] != "姓名"]
            for row in self.people:
                row[5] = "附录 A"
        extra = self.cfg.volume_work_dir(self.volume) / "ctx_cards_extra.md"
        if extra.exists():
            added = [(r + [""] * 6)[:6] for r in table_rows(read_lines(extra)) if len(r) >= 4 and r[0] != "姓名"]
            for row in added:
                row[5] = "补充人物卡"
            self.people += added
        clue_row_re = re.compile(r"^\|\s*([%s])\s*(\d+)\s*\|" % re.escape(prefixes))
        clue_bul_re = re.compile(r"^- ([%s]\d+)" % re.escape(prefixes))
        for letter in ("B", "D"):
            if letter in self.appendix:
                a, b = self.appendix[letter]
                for i in range(a, b):
                    m = clue_row_re.match(L[i])
                    if m and m.group(1) + m.group(2) not in self.clues:
                        self.clues[m.group(1) + m.group(2)] = L[i].strip()
                    m = clue_bul_re.match(L[i].strip())
                    if m and m.group(1) not in self.clues:
                        self.clues[m.group(1)] = L[i].strip()
        usage = self.doc.section_optional(2, "使用说明")
        for it in re.split(r"\n(?=\d+\. )", usage):
            if it.strip() and "术语" in it.split("\n")[0]:
                self.glossary = it.strip()
        self.preamble = self.doc.section_optional(2, "卷首")

    def label(self, n):
        ch = self.chapters[n]
        return "卷%s ch%d《%s》" % (num_to_cn(self.volume), n, ch["name"])


# 章位表规范列序（模板）：章号｜章名｜日期｜地点｜在场人物｜事件｜线索｜章末钩子｜标记。
# 下游一律按 r[0..8] 取值（幕末钩子 r[7]、日期 r[2]、他人视角标记 r[8]…）；用户自定义模板挪动或改名列时，
# Arch 构造即按表头把各行归一到这个列序，否则「线索」列会被当成「章末钩子」写进幕信息与修单。
_ARCH_COLS = (
    ("章号", ("章号", "章")),
    ("章名", ("章名", "标题")),
    ("日期", ("日期", "时间")),
    ("地点", ("地点", "场景")),
    ("在场人物", ("在场人物", "在场", "人物")),
    ("事件", ("事件", "剧情")),
    ("线索", ("线索",)),
    ("章末钩子", ("章末钩子", "钩子")),
    ("标记", ("标记", "备注")),
)


def arch_col_order(rows):
    """章位表表头 → 各规范列在物理行里的下标；表头缺失或九列认不全返回 None（调用方保持物理列序）。

    先按整格相等匹配，再按「别名（两字以上）包含于格名」匹配：「钩子句」「章末钩子（悬念）」「章名（暂定）」都能认。
    """
    header = next((r for r in rows if r and r[0].strip() in ("章", "章号")), None)
    if not header:
        return None
    cells = [c.strip() for c in header]
    used, order = set(), []
    for _name, aliases in _ARCH_COLS:
        hit = next((i for i, c in enumerate(cells) if i not in used and c in aliases), None)
        if hit is None:
            hit = next((i for i, c in enumerate(cells) if i not in used and any(len(a) > 1 and a in c for a in aliases)), None)
        if hit is None:
            return None
        used.add(hit)
        order.append(hit)
    return order


def _arch_normalize_row(r, order):
    """物理行 → 规范列序行（未映射的多余列接在末尾；行短于表头的单元格补空串）。"""
    if not order:
        return r
    return [r[i] if i < len(r) else "" for i in order] + [c for j, c in enumerate(r) if j not in set(order)]


class Arch:
    """某卷架构：〇 口径、一 幕表、二 章位表、三 人物表、四 线索账本、五 接口卡、六 待作者定项。"""

    KEYS = {"〇": "使用口径", "一": "幕表", "二": "章位表", "三": "人物表", "四": "线索账本", "五": "接口卡", "六": "待作者定项"}

    def __init__(self, volume, cfg=None):
        self.cfg = cfg or load_config()
        self.volume = int(volume)
        self.path = self.cfg.volume_arch_path(self.volume)
        self.doc = Doc(self.path)
        self.ok = self.doc.exists
        self.rows, self.parts, self.sec, self.phases, self.act_ranges = {}, {}, {}, [], []
        self.cols_normalized = False  # 章位表是否已按表头归一到规范列序
        if not self.ok:
            return
        self.sec = {k: self.doc.section_optional(2, v) for k, v in self.KEYS.items()}
        if not self.sec.get("〇"):
            self.sec["〇"] = self.doc.section_optional(2, "〇")
        arch_rows = table_rows(self.sec.get("二", "").split("\n"))
        order = arch_col_order(arch_rows)
        self.cols_normalized = order is not None
        need = len(order) if order else 9
        for r in arch_rows:
            key = (r[order[0]] if order else r[0]).strip()  # 章号列被挪走时也能认出数据行
            if len(r) >= need and key.isdigit():
                self.rows[int(key)] = _arch_normalize_row(r, order)
        sec0 = self.sec.get("〇", "")
        for para in re.split(r"\n\s*\n", sec0):
            m = re.match(r"^\*\*(.+?)\*\*", para.strip())
            if m:
                self.parts[m.group(1)] = para.strip()
        # 兼容 `### 小节名` 写法（如 `### 本卷禁写`）
        cur_sub_k, cur_sub_buf = None, []
        for ln in sec0.split("\n"):
            if ln.startswith("### "):
                if cur_sub_k and cur_sub_k not in self.parts:
                    self.parts[cur_sub_k] = "\n".join(cur_sub_buf).strip()
                cur_sub_k = ln[4:].strip()
                cur_sub_buf = [ln]
            elif cur_sub_k:
                cur_sub_buf.append(ln)
        if cur_sub_k and cur_sub_k not in self.parts:
            self.parts[cur_sub_k] = "\n".join(cur_sub_buf).strip()
        body = self.parts.get("能力边界与消耗", "") or self.parts.get("能力边界", "")
        for m in re.finditer(r"^- ([^：\n]+)（[^）]*?ch\s*(\d+)[^）]*）：", body, re.M):
            b = body.find("\n- ", m.start() + 1)
            self.phases.append([m.group(1).strip(), int(m.group(2)), 99999, body[m.start():(b if b > 0 else len(body))].strip()])
        for i in range(len(self.phases) - 1):
            self.phases[i][2] = self.phases[i + 1][1] - 1
        # 动态读取幕表起止章（不再写死 5 幕 × 18 章）
        for r in table_rows(self.sec.get("一", "").split("\n")):
            if len(r) >= 4:
                m_idx = cn_to_num(r[0])
                nums_ = re.findall(r"\d+", r[2].split("（")[0].split("(")[0])
                if m_idx is not None and len(nums_) >= 2:
                    self.act_ranges.append((m_idx, int(nums_[0]), int(nums_[-1])))

    def acts(self):
        return self.act_ranges if self.act_ranges else self.cfg.volume_acts(self.volume)

    def phase_text(self, k):
        idx = next((i for i, p in enumerate(self.phases) if p[1] <= k <= p[2]), None)
        return "\n".join(p[3] for p in self.phases[max(0, (idx or 0) - 1):(idx or 0) + 1]) if idx is not None else ""

    def is_other_pov(self, k):
        marker = self.cfg.features.get("other_pov_marker", "他人视角")
        r = self.rows.get(k)
        return bool(r and marker in (r[1] + r[8]))


class Manual:
    """声纹对表手册（可选；不存在时安全降级）。"""

    def __init__(self, cfg=None):
        self.cfg = cfg or load_config()
        self.doc = Doc(self.cfg.path("voice_manual"))
        self.ok = self.doc.exists
        self.intro, self.address, self.protagonist_rows, self.others = [], {}, [], []
        self.periods = self.cfg.style.get("protagonist_periods") or []
        self.pairs, self.cross, self.build_fmt, self.mask_test = [], [], "", ""
        if not self.ok:
            return
        protag = self.cfg.book.get("protagonist", "主角")
        s2 = self.doc.section_optional(2, "表二")
        self.intro = [l for l in s2.split("\n") if l.strip() and not l.strip().startswith("|")]
        addr_sec = self.doc.section_optional(3, "称谓总表") or self.doc.section_optional(2, "表一")
        self.address = {r[0]: r for r in table_rows(addr_sec.split("\n")) if r and r[0] != "说话者"}
        rows = [r + [""] * 6 for r in table_rows(s2.split("\n")) if r and r[0] != "角色"]
        self.protagonist_rows = [r for r in rows if protag and r[0].startswith(protag)]
        self.others = [r for r in rows if not (protag and r[0].startswith(protag))]
        s5 = self.doc.section_optional(2, "区分表")
        self.pairs = [r + [""] * 5 for r in table_rows(s5.split("\n")) if r and r[0] != "对" and "×" in r[0]]
        self.cross = [l for l in s5.split("\n") if re.match(r"^- .+×.+", l)]
        self.build_fmt = self.doc.section_optional(2, "建档格式")
        self.mask_test = self.doc.section_optional(2, "遮名测试")

    def protagonist_stage_rows(self, volume, k):
        if not self.protagonist_rows:
            return []
        if not self.periods:
            return self.protagonist_rows
        matched = []
        for item in self.periods:
            name = str(item.get("name") or "")
            if not name:
                continue  # 没有期名的分段条目不参与匹配（空串会命中所有行）
            v_lo = int(item.get("vol_min", 1))
            v_hi = int(item.get("vol_max", 999))
            c_lo = int(item.get("ch_min", 1))
            c_hi = int(item.get("ch_max", 99999))
            if (v_lo, c_lo) <= (volume, k) <= (v_hi, c_hi):
                matched.extend(r for r in self.protagonist_rows if name in r[0])
        if matched:
            return matched
        # 命中期为空（首期之前 / 分期间隙 / 末期之后）不能返回空表：主角没有可沿用的「基础档」行时，
        # 主角卡只剩一行占位、没有口癖 / 句法 / 情绪——而开篇几章恰恰最需要声纹。回退顺序都不会取到尚未开始的后期：
        # ① 手册里不带期名的主角行（作者写的基础档）；② 最近一个已经开始的分期（声纹停在上一期）；③ 首期。
        names = [str(it.get("name") or "") for it in self.periods if it.get("name")]
        base = [r for r in self.protagonist_rows if not any(n in r[0] for n in names)]
        if base:
            return base
        started = [
            it for it in self.periods
            if it.get("name") and (int(it.get("vol_min", 1)), int(it.get("ch_min", 1))) <= (volume, k)
        ]
        if started:
            last = str(started[-1]["name"])
            rows = [r for r in self.protagonist_rows if last in r[0]]
            if rows:
                return rows
        first = next((str(it["name"]) for it in self.periods if it.get("name")), "")
        return [r for r in self.protagonist_rows if first and first in r[0]]
