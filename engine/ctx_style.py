# -*- coding: utf-8 -*-
"""Novel Forge 按需加载·四层文风与硬约束引擎（零模型额度，100% 配置驱动）。

四层文风装载机制：
  Layer 1 — 文风 DNA 速览卡（从 novel.config.json style.dna + style.metrics 动态合成，~250 字）
  Layer 2 — 恒载核心（正文文风守则/文风档案固定核心节 + custom_core_sections 自定义节）
  Layer 3 — 场景动态模块（按本章细纲触发词装入对应技法节 + custom_scene_modules 扩展）
  Layer 4 — 场景匹配正反例锚点（从 docs/文风正反例.md 只摘通用基调 + 命中的 1—2 个场景标杆，极低耗 few-shot）
"""
import math
import re

from ctx_lib import Doc, filter_bullets, y_blocks


def clause(lead: str, body: str, tail: str = "") -> str:
    """把一个可能为空的子句接进句子：body 为空时引导符与尾注一并省略，不会留下悬空的「；」「、」。"""
    return (lead + body + tail) if body else ""


def prose_gate_clauses(cfg, run_conj: str = "、") -> dict:
    """写手系统提示里的「手机端硬门」子句：数字与开关一律取自配置，与 check_prose 的判废口径同源。

    此前三个写作工作流各写死一份「对白 ≥20%、连续无对白 ≤650 字、单段 ≤220 字、末段 ≤150 字」：改了
    novel.config.json 的阈值，质检按新值判，写手仍按旧数字写。某条硬门关掉（enforce_* 为 false 或阈值 ≤ 0）
    时对应子句为空串，调用方用 clause() 拼句即自动省略。run_conj 是「对话比例」与「连续无对白」之间的
    连接词（原有提示词两处写「 且」、一处写「、」，照旧）。
    """
    st = (getattr(cfg, "style", None) if cfg else None) or {}
    met = st.get("metrics") or {}

    def _num(key, default, met_key=None):
        v = st.get(key)
        if v is None:  # 与 check_prose 同：未配置（或为 null）时退到 metrics 里的参考带
            v = met.get(met_key, default) if met_key else default
        try:
            f = float(v)
        except (TypeError, ValueError):
            f = float(default)
        return f if math.isfinite(f) else float(default)

    def _on(key):
        return bool(st.get(key, True))

    d = _num("prose_dialog_pct_min", 20, "dialog_pct_min")
    d_txt = "%d" % d if d == int(d) else "%.1f" % d  # 小数阈值如实显示：质检就是按 15.5 判的
    ratio = "单章对话比例 ≥%s%%" % d_txt if _on("enforce_prose_dialog_pct") and d > 0 else ""
    r = _num("prose_max_no_dialog_run_chars", 650)
    run = "连续无对白 ≤%d 字" % r if _on("enforce_no_dialog_run") and r > 0 else ""
    head = "、".join(x for x in (_on("enforce_dialogue_no_merge") and "一话一段不粘连", ratio) if x)
    para = _num("prose_max_para_chars", 220, "max_para_chars")
    end = _num("prose_ending_max_chars", 150)
    return {
        "dialog_rule": (head + run_conj + run) if head and run else head or run,
        "para": "单段 ≤%d 字" % para if _on("enforce_prose_max_para") and para > 0 else "",
        "ending": "末段 ≤%d 字" % end if _on("enforce_ending_hook_style") and end > 0 else "",
    }


class StyleEngine:
    def __init__(self, cfg):
        self.cfg = cfg
        self.G = Doc(cfg.path("style_guide"))
        self.P = Doc(cfg.path("style_profile"))
        self.E = Doc(cfg.path("style_exemplars"))
        # 文风指纹卡（style_fingerprint）仅由 style_profiler.py 产出供人工比对，章包零消费，不再装载
        self.Y = y_blocks(self.G.section_optional(2, "语域与用词")) if self.G.exists else {}
        self.missing = []

    def sec(self, doc, level, *keys, optional=True):
        if not doc.exists:
            return ""
        try:
            t = doc.section(level, *keys)
            if t.startswith("#"):
                t = t.split("\n", 1)[1].strip("\n") if "\n" in t else ""
            return t
        except KeyError as e:
            if not optional:
                self.missing.append(str(e))
            return ""

    def sec_any_level(self, doc, key):
        if not doc.exists or not key:
            return ""
        for lv in (2, 3):
            res = self.sec(doc, lv, key)
            if res:
                return res
        return ""

    @staticmethod
    def keep_lines(text, words):
        return "\n".join(l for l in text.split("\n") if any(w in l for w in words)).strip("\n")

    @staticmethod
    def until(text, marker):
        i = text.find(marker)
        return text[:i].strip("\n") if i > 0 else text.strip("\n")

    def y3_general(self, text):
        allowed = set(self.cfg.style.get("fixed_rules_general_keys") or ("文风禁词", "专名", "币制", "称谓"))
        out = []
        for l in text.split("\n"):
            s = l.strip()
            if s.startswith("|"):
                c = [x.strip() for x in s[1:-1].split("|")]
                if c and c[0] not in allowed and c[0] != "口径" and not re.match(r"^:?-{2,}:?$", c[0]):
                    continue
            out.append(l)
        return "\n".join(out).strip("\n")

    def dna_card(self):
        """Layer 1：从 config.style.dna + style.metrics 合成紧凑文风 DNA 与量化目标卡（~250 字）。"""
        dna = self.cfg.style.get("dna") or {}
        met = self.cfg.style.get("metrics") or {}
        lines = []
        for k, label in (
            ("tone", "基调"),
            ("narrative_voice", "叙述声部"),
            ("pacing", "句段节奏"),
            ("diction", "用词倾向"),
        ):
            if dna.get(k):
                lines.append("- **%s**：%s" % (label, dna[k]))
        tabs = dna.get("taboo_habits") or []
        if tabs:
            lines.append("- **避忌习惯**：" + "；".join(tabs))
        if met.get("enabled", True):
            max_para = int(self.cfg.style.get("prose_max_para_chars", met.get("max_para_chars", 220)))
            max_no_dlg = int(self.cfg.style.get("prose_max_no_dialog_run_chars", 650))
            end_max = int(self.cfg.style.get("prose_ending_max_chars", 150))
            cliche_max = int(self.cfg.style.get("prose_ai_cliche_max_hits", 2))
            lines.append(
                "- **量化参考带与硬门**：均句长 %d—%d 字｜对白 ≥%d%%（上限参考 %d%%）｜单段 ≤%d 字（防文字墙）｜连续无对白 ≤%d 字｜「的」≤%d‰｜「了」≤%d‰｜「！」≤%d‰｜「…」≤%d‰"
                % (
                    int(met.get("avg_sent_min", 12)),
                    int(met.get("avg_sent_max", 28)),
                    int(self.cfg.style.get("prose_dialog_pct_min", met.get("dialog_pct_min", 20))),
                    int(met.get("dialog_pct_max", 55)),
                    max_para,
                    max_no_dlg,
                    int(met.get("de_per_1k_max", 48)),
                    int(met.get("le_per_1k_max", 32)),
                    int(met.get("exclam_per_1k_max", 12)),
                    int(met.get("ellipsis_per_1k_max", 10)),
                )
            )
            lines.append(
                "- **起点/番茄手机端硬规**：章首黄金 150 字禁纯景物/天气慢热起手；一话一段禁多人对话粘连；AI 套话（空气仿佛凝固/嘴角勾起一抹/眼中闪过一丝等）全章 ≤%d 处；末段 ≤%d 字短句断章且禁「一夜无话/沉沉睡去/各自散去」等泄气收尾"
                % (cliche_max, end_max)
            )
        return "\n".join(lines)

    def matched_exemplars(self, hits, dialog=False):
        """Layer 4：从 docs/文风正反例.md 仅摘取「通用基调」+ 命中的前 N 个场景样例（严格控字数）。"""
        if not self.E.exists:
            return []
        max_n = max(1, int(self.cfg.style.get("max_exemplars_per_chapter", 2)))
        max_c = max(120, int(self.cfg.style.get("exemplar_max_chars", 450)))
        out = []
        base = self.sec_any_level(self.E, "通用基调")
        if base:
            out.append(("通用基调正反例", base[:max_c]))
        cand_tags = list(hits) + (["对白博弈"] if dialog else [])
        added = 0
        for tag in cand_tags:
            if added >= max_n:
                break
            body = self.sec_any_level(self.E, tag)
            if body:
                out.append(("场景正反例·%s" % tag, body[:max_c]))
                added += 1
        return out

    def build(self, volume, lo, hi, text, n_present, other_pov, arch, glossary=""):
        triggers = dict(self.cfg.style.get("scene_triggers") or {})
        custom_mods = self.cfg.style.get("custom_scene_modules") or {}
        for cname, cspec in custom_mods.items():
            if isinstance(cspec, dict) and cspec.get("triggers"):
                triggers[cname] = cspec["triggers"]

        hits = [name for name, pat in triggers.items() if pat and re.search(pat, text)]
        sl = self.cfg.special_ledger_cfg()
        sl_hit = False
        if self.cfg.special_ledger_enabled() and sl.get("keywords"):
            pat = "|".join(re.escape(k) for k in sl["keywords"])
            if re.search(pat, text):
                sl_hit = True
                hits.append(sl.get("name", "核心机制"))

        dialog = n_present >= 2
        protag = self.cfg.book.get("protagonist", "主角")
        core, scene, hard = [], [], []

        def add(lst, title, body):
            if body and body.strip():
                lst.append((title, body.strip()))

        # Layer 1: 文风 DNA 目标卡（始终置顶）
        add(core, "文风 DNA 与量化参考带", self.dna_card())

        # Layer 2: 恒载核心 + 用户自定义恒载节（兼容单文件文风档案与旧三文件架构）
        add(core, "去 AI 味与真人笔法", self.sec(self.P, 2, "去 AI 味"))
        add(core, "写手必读", self.sec(self.G, 2, "写手必读"))
        add(core, "冲突顺序与口径", self.keep_lines(self.sec(self.G, 2, "用法与约定"), ("冲突顺序", "口径")))
        gmap = self.cfg.style.get("scene_general_map") or {}
        gen_keys = ("迁移边界", "场景重心") + tuple(x for name in hits for x in gmap.get(name, ()))
        add(core, "总则节选", filter_bullets(self.sec(self.G, 2, "执行摘要"), gen_keys))
        add(core, "视角：限知检查", self.sec(self.G, 2, "限知"))
        add(core, "双声部", self.sec(self.G, 2, "双声部") if self.sec(self.G, 2, "双声部") != self.sec(self.G, 2, "限知") else "")
        add(core, "句段节奏", self.sec(self.G, 2, "句段节奏"))
        add(core, "专项场景", self.sec(self.P, 2, "专项场景"))
        add(core, "硬性口径", self.sec(self.P, 2, "硬性口径"))
        add(core, "开头与结尾", filter_bullets(self.sec(self.G, 2, "开头与结尾"), ("8.1", "8.2", "8.3", "8.5", "8.6")))
        add(core, "篇幅口径：字数不够不硬凑", self.until(self.sec(self.G, 2, "篇幅规则"), "**9.2"))
        p61 = self.sec(self.P, 3, "6.1")
        p91 = self.sec(self.P, 3, "9.1")
        add(core, "档案 6.1 镜头与 9.1 场景单元", "\n\n".join(x for x in (p61, p91) if x))
        add(core, "档案 6.2 日常重量", self.sec(self.P, 3, "6.2"))

        for sec_key in (self.cfg.style.get("custom_core_sections") or []):
            body = self.sec_any_level(self.P, sec_key) or self.sec_any_level(self.G, sec_key)
            add(core, "自定义核心·%s" % sec_key, body)

        if other_pov:
            note_pov = (
                "本章是他人视角章（章位表标记）。将限知检查切换为「本章视点人物」："
                "只写其看得见、听得见、记得、推得出的内容；不偷写%s的内心；换视点须明确建立新锚点。" % protag
            )
            add(core, "他人视角章：换视角锚点", "\n\n".join(x for x in (note_pov, self.sec(self.P, 3, "多人有限视角")) if x))

        # Layer 3: 场景动态模块（内置 + 自定义映射）
        if dialog:
            add(scene, "对白规范", self.sec(self.G, 2, "对白规范"))
        scene_map = [
            ("对抗与动作", "8.4 工具先露面与后果", lambda: filter_bullets(self.sec(self.G, 2, "开头与结尾"), ("8.4",))),
            ("对抗与动作", "档案 7.3 对抗与能力", lambda: self.sec(self.P, 3, "7.3")),
            ("悬疑与异常", "档案 7.1 陌生化层次", lambda: self.sec(self.P, 3, "7.1")),
            ("调查与披露", "档案 7.2 调查与披露", lambda: self.sec(self.P, 3, "7.2")),
            ("程序与制度", "档案 6.3 程序代入", lambda: self.sec(self.P, 3, "6.3")),
            ("账目与物证", "档案 6.4 证据留账", lambda: self.sec(self.P, 3, "6.4")),
            ("情感与关系", "档案八 情感与幽默", lambda: self.sec(self.P, 2, "幽默")),
        ]
        for trig, label, fn in scene_map:
            if trig in hits:
                add(scene, label, fn())
        for cname, cspec in custom_mods.items():
            if cname in hits and isinstance(cspec, dict):
                for gk in cspec.get("guide_sections") or []:
                    add(scene, "%s·%s" % (cname, gk), self.sec_any_level(self.G, gk))
                for pk in cspec.get("profile_sections") or []:
                    add(scene, "%s·%s" % (cname, pk), self.sec_any_level(self.P, pk))

        # Layer 4: 场景匹配正反例锚点
        exemplars = self.matched_exemplars(hits, dialog=dialog)

        # 硬约束层
        add(hard, "禁用总纲词", self.Y.get("Y1", ""))
        add(hard, "语域总禁", self.Y.get("Y2", ""))
        y3 = self.Y.get("Y3", "")
        add(hard, "固定写法", y3 if volume <= 1 else self.y3_general(y3))
        add(hard, "现代词与说明腔清单", self.Y.get("Y4", ""))
        add(hard, "物性与常识", self.Y.get("Y5", ""))
        if "金钱与交易" in hits:
            add(hard, "币制与钱数", self.Y.get("Y6", ""))

        if arch is not None and arch.ok:
            for label in ("真名／化名", "称谓与用语", "本卷禁写"):
                if label in arch.parts:
                    add(hard, "卷口径·" + label, arch.parts[label])
            if sl_hit:
                for k, v in arch.parts.items():
                    if sl.get("name", "") in k or any(kw in k for kw in (sl.get("keywords") or ())):
                        add(hard, "卷口径·" + k, v)
            if "金钱与交易" in hits and "钱账" in arch.parts:
                add(hard, "卷口径·钱账", arch.parts["钱账"])
            if "书信与通讯" in hits:
                for k, v in arch.parts.items():
                    if "邮程" in k or "通讯" in k or "书信" in k:
                        add(hard, "卷口径·" + k, v)
            ph = arch.phase_text(hi if lo == hi else lo)
            add(hard, "能力边界（本章所处期与上一期）", ph)
        if glossary:
            add(hard, "本卷术语与称谓", glossary)
        return dict(core=core, scene=scene, exemplars=exemplars, hard=hard, hits=hits, dialog=dialog)

    def selfcheck(self, dialog, manual):
        out = []
        sc = self.sec(self.G, 2, "交稿前自检") or self.sec(self.P, 2, "交稿前自检")
        if sc:
            out.append(("交稿前自检", sc))
        if dialog and manual is not None and manual.ok and manual.mask_test:
            out.append(("遮名测试", manual.mask_test))
        return out
