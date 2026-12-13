# -*- coding: utf-8 -*-
"""Novel Forge 0-Token 扩展机械门、带行号定向修复与终态回执模块（100% 配置驱动）。

功能：
1. dead_guards: 死亡角色复活硬锁（超过 dead_after 章号且与动作动词同现、非追忆语境即拦截）
2. voice_rules: 角色声纹机械锁（禁用自称/词、单句对话最大汉字数）
3. custom_regex_guards: 纪年/年龄算术错、提前剧透词等按章号区间的正则探针
4. build_numbered_repair_context: 从报错提取行号，生成带 L001: 行号的最小修复上下文
5. save_end_state / load_prev_end_state / strip_end_state_from_file: 零成本跨章终态快照
"""
import hashlib
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

from file_lock import FileLock  # noqa: E402

DEFAULT_ACT_VERBS = re.compile(
    r"(?:冷笑|笑道|沉声道|怒喝|喝道|起身|抬手|走来|走出|上前|拱手|拍案|踏步|"
    r"开口道|低声道|哈哈大笑|传音|挥手|冷哼|大笑|迈步|说道|答道|问道|喝问|"
    r"转身|点头|摇头|叹道|皱眉|站起|坐下|伸手|举起|递过|拔出|冲上前)"
)

# 死亡锁的豁免按「每一处表层名」单独判定，不再看整行前缀里有没有排除词：
# 行前缀出现排除词就整行豁免，会放行「他死死盯着林惊鸿，林惊鸿抬手一掌拍出」「满身杀气的林惊鸿走上前来」
# ——死者就在句中行动，却因为别的词里带 死/杀 被当成追忆；反过来「林惊鸿的墓碑前，他伸手拂去落叶」
# 又因为名字后面没有排除词而被误报。现在一处名字只在下列语境才算「不是在写活」：
#   ① 身后指称紧随名字（4 字窗口）：已死 / 的牌位 / 死后 / 当年 / 曾说……见 DEFAULT_EXCLUDE_DEAD_WINDOW；
#   ② 同一分句里名字紧跟提及动词做宾语：提起林惊鸿、说起已故的林惊鸿（「提起长剑，林惊鸿冷笑一声」不算）；
#   ③ 同一句里名字之前有追忆引导（想起 / 记得 / 回忆 / 梦见，只管到它后面第一处名字）或时间标记（当年 / 曾经 / 那一幕）。
# 都不满足时，名字之后到句末出现活人动作词即告警；动作词只出现在名字之前的（死者只是宾语）不算。
DEFAULT_EXCLUDE_DEAD_MENTION = re.compile(r"(?:念及|提起|谈起|说起|提到|谈及)[^，,。！？；：、”」]{0,8}$")
DEFAULT_EXCLUDE_DEAD_MEMORY = re.compile(r"(?:想起|想到|记得|记起|忆起|回想|回忆|追忆|梦见|梦回|脑海中)")
DEFAULT_EXCLUDE_DEAD_TIME = re.compile(r"(?:当年|昔年|往昔|昔日|曾经|旧事|那一幕|那些年|那时候|那时)")
_DEAD_SENT_SEPS = "。！？…\n"
_DEAD_CLAUSE_SEPS = "，,。！？；：、…”』」）)"

# 死亡断言/祭奠指称：仅当紧随角色名后 4 字窗口内出现时豁免（如「林惊鸿已死」「林惊鸿的牌位」「林惊鸿生前旧部」）。
# 刻意不收 死死|杀气|该死|斩杀|击杀|杀死 等活人动作/情绪词——紧随名字出现时不豁免，避免复活锁漏报。
DEFAULT_EXCLUDE_DEAD_WINDOW = re.compile(
    r"(?:已死|死了|死亡|身亡|已故|故去|离世|逝去|逝世|陨落|坐化|阵亡|战殁|殉职|殉难|殒命|毙命|归天|仙逝|"
    r"病逝|战死|溺亡|横死|暴毙|惨死|遇害|遇刺|被杀|葬身|生前|"
    r"遗言|遗物|遗愿|遗像|遗体|遗骸|牌位|灵位|灵柩|灵前|尸骨|尸体|尸身|骨灰|之墓|墓前|坟前|"
    r"死后|之死|当年|昔年|往昔|昔日|(?<![不未竟从何似好])曾|灵堂|墓碑|墓地|坟墓|坟头|尸首|遗骨|忌日|画像|塑像|名字|留下的?)"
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
    # 死亡锁按「同一角色的全部表层名」匹配：名单里写本名或别名都行，其余别名取自 names.aliases
    # （复制一份再改，不回写 cfg.data 里的原条目）
    aliases_cfg = {
        str(k).strip(): str(v).strip()
        for k, v in ((((getattr(cfg, "names", None) or {}).get("aliases")) or {}).items())
        if str(k).strip() and str(v).strip()
    }
    merged["dead_guards"] = [dict(dg) if isinstance(dg, dict) else dg for dg in merged["dead_guards"]]
    for dg in merged["dead_guards"]:
        if isinstance(dg, dict):
            _expand_dead_aliases(dg, aliases_cfg)
    return merged


def _expand_dead_aliases(dg: dict, aliases_cfg: dict):
    """给死亡守卫补全表层名：本名、它在 names.aliases 里的规范名 / 别名、以及条目自带的 aliases。"""
    name = str(dg.get("name") or "").strip()
    canon = aliases_cfg.get(name, name)
    surfaces = {name, canon}
    surfaces |= {str(a).strip() for a in (dg.get("aliases") or [])}
    surfaces |= {al for al, full in aliases_cfg.items() if full == canon}
    surfaces.discard("")
    dg["aliases"] = sorted(surfaces)


def _dead_name_quiet(ln: str, a: int, b: int, spans, act_re) -> bool:
    """行内 [a, b) 这一处死者表层名是否「不在行动」（语境判定见 DEFAULT_EXCLUDE_DEAD_WINDOW 上方说明）。"""
    if DEFAULT_EXCLUDE_DEAD_WINDOW.search(ln[b:b + 4]):
        return True
    sent_start = max(ln.rfind(sep, 0, a) for sep in _DEAD_SENT_SEPS) + 1
    clause_start = max(ln.rfind(sep, 0, a) for sep in _DEAD_CLAUSE_SEPS) + 1
    if DEFAULT_EXCLUDE_DEAD_MENTION.search(ln[clause_start:a]) or DEFAULT_EXCLUDE_DEAD_TIME.search(ln[sent_start:a]):
        return True
    leads = list(DEFAULT_EXCLUDE_DEAD_MEMORY.finditer(ln[sent_start:a]))
    if leads and not any(sent_start + leads[-1].end() <= c < a for c, _d in spans):
        return True  # 引导与这处名字之间没有别的表层名：这处名字就是被追忆的对象
    sent_end = min([i for i in (ln.find(sep, b) for sep in _DEAD_SENT_SEPS) if i >= 0] or [len(ln)])
    return not act_re.search(ln[b:sent_end])


def _dead_line_exempt(ln: str, surfaces, act_re) -> bool:
    """默认排除口径下整行是否豁免：死者的每一处表层名都不在行动（自定义 exclude_ctx 保持行内任意位置命中的旧行为）。"""
    spans = []
    for s in surfaces:
        start = 0
        while True:
            pos = ln.find(s, start)
            if pos < 0:
                break
            spans.append((pos, pos + len(s)))
            start = pos + len(s)
    for a, b in spans:
        if any(c < a and b < d for c, d in spans):
            continue  # 落在更长表层名内部的片段（本名落在别名「叶辰哥」里）不重复计
        if not _dead_name_quiet(ln, a, b, spans, act_re):
            return False
    return True


_VOICE_OBJ_PRE_RE = re.compile(
    r"(?:对着|盯着|看着|望着|瞪着|指着|拉着|扶着|冲着|朝着|向着|听见|听到|告诉|询问|质问|喝问|对|向|朝|冲|给|跟|替|把|被|让|问|听)\s*$"
)
_VOICE_PRE_SPEAK_END_RE = re.compile(
    r"(?:道|说|答|回|喝|吐出|冷声|低声|轻声|淡淡|开口|传音|问|应|喊|叫|嚷|骂|补|接|喃喃|低语|嘶声)[：:，,\s]*$|[：:]\s*$"
)
_VOICE_POST_SPEAK_RE = re.compile(
    r"(?:道|说|答|回|喝|问|应|开口|传音|喃喃|低语|嘶声|喊|叫|嚷|骂|补|接)"
)
_VOICE_HEAR_OTHER_RE = re.compile(r"[，,]\s*(?:听见|听到|只听|忽听|闻|便听)")


def _attributed_quotes(raw_ln: str, name_re, other_re) -> list:
    """提取行内归属目标角色的引号对白内容列表，避免把旁人台词误归到同现角色身上。"""
    quotes = list(DIALOG_RE.finditer(raw_ln))
    if not quotes:
        return []
    owned = []
    for i, qm in enumerate(quotes):
        prev_end = quotes[i - 1].end() if i > 0 else 0
        next_start = quotes[i + 1].start() if i + 1 < len(quotes) else len(raw_ln)
        pre_full = raw_ln[prev_end:qm.start()]
        last_sep = max((pre_full.rfind(c) for c in "。！？\n"), default=-1)
        pre = pre_full[last_sep + 1:] if last_sep >= 0 else pre_full

        matched = False
        name_hits = list(name_re.finditer(pre))
        if name_hits:
            nm = name_hits[-1]
            before_nm = pre[:nm.start()]
            tail = pre[nm.end():]
            if (
                not _VOICE_OBJ_PRE_RE.search(before_nm)
                and len(tail) <= 30
                and not _VOICE_HEAR_OTHER_RE.search(tail)
                and not (other_re and other_re.search(tail))
            ):
                matched = True

        if not matched and not _VOICE_PRE_SPEAK_END_RE.search(pre.strip()):
            post_full = raw_ln[qm.end():next_start]
            end_sep = min([p for p in (post_full.find(c) for c in "。！？\n") if p >= 0] or [len(post_full)])
            post = post_full[:end_sep].lstrip("，,、 \t")
            m_post = name_re.match(post)
            if m_post:
                post_tail = post[m_post.end():m_post.end() + 20]
                if _VOICE_POST_SPEAK_RE.search(post_tail) and not (other_re and other_re.search(post_tail)):
                    matched = True

        if matched:
            owned.append(qm.group(1))
    return owned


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
        # 死者以别名出场同样是写活：按本名 + 别名的全部表层名匹配（口径同 voice_rules 的 aliases）
        surfaces = [name] + [a for a in (dg.get("aliases") or []) if a and a != name]
        act_re = re.compile(dg["act_verbs"]) if dg.get("act_verbs") else DEFAULT_ACT_VERBS
        exc_custom = str(dg.get("exclude_ctx") or "").strip()
        exc_re = re.compile(exc_custom) if exc_custom else None
        for idx, raw_ln in enumerate(lines, 1):
            if idx == 1 and raw_ln.strip().startswith("#"):
                continue
            if not any(s in raw_ln for s in surfaces) or not act_re.search(raw_ln):
                continue
            if exc_re is not None:
                # 自定义排除词保持旧行为：行内任意位置命中即豁免
                if exc_re.search(raw_ln):
                    continue
            elif _dead_line_exempt(raw_ln, surfaces, act_re):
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
        name_re = re.compile(name_pat)
        quote_re = re.compile(
            rf"(?:^|[，。！？\s])(?:{name_pat}|他|她)[^。“”\n]{{0,22}}"
            r"(?:道|说|答|回|喝|吐出|冷声|低声|轻声|淡淡|开口|传音|问|应)[^“”\n]{0,6}“([^”]+)”"
        )

        for idx, raw_ln in enumerate(lines, 1):
            if idx == 1 and raw_ln.strip().startswith("#"):
                continue
            if not any(a in raw_ln for a in aliases):
                continue
            if forb_terms:
                has_quotes = bool(DIALOG_RE.search(raw_ln))
                if has_quotes:
                    owned_quotes = _attributed_quotes(raw_ln, name_re, other_re)
                    for term in forb_terms:
                        if any(term in q for q in owned_quotes):
                            issue_lines.add(idx)
                            issues.append(
                                f"L{idx:03d}: 声纹禁用词——「{name}」对白命中禁用词「{term}」：「{raw_ln.strip()[:48]}」"
                            )
                else:
                    if not (other_re and other_re.search(raw_ln)):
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


def _read_json_state(path: Path, what: str = "") -> tuple:
    """读状态 JSON，返回 (data, 主文件是否完好)。主文件损坏（半截 JSON / 手工改坏）时回退到 .bak 旧完好副本并告警，
    而不是把整卷记录当成空——当成空会让已过门的章全部回到「未完成」。"""
    for cand in (path, path.with_name(path.name + ".bak")):
        if not cand.exists():
            continue
        try:
            data = json.loads(cand.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            if cand != path:
                sys.stderr.write("[prose_guards][WARNING] %s主文件损坏，已从旧副本 %s 恢复（最近一次写入可能丢失）\n" % (what, cand.name))
            return data, cand == path
    return {}, False


def _update_json_state(path: Path, mutate, what: str = "") -> bool:
    """带跨进程写锁的「读-改-写」：mutate(data) 原地修改后原子落盘；主文件完好时先把旧副本轮转为 .bak。

    并行写同卷多章时各进程只改自己那章的条目；此前无锁的全量覆盖写会让后写者抹掉先写者的整份更新
    （含 drafted / warning 阻塞记录），非原子写还会在并发出错时留下半截 JSON。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(path.with_name(path.name + ".lock"), label=what):
        data, main_ok = _read_json_state(path, what)
        mutate(data)
        text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        tmp = path.with_name("%s.%d.tmp" % (path.name, os.getpid()))
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        if main_ok and path.exists():  # 主文件本身已损坏时不能拿它盖掉完好的 .bak
            try:
                shutil.copyfile(path, path.with_name(path.name + ".bak"))
            except OSError:
                pass
        for i in range(20):  # Windows 下目标被编辑器/杀软/同步客户端短暂占用时退避重试
            try:
                os.replace(tmp, path)
                return True
            except PermissionError:
                if i == 19:
                    raise
                time.sleep(0.05 * (i + 1))
    return False


def save_end_state(cfg, volume: int, chapter: int, end_state: str) -> bool:
    """将单章终态核对行保存到 work/volN/ctx/end_states.json（带跨进程写锁的读-改-写，见 _update_json_state）。"""
    txt = (end_state or "").strip()
    if not txt:
        return False

    def _put(d):
        d[str(int(chapter))] = txt

    return _update_json_state(end_states_path(cfg, volume), _put, "终态文件")


def load_prev_end_state(cfg, volume: int, chapter: int):
    """读取上一章终态记录（支持跨卷回查上一卷末章）。"""
    prev_loc = cfg.prev_chapter(volume, chapter)  # 连续编号跨卷书：卷首章的上一章在上一卷（终态也落在上一卷的文件里）
    if not prev_loc:
        return None, ""
    prev_v, prev_ch = prev_loc
    val = str(_read_json_state(end_states_path(cfg, prev_v), "终态文件")[0].get(str(prev_ch)) or "").strip()
    return (prev_ch, val) if val else (None, "")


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
    return _read_json_state(_status_path(cfg, volume), "章状态文件")[0]


def _file_sha256(path) -> str:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return ""


def save_chapter_status(cfg, volume: int, chapter: int, stage: str, gate_ok: bool, chars: int = 0, file_path=None):
    """持久化单章状态机（drafted / gate_passed / reviewed / warning），防断点续跑跳过残稿。

    带跨进程写锁的「读-改-写」：并行写同卷多章时只改本章条目，其余章的记录（含阻塞记录）原样保留。
    """
    p = _status_path(cfg, volume)
    mtime_ns = 0
    sha256 = ""
    if file_path and Path(file_path).exists():
        fp = Path(file_path)
        try:
            mtime_ns = fp.stat().st_mtime_ns
        except OSError:
            pass
        sha256 = _file_sha256(fp)
    rec = {
        "stage": str(stage),
        "gate_ok": bool(gate_ok),
        "chars": int(chars),
        "mtime_ns": mtime_ns,
        "sha256": sha256,
    }

    def _put(d):
        d[str(chapter)] = rec

    return _update_json_state(p, _put, "章状态文件")


def invalidate_chapter_status(cfg, volume: int, chapter: int, reason: str = "modified_externally") -> bool:
    """将指定章状态标记为过期（stage='stale', gate_ok=False），防止断点续跑跳过已改章。"""
    p = _status_path(cfg, volume)
    if not p.exists():
        return False
    changed = [False]

    def _invalidate(d):
        key = str(int(chapter))
        rec = d.get(key)
        if isinstance(rec, dict):
            rec = dict(rec)
            rec["stage"] = "stale"
            rec["gate_ok"] = False
            rec["sha256"] = ""
            if reason:
                rec["stale_reason"] = str(reason)
            d[key] = rec
            changed[0] = True

    _update_json_state(p, _invalidate, "章状态文件")
    return changed[0]


def is_chapter_completed(cfg, volume: int, chapter: int, prose_path, require_review: bool = True) -> bool:
    """仅当成品文件存在、状态机已确认过门（含审稿）且磁盘文件指纹未变更时返回 True；拒绝把中断残稿或改后未复验稿当已完成跳过。"""
    if not prose_path or not Path(prose_path).exists():
        return False
    rec = load_chapter_status(cfg, volume).get(str(chapter))
    if not isinstance(rec, dict) or not rec.get("gate_ok"):
        return False
    stage = rec.get("stage", "")
    if require_review:
        if stage != "reviewed":
            return False
    else:
        if stage not in ("gate_passed", "reviewed"):
            return False
    fp = Path(prose_path)
    recorded_sha = str(rec.get("sha256") or "").strip()
    if recorded_sha:
        cur_sha = _file_sha256(fp)
        if not cur_sha or cur_sha != recorded_sha:
            return False
    else:
        recorded_mtime = int(rec.get("mtime_ns") or 0)
        if recorded_mtime > 0:
            try:
                cur_mtime = fp.stat().st_mtime_ns
            except OSError:
                return False
            if cur_mtime != recorded_mtime:
                return False
    return True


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
    # 裸日期：年 / 年月 / 年月日（1352年3月20日，）、农历月日（三月初三，/ 三月二十，/ 腊月二十三，）、数字月日、裸日（二十日，）、ISO
    + r"(?:[〇零一二三四五六七八九十\d]{1,4}年(?:[〇零一二三四五六七八九十\d]{1,2}月(?:[〇零一二三四五六七八九十\d]{1,2}[日号])?)?"
    + r"|(?:正|腊|闰|冬)?[〇零一二三四五六七八九十\d]{1,2}月(?:初[一二三四五六七八九十]|十[一二三四五六七八九十]?|[一二三四五六七八九十]|二十[一二三四五六七八九十]?|廿[一二三四五六七八九十])[日号]?"
    + r"|[〇零一二三四五六七八九十\d]{1,2}日|\d{4}-\d{1,2}-\d{1,2})"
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
