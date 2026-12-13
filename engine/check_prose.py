# -*- coding: utf-8 -*-
"""Novel Forge 正文基础自检门（零模型额度，100% 配置驱动）。

修复原版致命漏洞：禁用词命中现在严格触发非零退出码 (exit 2)，杜绝门控漏网。
检查项：标题行、字数参考（不硬凑，仅提示）、对白占比、句长分布、禁用词（零命中门控）、章末钩子落位（末三段）。
"""
import argparse
import io
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_loader import load_config  # noqa: E402
import prose_guards  # noqa: E402

DIALOG = prose_guards.DIALOG_RE  # 对白统计统一口径（弯+直引号都计，与 style_profiler 等共用同一正则）
DIALOG_SEG = re.compile(r'“([^”]{1,400})”|"([^"]{1,400})"|「([^」]{1,400})」')
SENT = re.compile(r"[^。！？…；]*[。！？…；]")
VALID_END_PUNCT = "。！？…”』」.!?"
DRAFT_PLACEHOLDER_RE = re.compile(
    r"(?<![A-Za-z])(?:TODO|TBD|FIXME)(?![A-Za-z])"
    r"|待补(?:充|完|写|全)?"
    r"|【\s*(?:此处(?:补充|省略|略|待补|插入|展开)|待补(?:充)?|TODO|TBD|占位|草稿)[^】]{0,20}】"
    r"|\[\s*(?:此处(?:补充|省略|待补)|TODO|TBD)[^\]]{0,20}\]"
    r"|[（(]\s*(?:本章完|全文完|未完待续|待续|此处省略|字数[：:统计]|共\s*\d+\s*字|PS[：:]|作者有话说)[^）)]{0,30}[）)]?"
    r"|(?:^|\s)(?:字数统计|本章字数|正文共计|以下为正文|以上为正文|注[：:]本[章段]|AI\s*生成|作为\s*AI)",
    re.IGNORECASE,
)
_HOOK_SPLIT_RE = re.compile(r"[，。！？；：、（）()【】《》“”「」『』—…\-\s]+")
_HOOK_STOP_CHARS = set("的了是在有和与这那他她它我你一不也都很就才又还着过把被让给向从到对为以而但")


def _seg_inner(m):
    return m.group(1) if m.group(1) is not None else (m.group(2) if m.group(2) is not None else m.group(3))


def _is_full_dialogue_seg(inner: str) -> bool:
    """区分完整对话与行内短强调引号：≤6 字且不含句读标点的短引号（如“某某”）不计入对话粘连。"""
    s = re.sub(r"\s+", "", inner or "")
    if not s:
        return False
    if len(s) <= 6 and not re.search(r"[。！？…?!，；]", s):
        return False
    return True


def _match_hook(hook: str, tail: str) -> bool:
    """章末钩子匹配：兼容前 10 字字面命中、核心短语命中与关键词 2-gram 重叠率判定，避免字面死锁。"""
    hook_no_ws = re.sub(r"\s+", "", hook or "")
    tail_no_ws = re.sub(r"\s+", "", tail or "")
    if not hook_no_ws or not tail_no_ws:
        return False
    if hook_no_ws[:10] in tail_no_ws:
        return True
    tail_clean = _HOOK_SPLIT_RE.sub("", tail_no_ws)
    phrases = [p for p in _HOOK_SPLIT_RE.split(hook_no_ws) if len(p) >= 4]
    if any(p in tail_clean for p in phrases):
        return True
    hook_clean = _HOOK_SPLIT_RE.sub("", hook_no_ws)
    if len(hook_clean) < 4:
        return hook_clean in tail_clean
    content = "".join(ch for ch in hook_clean if ch not in _HOOK_STOP_CHARS)
    if len(content) < 4:
        content = hook_clean
    bigrams = list(dict.fromkeys(content[i:i + 2] for i in range(len(content) - 1)))
    if len(bigrams) < 3:
        return content in tail_clean
    hits = sum(1 for bg in bigrams if bg in tail_clean)
    return (hits / len(bigrams)) >= 0.40
SPEAKER_SWITCH_RE = re.compile(r"(?:道|说|问|答|回|笑|冷哼|喝|喊|接话|插嘴|反问|打断|开口|低声|沉声|冷声)")
SAME_SPEAKER_CONT_RE = re.compile(r"(?:又道|接着说|接着道|继续道|继续说|补充道|顿了顿|话锋一转)")
SLOW_SCENERY_OPEN_RE = re.compile(
    r"^(?:清晨|朝阳|夕阳|残阳|夜幕|暮色|阳光|月光|微风|晚风|寒风|秋风|细雨|大雨|大雪|乌云|天空|天色|窗外|远处|山间|林间|午后|黄昏)"
)
OPENING_ACTION_RE = re.compile(
    r"(?:说道|沉声道|低声道|冷声道|轻声道|笑道|问道|答道|开口|推开|推门|拉开|抓住|拔出|站起|坐下|盯着|看向|抬头|低头|抬手|伸手|敲门|拍案|冲进|跑向|转身|睁开|握紧|递过|翻开|听见|皱眉|起身|迈步|举起|按住|掀开|合上|冷笑|冷哼|走入|走进|走出)"
)
DEFAULT_AI_CLICHES = [
    "空气仿佛凝固", "空气瞬间凝固", "空气陡然凝固",
    "嘴角勾起一抹", "唇角勾起一抹", "嘴角扬起一抹",
    "眼中闪过一丝", "眸中闪过一丝", "眼底闪过一丝",
    "倒吸一口凉气", "倒抽一口冷气",
    "令人不寒而栗", "脊背发凉", "如坠冰窟",
    "浑身一震", "瞳孔骤缩", "瞳孔猛地一缩",
    "心脏仿佛漏跳了一拍", "一时间竟无言以对",
    "宛如一尊雕塑", "宛如一头择人而噬",
    "心中掀起惊涛骇浪", "掀起轩然大波",
]
DEFAULT_FLAT_ENDINGS = [
    "一夜无话", "沉沉睡去", "各自散去", "暂且不表",
    "一切归于平静", "恢复了往日的平静", "进入了梦乡", "且听下回分解",
]


def check_file(path, banned, hook, cfg, min_c, max_c, enforce_chars=True, min_dialog_pct=None, enforce_dialog=None, enforce_webnovel=True):
    text = io.open(path, encoding="utf-8").read().replace("\r\n", "\n")
    # 先剥离章末 END_STATE 终态块，避免作者回执行被计入字数/对白/禁词等门禁统计
    lines = prose_guards.strip_end_state_lines(text.split("\n"))
    title = next((l for l in lines if l.startswith("# ")), "")
    # 正文完整性硬门：扫描 HTML 注释标记（行内与跨行）及草稿占位符/AI 元话语
    html_comment_hits = []
    placeholder_hits = []
    for idx, raw_ln in enumerate(lines, 1):
        if "<!--" in raw_ln or "-->" in raw_ln:
            html_comment_hits.append((idx, raw_ln.strip()[:50]))
        pm = DRAFT_PLACEHOLDER_RE.search(raw_ln)
        if pm:
            placeholder_hits.append((idx, pm.group(0).strip(), raw_ln.strip()[:50]))

    para_items = [
        (idx, l.strip())
        for idx, l in enumerate(lines, 1)
        if l.strip() and not l.strip().startswith("#") and not l.strip().startswith("<!--")
    ]
    paras = [p for _, p in para_items]
    truncated_ending = None
    if para_items:
        last_ln, last_p = para_items[-1]
        last_r = last_p.rstrip()
        if last_r and last_r[-1] not in VALID_END_PUNCT:
            truncated_ending = (last_ln, last_r[-24:])
    body = "\n".join(paras)
    chars = len(re.sub(r"\s", "", body))
    dlg = sum(len(m) for m in DIALOG.findall(body))
    dialog_pct = round((100.0 * dlg / chars) if chars else 0.0, 1)
    style = (cfg.style if (cfg and getattr(cfg, "style", None)) else {}) or {}
    met = style.get("metrics") or {}
    if min_dialog_pct is None:
        raw_dmin = style.get("prose_dialog_pct_min")
        if raw_dmin is None:
            raw_dmin = met.get("dialog_pct_min", 20.0)
        min_dialog_pct = float(raw_dmin)
    else:
        min_dialog_pct = float(min_dialog_pct)
    if enforce_dialog is None:
        enforce_dialog = bool(style.get("enforce_prose_dialog_pct", True))

    # 起点/番茄手机端完读率 6 项 0-Token 规则参数
    max_para_c = int(style.get("prose_max_para_chars", met.get("max_para_chars", 220)))
    enforce_max_para = enforce_webnovel and bool(style.get("enforce_prose_max_para", True))
    enforce_no_merge = enforce_webnovel and bool(style.get("enforce_dialogue_no_merge", True))
    max_no_dlg_run = int(style.get("prose_max_no_dialog_run_chars", 650))
    enforce_no_dlg_run = enforce_webnovel and bool(style.get("enforce_no_dialog_run", True))
    ai_cliche_max = int(style.get("prose_ai_cliche_max_hits", 2))
    enforce_ai_cliche = enforce_webnovel and bool(style.get("enforce_ai_cliche_gate", True))
    ai_cliches = list(style.get("prose_ai_cliches") if style.get("prose_ai_cliches") is not None else DEFAULT_AI_CLICHES)
    ending_max_c = int(style.get("prose_ending_max_chars", 150))
    enforce_ending = enforce_webnovel and bool(style.get("enforce_ending_hook_style", True))
    flat_endings = list(style.get("prose_flat_endings") if style.get("prose_flat_endings") is not None else DEFAULT_FLAT_ENDINGS)
    enforce_opening = enforce_webnovel and bool(style.get("enforce_opening_anti_slow", True))

    # 1) 单段防文字墙 + 2) 对话不粘连 + 3) 连续无对白防灌水 + 4) AI 套话密度
    long_paras = []
    merged_dialog_hits = []
    no_dialog_runs = []
    ai_cliche_hits = []
    cur_run_chars = 0
    cur_run_start = 0
    cur_run_end = 0
    cur_run_paras = 0

    for ln, p in para_items:
        p_clean = re.sub(r"\s", "", p)
        plen = len(p_clean)
        if max_para_c > 0 and plen > max_para_c:
            long_paras.append((ln, plen, p[:32]))

        d_matches = [m for m in DIALOG_SEG.finditer(p) if _is_full_dialogue_seg(_seg_inner(m))]
        if len(d_matches) >= 3:
            merged_dialog_hits.append((ln, len(d_matches), p[:40]))
        elif len(d_matches) == 2:
            m0, m1 = d_matches[0], d_matches[1]
            between = p[m0.end():m1.start()]
            if (
                len(_seg_inner(m0)) >= 4
                and len(_seg_inner(m1)) >= 4
                and SPEAKER_SWITCH_RE.search(between)
                and not SAME_SPEAKER_CONT_RE.search(between)
            ):
                merged_dialog_hits.append((ln, 2, p[:40]))

        if d_matches:
            if max_no_dlg_run > 0 and cur_run_chars > max_no_dlg_run:
                no_dialog_runs.append((cur_run_start, cur_run_end, cur_run_chars, cur_run_paras))
            cur_run_chars = 0
            cur_run_start = 0
            cur_run_end = 0
            cur_run_paras = 0
        else:
            if cur_run_chars == 0:
                cur_run_start = ln
            cur_run_end = ln
            cur_run_chars += plen
            cur_run_paras += 1

        for cl in ai_cliches:
            if cl and cl in p:
                ai_cliche_hits.append((ln, cl, p[:42]))

    if max_no_dlg_run > 0 and cur_run_chars > max_no_dlg_run:
        no_dialog_runs.append((cur_run_start, cur_run_end, cur_run_chars, cur_run_paras))

    # 5) 章末短句断章与禁泄气收尾
    ending_too_long = None
    flat_ending_hits = []
    if para_items:
        last_ln, last_p = para_items[-1]
        last_len = len(re.sub(r"\s", "", last_p))
        if ending_max_c > 0 and last_len > ending_max_c:
            ending_too_long = (last_ln, last_len, last_p[:36])
        for ln, p in para_items[-2:]:
            for fe in flat_endings:
                if fe and fe in p:
                    flat_ending_hits.append((ln, fe, p[:40]))

    # 6) 章首黄金 150 字反慢热（纯天气/风景起手且前 2 段无对白无人物动作）
    slow_opening = None
    if len(para_items) >= 2:
        first_ln, first_p = para_items[0]
        open2 = "\n".join(p for _, p in para_items[:2])
        if (
            SLOW_SCENERY_OPEN_RE.search(first_p)
            and not DIALOG_SEG.search(open2)
            and not OPENING_ACTION_RE.search(open2)
        ):
            slow_opening = (first_ln, first_p[:40])
    sents = [s for s in (x.strip() for x in SENT.findall(body)) if s]
    lens = [len(re.sub(r"\s", "", s)) for s in sents]
    warn_len = int(cfg.style.get("max_prose_sentence_warn", 40))
    alert_len = int(cfg.style.get("max_prose_sentence_alert", 60))
    long_sentences = [(i, n) for i, n in enumerate(lens) if n > alert_len]
    over_warn = sum(1 for n in lens if n > warn_len)
    hits = []
    for i, l in enumerate(lines, 1):
        for w in banned:
            if w and w in l:
                hits.append((i, w, l.strip()[:50]))
    hook_ok = None
    hook_core = ""
    hook_banned_conflict = []
    if hook:
        hook_core = re.sub(r"\s", "", hook)[:10]
        hook_banned_conflict = [w for w in banned if w and w in hook_core]
        tail = re.sub(r"\s", "", "".join(paras[-3:]))
        hook_ok = True if hook_banned_conflict else _match_hook(hook, tail)
    md_hits = prose_guards.detect_markdown_leakage(lines) if bool(cfg.style.get("forbid_prose_markdown", True)) else []
    errors = []
    if not title:
        errors.append("缺标题行（# 第 N 章 章名）")
    if enforce_chars:
        if min_c > 0 and chars < min_c:
            errors.append("字数不足：%d < 固定下限 %d" % (chars, min_c))
        elif max_c > 0 and chars > max_c:
            errors.append("字数超限：%d > 固定上限 %d" % (chars, max_c))
    if enforce_dialog and min_dialog_pct > 0 and chars > 0 and dialog_pct < min_dialog_pct:
        errors.append("对白比例不足：%.1f%% < 硬下限 %.1f%%（请补充人物对话推进冲突与互动）" % (dialog_pct, min_dialog_pct))
    if enforce_max_para and long_paras:
        sample = "、".join("L%d(%d字)" % (ln, n) for ln, n, _ in long_paras[:5])
        errors.append("单段超长文字墙 %d 处（硬上限 %d 字，请拆分短段适配手机阅读）：%s" % (len(long_paras), max_para_c, sample))
    if enforce_no_merge and merged_dialog_hits:
        sample = "、".join("L%d(%d组)" % (ln, cnt) for ln, cnt, _ in merged_dialog_hits[:5])
        errors.append("对话粘连 %d 处（请按“一话一段”拆行，适配本章说/段评）：%s" % (len(merged_dialog_hits), sample))
    if enforce_no_dlg_run and no_dialog_runs:
        sample = "、".join("L%d-L%d(%d字/%d段)" % (s, e, n, pc) for s, e, n, pc in no_dialog_runs[:4])
        errors.append("连续叙述无对白超限 %d 处（硬上限 %d 字，防干讲设定）：%s" % (len(no_dialog_runs), max_no_dlg_run, sample))
    if enforce_ai_cliche and len(ai_cliche_hits) > ai_cliche_max:
        sample = "、".join("L%d「%s」" % (ln, w) for ln, w, _ in ai_cliche_hits[:5])
        errors.append("AI 套话过密：命中 %d 处 > 上限 %d 处（%s，请改用具体动作与感官）" % (len(ai_cliche_hits), ai_cliche_max, sample))
    if enforce_ending and ending_too_long:
        errors.append("章末收尾段过长：L%d(%d字 > 硬上限 %d 字，请用短句干脆断章留钩)" % (ending_too_long[0], ending_too_long[1], ending_max_c))
    if enforce_ending and flat_ending_hits:
        sample = "、".join("L%d「%s」" % (ln, w) for ln, w, _ in flat_ending_hits[:3])
        errors.append("章末命中泄气收尾词：%s（请改为悬念/冲突/期待感断章）" % sample)
    if enforce_opening and slow_opening:
        errors.append("章首慢热开篇（L%d）：纯景物/天气起手且前 2 段无对白与人物动作，请直接从事件或行动切入" % slow_opening[0])
    if hits:
        errors.append("禁用词命中 %d 处" % len(hits))
    if md_hits:
        errors.append("正文含 Markdown 排版语法 %d 处（请清除 **/`/>/列表/分隔线/表格）" % len(md_hits))
    if html_comment_hits:
        sample = "、".join("L%d" % ln for ln, _ in html_comment_hits[:5])
        errors.append("正文含 HTML 注释标记 %d 处（禁止出现 <!-- 或 -->）：%s" % (len(html_comment_hits), sample))
    if placeholder_hits:
        sample = "、".join("L%d「%s」" % (ln, w) for ln, w, _ in placeholder_hits[:5])
        errors.append("正文含草稿占位符/AI元话语 %d 处（%s）" % (len(placeholder_hits), sample))
    if truncated_ending:
        errors.append("正文末段未以合法终结标点收尾（L%d，疑截断半截章）：「…%s」" % (truncated_ending[0], truncated_ending[1]))
    if hook and not hook_ok:
        errors.append("最后三段未命中章末钩子核心内容「%s」" % hook_core)
    return dict(
        path=str(path),
        title=title[2:] if title else "",
        chars=chars,
        paras=len(paras),
        dialog_pct=dialog_pct,
        min_dialog_pct=min_dialog_pct,
        max_para_chars_limit=max_para_c,
        long_paras=long_paras[:10],
        merged_dialog_hits=merged_dialog_hits[:10],
        no_dialog_runs=no_dialog_runs[:10],
        ai_cliche_hits=ai_cliche_hits[:20],
        ending_too_long=ending_too_long,
        flat_ending_hits=flat_ending_hits[:5],
        slow_opening=slow_opening,
        truncated_ending=truncated_ending,
        placeholder_hits=placeholder_hits[:20],
        html_comment_hits=html_comment_hits[:20],
        avg_para=round((float(chars) / len(paras)) if paras else 0.0, 1),
        short_para_pct=round((100.0 * sum(1 for q in paras if len(re.sub(r"\s", "", q)) <= 15) / len(paras)) if paras else 0.0, 1),
        sent_count=len(lens),
        avg_sent=(sum(lens) // len(lens)) if lens else 0,
        max_sent=max(lens) if lens else 0,
        over_warn=over_warn,
        long_sentences=long_sentences[:10],
        banned_hits=hits[:40],
        md_hits=md_hits[:40],
        hook_ok=hook_ok,
        hook_core=hook_core,
        errors=errors,
        ok=len(errors) == 0,
        min_chars=min_c,
        max_chars=max_c,
    )


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Novel Forge 正文基础自检门")
    ap.add_argument("files", nargs="+")
    ap.add_argument("--project", default=None)
    ap.add_argument("--words", help="附加禁用词文件（每行一词，支持 # 注释）")
    ap.add_argument("--hook", help="章末钩子原句")
    ap.add_argument("--min", type=int, default=None)
    ap.add_argument("--max", type=int, default=None)
    ap.add_argument("--min-dialog", type=float, default=None, help="单章对白占比下限百分比（默认取配置 prose_dialog_pct_min=20）")
    ap.add_argument("--no-char-gate", action="store_true", help="将字数超界降级为仅提示，不阻塞退出码")
    ap.add_argument("--no-dialog-gate", action="store_true", help="将对白比例不足降级为仅提示，不阻塞退出码")
    ap.add_argument("--no-webnovel-gates", action="store_true", help="将起点/番茄 6 项手机端节奏与防 AI 味硬门降级为仅提示")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    cfg = load_config(a.project)
    min_c = a.min if a.min is not None else int(cfg.style.get("prose_chars_min", 2000))
    max_c = a.max if a.max is not None else int(cfg.style.get("prose_chars_max", 8000))
    enforce_chars = (not a.no_char_gate) and bool(cfg.style.get("enforce_prose_chars", True))
    met = cfg.style.get("metrics") or {}
    min_dialog = a.min_dialog if a.min_dialog is not None else float(cfg.style.get("prose_dialog_pct_min", met.get("dialog_pct_min", 20.0)))
    enforce_dialog = (not a.no_dialog_gate) and bool(cfg.style.get("enforce_prose_dialog_pct", True))
    enforce_webnovel = not a.no_webnovel_gates
    banned = list(cfg.style.get("outline_banned") or []) + list(cfg.style.get("prose_banned") or [])
    words_file = Path(a.words) if a.words else cfg.path("banned_words")
    if words_file.exists():
        for line in io.open(words_file, encoding="utf-8"):
            w = line.split("#", 1)[0].strip()
            if w:
                banned.append(w)
    banned = list(dict.fromkeys(banned))

    effective_hook = a.hook
    hook_ignored = False
    if a.hook and len(a.files) > 1:
        effective_hook = None
        hook_ignored = True
        if not a.json:
            print("提示：批量检查 %d 个文件时已忽略单一 --hook 参数（请逐章单独校验钩子）" % len(a.files), file=sys.stderr)

    results = [
        check_file(
            p, banned, effective_hook, cfg, min_c, max_c,
            enforce_chars=enforce_chars,
            min_dialog_pct=min_dialog,
            enforce_dialog=enforce_dialog,
            enforce_webnovel=enforce_webnovel,
        )
        for p in a.files
    ]
    any_bad = any(not r["ok"] for r in results)

    if a.json:
        payload = {"ok": not any_bad, "results": results}
        if hook_ignored:
            payload["hook_ignored"] = True
        print(json.dumps(payload, ensure_ascii=False, indent=1))
        sys.exit(2 if any_bad else 0)

    for r in results:
        print("文件：%s" % r["path"])
        print("  标题：%s" % (r["title"] or "（缺标题行）"))
        tip = ""
        if r["chars"] < min_c:
            tip = " ←低于参考下限（不硬凑，如实报缺口）"
        elif r["chars"] > max_c:
            tip = " ←高于参考上限（检查是否注水）"
        dlg_tip = " ←低于对白硬下限(%.0f%%)" % r["min_dialog_pct"] if (enforce_dialog and r["min_dialog_pct"] > 0 and r["dialog_pct"] < r["min_dialog_pct"]) else ""
        print("  字数：%d（参考 %d—%d）%s｜段落：%d｜对白：%.1f%%%s｜段均 %.0f 字｜≤15 字短段 %.0f%%" % (
            r["chars"], min_c, max_c, tip, r["paras"], r["dialog_pct"], dlg_tip, r["avg_para"], r["short_para_pct"]))
        if r["sent_count"]:
            print("  句子：%d 句｜均 %d 字｜最长 %d 字｜超限提示 %d 句｜超长自查 %d 句" % (
                r["sent_count"], r["avg_sent"], r["max_sent"], r["over_warn"], len(r["long_sentences"])))
        if r["banned_hits"]:
            print("  禁用词命中：%d 处（不通过）" % len(r["banned_hits"]))
            for ln, w, snip in r["banned_hits"][:20]:
                print("    L%d 「%s」：%s" % (ln, w, snip))
        else:
            print("  禁用词：零命中")
        if effective_hook:
            print("  章末钩子：%s" % ("最后三段内已落位" if r["hook_ok"] else "← 末三段未命中核心内容「%s」" % r["hook_core"]))
    sys.exit(2 if any_bad else 0)


if __name__ == "__main__":
    main()
