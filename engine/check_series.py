# -*- coding: utf-8 -*-
"""Novel Forge 全书漂移与连贯性机械核对（零模型额度，100% 配置驱动，支持 --json）。

检查项：
  A 时间线    卷内日期不倒退；上卷末日期不晚于下卷首日期
  B 线索账    附录 B 编号 ↔ 各章线索栏章位集合一致
  C 接力账    串联总表 §四 跨卷伏笔区间在细纲中有落点
  D 关键日期  串联总表 §一① 与架构〇关键日期在细纲区间内有对应
  E 人物      串联总表 §三 该卷有戏人物在附录 A 可检索；首现不晚于实际首次在场
  F 特殊机制  仅在 features.special_ledger.enabled=true 时启用
  G 长线去向  附录 B 回收卷章 ↔ 串联总表 §四 4.2 后卷落点一致
  H 编号区间  本卷短伏笔 S 编号覆盖串联总表 §四 4.3 区间且不缺号
"""
import argparse
import hashlib
import io
import json
import re
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_loader import cn_to_num, load_config, num_to_cn  # noqa: E402
from ctx_lib import Arch, Doc, Outline, match_key, name_keys, table_rows  # noqa: E402
from apply_fixes import guard_writable_out  # noqa: E402
from outline_clue_util import chapter_nums  # noqa: E402

DATE = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})")
VERBS = [
    (("埋设", "埋下", "首埋", "埋"), "埋"),
    (("加强", "推进", "加深"), "加强"),
    (("回收", "收口", "落点", "兑现", "结清", "收"), "收"),
    (("使用", "动用", "用"), "用"),
]
OPEN, CLOSE = "（(〔[「『“", "）)〕]」』”"


def ch_date(ch):
    m = DATE.search(ch["f"].get("时间地点", ""))
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def nums(text, max_span=200):
    """单元格 → 章号列表，与大纲质检共用 outline_clue_util.chapter_nums 的判定口径。

    此前两版各偏一头：全取裸数字会把金额/日期当章号；「格里有 chN 就只取 chN」又把整合器写的
    「22、58；动作未辨 ch1」砍成 [1]、先剥括注把「18（前置 ch9、ch13）」的交叉引用一并丢掉，
    机械自洽的账本被 B 检查误判，修单循环去修一个假阳性。
    """
    return chapter_nums(text, max_span=max_span)


def split_top(text, seps):
    out, buf, depth = [], "", 0
    for c in text:
        if c in OPEN:
            depth += 1
        elif c in CLOSE:
            depth = max(0, depth - 1)
        if depth == 0 and c in seps:
            out.append(buf)
            buf = ""
        else:
            buf += c
    out.append(buf)
    return out


def expand(text, prefixes="SCRU"):
    px = re.escape(prefixes or "SCRU")

    def rep(m):
        p, q = int(m.group(2)), int(m.group(3))
        return "、" + "、".join("%s%d" % (m.group(1), k) for k in range(p, q + 1)) if q >= p and q - p < 200 else m.group(0)

    return re.sub(r"([%s])(\d+)\s*[—–-]\s*(?:[%s])?(\d+)" % (px, px), rep, text)


def verb_in(seg, last=True):
    hits = []
    for words, cls in VERBS:
        for w in words:
            for m in re.finditer(re.escape(w), seg):
                hits.append((m.start(), len(w), cls))
    if not hits:
        return None
    hits.sort(key=lambda x: (x[0] if last else -x[0], -x[1]))
    return hits[0][2]


def parse_clues(ch, prefixes="SCRU"):
    res = defaultdict(set)
    px = re.escape(prefixes or "SCRU")
    text = re.sub(r"（线：[^）]*）", "", ch["f"].get("线索", ""))
    for frag in split_top(expand(text, prefixes), "；;。\n"):
        frag = frag.strip()
        if not frag:
            continue
        cur = None
        ids = [(m.start(), m.end(), m.group(1) + m.group(2)) for m in re.finditer(r"([%s])(\d+)(?!\d)" % px, frag)]
        pos = 0
        for i, (s, e, cid) in enumerate(ids):
            head = frag[pos:s]
            nxt = ids[i + 1][0] if i + 1 < len(ids) else len(frag)
            note = re.match(r"\s*（[^）]*）", frag[e:nxt])
            pos = e + (note.end() if note else 0)
            # 截断上一个编号后置动词（顿号/逗号之前属于上一项后缀，避免 S1收、S2埋 串扰）
            local_head = re.split(r"[、，,]", head)[-1] if re.search(r"[、，,]", head) else head
            hv = verb_in(local_head, True)
            tail_seg = re.split(r"[、，,]", frag[pos:nxt])[0]
            tv = verb_in(tail_seg, False)
            if hv:
                cur = hv
                res[cid].add(hv)
            elif tv:
                # 明确后置动词只归当前编号，不污染后续前缀共享状态
                res[cid].add(tv)
            else:
                res[cid].add(cur or "?")
    return res


def vol_ranges(cell):
    out, vol = set(), None
    cell = re.sub(r"§\s*[〇零一二三四五六七八九十\d]+(?:\s*\d+(?:[.．]\d+)*)?", " ", str(cell))
    vpat = r"[〇零一二三四五六七八九十百\d]+"
    for m in re.finditer(
        r"(?:卷\s*(%s)|(%s))?\s*ch\s*(\d+(?:\s*[—–-]\s*(?:ch\s*)?\d+)?(?:\s*[、，,]\s*ch?\s*\d+(?:\s*[—–-]\s*(?:ch\s*)?\d+)?)*)" % (vpat, vpat),
        cell,
    ):
        tok = m.group(1) or m.group(2)
        if tok:
            vv = cn_to_num(tok)
            if vv is not None:
                vol = vv
        if vol:
            for x in re.finditer(r"(\d+)(?:\s*[—–-]\s*(?:ch\s*)?(\d+))?", m.group(3)):
                out.add((vol, int(x.group(1)), int(x.group(2) or x.group(1))))
    for m in re.finditer(
        r"(?:卷\s*)?(%s)\s+(\d+(?:\s*[—–-]\s*\d+)?(?:\s*[、，,]\s*\d+(?:\s*[—–-]\s*\d+)?)*)" % vpat,
        cell,
    ):
        vv = cn_to_num(m.group(1))
        if vv is not None:
            for x in re.finditer(r"(\d+)(?:\s*[—–-]\s*(\d+))?", m.group(2)):
                out.add((vv, int(x.group(1)), int(x.group(2) or x.group(1))))
    return out


def ledger(o):
    led, later, fmt = {}, defaultdict(set), {}
    if "B" not in o.appendix:
        return led, later, fmt
    a, b = o.appendix["B"]
    header = None
    for r in table_rows(o.doc.lines[a:b]):
        if r and r[0] == "编号":
            header = r
            continue
        if not (r and re.match(r"^[SC]\d+$", r[0]) and len(r) >= 5 and header):
            continue
        if len(header) >= 5 and "卷章" in header[4]:
            vr = vol_ranges(r[4])
            led[r[0]] = dict(
                埋=set(nums(r[2])), 加强=set(nums(r[3])),
                收=set(x for vv, s, e in vr if vv == o.volume for x in range(s, e + 1)),
            )
            later[r[0]] |= set(x for x in vr if x[0] != o.volume)
        elif len(r) >= 6:
            led[r[0]] = dict(埋=set(nums(r[2])), 加强=set(nums(r[3])), 收=set(nums(r[4])))
        else:
            led[r[0]] = dict(
                埋=set(int(x) for x in re.findall(r"ch\s*(\d+)", r[2])),
                加强=set(),
                收=set(int(x) for x in re.findall(r"ch\s*(\d+)", r[3])),
            )
        fmt[r[0]] = len(header)
    return led, later, fmt


def seam_newlong(cfg):
    doc = Doc(cfg.path("series_seams"))
    out = {}
    if not doc.exists:
        return out
    try:
        a, b = doc.span(3, "新长线")
    except KeyError:
        return out
    for r in table_rows(doc.lines[a:b]):
        if len(r) >= 5 and re.match(r"^C\d+$", r[0]):
            out[r[0]] = {"埋": vol_ranges(r[2]), "加强": vol_ranges(r[3]), "收": vol_ranges(r[4])}
    return out


def key_dates(cfg):
    out = []
    seams = Doc(cfg.path("series_seams"))
    if seams.exists:
        for idx, (title, body) in enumerate(seams.subsections(3, "卷际接缝")):
            m = re.search(r"卷\s*([〇零一二三四五六七八九十百\d]+)", title)
            v = cn_to_num(m.group(1)) if m else idx + 1
            for r in table_rows(body.split("\n")):
                if r and r[0].startswith("①"):
                    for mm in re.finditer(r"([^；。｜|]+?)(\d{4}-\d{1,2}-\d{1,2})[^（(；。]*[（(][^）)]*?ch\s*(\d+)(?:\s*[—–-]\s*(?:ch\s*)?(\d+))?", r[-1]):
                        out.append((v, mm.group(1).strip(" **"), mm.group(2), int(mm.group(3)), int(mm.group(4) or mm.group(3)), "串联总表§一"))
    for v in range(1, cfg.volume_count() + 1):
        arch = Arch(v, cfg)
        if arch.ok and "时间跨度与关键日期" in arch.parts:
            for mm in re.finditer(r"([^；。｜]+?)(\d{4})-(\d{1,2})-(\d{1,2})[（(][^）)]*?ch\s*(\d+)(?:[—–-](\d+))?", arch.parts["时间跨度与关键日期"]):
                out.append((v, mm.group(1).strip(" **"), "%s-%02d-%02d" % (mm.group(2), int(mm.group(3)), int(mm.group(4))), int(mm.group(5)), int(mm.group(6) or mm.group(5)), "架构〇"))
    return out


def covers(ch, md):
    ds = [(int(m.group(2)), int(m.group(3))) for m in DATE.finditer(ch["f"].get("时间地点", ""))]
    if not ds:
        return False
    if md in ds:
        return True
    a, b = ds[0], ds[-1]
    return a <= md <= b if a <= b else (md >= a or md <= b)


def trailing_name(cell):
    return cell.split("」")[-1].strip("〔（( ") if "」" in cell else cell


def run_checks(cfg, verbose=False):
    find = defaultdict(list)
    prefixes = cfg.style.get("clue_prefixes", "SCRU")
    aliases = cfg.names.get("aliases")
    ign = cfg.names.get("ignore")
    vols = {v: o for v in range(1, cfg.volume_count() + 1) for o in [Outline(v, cfg)] if o.ok and o.chapters}
    seams = Doc(cfg.path("series_seams"))

    # A 时间线
    prev_end = None
    for v in sorted(vols):
        o, last, first = vols[v], None, None
        for n in sorted(o.chapters):
            d = ch_date(o.chapters[n])
            if d is None:
                find["A"].append("卷%s ch%d 日期无法解析：%s" % (num_to_cn(v), n, o.chapters[n]["f"].get("时间地点", "")[:30]))
                continue
            if last and d < last[0]:
                find["A"].append("卷%s ch%d 日期 %s 早于 ch%d 的 %s" % (num_to_cn(v), n, d, last[1], last[0]))
            if first is None:
                first = (d, n)
            last = (d, n)
        if last:
            if prev_end and first[0] < prev_end[0]:
                find["A"].append("卷%s 首章日期 %s 早于上卷末章 %s" % (num_to_cn(v), first[0], prev_end[0]))
            if prev_end and last[0] < prev_end[0] and last[1] != first[1]:
                find["A"].append("卷%s 末章日期 %s 早于上卷末章 %s" % (num_to_cn(v), last[0], prev_end[0]))
            prev_end = last

    # B 线索账
    px = re.escape(prefixes)
    for v in sorted(vols):
        o = vols[v]
        led, later, fmt = ledger(o)
        covered = set(led) | set(later)
        for letter in ("B", "D", "E", "F"):
            if letter in o.appendix:
                a, b = o.appendix[letter]
                covered |= set(re.findall(r"[%s]\d+(?!\d)" % px, "\n".join(o.doc.lines[a:b])))
        act, verbs = defaultdict(set), defaultdict(lambda: defaultdict(set))
        for n, ch in o.chapters.items():
            for cid, vs in parse_clues(ch, prefixes).items():
                act[cid].add(n)
                for x in vs:
                    verbs[cid][x].add(n)
                if "?" in vs and verbose:
                    find["B?"].append("卷%s ch%d 线索栏 %s 动词未辨" % (num_to_cn(v), n, cid))
        for cid in sorted(set(led) | set(act), key=lambda x: (x[0], int(x[1:]))):
            A = act.get(cid, set())
            if cid not in covered:
                find["B"].append("卷%s 线索栏出现 %s（ch%s），附录未见" % (num_to_cn(v), cid, sorted(A)))
            elif cid not in led:
                continue
            L = set().union(*led[cid].values())
            if L != A:
                find["B"].append("卷%s %s：账本 %s ↔ 线索栏 %s" % (num_to_cn(v), cid, sorted(L) or "—", sorted(A) or "—"))

    # C 接力账
    if seams.exists:
        try:
            a, b = seams.span(2, "伏笔接力")
            for r in table_rows(seams.lines[a:b]):
                if len(r) >= 5 and re.match(r"^[SC]\d+", r[0]):
                    ids = re.findall(r"[SC]\d+", r[0])
                    for c_ in r[2:5]:
                        for seg in split_top(c_, "、，,；;"):
                            for vol, x, y in vol_ranges(seg):
                                if vol in vols:
                                    o = vols[vol]
                                    for cid in ids:
                                        if not [n for n in range(x, y + 1) if n in o.chapters and cid in o.chapters[n]["codes"]]:
                                            find["C"].append("串联总表：%s 落在卷%s ch%d—%d，细纲未见" % (cid, num_to_cn(vol), x, y))
        except KeyError:
            pass

    # D 关键日期
    for v, label, date, lo, hi, src in key_dates(cfg):
        if v not in vols:
            continue
        o = vols[v]
        _y, m, d = (int(x) for x in date.split("-"))
        got = {n: ch_date(o.chapters[n]) for n in range(lo, hi + 1) if n in o.chapters}
        if not any(covers(o.chapters[n], (m, d)) for n in got):
            find["D"].append("%s：%s %s（ch%d—%d）在细纲区间未命中" % (src, label, date, lo, hi))

    # E 人物
    if seams.exists:
        try:
            a, b = seams.span(2, "人物接力")
            header = None
            for r in table_rows(seams.lines[a:b]):
                if r and r[0] in ("人物", "姓名"):
                    header = r
                    continue
                if not (header and len(r) >= len(header)):
                    continue
                ks = name_keys(trailing_name(r[0]), ign) + name_keys(r[0], ign)
                for v in vols:
                    col_name = "卷" + num_to_cn(v)
                    if col_name in header:
                        c_ = r[header.index(col_name)].strip()
                        raw = re.sub(r"[（(〔\[「『].*$", "", r[0]).strip()
                        if c_ and c_ not in ("—", "未出场", "不出场", "无"):
                            if not any(
                                match_key(row[0], ks, aliases)
                                or match_key(trailing_name(r[0]), name_keys(row[0], ign), aliases)
                                or (raw and raw in row[0])
                                for row in vols[v].people
                            ):
                                find["E"].append("串联总表「%s」在卷%s附录 A 未见" % (r[0], num_to_cn(v)))
        except KeyError:
            pass
    for v, o in vols.items():
        for row in o.people:
            names = [x.strip() for x in row[0].split("／") if x.strip()]
            pieces = split_top(row[2], "／") if len(names) > 1 else []
            pairs = list(zip(names, pieces)) if len(names) > 1 and len(pieces) == len(names) else [(row[0], row[2])]
            for nm, c_ in pairs:
                ks = name_keys(nm, ign)
                m = re.search(r"ch\s*(\d+)", c_)
                if not m or not ks:
                    continue
                first = next((n for n in sorted(o.chapters) if any(match_key(tok, ks, aliases) for tok in o.chapters[n]["names"])), None)
                if first is not None and first < int(m.group(1)):
                    find["E"].append("卷%s附录 A「%s」首现写 ch%s，实际 ch%d 已在场" % (num_to_cn(v), nm, m.group(1), first))

    # F 特殊机制（可选开关）
    if cfg.special_ledger_enabled() and seams.exists:
        sl = cfg.special_ledger_cfg()
        try:
            a, b = seams.span(2, sl.get("seams_section", "核心机制总账"))
            spx = re.escape(sl.get("clue_prefix", "U"))
            app_letter = sl.get("appendix_letter", "D")
            for r in table_rows(seams.lines[a:b]):
                if len(r) >= 4 and re.match(r"^%s\d+$" % spx, r[0]):
                    v = cn_to_num(r[1].replace("卷", ""))
                    if v not in vols:
                        continue
                    o = vols[v]
                    chs = sorted(n for n, ch in o.chapters.items() if r[0] in ch["codes"])
                    if len(r) >= 12:
                        rng = nums(r[11])
                        if rng and chs and (min(chs) < min(rng) or max(chs) > max(rng)):
                            find["F"].append("总账 %s 落章 %s，细纲线索栏为 %s" % (r[0], sorted(set(rng)), chs))
                    elif not chs:
                        find["F"].append("总账 %s 在卷%s细纲线索栏未见" % (r[0], num_to_cn(v)))
                    if app_letter in o.appendix:
                        app_txt = "\n".join(o.doc.lines[o.appendix[app_letter][0]:o.appendix[app_letter][1]])
                        if r[0] not in app_txt:
                            find["F"].append("总账 %s 在卷%s附录 %s 未见" % (r[0], num_to_cn(v), app_letter))
        except KeyError:
            pass

    # G 长线去向
    want_long = seam_newlong(cfg)
    if want_long:
        for v, o in vols.items():
            _led, later, _fmt = ledger(o)
            for cid, got in sorted(later.items()):
                w = want_long.get(cid)
                if w is None:
                    find["G"].append("卷%s附录 B「%s」在串联总表 4.2 未见" % (num_to_cn(v), cid))
                    continue
                aft = {k: {x for x in w[k] if x[0] > v} for k in ("加强", "收")}
                extra = [x for x in got if not any(a[0] == x[0] and a[1] <= x[1] and x[2] <= a[2] for s in aft.values() for a in s)]
                miss = [x for k in ("收", "加强") for x in aft[k] if not any(d[0] == x[0] and d[1] <= x[1] and x[2] <= d[2] for d in got)]
                if extra:
                    find["G"].append("卷%s附录 B「%s」回收卷章 %s 不在串联总表" % (num_to_cn(v), cid, sorted(extra)))
                if miss:
                    find["G"].append("卷%s附录 B「%s」漏列后卷落点 %s" % (num_to_cn(v), cid, sorted(miss)))

    # H 编号区间
    if seams.exists:
        try:
            a, b = seams.span(3, "短伏笔")
            want_s = {}
            for r in table_rows(seams.lines[a:b]):
                if len(r) >= 2:
                    vv = cn_to_num(r[0].replace("卷", "").replace("第", ""))
                    m = re.match(r"S(\d+)\s*[—–-]\s*S?(\d+)", r[1])
                    if vv is not None and m:
                        want_s[vv] = (int(m.group(1)), int(m.group(2)))
            for v, o in vols.items():
                if v not in want_s:
                    continue
                lo, hi = want_s[v]
                ids = {c for ch in o.chapters.values() for c in ch["codes"] if re.match(r"^S\d+$", c)}
                gap = ["S%d" % k for k in range(lo, hi + 1) if "S%d" % k not in ids]
                if gap:
                    find["H"].append("卷%s短伏笔 S%d—S%d 缺号：%s" % (num_to_cn(v), lo, hi, "、".join(gap)))
        except KeyError:
            pass

    b_allow = int(cfg.qc.get("series_b_allowed_baseline", 0))
    counts = {tag: len(find.get(tag, [])) for tag in ("A", "B", "C", "D", "E", "F", "G", "H")}
    ok = all((v <= b_allow if k == "B" else v == 0) for k, v in counts.items())
    return vols, find, counts, ok


def sha256_file(p):
    return hashlib.sha256(io.open(p, "rb").read()).hexdigest()


def base_files(cfg):
    fs = [
        cfg.config_path,
        cfg.path("outline_master"), cfg.path("series_seams"), cfg.path("ruling"),
        cfg.path("packet"), cfg.path("style_guide"), cfg.path("style_profile"),
        cfg.path("style_exemplars"), cfg.path("style_fingerprint"),
        cfg.path("voice_manual"), cfg.path("voice_stages"), cfg.path("banned_words"),
    ]
    for v in range(1, cfg.volume_count() + 1):
        fs += [cfg.volume_outline_path(v), cfg.volume_arch_path(v)]
        if cfg.canon_enabled():
            fs.append(cfg.canon_path(v))
    return sorted({f.resolve() for f in fs if f and f.exists()})


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Novel Forge 全书漂移与连贯性机械核对")
    ap.add_argument("--project", default=None)
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--out", default=None)
    ap.add_argument("--snapshot", action="store_true")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    cfg = load_config(a.project)
    basefile = cfg.path("baseline_file")
    if a.snapshot:
        data = {
            "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "files": {cfg.rel_posix(f): {"sha256": sha256_file(f), "bytes": f.stat().st_size} for f in base_files(cfg)},
        }
        basefile.parent.mkdir(parents=True, exist_ok=True)
        basefile.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print("已冻结 %d 个权威文件指纹 → %s（%s）" % (len(data["files"]), cfg.rel_posix(basefile), data["time"]))
        return
    if a.verify:
        if not basefile.exists():
            sys.exit("尚未创建基线，请先运行 --snapshot")
        old = json.loads(basefile.read_text(encoding="utf-8"))
        now = {cfg.rel_posix(f): sha256_file(f) for f in base_files(cfg)}
        changed = [k for k in now if k in old["files"] and now[k] != old["files"][k]["sha256"]]
        missing = [k for k in old["files"] if k not in now]
        added = [k for k in now if k not in old["files"]]
        print("基线 %s：共 %d 个文件；改动 %d，新增 %d%s" % (
            old["time"], len(old["files"]), len(changed), len(added),
            ("，缺失 %d" % len(missing)) if missing else "",
        ))
        for k in changed:
            print("  改动：%s（%s → %s）" % (k, old["files"][k]["sha256"][:12], now[k][:12]))
        for k in missing:
            print("  缺失：%s" % k)
        for k in added:
            print("  新增：%s" % k)
        if changed or missing:
            sys.exit(2)
        return

    vols, find, counts, ok = run_checks(cfg, verbose=a.verbose)
    if a.json:
        print(json.dumps({
            "ok": ok,
            "volumes": sorted(vols),
            "counts": counts,
            "findings": {k: v[:60] for k, v in find.items() if v},
        }, ensure_ascii=False, indent=1))
        if not ok:
            sys.exit(2)
        return

    print("已有细纲：%s" % ("、".join("卷%s（%d 章）" % (num_to_cn(v), len(o.chapters)) for v, o in sorted(vols.items())) or "无"))
    lines = []
    for tag in ("A", "B", "C", "D", "E", "F", "G", "H"):
        xs = find.get(tag, [])
        lines.append("== %s：%d 条" % (tag, len(xs)))
        lines += ["  - " + x for x in xs[:60]]
        if len(xs) > 60:
            lines.append("  …另有 %d 条" % (len(xs) - 60))
    text = "\n".join(lines) + "\n"
    print(text)
    if a.out:
        out_path = guard_writable_out(cfg, a.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text("机械核对 %s\n%s\n" % (datetime.now().strftime("%Y-%m-%d %H:%M"), text), encoding="utf-8")
    if not ok:
        sys.exit(2)


if __name__ == "__main__":
    main()
