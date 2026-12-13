# -*- coding: utf-8 -*-
"""Novel Forge 统一配置加载、中文数字转换、路径解析与增量哈希缓存（零模型额度）。

所有引擎脚本均通过本模块定位项目根目录（自动向上查找 novel.config.json，或接受 --project / NOVEL_FORGE_PROJECT），
彻底消除硬编码路径、书名、卷数、幕数、主角名与世界观耦合。
"""
import copy
import hashlib
import io
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path

try:
    from file_lock import FileLock
except ImportError:
    from engine.file_lock import FileLock

CONFIG_FILENAME = "novel.config.json"

DEFAULT_CONFIG = {
    "schema_version": 1,
    "book": {
        "title": "未命名长篇",
        "protagonist": "主角",
        "pov_mode": "third_limited",
        "start_year": 2025,
        "volume_count": 3,
        "default_acts_per_volume": 5,
        "default_chapters_per_act": 18,
        "volume_chapters": {},
        "volume_act_ranges": {},
    },
    "paths": {
        "outline_master": "docs/总纲.md",
        "series_seams": "docs/全书串联总表.md",
        "ruling": "docs/口径裁定.md",
        "packet": "work/任务包.md",
        "style_guide": "docs/文风档案.md",
        "style_profile": "docs/文风档案.md",
        "style_exemplars": "docs/文风档案.md",
        "style_fingerprint": "docs/文风档案.md",
        "voice_manual": "docs/声纹对表手册.md",
        "voice_stages": "docs/声纹分期表.md",
        "banned_words": "docs/banned-words.txt",
        "volume_outline_pattern": "outlines/第{vol_cn}卷细纲.md",
        "volume_work_pattern": "work/vol{vol}",
        "volume_arch_pattern": "work/vol{vol}/arch/卷{vol_cn}架构.md",
        "prose_dir_pattern": "prose/第{vol_cn}卷",
        "prose_file_pattern": "第{ch:03d}章_{title}.md",
        "canon_pattern": "work/canon/vol{vol}.md",
        "reports_dir": "work/reports",
        "release_dir": "release",
        "ledger_dir": "ledger",
        "world_rules": "ledger/world_rules.json",
        "backups_dir": "work/backups",
        "baseline_file": "work/baseline.json",
        "cache_dir": "work/.cache",
    },
    "features": {
        "canon_reference": False,
        "special_ledger": {
            "enabled": False,
            "name": "核心机制台账",
            "appendix_letter": "D",
            "seams_section": "核心机制总账",
            "clue_prefix": "U",
            "keywords": [],
            "counter_label": "契约",
            "night_or_unit_label": "周期",
        },
        "voice_stages": True,
        "other_pov_marker": "他人视角",
        "daily_marker": "日常",
    },
    "names": {
        "aliases": {},
        "ignore": ["等", "众人", "若干", "—", "–", "·"],
        "group_regex": r"(众人|士兵|守卫|侍者|伙计|随从|人员|民众|群众|少年|孩子|队员|小队|哨位|手下|一名|街坊|路人|客$|员$|工$|者$|兵$)",
        "roles": ["队长", "副队", "官员", "老板", "账房", "守卫", "学徒", "侍从", "医师", "掌柜", "管事"],
        "one_char_tail": {},
        "extra_groups": ["全队", "队伍", "众人", "一行人", "全员"],
    },
    "style": {
        "outline_fields": ["时间地点", "在场人物", "剧情", "线索", "人物状态", "章末钩子"],
        "clue_prefixes": "SCRU",
        "line_codes": "〇甲乙丙丁戊己庚辛壬",
        "outline_banned": ["承担", "核验", "既有", "交割", "履约范围", "实际完成"],
        "prose_banned": [],
        "arch_watch_words": ["下称"],
        "dna": {
            "tone": "画面自然流动、有生活温度与呼吸感，克制而不冰冷",
            "narrative_voice": "第三人称有限视角；贴近视点人物感官与口语内心戏，不替角色贴抽象情绪标签",
            "pacing": "长中短自然起伏，允许连续对话流，严禁碎句电报体与导游式模块化分段",
            "diction": "大白话与平实动词优先，克制明喻与四字修饰语，戒掉高频强冲击词与公文/说明腔",
            "taboo_habits": [
                "不越过当前视点人物的感知与认知边界",
                "不用连续孤立短句写成电报体，也不用工整三段论或导游式分段",
                "不堆砌四字成语、明喻、冗余“的”字定语与高频强冲击词（砸/撞/炸/猛地/死死）",
                "不替人物贴抽象情绪标签，也不把全员写成冷面简报机",
            ],
        },
        "metrics": {
            "enabled": True,
            "avg_sent_min": 12,
            "avg_sent_max": 28,
            "dialog_pct_min": 20,
            "dialog_pct_max": 55,
            "max_para_chars": 220,
            "de_per_1k_max": 48,
            "le_per_1k_max": 32,
            "exclam_per_1k_max": 12,
            "ellipsis_per_1k_max": 10,
        },
        "custom_core_sections": [],
        "custom_scene_modules": {},
        "max_exemplars_per_chapter": 2,
        "exemplar_max_chars": 450,
        "senses": {
            "听": ["听见", "听到", "声音", "声响", "响", "耳朵", "听出", "鸣", "钟"],
            "嗅": ["嗅", "闻到", "气味", "味道", "腥", "药香", "香", "腐气"],
            "触": ["指尖", "指腹", "触到", "温度", "凉", "烫", "粗糙", "光滑", "手心", "汗"],
        },
        "scene_triggers": {
            "对抗与动作": "搏斗|交手|追|逃|伏击|行刺|杀|死|受伤|血|刀|剑|枪|爆炸|机关|失控|反击",
            "悬疑与异常": "异常|异象|仪式|预兆|诅咒|幻听|低语|失踪|诡异|禁忌",
            "调查与披露": "调查|侦查|勘察|比对|核对|查账|卷宗|笔迹|辨伪|盘问|口供|线索|疑点|证据",
            "程序与制度": "登记|备案|手续|公文|盖章|签字|审批|执照|报关|税|回执|单据|合同|公证",
            "账目与物证": "账|册|摹本|存根|回执|汇单|清单|记录|证据|名册",
            "情感与关系": "遗属|父|母|哭|葬|抚恤|家书|遗物|离别|送行|重逢|兄|妹|姐|弟|笑",
            "转折与代价": "决定|选择|代价|背叛|识破|假死|越线|期限|暴露|报复|结清|委托",
            "金钱与交易": "钱|价|工钱|租金|报酬|汇票|买|卖|付|欠",
            "书信与通讯": "书信|来信|去信|回信|寄信|信件|电报|传讯|密信",
        },
        "scene_general_map": {
            "悬疑与异常": ["悬念", "描写"],
            "调查与披露": ["悬念", "描写"],
            "对抗与动作": ["行动与规则"],
            "情感与关系": ["幽默和情绪"],
            "转折与代价": ["承诺与后果", "选择与时限"],
            "程序与制度": ["正文与核账"],
            "账目与物证": ["正文与核账"],
        },
        "currency_units": ["元", "两", "贯", "文", "金币", "银币", "铜币", "灵石", "信用点"],
        "primary_currency": "元",
        "protagonist_periods": [],
        "fixed_rules_general_keys": ["文风禁词", "专名", "币制", "度量衡", "称谓"],
        "forbid_date_opening": True,
        "require_curly_quotes": True,
        "forbid_prose_markdown": True,
        "max_outline_sentence_chars": 40,
        "max_prose_sentence_warn": 40,
        "max_prose_sentence_alert": 60,
        "prose_chars_min": 2000,
        "prose_chars_max": 8000,
        "enforce_prose_chars": True,
        "prose_dialog_pct_min": 20.0,
        "enforce_prose_dialog_pct": True,
        "prose_max_para_chars": 220,
        "enforce_prose_max_para": True,
        "enforce_dialogue_no_merge": True,
        "prose_max_no_dialog_run_chars": 650,
        "enforce_no_dialog_run": True,
        "prose_ai_cliche_max_hits": 2,
        "enforce_ai_cliche_gate": True,
        "prose_ai_cliches": [
            "空气仿佛凝固", "空气瞬间凝固", "空气陡然凝固",
            "嘴角勾起一抹", "唇角勾起一抹", "嘴角扬起一抹",
            "眼中闪过一丝", "眸中闪过一丝", "眼底闪过一丝",
            "倒吸一口凉气", "倒抽一口冷气",
            "令人不寒而栗", "脊背发凉", "如坠冰窟",
            "浑身一震", "瞳孔骤缩", "瞳孔猛地一缩",
            "心脏仿佛漏跳了一拍", "一时间竟无言以对",
            "宛如一尊雕塑", "宛如一头择人而噬",
            "心中掀起惊涛骇浪", "掀起轩然大波",
        ],
        "prose_ending_max_chars": 150,
        "enforce_ending_hook_style": True,
        "prose_flat_endings": [
            "一夜无话", "沉沉睡去", "各自散去", "暂且不表",
            "一切归于平静", "恢复了往日的平静", "进入了梦乡", "且听下回分解",
        ],
        "enforce_opening_anti_slow": True,
        "outline_plot_min": 250,
        "outline_plot_max": 500,
        "arch_event_min": 60,
        "arch_event_max": 120,
    },
    "qc": {
        "char_gap_threshold": 25,
        "new_named_per_ch_max": 2,
        "clue_gap_alert": 60,
        "clue_gap_observe": 40,
        "line_gap_threshold": 25,
        "act_flat_gap": 9,
        "park_keywords": [
            "看押", "不出场", "不出面", "远场", "留守", "通信",
            "只借", "暂别", "待作者", "候选", "误报", "背景", "已故", "退场",
        ],
        "series_b_allowed_baseline": 0,
        "read_chunk_chars": 36000,
        "genre": "通用长篇",
        "target_audience": "核心目标读者群",
        "core_selling_points": "剧情张力、世界观自洽与人物弧光",
        "reader_risk_tone": "克制写实、逻辑自洽（可在 novel.config.json 的 qc.reader_risk_tone 中自定义本作基调）",
        "tic_watch_words": [
            "不由得", "微微一笑", "深吸一口气", "眼神一冷", "脸色一变",
            "此时此刻", "竟然", "忍不住", "不禁", "仿佛",
            "一丝", "淡淡道", "嘴角微扬", "瞳孔一缩", "空气仿佛凝固",
        ],
        "tic_repeat_threshold": 5,
        "platform_risk_words": ["剥皮", "人皮", "碎尸", "虐杀", "活祭", "鸦片"],
        "platform_risk_whitelist": ["活人皮肤", "人皮面具"],
        "ai_cliche_scan_enabled": True,
        "ai_cliche_patterns": [],
        "map_chunk_chars": 20000,
        "glossary_max_entities": 200,
        "golden_opening_chapters": 30,
        "golden_ending_chapters": 20,
        "require_deep_audit_before_release": True,
        "block_release_severities": ["S", "A"],
    },
    "budget": {
        "guard_enabled": True,
        "guard_mode": "deny",
        "guard_max_whole_read_bytes": 25000,
        "guard_max_slice_lines": 250,
        "writer_model": "inherit",
        "climax_model": "pro",
        "climax_ranges": {},
        "reviewer_model": "inherit",
        "triage_model": "flash_lite",
        "act_review_model": "flash",
        "verify_model": "flash",
        "prev_chapter_tail_paras": 4,
        "prev_chapter_tail_max_chars": 500,
        "include_lookahead": True,
        "batch_rotate_chapters": 3,
        "continuity_audit_interval": 10,
    },
}

_CN_DIGITS = "零一二三四五六七八九"
_CN_MAP = {c: i for i, c in enumerate(_CN_DIGITS)}
_CN_MAP["〇"] = 0
_CN_MAP["两"] = 2


def num_to_cn(n):
    """正整数 (1..9999) 转中文数字；超范围返回阿拉伯数字字符串。"""
    n = int(n)
    if n <= 0 or n >= 10000:
        return str(n)
    if n < 10:
        return _CN_DIGITS[n]
    if n < 20:
        return "十" + ("" if n == 10 else _CN_DIGITS[n % 10])
    if n < 100:
        t, u = divmod(n, 10)
        return _CN_DIGITS[t] + "十" + ("" if u == 0 else _CN_DIGITS[u])
    if n < 1000:
        h, rem = divmod(n, 100)
        if rem == 0:
            return _CN_DIGITS[h] + "百"
        if rem < 10:
            return _CN_DIGITS[h] + "百零" + _CN_DIGITS[rem]
        t, u = divmod(rem, 10)
        return _CN_DIGITS[h] + "百" + _CN_DIGITS[t] + "十" + ("" if u == 0 else _CN_DIGITS[u])
    th, rem = divmod(n, 1000)
    if rem == 0:
        return _CN_DIGITS[th] + "千"
    if rem < 100:
        return _CN_DIGITS[th] + "千零" + num_to_cn(rem)
    return _CN_DIGITS[th] + "千" + num_to_cn(rem)


def cn_to_num(s):
    """中文或阿拉伯数字转 int；失败返回 None。支持 1..9999。"""
    s = str(s or "").strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    total, cur, seen = 0, 0, False
    for ch in s:
        if ch in _CN_MAP:
            cur = _CN_MAP[ch]
            seen = True
        elif ch == "十":
            total += (cur if seen else 1) * 10
            cur, seen = 0, False
        elif ch == "百":
            total += (cur if seen else 1) * 100
            cur, seen = 0, False
        elif ch == "千":
            total += (cur if seen else 1) * 1000
            cur, seen = 0, False
        else:
            return None
    return total + cur if (total > 0 or seen) else None


def deep_merge(base, override):
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def discover_project_root(start=None):
    """从指定目录（或环境变量 / cwd）向上查找 novel.config.json。"""
    if start:
        p = Path(start).resolve()
        if p.is_file():
            p = p.parent
        for d in [p] + list(p.parents):
            if (d / CONFIG_FILENAME).exists():
                return d
        return p
    env = os.environ.get("NOVEL_FORGE_PROJECT")
    if env:
        return discover_project_root(env)
    cwd = Path.cwd().resolve()
    for d in [cwd] + list(cwd.parents):
        if (d / CONFIG_FILENAME).exists():
            return d
    return cwd


def atomic_write_text(path, text, retries=10, delay=0.05):
    """原子写文本（UTF-8 / LF）。临时名带 pid + 随机后缀，并发进程各写各的临时文件、互不抢占；
    os.replace 遇目标被短暂占用（Windows 下他人仍开着句柄、杀软扫描）时退避重试，仍失败才抛出。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("%s.%d.%s.tmp" % (path.name, os.getpid(), uuid.uuid4().hex[:8]))
    try:
        with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        last = None
        for i in range(max(1, int(retries))):
            try:
                os.replace(tmp, path)
                return True
            except PermissionError as e:
                last = e
                time.sleep(delay * (i + 1))
        raise last
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


class BookConfig:
    """单项目配置对象：封装路径模板、卷幕结构、可选功能开关与哈希缓存。"""

    def __init__(self, root=None, data=None):
        self.root = discover_project_root(root)
        self.config_path = self.root / CONFIG_FILENAME
        self.has_config = self.config_path.exists()
        raw = data if data is not None else {}
        if not raw and self.has_config:
            try:
                with io.open(self.config_path, encoding="utf-8-sig") as f:  # utf-8-sig：兼容带 BOM 的配置
                    raw = json.load(f)
            except UnicodeDecodeError as ex:
                raise SystemExit(
                    "novel.config.json 不是 UTF-8 编码：%s（%s）\n"
                    "  常见原因：用记事本「另存为」时选了 ANSI/GBK；请用编辑器另存为 UTF-8 后重试。" % (self.config_path.as_posix(), ex)
                )
            except json.JSONDecodeError as ex:
                backups = (self.root / DEFAULT_CONFIG["paths"]["backups_dir"]).as_posix()
                raise SystemExit(
                    "novel.config.json 解析失败：%s（%s）\n"
                    "  常见原因：多余逗号、缺引号或括号未闭合；请手工修复 JSON 语法，\n"
                    "  或从备份目录 %s 恢复后重试。" % (self.config_path.as_posix(), ex, backups)
                )
            except (IOError, OSError) as ex:
                raise SystemExit(
                    "novel.config.json 读取失败：%s（%s）——请检查文件权限或手工修复该文件。"
                    % (self.config_path.as_posix(), ex)
                )
        if not isinstance(raw, dict):
            raise SystemExit(
                "novel.config.json 顶层必须是 JSON 对象（{...}）：%s（当前是 %s）——请手工修复该文件。"
                % (self.config_path.as_posix(), type(raw).__name__)
            )
        self.data = deep_merge(DEFAULT_CONFIG, raw)
        self.book = self.data["book"]
        self.paths = self.data["paths"]
        self.features = self.data["features"]
        self.names = self.data["names"]
        self.style = self.data["style"]
        self.qc = self.data["qc"]
        self.budget = self.data["budget"]

    def _fmt(self, pattern, **kw):
        v = kw.get("vol")
        if v is not None and "vol_cn" not in kw:
            kw["vol_cn"] = num_to_cn(v)
        kw.setdefault("title", self.book.get("title", "未命名长篇"))
        return pattern.format(**kw)

    def path(self, key):
        rel = self.paths.get(key, "")
        if not rel:
            return self.root / "__missing__"
        p = Path(rel)
        return p if p.is_absolute() else self.root / p

    def volume_count(self):
        return max(1, int(self.book.get("volume_count", 1)))

    def volume_work_dir(self, v):
        overrides = self.paths.get("volume_work_overrides") or {}
        pat = overrides.get(str(v), self.paths["volume_work_pattern"])
        return self.root / self._fmt(pat, vol=v)

    def volume_outline_path(self, v):
        overrides = self.paths.get("volume_outline_overrides") or {}
        pat = overrides.get(str(v), self.paths["volume_outline_pattern"])
        return self.root / self._fmt(pat, vol=v)

    def volume_arch_path(self, v):
        overrides = self.paths.get("volume_arch_overrides") or {}
        pat = overrides.get(str(v), self.paths["volume_arch_pattern"])
        return self.root / self._fmt(pat, vol=v)

    def prose_dir(self, v):
        return self.root / self._fmt(self.paths["prose_dir_pattern"], vol=v)

    def prose_file_path(self, v, ch, ch_title):
        safe = re.sub(r'[\\/:*?"<>|]', "_", str(ch_title).strip())
        fname = self.paths["prose_file_pattern"].format(
            vol=v, vol_cn=num_to_cn(v), ch=int(ch), ch_cn=num_to_cn(int(ch)), title=safe
        )
        return self.prose_dir(v) / fname

    def canon_path(self, v):
        return self.root / self._fmt(self.paths["canon_pattern"], vol=v)

    def volume_acts(self, v):
        """返回卷 v 的幕区间列表 [(act_idx, lo, hi), ...]。"""
        custom = (self.book.get("volume_act_ranges") or {}).get(str(v))
        if custom:
            return [(i + 1, int(pair[0]), int(pair[1])) for i, pair in enumerate(custom)]
        n_acts = max(1, int(self.book.get("default_acts_per_volume", 5)))
        total = int((self.book.get("volume_chapters") or {}).get(str(v), 0))
        if total <= 0:
            per = max(1, int(self.book.get("default_chapters_per_act", 18)))
            return [(m, (m - 1) * per + 1, m * per) for m in range(1, n_acts + 1)]
        base, rem = divmod(total, n_acts)
        out, cur = [], 1
        for m in range(1, n_acts + 1):
            span = base + (1 if m <= rem else 0)
            out.append((m, cur, cur + span - 1))
            cur += span
        return out

    def volume_chapter_range(self, v):
        """返回卷 v 的起止章号 (start_ch, end_ch)，兼容连续编号跨卷书籍（如卷5为 821..1000）。"""
        acts = self.volume_acts(v)
        if acts:
            return min(lo for _, lo, _ in acts), max(hi for _, _, hi in acts)
        return 1, 90

    def volume_total_chapters(self, v):
        lo, hi = self.volume_chapter_range(v)
        return max(1, hi - lo + 1)

    def prev_chapter(self, v, ch):
        """上一章所在的 (卷, 章)；兼容连续编号跨卷书（卷首章的上一章在上一卷）。全书第一章返回 None。"""
        start = self.volume_chapter_range(v)[0]
        if ch > start:
            return v, ch - 1
        if v <= 1:
            return None
        return v - 1, self.volume_chapter_range(v - 1)[1]

    def act_of_chapter(self, v, ch):
        for m, lo, hi in self.volume_acts(v):
            if lo <= ch <= hi:
                return m
        return 1

    def act_end_chapters(self, v):
        """幕末章号集合（不含卷终章）与终章章号。"""
        acts = self.volume_acts(v)
        if not acts:
            return set(), 0
        return {hi for _, _, hi in acts[:-1]}, acts[-1][2]

    def resolve_at_path(self, rel):
        """解析修单路径：支持 @volN/...、@N/...、@一/...（中文卷号）及普通相对路径。"""
        rel = str(rel).strip()
        if rel.startswith("@vol"):
            m = re.match(r"^@vol(\d+)/(.*)$", rel)
            if m:
                return self.volume_work_dir(int(m.group(1))) / m.group(2)
        if rel.startswith("@"):
            head, sep, tail = rel[1:].partition("/")
            v = cn_to_num(head)
            if sep and v is not None:
                return self.volume_work_dir(v) / tail
        return self.root / rel.replace("/", os.sep)

    def rel_posix(self, p):
        try:
            return Path(p).resolve().relative_to(self.root.resolve()).as_posix()
        except ValueError:
            return Path(p).as_posix()

    def special_ledger_cfg(self):
        return self.features.get("special_ledger") or {}

    def special_ledger_enabled(self):
        return bool(self.special_ledger_cfg().get("enabled", False))

    def canon_enabled(self):
        return bool(self.features.get("canon_reference", False))

    def cache_key(self, tag, dep_paths, extra=""):
        """计算依赖文件 + config + 参数的 SHA-256，用于增量章包缓存。"""
        h = hashlib.sha256()
        h.update(tag.encode("utf-8"))
        h.update(extra.encode("utf-8"))
        for p in sorted({Path(x) for x in dep_paths if x}):
            h.update(str(p).encode("utf-8"))
            if p.exists():
                st = p.stat()
                h.update(f":{st.st_size}:{st.st_mtime_ns};".encode("utf-8"))
            else:
                # 缺失依赖也计入键：此前不存在的依赖（如上一章成品、上一卷终态）补上后必须让缓存失效
                h.update(b":missing;")
        return h.hexdigest()[:24]

    def cache_hit(self, target_path, key):
        cfile = self.path("cache_dir") / "pack_hashes.json"
        if not Path(target_path).exists() or not cfile.exists():
            return False
        try:
            data = json.loads(cfile.read_text(encoding="utf-8"))
            return data.get(self.rel_posix(target_path)) == key
        except Exception:
            return False

    def cache_save(self, target_path, key):
        cdir = self.path("cache_dir")
        cdir.mkdir(parents=True, exist_ok=True)
        cfile = cdir / "pack_hashes.json"
        with FileLock(cfile.with_name(cfile.name + ".lock"), timeout=10.0, label="pack_hashes缓存"):
            data = {}
            if cfile.exists():
                try:
                    data = json.loads(cfile.read_text(encoding="utf-8"))
                except Exception:
                    data = {}
            data[self.rel_posix(target_path)] = key
            # 原子写：临时名带 pid+随机后缀（并发 chapter 进程互不抢占），目标被占用时短暂重试
            atomic_write_text(cfile, json.dumps(data, ensure_ascii=False, indent=1) + "\n")


class ParamError(ValueError):
    """命令行参数错误（如反向区间）：各入口应转成一句中文提示并非零退出，绝不静默产出空结果。"""


def expand_volume_spec(spec, max_vol=999):
    """解析 '1-6'、'2,4,6'、'1-3,5' 为有序去重整数列表；反向区间抛 ParamError。"""
    out = []
    for part in re.split(r"[，,\s]+", str(spec or "").strip()):
        if not part:
            continue
        m = re.match(r"^(\d+)\s*[-—–~至]\s*(\d+)$", part)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if a > b:  # 反向区间（如 3-1）是传参错序：报参数错误，不静默当成空集
                raise ParamError("卷范围「%s」是反向区间（%d > %d），请写升序区间，如：%d-%d" % (part, a, b, b, a))
            out.extend(range(a, min(b, max_vol) + 1))
        elif part.isdigit():
            v = int(part)
            if 1 <= v <= max_vol:
                out.append(v)
    return sorted(set(out))


# 路径模板键 → 允许的占位符（与 _fmt / prose_file_path 的实际注入字段一致）
_PATTERN_FIELDS = {
    "volume_outline_pattern": ("vol", "vol_cn", "title"),
    "volume_work_pattern": ("vol", "vol_cn", "title"),
    "volume_arch_pattern": ("vol", "vol_cn", "title"),
    "prose_dir_pattern": ("vol", "vol_cn", "title"),
    "canon_pattern": ("vol", "vol_cn", "title"),
    "prose_file_pattern": ("vol", "vol_cn", "ch", "ch_cn", "title"),
}
_PATTERN_SAMPLES = {"vol": 1, "vol_cn": "一", "ch": 12, "ch_cn": "十二", "title": "章名"}
# 按卷覆盖键 → 对应模板键的允许占位符
_OVERRIDE_FIELDS = {
    "volume_outline_overrides": _PATTERN_FIELDS["volume_outline_pattern"],
    "volume_work_overrides": _PATTERN_FIELDS["volume_work_pattern"],
    "volume_arch_overrides": _PATTERN_FIELDS["volume_arch_pattern"],
}


def _check_pattern(pv, allowed):
    """校验单个路径模板：占位符均合法且可用样例实际格式化。返回错误列表。"""
    errs = []
    bad = sorted({
        "{%s}" % name.split("!")[0].split(":")[0]
        for name in re.findall(r"\{([^{}]+)\}", str(pv))
        if name.split("!")[0].split(":")[0] not in allowed
    })
    if bad:
        errs.append("含未知占位符 %s（允许：%s）" % ("、".join(bad), "、".join(allowed)))
        return errs  # 占位符已错，格式化探测必然失败，不再重复报
    try:
        str(pv).format(**{k: v for k, v in _PATTERN_SAMPLES.items() if k in allowed})
    except (KeyError, IndexError, ValueError) as ex:
        errs.append("无法格式化（%s），请检查占位符写法" % ex)
    return errs


def validate_config(raw_cfg):
    """强类型校验 novel.config.json：返回错误列表（空列表表示通过）。"""
    errors = []
    if not isinstance(raw_cfg, dict):
        return ["顶层配置必须为 JSON 对象"]
    allowed_top = set(DEFAULT_CONFIG.keys()) | {"guards", "world_rules"}
    for k in raw_cfg:
        if k not in allowed_top:
            errors.append(f"未知顶层配置段：{k}（允许：{', '.join(sorted(allowed_top))}）")
    book = raw_cfg.get("book")
    if book is not None:
        if not isinstance(book, dict):
            errors.append("book 必须为对象")
        else:
            vc = book.get("volume_count")
            if vc is not None and (not isinstance(vc, int) or isinstance(vc, bool) or vc < 1):
                errors.append(f"book.volume_count 必须为 >=1 的整数，当前：{vc!r}")
            var = book.get("volume_act_ranges")
            if var is not None:
                if not isinstance(var, dict):
                    errors.append("book.volume_act_ranges 必须为对象")
                else:
                    for vk, ranges in var.items():
                        if not isinstance(ranges, list) or not all(
                            isinstance(r, list) and len(r) == 2 and all(isinstance(x, int) and x >= 1 for x in r) and r[0] <= r[1]
                            for r in ranges
                        ):
                            errors.append(f"book.volume_act_ranges[{vk!r}] 必须为 [[start, end], ...] 合法章号区间")
                        else:
                            # 补强：幕区间须按章号升序且互不重叠（后一幕起点必须晚于前一幕终点）
                            for i in range(1, len(ranges)):
                                if ranges[i][0] <= ranges[i - 1][1]:
                                    errors.append(
                                        f"book.volume_act_ranges[{vk!r}] 幕区间须升序且互不重叠："
                                        f"第 {i + 1} 个区间起点 {ranges[i][0]} 未晚于第 {i} 个区间终点 {ranges[i - 1][1]}"
                                    )
                                    break
            vch = book.get("volume_chapters")
            if vch is not None:
                if not isinstance(vch, dict):
                    errors.append("book.volume_chapters 必须为对象（卷号→章数）")
                else:
                    for vk, vv in vch.items():
                        if isinstance(vv, bool) or not isinstance(vv, (int, str)) or not str(vv).strip().isdigit() or int(str(vv).strip()) < 1:
                            errors.append(f"book.volume_chapters[{vk!r}] 必须为可解析的正整数，当前：{vv!r}")
    paths = raw_cfg.get("paths")
    if paths is not None:
        if not isinstance(paths, dict):
            errors.append("paths 必须为对象")
        else:
            for pk, pv in paths.items():
                allowed = _PATTERN_FIELDS.get(pk)
                if allowed is not None:
                    # 路径模板：非空字符串 + 占位符与格式说明均须合法
                    if not isinstance(pv, str) or not pv.strip():
                        errors.append(f"paths.{pk} 必须为非空字符串，当前：{pv!r}")
                        continue
                    for e in _check_pattern(pv, allowed):
                        errors.append(f"paths.{pk} {e}")
                elif pk in _OVERRIDE_FIELDS:
                    base = _OVERRIDE_FIELDS[pk]
                    if not isinstance(pv, dict) or not all(isinstance(x, str) for x in pv.values()):
                        errors.append(f"paths.{pk} 必须为 卷号→模板字符串 的映射，当前：{pv!r}")
                        continue
                    for sk, pat in pv.items():
                        for e in _check_pattern(pat, base):
                            errors.append(f"paths.{pk}[{sk}] {e}")
                elif not isinstance(pv, str):
                    errors.append(f"paths.{pk} 必须为字符串，当前：{pv!r}")
    budget = raw_cfg.get("budget")
    if budget is not None:
        if not isinstance(budget, dict):
            errors.append("budget 必须为对象")
        else:
            br = budget.get("batch_rotate_chapters")
            if br is not None and (not isinstance(br, int) or isinstance(br, bool) or br < 1):
                errors.append(f"budget.batch_rotate_chapters 必须为 >=1 的整数，当前：{br!r}")
            il = budget.get("include_lookahead")
            if il is not None and not isinstance(il, bool):
                errors.append(f"budget.include_lookahead 必须为布尔值，当前：{il!r}")
            gm = budget.get("guard_mode")
            if gm is not None and str(gm).lower() not in ("deny", "warn", "off"):
                errors.append(f"budget.guard_mode 必须为 deny/warn/off，当前：{gm!r}")
            cr = budget.get("climax_ranges")
            if cr is not None:
                if not isinstance(cr, dict):
                    errors.append("budget.climax_ranges 必须为对象（如 {\"1\": [[1, 3], [58, 60]]}）")
                else:
                    for vk, ranges in cr.items():
                        if not isinstance(ranges, list) or not all(
                            isinstance(r, list) and len(r) == 2
                            and all(isinstance(x, int) and not isinstance(x, bool) and x >= 1 for x in r)
                            and r[0] <= r[1]
                            for r in ranges
                        ):
                            errors.append(f"budget.climax_ranges[{vk!r}] 必须为 [[start, end], ...] 合法章号区间")
    guards = raw_cfg.get("guards")
    if guards is not None:
        if not isinstance(guards, dict):
            errors.append("guards 必须为对象")
        else:
            for i, dg in enumerate(guards.get("dead_guards") or []):
                if not isinstance(dg, dict) or not dg.get("name") or not isinstance(dg.get("dead_after"), int):
                    errors.append(f"guards.dead_guards[{i}] 须包含 name(str) 与 dead_after(int)")
            for i, vr in enumerate(guards.get("voice_rules") or []):
                if not isinstance(vr, dict) or not vr.get("name"):
                    errors.append(f"guards.voice_rules[{i}] 须包含 name(str)")
            for i, rg in enumerate(guards.get("custom_regex_guards") or []):
                if not isinstance(rg, dict) or not rg.get("pattern"):
                    errors.append(f"guards.custom_regex_guards[{i}] 须包含 pattern(str)")
                else:
                    try:
                        re.compile(rg["pattern"])
                    except re.error as ex:
                        errors.append(f"guards.custom_regex_guards[{i}].pattern 正则非法：{ex}")
    qc = raw_cfg.get("qc")
    if qc is not None:
        if not isinstance(qc, dict):
            errors.append("qc 必须为对象")
        else:
            for k_int, lo_v in (
                ("tic_repeat_threshold", 2), ("map_chunk_chars", 5000),
                ("glossary_max_entities", 1), ("golden_opening_chapters", 1), ("golden_ending_chapters", 1),
            ):
                val = qc.get(k_int)
                if val is not None and (not isinstance(val, int) or isinstance(val, bool) or val < lo_v):
                    errors.append(f"qc.{k_int} 必须为 >={lo_v} 的整数，当前：{val!r}")
            rd = qc.get("require_deep_audit_before_release")
            if rd is not None and not isinstance(rd, bool):
                errors.append(f"qc.require_deep_audit_before_release 必须为布尔值，当前：{rd!r}")
            bs = qc.get("block_release_severities")
            if bs is not None and (not isinstance(bs, list) or not all(str(x).upper() in ("S", "A", "B") for x in bs)):
                errors.append(f"qc.block_release_severities 必须为 ['S','A','B'] 子集列表，当前：{bs!r}")
    style = raw_cfg.get("style")
    if style is not None:
        if not isinstance(style, dict):
            errors.append("style 必须为对象")
        else:
            smin, smax = style.get("prose_chars_min"), style.get("prose_chars_max")
            for k_rng, sv in (("prose_chars_min", smin), ("prose_chars_max", smax)):
                if sv is not None and (not isinstance(sv, int) or isinstance(sv, bool) or sv < 1):
                    errors.append(f"style.{k_rng} 必须为 >=1 的整数，当前：{sv!r}")
            if (
                isinstance(smin, int) and not isinstance(smin, bool)
                and isinstance(smax, int) and not isinstance(smax, bool)
                and smin > smax
            ):
                errors.append(f"style.prose_chars_min 不能大于 prose_chars_max（当前 {smin} > {smax}）")
            fpm = style.get("forbid_prose_markdown")
            if fpm is not None and not isinstance(fpm, bool):
                errors.append(f"style.forbid_prose_markdown 必须为布尔值，当前：{fpm!r}")
    names = raw_cfg.get("names")
    if names is not None:
        if not isinstance(names, dict):
            errors.append("names 必须为对象")
        else:
            al = names.get("aliases")
            if al is not None and (
                not isinstance(al, dict) or not all(isinstance(a, str) and isinstance(b, str) for a, b in al.items())
            ):
                errors.append("names.aliases 必须为 str→str 映射（别名→正式名），当前含非字符串键或值")
    return errors


def load_config(project=None):
    cfg = BookConfig(root=project)
    # 主链路不因校验错误中断加载（避免破坏存量项目）；问题挂在 cfg.validation_errors 上。
    # 绝不往管道里的 stderr 打印：workflows/*.py 的 run_py 与 ctx.py 代理子进程都可能把 stderr 并进
    # stdout 再 json.loads，任何一行告警都会让 --json 输出不可解析。只有交互终端才即时提示。
    cfg.validation_errors = validate_config(cfg.data)
    if cfg.validation_errors and sys.stderr is not None and sys.stderr.isatty():
        for e in cfg.validation_errors:
            print("配置校验警告：%s（可运行 `ctx.py validate-config` 查看全部问题）" % e, file=sys.stderr)
    return cfg
