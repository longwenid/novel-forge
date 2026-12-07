# -*- coding: utf-8 -*-
"""Novel Forge 仓库不变量与面向智能体文档 Lint 套件（0-Token 自动化门控）。

用可执行代码替代软性文字守则，守卫：
1. 权威只读红线：apply_fixes.py 默认硬拦截总纲/串联总表/口径裁定/参照包修改；
2. 配置强类型契约：validate_config() 捕获未知段、非法区间、非法 guards 正则；
3. 预算护栏契约：budget_guard.py 拦截 >25KB 原始事实源整读并放行按需包与切片读；
4. 插件领域中性与防文档漂移：零特定小说硬编码泄露、零废弃 UI 描述、无死链、无外部 CDN；
5. 全引擎/工作流 Python 语法编译通过。
"""
import ast
import json
import os
import py_compile
import re
import subprocess
import sys
import tempfile
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
ENGINE_DIR = PLUGIN_ROOT / "engine"
WORKFLOWS_DIR = PLUGIN_ROOT / "workflows"
HOOKS_DIR = PLUGIN_ROOT / "hooks"
SKILLS_DIR = PLUGIN_ROOT / "skills"

sys.path.insert(0, str(ENGINE_DIR))
import config_loader  # noqa: E402
import init_project  # noqa: E402


def test_python_compile():
    py_files = list(ENGINE_DIR.glob("*.py")) + list(HOOKS_DIR.glob("*.py")) + list((PLUGIN_ROOT / "mcp").glob("*.py"))
    assert len(py_files) >= 30, f"预期 >=30 个 Python 模块，实得 {len(py_files)}"
    for p in py_files:
        py_compile.compile(str(p), doraise=True)
    for wf in WORKFLOWS_DIR.glob("*.py"):
        # workflows use top-level await; validate syntax via wrapped async function
        src = wf.read_text(encoding="utf-8")
        indented = "\n".join("    " + ln for ln in src.splitlines())
        ast.parse("async def _wf():\n" + indented, filename=str(wf))


def test_validate_config_schema():
    assert config_loader.validate_config(config_loader.DEFAULT_CONFIG) == []
    assert config_loader.DEFAULT_CONFIG["style"]["prose_chars_min"] == 2000
    assert config_loader.DEFAULT_CONFIG["style"]["prose_chars_max"] == 8000
    bad_top = config_loader.validate_config({"unknown_key": 123})
    assert any("未知顶层配置段" in e for e in bad_top), bad_top
    bad_vol = config_loader.validate_config({"book": {"volume_count": 0, "volume_act_ranges": {"1": [[10, 5]]}}})
    assert len(bad_vol) >= 2, bad_vol
    bad_guard = config_loader.validate_config({
        "guards": {
            "dead_guards": [{"name": "甲"}],
            "custom_regex_guards": [{"id": "x", "pattern": "[unclosed"}],
        }
    })
    assert len(bad_guard) == 2, bad_guard


def test_readonly_authority_guard():
    with tempfile.TemporaryDirectory() as td:
        root, _, _ = init_project.init_project(td, title="只读测试", protagonist="林舟", volumes=1, acts=1, chapters_per_act=3)
        master = Path(root) / "docs" / "总纲.md"
        orig = master.read_text(encoding="utf-8")
        fix_file = Path(root) / "work" / "bad_fix.py"
        fix_file.parent.mkdir(parents=True, exist_ok=True)
        fix_file.write_text('GL = [("docs/总纲.md", "总纲", "篡改")]\n', encoding="utf-8")

        r = subprocess.run(
            [sys.executable, "-X", "utf8", str(ENGINE_DIR / "apply_fixes.py"), str(fix_file), "--project", str(root), "--apply", "--json"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        assert r.returncode != 0, "apply_fixes.py 必须拦截对只读总纲的修改"
        payload = json.loads(r.stdout.decode("utf-8"))
        assert not payload["ok"] and not payload["applied"]
        assert any("权威只读红线拦截" in f["reason"] for f in payload["failures"])
        assert master.read_text(encoding="utf-8") == orig, "只读文件不得被改动"


def test_budget_guard_enforcement():
    with tempfile.TemporaryDirectory() as td:
        root, _, _ = init_project.init_project(td, title="护栏测试", protagonist="林舟", volumes=1, acts=1, chapters_per_act=3)
        big_master = Path(root) / "docs" / "总纲.md"
        big_master.write_text("# 总纲\n" + ("测试正文内容" * 5000), encoding="utf-8")
        ctx_pack = Path(root) / "work" / "vol1" / "ctx" / "ch001.md"
        ctx_pack.parent.mkdir(parents=True, exist_ok=True)
        ctx_pack.write_text("# ch001\n" + ("按需包" * 5000), encoding="utf-8")

        def run_hook(payload):
            r = subprocess.run(
                [sys.executable, "-S", str(HOOKS_DIR / "budget_guard.py")],
                input=json.dumps(payload).encode("utf-8"),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            )
            assert r.returncode == 0, r.stdout.decode("utf-8", "replace")
            return json.loads(r.stdout.decode("utf-8"))

        # 1. Whole read of >25KB authority file -> deny
        d1 = run_hook({"hookEventName": "PreToolUse", "cwd": str(root), "toolCall": {"name": "read_file", "args": {"Path": str(big_master)}}})
        assert d1["decision"] == "deny", d1
        # 2. Sliced read <=250 lines -> allow
        d2 = run_hook({"hookEventName": "PreToolUse", "cwd": str(root), "toolCall": {"name": "read_file", "args": {"Path": str(big_master), "StartLine": 1, "EndLine": 50}}})
        assert d2["decision"] == "allow", d2
        # 3. On-demand ctx pack -> allow
        d3 = run_hook({"hookEventName": "PreToolUse", "cwd": str(root), "toolCall": {"name": "read_file", "args": {"Path": str(ctx_pack)}}})
        assert d3["decision"] == "allow", d3


def test_plugin_neutrality_and_doc_links():
    forbidden_domain_terms = ["余烬王座", "伊恩", "克莱恩", "贝克兰德", "仙门掌教", "断梁峰"]
    stale_doc_terms = ["墨金星仪", "每 1.8 秒", "28 个纯 Python"]
    for p in list(PLUGIN_ROOT.rglob("*.py")) + list(PLUGIN_ROOT.rglob("*.md")):
        if p.name == "test_invariants.py":
            continue
        txt = p.read_text(encoding="utf-8", errors="replace")
        for term in forbidden_domain_terms:
            assert term not in txt, f"{p.relative_to(PLUGIN_ROOT)} 泄露领域专名：{term}"
        if p.suffix == ".md":
            for stale in stale_doc_terms:
                assert stale not in txt, f"{p.relative_to(PLUGIN_ROOT)} 含已过期描述：{stale}"
    # Enforce agent-facing skill doc bloat ceiling (prevent unstructured text creep)
    skill_mds = list(SKILLS_DIR.rglob("*.md"))
    total_skill_bytes = sum(p.stat().st_size for p in skill_mds)
    assert total_skill_bytes <= 4096, f"skills/*.md 总字节 {total_skill_bytes} 超过 4KB 上限，请将规则转为代码/测试"
    # Check relative markdown links in skills
    for md in skill_mds:
        txt = md.read_text(encoding="utf-8")
        for m in re.finditer(r"\[[^\]]+\]\((\./[^)#]+)\)", txt):
            target = (md.parent / m.group(1)).resolve()
            assert target.exists(), f"{md.relative_to(PLUGIN_ROOT)} 存在死链：{m.group(1)}"
    # Check offline HTML has no external CDN
    html_p = PLUGIN_ROOT / "assets" / "workshop-dashboard.html"
    if html_p.exists():
        html = html_p.read_text(encoding="utf-8", errors="replace")
        assert "unpkg.com" not in html and "jsdelivr.net" not in html and "cdnjs.cloudflare.com" not in html


def test_b1d47aba_regressions():
    """回归测试：硬字数门控（2000-8000）、同章号重复文件 DUPS、批量连续性联动 prose_guards。"""
    with tempfile.TemporaryDirectory() as td:
        root, _, _ = init_project.init_project(td, title="回归测试", protagonist="林舟", volumes=1, acts=1, chapters_per_act=3)
        root = Path(root)
        # Configure guards (dead_guards + voice_rules)
        cfg_p = root / "novel.config.json"
        cfg_data = json.loads(cfg_p.read_text(encoding="utf-8"))
        cfg_data["guards"] = {
            "dead_guards": [{"name": "周老", "dead_after": 1}],
            "voice_rules": [{"name": "冷锋", "forbidden_terms": ["本座"]}],
        }
        cfg_p.write_text(json.dumps(cfg_data, ensure_ascii=False, indent=2), encoding="utf-8")

        ol = root / "outlines" / "第一卷细纲.md"
        ol.parent.mkdir(parents=True, exist_ok=True)
        ol.write_text(
            "# 第一卷细纲\n\n"
            "### 第 1 章《启程》\n- **时间地点**：2025-01-01，港口\n- **在场人物**：林舟\n"
            "- **剧情**：测试。\n- **线索**：—\n- **人物状态**：正常。\n- **章末钩子**：风停了。\n\n"
            "### 第 2 章《暗流》\n- **时间地点**：2025-01-02，港口\n- **在场人物**：林舟、冷锋\n"
            "- **剧情**：测试。\n- **线索**：—\n- **人物状态**：正常。\n- **章末钩子**：潮涨了。\n",
            encoding="utf-8",
        )
        pdir = root / "prose" / "第一卷"
        pdir.mkdir(parents=True, exist_ok=True)
        ch1 = pdir / "第001章_启程.md"

        # 1. Hard word-count gate: <2000 fails, >8000 fails, 2400 passes
        ch1.write_text("# 第 1 章 启程\n\n太短的正文。\n\n风停了。\n", encoding="utf-8")
        r_short = subprocess.run([sys.executable, "-X", "utf8", str(ENGINE_DIR / "check_prose.py"), "--project", str(root), str(ch1), "--json"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        assert r_short.returncode != 0 and not json.loads(r_short.stdout.decode("utf-8"))["ok"]

        ch1.write_text("# 第 1 章 启程\n\n" + ("海风吹过栈桥上的铁锚与缆绳。" * 650) + "\n\n风停了。\n", encoding="utf-8")
        r_long = subprocess.run([sys.executable, "-X", "utf8", str(ENGINE_DIR / "check_prose.py"), "--project", str(root), str(ch1), "--json"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        assert r_long.returncode != 0 and not json.loads(r_long.stdout.decode("utf-8"))["ok"]

        ch1.write_text("# 第 1 章 启程\n\n" + ("海风吹过栈桥上的铁锚与缆绳。" * 180) + "\n\n风停了。\n", encoding="utf-8")
        r_ok = subprocess.run([sys.executable, "-X", "utf8", str(ENGINE_DIR / "check_prose.py"), "--project", str(root), str(ch1), "--json"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        assert r_ok.returncode == 0 and json.loads(r_ok.stdout.decode("utf-8"))["ok"]

        # 2. Duplicate chapter files (DUPS) caught by ctx.py check and check_prose_continuity.py
        (pdir / "第001章_旧标题残留.md").write_text("# 第 1 章 旧标题残留\n\n旧稿。\n", encoding="utf-8")
        r_dup = subprocess.run([sys.executable, "-X", "utf8", str(ENGINE_DIR / "ctx.py"), "check", "--project", str(root), "--volume", "1", "--chapter", "1", "--json"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        dup_payload = json.loads(r_dup.stdout.decode("utf-8"))
        assert r_dup.returncode != 0 and any("DUPS" in x for x in dup_payload["supp_issues"]), dup_payload

        # 3. Batch continuity check catches DUPS, MISSING (ch3), and prose_guards (dead_guards + voice_rules in ch2)
        ch2 = pdir / "第002章_暗流.md"
        ch2.write_text(
            "# 第 2 章 暗流\n\n周老走上前说道：“准备出发。”\n\n冷锋冷笑：“本座绝不退让。”\n\n潮涨了。\n",
            encoding="utf-8",
        )
        r_cont = subprocess.run([sys.executable, "-X", "utf8", str(ENGINE_DIR / "check_prose_continuity.py"), "--project", str(root), "--volume", "1", "--from", "1", "--to", "3", "--json"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        cont = json.loads(r_cont.stdout.decode("utf-8"))
        assert "1" in cont["duplicate_chapters"], cont
        assert 3 in cont["missing_chapters"], cont
        assert len(cont["guard_violations"]) == 1 and cont["guard_violations"][0]["chapter"] == 2, cont


def test_end_to_end_release_pipeline():
    """端到端验证：大纲/细纲配置 → 完本整体质检阻断（缺章/字数不足）→ 补齐后放行并编译正式版 MD+TXT+Manifest。"""
    with tempfile.TemporaryDirectory() as td:
        root, _, _ = init_project.init_project(td, title="星海孤帆", protagonist="林舟", volumes=1, acts=1, chapters_per_act=2)
        root = Path(root)
        ol = root / "outlines" / "第一卷细纲.md"
        ol.parent.mkdir(parents=True, exist_ok=True)
        ol.write_text(
            "# 第一卷细纲\n\n"
            "### 第 1 章《起航》\n- **时间地点**：2025-01-01，港口\n- **在场人物**：林舟\n"
            "- **剧情**：起航。\n- **线索**：—\n- **人物状态**：正常。\n- **章末钩子**：风起了。\n\n"
            "### 第 2 章《远海》\n- **时间地点**：2025-01-02，外海\n- **在场人物**：林舟\n"
            "- **剧情**：远海。\n- **线索**：—\n- **人物状态**：正常。\n- **章末钩子**：灯塔亮了。\n",
            encoding="utf-8",
        )
        pdir = root / "prose" / "第一卷"
        pdir.mkdir(parents=True, exist_ok=True)
        ch1 = pdir / "第001章_起航.md"
        ch1.write_text("# 第 1 章 起航\n\n" + ("夜潮拍打着码头石阶，远方灯火渐明。" * 150) + "\n\n风起了。\n", encoding="utf-8")

        # 1. Missing ch2 -> publish must be BLOCKED (exit 2)
        r_blk = subprocess.run(
            [sys.executable, "-X", "utf8", str(ENGINE_DIR / "ctx.py"), "publish", "--project", str(root), "--volumes", "1", "--json"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        blk = json.loads(r_blk.stdout.decode("utf-8"))
        assert r_blk.returncode != 0 and not blk["published"] and blk["blocker_count"] >= 1, blk

        # 2. Add valid ch2 (>=2000 chars, with END_STATE block that must be stripped in release) -> publish PASS
        ch2 = pdir / "第002章_远海.md"
        ch2.write_text(
            "# 第 2 章 远海\n\n" + ("铁壳船破开灰雾，罗盘指针微微颤动。" * 150) + "\n\n灯塔亮了。\n\n===END_STATE===\n林舟已出海。\n",
            encoding="utf-8",
        )
        r_pub = subprocess.run(
            [sys.executable, "-X", "utf8", str(ENGINE_DIR / "ctx.py"), "publish", "--project", str(root), "--volumes", "1", "--version", "v1.0.0", "--json"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        pub = json.loads(r_pub.stdout.decode("utf-8"))
        assert r_pub.returncode == 0 and pub["published"] and pub["qc_passed"], pub
        md_p = root / pub["markdown"]
        txt_p = root / pub["txt"]
        epub_p = root / pub["epub"]
        man_p = root / pub["manifest"]
        assert md_p.exists() and txt_p.exists() and epub_p.exists() and man_p.exists()
        assert "END_STATE" not in md_p.read_text(encoding="utf-8")
        assert "END_STATE" not in txt_p.read_text(encoding="utf-8")
        # Verify EPUB 3 zip structure (mimetype first & uncompressed + container + opf + nav + chapters)
        import zipfile
        with zipfile.ZipFile(epub_p, "r") as zf:
            names = zf.namelist()
            assert names[0] == "mimetype" and zf.getinfo("mimetype").compress_type == zipfile.ZIP_STORED
            assert "META-INF/container.xml" in names and "OEBPS/content.opf" in names and "OEBPS/nav.xhtml" in names
            assert "OEBPS/ch0001.xhtml" in names and "OEBPS/ch0002.xhtml" in names
        man = json.loads(man_p.read_text(encoding="utf-8"))
        assert man["total_chapters"] == 2 and man["qc_passed"] is True
        assert len(man["artifacts"]["txt"]["sha256"]) == 64 and len(man["artifacts"]["epub"]["sha256"]) == 64

        # 3. Verify chapter state machine resume (partial draft NOT skipped; reviewed IS skipped) & climax_ranges
        import prose_guards
        cfg_obj = config_loader.load_config(str(root))
        assert not prose_guards.is_chapter_completed(cfg_obj, 1, 1, ch1, require_review=True)
        prose_guards.save_chapter_status(cfg_obj, 1, 1, "drafted", False, 2400, ch1)
        assert not prose_guards.is_chapter_completed(cfg_obj, 1, 1, ch1, require_review=True)
        prose_guards.save_chapter_status(cfg_obj, 1, 1, "gate_passed", True, 2400, ch1)
        assert prose_guards.is_chapter_completed(cfg_obj, 1, 1, ch1, require_review=False)
        assert not prose_guards.is_chapter_completed(cfg_obj, 1, 1, ch1, require_review=True)
        prose_guards.save_chapter_status(cfg_obj, 1, 1, "reviewed", True, 2400, ch1)
        assert prose_guards.is_chapter_completed(cfg_obj, 1, 1, ch1, require_review=True)

        assert config_loader.validate_config({"budget": {"climax_ranges": {"1": [[1, 3], [58, 60]]}}}) == []
        assert len(config_loader.validate_config({"budget": {"climax_ranges": {"1": [[10, 5]]}}})) == 1
        cfg_obj.budget["climax_ranges"] = {"1": [[1, 3]]}
        assert prose_guards.is_climax_chapter(cfg_obj, 1, 2) and not prose_guards.is_climax_chapter(cfg_obj, 1, 5)


def main():
    tests = [
        test_python_compile,
        test_validate_config_schema,
        test_readonly_authority_guard,
        test_budget_guard_enforcement,
        test_plugin_neutrality_and_doc_links,
        test_b1d47aba_regressions,
        test_end_to_end_release_pipeline,
    ]
    for fn in tests:
        fn()
        print(f"PASS {fn.__name__}")
    print(f"ALL {len(tests)} INVARIANT TESTS PASSED")


if __name__ == "__main__":
    main()
