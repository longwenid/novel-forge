# -*- coding: utf-8 -*-
"""Novel Forge 原子定点修订机（零模型额度，先空跑全命中再落笔）。

修复原版 @一 路径映射错误：通过 BookConfig.resolve_at_path() 统一解析 @volN/@N/@中文卷号。
用法：
  python apply_fixes.py <修订单.py> [--project <目录>] [--apply] [--backup 标签] [--json]
"""
import argparse
import io
import json
import os
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_loader import load_config  # noqa: E402
import fixlib  # noqa: E402


def read(p):
    with io.open(p, encoding="utf-8") as f:
        return f.read().replace("\r\n", "\n")


def field_span(text, ch, field):
    m = re.search(r"^###\s*第\s*%d\s*章\s*《" % ch, text, re.M)
    if not m:
        raise ValueError("第 %d 章标题未找到" % ch)
    nxt = re.search(r"^###\s*第\s*\d+\s*章|^##\s", text[m.end():], re.M)
    end = m.end() + nxt.start() if nxt else len(text)
    blk = text[m.start():end]
    key = "- **%s**：" % field
    if blk.count(key) != 1:
        raise ValueError("第 %d 章「%s」字段命中 %d 处（应 1 处）" % (ch, field, blk.count(key)))
    a = blk.index(key)
    rest = blk[a + len(key):]
    nxt2 = re.search(r"\n- \*\*[^*]+\*\*：|\n###|\n##\s", rest)
    b = a + len(key) + (nxt2.start() if nxt2 else len(rest))
    return m.start() + a, m.start() + b


def is_readonly_authority(cfg, target_path):
    """强制执行权威只读红线：总纲、串联总表、口径裁定、参照包默认禁止通过修单改写。"""
    try:
        target = Path(target_path).resolve()
        rel = target.relative_to(cfg.root.resolve()).as_posix()
    except Exception:
        return False
    for key in ("outline_master", "series_seams", "ruling"):
        v = str(cfg.paths.get(key, "")).replace("\\", "/").strip()
        if not v:
            continue
        p = Path(v)
        if not p.is_absolute():
            p = cfg.root / p
        try:
            if p.resolve() == target:  # 归一后比较，兼容 './docs/总纲.md' 与绝对路径写法
                return True
        except OSError:
            continue
    canon_pat = str(cfg.paths.get("canon_pattern", "work/canon/vol{vol}.md")).replace("\\", "/")
    canon_prefix = canon_pat.split("{", 1)[0]
    if canon_prefix and rel.startswith(canon_prefix):
        return True
    return False


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Novel Forge 原子定点修订机")
    ap.add_argument("fixes")
    ap.add_argument("--project", default=None)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--dry-run", action="store_true", help="仅预演不写盘（默认行为，显式传参时优先于 --apply）")
    ap.add_argument("--backup", help="改前备份标签（写入配置中的 backups_dir）")
    ap.add_argument("--allow-readonly", action="store_true", help="显式解除权威只读红线（默认禁止修改总纲/串联总表/口径裁定/参照包）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    if a.dry_run:
        a.apply = False

    cfg = load_config(a.project)
    fixlib.bind_config(cfg)
    ns = {}
    with io.open(a.fixes, encoding="utf-8-sig") as f:
        exec(compile(f.read(), a.fixes, "exec"), ns)

    ch, gl = ns.get("CH", []), ns.get("GL", [])
    vol_default = int(ns.get("VOL", 1))

    def canon(p):
        # 归一化去重键：'docs/../x' 与 '@1/x' 解析出不同字符串但同一文件，归一后合并到同一 key
        return str(Path(p).resolve())

    texts, original_texts, plan, bad = {}, {}, [], 0
    for act, c, field, old, new in ch:
        p = canon(cfg.volume_work_dir(vol_default) / "parts" / ("act%d.md" % act))
        plan.append(("幕%d 第%d章 %s" % (act, c, field), p, old, new, c, field))
    for rel, old, new in gl:
        plan.append((rel, canon(cfg.resolve_at_path(rel)), old, new, None, None))

    details = []
    for label, p, old, new, c, field in plan:
        if not old:
            details.append(dict(ok=False, label=label, reason="空定位串修单，跳过并提示重新生成（空串永不唯一命中；gen_fixes 已改用字段行前缀定位）"))
            bad += 1
            continue
        if not a.allow_readonly and is_readonly_authority(cfg, p):
            details.append(dict(ok=False, label=label, reason="权威只读红线拦截：禁止修改只读权威文件（需显式 --allow-readonly）"))
            bad += 1
            continue
        if p not in texts:
            texts[p] = read(p) if os.path.exists(p) else None
            if texts[p] is not None:
                original_texts[p] = texts[p]  # 保留改前原文，供落笔失败时回滚
        t = texts[p]
        if t is None:
            details.append(dict(ok=False, label=label, reason="文件不存在"))
            bad += 1
            continue
        try:
            if c is not None:
                s, e = field_span(t, c, field)
                seg, n = t[s:e], t[s:e].count(old)
                if n == 1:
                    texts[p] = t[:s] + seg.replace(old, new, 1) + t[e:]
            else:
                n = t.count(old)
                if n == 1:
                    texts[p] = t.replace(old, new, 1)
        except ValueError as ex:
            details.append(dict(ok=False, label=label, reason=str(ex)))
            bad += 1
            continue
        if n != 1:
            details.append(dict(ok=False, label=label, reason="旧串命中 %d 处：%s" % (n, old[:40])))
            bad += 1
        else:
            details.append(dict(ok=True, label=label, old=old[:34], new=new[:44]))

    applied = False
    backup_rel = ""
    if a.apply and bad == 0:
        if a.backup:
            bdir = cfg.path("backups_dir") / a.backup
            for p in texts:
                dst = bdir / cfg.rel_posix(p)
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.exists():  # 已有同名备份不覆盖（.bak2、.bak3…），改前状态链不断
                    k = 2
                    while Path("%s.bak%d" % (dst, k)).exists():
                        k += 1
                    dst = Path("%s.bak%d" % (dst, k))
                shutil.copy2(p, dst)
            backup_rel = cfg.rel_posix(bdir)
        tmps, done = [], []
        try:
            for p, t in texts.items():
                tmp = Path(str(p) + ".applyfix.tmp")  # 先全部写同目录临时文件，再逐个原子替换
                with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
                    f.write(t)
                tmps.append((tmp, p))
            for tmp, p in tmps:
                os.replace(tmp, p)
                done.append(p)
            applied = True
        except OSError as ex:
            for p in done:  # 任一替换失败：按内存中保留的原文回滚已替换文件
                try:
                    with io.open(p, "w", encoding="utf-8", newline="\n") as f:
                        f.write(original_texts.get(p, ""))
                except OSError:
                    pass
            for tmp, _p in tmps:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
            sys.exit("写入失败已中止：%s；已回滚 %d 个已替换文件（%s），请重试或手动检查" % (
                ex, len(done), "、".join(cfg.rel_posix(p) for p in done) or "无"))

    if a.json:
        print(json.dumps({
            "ok": bad == 0,
            "total": len(plan),
            "hit": len(plan) - bad,
            "miss": bad,
            "applied": applied,
            "files_written": len(texts) if applied else 0,
            "backup": backup_rel,
            "failures": [d for d in details if not d["ok"]][:30],
        }, ensure_ascii=False, indent=1))
        sys.exit(1 if bad else 0)

    for d in details:
        if d["ok"]:
            print("✓ %s：%s → %s" % (d["label"], d["old"], d["new"]))
        else:
            print("✗ %s：%s" % (d["label"], d["reason"]))
    print("合计 %d 条：命中 %d，未命中 %d" % (len(plan), len(plan) - bad, bad))
    if not a.apply or bad:
        print("（空跑，未改任何文件）" if not a.apply else "（有未命中条目，未改任何文件）")
        sys.exit(1 if bad else 0)
    if backup_rel:
        print("备份：%d 个文件 → %s" % (len(texts), backup_rel))
    print("已写入 %d 个文件" % len(texts))


if __name__ == "__main__":
    main()
