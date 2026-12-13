# -*- coding: utf-8 -*-
"""Novel Forge 仓库不变量与面向智能体文档 Lint 套件（0-Token 自动化门控）。

用可执行代码替代软性文字守则，守卫：
1. 权威只读红线：apply_fixes.py 默认硬拦截总纲/串联总表/口径裁定/参照包修改；
2. 配置强类型契约：validate_config() 捕获未知段、非法区间、非法 guards 正则；
3. 插件领域中性与防文档漂移：零特定小说硬编码泄露、零废弃 UI 描述、无死链、无外部 CDN；
4. 全引擎/工作流 Python 语法编译通过。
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


def test_plugin_neutrality_and_doc_links():
    forbidden_domain_terms = ["余烬王座", "伊恩", "克莱恩", "贝克兰德", "仙门掌教", "断梁峰"]
    stale_doc_terms = ["墨金星仪", "每 1.8 秒", "28 个纯 Python"]
    scan_files = list(PLUGIN_ROOT.rglob("*.py")) + list(PLUGIN_ROOT.rglob("*.md")) + [PLUGIN_ROOT / ".zcode-plugin" / "plugin.json"]
    for p in scan_files:
        if not p.exists() or p.name == "test_invariants.py":
            continue
        txt = p.read_text(encoding="utf-8", errors="replace")
        for term in forbidden_domain_terms:
            assert term not in txt, f"{p.relative_to(PLUGIN_ROOT)} 泄露领域专名：{term}"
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

        # 1b. Hard dialogue-ratio gate (>=20%): 0% narration-only fails, >=20% dialogue passes, --no-dialog-gate bypasses
        ch1.write_text("# 第 1 章 启程\n\n" + ("海风吹过栈桥上的铁锚与缆绳。" * 180) + "\n\n风停了。\n", encoding="utf-8")
        r_nodlg = subprocess.run([sys.executable, "-X", "utf8", str(ENGINE_DIR / "check_prose.py"), "--project", str(root), str(ch1), "--json"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        nodlg_res = json.loads(r_nodlg.stdout.decode("utf-8"))
        assert r_nodlg.returncode != 0 and not nodlg_res["ok"] and any("对白比例不足" in e for e in nodlg_res["results"][0]["errors"]), nodlg_res

        r_bypass = subprocess.run([sys.executable, "-X", "utf8", str(ENGINE_DIR / "check_prose.py"), "--project", str(root), str(ch1), "--no-dialog-gate", "--no-webnovel-gates", "--json"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        assert r_bypass.returncode == 0 and json.loads(r_bypass.stdout.decode("utf-8"))["ok"]

        ch1.write_text(
            "# 第 1 章 启程\n\n"
            + ("海风吹过栈桥上的铁锚与缆绳，林舟道：“今晚潮水涨得比昨日更快，必须立刻启航。”\n" * 70)
            + "\n风停了。\n",
            encoding="utf-8",
        )
        r_ok = subprocess.run([sys.executable, "-X", "utf8", str(ENGINE_DIR / "check_prose.py"), "--project", str(root), str(ch1), "--json"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        ok_res = json.loads(r_ok.stdout.decode("utf-8"))
        assert r_ok.returncode == 0 and ok_res["ok"] and ok_res["results"][0]["dialog_pct"] >= 20.0, ok_res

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
        ch1.write_text("# 第 1 章 起航\n\n" + ("夜潮拍打着码头石阶，林舟低声道：“今晚风向不对，准备起航。”\n" * 85) + "\n风起了。\n", encoding="utf-8")

        # 1. Missing ch2 -> publish must be BLOCKED (exit 2)
        r_blk = subprocess.run(
            [sys.executable, "-X", "utf8", str(ENGINE_DIR / "ctx.py"), "publish", "--project", str(root), "--volumes", "1", "--json"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        blk = json.loads(r_blk.stdout.decode("utf-8"))
        assert r_blk.returncode != 0 and not blk["published"] and blk["blocker_count"] >= 1, blk

        # 2. Add valid ch2 (>=2000 chars, with END_STATE block that must be stripped in release)
        ch2 = pdir / "第002章_远海.md"
        ch2.write_text(
            "# 第 2 章 远海\n\n" + ("铁壳船破开灰雾，水手喊道：“前方灯塔信号已亮，保持航向！”\n" * 85) + "\n灯塔亮了。\n\n===END_STATE===\n林舟已出海。\n",
            encoding="utf-8",
        )
        # 2a. 硬红线：深度质检未执行时，禁止发布正式版！
        r_no_dqc = subprocess.run(
            [sys.executable, "-X", "utf8", str(ENGINE_DIR / "ctx.py"), "publish", "--project", str(root), "--volumes", "1", "--json"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        no_dqc = json.loads(r_no_dqc.stdout.decode("utf-8"))
        assert r_no_dqc.returncode != 0 and not no_dqc["published"] and any("深度质检未执行" in b for b in no_dqc["blockers"]), no_dqc

        # 2b. 硬红线：深度质检仍在运行（status=running）时，严禁提前发布！
        import manuscript_qc as mqc
        cfg_obj = config_loader.load_config(str(root))
        fp = mqc.compute_manuscript_fingerprint(cfg_obj, vol_list=[1])
        master_p = root / "work" / "reports" / "manuscript-qc-master.json"
        master_p.parent.mkdir(parents=True, exist_ok=True)
        master_p.write_text(json.dumps({
            "status": "running", "release_ready": False, "volumes": [1],
            "manuscript_sha256": fp["manuscript_sha256"],
        }, ensure_ascii=False), encoding="utf-8")
        r_run = subprocess.run(
            [sys.executable, "-X", "utf8", str(ENGINE_DIR / "ctx.py"), "publish", "--project", str(root), "--volumes", "1", "--json"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        blk_run = json.loads(r_run.stdout.decode("utf-8"))
        assert r_run.returncode != 0 and not blk_run["published"] and any("深度质检未结束" in b for b in blk_run["blockers"]), blk_run

        # 2c. 硬红线：正文修改导致指纹过期 → 禁止发布！
        master_p.write_text(json.dumps({
            "status": "completed", "release_ready": True, "volumes": [1],
            "phases_completed": ["sweep", "map", "reduce_verify", "master_report"],
            "manuscript_sha256": "0" * 64, "verified_s_count": 0, "verified_a_count": 0, "verified_reduce_findings": [],
        }, ensure_ascii=False), encoding="utf-8")
        r_stale = subprocess.run(
            [sys.executable, "-X", "utf8", str(ENGINE_DIR / "ctx.py"), "publish", "--project", str(root), "--volumes", "1", "--json"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        blk_stale = json.loads(r_stale.stdout.decode("utf-8"))
        assert r_stale.returncode != 0 and not blk_stale["published"] and any("深度质检已过期" in b for b in blk_stale["blockers"]), blk_stale

        # 2d. 硬红线：存在核实成立的 S 级硬伤 → 禁止发布！
        master_p.write_text(json.dumps({
            "status": "completed", "release_ready": False, "volumes": [1],
            "phases_completed": ["sweep", "map", "reduce_verify", "master_report"],
            "manuscript_sha256": fp["manuscript_sha256"], "verified_s_count": 1, "verified_a_count": 0,
            "verified_reduce_findings": [{"ref": "F1", "severity": "S", "conflict_detail": "吃书"}],
        }, ensure_ascii=False), encoding="utf-8")
        r_sa = subprocess.run(
            [sys.executable, "-X", "utf8", str(ENGINE_DIR / "ctx.py"), "publish", "--project", str(root), "--volumes", "1", "--json"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        blk_sa = json.loads(r_sa.stdout.decode("utf-8"))
        assert r_sa.returncode != 0 and not blk_sa["published"] and any("深度质检未通过" in b for b in blk_sa["blockers"]), blk_sa

        # 2e. 硬红线：工坊遥测显示质检工作流仍在 running 或章节终态未清零 → 禁止发布！
        import prose_guards
        ws_p = root / "work" / "reports" / "workshop-state.json"
        ws_p.write_text(json.dumps({"active_run": {"status": "running", "workflow": "manuscript_audit", "current_phase": "3. Reduce"}}, ensure_ascii=False), encoding="utf-8")
        prose_guards.save_chapter_status(cfg_obj, 1, 2, "drafted", False, 2400, ch2)
        master_p.write_text(json.dumps({
            "status": "completed", "release_ready": True, "volumes": [1],
            "phases_completed": ["sweep", "map", "reduce_verify", "master_report"],
            "manuscript_sha256": fp["manuscript_sha256"], "verified_s_count": 0, "verified_a_count": 0, "verified_reduce_findings": [],
        }, ensure_ascii=False), encoding="utf-8")
        r_ws = subprocess.run(
            [sys.executable, "-X", "utf8", str(ENGINE_DIR / "ctx.py"), "publish", "--project", str(root), "--volumes", "1", "--json"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        blk_ws = json.loads(r_ws.stdout.decode("utf-8"))
        assert r_ws.returncode != 0 and not blk_ws["published"]
        assert any("质检工作流运行中" in b for b in blk_ws["blockers"]) and any("质检未完结" in b for b in blk_ws["blockers"]), blk_ws

        # 2f. 全部质检完结、指纹匹配、S/A 清零且章节已审 → 正常放行发布正式版！
        ws_p.write_text(json.dumps({"active_run": {"status": "completed", "workflow": "manuscript_audit"}}, ensure_ascii=False), encoding="utf-8")
        prose_guards.save_chapter_status(cfg_obj, 1, 2, "reviewed", True, 2400, ch2)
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
        assert man["total_chapters"] == 2 and man["qc_passed"] is True and man["deep_qc"]["ok"] is True
        assert man["manuscript_sha256"] == fp["manuscript_sha256"]
        assert len(man["artifacts"]["txt"]["sha256"]) == 64 and len(man["artifacts"]["epub"]["sha256"]) == 64

        # 3. Verify chapter state machine resume (partial draft NOT skipped; reviewed IS skipped) & climax_ranges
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


def test_v2_world_kernel_and_epistemic_fog():
    """v2 世界内核测试：事件溯源 MVCC 时间旅行、硬约束断言、三层认知图谱（含误判与读者视角）、幕后世界时钟。"""
    import world_kernel as wk
    with tempfile.TemporaryDirectory() as td:
        root, _, _ = init_project.init_project(td, title="雾港编年", protagonist="林舟", volumes=2, acts=2, chapters_per_act=10)
        cfg = config_loader.load_config(str(root))
        wk.init_world_ledger(cfg)
        # Configure travel physics & custom tier assertion
        rules = wk.load_world_rules(cfg)
        rules["travel_matrix"] = {"雾港<->北境": 5}
        rules["max_power_jump_per_chapter"] = 2
        wk.world_rules_path(cfg).write_text(json.dumps(rules, ensure_ascii=False, indent=2), encoding="utf-8")

        wk.append_events(cfg, [
            {"tick": 1, "volume": 1, "chapter": 1, "type": "ENTITY_UPSERT", "actor": "林舟", "payload": {"id": "林舟", "name": "林舟", "location": "雾港", "power_tier": 1, "resources": {"银币": 100}}},
            {"tick": 1, "volume": 1, "chapter": 1, "type": "ENTITY_UPSERT", "actor": "周老", "payload": {"id": "周老", "name": "周老", "location": "雾港", "power_tier": 3}},
            {"tick": 1, "volume": 1, "chapter": 1, "type": "ITEM_UPSERT", "actor": "林舟", "target": "信物玉佩", "payload": {"id": "信物玉佩", "name": "信物玉佩", "owner": "林舟"}},
            {"tick": 2, "volume": 1, "chapter": 2, "type": "FACT_ASSERT", "target": "F_MOLE", "payload": {"fact_id": "F_MOLE", "summary": "内鬼是港务副官", "truth_value": "副官", "known_by": ["周老"], "reader_knows": True, "leak_keywords": ["副官是内鬼"]}},
            {"tick": 2, "volume": 1, "chapter": 2, "type": "BELIEF_SET", "actor": "林舟", "target": "F_MOLE", "payload": {"fact_id": "F_MOLE", "state": "BELIEVES_FALSE", "believed_value": "林舟误以为内鬼是船长"}},
            {"tick": 3, "volume": 1, "chapter": 3, "type": "ENTITY_DIE", "target": "周老", "payload": {}},
            {"tick": 4, "volume": 1, "chapter": 4, "type": "ITEM_CONSUME", "actor": "林舟", "target": "信物玉佩", "payload": {"item_id": "信物玉佩", "owner": "林舟"}},
            {"tick": 5, "volume": 1, "chapter": 5, "type": "FACTION_UPSERT", "actor": "黑帆会", "payload": {"id": "黑帆会", "name": "黑帆会", "goal": "夺港", "cadence": 5, "last_tick": 5, "resources": 100, "agenda": [{"summary": "黑帆会暗中封锁外海航道", "resource_cost": 20, "public_rumor": "外海商船三日未归"}]}},
        ])

        # MVCC time-travel: at tick=2 周老 is alive & 玉佩 unconsumed; at tick=5 周老 is dead & 玉佩 consumed
        c2, v2, _ = wk.materialize(cfg, up_to_tick=2)
        s2 = wk.snapshot_dict(c2, tick=2, pov="林舟")
        c2.close()
        assert not v2 and s2["entities"]["周老"]["alive"] is True and s2["items"]["信物玉佩"]["consumed"] is False
        assert len(s2["epistemic_view"]["false_beliefs"]) == 1 and len(s2["epistemic_view"]["dramatic_irony"]) == 1

        c5, v5, _ = wk.materialize(cfg, up_to_tick=5)
        s5 = wk.snapshot_dict(c5, tick=5)
        c5.close()
        assert not v5 and s5["entities"]["周老"]["alive"] is False and s5["items"]["信物玉佩"]["consumed"] is True

        # World invariant checks on bad candidate events (dry-run via extra_events)
        bad_evs = [
            {"event_id": "BAD1", "tick": 6, "volume": 1, "chapter": 6, "type": "ENTITY_MOVE", "actor": "周老", "payload": {"to": "北境"}},
            {"event_id": "BAD2", "tick": 6, "volume": 1, "chapter": 6, "type": "ITEM_TRANSFER", "actor": "林舟", "target": "信物玉佩", "payload": {"item_id": "信物玉佩", "from_owner": "林舟", "to_owner": "路人"}},
            {"event_id": "BAD3", "tick": 2, "volume": 1, "chapter": 2, "type": "ENTITY_MOVE", "actor": "林舟", "payload": {"to": "北境"}},
            {"event_id": "BAD4", "tick": 6, "volume": 1, "chapter": 6, "type": "POWER_SET", "target": "林舟", "payload": {"power_tier": 6}},
            {"event_id": "BAD5", "tick": 6, "volume": 1, "chapter": 6, "type": "RESOURCE_DELTA", "actor": "林舟", "payload": {"resource": "银币", "delta": -999}},
        ]
        cb, vb, _ = wk.materialize(cfg, extra_events=bad_evs)
        cb.close()
        joined = "\n".join(vb)
        for tag in ("NO_DEAD_ACTOR", "NO_CONSUMED_ITEM", "TRAVEL_TIME_PHYSICS", "POWER_JUMP_CEILING", "NON_NEGATIVE_RESOURCE"):
            assert tag in joined, f"未捕获硬约束 {tag}：{vb}"

        # Off-screen world clock ticks at tick=10 (cadence=5 from last_tick=5)
        gen = wk.run_offscreen_world_tick(cfg, current_tick=10, volume=1, chapter=10, dry_run=False)
        assert len(gen) == 2 and gen[0]["type"] == "OFFSCREEN_TICK" and gen[1]["type"] == "FACT_ASSERT", gen
        c10, _, _ = wk.materialize(cfg, up_to_tick=10)
        epi10 = wk.query_epistemic_view(c10, "林舟")
        c10.close()
        assert any(f["fact_id"] == "OFF_黑帆会_P1" for f in epi10["forbidden_secrets"]), epi10


def test_v2_contract_compiler_and_retcon_dag():
    """v2 契约编译器测试：REQUIRE/ENSURE 预演、GREEN/RED 风险合入、写后泄密行号定位、KV 冻结前缀稳定、Event DAG 蝴蝶效应与安全章证明。"""
    import narrative_compiler as nc
    import world_kernel as wk
    with tempfile.TemporaryDirectory() as td:
        root, _, _ = init_project.init_project(td, title="星轨迷局", protagonist="林舟", volumes=1, acts=1, chapters_per_act=10)
        cfg = config_loader.load_config(str(root))
        wk.init_world_ledger(cfg)
        wk.append_events(cfg, [
            {"event_id": "E00010", "tick": 1, "volume": 1, "chapter": 1, "type": "ITEM_UPSERT", "actor": "林舟", "target": "密钥", "payload": {"id": "密钥", "name": "密钥", "owner": "林舟"}},
            {"event_id": "E00011", "tick": 1, "volume": 1, "chapter": 1, "type": "FACT_ASSERT", "target": "S_VAULT", "payload": {"fact_id": "S_VAULT", "summary": "金库在钟楼地底", "known_by": ["反派甲"], "leak_keywords": ["钟楼地底藏金库"]}},
            {"event_id": "E00012", "tick": 4, "volume": 1, "chapter": 4, "type": "ITEM_TRANSFER", "actor": "林舟", "target": "密钥", "payload": {"item_id": "密钥", "from_owner": "林舟", "to_owner": "同伴乙"}, "depends_on": ["E00010"]},
            {"event_id": "E00013", "tick": 6, "volume": 1, "chapter": 6, "type": "ENTITY_UPSERT", "actor": "酒馆老板", "payload": {"id": "酒馆老板", "name": "酒馆老板", "location": "码头"}},
            {"event_id": "E00014", "tick": 9, "volume": 1, "chapter": 9, "type": "ITEM_CONSUME", "actor": "同伴乙", "target": "密钥", "payload": {"item_id": "密钥", "owner": "同伴乙"}},
        ])

        # 1. Contract dry-run: bad REQUIRE (林舟 does NOT know S_VAULT at tick 2) -> RED / HALT
        bad_c = {"volume": 1, "chapter": 2, "pov": "林舟", "require": [{"kind": "knows_fact", "actor": "林舟", "fact_id": "S_VAULT"}], "ensure": []}
        res_bad = nc.dry_run_contract(cfg, bad_c)
        assert not res_bad["ok"] and res_bad["risk_level"] == "RED" and res_bad["merge_action"] == "HALT_FOR_AUTHOR", res_bad

        # Valid contract at tick 2 -> GREEN / AUTO_COMMIT
        good_c = {
            "volume": 1, "chapter": 2, "pov": "林舟",
            "require": [{"kind": "owns_item", "actor": "林舟", "item_id": "密钥"}],
            "ensure": [{"type": "STATE_SET", "actor": "林舟", "target": "林舟", "payload": {"key": "戒备", "value": True, "verify_keywords": ["握紧密钥"]}}],
        }
        res_good = nc.dry_run_contract(cfg, good_c)
        assert res_good["ok"] and res_good["risk_level"] == "GREEN" and res_good["merge_action"] == "AUTO_COMMIT", res_good

        # 2. Post-draft reconciliation catches POV epistemic leak with exact line number
        p_leak = Path(root) / "draft_leak.md"
        p_leak.write_text("# 第 2 章 试探\n\n林舟握紧密钥走入雾中。\n\n他心想钟楼地底藏金库一定有机关。\n", encoding="utf-8")
        rec_leak = nc.reconcile_prose_contract(cfg, p_leak, good_c)
        assert not rec_leak["ok"] and 5 in rec_leak["issue_lines"] and any("EPISTEMIC_LEAK" in e for e in rec_leak["errors"]), rec_leak

        p_clean = Path(root) / "draft_clean.md"
        p_clean.write_text("# 第 2 章 试探\n\n林舟握紧密钥走入雾中，只听见钟楼传来沉闷钟声。\n", encoding="utf-8")
        rec_clean = nc.reconcile_prose_contract(cfg, p_clean, good_c)
        assert rec_clean["ok"], rec_clean

        # 3. KV-Cache frozen prefix stability across different chapters in the same volume
        lc2 = nc.compile_light_cone(cfg, 1, 2, pov="林舟", present_actors=["林舟"])
        lc8 = nc.compile_light_cone(cfg, 1, 8, pov="林舟", present_actors=["林舟"])
        assert lc2["frozen_prefix_sha256"] == lc8["frozen_prefix_sha256"], "同卷冻结前缀哈希必须保持稳定以复用 KV-Cache"
        assert "S_VAULT" in lc2["markdown"]

        # 4. Event DAG Butterfly Impact Analysis + Proven-Safe Chapter Proof
        imp = nc.analyze_retcon_impact(cfg, "E00010")
        assert imp["ok"]
        aff_chs = {c["chapter"] for c in imp["affected_chapters"]}
        safe_chs = {c["chapter"] for c in imp["proven_safe_chapters"]}
        assert {1, 4, 9}.issubset(aff_chs), imp
        assert 6 in safe_chs and 6 not in aff_chs, imp


def test_v2_narrative_control_theory():
    """v2 叙事控制论测试：0-Token 分形节奏 PID、副本骨架去重、伏笔 TTL 雷达、声纹盲测、经济防通胀仿真、三车道路由、味蕾学习。"""
    import narrative_telemetry as nt
    import world_kernel as wk
    with tempfile.TemporaryDirectory() as td:
        root, _, _ = init_project.init_project(td, title="长夜行舟", protagonist="林舟", volumes=1, acts=2, chapters_per_act=10)
        cfg = config_loader.load_config(str(root))
        wk.init_world_ledger(cfg)

        # 1. Fractal Pacing PID: 4 high-tension combat chapters -> FORCE_DECOMPRESSION; 3 flat chapters -> MANDATE_ESCALATION_OR_PAYOFF
        tense_txt = "# 第 1 章 死战\n\n" + ("刀劈！剑斩！他跃起闪避，猛冲撞开铁门，拔刀刺向敌胸！血腥味扑面！" * 25)
        tense_sig = nt.measure_chapter_signals(tense_txt, is_text=True)
        pid_hot = nt.compute_pacing_pid([dict(tense_sig, chapter=i) for i in range(1, 5)], total_chapters=20)
        assert any(d["code"] == "FORCE_DECOMPRESSION" for d in pid_hot["directives"]), pid_hot

        flat_txt = "# 第 1 章 闲叙\n\n" + ("午后的街道十分安静，行人缓缓走过青石路面，茶馆里飘着淡淡茶香，一切照常进行着。" * 25)
        flat_sig = nt.measure_chapter_signals(flat_txt, is_text=True)
        pid_flat = nt.compute_pacing_pid([dict(flat_sig, chapter=i) for i in range(1, 4)], total_chapters=20)
        assert any(d["code"] == "MANDATE_ESCALATION_OR_PAYOFF" for d in pid_flat["directives"]), pid_flat

        # 2. Arc Archetype Anti-Formula Fingerprinter
        rep = nt.check_arc_repetition([
            {"id": "v1_a1", "conflict_type": "擂台", "win_mechanism": "正面碾压", "arena_type": "广场", "emotional_core": "扬眉吐气", "ending_valence": "大胜"},
            {"id": "v1_a2", "conflict_type": "擂台", "win_mechanism": "正面碾压", "arena_type": "广场", "emotional_core": "复仇", "ending_valence": "大胜"},
        ])
        assert not rep["ok"] and any(a["kind"] == "ADJACENT_FORMULA_REPEAT" for a in rep["alerts"]), rep

        # 3. Chekhov's Gun TTL & Subtle Echo Radar
        wk.append_events(cfg, [
            {"tick": 1, "volume": 1, "chapter": 1, "type": "FORESHADOW_PLANT", "target": "C_BELL", "payload": {"id": "C_BELL", "summary": "裂纹古钟", "target_min_tick": 40, "target_max_tick": 60, "ttl": 15, "weight": 2.0}},
        ])
        r25 = nt.scan_foreshadowing_radar(cfg, 25)
        r45 = nt.scan_foreshadowing_radar(cfg, 45)
        r65 = nt.scan_foreshadowing_radar(cfg, 65)
        assert r25["alerts"][0]["state"] == "NEEDS_SUBTLE_ECHO", r25
        assert r45["alerts"][0]["state"] == "WINDOW_OPEN", r45
        assert r65["alerts"][0]["state"] == "CRITICAL_OVERDUE", r65

        # 4. Voice stylometry & Blind Dialogue Attribution challenge
        vp = Path(root) / "voice_sample.md"
        vp.write_text(
            "# 第 1 章 对谈\n\n"
            "林舟低声道：“先查账册。”\n林舟冷声道：“少废话。”\n林舟答道：“三刻后动身。”\n"
            "掌柜笑道：“客官莫急，这码头上的规矩向来是银货两讫，咱们慢慢商量便是。”\n"
            "掌柜叹道：“老朽在这港口守了三十年，什么大风大浪没见过，何必动气呢。”\n"
            "掌柜说道：“若是肯加两成船费，今夜子时前老朽替您把货全装上舱。”\n",
            encoding="utf-8",
        )
        vres = nt.analyze_voices_and_build_blind_test([vp], ["林舟", "掌柜"])
        assert vres["ok"] and len(vres["blind_challenge"]["items"]) == 6 and vres["blind_challenge"]["pass_threshold_accuracy"] == 0.80, vres

        # 5. Power & Economy Anti-Inflation Monte Carlo Simulator
        sim_bad = nt.simulate_economy_power({"chapters": 200, "trials": 30, "inflow_per_ch_mean": 5000, "sink_rate": 0.01, "tier_gain_prob_per_ch": 0.3, "tier_gain_step": 1.0, "max_power_tier": 10})
        assert not sim_bad["ok"] and any(a["code"] == "HYPERINFLATION" for a in sim_bad["alerts"]) and any(a["code"] == "POWER_CEILING_BREACH" for a in sim_bad["alerts"]), sim_bad

        # 6. Three-Lane Router (Lane S/A/B)
        cfg.budget["climax_ranges"] = {"1": [[18, 20]]}
        assert nt.route_chapter_lane(cfg, 1, 19)["lane"] == "S"
        assert nt.route_chapter_lane(cfg, 1, 2)["lane"] == "A"
        assert nt.route_chapter_lane(cfg, 1, 7)["lane"] == "B"

        # 7. Git-Diff Author Taste Miner
        taste = nt.mine_author_taste(
            cfg,
            "# 第 1 章\n\n他的眼神中闪过一丝不易察觉的震惊，空气仿佛凝固了。\n林舟说道：“我们现在必须立刻出发去港口。”\n",
            "# 第 1 章\n\n林舟指节微顿。\n林舟道：“走，去港口。”\n",
            source_label="ch001.md",
            save=True,
        )
        assert taste["rewrite_pairs"] and (Path(root) / taste["saved_to"]).exists(), taste


def test_v2_living_artifacts_and_release_integration():
    """v2 防剧透百科、多模态伴生资产与完本发布联锁测试（含世界内核违规阻断 + 正式版同步编译 Wiki + EPUB 3）。"""
    import living_artifacts as la
    import world_kernel as wk
    with tempfile.TemporaryDirectory() as td:
        root, _, _ = init_project.init_project(td, title="潮汐法典", protagonist="林舟", volumes=1, acts=1, chapters_per_act=1)
        root = Path(root)
        cfg = config_loader.load_config(str(root))
        ol = root / "outlines" / "第一卷细纲.md"
        ol.parent.mkdir(parents=True, exist_ok=True)
        ol.write_text(
            "# 第一卷细纲\n\n### 第 1 章《潮声》\n- **时间地点**：2025-01-01，港口\n- **在场人物**：林舟\n"
            "- **剧情**：潮声。\n- **线索**：—\n- **人物状态**：正常。\n- **章末钩子**：钟声响了。\n",
            encoding="utf-8",
        )
        pdir = root / "prose" / "第一卷"
        pdir.mkdir(parents=True, exist_ok=True)
        ch1 = pdir / "第001章_潮声.md"
        ch1.write_text("# 第 1 章 潮声\n\n" + ("林舟道：“立刻收锚，风暴来了！”海风掠过甲板与铁链。\n" * 120) + "\n钟声响了。\n", encoding="utf-8")

        wk.init_world_ledger(cfg)
        wk.append_events(cfg, [
            {"tick": 1, "volume": 1, "chapter": 1, "type": "INJURY_ADD", "target": "林舟", "payload": {"injury": "左眉擦伤"}},
            {"tick": 1, "volume": 1, "chapter": 1, "type": "ITEM_UPSERT", "actor": "林舟", "target": "青铜罗盘", "payload": {"id": "青铜罗盘", "name": "青铜罗盘", "owner": "林舟"}},
            {"tick": 1, "volume": 1, "chapter": 1, "type": "FACT_ASSERT", "target": "F1", "payload": {"fact_id": "F1", "summary": "罗盘指向沉船", "reader_knows": True, "leak_keywords": ["绝密内测词"]}},
        ])

        # 1. Companion asset manifest exports active injuries + props + audio BPM + dialogue cues
        comp = la.export_companion_manifest(cfg, 1, 1, prose_path=ch1)
        assert (root / comp["output_path"]).exists()
        assert comp["visual_cast_state"][0]["active_injuries_visual"] == ["左眉擦伤"]
        assert "青铜罗盘" in comp["visual_cast_state"][0]["carried_props"]
        assert comp["dialogue_cues_count"] >= 1

        # 2. Clean publish with explicit --skip-deep-qc succeeds and emits MD + TXT + EPUB 3 + Anti-Spoiler Wiki (offline, no external CDN, leak_keywords stripped)
        r_ok = subprocess.run(
            [sys.executable, "-X", "utf8", str(ENGINE_DIR / "ctx.py"), "publish", "--project", str(root), "--volumes", "1", "--skip-deep-qc", "--json"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        pub = json.loads(r_ok.stdout.decode("utf-8"))
        assert r_ok.returncode == 0 and pub["published"] and pub.get("wiki"), pub
        wiki_html = (root / pub["wiki"]).read_text(encoding="utf-8")
        assert "tickSlider" in wiki_html and "绝密内测词" not in wiki_html
        assert "unpkg.com" not in wiki_html and "jsdelivr.net" not in wiki_html and "cdnjs.cloudflare.com" not in wiki_html

        # 3. Inject world invariant violation (consume item twice) -> publish must be BLOCKED by world kernel gate!
        wk.append_events(cfg, [
            {"tick": 1, "volume": 1, "chapter": 1, "type": "ITEM_CONSUME", "actor": "林舟", "target": "青铜罗盘", "payload": {"item_id": "青铜罗盘", "owner": "林舟"}},
            {"tick": 2, "volume": 1, "chapter": 2, "type": "ITEM_CONSUME", "actor": "林舟", "target": "青铜罗盘", "payload": {"item_id": "青铜罗盘", "owner": "林舟"}},
        ])
        r_blk = subprocess.run(
            [sys.executable, "-X", "utf8", str(ENGINE_DIR / "ctx.py"), "publish", "--project", str(root), "--volumes", "1", "--skip-deep-qc", "--json"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        blk = json.loads(r_blk.stdout.decode("utf-8"))
        assert r_blk.returncode != 0 and not blk["published"] and any("世界内核不变量" in b for b in blk["blockers"]), blk


def test_v21_six_node_loop_and_retcon_branch():
    """v2.1 六模块全边载荷与四步改纲闭环测试：Beat Spec、零和博弈硬隔离 Action Lock、Verified AST、平行 MVCC 分支 Broken Asserts + Outline Patch 与看板 v2 遥测。"""
    import narrative_compiler as nc
    import workshop_telemetry as wt
    import world_kernel as wk
    with tempfile.TemporaryDirectory() as td:
        root, _, _ = init_project.init_project(td, title="弈局编年", protagonist="林舟", volumes=1, acts=1, chapters_per_act=10)
        root = Path(root)
        cfg = config_loader.load_config(str(root))
        ol = root / "outlines" / "第一卷细纲.md"
        ol.parent.mkdir(parents=True, exist_ok=True)
        ol.write_text(
            "# 第一卷细纲\n\n"
            "### 第 2 章《暗弈》\n- **时间地点**：2025-01-02，旧码头\n- **在场人物**：林舟、反派甲\n"
            "- **剧情**：林舟与反派甲在雾中周旋。\n- **线索**：—\n- **人物状态**：戒备。\n- **章末钩子**：火光骤亮。\n",
            encoding="utf-8",
        )
        wk.init_world_ledger(cfg)
        wk.append_events(cfg, [
            {"event_id": "E00010", "tick": 1, "volume": 1, "chapter": 1, "type": "ITEM_UPSERT", "actor": "林舟", "target": "密钥", "payload": {"id": "密钥", "name": "密钥", "owner": "林舟"}},
            {"event_id": "E00011", "tick": 1, "volume": 1, "chapter": 1, "type": "ITEM_UPSERT", "actor": "林舟", "target": "暗器玄针", "payload": {"id": "暗器玄针", "name": "暗器玄针", "owner": "林舟"}},
            {"event_id": "E00012", "tick": 1, "volume": 1, "chapter": 1, "type": "ENTITY_UPSERT", "actor": "反派甲", "payload": {"id": "反派甲", "name": "反派甲", "location": "旧码头", "power_tier": 2}},
            {"event_id": "E00013", "tick": 1, "volume": 1, "chapter": 1, "type": "FACT_ASSERT", "target": "F_TRUMP", "payload": {"fact_id": "F_TRUMP", "summary": "林舟暗藏援兵在钟楼", "known_by": ["林舟"], "leak_keywords": ["钟楼暗藏援兵"]}},
            {"event_id": "E00014", "tick": 1, "volume": 1, "chapter": 1, "type": "BELIEF_SET", "actor": "反派甲", "target": "F_TRUMP", "payload": {"fact_id": "F_TRUMP", "state": "BELIEVES_FALSE", "believed_value": "反派甲以为林舟孤立无援"}},
            {"event_id": "E00015", "tick": 6, "volume": 1, "chapter": 6, "type": "ENTITY_UPSERT", "actor": "茶馆老翁", "payload": {"id": "茶馆老翁", "name": "茶馆老翁", "location": "南街"}},
            {"event_id": "E00016", "tick": 9, "volume": 1, "chapter": 9, "type": "ITEM_CONSUME", "actor": "林舟", "target": "密钥", "payload": {"item_id": "密钥", "owner": "林舟"}, "depends_on": ["E00010"]},
        ])

        # 1. 01 Beat Spec JSON compilation & save
        bs = nc.compile_beat_spec(cfg, 1, 2, pov="林舟", save=True)
        assert bs["schema"] == "novel-forge.beat_spec.v1" and len(bs["beats"]) == 4 and bs["char_budget"]["min"] == 2000
        assert (root / bs["saved_to"]).exists()

        # 2. 03 Wargame Sandbox HARD EPISTEMIC ISOLATION: antagonist dossier MUST NOT leak protagonist's secret fact or secret weapon!
        wg = nc.compile_wargame_sandbox(cfg, 1, 2, ["林舟", "反派甲"], conflict_scene="旧码头试探")
        antag_json = json.dumps(wg["isolated_dossiers"]["反派甲"], ensure_ascii=False)
        assert "林舟暗藏援兵在钟楼" not in antag_json and "暗器玄针" not in antag_json, antag_json
        assert "反派甲以为林舟孤立无援" in antag_json

        # Validate & save Action Lock -> auto-injected into ctx.py chapter pack!
        al = nc.validate_and_save_action_lock(cfg, 1, 2, {
            "pov": "林舟",
            "locked_actions": [{"actor": "反派甲", "action": "试探索要密钥", "cost": "暴露三名暗哨"}],
            "info_exposure_boundaries": ["林舟本章不得动用钟楼援兵"],
            "planned_events": [{"type": "STATE_SET", "actor": "反派甲", "target": "反派甲", "payload": {"key": "试探完成", "value": True}}],
        }, save=True)
        assert al["ok"] and (root / al["saved_to"]).exists(), al
        r_pack = subprocess.run(
            [sys.executable, "-X", "utf8", str(ENGINE_DIR / "ctx.py"), "chapter", "--project", str(root), "--volume", "1", "--chapter", "2", "--force"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        assert r_pack.returncode == 0, r_pack.stdout.decode("utf-8", "replace")
        pack_txt = (root / "work/vol1/ctx/ch002.md").read_text(encoding="utf-8")
        assert "Action Lock" in pack_txt and "Beat Spec" in pack_txt and "试探索要密钥" in pack_txt

        # 3. 05 Narrative LSP -> Reject vs Verified AST
        p_short = root / "ch2_bad.md"
        p_short.write_text("# 第 2 章 暗弈\n\n太短。\n", encoding="utf-8")
        r_rej = nc.emit_verified_ast(cfg, 1, 2, p_short)
        assert not r_rej["verified"] and r_rej["route"] == "LSP_REJECT_TO_04", r_rej

        p_ok = root / "ch2_ok.md"
        p_ok.write_text("# 第 2 章 暗弈\n\n" + ("雾气漫过码头木桩，反派甲缓步逼近试探。" * 140) + "\n\n火光骤亮。\n", encoding="utf-8")
        r_ast = nc.emit_verified_ast(cfg, 1, 2, p_ok)
        assert r_ast["verified"] and r_ast["route"] == "FORWARD_TO_06_DIFF_COMMIT" and len(r_ast["ast"]["sha256"]) == 24, r_ast

        # 4. Full 4-Step Reverse MVCC Retcon Loop (delete E00010 in parallel branch -> Ch 9 breaks with UNKNOWN_ITEM -> Outline Patch emitted -> Ch 6 proven safe -> main ledger untouched!)
        orig_count = len(wk.load_events(cfg))
        rb = nc.simulate_retcon_branch(cfg, "E00010", delete_anchor=True, export_branch_path="ledger/branches/alt_no_key.jsonl")
        assert rb["ok"] and len(wk.load_events(cfg)) == orig_count, "主干事件流严禁被平行改纲模拟污染"
        assert (root / rb["mvcc_branch"]["exported_to"]).exists()
        assert any(b["chapter"] == 9 and "UNKNOWN_ITEM" in b["violation"] for b in rb["broken_asserts"]), rb
        assert any(p["chapter"] == 9 and p["beat_spec_patch"]["mode"] == "retcon" for p in rb["outline_patches"]), rb
        assert any(s["chapter"] == 6 for s in rb["event_dag"]["proven_safe_chapters"]), rb

        # 5. Workshop dashboard live v2 telemetry & offline zero-CDN dual-mode topology asset check
        _, st = wt.load_or_scan_state(str(root))
        assert st["v2"]["world"]["enabled"] is True and st["v2"]["world"]["events"] >= 7, st["v2"]
        dash_html = (PLUGIN_ROOT / "assets" / "workshop-dashboard.html").read_text(encoding="utf-8")
        for marker in ("btn-v2-topo", "v2-mode-ret", "Broken Asserts", "Action Lock", "Verified AST", "Outline Patch"):
            assert marker in dash_html, f"看板缺失 v2.1 拓扑标记：{marker}"


def test_v22_manuscript_qc_scope():
    """v2.2 完本全书质检扩面测试：独立单文件切章、跳号/字数离群、形近漂移、口头禅热力图、POV/Tell-Don't-Show、人物蒸发、Map切片、黄金10%与提示词工厂、LSP红黄线。"""
    import manuscript_qc as mqc
    import narrative_compiler as nc
    with tempfile.TemporaryDirectory() as td:
        root, _, _ = init_project.init_project(td, title="长河纪事", protagonist="林舟", volumes=1, acts=1, chapters_per_act=10)
        root = Path(root)
        cfg_p = root / "novel.config.json"
        cfg_data = json.loads(cfg_p.read_text(encoding="utf-8"))
        cfg_data["qc"]["genre"] = "历史悬疑"
        cfg_data["qc"]["target_audience"] = "长篇考据读者"
        cfg_data["qc"]["core_selling_points"] = "密室智斗与账册推理"
        cfg_data["names"]["aliases"] = {"林师兄": "林舟"}
        cfg_data["guards"] = {"dead_guards": [{"name": "周老", "dead_after": 3}]}
        cfg_p.write_text(json.dumps(cfg_data, ensure_ascii=False, indent=2), encoding="utf-8")
        assert config_loader.validate_config(cfg_data) == []
        assert config_loader.DEFAULT_CONFIG["qc"]["map_chunk_chars"] == 20000
        assert len(config_loader.validate_config({"qc": {"map_chunk_chars": 100, "tic_repeat_threshold": 1}})) == 2

        cfg = config_loader.load_config(str(root))

        # 1. Build a standalone 10-chapter raw .txt manuscript (skip ch5 to trigger sequence jump; ch9 anomalously short)
        raw_parts = []
        base_para = "河风掠过渡口石阶，许平生与林舟核对过渡船清册，又同陈墨商议夜航水纹。"
        for ch_i in (1, 2, 3, 4, 6, 7, 8, 9, 10, 11):
            lines = [f"第{ch_i}章 渡口风波{ch_i}", ""]
            if ch_i == 9:
                lines.append("这章被截断了，只有极短几十字，林舟站在渡口听着风声。")
            else:
                body = (base_para * 75)
                if ch_i <= 6:
                    body += "\n\n赵师兄和周老在栈桥旁清点盐引。"
                if ch_i == 2:
                    # Inject 3-char sub typo (许平声), 3-char swap typo (许生平), 2-char context typo (林周道)
                    body += "\n\n许平声推开木门，许生平随即落座，林周道：“账册在柜底。”"
                    # Inject intra-chapter tic hotspot (不由得 x6)
                    body += "\n\n" + ("他不由得停步望向江面。" * 6)
                    # Inject POV head-hop (outside quotes) + quoted safe mention (must NOT false-trigger) + Tell-Don't-Show + spam punct
                    body += "\n\n陈墨心想这事绝不简单，他感到很害怕，心中非常愤怒！！！"
                    body += "\n\n林舟道：“陈墨心想什么与我无关。”"
                lines.append(body)
            raw_parts.append("\n".join(lines))
        mega_txt = root / "full_book.txt"
        mega_txt.write_text("\n\n".join(raw_parts) + "\n", encoding="utf-8")

        sw = mqc.sweep_manuscript(cfg, source=str(mega_txt), write_reports=True)
        assert sw["source_mode"] == "single_file"
        assert (root / sw["report_md"]).exists() and (root / sw["report_json"]).exists()
        # Sequence jump ch4 -> ch6
        assert any(j["after"] == 4 and j["before"] == 6 for j in sw["sequence"]["sequence_jumps"]), sw["sequence"]
        # Statistical length outlier on ch9
        assert any(o["chapter"] == 9 and o["kind"] == "ANOMALOUS_SHORT" for o in sw["length"]["statistical_outliers"]), sw["length"]
        # Fuzzy entity drift catches 许平声, 许生平, and 林周
        drifts = {(d["canonical"], d["suspect"]) for d in sw["entity_drift"]}
        assert ("许平生", "许平声") in drifts and ("许平生", "许生平") in drifts, drifts
        assert ("林舟", "林周") in drifts, drifts
        # Intra-chapter tic heatmap catches 不由得 >= 5 in ch2
        assert sw["tic_heatmap"]["hot_chapter_count"] >= 1
        assert any(h["term"] == "不由得" for hc in sw["tic_heatmap"]["hot_chapters"] for h in hc["hotspots"]), sw["tic_heatmap"]
        # POV head-hopping catches narrative 陈墨心想 (exactly 1 hit, NOT the quoted line!) & Tell-Don't-Show catches 感到很害怕/非常愤怒
        assert sw["micro_signals"]["pov_drift_count"] == 1 and sw["micro_signals"]["pov_drift_alerts"][0]["actor"] == "陈墨", sw["micro_signals"]
        assert sw["micro_signals"]["tell_dont_show_count"] >= 1, sw["micro_signals"]
        assert sw["micro_signals"]["typography_warning_count"] >= 1, sw["micro_signals"]
        # Character evaporation flags 赵师兄 (appeared ch1-6, vanished in last 40%) and does NOT flag dead 周老
        evap_names = {e["name"] for e in sw["character_evaporation"]}
        assert "赵师兄" in evap_names and "周老" not in evap_names, sw["character_evaporation"]
        # Golden 10% selector populated
        assert len(sw["golden_10"]["golden_first_3"]) == 3 and sw["golden_10"]["golden_count"] >= 3

        # 2. CLI qc-chunk (with Canonical Entity Glossary), qc-prompts (embeds glossary + 4-part volume exam), and qc-grep (0-token pre-verifier)
        r_chk = subprocess.run(
            [sys.executable, "-X", "utf8", str(ENGINE_DIR / "ctx.py"), "qc-chunk", "--project", str(root), "--source", str(mega_txt), "--chunk-chars", "6000", "--json"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        assert r_chk.returncode == 0, r_chk.stdout.decode("utf-8", "replace")
        chk_res = json.loads(r_chk.stdout.decode("utf-8"))
        assert chk_res["total_chapters"] == 10 and chk_res["batch_count"] >= 3 and (root / chk_res["manifest_path"]).exists()
        assert (root / chk_res["glossary_md"]).exists() and len(chk_res["glossary_sha256"]) == 16
        gl_txt = (root / chk_res["glossary_md"]).read_text(encoding="utf-8")
        assert "林舟" in gl_txt and "林师兄" in gl_txt and "许平生" in gl_txt, gl_txt

        r_prm = subprocess.run(
            [sys.executable, "-X", "utf8", str(ENGINE_DIR / "ctx.py"), "qc-prompts", "--project", str(root), "--source", str(mega_txt), "--json"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        assert r_prm.returncode == 0, r_prm.stdout.decode("utf-8", "replace")
        prm_res = json.loads(r_prm.stdout.decode("utf-8"))
        assert len(prm_res["files"]) == 7
        r2_txt = (root / prm_res["output_dir"] / "02_round2_character_experience.md").read_text(encoding="utf-8")
        assert "长河纪事" in r2_txt and "历史悬疑" in r2_txt and "密室智斗与账册推理" in r2_txt
        m1_txt = (root / prm_res["output_dir"] / "04_mapreduce_stage1_map.md").read_text(encoding="utf-8")
        assert "林师兄" in m1_txt and "检索词" in m1_txt
        v3_txt = (root / prm_res["output_dir"] / "06_mapreduce_stage3_volume_exam.md").read_text(encoding="utf-8")
        assert "中段" in v3_txt

        # 0-Token qc-grep catches exact hits for 赵师兄 (5 chapters, last=ch6) and 0 for absent term
        r_grep = subprocess.run(
            [sys.executable, "-X", "utf8", str(ENGINE_DIR / "ctx.py"), "qc-grep", "--project", str(root), "--source", str(mega_txt), "--keywords", "赵师兄,不存在的词", "--json"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        assert r_grep.returncode == 0, r_grep.stdout.decode("utf-8", "replace")
        grep_res = json.loads(r_grep.stdout.decode("utf-8"))
        by_kw = {x["keyword"]: x for x in grep_res["results"]}
        assert by_kw["赵师兄"]["chapter_count"] == 5 and by_kw["赵师兄"]["last_chapter"]["chapter"] == 6, by_kw
        assert by_kw["不存在的词"]["total_hits"] == 0, by_kw

        # Mid-volume trough sampler strictly excludes opening 3 and closing 3 chapters
        loaded_chs = mqc.load_manuscript_chapters(cfg, source=str(mega_txt))["chapters"]
        troughs = mqc.pick_volume_mid_troughs(loaded_chs, count=2)
        assert len(troughs) == 2
        for t_item in troughs:
            assert 4 <= t_item["chapter_obj"]["global_idx"] <= 7, t_item

        # Native v2 world-ledger 0-token direct audit export (bypasses LLM Map)
        import world_kernel as wk
        wk.init_world_ledger(cfg)
        wk.append_events(cfg, [
            {"tick": 1, "volume": 1, "chapter": 1, "type": "FORESHADOW_PLANT", "target": "C_SEAL", "payload": {"id": "C_SEAL", "summary": "断印", "target_min_tick": 5, "target_max_tick": 10}},
        ])
        wl_out = mqc.export_world_ledger_as_audit_md(cfg)
        assert wl_out["ok"] and (root / wl_out["path"]).exists()
        assert "C_SEAL" in (root / wl_out["path"]).read_text(encoding="utf-8")

        # 3. Narrative LSP yellow-line advisory diagnostics pass Verified AST while reporting POV/Tell/Tic warnings
        p_yel = root / "ch2_yellow.md"
        p_yel.write_text(
            "# 第 2 章 试探\n\n"
            + ("林舟站在廊下静听雨声，陈墨缓步走过回廊，两人隔案对坐查看册页。" * 85)
            + "\n\n陈墨心想他一定早有防备，林舟感到很害怕。\n\n"
            + ("他不由得抬头望了一眼窗外。" * 6) + "\n",
            encoding="utf-8",
        )
        lsp_res = nc.emit_verified_ast(cfg, 1, 2, p_yel)
        assert lsp_res["verified"] is True and lsp_res["route"] == "FORWARD_TO_06_DIFF_COMMIT", lsp_res
        warn_codes = {d["code"] for d in lsp_res["diagnostics"] if d["severity"] == "warning"}
        assert {"POV_HEAD_HOP", "TELL_DONT_SHOW", "TIC_HOTSPOT"}.issubset(warn_codes), lsp_res["diagnostics"]


def test_workflow_ast_hygiene_and_mcp_handshake():
    """全工程防回归门控：工作流无未引用大写常量（防 REVIEWER_SYS 漏传）、WORKFLOW_LABELS 全覆盖、MCP Stdio 实时握手与版本一致。"""
    import workshop_telemetry as wt
    # 1. Every workflow must reference all defined UPPERCASE prompt/schema constants & register its WorkshopTracker label
    for wf in sorted(WORKFLOWS_DIR.glob("*.py")):
        src = wf.read_text(encoding="utf-8")
        tree = ast.parse("async def _wf():\n" + "\n".join("    " + ln for ln in src.splitlines()), filename=str(wf))
        assigned, loaded = set(), set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Name):
                if isinstance(n.ctx, ast.Store):
                    assigned.add(n.id)
                elif isinstance(n.ctx, ast.Load):
                    loaded.add(n.id)
        unused_upper = sorted(x for x in (assigned - loaded) if x.isupper() and len(x) > 2)
        assert not unused_upper, f"{wf.name} 存在未引用的大写常量（疑似系统提示/Schema 漏传）：{unused_upper}"
        for m in re.finditer(r'WorkshopTracker\([^,]+,\s*["\']([a-z0-9_]+)["\']\)', src):
            wf_key = m.group(1)
            assert wf_key in wt.WORKFLOW_LABELS, f"{wf.name} 使用的 WorkshopTracker 标识 '{wf_key}' 未注册到 workshop_telemetry.WORKFLOW_LABELS"

    # 2. Live MCP stdio JSON-RPC handshake + version consistency with plugin.json
    plug_ver = json.loads((PLUGIN_ROOT / ".zcode-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"]
    # 演示态握手必须确定性：用 env 把子进程的跨进程活跃项目指针指到空路径，
    # 防止本机残留/真实写作会话遗留的 novel-forge-active-project.json 劫持演示分支
    demo_pointer_env = dict(os.environ, NOVEL_FORGE_ACTIVE_POINTER=str(Path(tempfile.gettempdir()) / "novel-forge-test-empty-pointer.json"))
    p = subprocess.Popen(
        [sys.executable, "-X", "utf8", str(PLUGIN_ROOT / "mcp" / "workshop_mcp.py")],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=demo_pointer_env,
    )
    reqs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": "ui://novel-forge/workshop.html"}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "open_workshop_dashboard", "arguments": {}}},
    ]
    out_raw, err_raw = p.communicate(("\n".join(json.dumps(r) for r in reqs) + "\n").encode("utf-8"), timeout=15)
    assert p.returncode == 0 and not err_raw.strip(), f"MCP 异常退出/stderr：{err_raw.decode('utf-8', 'replace')}"
    resps = {r["id"]: r["result"] for r in (json.loads(x) for x in out_raw.decode("utf-8").splitlines() if x.strip())}
    assert resps[1]["serverInfo"]["version"] == plug_ver, (resps[1]["serverInfo"], plug_ver)
    assert "open_workshop_dashboard" in [t["name"] for t in resps[2]["tools"]]
    assert "btn-v2-topo" in resps[3]["contents"][0]["text"]
    for rid in ("btn-v2-radar", "v2-radar-dock", "radar-tension", "radar-foreshadow", "radar-epistemic", "radar-dag"):
        assert rid in resps[3]["contents"][0]["text"], f"MCP 看板 HTML 缺失 v2 雷达节点：{rid}"
    assert "structuredContent" in resps[4] and "v2" in resps[4]["structuredContent"]
    v2_sc = resps[4]["structuredContent"]["v2"]
    for rk in ("pacing", "foreshadow_radar", "epistemic_matrix", "event_dag"):
        assert rk in v2_sc, f"MCP structuredContent.v2 缺失四雷达键：{rk}"
    assert v2_sc["foreshadow_radar"]["items"], "演示态伏笔衰减雷达为空"
    assert v2_sc["epistemic_matrix"]["facts"], "演示态认知迷雾矩阵为空"
    assert v2_sc["event_dag"]["nodes"] and v2_sc["event_dag"]["edges"], "演示态 Event DAG 为空"


def test_e2e_discovered_regressions():
    """锁定端到端实测发现的 5 项真实工程缺陷回归防线。"""
    import manuscript_qc as mqc
    import workshop_telemetry as wt

    def _run(cmd):
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=dict(os.environ, PYTHONIOENCODING="utf-8"))
        return r.returncode, r.stdout.decode("utf-8", "replace")

    # 1. book_pipeline.py 调用 check_arch.py 必须携带 --volume
    bp_src = (WORKFLOWS_DIR / "book_pipeline.py").read_text(encoding="utf-8")
    assert 'check_arch.py", ["--project", str(project_root), "--volume", str(v)' in bp_src, (
        "book_pipeline.py 调用 check_arch.py 漏传 --volume 参数"
    )

    with tempfile.TemporaryDirectory() as td:
        tp = Path(td)
        # 2. 独立 .txt 切分器必须忽略开篇书名/版本横幅，且正文净字数不含纯文本章标题行
        banner_txt = tp / "exported_novel.txt"
        body1 = "清晨浓雾漫过码头青石阶。" * 100
        body2 = "夜色渐深灯塔微光掠过水面。" * 100
        banner_txt.write_text(
            "《测试导出书》\n版本：v1.0.0  总章数：2  总字数：2,400\n========================================\n\n"
            "=== 第一卷 ===\n\n第 1 章 初遇\n\n" + body1 + "\n\n第 2 章 追踪\n\n" + body2 + "\n",
            encoding="utf-8",
        )
        chs = mqc._split_single_manuscript(banner_txt)
        assert len(chs) == 2, f"横幅被误拆为伪章：{len(chs)}"
        assert chs[0]["chapter"] == 1 and chs[0]["chars"] == len(body1), (chs[0]["chapter"], chs[0]["chars"], len(body1))
        assert chs[1]["chapter"] == 2 and chs[1]["chars"] == len(body2), (chs[1]["chapter"], chs[1]["chars"], len(body2))

        # 3. workshop_telemetry.atomic_replace_text 正常写入并清理临时文件
        st_path = tp / "workshop-state.json"
        assert wt.atomic_replace_text(st_path, '{"ok": true}') is True
        assert json.loads(st_path.read_text(encoding="utf-8"))["ok"] is True
        assert not list(tp.glob("*.tmp")), "atomic_replace_text 残留 .tmp 文件"

        # 4. check_fidelity.py 发现钩子/结构偏差时必须返回非零退出码；gen_fixes.py 必须支持子命令后置 --project；apply_fixes.py 支持 UTF-8-SIG + --dry-run
        proj = tp / "proj"
        rc_i, out_i = _run([sys.executable, str(ENGINE_DIR / "init_project.py"), "--project", str(proj), "--title", "回归测", "--protagonist", "甲", "--volumes", "1", "--acts", "1", "--chapters-per-act", "1", "--force"])
        assert rc_i == 0, out_i
        arch = proj / "work" / "vol1" / "arch" / "卷一架构.md"
        arch.parent.mkdir(parents=True, exist_ok=True)
        arch.write_text(
            "# 第一卷架构\n\n## 二 章位表\n\n"
            "| 章 | 章名 | 日期 | 地点 | 在场人物 | 事件 | 线索 | 章末钩子 | 标记 |\n"
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
            "| 1 | 开端（终章） | 2025-01-01 | 港口 | 甲 | 事件摘要 | S1埋 | 正确钩子句落地。 | 终章 |\n",
            encoding="utf-8",
        )
        act1 = proj / "work" / "vol1" / "parts" / "act1.md"
        act1.parent.mkdir(parents=True, exist_ok=True)
        act1.write_text(
            "# 第1幕「起」逐章细纲（第 1—1 章）\n\n### 第 1 章《开端》（终章）\n\n"
            "- **时间地点**：2025-01-01｜港口\n- **在场人物**：甲\n- **剧情**：测试剧情。\n"
            "- **线索**：（线：甲）S1埋\n- **人物状态**：正常\n- **章末钩子**：偏离的错误钩子。\n\n## 撰写备注\n\n无分歧\n",
            encoding="utf-8",
        )
        rc_f1, out_f1 = _run([sys.executable, str(ENGINE_DIR / "check_fidelity.py"), "--project", str(proj), "--volume", "1"])
        assert rc_f1 == 2, f"check_fidelity 钩子偏差应返回 exit=2，实际 {rc_f1}: {out_f1}"

        order = proj / "work" / "vol1" / "_fix.py"
        rc_g, out_g = _run([sys.executable, str(ENGINE_DIR / "gen_fixes.py"), "hook", "--project", str(proj), "--volume", "1", "--out", str(order)])
        assert rc_g == 0 and order.exists(), f"gen_fixes 后置 --project 失败：{out_g}"
        # 故意写入 UTF-8 BOM 测试 apply_fixes UTF-8-SIG 容错 + --dry-run
        order.write_text("\ufeff" + order.read_text(encoding="utf-8"), encoding="utf-8")
        rc_d, out_d = _run([sys.executable, str(ENGINE_DIR / "apply_fixes.py"), str(order), "--project", str(proj), "--dry-run"])
        assert rc_d == 0 and "空跑" in out_d, out_d
        rc_a, out_a = _run([sys.executable, str(ENGINE_DIR / "apply_fixes.py"), str(order), "--project", str(proj), "--apply"])
        assert rc_a == 0, out_a
        rc_f2, out_f2 = _run([sys.executable, str(ENGINE_DIR / "check_fidelity.py"), "--project", str(proj), "--volume", "1"])
        assert rc_f2 == 0, f"修单后 check_fidelity 应返回 exit=0，实际 {rc_f2}: {out_f2}"

        # 5. check_series.parse_clues 不再发生后置动词跨顿号串扰（S1收、S2埋 与 埋设 S1、S2 均正确）
        import check_series as cs
        parsed_post = cs.parse_clues({"f": {"线索": "（线：甲）S1收、S2埋、C1加强"}})
        assert parsed_post["S1"] == {"收"} and parsed_post["S2"] == {"埋"} and parsed_post["C1"] == {"加强"}, dict(parsed_post)
        parsed_pre = cs.parse_clues({"f": {"线索": "（线：甲）埋设 S1、S2"}})
        assert parsed_pre["S1"] == {"埋"} and parsed_pre["S2"] == {"埋"}, dict(parsed_pre)

        # 6. ctx_lib.Arch 兼容 `## 〇 卷首总控` 与 `### 本卷禁写`
        import ctx_lib
        arch.write_text(
            "# 第一卷架构\n\n## 〇 卷首总控\n\n### 本卷禁写\n\n- 禁剧透\n\n## 二 章位表\n\n"
            "| 章 | 章名 | 日期 | 地点 | 在场人物 | 事件 | 线索 | 章末钩子 | 标记 |\n"
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
            "| 1 | 开端（终章） | 2025-01-01 | 港口 | 甲 | 事件摘要 | S1埋 | 正确钩子句落地。 | 终章 |\n",
            encoding="utf-8",
        )
        cfg_p = config_loader.load_config(str(proj))
        ar = ctx_lib.Arch(1, cfg_p)
        assert ar.parts.get("本卷禁写") and "禁剧透" in ar.parts["本卷禁写"], ar.parts

        # 7. manuscript_audit.py 短卷高潮去重防重复喂入
        ma_src = (WORKFLOWS_DIR / "manuscript_audit.py").read_text(encoding="utf-8")
        assert "not in open_keys" in ma_src, "manuscript_audit.py 缺失短卷开篇/高潮去重逻辑"


def test_webnovel_qidian_tomato_gates():
    """起点/番茄手机端完读率 6 项 0-Token 机械门正反例回归测试。"""
    import check_prose
    with tempfile.TemporaryDirectory() as td:
        root, _, _ = init_project.init_project(td, title="法医夜班", protagonist="许平生", volumes=1, acts=1, chapters_per_act=2)
        root = Path(root)
        cfg = config_loader.load_config(str(root))
        fp = root / "prose" / "第一卷" / "第001章_测试.md"
        fp.parent.mkdir(parents=True, exist_ok=True)

        good_para = "许平生推开铁门，沉声道：“今晚九区的遗体按规矩明早白班交接，谁也不许越界。”"
        good_base = "\n\n".join([good_para] * 60)  # ~2400 chars, ~50% dialog, each para ~40 chars

        # 0. Clean good chapter passes all gates (including same-speaker continuation & action-scenery opening)
        clean_txt = (
            "# 第 1 章 测试\n\n"
            "暮色刚沉，许平生推开铁门，把解剖刀放回托盘。\n\n"
            "他沉声道：“按考勤条例第四款，一点半之后不收非命案。”顿了顿又道：“把推尸车退回电梯里。”\n\n"
            + good_base + "\n\n电梯门缓缓合拢，里头却传来一声轻响。\n"
        )
        fp.write_text(clean_txt, encoding="utf-8")
        r_clean = check_prose.check_file(fp, [], "", cfg, 2000, 8000)
        assert r_clean["ok"], r_clean["errors"]

        # 1. Wall of text (>220 chars single paragraph)
        wall_txt = "# 第 1 章 测试\n\n" + ("走廊灯光惨白而刺眼，墙角积水泛着冷光。" * 16) + "\n\n" + good_base + "\n\n灯灭了。\n"
        fp.write_text(wall_txt, encoding="utf-8")
        r1 = check_prose.check_file(fp, [], "", cfg, 2000, 8000)
        assert not r1["ok"] and any("单段超长文字墙" in e for e in r1["errors"]), r1["errors"]

        # 2. Merged multi-speaker dialogue in one paragraph
        merge_txt = (
            "# 第 1 章 测试\n\n"
            "马国富笑道：“小许啊还没歇着呢！”许平生冷声道：“按条例一点半之后归白班接手。”\n\n"
            + good_base + "\n\n灯灭了。\n"
        )
        fp.write_text(merge_txt, encoding="utf-8")
        r2 = check_prose.check_file(fp, [], "", cfg, 2000, 8000)
        assert not r2["ok"] and any("对话粘连" in e for e in r2["errors"]), r2["errors"]

        # 3. Consecutive no-dialogue info-dump run (>650 chars)
        infodump = "\n\n".join(["九区治安署的排班制度沿袭旧历，夜班法医只负责接收涉案遗体并登记铅封编号，其余例行检疫一概留待次日清晨交接。"] * 15)
        run_txt = "# 第 1 章 测试\n\n" + infodump + "\n\n" + good_base + "\n\n灯灭了。\n"
        fp.write_text(run_txt, encoding="utf-8")
        r3 = check_prose.check_file(fp, [], "", cfg, 2000, 8000)
        assert not r3["ok"] and any("连续叙述无对白超限" in e for e in r3["errors"]), r3["errors"]

        # 4. AI cliche density (>2 hits)
        cliche_txt = (
            "# 第 1 章 测试\n\n"
            "许平生抬眼，空气仿佛凝固。\n\n"
            "马国富嘴角勾起一抹冷笑。\n\n"
            "旁人眼中闪过一丝骇然。\n\n"
            + good_base + "\n\n灯灭了。\n"
        )
        fp.write_text(cliche_txt, encoding="utf-8")
        r4 = check_prose.check_file(fp, [], "", cfg, 2000, 8000)
        assert not r4["ok"] and any("AI 套话过密" in e for e in r4["errors"]), r4["errors"]

        # 5. Flat ending & overly long ending paragraph (>150 chars)
        flat_txt = "# 第 1 章 测试\n\n" + good_base + "\n\n众人各自散去，一夜无话。\n"
        fp.write_text(flat_txt, encoding="utf-8")
        r5a = check_prose.check_file(fp, [], "", cfg, 2000, 8000)
        assert not r5a["ok"] and any("泄气收尾词" in e for e in r5a["errors"]), r5a["errors"]

        long_end_txt = "# 第 1 章 测试\n\n" + good_base + "\n\n" + ("雨点敲打着铁皮屋檐，远处的街灯在雾气里昏黄闪烁，夜班的钟声渐渐远去。" * 6) + "\n"
        fp.write_text(long_end_txt, encoding="utf-8")
        r5b = check_prose.check_file(fp, [], "", cfg, 2000, 8000)
        assert not r5b["ok"] and any("章末收尾段过长" in e for e in r5b["errors"]), r5b["errors"]

        # 6. Slow scenery opening (scenery start + first 2 paras have no dialog & no character action)
        slow_txt = (
            "# 第 1 章 测试\n\n"
            "夕阳西下，晚霞染红了半边天际，微风拂过寂静的街道。\n\n"
            "远处的铁桥笼罩在一片薄雾之中，河面波光粼粼。\n\n"
            + good_base + "\n\n灯灭了。\n"
        )
        fp.write_text(slow_txt, encoding="utf-8")
        r6 = check_prose.check_file(fp, [], "", cfg, 2000, 8000)
        assert not r6["ok"] and any("章首慢热开篇" in e for e in r6["errors"]), r6["errors"]


def test_gate_nonzero_exit_contracts():
    """回归测试：5 支核心漂移门禁脚本在检出阻塞缺陷时必须返回非零退出码（exit 2）。"""
    def _run(cmd):
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        return r.returncode, r.stdout.decode("utf-8", "replace")

    with tempfile.TemporaryDirectory() as td:
        root, _, _ = init_project.init_project(td, title="门禁契约", protagonist="林舟", volumes=2, acts=1, chapters_per_act=2)
        root = Path(root)

        # 1. check_series: --snapshot 后篡改权威总纲，--verify 必须返回 exit 2
        rc_s0, out_s0 = _run([sys.executable, "-X", "utf8", str(ENGINE_DIR / "check_series.py"), "--project", str(root), "--snapshot"])
        assert rc_s0 == 0, out_s0
        master = root / "docs" / "总纲.md"
        master.write_text(master.read_text(encoding="utf-8") + "\n篡改行\n", encoding="utf-8")
        rc_sv, out_sv = _run([sys.executable, "-X", "utf8", str(ENGINE_DIR / "check_series.py"), "--project", str(root), "--verify"])
        assert rc_sv == 2, f"check_series --verify 检出篡改应返回 exit 2，实际 {rc_sv}: {out_sv}"

        # 2. check_prose_continuity: 缺章 / 重复章 / 守卫违规必须返回 exit 2
        ol1 = root / "outlines" / "第一卷细纲.md"
        ol1.write_text(
            "# 第一卷细纲\n\n"
            "### 第 1 章《启程》\n- **时间地点**：2025-05-01｜港口\n- **在场人物**：林舟\n"
            "- **剧情**：测试。\n- **线索**：（线：甲）S1埋\n- **人物状态**：正常\n- **章末钩子**：风起了。\n\n"
            "### 第 2 章《归航》\n- **时间地点**：2025-05-02｜港口\n- **在场人物**：林舟\n"
            "- **剧情**：测试。\n- **线索**：（线：甲）S1收\n- **人物状态**：正常\n- **章末钩子**：潮退了。\n",
            encoding="utf-8",
        )
        pdir1 = root / "prose" / "第一卷"
        (pdir1 / "第001章_启程.md").write_text("# 第 1 章 启程\n\n林舟道：“出发。”\n\n风起了。\n", encoding="utf-8")
        # 缺 ch2 -> MISSING 应触发 exit 2
        rc_cp, out_cp = _run([
            sys.executable, "-X", "utf8", str(ENGINE_DIR / "check_prose_continuity.py"),
            "--project", str(root), "--volume", "1", "--from", "1", "--to", "2", "--json",
        ])
        assert rc_cp == 2, f"check_prose_continuity 缺章应返回 exit 2，实际 {rc_cp}: {out_cp}"

        # 3. finalize_volume: assemble 成功但 check_fidelity 失败时必须返回非零
        arch1 = root / "work" / "vol1" / "arch" / "卷一架构.md"
        arch1.parent.mkdir(parents=True, exist_ok=True)
        arch1.write_text(
            "# 第一卷架构\n\n## 二 章位表\n\n"
            "| 章 | 章名 | 日期 | 地点 | 在场人物 | 事件 | 线索 | 章末钩子 | 标记 |\n"
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
            "| 1 | 启程 | 2025-05-01 | 港口 | 林舟 | 出海 | S1埋 | 严格规定的原钩子。 | — |\n",
            encoding="utf-8",
        )
        act1 = root / "work" / "vol1" / "parts" / "act1.md"
        act1.parent.mkdir(parents=True, exist_ok=True)
        act1.write_text(
            "# 第1幕「起」逐章细纲（第 1—1 章）\n\n### 第 1 章《启程》\n\n"
            "- **时间地点**：2025-05-01｜港口\n- **在场人物**：林舟\n- **剧情**：出海。\n"
            "- **线索**：（线：甲）S1埋\n- **人物状态**：正常\n- **章末钩子**：完全偏离的假钩子。\n\n## 撰写备注\n\n无\n",
            encoding="utf-8",
        )
        rc_fv, out_fv = _run([sys.executable, "-X", "utf8", str(ENGINE_DIR / "finalize_volume.py"), "--project", str(root), "--volume", "1", "--json"])
        fv_data = json.loads(out_fv)
        assert rc_fv != 0 and fv_data["ok"] is False, f"finalize_volume fidelity 失败应返回非零，实际 {rc_fv}: {out_fv}"

        # 4. check_book_scale: 跨卷日期倒流必须返回 exit 2
        ol2 = root / "outlines" / "第二卷细纲.md"
        ol2.write_text(
            "# 第二卷细纲\n\n"
            "### 第 1 章《倒流》\n- **时间地点**：2024-01-01｜北境\n- **在场人物**：林舟\n"
            "- **剧情**：测试。\n- **线索**：（线：甲）S2埋\n- **人物状态**：正常\n- **章末钩子**：雪落了。\n",
            encoding="utf-8",
        )
        rc_bs, out_bs = _run([sys.executable, "-X", "utf8", str(ENGINE_DIR / "check_book_scale.py"), "--project", str(root), "--volumes", "1-2"])
        assert rc_bs == 2, f"check_book_scale 跨卷日期倒流应返回 exit 2，实际 {rc_bs}: {out_bs}"

        # 5. check_arch_series: 缺失关键分节/架构漂移必须返回 exit 2
        arch2 = root / "work" / "vol2" / "arch" / "卷二架构.md"
        arch2.parent.mkdir(parents=True, exist_ok=True)
        arch2.write_text("# 第二卷架构\n\n## 二 章位表\n\n| 章 | 章名 | 日期 | 地点 | 在场人物 | 事件 | 线索 | 章末钩子 | 标记 |\n| --- | --- | --- | --- | --- | --- | --- | --- | --- |\n| 1 | 倒流 | 2024-01-01 | 北境 | 林舟 | 测试 | — | 雪落了。 | — |\n", encoding="utf-8")
        rc_as, out_as = _run([sys.executable, "-X", "utf8", str(ENGINE_DIR / "check_arch_series.py"), "--project", str(root), "--volumes", "1-2"])
        assert rc_as == 2, f"check_arch_series 存在漂移项应返回 exit 2，实际 {rc_as}: {out_as}"


def test_chapter_status_sha256_invalidation_and_lane_routing():
    """回归测试：改稿后 is_chapter_completed 哈希失效、apply_fixes 自动失效章状态、伏笔逾期路由到 Lane S。"""
    import prose_guards
    import narrative_telemetry as nt

    with tempfile.TemporaryDirectory() as td:
        root, _, _ = init_project.init_project(td, title="状态失效", protagonist="林舟", volumes=1, acts=1, chapters_per_act=2)
        root = Path(root)
        cfg = config_loader.load_config(str(root))
        ch1 = root / "prose" / "第一卷" / "第001章_启程.md"
        ch1.parent.mkdir(parents=True, exist_ok=True)
        ch1.write_text("# 第 1 章 启程\n\n林舟推开木门，说道：“走吧。”\n", encoding="utf-8")

        prose_guards.save_chapter_status(cfg, 1, 1, "reviewed", True, 2400, ch1)
        assert prose_guards.is_chapter_completed(cfg, 1, 1, ch1, require_review=True)

        # 外部改稿（哪怕内容字节长度相近）必须导致 is_chapter_completed 立即返回 False
        ch1.write_text("# 第 1 章 启程\n\n林舟推开铁门，说道：“走吧。”\n", encoding="utf-8")
        assert not prose_guards.is_chapter_completed(cfg, 1, 1, ch1, require_review=True)

        # 重新标为 reviewed 后，经 apply_fixes --apply 修改正文必须自动失效章状态
        prose_guards.save_chapter_status(cfg, 1, 1, "reviewed", True, 2400, ch1)
        assert prose_guards.is_chapter_completed(cfg, 1, 1, ch1, require_review=True)
        fix_py = root / "work" / "edit_ch1.py"
        fix_py.parent.mkdir(parents=True, exist_ok=True)
        fix_py.write_text('GL = [("prose/第一卷/第001章_启程.md", "铁门", "石门")]\n', encoding="utf-8")
        r_af = subprocess.run(
            [sys.executable, "-X", "utf8", str(ENGINE_DIR / "apply_fixes.py"), str(fix_py), "--project", str(root), "--apply", "--json"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        assert r_af.returncode == 0, r_af.stdout.decode("utf-8", "replace")
        af_payload = json.loads(r_af.stdout.decode("utf-8"))
        assert af_payload.get("applied") is True and af_payload.get("invalidated_chapters"), af_payload
        assert not prose_guards.is_chapter_completed(cfg, 1, 1, ch1, require_review=True)

        # 伏笔雷达输出 state="CRITICAL_OVERDUE"（weight>=1.5）必须路由至 Lane S
        lane = nt.route_chapter_lane(
            cfg, 1, 1,
            pacing_directives=[],
            clue_alerts=[{"id": "C1", "state": "CRITICAL_OVERDUE", "weight": 2.0}],
        )
        assert lane["lane"] == "S", lane


def test_platform_sync_sort_dedup_and_clean_export():
    """回归测试：platform_sync 按整型章号跨位数排序、去重冲突副本、剥离 END_STATE/HTML 注释/Markdown。"""
    import platform_sync as ps

    with tempfile.TemporaryDirectory() as td:
        root, _, _ = init_project.init_project(td, title="导出校验", protagonist="林舟", volumes=1, acts=1, chapters_per_act=5)
        root = Path(root)
        cfg = config_loader.load_config(str(root))
        pdir = root / "prose" / "第一卷"
        pdir.mkdir(parents=True, exist_ok=True)

        (pdir / "第99章_九九.md").write_text(
            "# 第 99 章 九九\n\n林舟道：“**九十九章**到了。”<!-- 行内批注 -->\n\n"
            "<!--\n多行注释\n必须剥离\n-->\n\n===END_STATE===\n状态：已到港口。\n",
            encoding="utf-8",
        )
        # 冲突副本应被去重，不导出为重复章
        (pdir / "第99章_九九_1.md").write_text("# 第 99 章 九九\n\n旧冲突副本。\n", encoding="utf-8")
        (pdir / "第100章_一百.md").write_text("# 第 100 章 一百\n\n第一百章正文。\n", encoding="utf-8")
        (pdir / "第1000章_一千.md").write_text("# 第 1000 章 一千\n\n第一千章正文。\n", encoding="utf-8")

        res = ps.sync_export(cfg)
        assert res["ok"] and res["chapters"] == 3, res
        full_txt = (root / res["full_txt"]).read_text(encoding="utf-8")
        idx_99 = full_txt.find("第 99 章")
        idx_100 = full_txt.find("第 100 章")
        idx_1000 = full_txt.find("第 1000 章")
        assert 0 <= idx_99 < idx_100 < idx_1000, f"跨位数章号排序错误：{idx_99}, {idx_100}, {idx_1000}"
        assert "END_STATE" not in full_txt and "已到港口" not in full_txt
        assert "<!--" not in full_txt and "行内批注" not in full_txt and "多行注释" not in full_txt
        assert "**九十九章**" not in full_txt and "九十九章" in full_txt


def test_workshop_mcp_payload_cap_and_prose_integrity_gates():
    """回归测试：workshop_mcp 返回精简摘要防膨胀 + safe_chapters 已移除 + check_prose 完整性硬门与误杀修复。"""
    import check_prose
    import world_kernel as wk
    import workshop_telemetry as wt
    sys.path.insert(0, str(PLUGIN_ROOT / "mcp"))
    import workshop_mcp as wmcp

    with tempfile.TemporaryDirectory() as td:
        root, _, _ = init_project.init_project(td, title="工坊门禁", protagonist="林舟", volumes=1, acts=1, chapters_per_act=5)
        root = Path(root)
        cfg = config_loader.load_config(str(root))
        wk.init_world_ledger(cfg)
        wk.append_events(cfg, [
            {"tick": 1, "volume": 1, "chapter": 1, "type": "ENTITY_UPSERT", "actor": "林舟", "payload": {"id": "林舟", "name": "林舟"}},
        ])
        # 1. MCP open_workshop_dashboard 返回体积受控（summary_only=True，不含全量 safe_chapters 展开）
        resp = wmcp._handle_request({
            "jsonrpc": "2.0",
            "id": 99,
            "method": "tools/call",
            "params": {"name": "open_workshop_dashboard", "arguments": {"project": str(root)}},
        })
        sc = resp["result"]["structuredContent"]
        sc_bytes = len(json.dumps(sc, ensure_ascii=False).encode("utf-8"))
        assert sc.get("summary_only") is True and sc_bytes <= 8192, f"MCP structuredContent 过大或未精简：{sc_bytes}B"
        _, full_st = wt.read_live_state(str(root))
        for node in (full_st.get("event_dag") or {}).get("nodes") or []:
            assert "safe_chapters" not in node and isinstance(node.get("safe_count"), int), node

        # 2. check_prose 完整性硬门：截断句 / 草稿占位符 / 行内与跨行 HTML 注释 + 短强调引号不误杀
        fp = root / "prose" / "第一卷" / "第001章_完整.md"
        fp.parent.mkdir(parents=True, exist_ok=True)
        good_para = "林舟推开铁门，沉声道：“今晚潮水涨得比昨日更快，所有船只一律不准离港。”"
        base = "\n\n".join([good_para] * 60)

        # 2a. 截断无终结标点 -> 阻塞
        fp.write_text("# 第 1 章 完整\n\n" + base + "\n\n他猛地推开门，只见黑暗中", encoding="utf-8")
        r_trunc = check_prose.check_file(fp, [], "", cfg, 2000, 8000)
        assert not r_trunc["ok"] and any("截断" in e or "标点" in e for e in r_trunc["errors"]), r_trunc["errors"]

        # 2b. 草稿占位符 -> 阻塞
        fp.write_text("# 第 1 章 完整\n\n" + base + "\n\n【此处补充】他转身离去。\n", encoding="utf-8")
        r_todo = check_prose.check_file(fp, [], "", cfg, 2000, 8000)
        assert not r_todo["ok"] and any("占位符" in e or "草稿" in e or "元话语" in e for e in r_todo["errors"]), r_todo["errors"]

        # 2c. 行内 HTML 注释 -> 阻塞
        fp.write_text("# 第 1 章 完整\n\n" + base + "\n\n他走出房门。<!-- 需核对时间 -->\n", encoding="utf-8")
        r_html = check_prose.check_file(fp, [], "", cfg, 2000, 8000)
        assert not r_html["ok"] and any("注释" in e or "HTML" in e for e in r_html["errors"]), r_html["errors"]

        # 2d. 行内短强调引号（<=6字无句读）不应被误杀为对话粘连
        fp.write_text(
            "# 第 1 章 完整\n\n他想起“归元诀”，摸出“青云”令，冷笑所谓的“正道”。\n\n" + base + "\n\n灯灭了。\n",
            encoding="utf-8",
        )
        r_emph = check_prose.check_file(fp, [], "", cfg, 2000, 8000)
        assert r_emph["ok"], r_emph["errors"]


def test_p2_polish_and_e2e_drill():
    """综合回归与端到端演练：living_artifacts JS 重放对齐、narrative_compiler Top-N 上限、
    ctx_cards 轨迹压缩、ctx.py 静态前缀置顶、check_prose、world_kernel、publish_release --txt-indent、
    manuscript_qc 平台纯汉数口径与 platform_sync 联跑。"""
    import check_prose
    import ctx_cards
    import living_artifacts as la
    import manuscript_qc as mqc
    import narrative_compiler as nc
    import platform_sync as ps
    import prose_guards
    import world_kernel as wk

    with tempfile.TemporaryDirectory() as td:
        root, _, _ = init_project.init_project(td, title="雾港长歌", protagonist="林舟", volumes=1, acts=1, chapters_per_act=2)
        root = Path(root)
        cfg = config_loader.load_config(str(root))

        # 1. 构造细纲并运行 ctx.py chapter，验证静态块（§6–§9）置顶于动态块（§1–§5）之前以激活 Prefix Cache
        ol = root / "outlines" / "第一卷细纲.md"
        ol.write_text(
            "# 第一卷细纲\n\n"
            "### 第 1 章《启锚》\n- **时间地点**：2025-01-01｜港口\n- **在场人物**：林舟\n"
            "- **剧情**：林舟在港口启锚出海。\n- **线索**：（线：甲）S1埋\n- **人物状态**：正常\n- **章末钩子**：雾钟响了。\n\n"
            "### 第 2 章《入雾》\n- **时间地点**：2025-01-02｜外海\n- **在场人物**：林舟\n"
            "- **剧情**：林舟驶入外海迷雾。\n- **线索**：（线：甲）S1收\n- **人物状态**：警觉\n- **章末钩子**：礁石浮出水面。\n",
            encoding="utf-8",
        )
        r_pack = subprocess.run(
            [sys.executable, "-X", "utf8", str(ENGINE_DIR / "ctx.py"), "--project", str(root), "chapter", "--volume", "1", "--chapter", "1"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        assert r_pack.returncode == 0, r_pack.stdout.decode("utf-8", "replace")
        pack_txt = (root / "work" / "vol1" / "ctx" / "ch001.md").read_text(encoding="utf-8")
        pos_static = pack_txt.find("## 6 文风·恒载核心")
        pos_dynamic = pack_txt.find("## 1 本章细纲")
        assert 0 <= pos_static < pos_dynamic, f"章包静态块应置顶于动态块之前：{pos_static} vs {pos_dynamic}"

        # 2. ctx_cards 轨迹压缩 (>240 字保留首现 + … + 最近 5 节点)
        long_traj = " → ".join(f"ch{i:02d}在港口完成第{i}次巡检与交接记录" for i in range(1, 20))
        assert len(long_traj) > 240
        comp_traj, was_compacted = ctx_cards._compact_trajectory(long_traj)
        assert was_compacted is True and "ch01" in comp_traj and "…" in comp_traj and "ch19" in comp_traj and len(comp_traj) < len(long_traj), comp_traj

        # 3. world_kernel + narrative_compiler Top-N 上限 + living_artifacts JS 重放器对齐
        wk.init_world_ledger(cfg)
        bulk_events = [
            {
                "tick": 1, "volume": 1, "chapter": 1, "type": "ENTITY_UPSERT", "actor": "林舟",
                "payload": {
                    "id": "林舟", "name": "林舟", "location": "港口", "power_tier": 1,
                    "resources": {f"资源{i:02d}": i * 10 for i in range(1, 18)},
                    "injuries": [{"label": f"伤势{i:02d}"} for i in range(1, 13)],
                },
            },
            # 无前置 ENTITY_UPSERT 直接触发的实体事件（检验 JS ensureEntity 对齐）
            {"tick": 1, "volume": 1, "chapter": 1, "type": "ENTITY_MOVE", "actor": "陈默", "payload": {"to": "外海"}},
            {"tick": 1, "volume": 1, "chapter": 1, "type": "RESOURCE_DELTA", "actor": "林舟", "payload": {"resource": "资源01", "delta": 5}},
            {"tick": 1, "volume": 1, "chapter": 1, "type": "STATE_SET", "actor": "林舟", "payload": {"key": "警惕", "value": "高"}},
            {"tick": 1, "volume": 1, "chapter": 1, "type": "OFFSCREEN_TICK", "actor": "黑帆会", "payload": {"public_rumor": "外海起雾"}},
        ]
        for i in range(1, 20):
            bulk_events.append({
                "tick": 1, "volume": 1, "chapter": 1, "type": "ITEM_UPSERT", "actor": "林舟",
                "target": f"道具{i:02d}", "payload": {"id": f"道具{i:02d}", "name": f"道具{i:02d}", "owner": "林舟"},
            })
        for i in range(1, 14):
            bulk_events.append({
                "tick": 1, "volume": 1, "chapter": 1, "type": "FACT_ASSERT", "target": f"F{i:02d}",
                "payload": {"fact_id": f"F{i:02d}", "summary": f"真相{i:02d}", "truth_value": "真", "reader_knows": True},
            })
            bulk_events.append({
                "tick": 1, "volume": 1, "chapter": 1, "type": "BELIEF_SET", "actor": "林舟", "target": f"F{i:02d}",
                "payload": {"fact_id": f"F{i:02d}", "state": "BELIEVES_FALSE", "believed_value": f"误判{i:02d}"},
            })
        wk.append_events(cfg, bulk_events)

        lc = nc.compile_light_cone(cfg, 1, 2, pov="林舟", present_actors=["林舟"])
        lc_md = lc["markdown"]
        assert "…(+4 项)" in lc_md or "…(+" in lc_md, f"compile_light_cone 缺少 Top-N 截断提示：{lc_md[:500]}"
        assert "道具19" not in lc_md and "伤势12" not in lc_md and "误判13" not in lc_md, "超出 Top-N 上限的条目未截断"

        wiki_res = la.build_antispoiler_wiki(cfg)
        wiki_p = Path(wiki_res.get("html") or wiki_res.get("path") or wiki_res.get("output"))
        if not wiki_p.is_absolute():
            wiki_p = root / wiki_p
        wiki_html = wiki_p.read_text(encoding="utf-8")
        for token in ("ensureEntity", "RESOURCE_DELTA", "STATE_SET", "OFFSCREEN_TICK", "isReaderKnownState"):
            assert token in wiki_html, f"living_artifacts JS 重放器缺少 {token} 对齐逻辑"

        # 4. 正文写入 -> check_prose -> manuscript_qc 平台纯汉数口径
        pdir = root / "prose" / "第一卷"
        pdir.mkdir(parents=True, exist_ok=True)
        ch1 = pdir / "第001章_启锚.md"
        ch2 = pdir / "第002章_入雾.md"
        para1 = "海风卷起缆绳，林舟沉声道：“今晚雾重，全船收帆慢行，盯紧航标灯！”"
        ch1.write_text("# 第 1 章 启锚\n\n" + "\n\n".join([para1] * 65) + "\n\n雾钟响了。\n", encoding="utf-8")
        ch2.write_text("# 第 2 章 入雾\n\n" + "\n\n".join([para1] * 65) + "\n\n礁石浮出水面。\n", encoding="utf-8")
        assert check_prose.check_file(ch1, [], "雾钟响了。", cfg, 2000, 8000)["ok"]
        assert check_prose.check_file(ch2, [], "礁石浮出水面。", cfg, 2000, 8000)["ok"]

        # 平台纯汉数口径：标点不计入，应严格小于含标点字数
        sample = "林舟道：“风来了！”——他转身。"
        assert mqc._platform_cjk_alnum_count(sample) == 9, mqc._platform_cjk_alnum_count(sample)
        assert mqc._platform_cjk_alnum_count(sample) < mqc._cjk_char_count([sample])

        # 5. publish_release --txt-indent 端到端发布 + platform_sync 导出
        prose_guards.save_chapter_status(cfg, 1, 1, "reviewed", True, 2200, ch1)
        prose_guards.save_chapter_status(cfg, 1, 2, "reviewed", True, 2200, ch2)
        r_pub = subprocess.run(
            [
                sys.executable, "-X", "utf8", str(ENGINE_DIR / "publish_release.py"),
                "--project", str(root), "--volumes", "1", "--skip-deep-qc", "--txt-indent", "--version", "v1.0.1", "--json",
            ],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        assert r_pub.returncode == 0, r_pub.stdout.decode("utf-8", "replace")
        pub = json.loads(r_pub.stdout.decode("utf-8"))
        assert pub["published"] is True, pub
        txt_out = (root / pub["txt"]).read_text(encoding="utf-8")
        assert "\n\u3000\u3000海风卷起缆绳" in txt_out, "开启 --txt-indent 后正文段首应有两全角空格缩进"
        assert "\u3000\u3000第 1 章" not in txt_out, "章节标题行不应被添加段首缩进"

        sync_res = ps.sync_export(cfg)
        assert sync_res["ok"] and sync_res["chapters"] == 2, sync_res


def test_writer_prompt_gate_numbers_follow_config():
    """写手系统提示里的硬门数字必须取自配置。此前三个写作工作流各写死一份「对白 ≥20%、连续无对白 ≤650 字、
    单段 ≤220 字、末段 ≤150 字」：改了 novel.config.json 的阈值，质检按新值判，写手仍按旧数字写。"""
    import types
    import ctx_style

    def _cfg(**style):
        return types.SimpleNamespace(style=style)

    g = ctx_style.prose_gate_clauses(_cfg())
    assert g == {"dialog_rule": "一话一段不粘连、单章对话比例 ≥20%、连续无对白 ≤650 字", "para": "单段 ≤220 字", "ending": "末段 ≤150 字"}, g
    g = ctx_style.prose_gate_clauses(_cfg(prose_dialog_pct_min=15, prose_max_no_dialog_run_chars=800, prose_max_para_chars=300, prose_ending_max_chars=120), run_conj=" 且")
    assert g == {"dialog_rule": "一话一段不粘连、单章对话比例 ≥15% 且连续无对白 ≤800 字", "para": "单段 ≤300 字", "ending": "末段 ≤120 字"}, g
    assert "≥15.5%" in ctx_style.prose_gate_clauses(_cfg(prose_dialog_pct_min=15.5))["dialog_rule"]  # 小数阈值如实显示
    g = ctx_style.prose_gate_clauses(_cfg(prose_dialog_pct_min=None, metrics={"dialog_pct_min": 30, "max_para_chars": 180}))
    assert g["dialog_rule"] == "一话一段不粘连、单章对话比例 ≥30%、连续无对白 ≤650 字" and g["para"] == "单段 ≤180 字", g  # 回退口径同 check_prose
    assert ctx_style.prose_gate_clauses(_cfg(enforce_dialogue_no_merge=False))["dialog_rule"] == "单章对话比例 ≥20%、连续无对白 ≤650 字"
    assert ctx_style.prose_gate_clauses(_cfg(enforce_prose_dialog_pct=False))["dialog_rule"] == "一话一段不粘连、连续无对白 ≤650 字"
    assert ctx_style.prose_gate_clauses(_cfg(enforce_no_dialog_run=False))["dialog_rule"] == "一话一段不粘连、单章对话比例 ≥20%"
    OFF = dict(enforce_prose_dialog_pct=False, enforce_no_dialog_run=False, enforce_dialogue_no_merge=False,
               enforce_prose_max_para=False, enforce_ending_hook_style=False)
    assert ctx_style.prose_gate_clauses(_cfg(**OFF)) == {"dialog_rule": "", "para": "", "ending": ""}
    assert ctx_style.prose_gate_clauses(types.SimpleNamespace(style=None))["ending"] == "末段 ≤150 字"  # 配置缺 style 段也不崩

    # 改造前三个工作流里写死的片段：默认配置下必须逐字还原
    ORIG = {
        "write_chapter.py": ["对白一律中文弯引号、一话一段不粘连、单章对话比例 ≥20% 且连续无对白 ≤650 字；单段 ≤220 字适配手机阅读；末段 ≤150 字短句断章禁泄气收尾"],
        "write_volume.py": ["末段 ≤150 字逐字落位「章末钩子」且禁泄气收尾",
                            "弯引号一话一段不粘连、单章对话比例 ≥20% 且连续无对白 ≤650 字；单段 ≤220 字防文字墙；忌高频 AI 套话"],
        "book_pipeline.py": ["末段 ≤150 字逐字落位章末钩子且禁泄气收尾",
                             "弯引号一话一段不粘连、单章对话比例 ≥20%、连续无对白 ≤650 字、单段 ≤220 字防文字墙、忌高频 AI 套话"],
    }
    HARD = re.compile(r"对话比例 ≥\d|连续无对白 ≤\d|单段 ≤\d|末段 ≤\d")

    def _render(wf, cfg):
        """真实渲染一个工作流的 WRITER_SYS：只取 cfg 之后、WRITER_SYS 的 _gate / WRITER_SYS 两条顶层语句执行，
        不依赖 Antigravity 宿主（工作流含顶层 await，包进 async def 才能解析）。"""
        src = wf.read_text(encoding="utf-8")
        tree = ast.parse("async def _wf():\n" + "\n".join("    " + ln for ln in src.splitlines()), filename=str(wf))
        body = tree.body[0].body
        names = {t.id: st for st in body if isinstance(st, ast.Assign) for t in st.targets if isinstance(t, ast.Name)}
        assert {"cfg", "_gate", "WRITER_SYS"} <= set(names), wf.name
        assert body.index(names["cfg"]) < body.index(names["_gate"]) < body.index(names["WRITER_SYS"]), f"{wf.name}：_gate 须在 cfg 之后、WRITER_SYS 之前"
        ns = {"ctx_style": ctx_style, "cfg": cfg}
        exec(compile(ast.Module(body=[names["_gate"], names["WRITER_SYS"]], type_ignores=[]), str(wf), "exec"), ns)
        return ns["WRITER_SYS"]

    wfs = [wf for wf in sorted(WORKFLOWS_DIR.glob("*.py")) if "WRITER_SYS" in wf.read_text(encoding="utf-8")]
    assert [wf.name for wf in wfs] == sorted(ORIG), [wf.name for wf in wfs]
    for wf in sorted(WORKFLOWS_DIR.glob("*.py")):
        assert not HARD.search(wf.read_text(encoding="utf-8")), f"{wf.name} 仍在提示词里写死硬门数字，应改用 ctx_style.prose_gate_clauses(cfg)"
        if wf not in wfs:
            continue
        out = _render(wf, _cfg())
        for frag in ORIG[wf.name]:
            assert frag in out, (wf.name, frag)
        out = _render(wf, _cfg(prose_dialog_pct_min=15, prose_max_no_dialog_run_chars=800, prose_max_para_chars=300, prose_ending_max_chars=120))
        for frag in ("单章对话比例 ≥15%", "连续无对白 ≤800 字", "单段 ≤300 字", "末段 ≤120 字"):
            assert frag in out, (wf.name, frag)
        assert not any(x in out for x in ("≥20%", "≤650 字", "≤220 字", "≤150 字")), (wf.name, out[:240])
        shut = _render(wf, _cfg(**OFF))
        assert not HARD.search(shut) and "一话一段" not in shut, (wf.name, shut[:240])
        assert not any(x in shut for x in ("；；", "；、", "、、", "、；")), (wf.name, shut[:240])  # 硬门省略后不留悬空标点
        assert "AI 套话" in shut and "弯引号" in shut, (wf.name, shut[:240])  # 不带数字的文字要求仍在


def main():
    tests = [
        test_python_compile,
        test_validate_config_schema,
        test_readonly_authority_guard,
        test_plugin_neutrality_and_doc_links,
        test_b1d47aba_regressions,
        test_end_to_end_release_pipeline,
        test_v2_world_kernel_and_epistemic_fog,
        test_v2_contract_compiler_and_retcon_dag,
        test_v2_narrative_control_theory,
        test_v2_living_artifacts_and_release_integration,
        test_v21_six_node_loop_and_retcon_branch,
        test_v22_manuscript_qc_scope,
        test_workflow_ast_hygiene_and_mcp_handshake,
        test_e2e_discovered_regressions,
        test_webnovel_qidian_tomato_gates,
        test_gate_nonzero_exit_contracts,
        test_chapter_status_sha256_invalidation_and_lane_routing,
        test_platform_sync_sort_dedup_and_clean_export,
        test_workshop_mcp_payload_cap_and_prose_integrity_gates,
        test_p2_polish_and_e2e_drill,
        test_writer_prompt_gate_numbers_follow_config,
    ]
    for fn in tests:
        fn()
        print(f"PASS {fn.__name__}")
    print(f"ALL {len(tests)} INVARIANT TESTS PASSED")


if __name__ == "__main__":
    main()
