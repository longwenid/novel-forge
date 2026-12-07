# -*- coding: utf-8 -*-
"""Novel Forge 多维度质检报告机械摘要器（零模型额度，100% 中性化）。

从任意多份原始质检报告（reports/qc/*.md）机械抽取「登记册摘要 + 通过项表 + index.json」，
供汇总者按需按源行回查，彻底避免汇总者一次性通读全部长篇报告。
"""
import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_loader import load_config  # noqa: E402

HEAD = re.compile(r"^#{3,4}\s*\[([A-Z]{1,3}\d?-[0-9A-Za-z]+)\]\s*(.+)$")
FIELD = re.compile(r"^\s*-\s*\*\*(严重度|类型|定位|证据|影响|修订建议|关联卷次)\*\*\s*[：:]\s*(.+)$")
PASS = re.compile(r"^\|\s*(P-[\dA-Za-z]+)\s*\|(.+)\|\s*$")
PASS_BULLET = re.compile(r"^\s*-\s*\*\*(P-[\dA-Za-z]+)\s*(.*?)\*\*\s*(.*)$")
BOLD = re.compile(r"^\*\*[A-Z]{1,3}\d?-[0-9A-Za-z]+")


def pass_item(line):
    m = PASS.match(line)
    if m:
        return m.group(1), m.group(2).strip().strip("|").strip()
    m = PASS_BULLET.match(line)
    if m:
        return m.group(1), (m.group(2).strip() + "：" + m.group(3).strip()).strip("：")
    return None


def severity(text):
    for key in ("致命", "严重", "一般", "建议"):
        if key in text:
            return key
    return "未标注"


def cut(text, limit):
    return text if len(text) <= limit else text[:limit] + "…"


def parse_report(path):
    lines = path.read_text(encoding="utf-8").replace("\r\n", "\n").split("\n")
    records, current = [], None
    for idx, line in enumerate(lines):
        head = HEAD.match(line)
        if head:
            if current is not None:
                current["end"] = idx
            current = {"id": head.group(1), "title": head.group(2).strip(), "start": idx + 1, "end": None, "fields": {}}
            records.append(current)
            continue
        if current is None:
            continue
        if line.startswith("#") or BOLD.match(line) or line.startswith("<!--"):
            current["end"] = idx
            current = None
            continue
        f = FIELD.match(line)
        if f and f.group(1) not in current["fields"]:
            current["fields"][f.group(1)] = f.group(2).strip()
    for r in records:
        if r["end"] is None:
            r["end"] = len(lines)
        while r["end"] > r["start"] and not lines[r["end"] - 1].strip():
            r["end"] -= 1
    return lines, records


def digest_one(name, lines, records):
    buckets = {"致命": [], "严重": [], "一般": [], "建议": [], "未标注": []}
    for r in records:
        buckets[severity(r["fields"].get("严重度", ""))].append(r)
    counts = {k: len(v) for k, v in buckets.items() if v}
    out = [
        "# 登记册摘要｜%s" % name, "",
        "> 由脚本从 `%s.md` 机械抽取；按源行 L起–止 切片回查，勿整读原报告。" % name,
        "> 统计：%s｜通过项 %d 条" % ("、".join("%s %d" % kv for kv in counts.items()) or "无", sum(1 for l in lines if pass_item(l))),
        "",
    ]
    heavy = buckets["致命"] + buckets["严重"]
    if heavy:
        out += ["## 致命与严重（需切片回查原文）", ""]
        for r in heavy:
            f = r["fields"]
            out.append("- **[%s]** %s｜%s｜%s｜源行 L%d–%d" % (
                r["id"], r["title"], f.get("类型", "未标"), f.get("关联卷次", "未标"), r["start"], r["end"]))
        out.append("")
    for key in ("一般", "建议", "未标注"):
        if not buckets[key]:
            continue
        out += ["## %s" % key, ""]
        for r in buckets[key]:
            f = r["fields"]
            out.append("- **[%s]** %s｜定位：%s｜改法：%s｜源行 L%d–%d" % (
                r["id"], r["title"], cut(f.get("定位", "未标"), 70), cut(f.get("修订建议", "未标"), 150), r["start"], r["end"]))
        out.append("")
    sevmap = {r["id"]: k for k, grp in buckets.items() for r in grp}
    return "\n".join(out), counts, sevmap


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Novel Forge 多维质检报告机械摘要")
    ap.add_argument("--project", default=None)
    ap.add_argument("--src", default=None, help="原始报告目录（默认 reports_dir/qc）")
    ap.add_argument("names", nargs="*", help="仅处理指定报告名（不含 .md）")
    a = ap.parse_args()

    cfg = load_config(a.project)
    src = Path(a.src) if a.src else (cfg.path("reports_dir") / "qc")
    out_dir = src / "digests"
    if not src.exists():
        sys.exit("目录不存在：%s" % src)
    out_dir.mkdir(parents=True, exist_ok=True)
    wanted = set(a.names)
    index, passes = {}, []
    for p in sorted(src.glob("*.md")):
        if wanted and p.stem not in wanted:
            continue
        lines, records = parse_report(p)
        text, counts, sevmap = digest_one(p.stem, lines, records)
        (out_dir / ("digest_%s.md" % p.stem)).write_text(text, encoding="utf-8", newline="\n")
        index[p.stem] = {
            "chars": len("\n".join(lines)), "records": [r["id"] for r in records],
            "counts": counts, "sev": sevmap, "digest_chars": len(text),
        }
        for l in lines:
            it = pass_item(l)
            if it:
                passes.append("| %s | %s | %s |" % (p.stem, it[0], cut(it[1].replace("|", "｜"), 150)))
    (out_dir / "pass_items.md").write_text(
        "# 各维度通过项摘要\n\n| 报告 | 编号 | 内容 |\n| --- | --- | --- |\n" + "\n".join(passes) + "\n",
        encoding="utf-8", newline="\n",
    )
    (out_dir / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("摘要完成：%d 份报告 → %s" % (len(index), cfg.rel_posix(out_dir)))


if __name__ == "__main__":
    main()
