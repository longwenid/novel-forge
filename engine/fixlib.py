# -*- coding: utf-8 -*-
"""Novel Forge 修订单辅助 DSL（零模型额度，100% 配置驱动）。

在修订单开头写 `from fixlib import *`（由 apply_fixes.py 注入当前项目上下文）。
路径简写支持：@volN/...、@N/...、@一/...（中文卷号）及相对项目根路径。
函数：
  line(rel, prefix) / note(rel, prefix)  按行首精确取唯一一行
  app(rel, prefix, tail)                 表格行末格追加内容
  sub(rel, prefix, old, new)             行内定点单处替换
  subs(rel, prefix, [(old, new), ...])   同行多处替换合为一条
  after(rel, prefix, extra)              在唯一匹配行后插入若干行
"""
import io
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_loader import load_config  # noqa: E402

_ACTIVE_CFG = None


def bind_config(cfg):
    global _ACTIVE_CFG
    _ACTIVE_CFG = cfg


def _cfg():
    global _ACTIVE_CFG
    if _ACTIVE_CFG is None:
        _ACTIVE_CFG = load_config()
    return _ACTIVE_CFG


def _real(rel):
    return str(_cfg().resolve_at_path(rel))


def lines(rel):
    return io.open(_real(rel), encoding="utf-8").read().replace("\r\n", "\n").split("\n")


def line(rel, prefix):
    hits = [ln for ln in lines(rel) if ln.startswith(prefix)]
    if len(hits) != 1:
        raise SystemExit("%s 里「%s」命中 %d 行（应 1 行）" % (rel, prefix, len(hits)))
    return hits[0]


note = line


def app(rel, prefix, tail):
    ln = line(rel, prefix)
    if not ln.rstrip().endswith("|"):
        raise SystemExit("%s「%s」不是以「|」收尾的表格行" % (rel, prefix))
    return (rel, ln, ln.rstrip()[:-1].rstrip() + "；" + tail + " |")


def sub(rel, prefix, old, new):
    return subs(rel, prefix, [(old, new)])


def subs(rel, prefix, pairs):
    ln = line(rel, prefix)
    new = ln
    for old, rep in pairs:
        if new.count(old) != 1:
            raise SystemExit("%s「%s」里「%s」命中 %d 处（应 1 处）" % (rel, prefix, old[:20], new.count(old)))
        new = new.replace(old, rep)
    return (rel, ln, new)


def after(rel, prefix, extra):
    ln = line(rel, prefix)
    return (rel, ln, ln + "\n" + extra)


def drop(rel, prefix):
    """整行删除（含行尾换行符），直接返回 GL 三元组。"""
    ln = line(rel, prefix)
    return (rel, ln + "\n", "")
