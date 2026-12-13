# -*- coding: utf-8 -*-
"""Novel Forge 全书规模质检（零模型额度，100% 配置驱动）。

修复原版跨卷强度断档按固定 100 章/卷导致的虚高断档 Bug，改用各卷真实累计章序号！
检查项：①人名登记与近名簇 ②日期单调性 ③卷级文体计量漂移 ④跨卷 10 字级复读 ⑤单卷闪现角色 ⑥全书真实强度曲线。
"""
import argparse
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_loader import expand_volume_spec, load_config, num_to_cn  # noqa: E402
from ctx_lib import Outline  # noqa: E402


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Novel Forge 全书规模病质检")
    ap.add_argument("--project", default=None)
    ap.add_argument("--volumes", default=None, help="卷范围，如 1-6 或 1,3,5（默认全部配置卷）")
    a = ap.parse_args()

    cfg = load_config(a.project)
    spec = a.volumes or ("1-%d" % cfg.volume_count())
    try:
        vols = expand_volume_spec(spec, max_vol=999)
    except ValueError as e:  # 反向区间等参数错误：不静默当成空集
        sys.exit(str(e))
    data = {v: o for v in vols for o in [Outline(v, cfg)] if o.ok and o.chapters}
    active = sorted(data)
    print("======== 全书规模质检（卷 %s）========" % ("-".join(str(v) for v in active) or "无可用细纲"))
    if not active:
        return

    # ① 全局人名登记
    registry = defaultdict(list)
    for v in active:
        for row in data[v].people:
            name = (row[0] or "").strip()
            if name and name != "姓名":
                registry[name].append((v, (row[1] or "")[:18]))
    nears = defaultdict(set)
    for name in registry:
        if "·" in name:
            nears[name.split("·")[-1]].add(name)
        elif len(name) >= 2:
            nears[name[0]].add(name)
    multi = sum(1 for e in registry.values() if len({v for v, _ in e}) >= 2)
    print("① 人名登记：全库具名 %d 人；跨卷续用 %d 人" % (len(registry), multi))
    risky = {k: sorted(v) for k, v in nears.items() if len(v) >= 4}
    if risky:
        print("  · 高频同姓簇（≥4 人，注意区分度）：" + "；".join(k + "→" + "、".join(v[:6]) for k, v in sorted(risky.items())[:8]))

    # ② 日期单调性
    seq = []
    for v in active:
        for n in sorted(data[v].chapters):
            m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", data[v].chapters[n]["f"].get("时间地点", ""))
            if m:
                seq.append((v, n, int(m.group(1)) * 10000 + int(m.group(2)) * 100 + int(m.group(3)), m.group(0)))
    bad = [(b, a_) for a_, b in zip(seq, seq[1:]) if b[2] < a_[2]]
    print("② 日期单调性：可读日期 %d 章；%s" % (len(seq), "★倒流 %d 处" % len(bad) if bad else "无倒流"))
    for b, a_ in bad[:10]:
        print("    ★ 卷%d ch%d（%s）早于 卷%d ch%d（%s）" % (b[0], b[1], b[3], a_[0], a_[1], a_[3]))

    # ③ 卷级文体计量
    print("③ 文体计量（大纲均句长／对白‰／「的」‰／「了」‰）：")
    stats = {}
    for v in active:
        text = "".join(data[v].chapters[n]["f"].get("剧情", "") for n in sorted(data[v].chapters))
        sents = [s for s in re.split(r"[。！？]", text) if s.strip()]
        avg = sum(len(s) for s in sents) / max(1, len(sents))
        dia = sum(len(m.group(1)) for m in re.finditer(r"“([^“”]*)”", text))
        k = max(1, len(text))
        stats[v] = (avg, dia * 1000 // k, text.count("的") * 1000 // k, text.count("了") * 1000 // k)
        print("    卷%s：%02.1f 字／%d‰／%d‰／%d‰" % (num_to_cn(v), stats[v][0], stats[v][1], stats[v][2], stats[v][3]))
    for a_, b in zip(active, active[1:]):
        drift = abs(stats[a_][0] - stats[b][0])
        if drift > 2.5:
            print("    ★ 卷%s→卷%s 均句长漂移 %.1f 字" % (num_to_cn(a_), num_to_cn(b), drift))

    # ④ 跨卷 10 字级复读
    sh_vol = defaultdict(set)
    sh_cnt = Counter()
    punct = re.compile(r"[，。！？；：、—…「」『』（） “”\s]")
    min_vols = min(3, max(2, len(active)))
    for v in active:
        text = "".join(data[v].chapters[n]["f"].get("剧情", "") + data[v].chapters[n]["f"].get("人物状态", "") for n in sorted(data[v].chapters))
        clean = punct.sub("", text)
        for i in range(len(clean) - 9):
            sh = clean[i:i + 10]
            sh_vol[sh].add(v)
            sh_cnt[sh] += 1
    cross = [(k, len(vs), sh_cnt[k]) for k, vs in sh_vol.items() if len(vs) >= min_vols]
    cross.sort(key=lambda x: (-x[1], -x[2]))
    print("④ 跨卷复读（10 字级出现在 ≥%d 卷，前 12）：" % min_vols)
    for k, nv, n in cross[:12]:
        print("    ×%d（%d 卷）「%s」" % (n, nv, k))
    if not cross:
        print("    无")

    # ⑤ 单卷闪现角色
    flash = defaultdict(list)
    if len(active) >= 2:
        for v in active:
            for row in data[v].people:
                name = (row[0] or "").strip()
                if not name or name == "姓名":
                    continue
                cands = [x for x in ([name] + name.split("·")) if len(x) >= 2]
                present_vols = set()
                for vv in active:
                    for _n, c in data[vv].chapters.items():
                        t = c["f"].get("剧情", "") + c["f"].get("在场人物", "")
                        if any(x in t for x in cands):
                            present_vols.add(vv)
                            break
                if present_vols == {v}:
                    flash[v].append(name)
    print("⑤ 单卷闪现角色（仅在本卷出现）：")
    for v in active:
        if flash.get(v):
            print("    卷%s：%s" % (num_to_cn(v), "、".join(flash[v][:12])))
    if not any(flash.values()):
        print("    无")

    # ⑥ 全书真实强度曲线（兼容分卷重置编号与跨卷连续编号，避免对连续编号重复叠加偏移制造假断档）
    offsets = {}
    prev_end = 0
    for v in active:
        min_ch = min(data[v].chapters)
        max_ch = max(data[v].chapters)
        if prev_end > 0 and min_ch <= prev_end:
            offsets[v] = prev_end - (min_ch - 1)
        else:
            offsets[v] = 0
        prev_end = offsets[v] + max_ch
    line_pts = []
    for v in active:
        for n in sorted(data[v].chapters):
            f = data[v].chapters[n]["f"].get("线索", "")
            seg = " ".join(re.findall(r"（线：([^）]*)）", f))
            if "●" in seg or "常" in seg:
                line_pts.append((offsets[v] + n, v, n))
    best, span = 0, None
    for a_, b in zip(line_pts, line_pts[1:]):
        gap = b[0] - a_[0] - 1
        if gap > best:
            best, span = gap, (a_, b)
    gap_limit = int((cfg.qc or {}).get("line_gap_threshold", 25))
    if span:
        print("⑥ 全书强度曲线：主推/日常锚 %d 处；最长真实断档 %d 章（卷%d ch%d → 卷%d ch%d）" % (
            len(line_pts), best, span[0][1], span[0][2], span[1][1], span[1][2]))
        if best > gap_limit:
            print("    ★ 主推/日常锚最长断档 %d 章 > 阈值 %d 章" % (best, gap_limit))
    else:
        print("⑥ 全书强度曲线：主推/日常锚 %d 处；无断档可计" % len(line_pts))

    if bad or (span is not None and best > gap_limit):
        sys.exit(2)


if __name__ == "__main__":
    main()
