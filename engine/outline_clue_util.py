# -*- coding: utf-8 -*-
"""伏笔线索行章号提取共用工具（零模型额度，无内部依赖）。

背景：附录 B 线索行有两种并存的格式——chN 记法（ch7、ch16、46）与多卷用的裸数字列
（| S22 | 双套结＝修表匠的结法 | 7 | 16、46、68 | 71 | … |，表头契约见 ctx_lib.clue_row_re
与真实卷细纲附录 B：编号｜内容｜埋设章｜加强章｜回收/兑现章｜备注）。只认 chN 会 100% 漏掉裸数字行。

用法：
  from outline_clue_util import clue_chapters, chapter_nums
  ns = clue_chapters(rowtext)        # → 章号列表（去重升序）
  ns = chapter_nums("22、58；动作未辨 ch1")   # 单元格 → [22, 58, 1]（保持出现顺序）

判定口径（check_series 与大纲质检共用，避免两边各写一套而互相打架）：
  - 括注：只保留其中的章号交叉引用「18（前置 ch9、ch13）」，金额/日期/编号等注记整段剥除；
  - chN（含 chA—B 区间，不分大小写）、「第N章」（阿拉伯/中文数字，含「第40—42章」）一律是章号；
  - 裸数字 / 裸区间是章号，但下列不是：紧跟在字母、数字、连字符、小数点之后的（S22、E2-19、F.1），
    紧贴单位字的（1353年、12卷、3岁），以及隔一个空白后跟说明文字的（「1352 秋登神异象」「46 哈尔登先认出」）；
  - 「三 14—20、55—72」「四 1—6」这类带卷标的分句是跨卷引用，不算本卷章位。
"""
import re

# 括注（全角/半角，一层；嵌套由 _fold_parens 自内向外反复折叠）
_PAREN_INNER = re.compile(r"[（(][^（）()]*[）)]")
_CN_NUM = "〇零一二三四五六七八九十百千两"
# 括注里唯一值得保留的东西：章号交叉引用
_CH_TOKEN = re.compile(r"ch\s*\d+(?:\s*[—–\-~～至到]\s*(?:ch\s*)?\d+)?|第\s*[%s\d]+\s*[章回]" % _CN_NUM, re.IGNORECASE)
_CH_RANGE = re.compile(r"ch\s*(\d+)\s*[—–\-~～至到]\s*(?:ch\s*)?(\d+)", re.IGNORECASE)
_CH = re.compile(r"ch\s*(\d+)", re.IGNORECASE)
_DI_CH = re.compile(r"第\s*([%s\d]+)\s*(?:[—–\-~～至到]\s*(?:第\s*)?([%s\d]+)\s*)?[章回]" % (_CN_NUM, _CN_NUM))
# 裸数字/裸区间：不得紧跟在字母、数字、连字符、小数点之后（跳过 S22、C9、U3、E2-19、F.1 等编号与节号）
_BARE = re.compile(r"(?<![A-Za-z0-9\-.])(\d+)(?:\s*[—–\-~～至到]\s*(\d+))?")
_AFTER = re.compile(r"([\s　]*)([^\s\dA-Za-z0-9—–\-~～至到、,，;；|｜)）:：（(])")
# 紧贴数字的单位字：金额 / 日期 / 岁数 / 卷幕节款号，不是章号（「40章」「40回」另行放行）
_UNIT_CHARS = "年月日岁枚個人个次两兩贯貫文金銀银元塊块卷幕節节條条款款項项鎊镑镑點点倍层層樓楼間间號号"
# 隔一个空白后跟说明文字时，只有这些章位动词仍说明「前面的数字是章号」（「7 埋」「16 加强」）
_VERB_CHARS = "埋加强收推进加深兑现结清落立用现定封存反噬破设"
_LABEL_BEFORE = re.compile(r"[卷幕节節条款項项]\s*$")
# 跨卷引用分句：「三 14—20、55—72」「四 1—6」——卷标（中文数字）+ 章号，属于外卷
_CROSS_VOL_CLAUSE = re.compile(r"^\s*[%s]{1,3}\s*\d" % _CN_NUM)


def strip_paren_notes(text):
    """剥除全角括号注记 （…）（反复剥到剥净，兼容一层嵌套）。只想要「非注记文本」时用；抽章号请用 chapter_nums。"""
    t = str(text or "")
    while True:
        t2 = _PAREN_INNER.sub("", t)
        if t2 == t:
            return t
        t = t2


def _fold_parens(t):
    """括注折叠：括注内只保留章号交叉引用，其余（金额/日期/编号等注记）整段剥除；嵌套自内向外处理。"""
    for _ in range(8):
        m = _PAREN_INNER.search(t)
        if not m:
            return t
        keep = " ".join(x.group(0) for x in _CH_TOKEN.finditer(m.group(0)[1:-1]))
        t = t[:m.start()] + " " + keep + " " + t[m.end():]
    return t


def _to_int(s):
    """「40」「四十」「四十二」「一百零五」→ 整数；解析不了返回 None。"""
    s = (s or "").strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    digits = {"〇": 0, "零": 0, "一": 1, "二": 2, "两": 2, "兩": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9}
    units = {"十": 10, "百": 100, "千": 1000}
    total, num = 0, 0
    for ch in s:
        if ch in digits:
            num = digits[ch]
        elif ch in units:
            total += (num or 1) * units[ch]
            num = 0
        else:
            return None
    return total + num


def chapter_nums(text, max_span=200):
    """单元格/行文本 → 章号列表（保持出现顺序，去重）。判定口径见模块说明。

    形如「1353—03」的日期碎片、跨度异常的区间整体丢弃，不当作章号。
    """
    t = _fold_parens(str(text or ""))
    out, seen = [], set()

    def add(n):
        if n is not None and n not in seen:
            seen.add(n)
            out.append(n)

    def add_range(a, b=None):
        if b is None:
            add(a)
            return
        if a is not None and b is not None and a <= b and b - a <= max_span:
            for x in range(a, b + 1):
                add(x)

    spent = []  # 已被 ch 记法 / 第N章消费掉的字符区间，裸扫不再重复命中
    for rx in (_CH_RANGE, _CH, _DI_CH):
        for m in rx.finditer(t):
            spent.append(m.span())
            vals = [_to_int(g) for g in m.groups() if g]
            if len(vals) >= 2:
                add_range(vals[0], vals[1])
            elif vals:
                add(vals[0])

    for m in _BARE.finditer(t):
        if any(m.start() < e and m.end() > s for s, e in spent):
            continue
        if _LABEL_BEFORE.search(t[:m.start()]):  # 「卷 3」「幕 2」：卷幕号不是章号
            continue
        ma = _AFTER.match(t, m.end())
        if ma:
            gap, nxt = ma.group(1), ma.group(2)
            if not gap and nxt in "章回":
                pass  # 「40章」「5—7章」：紧贴章位单位字，是章号
            elif gap:
                if nxt not in _VERB_CHARS:  # 「1352 秋登神异象」「46 哈尔登先认出」：数字后面是说明文字
                    continue
            elif nxt in _UNIT_CHARS:  # 「1353年」「12卷」「3岁」
                continue
        add_range(int(m.group(1)), int(m.group(2)) if m.group(2) else None)
    return out


def _row_cells(text):
    """表格行 → 单元格列表（去首尾 | 再切分）；非表格行返回 None。"""
    s = text.strip()
    if not (s.startswith("|") and s.endswith("|") and len(s) > 1):
        return None
    return [c.strip() for c in s[1:-1].split("|")]


def clue_chapters(text):
    """线索行文本 → 章号列表（去重升序）。

    - 表格行只取章号列（≥5 格取第 3—5 格：埋设/加强/回收；4 格取第 3—4 格），
      跳过编号格、内容格与末尾备注/公平性格，防把备注里的 E2-19、年份等杂号当章号；
      带卷标的分句（「三 14—20」）是跨卷引用，不算本卷章位；
    - 其余行式（B.2/B.3 条目行等）全文提取。
    """
    t = _fold_parens(text)
    cells = _row_cells(t)
    if cells and len(cells) >= 5:
        picked = cells[2:5]
    elif cells and len(cells) == 4:
        picked = cells[2:4]
    else:
        picked = [t]
    kept = [cl for c in picked for cl in re.split(r"[；;]", c) if not _CROSS_VOL_CLAUSE.match(cl)]
    return sorted(set(chapter_nums("；".join(kept))))
