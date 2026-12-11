# -*- coding: utf-8 -*-
"""Novel Forge 0-Token 扩展机械门、带行号定向修复与终态回执模块（100% 配置驱动）。

功能：
1. dead_guards: 死亡角色复活硬锁（超过 dead_after 章号且与动作动词同现、非追忆语境即拦截）
2. voice_rules: 角色声纹机械锁（禁用自称/词、单句对话最大汉字数）
3. custom_regex_guards: 纪年/年龄算术错、提前剧透词等按章号区间的正则探针
4. build_numbered_repair_context: 从报错提取行号，生成带 L001: 行号的最小修复上下文
5. save_end_state / load_prev_end_state / strip_end_state_from_file: 零成本跨章终态快照
"""
import json
import re
from pathlib import Path

DEFAULT_ACT_VERBS = re.compile(
    r"(?:冷笑|笑道|沉声道|怒喝|喝道|起身|抬手|走来|走出|上前|拱手|拍案|踏步|"
    r"开口道|低声道|哈哈大笑|传音|挥手|冷哼|大笑|迈步|说道|答道|问道|喝问|"
    r"转身|点头|摇头|叹道|皱眉|站起|坐下|伸手|举起|递过|拔出|冲上前)"
)

# 追忆/提及/祭奠类引导词：仅当出现在角色名之前的行前缀时豁免（如「想起林惊鸿生前的笑」「灵堂内，林惊鸿…」）。
# 旧版单字 死|斩|杀|曾|遗|亡|尸 在行内任意位置即豁免整行，导致「死死盯着」「杀气腾腾」「竟不曾」被误放行（漏报），
# 现改为复合词表并限定位置；曾 用 (?<![不未竟从何似好])曾 排除「不曾/未曾/竟不曾」等否定语境。
DEFAULT_EXCLUDE_DEAD_PREFIX = re.compile(
    r"(?:当年|昔年|曾经|(?<![不未竟从何似好])曾|往昔|昔日|旧事|想起|忆起|回想|回忆|追忆|念及|提起|谈起|说起|"
    r"生前|牌位|灵位|祠|灵堂|灵柩|棺|墓|碑|坟|陵|祭|悼|殉|忌日|报丧|讣告|挽联|骨灰|魂灯|葬|"
    r"遗物|遗愿|遗像|遗言|遗训|遗诏|遗书|遗体|遗骸|遗容|尸体|尸首|尸骨|尸身|首级|头颅|残甲|收敛|化灰|"
    r"已死|死了|死亡|身亡|已故|故去|离世|逝去|逝世|陨落|坐化|阵亡|战殁|殉职|殉难|殒命|毙命|归天|仙逝|"
    r"病逝|战死|溺亡|横死|暴毙|惨死|遇害|遇刺|被杀|该死|死死|杀气|斩杀|击杀|杀死|诛杀|格杀|剿杀|虐杀)"
)

# 死亡断言/祭奠指称：仅当紧随角色名后 4 字窗口内出现时豁免（如「林惊鸿已死」「林惊鸿的牌位」「林惊鸿生前旧部」）。
# 刻意不收 死死|杀气|该死|斩杀|击杀|杀死 等活人动作/情绪词——紧随名字出现时不豁免，避免复活锁漏报。
DEFAULT_EXCLUDE_DEAD_WINDOW = re.compile(
    r"(?:已死|死了|死亡|身亡|已故|故去|离世|逝去|逝世|陨落|坐化|阵亡|战殁|殉职|殉难|殒命|毙命|归天|仙逝|"
    r"病逝|战死|溺亡|横死|暴毙|惨死|遇害|遇刺|被杀|葬身|生前|"
    r"遗言|遗物|遗愿|遗像|遗体|遗骸|牌位|灵位|灵柩|灵前|尸骨|尸体|尸身|骨灰|之墓|墓前|坟前)"
)

# 对白统一统计口径（弯+直引号都计）：check_prose / style_profiler / check_prose_ext /
# check_prose_continuity 一律 import 本正则，杜绝各文件口径漂移；
# 直引号风格由 ctx.py 的 require_curly_quotes 门单独拦截，此处只做占比计量。
DIALOG_RE = re.compile(r'[“"]([^”"]{1,500})[”"]')

END_STATE_BLOCK_RE = re.compile(r"(?ms)\n*===\s*END_STATE\s*===\s*\r?\n.*\Z")


def load_guard_config(cfg, volume: int) -> dict:
    """合并 novel.config.json 与 work/volN/ctx.json 中的 guards 配置。"""
    merged = {
        "dead_guards": [],
        "voice_rules": [],
        "custom_regex_guards": [],
    }

    def _merge_from(obj):
        if not isinstance(obj, dict):
            return
        g = obj.get("guards") if isinstance(obj.get("guards"), dict) else {}
        for key in ("dead_guards", "voice_rules", "custom_regex_guards"):
            items = []
            if isinstance(g.get(key), list):
                items.extend(g[key])
            if isinstance(obj.get(key), list):
                items.extend(obj[key])
            if items:
                merged[key].extend(items)

    _merge_from(getattr(cfg, "data", None) or getattr(cfg, "raw", None) or {})
    vol_ctx = cfg.volume_work_dir(volume) / "ctx.json"
    if vol_ctx.exists():
        try:
            _merge_from(json.loads(vol_ctx.read_text(encoding="utf-8")))
        except Exception:
            pass
    return merged


def _dead_ctx_exempt(ln: str, name: str) -> bool:
    """位置感知追忆/死亡陈述豁免（默认排除词表专用；自定义 exclude_ctx 保持行内任意位置命中的旧行为）：
    1) 排除词出现在角色名之前的行前缀（记忆/提及类引导，如「想起林惊鸿生前的笑」）→ 豁免；
    2) 死亡断言/祭奠词紧随名字后 4 字窗口内（如「林惊鸿已死」「林惊鸿的牌位」）→ 豁免；
    3) 其余位置不豁免：「林惊鸿死死盯着他」「杀气腾腾地走上前来」等活人动作不再因单字 死/杀/曾 误放行。
    """
    start = 0
    while True:
        pos = ln.find(name, start)
        if pos < 0:
            return False
        name_end = pos + len(name)
        if DEFAULT_EXCLUDE_DEAD_PREFIX.search(ln[:pos]) or DEFAULT_EXCLUDE_DEAD_WINDOW.search(ln[name_end:name_end + 4]):
            return True
        start = name_end


def run_guards(lines: list, chapter: int, guard_cfg: dict):
    """对正文行列表执行配置化 0-Token 扩展检查（先剥离章末 END_STATE 块，不计入守卫统计）。

    Returns:
        (issues: list[str], issue_lines: list[int])
    """
    lines = strip_end_state_lines(lines)
    issues = []
    issue_lines = set()
    if not guard_cfg or not lines:
        return issues, []

    dead_guards = guard_cfg.get("dead_guards") or []
    voice_rules = guard_cfg.get("voice_rules") or []
    custom_guards = guard_cfg.get("custom_regex_guards") or []

    full_body = "\n".join(lines[1:]) if len(lines) > 1 else "\n".join(lines)

    # 1. 死亡复活硬锁
    for dg in dead_guards:
        if not isinstance(dg, dict):
            continue
        name = str(dg.get("name") or "").strip()
        dead_after = dg.get("dead_after")
        if not name or dead_after is None or chapter <= int(dead_after):
            continue
        act_re = re.compile(dg["act_verbs"]) if dg.get("act_verbs") else DEFAULT_ACT_VERBS
        exc_custom = str(dg.get("exclude_ctx") or "").strip()
        exc_re = re.compile(exc_custom) if exc_custom else None
        for idx, raw_ln in enumerate(lines, 1):
            if idx == 1 and raw_ln.strip().startswith("#"):
                continue
            if name not in raw_ln or not act_re.search(raw_ln):
                continue
            if exc_re is not None:
                # 自定义排除词保持旧行为：行内任意位置命中即豁免
                if exc_re.search(raw_ln):
                    continue
            elif _dead_ctx_exempt(raw_ln, name):
                continue
            issue_lines.add(idx)
            issues.append(
                f"L{idx:03d}: 死亡锁告警——「{name}」已于第 {dead_after} 章后退场，疑被写活：「{raw_ln.strip()[:48]}」"
            )

    # 2. 角色声纹机械锁
    for vr in voice_rules:
        if not isinstance(vr, dict):
            continue
        name = str(vr.get("name") or "").strip()
        if not name:
            continue
        aliases = [name] + [str(a).strip() for a in (vr.get("aliases") or []) if str(a).strip()]
        forb_terms = [str(t).strip() for t in (vr.get("forbidden_terms") or []) if str(t).strip()]
        max_q = vr.get("max_quote_chars")
        other_sp = [str(s).strip() for s in (vr.get("other_speakers") or []) if str(s).strip()]
        other_re = re.compile("|".join(re.escape(s) for s in other_sp)) if other_sp else None

        name_pat = "|".join(re.escape(a) for a in aliases)
        quote_re = re.compile(
            rf"(?:^|[，。！？\s])(?:{name_pat}|他|她)[^。“”\n]{{0,22}}"
            r"(?:道|说|答|回|喝|吐出|冷声|低声|轻声|淡淡|开口|传音|问|应)[^“”\n]{0,6}“([^”]+)”"
        )

        for idx, raw_ln in enumerate(lines, 1):
            if idx == 1 and raw_ln.strip().startswith("#"):
                continue
            if not any(a in raw_ln for a in aliases):
                continue
            for term in forb_terms:
                if term in raw_ln:
                    issue_lines.add(idx)
                    issues.append(
                        f"L{idx:03d}: 声纹禁用词——「{name}」同现禁用词「{term}」：「{raw_ln.strip()[:48]}」"
                    )
            if max_q and "“" in raw_ln:
                limit = int(max_q)
                for m in quote_re.finditer(raw_ln):
                    pre = raw_ln[max(0, m.start()): m.start() + 36]
                    if other_re and other_re.search(pre):
                        continue
                    q = m.group(1)
                    sents = [ss for ss in re.split(r"[。！？；]", q) if ss.strip()]
                    max_s = max((len(re.findall(r"[\u4e00-\u9fff]", ss)) for ss in sents), default=0)
                    if max_s > limit:
                        issue_lines.add(idx)
                        issues.append(
                            f"L{idx:03d}: 声纹句长超限——「{name}」单句台词 {max_s} 字 > {limit} 字：「{q[:36]}」"
                        )

    # 3. 自定义算术 / 纪年 / 剧透正则探针
    for cg in custom_guards:
        if not isinstance(cg, dict) or not cg.get("pattern"):
            continue
        gid = str(cg.get("id") or "CUSTOM_GUARD")
        min_ch = cg.get("min_ch")
        max_ch = cg.get("max_ch")
        if min_ch is not None and chapter < int(min_ch):
            continue
        if max_ch is not None and chapter > int(max_ch):
            continue
        must_contain = cg.get("must_contain")
        if must_contain and str(must_contain) not in full_body:
            continue
        line_must = cg.get("line_must_contain")
        pat = re.compile(cg["pattern"])
        custom_msg = str(cg.get("message") or "").strip()

        for idx, raw_ln in enumerate(lines, 1):
            if idx == 1 and raw_ln.strip().startswith("#"):
                continue
            if line_must and str(line_must) not in raw_ln:
                continue
            m = pat.search(raw_ln)
            if m:
                issue_lines.add(idx)
                hint = f"（{custom_msg}）" if custom_msg else ""
                issues.append(
                    f"L{idx:03d}: 自定义规则 [{gid}] 命中「{m.group(0)}」{hint}：「{raw_ln.strip()[:44]}」"
                )

    return issues, sorted(issue_lines)


def extract_issue_lines(text: str, extra_lines=None) -> list:
    """从报错摘要和结构化行号列表提取 1-based 行号集合。"""
    nums = set()
    for x in (extra_lines or []):
        try:
            n = int(x)
            if n > 0:
                nums.add(n)
        except Exception:
            pass
    for m in re.finditer(r"(?:\bL0*(\d+)\b|第\s*(\d+)\s*行|line\s*(\d+))", text or "", flags=re.I):
        val = m.group(1) or m.group(2) or m.group(3)
        if val:
            n = int(val)
            if n > 0:
                nums.add(n)
    return sorted(nums)


def build_numbered_repair_context(
    file_path,
    error_text: str = "",
    issue_lines=None,
    context_radius: int = 3,
    max_lines: int = 48,
) -> str:
    """生成带 L001: 行号的最小局部原文片段，供写手精准 edit_file 修正。"""
    p = Path(file_path)
    if not p.exists():
        return ""
    lines = p.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n").splitlines()
    if not lines:
        return ""

    targets = extract_issue_lines(error_text, issue_lines)
    total = len(lines)

    if targets:
        picked = set()
        for ln in targets:
            for k in range(max(1, ln - context_radius), min(total, ln + context_radius) + 1):
                picked.add(k)
        ordered = sorted(picked)[:max_lines]
        out = []
        prev = None
        for k in ordered:
            if prev is not None and k > prev + 1:
                out.append("...")
            mark = " <<< 报错行" if k in targets else ""
            out.append(f"L{k:03d}: {lines[k - 1]}{mark}")
            prev = k
        return "\n".join(out)

    # 未命中显式行号（如首行标题、尾段钩子或全文统计）：返回首 6 行 + 尾 10 行
    if total <= max_lines:
        return "\n".join(f"L{i:03d}: {ln}" for i, ln in enumerate(lines, 1))
    head = [f"L{i:03d}: {lines[i - 1]}" for i in range(1, min(8, total + 1))]
    tail_start = max(8, total - 11)
    tail = [f"L{i:03d}: {lines[i - 1]}" for i in range(tail_start, total + 1)]
    return "\n".join(head + ["...（中间已省略，按需局部读取）..."] + tail)


def end_states_path(cfg, volume: int) -> Path:
    return cfg.volume_work_dir(volume) / "ctx" / "end_states.json"


def save_end_state(cfg, volume: int, chapter: int, end_state: str) -> bool:
    """将单章终态核对行保存到 work/volN/ctx/end_states.json。"""
    txt = (end_state or "").strip()
    if not txt:
        return False
    p = end_states_path(cfg, volume)
    p.parent.mkdir(parents=True, exist_ok=True)
    data = {}
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data[str(int(chapter))] = txt
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return True


def load_prev_end_state(cfg, volume: int, chapter: int):
    """读取上一章终态记录（支持跨卷回查上一卷末章）。"""
    prev_v, prev_ch = (volume, chapter - 1) if chapter > 1 else (volume - 1, cfg.volume_total_chapters(volume - 1) if volume > 1 else 0)
    if prev_v < 1 or prev_ch < 1:
        return None, ""
    p = end_states_path(cfg, prev_v)
    if not p.exists():
        return None, ""
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        val = str(data.get(str(prev_ch)) or "").strip()
        if val:
            return prev_ch, val
    except Exception:
        pass
    return None, ""


def strip_end_state_from_file(file_path) -> str:
    """若正文文件末尾误带 ===END_STATE=== 块，自动剥离并返回其内容。"""
    p = Path(file_path)
    if not p.exists():
        return ""
    raw = p.read_text(encoding="utf-8", errors="replace")
    m = END_STATE_BLOCK_RE.search(raw)
    if not m:
        return ""
    extracted = re.sub(r"^===\s*END_STATE\s*===\s*\r?\n?", "", m.group(0).strip(), flags=re.I).strip()
    cleaned = raw[:m.start()].rstrip() + "\n"
    p.write_text(cleaned, encoding="utf-8", newline="\n")
    return extracted


def strip_end_state_lines(lines: list[str]) -> list[str]:
    """剥离行列表中的 === END_STATE === 终态块（识别逻辑与 detect_markdown_leakage 一致：
    自该标记行起至文末全部视为终态回执）。供各门禁统计字数/禁词/守卫/文体计量前统一调用，
    避免作者附在章末的终态核对行被计入正文口径；终态块只在文末出现，剥离不影响既有行号。"""
    out = []
    in_end_state = False
    for raw_ln in lines:
        s = raw_ln.rstrip("\r\n")
        if re.match(r"^\s*===\s*END_STATE\s*===\s*$", s):
            in_end_state = True
            continue
        if in_end_state:
            continue
        out.append(raw_ln)
    return out


def _status_path(cfg, volume: int) -> Path:
    return cfg.volume_work_dir(volume) / "ctx" / "chapter_status.json"


def load_chapter_status(cfg, volume: int) -> dict:
    p = _status_path(cfg, volume)
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_chapter_status(cfg, volume: int, chapter: int, stage: str, gate_ok: bool, chars: int = 0, file_path=None):
    """持久化单章状态机（drafted / gate_passed / reviewed / warning），防断点续跑跳过残稿。"""
    p = _status_path(cfg, volume)
    p.parent.mkdir(parents=True, exist_ok=True)
    data = load_chapter_status(cfg, volume)
    mtime_ns = 0
    if file_path and Path(file_path).exists():
        try:
            mtime_ns = Path(file_path).stat().st_mtime_ns
        except OSError:
            pass
    data[str(chapter)] = {
        "stage": str(stage),
        "gate_ok": bool(gate_ok),
        "chars": int(chars),
        "mtime_ns": mtime_ns,
    }
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


def is_chapter_completed(cfg, volume: int, chapter: int, prose_path, require_review: bool = True) -> bool:
    """仅当成品文件存在且状态机已确认过门（含审稿）时返回 True；拒绝把中断残稿当已完成跳过。"""
    if not prose_path or not Path(prose_path).exists():
        return False
    rec = load_chapter_status(cfg, volume).get(str(chapter))
    if not isinstance(rec, dict) or not rec.get("gate_ok"):
        return False
    stage = rec.get("stage", "")
    if require_review:
        return stage == "reviewed"
    return stage in ("gate_passed", "reviewed")


def is_climax_chapter(cfg, volume: int, chapter: int) -> bool:
    """判断该卷章是否命中 budget.climax_ranges（高潮章自动切 batch=1 + climax_model）。"""
    cr = (cfg.budget or {}).get("climax_ranges") or {}
    ranges = cr.get(str(volume)) or cr.get(volume) or []
    for r in ranges:
        if isinstance(r, (list, tuple)) and len(r) == 2 and r[0] <= chapter <= r[1]:
            return True
    return False


# ── Markdown 排版污染检测与确定性清洗（0-Token） ────────────────────────────

MD_CODE_FENCE_RE = re.compile(r"^\s*```")
MD_HR_RE = re.compile(r"^\s*(?:---+|===+|\*\*\*+)\s*$")
MD_TABLE_ROW_RE = re.compile(r"^\s*\|.*\|\s*$")
MD_TABLE_SEP_RE = re.compile(r"^\s*\|[\s:\-|]+\|\s*$")
MD_HEADING_RE = re.compile(r"^\s*#{1,6}\s+\S")
MD_BLOCKQUOTE_RE = re.compile(r"^\s*(?:>(?:\s+|(?=[【*`“「\[])|$))+")
MD_BULLET_RE = re.compile(r"^\s*(?:[-*]\s+(?=\S)|\+\s+(?![$￥\d]))")
MD_NUM_LIST_RE = re.compile(r"^\s*(\d+)\.\s+(?=\S)")
MD_BOLD_RE = re.compile(r"\*\*([^*\n]+)\*\*")
MD_ITALIC_RE = re.compile(r"(?<!\*)\*(?!\*)([^*\n]+)(?<!\*)\*(?!\*)")
MD_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
MD_STRIKE_RE = re.compile(r"~~([^~\n]+)~~")
MD_LINK_RE = re.compile(r"\[([^\]\n]+)\]\([^)\n]+\)")
MD_LATEX_CMD_RE = re.compile(
    r"\\(?:rightarrow|leftarrow|leftrightarrow|to|times|pm|mp|le|leq|ge|geq|approx|sim|circ|deg|text|mathrm|mathbf|frac|cdot|infty|dots|ldots|cdots|neq|ne|equiv)\b|\\%|\\\$\b|\^\\circ|\^\{\\circ\}"
)
MD_LATEX_OP_ONLY_RE = re.compile(
    r"\$\s*(\\(?:rightarrow|leftarrow|leftrightarrow|to|times|pm|le|leq|ge|geq|approx|sim|neq|ne|dots|ldots|cdots))\s*\$"
)
MD_LATEX_INLINE_RE = re.compile(
    r"\$([^$\n\u4e00-\u9fff→]{1,100})\$"
)

_LATEX_SIMPLE_MAP = [
    (re.compile(r"\^\{\\circ\}|\^\\circ|\\circ\b|\\deg\b"), "°"),
    (re.compile(r"\\rightarrow\b|\\to\b"), "→"),
    (re.compile(r"\\leftarrow\b"), "←"),
    (re.compile(r"\\leftrightarrow\b"), "↔"),
    (re.compile(r"\\times\b"), "×"),
    (re.compile(r"\\cdot\b"), "·"),
    (re.compile(r"\\pm\b"), "±"),
    (re.compile(r"\\leq?\b"), "≤"),
    (re.compile(r"\\geq?\b"), "≥"),
    (re.compile(r"\\neq?\b"), "≠"),
    (re.compile(r"\\approx\b"), "≈"),
    (re.compile(r"\\sim\b"), "~"),
    (re.compile(r"\\(?:dots|ldots|cdots)\b"), "…"),
    (re.compile(r"\\infty\b"), "∞"),
    (re.compile(r"\\%"), "%"),
    (re.compile(r"\\\$"), "$"),
    (re.compile(r"\^2\b"), "²"),
    (re.compile(r"\^3\b"), "³"),
]


def _is_latex_math_body(inner: str) -> bool:
    s = inner.strip()
    if not s or inner != s and (inner.startswith(" ") or inner.endswith(" ")) and "\\" not in s:
        return False
    if "\\" in s or "^" in s:
        return True
    # Pure numeric/math expression wrapped in $...$ (e.g. $300,000.00$, $0.01$, $<15%$)
    if re.fullmatch(r"[+\-<>≤≥≈~]?[\d,]+(?:\.[\d]+)?(?:[%°℃])?", s):
        return True
    if re.fullmatch(r"[A-Za-z\d,.\s+\-*/=<>≤≥≈~%°℃()]+", s) and any(ch in s for ch in "=<>%°~"):
        return True
    return False


def _convert_latex_body(inner: str) -> str:
    s = inner.strip()
    s = re.sub(r"\\frac\{([^{}]+)\}\{([^{}]+)\}", r"\1/\2", s)
    s = re.sub(r"\\(?:text|mathrm|mathbf)\{([^{}]*)\}", r"\1", s)
    for rx, rep in _LATEX_SIMPLE_MAP:
        s = rx.sub(rep, s)
    s = re.sub(r"°\s*([CFK])\b", r"°\1", s)
    s = re.sub(r"\s*…\s*", "…", s)
    s = re.sub(r"  +", " ", s).strip()
    return s


def _strip_latex_math(line: str, counts: dict = None) -> str:
    s = line
    # 1. Standalone operator like $\rightarrow$ between currency values (e.g. $744,400.00 $\rightarrow$ $779,400.00)
    def _op_repl(m):
        if counts is not None:
            counts["latex_math"] = counts.get("latex_math", 0) + 1
        return _convert_latex_body(m.group(1))
    s = MD_LATEX_OP_ONLY_RE.sub(_op_repl, s)

    # 2. Inline $...$ math expressions & $300,000.00$
    def _inline_repl(m):
        inner = m.group(1)
        if not _is_latex_math_body(inner):
            return m.group(0)
        if counts is not None:
            counts["latex_math"] = counts.get("latex_math", 0) + 1
        return _convert_latex_body(inner)
    s = MD_LATEX_INLINE_RE.sub(_inline_repl, s)

    # 3. Any bare stray LaTeX commands outside $...$
    if MD_LATEX_CMD_RE.search(s):
        prev = s
        s = re.sub(r"\\frac\{([^{}]+)\}\{([^{}]+)\}", r"\1/\2", s)
        s = re.sub(r"\\(?:text|mathrm|mathbf)\{([^{}]*)\}", r"\1", s)
        for rx, rep in _LATEX_SIMPLE_MAP:
            s = rx.sub(rep, s)
        if s != prev and counts is not None:
            counts["latex_cmd"] = counts.get("latex_cmd", 0) + 1
    return s


def _strip_inline_md(line: str, counts: dict = None) -> str:
    s = line
    for _ in range(4):
        prev = s
        s, n = MD_LINK_RE.subn(r"\1", s)
        if counts is not None and n:
            counts["md_link"] = counts.get("md_link", 0) + n
        s, n = MD_INLINE_CODE_RE.subn(r"\1", s)
        if counts is not None and n:
            counts["inline_code"] = counts.get("inline_code", 0) + n
        s, n = MD_BOLD_RE.subn(r"\1", s)
        if counts is not None and n:
            counts["bold"] = counts.get("bold", 0) + n
        s, n = MD_STRIKE_RE.subn(r"\1", s)
        if counts is not None and n:
            counts["strike"] = counts.get("strike", 0) + n
        s, n = MD_ITALIC_RE.subn(r"\1", s)
        if counts is not None and n:
            counts["italic"] = counts.get("italic", 0) + n
        s = _strip_latex_math(s, counts)
        if s == prev:
            break
    if "`" in s:
        if counts is not None:
            counts["stray_backtick"] = counts.get("stray_backtick", 0) + s.count("`")
        s = s.replace("`", "")
    if "**" in s:
        if counts is not None:
            counts["stray_bold"] = counts.get("stray_bold", 0) + s.count("**")
        s = s.replace("**", "")
    return s


def detect_markdown_leakage(lines: list) -> list:
    """检测章节标题与正文中残留的 Markdown 排版语法（行 1 允许合法 `# 标题`，禁止行内 MD；正文禁止一切 MD 语法）。"""
    hits = []
    in_end_state = False
    for idx, raw_ln in enumerate(lines, 1):
        s = raw_ln.rstrip("\r\n")
        if re.match(r"^\s*===\s*END_STATE\s*===\s*$", s):
            in_end_state = True
            continue
        if in_end_state:
            continue
        if idx == 1 and s.lstrip().startswith("# "):
            title_body = s.lstrip()[2:]
            if "`" in title_body or "**" in title_body or "~~" in title_body:
                hits.append({"line": idx, "code": "MD_TITLE_SYNTAX", "snippet": s.strip()[:60]})
            continue
        if not s.strip() or s.lstrip().startswith("<!--"):
            continue
        found = []
        if MD_CODE_FENCE_RE.match(s):
            found.append("code_fence")
        if MD_HR_RE.match(s):
            found.append("hr")
        if MD_TABLE_ROW_RE.match(s):
            found.append("table")
        if MD_HEADING_RE.match(s):
            found.append("heading")
        if MD_BLOCKQUOTE_RE.match(s):
            found.append("blockquote")
        if MD_BULLET_RE.match(s):
            found.append("bullet_list")
        if MD_NUM_LIST_RE.match(s):
            found.append("num_list")
        if "**" in s:
            found.append("bold")
        if "`" in s:
            found.append("inline_code")
        if MD_ITALIC_RE.search(s):
            found.append("italic")
        if MD_STRIKE_RE.search(s):
            found.append("strike")
        if MD_LINK_RE.search(s):
            found.append("link")
        if MD_LATEX_CMD_RE.search(s) or any(_is_latex_math_body(m.group(1)) for m in MD_LATEX_INLINE_RE.finditer(s)):
            found.append("latex_math")
        if found:
            hits.append({
                "line": idx,
                "code": "MD_SYNTAX",
                "kinds": found,
                "snippet": s.strip()[:60],
            })
    return hits


def clean_markdown_prose(raw_text: str) -> tuple:
    """确定性清除章节中的 Markdown 排版语法，保留首行 `# 标题` 与纯中文叙事段落，原样保留 END_STATE 块。"""
    text = raw_text.replace("\r\n", "\n")
    end_state_tail = ""
    m_es = END_STATE_BLOCK_RE.search(text)
    if m_es:
        end_state_tail = m_es.group(0)
        text = text[:m_es.start()]

    counts = {}
    out_lines = []
    lines = text.split("\n")
    for idx, raw_ln in enumerate(lines, 1):
        s = raw_ln
        if idx == 1 and s.lstrip().startswith("# "):
            prefix_len = len(s) - len(s.lstrip()) + 2
            title_clean = _strip_inline_md(s[prefix_len:], counts)
            title_clean = re.sub(r"  +", " ", title_clean).strip()
            out_lines.append("# " + title_clean)
            continue
        if not s.strip() or s.lstrip().startswith("<!--"):
            out_lines.append(s)
            continue
        if MD_CODE_FENCE_RE.match(s):
            counts["code_fence"] = counts.get("code_fence", 0) + 1
            continue
        if MD_HR_RE.match(s):
            counts["hr"] = counts.get("hr", 0) + 1
            continue
        if MD_TABLE_SEP_RE.match(s):
            counts["table_sep"] = counts.get("table_sep", 0) + 1
            continue
        if MD_TABLE_ROW_RE.match(s):
            counts["table_row"] = counts.get("table_row", 0) + 1
            cells = [_strip_inline_md(c.strip(), counts) for c in s.strip().strip("|").split("|")]
            cells = [c for c in cells if c]
            if cells:
                out_lines.append("｜".join(cells))
            continue

        # Strip block prefixes and inline MD in up to 2 passes (handles `**1. ...**` or `> - ...`)
        for _ in range(2):
            if MD_BLOCKQUOTE_RE.match(s):
                counts["blockquote"] = counts.get("blockquote", 0) + 1
                s = MD_BLOCKQUOTE_RE.sub("", s, count=1)
            if MD_HEADING_RE.match(s):
                counts["heading"] = counts.get("heading", 0) + 1
                s = re.sub(r"^\s*#{1,6}\s+", "", s, count=1)
            if MD_BULLET_RE.match(s):
                counts["bullet_list"] = counts.get("bullet_list", 0) + 1
                s = MD_BULLET_RE.sub("", s, count=1)
            elif MD_NUM_LIST_RE.match(s):
                counts["num_list"] = counts.get("num_list", 0) + 1
                s = MD_NUM_LIST_RE.sub(r"\1、", s, count=1)
            s = _strip_inline_md(s, counts)
        out_lines.append(s.strip() if s.strip() else "")

    cleaned = "\n".join(out_lines)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip("\n") + "\n"
    if end_state_tail:
        cleaned = cleaned.rstrip("\n") + "\n" + end_state_tail.lstrip("\n")
    changed = cleaned != raw_text.replace("\r\n", "\n")
    return cleaned, {"changed": changed, "counts": counts}


# ── 章首报时/裸日期开场检测与确定性清洗（0-Token） ────────────────────────────

_DAY_PART = r"(?:清晨|凌晨|深夜|午夜|傍晚|黄昏|上午|下午|午后|中午|正午|晚上|夜晚|晚间|夜里|入夜|早上|破晓|黎明|拂晓|夜|晚)"
_WEEK_OR_DATE = (
    r"(?:次日|翌日|当天|当晚|同日|次周|隔日|翌晨|翌日清晨|"
    r"周[一二三四五六日天]|星期[一二三四五六日天]|"
    r"[〇零一二三四五六七八九十\d]{1,4}年(?:[〇零一二三四五六七八九十\d]{1,2}月)?(?:[〇零一二三四五六七八九十\d]{1,2}[日号])?|"
    r"[〇零一二三四五六七八九十\d]{1,2}月[〇零一二三四五六七八九十\d]{1,2}[日号]|"
    r"\d{4}-\d{1,2}-\d{1,2})"
)
_CLOCK_EXPR = (
    r"(?:[〇零一二三四五六七八九十两\d]{1,3}点(?:[〇零一二三四五六七八九十\d]{1,3}分(?:[〇零一二三四五六七八九十\d]{1,3}秒)?|半|整|一刻|三刻)?(?:整)?|"
    r"[〇零一二三四五六七八九十两\d]{1,3}时(?:[〇零一二三四五六七八九十\d]{1,3}分(?:[〇零一二三四五六七八九十\d]{1,3}秒)?)?(?:整)?|"
    r"\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?)"
)

# 匹配章首“裸日期 / 报时前缀”：不含“周一清晨的寒风...”这类带“的”的自然定语主语
TIME_OPENING_PREFIX_RE = re.compile(
    r"^(?:"
    + _WEEK_OR_DATE + r"(?:至" + _WEEK_OR_DATE + r")?" + _DAY_PART + r"?[，,]?\s*" + _CLOCK_EXPR + r"|"
    + _DAY_PART + r"[，,]?\s*" + _CLOCK_EXPR + r"|"
    + _CLOCK_EXPR + r"|"
    + _WEEK_OR_DATE + r"(?:至" + _WEEK_OR_DATE + r")?" + _DAY_PART + r"|"
    + r"(?:[〇零一二三四五六七八九十\d]{1,4}年[〇零一二三四五六七八九十\d]{1,2}月|[〇零一二三四五六七八九十\d]{1,2}月[〇零一二三四五六七八九十\d]{1,2}[日号]|\d{4}-\d{1,2}-\d{1,2})"
    + r")(?=[，。！？、\s]|$)"
)


def detect_time_opening(lines: list) -> dict:
    """检测章首第一段是否以裸日期或警情日志式报时开头（如「周日晚，二十一点三十分。」「凌晨两点十五分，...」）。"""
    for idx, raw_ln in enumerate(lines, 1):
        s = raw_ln.strip()
        if not s or (idx == 1 and s.startswith("#")) or s.startswith("<!--"):
            continue
        m = TIME_OPENING_PREFIX_RE.match(s)
        if m:
            return {"line": idx, "prefix": m.group(0), "snippet": s[:60]}
        return {}
    return {}


_LOC_SUFFIX_RE = re.compile(
    r"(?:室|房|厅|楼|街|巷|路|区|处|所|站|港|厂|院|馆|场|桥|门|口|层|廊|堂|阁|店|铺|舱|库|亭|岛|湾|村|镇|市|城|台|角|署|部|局|科|组|间|棚|沟|井|塔|车|船|号|点|地|里|内|外|旁|边|深处|大院|走廊|码头|基地|广场|套房|包厢|宿舍|甲板|舰桥|荒原|废墟|公园|夹层)$"
)
_CLAUSE_PRED_RE = re.compile(
    r"(?:[“”！？；]|像|得|了|着|过|在|是|有|被|把|让|给|已经|依旧|依然|仍|还|却|但|而|正|刚|砸|刮|卷|吹|渗|淌|穿|投|洒|笼|照|飘|响|亮|停|落|来|去|走|站|坐|躺|看|听|拿|握|拎|披|踩|弥漫|阴沉|寒冷|炙热|难得|终于|突然|忽然|比|更|最|极)"
)


def _is_pure_location_phrase(text: str) -> bool:
    """判断剥离时间前缀后剩余的短句是否为纯地点标头（无主谓叙事动作）。"""
    s = text.strip().rstrip("。！？")
    if not s or len(s) > 32:
        return False
    if _CLAUSE_PRED_RE.search(s):
        return False
    return bool(_LOC_SUFFIX_RE.search(s))


def clean_time_opening(raw_text: str) -> tuple:
    """确定性消除章首报时/裸日期开场：
    1. 纯报时独行（如「周日晚，二十一点三十分。」）→ 直接删除，让下一段实景/动作直接开篇；
    2. 报时+纯地点独行（如「周日傍晚六点十分，平安巷筒子楼四零一室。」）→ 去时间，若下段已提该地点则删标头，否则将地点自然并入下段段首；
    3. 报时+完整叙事句（如「凌晨两点三十五分，夜风潮湿而阴冷……」）→ 仅剥离句首报时前缀，保留完整叙事句。
    """
    text = raw_text.replace("\r\n", "\n")
    end_state_tail = ""
    m_es = END_STATE_BLOCK_RE.search(text)
    if m_es:
        end_state_tail = m_es.group(0)
        text = text[:m_es.start()]

    lines = text.split("\n")
    p1_idx = None
    for i, ln in enumerate(lines):
        s = ln.strip()
        if not s or (i == 0 and s.startswith("#")) or s.startswith("<!--"):
            continue
        p1_idx = i
        break
    if p1_idx is None:
        return raw_text, {"changed": False, "mode": "none"}

    p1 = lines[p1_idx].strip()
    m = TIME_OPENING_PREFIX_RE.match(p1)
    if not m:
        return raw_text, {"changed": False, "mode": "none"}

    rest = p1[m.end():].lstrip("，,、 \t")
    # Locate next non-empty paragraph index
    p2_idx = None
    for j in range(p1_idx + 1, len(lines)):
        if lines[j].strip() and not lines[j].strip().startswith("<!--"):
            p2_idx = j
            break

    mode = "strip_prefix"
    if not rest or rest in ("。", "！", "？"):
        # Case 1: pure clock header line -> remove line
        mode = "drop_clock_header"
        lines.pop(p1_idx)
    elif _is_pure_location_phrase(rest) and p2_idx is not None:
        loc = rest.rstrip("。！？").strip()
        p2 = lines[p2_idx].strip()
        # Check if P2 already mentions a core 3+ char location token from loc
        loc_tokens = [tok for tok in re.split(r"[，,、·\s（）()【】的之]+", loc) if len(tok) >= 3]
        already_in_p2 = any(tok in p2[:50] for tok in loc_tokens)
        if already_in_p2 or p2.startswith(("“", "「", "【")):
            mode = "drop_redundant_loc_header"
            lines.pop(p1_idx)
        else:
            mode = "merge_loc_into_p2"
            lines[p2_idx] = f"{loc}，{p2}"
            lines.pop(p1_idx)
    else:
        # Case 3: time prefix + full narrative clause -> keep narrative clause
        mode = "strip_time_prefix"
        lines[p1_idx] = rest

    cleaned = "\n".join(lines)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip("\n") + "\n"
    if end_state_tail:
        cleaned = cleaned.rstrip("\n") + "\n" + end_state_tail.lstrip("\n")
    return cleaned, {"changed": cleaned != raw_text.replace("\r\n", "\n"), "mode": mode, "before": p1[:60], "after": (lines[p1_idx].strip()[:60] if p1_idx < len(lines) and lines[p1_idx].strip() else (lines[p1_idx + 1].strip()[:60] if p1_idx + 1 < len(lines) else ""))}
