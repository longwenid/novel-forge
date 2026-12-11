# -*- coding: utf-8 -*-
"""伏笔线索行章号提取共用工具（零模型额度，无内部依赖）。

背景：附录 B 线索行有两种并存的格式——chN 记法（ch7、ch16、46）与多卷用的裸数字列
（| S22 | 双套结＝修表匠的结法 | 7 | 16、46、68 | 71 | … |，表头契约见 ctx_lib.clue_row_re
与真实卷细纲附录 B：编号｜内容｜埋设章｜加强章｜回收/兑现章｜备注）。只认 chN 会 100% 漏掉裸数字行。

用法：
  from outline_clue_util import clue_chapters, strip_paren_notes
  ns = clue_chapters(rowtext)   # → 章号列表（去重升序）
"""
import re

_PAREN = re.compile(r"（[^（）]*）")
_CH_RANGE = re.compile(r"ch\s*(\d+)\s*[—–-]\s*(?:ch\s*)?(\d+)")
_CH = re.compile(r"ch\s*(\d+)")
_BARE_RANGE = re.compile(r"(?<![A-Za-z0-9])(\d+)\s*[—–-]\s*(\d+)")
# 裸数字须不紧跟在字母/数字/连字符之后：跳过 S22、C9、U3 等编号与 E2-19 类后缀，防把杂号当章号
_BARE = re.compile(r"(?<![A-Za-z0-9-])(\d+)")


def strip_paren_notes(text):
    """剥除全角括号注记 （…）（反复剥到剥净，兼容一层嵌套），防止把金额/日期等注记数字当章号。"""
    t = str(text or "")
    while True:
        t2 = _PAREN.sub("", t)
        if t2 == t:
            return t
        t = t2


def _row_cells(text):
    """表格行 → 单元格列表（去首尾 | 再切分）；非表格行返回 None。"""
    s = text.strip()
    if not (s.startswith("|") and s.endswith("|") and len(s) > 1):
        return None
    return [c.strip() for c in s[1:-1].split("|")]


def _add_range(out, a, b, max_span=200):
    if 0 <= b - a <= max_span:
        out.update(range(a, b + 1))
    else:  # 跨度过大（如 1353—03 类日期碎片）不展开，仅留两端
        out.update((a, b))


def clue_chapters(text):
    """线索行文本 → 章号列表（去重升序）。

    - 表格行只取第 3—5 格章号列（埋设/加强/回收，列契约同 check_series.ledger），
      跳过编号格与末尾备注/公平性格，防把备注里的 E2-19、年份等杂号当章号；
    - 其余行式（条目行等）全文提取；
    - 识别 chN 记法（含 ch7—16 / ch7—ch16 区间）与裸数字/顿号列表/范围（9—10）；
    - 先剥全角括号注记 （…），防把金额/日期当章号。
    """
    t = strip_paren_notes(text)
    cells = _row_cells(t)
    if cells and len(cells) >= 5:
        t = "、".join(cells[2:5])
    out = set()
    for m in _CH_RANGE.finditer(t):
        _add_range(out, int(m.group(1)), int(m.group(2)))
    rest = _CH_RANGE.sub(" ", t)
    for m in _BARE_RANGE.finditer(rest):
        _add_range(out, int(m.group(1)), int(m.group(2)))
    rest = _BARE_RANGE.sub(" ", rest)
    out.update(int(m.group(1)) for m in _CH.finditer(rest))
    rest = _CH.sub(" ", rest)  # chN 数字紧跟字母本就不会被裸扫命中，替换只为语义清晰
    out.update(int(m.group(1)) for m in _BARE.finditer(rest))
    return sorted(out)
