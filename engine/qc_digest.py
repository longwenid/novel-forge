# -*- coding: utf-8 -*-
"""Novel Forge 多维度质检报告机械摘要器（零模型额度，100% 中性化）。

从任意多份原始质检报告（reports/qc/*.md）机械抽取「登记册摘要 + 通过项表 + index.json」，
供汇总者按需按源行回查，彻底避免汇总者一次性通读全部长篇报告。

双格式兼容：
- v2.2 真实产物：sweep 报告「## 一、」分节、Map 总账「### 1.」小节与「## 批次 #NNN」批次头、
  终审总报告「| 严重度 |」表格行（S/A/B）；
- 旧版登记册格式：「### [XX-n] 标题 + - **字段** 列表 + P-xx 通过项表」（当前无生产者，
  仅为回放历史报告保留解析）。
"""
import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_loader import load_config  # noqa: E402

# —— 旧版登记册格式（兼容保留）——
HEAD = re.compile(r"^#{3,4}\s*\[([A-Z]{1,3}\d?-[0-9A-Za-z]+)\]\s*(.+)$")
FIELD = re.compile(r"^\s*-\s*\*\*(严重度|类型|定位|证据|影响|修订建议|关联卷次)\*\*\s*[：:]\s*(.+)$")
PASS = re.compile(r"^\|\s*(P-[\dA-Za-z]+)\s*\|(.+)\|\s*$")
PASS_BULLET = re.compile(r"^\s*-\s*\*\*(P-[\dA-Za-z]+)\s*(.*?)\*\*\s*(.*)$")
BOLD = re.compile(r"^\*\*[A-Z]{1,3}\d?-[0-9A-Za-z]+")

# —— v2.2 真实产物格式 ——
SEC = re.compile(r"^(#{1,4})\s*(.+?)\s*$")  # 「## 一、」分节 /「### 1.」小节 /「## 批次 #NNN」/ H1 总标题
SEV_TABLE_ROW = re.compile(r"^\|\s*(S|A|B)\s*\|(.+)\|\s*$")  # 终审「| 严重度 |」表格数据行
TABLE_SEP = re.compile(r"^\|[\s:|\-]+\|?\s*$")  # 表格分隔行 | --- |
BULLET = re.compile(r"^\s*-\s+(.*\S)\s*$")  # 分节内条目（含子条目）
SEV_CODE = {"S": "致命", "A": "严重", "B": "一般"}
REJECT_TAGS = ("未过核实", "幻觉")  # 终审表「原文核实」列中被证伪/剔除的标记


def pass_item(line):
    m = PASS.match(line)
    if m:
        return m.group(1), m.group(2).strip().strip("|").strip()
    m = PASS_BULLET.match(line)
    if m:
        return m.group(1), (m.group(2).strip() + "：" + m.group(3).strip()).strip("：")
    return None


def severity(text):
    """严重度归一：兼容终审表 S/A/B 代码与旧版中文关键词（致命/严重/一般/建议）。"""
    text = str(text or "").strip()
    if text in SEV_CODE:
        return SEV_CODE[text]
    for key in ("致命", "严重", "一般", "建议"):
        if key in text:
            return key
    return "未标注"


def cut(text, limit):
    return text if len(text) <= limit else text[:limit] + "…"


def parse_report(path):
    """解析单份报告为（全行列表, 记录列表），记录统一带 start/end 源行区间（1 基、闭区间）。

    三类记录：
    - kind="row"    ：终审「| 严重度 |」表格行（id=R-NN，单行记录，字段映射 定位=章节/证据=冲突/修订建议=修补/核实=原文核实）；
    - kind="section"：真实产物「## 一、/### 1./## 批次 #NNN」分节（附条目数与首条样例）；
    - 旧版登记册记录（无 kind 键）：[XX-n] 标题 + **字段** 列表。
    """
    lines = path.read_text(encoding="utf-8").replace("\r\n", "\n").split("\n")
    records = []
    current = None  # 旧版登记册当前条目
    section = None  # 真实产物当前分节
    row_no = 0

    def _close(end_idx):
        nonlocal current, section
        if current is not None:
            current["end"] = end_idx
            records.append(current)
            current = None
        if section is not None:
            section["end"] = end_idx
            records.append(section)
            section = None

    for idx, line in enumerate(lines):
        head = HEAD.match(line)
        sec = None if head else SEC.match(line)
        if head or sec:
            _close(idx)
            if head:
                current = {"id": head.group(1), "title": head.group(2).strip(), "start": idx + 1, "end": None, "fields": {}}
            else:
                section = {
                    "id": "SEC-%02d" % (len(records) + 1), "title": sec.group(2).strip(),
                    "kind": "section", "start": idx + 1, "end": None,
                    "fields": {"条目数": "0", "首条": ""},
                }
            continue
        if TABLE_SEP.match(line):
            continue
        tr = SEV_TABLE_ROW.match(line)
        if tr:
            cells = [c.strip() for c in tr.group(2).split("|")]
            row_no += 1
            records.append({
                "id": "R-%02d" % row_no, "title": cells[0] if cells else "", "kind": "row",
                "start": idx + 1, "end": idx + 1,
                "fields": {
                    "严重度": SEV_CODE[tr.group(1)],
                    "类型": cells[0] if cells else "未标",
                    "定位": cells[1] if len(cells) > 1 else "未标",
                    "证据": cells[2] if len(cells) > 2 else "未标",
                    "修订建议": cells[3] if len(cells) > 3 else "未标",
                    "核实": cells[4] if len(cells) > 4 else "未标",
                },
            })
            if section is not None:
                section["fields"]["条目数"] = str(int(section["fields"]["条目数"]) + 1)
            continue
        if current is not None:
            f = FIELD.match(line)
            if f:
                if f.group(1) not in current["fields"]:
                    current["fields"][f.group(1)] = f.group(2).strip()
                continue
            if BOLD.match(line) or line.startswith("<!--"):
                _close(idx)
                continue
        elif section is not None:
            b = BULLET.match(line)
            if b:
                section["fields"]["条目数"] = str(int(section["fields"]["条目数"]) + 1)
                if not section["fields"]["首条"]:
                    section["fields"]["首条"] = cut(b.group(1), 60)
    _close(len(lines))
    for r in records:
        if r.get("kind") == "row":
            continue
        while r["end"] > r["start"] and not lines[r["end"] - 1].strip():
            r["end"] -= 1
    return lines, records


def digest_one(name, lines, records):
    row_recs = [
        r for r in records
        if r.get("kind") == "row"
        and not any(tag in r["fields"].get("核实", "") for tag in REJECT_TAGS)
    ]
    sec_recs = [r for r in records if r.get("kind") == "section"]
    legacy_recs = [r for r in records if r.get("kind") is None]
    buckets = {"致命": [], "严重": [], "一般": [], "建议": [], "未标注": []}
    for r in legacy_recs + row_recs:
        buckets[severity(r["fields"].get("严重度", ""))].append(r)
    counts = {k: len(v) for k, v in buckets.items() if v}
    out = [
        "# 登记册摘要｜%s" % name, "",
        "> 由脚本从 `%s.md` 机械抽取；按源行 L起–止 切片回查，勿整读原报告。" % name,
        "> 统计：%s｜分节 %d 个｜通过项 %d 条" % (
            "、".join("%s %d" % kv for kv in counts.items()) or "无",
            len(sec_recs), sum(1 for l in lines if pass_item(l)),
        ),
        "",
    ]
    if sec_recs:
        out += ["## 分节速览（「## 一、/### 1.」真实产物结构，按源行回查）", ""]
        for s in sec_recs[:80]:
            sample = s["fields"].get("首条") or ""
            out.append("- %s｜条目 %s｜源行 L%d–L%d%s" % (
                cut(s["title"], 80), s["fields"].get("条目数", "0"), s["start"], s["end"],
                ("｜首条：" + sample) if sample else ""))
        out.append("")
    heavy = buckets["致命"] + buckets["严重"]
    if heavy:
        out += ["## 致命与严重（需切片回查原文）", ""]
        for r in heavy:
            f = r["fields"]
            loc = f.get("定位", f.get("关联卷次", "未标"))
            extra = ("｜核实：" + cut(f["核实"], 40)) if f.get("核实") else ""
            out.append("- **[%s]** %s｜%s｜源行 L%d–L%d%s" % (
                r["id"], cut(r["title"], 60), cut(str(loc), 60), r["start"], r["end"], extra))
        out.append("")
    for key in ("一般", "建议", "未标注"):
        if not buckets[key]:
            continue
        out += ["## %s" % key, ""]
        for r in buckets[key]:
            f = r["fields"]
            loc = f.get("定位", f.get("关联卷次", "未标"))
            out.append("- **[%s]** %s｜定位：%s｜改法：%s｜源行 L%d–L%d" % (
                r["id"], cut(r["title"], 60), cut(str(loc), 70),
                cut(str(f.get("修订建议", "未标")), 150), r["start"], r["end"]))
        out.append("")
    sevmap = {r["id"]: severity(r["fields"].get("严重度", "")) for r in legacy_recs + row_recs}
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
        # 真实产物（终审表）中被独立核实员证伪/剔除的行同样是有价值的「排除项」，纳入通过项表
        for r in records:
            if r.get("kind") == "row" and any(tag in r["fields"].get("核实", "") for tag in REJECT_TAGS):
                passes.append("| %s | %s | 已排除：%s（%s） |" % (
                    p.stem, r["id"], cut(r["title"], 40).replace("|", "｜"),
                    cut(r["fields"].get("定位", ""), 60).replace("|", "｜")))
    (out_dir / "pass_items.md").write_text(
        "# 各维度通过项摘要\n\n| 报告 | 编号 | 内容 |\n| --- | --- | --- |\n" + "\n".join(passes) + "\n",
        encoding="utf-8", newline="\n",
    )
    (out_dir / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("摘要完成：%d 份报告 → %s" % (len(index), cfg.rel_posix(out_dir)))


if __name__ == "__main__":
    main()
