# -*- coding: utf-8 -*-
"""Novel Forge 零额度自动修单生成器与章行探针（统一合并原 gen_cast/gen_date/gen_hook/split_long_sents/probe_rows）。

用法：
  python gen_fixes.py cast --volume N [--out 路径]            按章位表在场栏重排架构三「出场章」
  python gen_fixes.py date --volume N [--out 路径]            细纲「时间地点」补全年份
  python gen_fixes.py hook --volume N [--out 路径]            细纲「章末钩子」对齐架构章位表
  python gen_fixes.py split-sents gen <md路径> <修单路径> <GL路径键> [--max 40]
  python gen_fixes.py split-sents check <md路径> [--max 40]
  python gen_fixes.py probe --volume N --chapters 12 34       探查指定卷章的标题原文与剧情头（修复原版索引错位 Bug）
"""
import argparse
import io
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from apply_fixes import field_span, guard_writable_out  # noqa: E402
from config_loader import load_config, num_to_cn  # noqa: E402
from ctx_integ import load_parts, md_dates, year_map  # noqa: E402
from ctx_lib import Arch, Outline, match_key, name_keys, read_text, table_rows  # noqa: E402


def act_for_chapter(arch, cfg, vol, ch):
    """章号 → 幕号：优先架构幕表（arch.acts()），幕表为空回退配置；两源不一致时 stderr 警告。"""
    got = next((m for m, lo, hi in arch.acts() if lo <= ch <= hi), None)
    if got is None:
        return cfg.act_of_chapter(vol, ch)
    if arch.act_ranges:
        cfg_m = cfg.act_of_chapter(vol, ch)
        if cfg_m != got:
            sys.stderr.write("警告：卷%s ch%s 幕号两源不一致（架构幕表 %d ≠ 配置 %d），采用架构幕表\n" % (num_to_cn(vol), ch, got, cfg_m))
    return got


def hook_col(arch):
    """「章末钩子」列在 arch.rows 行里的下标。

    Arch 构造时已按表头把章位表各行归一到模板列序，归一成功时恒为 7（列名叫「钩子句」「章末钩子（悬念）」、
    或者被挪到别的位置都一样）。归一失败时不再带着错列继续产出修单——此前回退 r[7] 会把线索列当成钩子
    写回细纲，而主管线的 stderr 告警在合并流里被丢弃——而是直接中止。
    """
    if getattr(arch, "cols_normalized", False):
        return 7
    for r in table_rows(arch.sec.get("二", "").split("\n")):
        if r and r[0].strip() in ("章", "章号") and any("钩子" in c for c in r):
            return next(i for i, c in enumerate(r) if "钩子" in c)
    sys.exit("章位表表头认不全九列（章号｜章名｜日期｜地点｜在场人物｜事件｜线索｜章末钩子｜标记），无法定位「章末钩子」列，已中止")


def cmd_date(a, cfg):
    arch = Arch(a.volume, cfg)
    chapters = load_parts(cfg, a.volume)
    if not arch.ok or not chapters:
        sys.exit("需要卷架构与分幕稿")
    yrs = year_map(arch, chapters, cfg.book.get("start_year", 2025))
    head_re = re.compile(r"^(\d{1,2})-(\d{1,2})(?=[，,、\s])")
    items, skipped, full = [], [], 0
    for n in sorted(chapters):
        f = chapters[n]["f"].get("时间地点", "")
        m = head_re.match(f)
        if not m:
            full += 1
            continue
        md = (int(m.group(1)), int(m.group(2)))
        amd = md_dates(arch.rows[n][2]) if n in arch.rows else None
        if yrs.get(n) is None or not amd or md not in amd:
            skipped.append((n, "年份推断不出" if yrs.get(n) is None else "月日与章位表不合"))
            continue
        if f.count(m.group(0) + f[len(m.group(0)):len(m.group(0)) + 1]) > 1:
            skipped.append((n, "字段里出现不止一次"))
            continue
        new = "%04d-%02d-%02d" % (yrs[n], md[0], md[1])
        act_m = act_for_chapter(arch, cfg, a.volume, n)
        items.append((act_m, n, "时间地点", m.group(0), new))
    out_path = guard_writable_out(cfg, a.out) if a.out else (cfg.volume_work_dir(a.volume) / "fixes_dates.py")
    body = [
        "# -*- coding: utf-8 -*-",
        '"""第%s卷细纲「时间地点」补全年份（gen_fixes.py date 生成）。"""' % num_to_cn(a.volume),
        "", "VOL = %d" % a.volume, "", "CH = [",
    ]
    for act, n, fld, old, new in items:
        body.append("    (%d, %d, %r, %r, %r)," % (act, n, fld, old, new))
    body.append("]")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(body) + "\n", encoding="utf-8", newline="\n")
    print("已带年份 %d 章｜补年份 %d 章｜跳过 %d 章｜写出：%s" % (full, len(items), len(skipped), cfg.rel_posix(out_path)))


def cmd_hook(a, cfg):
    arch = Arch(a.volume, cfg)
    if not arch.ok:
        sys.exit("找不到卷架构：%s" % arch.path)
    base = cfg.volume_work_dir(a.volume)
    col = hook_col(arch)
    hooks = {int(k): r[col].strip() for k, r in arch.rows.items() if len(r) > col}
    ch = []
    for m, lo, hi in arch.acts():
        p = base / "parts" / ("act%d.md" % m)
        if not p.exists():
            continue
        t = read_text(p)
        for k in range(lo, hi + 1):
            if k not in hooks:
                continue
            try:
                s, e = field_span(t, k, "章末钩子")
            except ValueError:
                continue
            old = t[s:e].split("：", 1)[1].strip()
            new = hooks[k]
            if old == new:
                continue
            if old:
                ch.append((m, k, "章末钩子", old, new))
            else:
                # 空字段值用空串定位在 apply_fixes 永不唯一命中（会拒写整批）：改用字段行前缀定位
                pre = "- **章末钩子**："
                ch.append((m, k, "章末钩子", pre, pre + new))
    out_path = guard_writable_out(cfg, a.out) if a.out else (base / "fixes_hooks.py")
    body = "# -*- coding: utf-8 -*-\nVOL = %d\n\nCH = [\n" % a.volume
    body += "".join("    (%d, %d, '章末钩子', %r, %r),\n" % (x[0], x[1], x[3], x[4]) for x in ch) + "]\n"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(body, encoding="utf-8", newline="\n")
    print("写出 %s：%d 条钩子对齐项" % (cfg.rel_posix(out_path), len(ch)))


def cmd_cast(a, cfg):
    import check_arch_series as cas

    arch = Arch(a.volume, cfg)
    if not arch.ok:
        sys.exit("找不到卷架构：%s" % arch.path)
    raw = read_text(arch.path)
    total = max(arch.rows) if arch.rows else cfg.volume_total_chapters(a.volume)
    present = cas.present_tokens(arch, cfg)
    letters = cas.letter_tokens(arch, cfg)
    aliases = cfg.names.get("aliases")
    ign = cfg.names.get("ignore")
    items = []
    for t, b in arch.doc.subsections(3, "人物表"):
        if not re.match(r"\s*3\.[12]", t):
            continue
        for r in table_rows(b.split("\n")):
            if not r or len(r) < 5 or not r[0] or any(k in r[0] for k in ("姓名", "暂用名", "人物")):
                continue
            names = [p for p in re.split(r"[／/]", re.sub(r"[（(][^（）()]*[）)]", "", r[0])) if p.strip()]
            pres, ltr = set(), set()
            for nm in names:
                ks = name_keys(nm, ign)
                pres |= set().union(*(chs for chs, tok in present.values() if match_key(tok, ks, aliases)))
                ltr |= set().union(*(chs for chs, tok in letters.values() if match_key(tok, ks, aliases)))
            plain, ltr_st, others = cas.stated_chapters(r[-1], total)
            cands = {
                ln for ln in b.split("\n")
                if ln.strip().startswith("|") and raw.count(ln) == 1
                and [c.strip() for c in ln.strip().strip("|").split("|")][0] == r[0]
                and [c.strip() for c in ln.strip().strip("|").split("|")][-1] == r[-1]
            }
            if len(cands) != 1:
                continue
            old_line = cands.pop()
            line = re.sub(r"\|\s*\|\s*([^|]*)\|\s*$", r"| \1 |", old_line)
            if plain == pres and ltr <= ltr_st and line == old_line:
                continue
            if plain - pres - ltr or others:
                print("!! 需人工核「%s」（现作「%s」）：%s 不在在场栏" % (r[0][:14], r[-1], cas.fmt_chapters((plain - pres - ltr) | others)))
                continue
            m = re.match(r"^(.*\|)\s*([^|]*?)\s*\|\s*$", line)
            if not m or m.group(2) != r[-1]:
                continue
            keep = ltr_st - pres - ltr
            gone = set(range(1, total + 1)) - pres
            if not pres and not ltr and not keep:
                new = "—"
            elif pres and len(gone) <= 6 and (r[-1].startswith("全卷") or r[-1].startswith("除")) and not (ltr or keep):
                new = ("全卷（%s 除外）" if r[-1].startswith("全卷") else "除 %s 外") % cas.fmt_chapters(gone)
            else:
                new = "、".join("%d（信）" % x if x in ltr or x in keep else str(x) for x in sorted(pres | ltr | keep))
            items.append((old_line, m.group(1).rstrip(" |") + " | " + new + " |"))
    out_path = guard_writable_out(cfg, a.out) if a.out else (cfg.volume_work_dir(a.volume) / "fixes_cast.py")
    rel_arch = cfg.rel_posix(arch.path)
    body = [
        "# -*- coding: utf-8 -*-",
        '"""架构人物表出场章按章位表重排（gen_fixes.py cast 生成）。"""',
        "", "A = %r" % rel_arch, "", "GL = [",
    ]
    for old, new in items:
        body.append("    (A, %r," % old)
        body.append("     %r)," % new)
    body.append("]")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(body) + "\n", encoding="utf-8", newline="\n")
    print("写出 %s：%d 条出场章修正" % (cfg.rel_posix(out_path), len(items)))


def _segments(text):
    bound = "。！？；…\n｜|"
    out, start = [], 0
    for i, ch in enumerate(text):
        if ch in bound:
            out.append(text[start:i + 1])
            start = i + 1
    if start < len(text):
        out.append(text[start:])
    return out


def _collect_cuts(p):
    cands, bal = [], 0
    for i, ch in enumerate(p):
        if ch in "「（“":
            bal += 1
        elif ch in "」）”":
            if bal > 0:
                bal -= 1
            if bal == 0 and i + 1 < len(p) and p[i + 1] not in "。！？；…\n｜|":
                cands.append((i, True))
        elif ch in "，、" and bal == 0:
            cands.append((i, False))
    return cands


def _split_piece(p, max_len):
    if len(p) <= max_len:
        return p
    if "｜" in p or "|" in p:
        return None
    cands = _collect_cuts(p)

    def cut(c):
        i, keep = c
        return (p[:i + 1] if keep else p[:i]) + "。", p[i + 1:]

    valid = [c for c in cands if len(cut(c)[0]) <= max_len and len(cut(c)[1]) <= max_len]
    if valid:
        l, r = cut(min(valid, key=lambda c: abs(len(cut(c)[0]) - len(cut(c)[1]))))
        return l + _split_piece(r, max_len)
    left_ok = [c for c in cands if len(cut(c)[0]) <= max_len]
    if left_ok:
        l, r = cut(left_ok[-1])
        rr = _split_piece(r, max_len)
        return None if rr is None else l + rr
    return None


def cmd_split_sents(a, cfg):
    max_len = a.max or int(cfg.style.get("max_outline_sentence_chars", 40))
    text = read_text(a.md)
    if a.mode == "check":
        left = [p.strip() for p in _segments(text) if len(p.strip()) > max_len]
        print("复查 %s：超 %d 字句段 %d 处" % (a.md, max_len, len(left)))
        for x in left[:10]:
            print("  " + x[:48])
        return
    if not a.order or not a.key:
        sys.exit("gen 模式需要提供 --order <输出修单.py> 与 --key <GL路径键>")
    news, manual, seen = [], [], set()
    for p in _segments(text):
        core = p.strip()
        if len(core) <= max_len or core in seen:
            continue
        seen.add(core)
        r = _split_piece(p, max_len)
        if r is None or r == p:
            manual.append(core)
            continue
        old, new = p, r
        if text.count(old) != 1:
            idx = text.find(old)
            pre = text[max(0, idx - 12):idx]
            old2, new2 = pre + old, pre + new
            if text.count(old2) != 1:
                manual.append(core + "〔旧串不唯一〕")
                continue
            old, new = old2, new2
        news.append((a.key, old, new))
    body = "".join("    (%r, %r, %r),\n" % e for e in news)
    Path(a.order).parent.mkdir(parents=True, exist_ok=True)
    Path(a.order).write_text("# -*- coding: utf-8 -*-\nGL = [\n" + body + "]\n", encoding="utf-8", newline="\n")
    print("超 %d 字 %d 处｜机拆 %d｜需人工 %d｜修单 → %s" % (max_len, len(news) + len(manual), len(news), len(manual), a.order))
    for x in manual[:8]:
        print("  人工：" + x[:48])


def cmd_probe(a, cfg):
    # BUG FIXED: uses num_to_cn(v) directly (no off-by-one v-1) & takes CLI args
    o = Outline(a.volume, cfg)
    if not o.ok:
        sys.exit("找不到卷%s细纲：%s" % (num_to_cn(a.volume), o.path))
    print("== 卷%s（%s）解析 %d 章" % (num_to_cn(a.volume), cfg.rel_posix(o.path), len(o.chapters)))
    lines = o.doc.lines
    for n in a.chapters:
        c = o.chapters.get(n)
        if not c:
            print("  ch%d：不存在" % n)
            continue
        print("  ch%d《%s》L%d｜剧情头：%s" % (n, c["name"], c["line"] + 1, c["f"].get("剧情", "")[:66]))
        print("    原行：%s" % lines[c["line"]][:96])


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Novel Forge 零额度自动修单生成器")
    ap.add_argument("--project", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)

    for name in ("cast", "date", "hook"):
        p = sub.add_parser(name)
        p.add_argument("--volume", type=int, required=True)
        p.add_argument("--out", default=None)

    p = sub.add_parser("split-sents")
    p.add_argument("mode", choices=["gen", "check"])
    p.add_argument("md")
    p.add_argument("--order", default=None)
    p.add_argument("--key", default=None)
    p.add_argument("--max", type=int, default=0)

    p = sub.add_parser("probe")
    p.add_argument("--volume", type=int, required=True)
    p.add_argument("--chapters", nargs="+", type=int, required=True)

    # Allow --project before OR after subcommand (matching ctx.py and book_pipeline.py callers)
    argv = sys.argv[1:]
    proj = None
    cleaned = []
    i = 0
    while i < len(argv):
        if argv[i] == "--project" and i + 1 < len(argv):
            proj = argv[i + 1]
            i += 2
        elif argv[i].startswith("--project="):
            proj = argv[i].split("=", 1)[1]
            i += 1
        else:
            cleaned.append(argv[i])
            i += 1

    a = ap.parse_args(cleaned)
    cfg = load_config(proj or a.project)
    {"cast": cmd_cast, "date": cmd_date, "hook": cmd_hook, "split-sents": cmd_split_sents, "probe": cmd_probe}[a.cmd](a, cfg)


if __name__ == "__main__":
    main()
