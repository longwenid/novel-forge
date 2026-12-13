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
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_loader import cn_to_num, load_config  # noqa: E402
import fixlib  # noqa: E402
import prose_guards  # noqa: E402

_PROSE_FILE_RE = re.compile(r"^第([〇零一二三四五六七八九十百千\d]+)章(?:[_\-\s].*)?\.md$")


def _detect_prose_vol_ch(cfg, path_str):
    """若 path_str 是某卷的正文章节文件，返回 (volume, chapter)；否则返回 None。"""
    rp = Path(path_str).resolve()
    if rp.suffix.lower() != ".md":
        return None
    m = _PROSE_FILE_RE.match(rp.name)
    if not m:
        return None
    ch_num = cn_to_num(m.group(1))
    if ch_num is None:
        return None
    parent_s = rp.parent.as_posix()
    if os.name == "nt":
        parent_s = parent_s.lower()
    for v in range(1, max(1, cfg.volume_count()) + 1):
        try:
            pdir_s = cfg.prose_dir(v).resolve().as_posix()
        except OSError:
            continue
        if os.name == "nt":
            pdir_s = pdir_s.lower()
        if pdir_s == parent_s:
            return v, ch_num
    # 兜底：卷数超出 volume_count 配置时按目录名 volN / 第X卷 识别
    vm = re.match(r"^(?:vol|第)([〇零一二三四五六七八九十百\d]+)卷?$", rp.parent.name, re.I)
    if vm:
        vv = cn_to_num(vm.group(1))
        if vv is not None:
            return vv, ch_num
    return None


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
    """强制执行权威只读红线：总纲、串联总表、口径裁定、参照包默认禁止通过修单改写。

    比较一律在 resolve() 之后做，且不要求目标位于项目根内：权威文件配置成项目根之外的绝对路径
    （共享盘总纲）、修单用 ../ 引用、canon_pattern 写成 './work/canon/…' 或绝对路径，都必须同样拦住。
    """
    root = cfg.root.resolve()
    try:
        target = Path(target_path).resolve()
    except OSError:
        return False
    for key in ("outline_master", "series_seams", "ruling"):
        v = str(cfg.paths.get(key, "") or "").replace("\\", "/").strip()
        if not v:
            continue
        p = Path(v)
        try:
            if (p if p.is_absolute() else root / p).resolve() == target:
                return True
        except OSError:
            continue
    canon_pat = str(cfg.paths.get("canon_pattern", "") or "work/canon/vol{vol}.md").replace("\\", "/")
    canon_prefix = canon_pat.split("{", 1)[0]  # 文件名前缀（如 work/canon/vol），不是目录
    if canon_prefix.strip("./"):
        try:
            canon_base = (root / canon_prefix).resolve().as_posix().rstrip("/")
            root_s = root.as_posix().rstrip("/")
            target_s = target.as_posix()
            if os.name == "nt":  # Windows 路径不区分大小写
                canon_base, root_s, target_s = canon_base.lower(), root_s.lower(), target_s.lower()
            if canon_base != root_s and target_s.startswith(canon_base):
                return True
        except OSError:
            pass
    return False


def guard_writable_out(cfg, out_path, what="--out"):
    """带 --out 的脚本落盘前的红线守卫：返回按项目根解析后的路径；命中权威只读文件直接非零退出。

    相对路径按项目根解析（不按进程 cwd）。报告 / 修单 / 整合稿都不得直接写进总纲、串联总表、口径裁定、参照包。
    """
    p = Path(out_path)
    if not p.is_absolute():
        p = cfg.root / p
    if is_readonly_authority(cfg, p):
        sys.exit("拒绝写出：%s 命中权威只读红线（总纲/串联总表/口径裁定/参照包），请改用其他 %s 路径" % (cfg.rel_posix(p), what))
    return p


def _backup_dst(bdir: Path, root: Path, p: str) -> Path:
    """备份落点：项目内文件按相对路径镜像到备份目录；项目根之外的文件（绝对路径 / ../ 的修单目标）归到 _external/ 下。

    此前根外路径经 rel_posix 原样返回，bdir / 绝对路径 == 目标文件本身，备份会落到源文件旁边。
    """
    rp = Path(p).resolve()
    try:
        return bdir / rp.relative_to(root.resolve())
    except ValueError:
        parts = [re.sub(r'[<>:"/\\|?*]', "_", x) for x in re.split(r"[\\/]+", str(rp)) if x]
        return bdir.joinpath("_external", *parts)


def _replace_with_retry(src, dst, tries=6, wait=0.1):
    """os.replace：Windows 下目标被编辑器/杀软/同步客户端短暂占用时退避重试，仍失败才抛出。"""
    for i in range(tries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(wait * (i + 1))


def _restore_text(p, text, tries=4, wait=0.15):
    """回滚：把改前原文写回。返回 None 表示成功，否则返回最后一次异常（调用方必须如实上报）。"""
    last = None
    for _ in range(tries):
        try:
            with io.open(p, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
            return None
        except OSError as ex:
            last = ex
            time.sleep(wait)
    return last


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
    invalidated_chapters = []
    if a.apply and bad == 0:
        if a.backup:
            bdir = cfg.path("backups_dir") / a.backup
            for p in texts:
                dst = _backup_dst(bdir, cfg.root, p)  # 根外目标归到 _external/ 下：备份路径绝不能算成目标文件本身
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
                _replace_with_retry(tmp, p)
                done.append(p)
            applied = True
            for p in done:
                vc = _detect_prose_vol_ch(cfg, p)
                if vc is not None:
                    v_id, ch_id = vc
                    inv = prose_guards.invalidate_chapter_status(cfg, v_id, ch_id, reason="apply_fixes")
                    invalidated_chapters.append({
                        "volume": v_id,
                        "chapter": ch_id,
                        "file": cfg.rel_posix(p),
                        "status_invalidated": inv,
                    })
        except OSError as ex:
            rolled, stuck = [], []
            for p in done:  # 任一替换失败：按内存中保留的原文回滚已替换文件
                err_x = _restore_text(p, original_texts.get(p, ""))
                (stuck if err_x else rolled).append((p, err_x))
            for tmp, _p in tmps:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
            msg = "写入失败已中止：%s；已回滚 %d 个已替换文件（%s）" % (
                ex, len(rolled), "、".join(cfg.rel_posix(p) for p, _ in rolled) or "无")
            if stuck:  # 回滚自身失败（文件被杀软/同步客户端瞬时占用等）：如实上报，绝不谎称「已回滚」
                msg += "；【警告】另有 %d 个文件回滚失败、仍是新内容（%s），项目处于半更新态，请关闭占用进程后%s" % (
                    len(stuck), "、".join("%s（%s）" % (cfg.rel_posix(p), e) for p, e in stuck),
                    ("从改前备份恢复：%s" % backup_rel) if backup_rel else "按修单逐个手动还原")
            sys.exit(msg + "，请重试或手动检查")

    if a.json:
        print(json.dumps({
            "ok": bad == 0,
            "total": len(plan),
            "hit": len(plan) - bad,
            "miss": bad,
            "applied": applied,
            "files_written": len(texts) if applied else 0,
            "backup": backup_rel,
            "invalidated_chapters": invalidated_chapters,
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
    if invalidated_chapters:
        tags = "、".join("vol%d ch%d" % (it["volume"], it["chapter"]) for it in invalidated_chapters)
        print("受改正文章节已标记需复验（章状态已失效）：%s" % tags)


if __name__ == "__main__":
    main()
