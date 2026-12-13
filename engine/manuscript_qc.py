# -*- coding: utf-8 -*-
"""Novel Forge v2.2 完本全书 0-Token 质检扫雷、5万字 Map 切片器与提示词工厂（纯 Python stdlib）。

面向百万字—四百万字完本小说（既支持 novel-forge 项目结构，也支持独立单文件 .txt/.md 或散章目录），
实现「二八分层 + Map-Reduce」工业级完本质检底座：
1. 章节序列完整性（缺号/跳号/重号）与全书字数分布统计异常报警（中位数/均值/标准差 + 硬字数门）；
2. 基础排版与标点硬伤扩展扫描（书名号/圆括号/直角引号/弯双引号/弯单引号配对、半角标点混用、连续感叹/问号、制表符、多余空行）；
3. 人名/地名/专有名词形近漂移模糊检测（O(N) 通配符分桶 + 相邻字互换，毫秒级扫出如“许平生→许平声/许生平”）；
4. 单章高频口头禅与水词热力图（可配置观察词表 + 自适应单章统计突发检测，仅提示不僵硬阻塞）；
5. 微观质感 0-Token 探针（第三人称限知 POV 视角偏移初筛、Tell-Don't-Show 抽象情绪过度解释探针，精确 Lxxx 行号）；
6. 正文级人物“蒸发”与戏份衰减雷达（前期高频出场却在后 25% 彻底消失且无死亡记录的角色）；
7. 黄金 10% 精修队列自动遴选（黄金前 3 章 + 开篇前 30 章 + 各卷收尾高潮/张力峰值章 + 大结局后 20 章）与低密度灌水嫌疑雷达；
8. 5 万字章节边界确定性 Map 切片器（SHA-256 缓存断点续跑）与本作定制化三轮漏斗/四阶段质检提示词包导出。
"""
import argparse
import hashlib
import json
import math
import re
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_loader import ParamError, cn_to_num, expand_volume_spec, load_config, num_to_cn  # noqa: E402
from ctx_lib import Outline  # noqa: E402
import ctx_prose_review  # noqa: E402
import narrative_telemetry as nt  # noqa: E402
import prose_guards  # noqa: E402
import world_kernel as wk  # noqa: E402

CHAPTER_HEAD_RE = re.compile(
    r"^\s*(?:#{1,3}\s*)?(?:第\s*([〇零一二三四五六七八九十百千万两\d]+)\s*[章回节])(?:\s*[:：\-—._]?\s*(.*))?$"
)
VOL_HEAD_RE = re.compile(
    r"^\s*(?:#{1,2}\s*|={2,}\s*)?第\s*([〇零一二三四五六七八九十百\d]+)\s*卷(?:\s*[:：\-—]?\s*(.*?))?(?:\s*={2,})?$"
)
QUOTE_STRIP_RE = re.compile(r"“[^”\n]*”|「[^」\n]*」|『[^』\n]*』|\"[^\"\n]*\"")
# 章头判定（切分 / 平台导出核对共用）。真章标题短（≤40 字），单位字后通常跟分隔符（空白/冒号/破折号/点）或行尾。
CH_HEAD_MAX_LEN = 40
_CH_HEAD_SEP_RE = re.compile(r"^\s*(?:#{1,3}\s*)?第\s*[〇零一二三四五六七八九十百千万两\d]+\s*[章回节](?:[\s:：\-—._]|$)")
_CH_NARR_PUNCT = "，,。！？…；;、"
# 无分隔符粘写时，单位字后若紧跟这些字，几乎必是叙述（「第三章的内容」「第二回合的较量」「第三节课上」）
_CH_NARR_NEXT = set("的合课次内里所讲写说是有在被")


def looks_like_chapter_head(line: str, m, cur_no=None) -> bool:
    """被 CHAPTER_HEAD_RE / CH_LINE_RE 命中的行是否真是章头。

    只看「长度 ≤40 且不含句末标点」两头都错：带标点的真章名（「你是谁？」「反击！」「落幕。」）被并进上一章，
    而「第三节车厢挤满了人，他找不到座位。」这类叙述句又被切成假章。这里改看形态：
      - Markdown 标题行（# 开头）必是章头；
      - 单位字后紧跟分隔符或行尾（「第三章 风起」「第3章：落幕。」「第 1 章 你是谁？」）→ 章头；
      - 无分隔符的粘写（「第三章龙抬头」）只在全行没有任何句读、不像叙述开头、且章号正好顺延（或本卷首章）时才算章头。
    cur_no：当前所在章号（切分时为当前章，核对时为上一个章头）；None 表示尚无章头。
    """
    s = line.strip()
    if len(s) > CH_HEAD_MAX_LEN:
        return False
    if s.startswith("#"):
        return True
    if _CH_HEAD_SEP_RE.match(s):
        return True
    if any(c in s for c in _CH_NARR_PUNCT):
        return False
    tail = (m.group(2) or "").strip()
    if tail and tail[0] in _CH_NARR_NEXT:
        return False
    if cur_no is None:
        return True
    num = cn_to_num(m.group(1))
    return num is None or num == cur_no + 1
HALF_PUNCT_EXT_RE = re.compile(r"[\u4e00-\u9fff][,;:!?()]|[,;:!?()][\u4e00-\u9fff]")
SPAM_PUNCT_RE = re.compile(r"[！!]{2,}|[？?]{2,}|！？！|？！\?")
BLANK_RUN_RE = re.compile(r"\n{4,}")

INTERNAL_THOUGHT_RE = re.compile(
    r"(?:心想|暗道|心中暗忖|心里盘算|暗自思忖|内心一震|心头一沉|心中大骇|暗自冷笑|暗想|心底涌起|心里暗骂|心中暗惊|心下盘算|暗自琢磨)"
)
# 转述/回溯引导词：紧邻 POV 触发词前出现时，多为转述/回想他人旧话而非视角偏移（初筛降噪）
RETELL_LEAD_RE = re.compile(
    r"(?:转述|复述|转达|援引|引述|提到|说起|谈起|讲起|记得|想起|忆起|回想|回忆|追忆|道过|说过|讲过|提过|念过)"
)
TELL_EMOTION_RE = re.compile(
    r"(?:非常愤怒|十分紧张|感到很害怕|气氛很紧张|心中十分高兴|无比绝望|顿时大怒|不由大喜|"
    r"极其愤怒|很是得意|十分震惊|心里很慌|情绪非常激动|非常伤心|十分害怕|非常开心|感到十分愤怒|"
    r"心中无比愤怒|气氛十分压抑|内心十分纠结|心中充满愤怒|无比激动)"
)

# 姓名捕获组用惰性量词：贪婪时「白露说道」会被挖成「白露说」、「顾总笑道」被挖成「顾总笑」——
# 动词候选里有单字的「道 / 说」，三字优先会把「人名 + 动词首字」当成一个独立实体。
SPEAKER_MINE_RE = re.compile(
    r"(?:^|[，。！？；：、\n\s“「])([\u4e00-\u9fff]{2,3}?)(?:沉声|冷声|低声|轻声|淡淡|微微|缓缓|连忙|急忙|冷冷|默默|笑着|叹着)?"
    r"(?:说道|答道|问道|喝道|笑道|叹道|冷笑|道|说|点头|摇头|转身|起身|皱眉|开口|缓步|快步|大步|上前|退后|推开|伸手|抬手|站起|坐下|与|和|同)"
)
PARTNER_MINE_RE = re.compile(
    r"(?:与|和|同)([\u4e00-\u9fff]{2,3}?)(?:核对|商议|交谈|同行|交手|并肩|对坐|一起|站在|坐在|走在|来到|回到|前往|在|道|说|笑|叹|问|答)"
)
PARTICLE_IN_NAME_RE = re.compile(
    r"[的了着是有不这那们就都很太更最还要会能到把被让给向从为以而但却若如当于之其所与和同及或个些么呢吧啊吗呀哇哦哼唉]"
)

DEFAULT_TIC_WORDS = [
    "不由得", "微微一笑", "深吸一口气", "眼神一冷", "脸色一变",
    "此时此刻", "竟然", "忍不住", "不禁", "仿佛",
    "一丝", "淡淡道", "嘴角微扬", "瞳孔一缩", "空气仿佛凝固",
]

GENERIC_NON_NAMES = {
    "自己", "对方", "众人", "大家", "他们", "她们", "我们", "你们", "这人", "那人",
    "此人", "来人", "黑衣", "白衣", "青衣", "老人", "老者", "少年", "少女", "青年",
    "男子", "女子", "声音", "眼神", "目光", "眉头", "嘴角", "双手", "心里", "心中",
    "身形", "身影", "此时", "片刻", "随即", "随后", "忽然", "突然", "只是", "却是",
    "但是", "不过", "然而", "因为", "所以", "如果", "虽然", "什么", "怎么", "为什么",
    "没有", "不是", "已经", "还是", "或者", "可以", "应该", "必须", "知道", "觉得",
    "看见", "听到", "看着", "说着", "笑着", "问道", "答道", "抬头", "低头", "转头",
    "回头", "上前", "退后", "走出", "走进", "开口", "闭口", "心中", "内心", "脸上",
    "身上", "手中", "手里", "门口", "门外", "窗外", "身后", "身前", "身旁", "一旁",
    "一边", "一面", "一时", "一刻", "半晌", "良久", "顿时", "立刻", "马上", "连忙",
    "急忙", "缓缓", "轻轻", "慢慢", "静静", "冷冷", "淡淡", "微微", "默默", "悄悄",
    "接着", "然后", "于是", "因此", "而且", "并且", "甚至", "竟然", "居然", "果然",
    "似乎", "仿佛", "好像", "一样", "一般", "这样", "那样", "这里", "那里", "这个时候",
    "不知道", "不可能", "忍不住", "不由得", "深吸一", "吸一口", "一口气", "下一刻",
    "这一刻", "那一刻", "下一秒", "没想", "想到", "说话", "开口", "沉默", "叹气",
    "脸色", "神色", "表情", "语气", "话音", "脚步", "身影", "气息", "力量", "速度",
    "方向", "地方", "时候", "时间", "今天", "明天", "昨天", "今晚", "今夜", "次日",
    "清晨", "午后", "黄昏", "夜晚", "深夜", "黎明", "天色", "天空", "大地", "空气",
    "周围", "四周", "眼前", "面前", "背后", "头顶", "脚下", "心里", "脑海", "耳边",
    "鼻尖", "指尖", "掌心", "胸口", "肩头", "背影", "视线", "动作", "反应", "情绪",
    "记忆", "事情", "问题", "办法", "机会", "结果", "原因", "消息", "秘密", "真相",
    "决定", "计划", "目标", "任务", "条件", "代价", "风险", "危险", "安全", "和平",
}

COMMON_BIGRAM_STOP = GENERIC_NON_NAMES | {
    "一个", "两个", "三个", "几个", "一些", "一点", "一下", "一声", "一眼", "一步",
    "一次", "一切", "一直", "一起", "一边", "一面", "一身", "一手", "一心", "一口",
    "东西", "南北", "上下", "左右", "前后", "内外", "大小", "多少", "高低", "长短",
    "自己", "别人", "他人", "旁人", "外人", "熟人", "故人", "亲人", "敌人", "友人",
    "人们", "有人", "无人", "没人", "人人", "所有", "全部", "整个", "几乎", "完全",
    "根本", "其实", "确实", "的确", "当然", "自然", "肯定", "一定", "必然", "或许",
    "也许", "可能", "大概", "大约", "左右", "上下", "前后", "期间", "之内", "之外",
    "之中", "之上", "之下", "之前", "之后", "以后", "以前", "以来", "为止", "开始",
    "结束", "继续", "停止", "出现", "消失", "离开", "回来", "回去", "来到", "到达",
    "进入", "走出", "走向", "走来", "走去", "走过", "站起", "坐下", "躺下", "转身",
    "回头", "抬头", "低头", "伸手", "抬手", "挥手", "摆手", "握手", "放手", "松手",
    "眼神", "目光", "脸色", "神色", "神情", "表情", "声音", "语气", "话语", "笑容",
    "冷笑", "苦笑", "轻笑", "大笑", "微笑", "笑了", "说道", "问道", "答道", "说道",
    "看着", "盯着", "望着", "扫了", "看了", "听见", "听到", "听完", "明白", "理解",
    "相信", "怀疑", "担心", "害怕", "紧张", "愤怒", "高兴", "开心", "难过", "失望",
}


def _clean_body_lines(raw_text: str):
    cleaned = prose_guards.END_STATE_BLOCK_RE.sub("", raw_text.replace("\r\n", "\n"))
    raw_lines = cleaned.split("\n")
    body = [ln.strip() for ln in raw_lines if ln.strip() and not ln.strip().startswith(("#", ">", "<!--"))]
    return raw_lines, body


class _LazyBodyChapter(dict):
    """章节字典：`body` 不再常驻（每章省去第三份全文副本），按需由 body_paras join 惰性派生。

    兼容既有消费方的 `ch["body"]` / `ch.get("body")` / `"body" in ch` 访问；
    其余键（lines / body_paras / chars 等）行为与普通 dict 完全一致。
    注意：keys()/items() 不含 "body"，因此惰性键不会进入 JSON 序列化（现有产物从不序列化章节字典）。
    """
    __slots__ = ()

    def __getitem__(self, key):
        if key == "body":
            return "\n".join(self["body_paras"])
        return dict.__getitem__(self, key)

    def get(self, key, default=None):
        if key == "body":
            paras = dict.get(self, "body_paras")
            return "\n".join(paras) if paras is not None else default
        return dict.get(self, key, default)

    def __contains__(self, key):
        return key == "body" or dict.__contains__(self, key)


_PLATFORM_CJK_ALNUM_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf0-9A-Za-z]")


def _cjk_char_count(paras) -> int:
    return sum(len(re.sub(r"\s+", "", p)) for p in paras)


def _platform_cjk_alnum_count(text) -> int:
    """起点/番茄平台真实全勤字数口径：仅统计纯汉字 + 数字 + 英文字母，剔除全角/半角标点与空白。"""
    if not text:
        return 0
    if isinstance(text, str):
        return len(_PLATFORM_CJK_ALNUM_RE.findall(text))
    return sum(len(_PLATFORM_CJK_ALNUM_RE.findall(str(p))) for p in text)


def compute_manuscript_fingerprint(cfg, vol_list=None, chapters=None) -> dict:
    """0-Token 计算当前全书（或指定卷集合）正文的确定性 SHA-256 指纹，用于发布门控校验深度质检时效性。"""
    if chapters is None:
        vol_spec = ",".join(str(v) for v in vol_list) if vol_list else None
        loaded = load_manuscript_chapters(cfg, volumes=vol_spec)
        chapters = loaded.get("chapters") or []
    ordered = sorted(chapters, key=lambda c: (int(c.get("volume", 1)), int(c.get("chapter", 0)), str(c.get("file", ""))))
    h = hashlib.sha256()
    per_ch = []
    vols_seen = set()
    for c in ordered:
        v = int(c.get("volume", 1))
        ch = int(c.get("chapter", 0))
        vols_seen.add(v)
        body = str(c.get("body") or "").strip()
        ch_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]
        h.update(f"V{v}:C{ch}:{ch_hash}\n".encode("utf-8"))
        p_chars = int(c["platform_chars"]) if "platform_chars" in c else _platform_cjk_alnum_count(c.get("body_paras") or body)
        per_ch.append({"volume": v, "chapter": ch, "sha256_16": ch_hash, "chars": int(c.get("chars", 0)), "platform_chars": p_chars})
    return {
        "manuscript_sha256": h.hexdigest(),
        "volumes": sorted(vols_seen),
        "chapter_count": len(ordered),
        "per_chapter": per_ch,
    }


def _split_single_manuscript(path: Path) -> list:
    """将单文件全本 .txt / .md 按卷/章标题切分为标准化章节列表。"""
    text = path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
    lines = text.split("\n")
    chapters = []
    cur_vol = 1
    cur_ch = None
    cur_title = ""
    cur_buf = []
    cur_start_line = 1

    def _flush():
        nonlocal cur_ch, cur_title, cur_buf
        if cur_ch is None:
            cur_buf = []
            return
        raw = "\n".join(cur_buf).strip()
        if not raw:
            cur_buf = []
            return
        raw_lines, body_paras = _clean_body_lines(raw)
        if body_paras and CHAPTER_HEAD_RE.match(body_paras[0]):
            body_paras = body_paras[1:]
        ch_num = cur_ch if cur_ch is not None else (len(chapters) + 1)
        chapters.append(_LazyBodyChapter(
            global_idx=len(chapters) + 1,
            volume=cur_vol,
            chapter=ch_num,
            title=cur_title or f"第 {ch_num} 章",
            file=f"{path.name}:L{cur_start_line}",
            path=str(path),
            start_line=cur_start_line,
            lines=raw_lines,
            body_paras=body_paras,
            chars=_cjk_char_count(body_paras),
            platform_chars=_platform_cjk_alnum_count(body_paras),
        ))
        cur_buf = []

    for idx, ln in enumerate(lines, 1):
        vm = VOL_HEAD_RE.match(ln)
        if vm and not CHAPTER_HEAD_RE.match(ln):
            vnum = cn_to_num(vm.group(1))
            if vnum:
                _flush()
                cur_vol = vnum
                cur_ch = None
                cur_title = ""
                cur_start_line = idx + 1
                continue
        cm = CHAPTER_HEAD_RE.match(ln)
        if cm and looks_like_chapter_head(ln, cm, cur_ch):  # 「第N节/回…」开头的叙述行不是章头
            _flush()
            cnum = cn_to_num(cm.group(1))
            cur_ch = cnum if cnum is not None else (len(chapters) + 1)
            t_tail = (cm.group(2) or "").strip()
            cur_title = f"第 {cur_ch} 章 {t_tail}".strip()
            cur_start_line = idx
            cur_buf = [ln]
            continue
        cur_buf.append(ln)
    _flush()

    if not chapters and text.strip():
        raw_lines, body_paras = _clean_body_lines(text)
        chapters.append(_LazyBodyChapter(
            global_idx=1,
            volume=1,
            chapter=1,
            title=path.stem,
            file=path.name,
            path=str(path),
            start_line=1,
            lines=raw_lines,
            body_paras=body_paras,
            chars=_cjk_char_count(body_paras),
            platform_chars=_platform_cjk_alnum_count(body_paras),
        ))
    return chapters


def _chapter_from_scattered_file(fp: Path, cnum: int, idx: int) -> "_LazyBodyChapter":
    """把散章目录里的单个文件解析成一条章节记录（标题取首个一级标题，否则文件名）。"""
    raw = fp.read_text(encoding="utf-8", errors="replace")
    raw_lines, body_paras = _clean_body_lines(raw)
    first_h = next((ln[2:].strip() for ln in raw_lines if ln.startswith("# ")), fp.stem)
    return _LazyBodyChapter(
        global_idx=idx,
        volume=1,
        chapter=cnum,
        title=first_h,
        file=fp.name,
        path=str(fp),
        start_line=1,
        lines=raw_lines,
        body_paras=body_paras,
        chars=_cjk_char_count(body_paras),
        platform_chars=_platform_cjk_alnum_count(body_paras),
    )


def load_manuscript_chapters(cfg, source=None, volumes=None) -> dict:
    """加载完本全书章节：支持 novel-forge 项目、单文件全本 .txt/.md 或散章目录。"""
    chapters = []
    missing_chapters = []
    duplicate_chapters = {}
    duplicate_files = {}  # 散章目录：同章号里未进入 chapters 的其余文件 {章号: [Path, ...]}（供 import_prose 一并导入）
    sequence_jumps = []
    mode = "project"

    if source:
        sp = Path(source)
        if not sp.is_absolute():
            cand = cfg.root / sp
            sp = cand if cand.exists() else sp.resolve()
        if sp.is_file():
            mode = "single_file"
            chapters = _split_single_manuscript(sp)
        elif sp.is_dir():
            mode = "directory"
            files = sorted(
                [p for p in sp.rglob("*") if p.is_file() and p.suffix.lower() in (".md", ".txt") and "台账" not in p.name],
                key=lambda x: x.as_posix(),
            )
            by_ch = defaultdict(list)
            for idx, fp in enumerate(files, 1):
                m = re.search(r"第\s*([〇零一二三四五六七八九十百千万两\d]+)\s*章|ch[_\-]?(\d+)", fp.stem, flags=re.I)
                cnum = cn_to_num(m.group(1)) if (m and m.group(1)) else (int(m.group(2)) if (m and m.group(2)) else idx)
                by_ch[cnum].append(fp)
            for cnum in sorted(by_ch):
                flist = by_ch[cnum]
                first_fp = ctx_prose_review.pick_prose_file(flist)  # 与 scan_prose_dir 同一取舍
                if len(flist) > 1:
                    duplicate_chapters[f"v1_ch{cnum}"] = [p.name for p in flist]
                    duplicate_files[cnum] = [p for p in flist if p != first_fp]
                chapters.append(_chapter_from_scattered_file(first_fp, cnum, len(chapters) + 1))
        else:
            raise FileNotFoundError(f"找不到完本输入源：{source}")
    else:
        vol_list = expand_volume_spec(volumes or f"1-{cfg.volume_count()}", max_vol=999)
        for v in vol_list:
            o = Outline(v, cfg)
            pdir = cfg.prose_dir(v)
            scanned_all = defaultdict(list)
            if pdir.exists():
                for fp in sorted(pdir.glob("*.md")):
                    m = re.match(r"^第0*(\d+)章", fp.name)
                    if m:
                        scanned_all[int(m.group(1))].append(fp)
            expected = sorted(o.chapters.keys()) if (o.ok and o.chapters) else sorted(scanned_all.keys())
            for ch in expected:
                flist = scanned_all.get(ch) or ctx_prose_review.find_prose_files(cfg, v, ch)
                if not flist:
                    missing_chapters.append({"volume": v, "chapter": ch})
                    continue
                if len(flist) > 1:
                    duplicate_chapters[f"v{v}_ch{ch}"] = [p.name for p in flist]
                fp = ctx_prose_review.pick_prose_file(flist)  # 与 scan_prose_dir 同一取舍
                raw = fp.read_text(encoding="utf-8", errors="replace")
                raw_lines, body_paras = _clean_body_lines(raw)
                first_h = next((ln[2:].strip() for ln in raw_lines if ln.startswith("# ")), fp.stem)
                chapters.append(_LazyBodyChapter(
                    global_idx=len(chapters) + 1,
                    volume=v,
                    chapter=ch,
                    title=first_h,
                    file=cfg.rel_posix(fp),
                    path=str(fp),
                    start_line=1,
                    lines=raw_lines,
                    body_paras=body_paras,
                    chars=_cjk_char_count(body_paras),
                    platform_chars=_platform_cjk_alnum_count(body_paras),
                ))

    # Detect chapter number jumps within each volume
    by_vol = defaultdict(list)
    for c in chapters:
        by_vol[c["volume"]].append(c["chapter"])
    for v, chs in sorted(by_vol.items()):
        seen = Counter(chs)
        for ch_n, cnt in seen.items():
            if cnt > 1 and f"v{v}_ch{ch_n}" not in duplicate_chapters:
                duplicate_chapters[f"v{v}_ch{ch_n}"] = [f"同号出现 {cnt} 次"]
        uniq = sorted(seen.keys())
        for a, b in zip(uniq, uniq[1:]):
            if b > a + 1:
                sequence_jumps.append({"volume": v, "after": a, "before": b, "missing_count": b - a - 1})

    return {
        "mode": mode,
        "chapters": chapters,
        "missing_chapters": missing_chapters,
        "duplicate_chapters": duplicate_chapters,
        "duplicate_files": duplicate_files,
        "sequence_jumps": sequence_jumps,
    }


def _alias_to_canon_map(cfg) -> dict:
    """从 cfg.names.aliases 构建「别名 → 规范名」归一映射（键值相同或空值条目跳过）。"""
    out = {}
    for al, full in ((cfg.names or {}).get("aliases") or {}).items():
        al, full = str(al or "").strip(), str(full or "").strip()
        if al and full and al != full:
            out[al] = full
    return out


def _collect_registered_entities(cfg, chapters: list):
    """汇总项目已知人物/实体/道具与死亡名单（零硬编码，100% 配置与语料驱动）。

    别名统一归并到规范名：known 只收规范名（full），死亡名单先经「别名→规范名」映射归一，
    避免同一角色因别名被拆成多个条目、或别名口径的死者漏掉蒸发豁免。
    """
    known = set()
    dead_names = set()
    alias_to_full = _alias_to_canon_map(cfg)

    prot = str((cfg.book or {}).get("protagonist") or "").strip()
    if 2 <= len(prot) <= 4 and re.fullmatch(r"[\u4e00-\u9fff]+", prot):
        known.add(alias_to_full.get(prot, prot))
    # 别名不作独立实体：只登记规范名一侧（别名命中由词典/蒸发雷达折算进规范名）
    for _al, full in ((cfg.names or {}).get("aliases") or {}).items():
        full = str(full or "").strip()
        if 2 <= len(full) <= 4 and re.fullmatch(r"[\u4e00-\u9fff]+", full):
            known.add(full)

    # Dead guards from config & vol ctx.json（死亡名单归一到规范名，别名口径的死者同样能豁免）
    for v in range(1, cfg.volume_count() + 1):
        gcfg = prose_guards.load_guard_config(cfg, v)
        for dg in (gcfg.get("dead_guards") or []):
            nm = str(dg.get("name") or "").strip()
            if nm:
                nm = alias_to_full.get(nm, nm)
                dead_names.add(nm)
                if 2 <= len(nm) <= 4 and re.fullmatch(r"[\u4e00-\u9fff]+", nm):
                    known.add(nm)
        o = Outline(v, cfg)
        if o.ok:
            for row in o.people:
                nm = re.sub(r"[（(〔\[「『].*$", "", str(row[0] or "")).strip()
                for part in re.split(r"[／/·]", nm):
                    part = part.strip()
                    if 2 <= len(part) <= 4 and re.fullmatch(r"[\u4e00-\u9fff]+", part):
                        known.add(alias_to_full.get(part, part))

    # World kernel entities & items
    if wk.has_world_ledger(cfg):
        try:
            conn, _, _ = wk.materialize(cfg)
            for nm, alive in conn.execute("SELECT name, alive FROM entities").fetchall():
                nm = str(nm or "").strip()
                if 2 <= len(nm) <= 4 and re.fullmatch(r"[\u4e00-\u9fff]+", nm):
                    known.add(alias_to_full.get(nm, nm))
                if alive == 0 and nm:
                    dead_names.add(alias_to_full.get(nm, nm))
            for nm, in conn.execute("SELECT name FROM items").fetchall():
                nm = str(nm or "").strip()
                if 2 <= len(nm) <= 4 and re.fullmatch(r"[\u4e00-\u9fff]+", nm):
                    known.add(nm)
            conn.close()
        except Exception:
            pass

    # Also auto-mine frequent 2-3 char speaker/actor/partner names from prose (works on raw standalone .txt!)
    speaker_cnt = Counter()
    for ch in chapters:
        for pat in (SPEAKER_MINE_RE, PARTNER_MINE_RE):
            for m in pat.finditer(ch["body"]):
                cand = m.group(1)
                if cand not in GENERIC_NON_NAMES and cand not in COMMON_BIGRAM_STOP and not PARTICLE_IN_NAME_RE.search(cand):
                    speaker_cnt[cand] += 1
    auto_mined = {nm for nm, cnt in speaker_cnt.items() if cnt >= 5}
    return known, auto_mined, dead_names, speaker_cnt


def detect_entity_drift(
    chapters: list,
    registered_names: set,
    auto_mined_names: set = None,
    min_canon_count: int = 4,
    max_typo_count: int = 5,
    max_ratio: float = 0.25,
    known_aliases: set = None,
) -> list:
    """O(N) 专名/人名形近漂移模糊检测：抓单字形近替换（如许平生→许平声）与邻字颠倒（如许平生→许生平）。

    known_aliases：配置里声明的别名（别名 → 规范名映射的键）。别名是合法表层名，一律不当作笔误嫌疑——
    否则低频的同姓别名（「叶少」）会被报成规范名（「叶辰」）的疑似笔误。
    """
    alias_keys = {a for a in (known_aliases or set()) if 2 <= len(a) <= 4 and re.fullmatch(r"[\u4e00-\u9fff]+", a)}
    canon_pool = set(registered_names or set()) | set(auto_mined_names or set()) | alias_keys
    canon_pool = {
        n for n in canon_pool
        if 2 <= len(n) <= 4 and re.fullmatch(r"[\u4e00-\u9fff]+", n) and n not in GENERIC_NON_NAMES
    }
    if not canon_pool or not chapters:
        return []

    # Build O(1) wildcard-mask lookup & adjacent-transposition lookup ONLY for canonical names
    # For each canonical name of length L:
    # - sub_buckets[(L, pos, masked)] -> [canon_name]  (for L>=3, any pos; for L==2, pos=1 same surname OR pos=0 same given name)
    # - swap_buckets[swapped_form] -> [canon_name]
    sub_buckets = defaultdict(list)
    swap_buckets = defaultdict(list)
    lengths_needed = set()
    canon_counts = Counter()

    # First pass: exact counts of canonical names
    for ch in chapters:
        body = ch["body"]
        for nm in canon_pool:
            c = body.count(nm)
            if c:
                canon_counts[nm] += c

    active_canons = {
        nm for nm in canon_pool
        if nm in alias_keys
        or (nm in (registered_names or set()) and canon_counts[nm] >= 2)
        or canon_counts[nm] >= min_canon_count
    }
    if not active_canons:
        return []

    for nm in sorted(active_canons):
        L = len(nm)
        lengths_needed.add(L)
        for pos in range(L):
            mask = nm[:pos] + "*" + nm[pos + 1:]
            sub_buckets[(L, pos, mask)].append(nm)
        for pos in range(L - 1):
            if nm[pos] != nm[pos + 1]:
                swapped = nm[:pos] + nm[pos + 1] + nm[pos] + nm[pos + 2:]
                if swapped != nm and swapped not in active_canons:
                    swap_buckets[swapped].append(nm)

    # Second pass: scan CJK spans & probe buckets (only track rare suspect variants)
    suspect_hits = defaultdict(list)  # (canon, suspect, kind) -> [(vol, ch, file, line_no, snippet)]
    suspect_total = Counter()
    cjk_span_re = re.compile(r"[\u4e00-\u9fff]{2,}")

    # For 2-char names, require speaker/action context to avoid noisy everyday bigrams like “林中/木舟”
    two_char_ctx_re = re.compile(
        r"(?:^|[，。！？；\s“「])([\u4e00-\u9fff]{2})(?:道|说|笑|叹|问|答|喝|点头|摇头|转身|起身|皱眉|冷声|低声|轻声|淡淡|开口|上前|伸手|抬手|走来|走出|看着|盯着|望着|心里|心中|一愣|一惊|微微|缓缓|连忙)"
    )

    for ch in chapters:
        for line_idx, raw_ln in enumerate(ch["lines"], 1):
            if line_idx == 1 and raw_ln.strip().startswith("#"):
                continue
            # 2-char context-anchored candidates
            if 2 in lengths_needed:
                for m in two_char_ctx_re.finditer(raw_ln):
                    tok = m.group(1)
                    if tok in active_canons or tok in COMMON_BIGRAM_STOP:
                        continue
                    # Check transposition first
                    for cn in swap_buckets.get(tok, ()):
                        key = (cn, tok, "邻字颠倒")
                        suspect_total[key] += 1
                        if len(suspect_hits[key]) < 5:
                            suspect_hits[key].append({
                                "volume": ch["volume"], "chapter": ch["chapter"],
                                "file": ch["file"], "line": line_idx, "snippet": raw_ln.strip()[:46],
                            })
                    # Same-surname substitution (e.g. 林舟 -> 林周): keep pos=1 masked (same first char)
                    for cn in sub_buckets.get((2, 1, tok[0] + "*"), ()):
                        if cn != tok:
                            key = (cn, tok, "形近/同姓笔误")
                            suspect_total[key] += 1
                            if len(suspect_hits[key]) < 5:
                                suspect_hits[key].append({
                                    "volume": ch["volume"], "chapter": ch["chapter"],
                                    "file": ch["file"], "line": line_idx, "snippet": raw_ln.strip()[:46],
                                })

            # 3-4 char general CJK scan (very low false-positive rate!)
            long_lens = [L for L in lengths_needed if L >= 3]
            if long_lens:
                for sm in cjk_span_re.finditer(raw_ln):
                    span = sm.group(0)
                    slen = len(span)
                    for L in long_lens:
                        if slen < L:
                            continue
                        for i in range(slen - L + 1):
                            tok = span[i:i + L]
                            if tok in active_canons or tok in GENERIC_NON_NAMES:
                                continue
                            if tok in swap_buckets:
                                for cn in swap_buckets[tok]:
                                    key = (cn, tok, "邻字颠倒")
                                    suspect_total[key] += 1
                                    if len(suspect_hits[key]) < 5:
                                        suspect_hits[key].append({
                                            "volume": ch["volume"], "chapter": ch["chapter"],
                                            "file": ch["file"], "line": line_idx, "snippet": raw_ln.strip()[:46],
                                        })
                                continue
                            for pos in range(L):
                                mask = tok[:pos] + "*" + tok[pos + 1:]
                                cns = sub_buckets.get((L, pos, mask))
                                if not cns:
                                    continue
                                for cn in cns:
                                    if cn == tok:
                                        continue
                                    key = (cn, tok, "单字漂移")
                                    suspect_total[key] += 1
                                    if len(suspect_hits[key]) < 5:
                                        suspect_hits[key].append({
                                            "volume": ch["volume"], "chapter": ch["chapter"],
                                            "file": ch["file"], "line": line_idx, "snippet": raw_ln.strip()[:46],
                                        })

    findings = []
    seen_pairs = set()
    for (cn, tok, kind), cnt in suspect_total.most_common():
        if cnt > max_typo_count:
            continue
        c_cnt = canon_counts[cn]
        if c_cnt <= cnt or (cnt / max(1, c_cnt)) > max_ratio:
            continue
        if (cn, tok) in seen_pairs:
            continue
        seen_pairs.add((cn, tok))
        findings.append({
            "canonical": cn,
            "canonical_count": c_cnt,
            "suspect": tok,
            "suspect_count": cnt,
            "kind": kind,
            "hits": suspect_hits[(cn, tok, kind)],
        })
    findings.sort(key=lambda x: (-x["canonical_count"], x["suspect_count"]))
    return findings[:80]


def detect_tic_heatmap(chapters: list, watch_words=None, threshold: int = 5, auto_burst_threshold: int = 7, entity_names=None) -> dict:
    """单章高频口头禅与水词热力图（仅作风格提示，不作跨题材禁词硬阻塞）。"""
    words = [str(w).strip() for w in (watch_words if watch_words is not None else DEFAULT_TIC_WORDS) if str(w).strip()]
    ent_set = set(entity_names or set())
    hot_chapters = []
    global_watch_counts = Counter()

    for ch in chapters:
        body = ch["body"]
        watch_hits = []
        for w in words:
            c = body.count(w)
            if c > 0:
                global_watch_counts[w] += c
            if c >= threshold:
                watch_hits.append({"term": w, "count": c, "source": "watch"})
        watch_hits.sort(key=lambda x: -x["count"])

        # Adaptive intra-chapter 3-4 char burst detector (catches author-specific tics not in watch list)
        clean = re.sub(r"[^\u4e00-\u9fff]", "", body)
        bursts = Counter()
        for n in (4, 3):
            for i in range(max(0, len(clean) - n + 1)):
                g = clean[i:i + n]
                if g not in ent_set and g not in GENERIC_NON_NAMES and g not in words:
                    bursts[g] += 1
        existing_terms = {h["term"] for h in watch_hits}
        burst_hits = []
        for g, c in bursts.most_common(40):
            if c < auto_burst_threshold:
                break
            if any(g in e or e in g for e in existing_terms) or any(e in g for e in ent_set if len(e) >= 2):
                continue
            # Avoid sliding-window overlap spam (skip if shares >=2 consecutive chars with an already-kept burst)
            if any(any(g[k:k + 2] in b["term"] for k in range(len(g) - 1)) for b in burst_hits):
                continue
            burst_hits.append({"term": g, "count": c, "source": "burst"})
            existing_terms.add(g)
            if len(burst_hits) >= 4:
                break

        hits = watch_hits[:6] + burst_hits
        if hits:
            hot_chapters.append({
                "volume": ch["volume"],
                "chapter": ch["chapter"],
                "file": ch["file"],
                "hotspots": hits,
            })

    return {
        "threshold": threshold,
        "hot_chapter_count": len(hot_chapters),
        "global_top_tics": [{"term": w, "total": c} for w, c in global_watch_counts.most_common(15) if c > 0],
        "hot_chapters": hot_chapters[:60],
    }


def detect_micro_prose_signals(
    chapters: list,
    pov_mode: str = "third_limited",
    default_pov: str = "",
    known_cast: set = None,
    alias_map: dict = None,
) -> dict:
    """单章微观质感 0-Token 探针：POV 视角偏移初筛 + Tell-Don't-Show 抽象情绪 + 排版标点硬伤。

    alias_map（别名 → 规范名）让 POV 初筛按「角色」而不是按表层名比对：非视点角色以别名出场并直连内心词
    同样是越界（别名没被自动挖掘到时此前会漏报）；视点人物自己的别名 + 内心词则不是。不传时退化为表层名比对。
    """
    pov_alerts = []
    tell_alerts = []
    typo_blockers = []
    typo_warnings = []

    amap = dict(alias_map or {})
    pov_canon = amap.get(default_pov, default_pov)
    pov_surfaces = {default_pov, pov_canon} | {al for al, full in amap.items() if full == pov_canon}
    surfaces = {n for n in (known_cast or set()) if n and n not in pov_surfaces and 2 <= len(n) <= 4}
    # 非视点角色的别名同样参与初筛，不依赖它是否碰巧被自动挖掘进 known_cast
    surfaces |= {
        al for al, full in amap.items()
        if full in (known_cast or set()) and al not in pov_surfaces and 2 <= len(al) <= 4 and re.fullmatch(r"[\u4e00-\u9fff]+", al)
    }
    other_cast = sorted(surfaces, key=len, reverse=True)
    pov_re = None
    if pov_mode == "third_limited" and other_cast:
        if len(other_cast) > 120:
            # cast 截断不再静默：stderr 提示一次（含被截断数量），被截断名字不参与 POV 初筛
            print(
                f"[manuscript_qc] POV 限知初筛角色表超限：仅取最长前 120 个名字（截断 {len(other_cast) - 120} 个）",
                file=sys.stderr,
            )
        cast_pat = "|".join(re.escape(n) for n in other_cast[:120])
        pov_re = re.compile(rf"({cast_pat})[^。！？；\n]{{0,12}}({INTERNAL_THOUGHT_RE.pattern})")

    for ch in chapters:
        raw_text = "\n".join(ch["lines"])
        # 1. Pairing checks (including single curly quotes ‘’)
        for op, cl, label in (("《", "》", "书名号"), ("（", "）", "圆括号"), ("「", "」", "直角引号"), ("‘", "’", "弯单引号")):
            if raw_text.count(op) != raw_text.count(cl):
                typo_blockers.append({
                    "volume": ch["volume"], "chapter": ch["chapter"], "file": ch["file"], "line": 1,
                    "code": "UNPAIRED_PUNCT", "message": f"{label}不成对（{raw_text.count(op)}/{raw_text.count(cl)}）",
                })
        # Double curly quotes paragraph state machine
        in_q = False
        for i, para in enumerate(ch["body_paras"], 1):
            o, c = para.count("“"), para.count("”")
            if in_q and para.startswith("“"):
                o -= 1
            if c > o + (1 if in_q else 0):
                typo_blockers.append({
                    "volume": ch["volume"], "chapter": ch["chapter"], "file": ch["file"], "line": i,
                    "code": "UNPAIRED_QUOTE", "message": f"第 {i} 段弯双引号多闭",
                })
            in_q = (o + (1 if in_q else 0)) > c
        if in_q:
            typo_blockers.append({
                "volume": ch["volume"], "chapter": ch["chapter"], "file": ch["file"], "line": len(ch["lines"]),
                "code": "UNPAIRED_QUOTE", "message": "章末仍有未闭合弯双引号",
            })

        if BLANK_RUN_RE.search(raw_text):
            typo_warnings.append({
                "volume": ch["volume"], "chapter": ch["chapter"], "file": ch["file"], "line": 1,
                "code": "EXCESS_BLANKS", "message": "存在连续 3 行以上多余空行",
            })

        for mh in prose_guards.detect_markdown_leakage(ch["lines"]):
            kinds_str = "/".join(mh.get("kinds") or [mh["code"]])
            typo_blockers.append({
                "volume": ch["volume"], "chapter": ch["chapter"], "file": ch["file"], "line": mh["line"],
                "code": mh["code"], "message": f"L{mh['line']:03d}: 正文残留 Markdown 排版语法（{kinds_str}）：{mh['snippet']}",
            })

        for ln_no, raw_ln in enumerate(ch["lines"], 1):
            if ln_no == 1 and raw_ln.strip().startswith("#"):
                continue
            if "\t" in raw_ln:
                typo_warnings.append({
                    "volume": ch["volume"], "chapter": ch["chapter"], "file": ch["file"], "line": ln_no,
                    "code": "TAB_CHAR", "message": f"L{ln_no:03d}: 含制表符 \\t",
                })
            hm = HALF_PUNCT_EXT_RE.search(raw_ln)
            if hm:
                typo_blockers.append({
                    "volume": ch["volume"], "chapter": ch["chapter"], "file": ch["file"], "line": ln_no,
                    "code": "HALFWIDTH_PUNCT", "message": f"L{ln_no:03d}: 中文旁半角标点「{hm.group(0)}」",
                })
            sm = SPAM_PUNCT_RE.search(raw_ln)
            if sm:
                typo_warnings.append({
                    "volume": ch["volume"], "chapter": ch["chapter"], "file": ch["file"], "line": ln_no,
                    "code": "REPEAT_PUNCT", "message": f"L{ln_no:03d}: 连续感叹/问号「{sm.group(0)}」",
                })

            # Strip quoted dialogue before POV & Tell-Don't-Show checks
            narr = QUOTE_STRIP_RE.sub("", raw_ln)
            if pov_re:
                for pm in pov_re.finditer(narr):
                    # 紧邻触发词前是转述/回溯引导（如「复述了阿尔杰暗道过的那句价码」）时，
                    # 属转述/回想他人旧话而非视角偏移，不告警
                    # 引导词必须与角色名同处一个分句（不跨逗号 / 句号）：上一句、上一分句里的「回忆 / 提到」是别人的事
                    lead = re.split(r"[，,。！？；：、\n]", narr[max(0, pm.start() - 12):pm.start()])[-1]
                    if RETELL_LEAD_RE.search(lead):
                        continue
                    tail = narr[pm.end():pm.end() + 2]
                    # 「暗道过的」「说过，」是转述旧话；「心想过去」「暗想过往」里的「过」是下一个词的首字，属当下心理
                    if tail[:1] == "过" and (len(tail) < 2 or tail[1] in "的了那这，。！？；、”」）)"):
                        continue
                    pov_alerts.append({
                        "volume": ch["volume"], "chapter": ch["chapter"], "file": ch["file"], "line": ln_no,
                        "actor": pm.group(1), "trigger": pm.group(2), "snippet": raw_ln.strip()[:48],
                    })
                    break  # 保持旧语义：每行至多报一条 POV 偏移嫌疑
            tm = TELL_EMOTION_RE.search(narr)
            if tm:
                tell_alerts.append({
                    "volume": ch["volume"], "chapter": ch["chapter"], "file": ch["file"], "line": ln_no,
                    "phrase": tm.group(0), "snippet": raw_ln.strip()[:48],
                })

    return {
        "pov_drift_count": len(pov_alerts),
        "pov_drift_alerts": pov_alerts[:80],
        "tell_dont_show_count": len(tell_alerts),
        "tell_dont_show_alerts": tell_alerts[:80],
        "typography_blocker_count": len(typo_blockers),
        "typography_blockers": typo_blockers[:80],
        "typography_warning_count": len(typo_warnings),
        "typography_warnings": typo_warnings[:80],
    }


def detect_length_outliers(chapters: list, min_chars: int = 2000, max_chars: int = 8000) -> dict:
    """全书章节字数统计分布与异常章检测（兼顾硬门控 + 统计学离群值 + 平台纯汉数断全勤风险）。"""
    if not chapters:
        return {"stats": {}, "hard_violations": [], "statistical_outliers": [], "platform_under_min_risks": []}
    counts = [c["chars"] for c in chapters]
    p_counts = [
        int(c["platform_chars"]) if "platform_chars" in c else _platform_cjk_alnum_count(c.get("body_paras") or c.get("body") or "")
        for c in chapters
    ]
    mean_c = round(statistics.mean(counts), 1)
    med_c = round(statistics.median(counts), 1)
    std_c = round(statistics.pstdev(counts), 1) if len(counts) >= 2 else 0.0
    sorted_c = sorted(counts)
    p10 = sorted_c[int(len(sorted_c) * 0.1)]
    p90 = sorted_c[min(len(sorted_c) - 1, int(len(sorted_c) * 0.9))]

    p_mean_c = round(statistics.mean(p_counts), 1)
    p_med_c = round(statistics.median(p_counts), 1)
    sorted_p = sorted(p_counts)

    hard_violations = []
    stat_outliers = []
    platform_under_min_risks = []
    for c, pn in zip(chapters, p_counts):
        n = c["chars"]
        if min_chars > 0 and n < min_chars:
            hard_violations.append({"volume": c["volume"], "chapter": c["chapter"], "file": c["file"], "chars": n, "platform_chars": pn, "kind": "UNDER_MIN", "limit": min_chars})
        elif max_chars > 0 and n > max_chars:
            hard_violations.append({"volume": c["volume"], "chapter": c["chapter"], "file": c["file"], "chars": n, "platform_chars": pn, "kind": "OVER_MAX", "limit": max_chars})
        elif min_chars > 0 and pn < min_chars:
            platform_under_min_risks.append({
                "volume": c["volume"],
                "chapter": c["chapter"],
                "file": c["file"],
                "chars": n,
                "platform_chars": pn,
                "limit": min_chars,
                "gap": min_chars - pn,
            })

        if len(chapters) >= 4 and med_c > 0:
            if n < med_c * 0.55 or (std_c > 150 and n < mean_c - 2.2 * std_c):
                stat_outliers.append({"volume": c["volume"], "chapter": c["chapter"], "file": c["file"], "chars": n, "platform_chars": pn, "median": med_c, "kind": "ANOMALOUS_SHORT"})
            elif n > med_c * 1.85 or (std_c > 150 and n > mean_c + 2.2 * std_c):
                stat_outliers.append({"volume": c["volume"], "chapter": c["chapter"], "file": c["file"], "chars": n, "platform_chars": pn, "median": med_c, "kind": "ANOMALOUS_LONG"})

    return {
        "stats": {
            "total_chapters": len(chapters),
            "total_chars": sum(counts),
            "total_platform_chars": sum(p_counts),
            "mean": mean_c,
            "median": med_c,
            "std": std_c,
            "min": sorted_c[0],
            "p10": p10,
            "p90": p90,
            "max": sorted_c[-1],
            "platform_mean": p_mean_c,
            "platform_median": p_med_c,
            "platform_min": sorted_p[0],
            "platform_max": sorted_p[-1],
            "platform_under_min_count": len(platform_under_min_risks),
        },
        "hard_violations": hard_violations[:80],
        "statistical_outliers": stat_outliers[:80],
        "platform_under_min_risks": platform_under_min_risks[:80],
    }


def detect_character_evaporation(
    chapters: list,
    cast_names: set,
    dead_names: set = None,
    min_chapters: int = 5,
    vanish_tail_ratio: float = 0.25,
    alias_map: dict = None,
) -> list:
    """正文级人物“蒸发”雷达：前期高频登场却在全书末尾 ≥25% 彻底无交代消失的存活角色。

    出场按「别名→规范名」归一聚合：任一表层名（本名或别名）命中即计规范名出场，
    避免同一角色因前后改用别名而被误报「末尾彻底消失」；死亡豁免名单同样先归一到规范名再比对。
    """
    n_total = len(chapters)
    if n_total < 8 or not cast_names:
        return []
    amap = dict(alias_map or {})
    dead = {amap.get(n, n) for n in (dead_names or set())}
    # 规范名 → 参与统计的表层名集合（规范名自身 + 归到它的别名）；仅折叠 cast 中已有规范名的别名
    canon_surfaces = defaultdict(set)
    for nm in cast_names:
        canon_surfaces[amap.get(nm, nm)].add(nm)
    for al, full in amap.items():
        # 别名须与规范名同为 2–4 字纯中文：单字别名会让每一处「照顾」都算成该角色出场，真蒸发被漏报
        if full in canon_surfaces and 2 <= len(al) <= 4 and re.fullmatch(r"[\u4e00-\u9fff]+", al):
            canon_surfaces[full].add(al)

    cutoff_idx = int(n_total * (1.0 - vanish_tail_ratio))
    appearances = defaultdict(set)

    for ch in chapters:
        body = ch["body"]
        for canon, surfaces in canon_surfaces.items():
            if any(s in body for s in surfaces):
                appearances[canon].add(ch["global_idx"])

    evaporated = []
    for nm, idx_set in appearances.items():
        if nm in dead or len(idx_set) < min_chapters:
            continue
        idxs = sorted(idx_set)
        last_idx = idxs[-1]
        if last_idx <= cutoff_idx:
            last_ch = chapters[last_idx - 1]
            evaporated.append({
                "name": nm,
                "chapter_count": len(idxs),
                "first_global_idx": idxs[0],
                "last_global_idx": last_idx,
                "last_seen": f"卷{last_ch['volume']} ch{last_ch['chapter']} ({last_ch['file']})",
                "silent_tail_chapters": n_total - last_idx,
                "silent_tail_pct": round(100.0 * (n_total - last_idx) / n_total, 1),
            })
    evaporated.sort(key=lambda x: (-x["chapter_count"], -x["silent_tail_chapters"]))
    return evaporated[:40]


def select_golden_10_and_filler_risks(chapters: list, cfg) -> dict:
    """二八分层自动遴选器：选出需 AI 精修的黄金 10%（黄金前 3 章/开篇前 30 章/各卷收尾高潮/大结局后 20 章）及低密度灌水嫌疑章。"""
    n_total = len(chapters)
    if n_total == 0:
        return {"golden_first_3": [], "golden_queue": [], "micro_batches": [], "filler_suspects": []}

    open_cap = int((cfg.qc or {}).get("golden_opening_chapters", 30))
    end_cap = int((cfg.qc or {}).get("golden_ending_chapters", 20))
    open_n = min(open_cap, max(3, int(math.ceil(n_total * 0.10)))) if n_total > 3 else n_total
    end_n = min(end_cap, max(2, int(math.ceil(n_total * 0.05)))) if n_total > 5 else n_total

    signals = []
    by_vol = defaultdict(list)
    for ch in chapters:
        sig = nt.measure_chapter_signals(ch["body"], is_text=True)
        sig["global_idx"] = ch["global_idx"]
        sig["volume"] = ch["volume"]
        sig["chapter"] = ch["chapter"]
        sig["file"] = ch["file"]
        signals.append(sig)
        by_vol[ch["volume"]].append((ch, sig))

    reasons = defaultdict(list)
    # 1. Golden first 3 & opening window
    for ch in chapters[:3]:
        reasons[ch["global_idx"]].append("黄金前3章(开篇留存测试)")
    for ch in chapters[3:open_n]:
        reasons[ch["global_idx"]].append(f"开篇前{open_n}章")

    # 2. Each volume's climax tail (last 3) + climax_ranges + peak tension chapter
    for v, items in sorted(by_vol.items()):
        for ch, _ in items[-3:]:
            reasons[ch["global_idx"]].append(f"卷{v}收尾高潮")
        for ch, _ in items:
            if prose_guards.is_climax_chapter(cfg, v, ch["chapter"]):
                reasons[ch["global_idx"]].append(f"卷{v}配置高潮区")
        if items:
            peak_ch, peak_sig = max(items, key=lambda pair: pair[1]["vector"]["tension"])
            if peak_sig["vector"]["tension"] >= 45.0:
                reasons[peak_ch["global_idx"]].append(f"卷{v}张力峰值({peak_sig['vector']['tension']:.0f})")

    # 3. Finale closing chapters
    for ch in chapters[max(0, n_total - end_n):]:
        reasons[ch["global_idx"]].append(f"大结局后{end_n}章")

    # Build deduplicated Golden queue ordered by global_idx
    golden_queue = []
    for ch in chapters:
        rs = list(dict.fromkeys(reasons.get(ch["global_idx"], [])))
        if rs:
            golden_queue.append({
                "global_idx": ch["global_idx"],
                "volume": ch["volume"],
                "chapter": ch["chapter"],
                "title": ch["title"],
                "file": ch["file"],
                "chars": ch["chars"],
                "reasons": rs,
            })

    # Group golden queue into 3-5 chapter batches for Round 3 micro-polish (4 chars per batch target)
    micro_batches = []
    cur_batch = []
    cur_chars = 0
    for item in golden_queue:
        if cur_batch and (len(cur_batch) >= 4 or cur_chars + item["chars"] > 16000):
            micro_batches.append(cur_batch)
            cur_batch = []
            cur_chars = 0
        cur_batch.append(item)
        cur_chars += item["chars"]
    if cur_batch:
        micro_batches.append(cur_batch)

    # Low-density filler suspects: simultaneously flat tension, weak hook, low action, low dialogue
    filler_suspects = []
    for sig in signals:
        v = sig["vector"]
        if sig["chars"] >= 1500 and v["tension"] <= 28.0 and v["hook_intensity"] <= 35.0 and v["action_density"] <= 15.0 and v["dialogue_intensity"] <= 25.0:
            filler_suspects.append({
                "global_idx": sig["global_idx"],
                "volume": sig["volume"],
                "chapter": sig["chapter"],
                "file": sig["file"],
                "chars": sig["chars"],
                "tension": v["tension"],
                "hook_intensity": v["hook_intensity"],
                "info_density": v["info_density"],
            })

    return {
        "golden_first_3": [c["file"] for c in chapters[:3]],
        "golden_count": len(golden_queue),
        "golden_ratio_pct": round(100.0 * len(golden_queue) / n_total, 1),
        "golden_queue": golden_queue,
        "micro_batches": micro_batches,
        "filler_suspect_count": len(filler_suspects),
        "filler_suspects": filler_suspects[:60],
    }


def chunk_manuscript(cfg, chapters: list, out_dir=None, target_chars: int = None) -> dict:
    """2 万字（约 6–8 章）章节边界确定性 Map 切片器 + 全局 Canonical 实体/别名词典生成（SHA-256 断点续跑）。"""
    chunk_size = max(5000, int(target_chars or (cfg.qc or {}).get("map_chunk_chars", 20000)))
    dest = Path(out_dir) if out_dir else (cfg.path("reports_dir") / "qc" / "chunks")
    if not dest.is_absolute():
        dest = cfg.root / dest
    dest.mkdir(parents=True, exist_ok=True)

    glossary = build_canonical_entity_glossary(cfg, chapters)
    g_md_path = dest / "entity_glossary.md"
    g_json_path = dest / "entity_glossary.json"
    g_md_path.write_text(glossary["markdown"], encoding="utf-8", newline="\n")
    g_json_path.write_text(json.dumps(glossary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    # 续跑缓存键只取词典的「口径」（入典规范名 + 别名归并 + 退场标记，按名排序），不含逐实体词频与排名。
    # 词频随任一章微改而变；混进键里会让全书所有批次的 sha 连带变化，任一章改一个字就作废全部 Map 账本缓存。
    # 口径真变了（入典实体集合 / 别名归并 / 退场标记）才必须整体重建，防止旧口径建出的账本与新批次混用。
    glossary_sha = hashlib.sha256(glossary_identity_text(glossary).encode("utf-8")).hexdigest()[:16]

    batches = []
    cur_chs = []
    cur_chars = 0

    def _emit():
        nonlocal cur_chs, cur_chars
        if not cur_chs:
            return
        idx = len(batches) + 1
        c_first, c_last = cur_chs[0], cur_chs[-1]
        fname = f"batch_{idx:03d}_v{c_first['volume']}ch{c_first['chapter']:04d}-v{c_last['volume']}ch{c_last['chapter']:04d}.md"
        fpath = dest / fname
        parts = [
            f"# Map 建账切片 #{idx:03d}（共 {len(cur_chs)} 章｜约 {cur_chars:,} 字｜卷{c_first['volume']} 第{c_first['chapter']}章 — 卷{c_last['volume']} 第{c_last['chapter']}章）",
            "",
        ]
        for ch in cur_chs:
            parts.append(f"## [卷{ch['volume']} 第{ch['chapter']}章] {ch['title']}")
            parts.append("")
            parts.append(ch["body"])
            parts.append("")
        content = "\n".join(parts).rstrip() + "\n"
        # glossary_sha 只取词典口径（见上）：口径不变时各批次 sha 只随自身正文变化，续跑缓存按批命中。
        # 文件尾部落盘 "#G:<glossary_sha>" 标记行，使 manifest 的 sha256 可直接对切片文件全文复算；
        # 旧格式（无标记行的历史切片）由 recompute_batch_sha 回退旧行为兼容。
        full_content = content + "\n#G:" + glossary_sha
        sha = hashlib.sha256(full_content.encode("utf-8")).hexdigest()[:24]
        if not fpath.exists() or fpath.read_text(encoding="utf-8", errors="replace") != full_content:
            fpath.write_text(full_content, encoding="utf-8", newline="\n")
        batches.append({
            "batch_id": idx,
            "file": cfg.rel_posix(fpath),
            "abs_path": str(fpath),
            "chapter_count": len(cur_chs),
            "chars": cur_chars,
            "start": {"volume": c_first["volume"], "chapter": c_first["chapter"], "global_idx": c_first["global_idx"]},
            "end": {"volume": c_last["volume"], "chapter": c_last["chapter"], "global_idx": c_last["global_idx"]},
            "sha256": sha,
        })
        cur_chs = []
        cur_chars = 0

    for ch in chapters:
        if cur_chs and cur_chars + ch["chars"] > chunk_size:
            _emit()
        cur_chs.append(ch)
        cur_chars += ch["chars"]
    _emit()

    manifest = {
        "schema": "novel-forge.map_chunks.v1",
        "target_chars": chunk_size,
        "total_chapters": len(chapters),
        "total_chars": sum(c["chars"] for c in chapters),
        "batch_count": len(batches),
        "glossary_md": cfg.rel_posix(g_md_path),
        "glossary_json": cfg.rel_posix(g_json_path),
        "glossary_sha256": glossary_sha,
        "glossary_entity_count": len(glossary["canonical_entities"]),
        "batches": batches,
    }
    mpath = dest / "chunks_manifest.json"
    mpath.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    manifest["manifest_path"] = cfg.rel_posix(mpath)
    return manifest


def recompute_batch_sha(batch_path, glossary_sha: str = "") -> str:
    r"""复算 Map 切片文件 sha256（应与 chunks_manifest.json 中该批次的 sha256 一致）。

    新格式：文件尾部含 `#G:<glossary_sha>` 标记行，直接对文件全文（字节）复算；
    旧格式（无标记行的历史切片）：回退旧行为 sha256(全文 + "\n#G:" + glossary_sha)。
    """
    text = Path(batch_path).read_bytes().decode("utf-8", errors="replace")
    if re.search(r"(?:^|\n)#G:[0-9a-f]{16}\s*$", text):
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]
    return hashlib.sha256((text + "\n#G:" + glossary_sha).encode("utf-8")).hexdigest()[:24]


def build_canonical_entity_glossary(cfg, chapters: list, max_entities: int = None) -> dict:
    """构建全局 Canonical 实体与别名归一化词典（注入每一批 Map 提示词头部，杜绝跨批别名分裂）。

    别名统一归并到规范名：词典只登记规范名条目，别名作为该条目的「别名：…」附注展示，
    别名命中频次计入其规范名（不出现独立别名条目）。
    max_entities 缺省读取 cfg.qc.glossary_max_entities（默认 200），显式传参可覆盖配置；
    glossary_sha 只取词典口径（规范名 + 别名归并 + 退场标记），词频变化不作废批次缓存，口径变化才整体重建。
    """
    if max_entities is None:
        max_entities = max(1, int((cfg.qc or {}).get("glossary_max_entities", 200)))
    registered, auto_mined, dead_names, speaker_cnt = _collect_registered_entities(cfg, chapters)
    aliases_cfg = {str(k).strip(): str(v).strip() for k, v in ((cfg.names or {}).get("aliases") or {}).items() if str(k).strip() and str(v).strip()}
    alias_to_full = _alias_to_canon_map(cfg)
    # canon/ranked 只收规范名：别名键（无论来自配置登记还是正文自动挖掘）一律从实体集合剔除
    canon_set = (set(registered) | set(auto_mined) | set(aliases_cfg.values())) - set(alias_to_full)
    counts = Counter()
    for ch in chapters:
        body = ch["body"]
        for nm in canon_set:
            c = body.count(nm)
            if c:
                counts[nm] += c
        # 别名命中折算进规范名词频（与全书 body.count 口径一致；别名恰为其他实体名子串时允许少量重叠）
        for al, full in alias_to_full.items():
            # 别名与规范名同口径：只认 2–4 字纯中文。单字别名（「顾」）按裸子串计数会把「照顾 / 顾问」全算进去
            if full in canon_set and 2 <= len(al) <= 4 and re.fullmatch(r"[\u4e00-\u9fff]+", al):
                c = body.count(al)
                if c:
                    counts[full] += c
    ranked = sorted(
        [nm for nm in canon_set if counts[nm] > 0 or nm in registered],
        key=lambda n: (-counts[n], -speaker_cnt.get(n, 0), n),
    )[:max_entities]

    rev_aliases = defaultdict(list)
    for al, full in aliases_cfg.items():
        if al != full:
            rev_aliases[full].append(al)
    dead_canon = {alias_to_full.get(n, n) for n in dead_names}

    md_lines = [
        "# 全局规范实体与别名归一化表（Map 建账唯一口径）",
        "",
        "> 建账铁律：所有人物/组织/关键道具一律按下列「规范名」登记；命中别名/称谓须折算为规范名，严禁跨批次拆出多个条目。",
        "",
    ]
    if ranked:
        md_lines.append("- **规范实体清单（按全书频次排序）**：")
        for nm in ranked:
            al_str = ("（别名：" + "／".join(sorted(set(rev_aliases[nm]))) + "）") if rev_aliases.get(nm) else ""
            dead_tag = " [已知退场]" if nm in dead_canon else ""
            md_lines.append(f"  - `{nm}`{al_str}{dead_tag}（全书约 {counts[nm]} 次）")
    else:
        md_lines.append("- （未发现高频实体，请按正文原名稳定登记并尽量合并同一角色的称谓）")

    return {
        "canonical_entities": ranked,
        "alias_map": aliases_cfg,
        "dead_names": sorted(dead_names),
        "counts": {nm: counts[nm] for nm in ranked},
        "markdown": "\n".join(md_lines) + "\n",
    }


def glossary_identity_text(glossary: dict) -> str:
    """词典的「口径」文本：入典规范名 + 各自别名 + 退场标记，按名排序。与词频、排名无关，供续跑缓存键使用。"""
    amap = glossary.get("alias_map") or {}
    dead = {amap.get(n, n) for n in (glossary.get("dead_names") or [])}
    lines = []
    for nm in sorted(glossary.get("canonical_entities") or []):
        als = ",".join(sorted(al for al, full in amap.items() if full == nm))
        lines.append(nm + ("|别名:" + als if als else "") + ("|退场" if nm in dead else ""))
    return "\n".join(lines)


def glossary_prompt_brief(glossary_md: str, max_chars: int = None) -> str:
    """注入 Map 提示词的词典文本：按「整条实体行」截取，绝不把一行拦腰截断。

    此前两处工作流各按字符数硬切（3200 / 3000），入典实体一多，排在后面的实体整条进不了提示词，
    Map 建账就按残缺口径归一名字。max_chars 缺省不设上限（词典规模由 qc.glossary_max_entities 控制）；
    显式给上限时丢弃的是末尾的整条，并注明被省略的条数。
    """
    text = str(glossary_md or "")
    if max_chars is None or len(text) <= max_chars:
        return text
    head = [ln for ln in text.split("\n") if not ln.startswith("  - `")]
    ents = [ln for ln in text.split("\n") if ln.startswith("  - `")]
    out, used = list(head), sum(len(x) + 1 for x in head)
    kept = 0
    for ln in ents:
        if used + len(ln) + 1 > max_chars:
            break
        out.append(ln)
        used += len(ln) + 1
        kept += 1
    if kept < len(ents):
        out.append(f"  - ……另有 {len(ents) - kept} 个低频实体未列出，按正文原名稳定登记（完整词典见 entity_glossary.md）")
    return "\n".join(out)


def verify_keywords_in_manuscript(chapters: list, keywords: list, max_hits_per_kw: int = 12) -> dict:
    """0-Token 全书关键词精确检索（Reduce→Verifier 前置门，彻底消灭 Map 漏记导致的假烂尾伏笔/假蒸发误报）。"""
    clean_kws = list(dict.fromkeys([str(k).strip() for k in (keywords or []) if len(str(k).strip()) >= 2]))
    results = []
    for kw in clean_kws:
        total_hits = 0
        chap_set = []
        samples = []
        for ch in chapters:
            c_cnt = ch["body"].count(kw)
            if c_cnt <= 0:
                continue
            total_hits += c_cnt
            chap_set.append({"volume": ch["volume"], "chapter": ch["chapter"], "global_idx": ch["global_idx"], "count": c_cnt, "file": ch["file"]})
            if len(samples) < max_hits_per_kw:
                for ln_no, ln in enumerate(ch["lines"], 1):
                    if kw in ln:
                        samples.append({
                            "volume": ch["volume"], "chapter": ch["chapter"],
                            "file": ch["file"], "line": ln_no, "snippet": ln.strip()[:56],
                        })
                        if len(samples) >= max_hits_per_kw:
                            break
        results.append({
            "keyword": kw,
            "total_hits": total_hits,
            "chapter_count": len(chap_set),
            "first_chapter": chap_set[0] if chap_set else None,
            "last_chapter": chap_set[-1] if chap_set else None,
            "chapters": [f"卷{x['volume']}ch{x['chapter']}({x['count']})" for x in chap_set[:24]],
            "samples": samples,
        })
    return {"keyword_count": len(clean_kws), "results": results}


def pick_volume_mid_troughs(vol_chapters: list, count: int = 2) -> list:
    """选出单卷中段（排除开篇 3 章与收尾 3 章）叙事驱动力最低的 1–2 章作为中段注水/低谷抽样。"""
    if len(vol_chapters) <= 6:
        return []
    mid = vol_chapters[3:-3]
    scored = []
    for ch in mid:
        sig = nt.measure_chapter_signals(ch["body"], is_text=True)
        v = sig["vector"]
        drive = round(v["tension"] + v["hook_intensity"] * 0.5 + v["action_density"] * 0.4 + v["dialogue_intensity"] * 0.3, 1)
        scored.append((drive, ch, sig))
    scored.sort(key=lambda x: (x[0], -x[1]["chars"]))
    picked = []
    for drive, ch, sig in scored[:max(1, count)]:
        picked.append({
            "chapter_obj": ch,
            "drive_score": drive,
            "tension": sig["vector"]["tension"],
            "hook_intensity": sig["vector"]["hook_intensity"],
            "info_density": sig["vector"]["info_density"],
        })
    return picked


def export_world_ledger_as_audit_md(cfg, out_path=None) -> dict:
    """原生 novel-forge v2 零耗直通捷径：直接从 ledger/events/*.jsonl 编译无损《全书状态总账》，跳过 LLM Map 反推。"""
    if not wk.has_world_ledger(cfg):
        return {"ok": False, "reason": "no_world_ledger"}
    events = wk.load_events(cfg)
    conn, violations, _ = wk.materialize(cfg)
    open_fs = conn.execute(
        "SELECT id, summary, planted_tick, target_min_tick, target_max_tick FROM foreshadowing WHERE status='OPEN' ORDER BY planted_tick"
    ).fetchall()
    paid_fs = conn.execute(
        "SELECT id, summary, planted_tick, payoff_tick FROM foreshadowing WHERE status='PAID_OFF' ORDER BY planted_tick"
    ).fetchall()
    dead_ents = conn.execute("SELECT name, died_tick FROM entities WHERE alive=0 ORDER BY died_tick").fetchall()
    conn.close()

    by_vol = defaultdict(list)
    for ev in events:
        by_vol[int(ev.get("volume", 1))].append(ev)

    title = str((cfg.book or {}).get("title") or "未命名长篇")
    lines = [
        f"# 《{title}》全书状态总账（v2 事件流 0-Token 确定性直出｜{len(events)} 条原子事件）",
        "",
        f"- 确定性世界不变量违规：{len(violations)} 条｜未回收伏笔：{len(open_fs)} 条｜已回收伏笔：{len(paid_fs)} 条｜已退场实体：{len(dead_ents)} 人",
        "",
    ]
    if open_fs:
        lines += ["## 未回收伏笔总表（OPEN）", ""]
        for fid, sm, pt, tmin, tmax in open_fs:
            lines.append(f"- `[OPEN]` `{fid}`（埋于 tick={pt}｜预期窗 {tmin}-{tmax}）：{sm}")
        lines.append("")
    if dead_ents:
        lines += ["## 已退场/死亡实体表", ""]
        lines.append("- " + "、".join(f"{nm}(tick={dt})" for nm, dt in dead_ents))
        lines.append("")

    vol_ledgers = {}
    for v in sorted(by_vol):
        v_lines = [f"## 第{num_to_cn(v)}卷原子事件流（{len(by_vol[v])} 条）", ""]
        for ev in by_vol[v]:
            ch_tag = f"[卷{v} 第{ev.get('chapter', 0)}章]"
            p_short = json.dumps(ev.get("payload") or {}, ensure_ascii=False)[:140]
            v_lines.append(f"- {ch_tag} `{ev.get('event_id', '')}` **{ev.get('type', '')}** actor={ev.get('actor', '')} target={ev.get('target', '')}｜{p_short}")
        vol_ledgers[v] = "\n".join(v_lines) + "\n"
        lines.extend(v_lines + [""])

    full_text = "\n".join(lines).rstrip() + "\n"
    dest = Path(out_path) if out_path else (cfg.path("reports_dir") / "qc" / "full-book-ledger.md")
    if not dest.is_absolute():
        dest = cfg.root / dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(full_text, encoding="utf-8", newline="\n")
    return {
        "ok": True,
        "path": cfg.rel_posix(dest),
        "abs_path": str(dest),
        "event_count": len(events),
        "violations": violations,
        "vol_ledgers": vol_ledgers,
    }


def export_qc_prompt_kit(cfg, out_dir=None, total_chars: int = 0, total_chapters: int = 0, glossary_md: str = "") -> dict:
    """导出针对本作参数校准的完整完本质检提示词包（三轮漏斗法 + 400万字四阶段 Map-Reduce）。"""
    dest = Path(out_dir) if out_dir else (cfg.path("reports_dir") / "qc" / "prompts")
    if not dest.is_absolute():
        dest = cfg.root / dest
    dest.mkdir(parents=True, exist_ok=True)

    title = str((cfg.book or {}).get("title") or "未命名长篇")
    prot = str((cfg.book or {}).get("protagonist") or "主角")
    genre = str((cfg.qc or {}).get("genre") or "通用长篇")
    audience = str((cfg.qc or {}).get("target_audience") or "核心目标读者")
    selling = str((cfg.qc or {}).get("core_selling_points") or "剧情张力、世界观自洽与人物弧光")
    tone = str((cfg.qc or {}).get("reader_risk_tone") or "克制写实、逻辑自洽")
    chunk_sz = int((cfg.qc or {}).get("map_chunk_chars", 20000))
    scale_mode = "四阶段 Map-Reduce 工业级模式（推荐，>20万字）" if total_chars >= 200000 or total_chapters >= 60 else "三轮漏斗法（中短篇/单卷）"
    glossary_blk = ("\n## 全局规范实体与别名词典（严禁跨批别名分裂）\n\n" + glossary_md.strip() + "\n") if glossary_md else ""

    files_spec = {
        "README_执行指南.md": (
            f"# 《{title}》完本质检提示词执行指南\n\n"
            f"- 作品基线：主角 `{prot}`｜题材 `{genre}`｜目标读者 `{audience}`｜核心卖点 `{selling}`\n"
            f"- 实测规模：{total_chapters} 章 / {total_chars:,} 字 → 建议模式：**{scale_mode}**\n\n"
            "## 三条实操避坑铁律\n"
            "1. **独立开启新对话窗口**：各轮次/各卷务必分独立窗口运行，防止上下文注意力稀释与“顺从偏见”。\n"
            "2. **原文核对防 AI 幻觉**：所有“吃书/未回收伏笔”均须先按章号回查原文核实，绝不盲目删改。\n"
            "3. **保留作者“毛边感”**：微观精修只采纳逻辑、视角、重复词与标点修正，有个人特色的句式果断保留。\n\n"
            "## 文件清单\n"
            "- `01_round1_macro_logic.md` — 第一轮：全局逻辑与伏笔排雷（宏观一审）\n"
            "- `02_round2_character_experience.md` — 第二轮：人物弧光与阅读体验审读（中观二审）\n"
            "- `03_round3_micro_polish.md` — 第三轮：逐章精修与文本质感质检（微观三审，每次 3–5 章）\n"
            "- `04_mapreduce_stage1_map.md` — 百万字 Stage 1：2 万字（约 6–8 章）切片建账（含全局规范实体词典防别名分裂）\n"
            "- `05_mapreduce_stage2_reduce.md` — 百万字 Stage 2：全书状态总账六大绝症终审（含 0-Token 关键词检索前置排幻觉）\n"
            "- `06_mapreduce_stage3_volume_exam.md` — 百万字 Stage 3：单卷 4 拼体验体检（账本+开篇3章+中段低谷1–2章+高潮3章）\n"
        ),
        "01_round1_macro_logic.md": (
            f"# 第一轮：全局逻辑与伏笔排雷（《{title}》宏观一审）\n\n"
            "## 角色设定\n"
            "你是一位以严苛、严谨著称的资深小说终审编辑，擅长从长篇文本中精准揪出逻辑硬伤、设定冲突和结构漏洞。\n\n"
            "## 核心任务\n"
            f"我将提供《{title}》已完本正文（或整卷内容）。请你通读全文，**严禁客套、严禁空泛夸奖**，只输出客观的缺陷诊断报告。\n\n"
            "## 质检维度（逐项核查）\n"
            "1. **世界观与设定冲突（吃书）**：力量体系、规则、物品功能、地理距离、组织架构是否前后自相矛盾？\n"
            "2. **时间线与空间逻辑**：事件先后顺序、季节/天气变化、赶路耗时、伤势恢复速度是否合理？有无断手后双持之类的穿帮？\n"
            "3. **伏笔与支线回收**：列出明显埋下但直到结局仍未回收的伏笔、中途莫名消失的重要配角或道具。\n"
            "4. **剧情因果与机械降神**：核心冲突解决是否依赖巧合、反派降智、或毫无铺垫的新外挂？\n"
            "5. **宏观节奏与结构**：哪些章节明显“灌水”（删掉不影响主线与人物）？高潮前铺垫是否足够？结局是否仓促或跑题？\n\n"
            "## 输出要求\n"
            "- 必须用 Markdown 表格输出：`| 问题类型 | 严重程度(高/中/低) | 具体章回与位置 | 冲突细节（引用或精准概括前后原文） | 具体修改方向 |`。\n"
            "- 无明显硬伤的维度直接注明“未发现明显硬伤”，严禁凑数。\n"
            "- 最后用不超过 300 字总结本书在**结构层面最致命的 3 个硬伤**。\n"
        ),
        "02_round2_character_experience.md": (
            f"# 第二轮：人物弧光与阅读体验审读（《{title}》中观二审）\n\n"
            "## 角色设定\n"
            "你是一位深谙读者心理的毒舌出版/网文主编。目标是评估作品能否留住读者，找出所有会导致“弃书”或“出戏”的体验痛点。\n\n"
            "## 作品基本信息（已由 novel.config.json 自动校准）\n"
            f"- 书名与主角：《{title}》（主角：{prot}）\n"
            f"- 题材类型：{genre}\n"
            f"- 目标读者：{audience}\n"
            f"- 核心卖点：{selling}\n"
            f"- 叙事基调：{tone}\n\n"
            "## 质检维度\n"
            "1. **开篇留存测试（黄金前 3 章）**：是否迅速建立核心悬念或主角魅力？入戏是否太慢？设定倾倒是否过密劝退？\n"
            "2. **人物一致性与 OOC**：主角与核心配角行为是否始终符合性格底色与核心动机？指出强行降智、变圣母或突然黑化的桥段。\n"
            "3. **配角立体度**：反派、盟友、感情线对象是否沦为工具人？反派动机是否站得住脚？\n"
            "4. **情绪价值与爽点/痛点兑现**：期待感管理如何？高潮爆发是否到位，还是铺垫过长导致泄气？高潮或至亲受创瞬间主角是否过度“冷感/工具化”，缺少半拍人味或生理卸力停顿？\n"
            "5. **潜在雷点与反模式排查**：以目标读者视角指出可能引发不适、三观争议或弃书冲动的情节，重点检查是否存在“后台台账/家当报菜名入侵正文”“标志物/动作宏高频机械复读”或平台审核高敏直白描写（贴合本作基调，勿用异题材标准误杀）。\n\n"
            "## 输出要求\n"
            "- 每一条批评必须定位到具体章节、人物事件，说明“为什么读者在这里会出戏/想弃书”。\n"
            "- 为核心人物各用一句话总结“开局状态 → 核心转折 → 结局状态”，评估弧光完整性。\n"
            "- 给出 **3 个最具性价比的修改建议**（改动成本低、观感提升大）。\n"
        ),
        "03_round3_micro_polish.md": (
            f"# 第三轮：逐章精修与文本质感质检（《{title}》微观三审 · 每次仅喂 3–5 章）\n\n"
            "## 角色设定\n"
            "你是一位文字洁癖极重的资深文字编辑，专注于打磨阅读流畅度、画面感与文学质感。\n"
            "**纪律**：保留作者个人“毛边感”与文风指纹，只修硬伤、视角穿帮、抽象干瘪与高频重复，绝不把文本洗成四平八稳的翻译腔。\n\n"
            "## 质检清单\n"
            "1. **视角偏移（POV 混乱）**：第三人称限制视角或第一人称下，是否突兀跳入他人内心独白？\n"
            "2. **过度解释（Tell, Don't Show）**：标出用抽象形容词总结情绪而非动作/神态/环境呈现的段落。\n"
            "3. **对话同质化与播音腔**：各角色说话是否像同一个人？有无违背时代/身份的书面语或翻译腔？\n"
            "4. **高频词与句式重复**：揪出短距离反复出现的口头禅、惯用动词、标志物动作宏（三件套机械复读）与雷同句式。\n"
            "5. **冗余与信息密度**：标出可删减的废话段、后台台账/家当报菜名式盘点、重复交代的已知信息与拖沓过渡。\n"
            "6. **基础硬伤**：错别字、病句、标点误用、人名/称呼笔误。\n\n"
            "## 输出格式（按章节顺序）\n"
            "1. **问题清单**：`[原文摘录]` → `[问题类型]` → `[修改示范（直接给出重写后的句子）]`。\n"
            "2. **本章微调建议**：2–3 句话评价本章节奏感与章末钩子是否合格。\n"
        ),
        "04_mapreduce_stage1_map.md": (
            f"# 百万字 Stage 1：切片建账提示词（《{title}》Map 降维提取 · 每批约 {chunk_sz:,} 字 / 6–8 章）\n\n"
            "## 角色\n"
            "你是一名极其严谨的小说档案管理员，负责将长篇正文转化为零遗漏的结构化状态账本，供后续全局逻辑查错。\n\n"
            "## 核心原则\n"
            "- **绝对忠于原文**：只记正文明确出现的信息，严禁脑补或润色。\n"
            "- **强制锚点**：每条记录必须精确标注所属章号（如 `[卷1 第142章]`）。\n"
            "- **统一规范名**：出现人物昵称/职务/代号时，一律对照下方词典折算为规范名，严禁把同一人拆成多条。\n"
            "- **信息压缩**：忽略纯打斗过程和日常水字数，只提“状态变化”与“硬设定”。\n"
            f"{glossary_blk}\n"
            "## 提取格式\n"
            "### 1. 主线事件与时间线\n- `[章号]` 时间锚点（年/季/耗时）｜地点｜核心事件（限 1 句话概括因果）\n"
            "### 2. 核心人物状态变更（只记发生变化的项）\n"
            "- 实力/境界/职位变更、身体/生死状态、关键关系变动、持有关键道具/资产\n"
            "### 3. 新抛出/被改写的核心设定\n- `[章号]` 设定名称：具体规则、限制条件、代价、冷却或数值\n"
            "### 4. 伏笔与悬念追踪（必附 1–2 个精确检索词供下游 0-Token grep 核实）\n"
            "- **[新埋伏笔]** `[章号]` 简述悬念｜检索词：`词1/词2`\n"
            "- **[回收伏笔]** `[章号]` 回收了此前哪个悬念与结果｜检索词：`词1/词2`\n"
            "### 5. 本批次疑似局部异常（如有）\n- `[章号]` 本批内部前后矛盾、人名笔误或时间错乱\n"
        ),
        "05_mapreduce_stage2_reduce.md": (
            f"# 百万字 Stage 2：全局对账排雷提示词（《{title}》Reduce 宏观终审）\n\n"
            "## 角色\n"
            "你是一位专攻百万字超长篇的逻辑审计总监。我将提供全书的《全书状态总账》（若总账 >14 万字，自动拆“人物与战力时间线”“伏笔与套路结局线”分两次跑；硬逻辑异常先以 0-Token 扫雷报告为准，你重点审计语义级吃书与结构硬伤）。\n\n"
            "## 必查的 6 类超长篇绝症\n"
            "1. **战力与数值通胀/吃书**：前中后期同类境界、技能、道具标准打架或早期设定被遗忘/推翻。\n"
            "2. **人物“蒸发”与“诈尸”**：前期重点刻画却中后期无结局彻底消失的重要配角；或已死/重伤/异地人物无理由登场。\n"
            "3. **烂尾伏笔清单**：比对所有 `[新埋伏笔]` 与 `[回收伏笔]`，列出直到结局都无下文的坑，按主线影响排序。\n"
            "4. **时间线与年龄账目错乱**：全书跨度、角色年龄增长、历史事件距今年份算术错误。\n"
            "5. **“换地图复读机”检测**：指出哪几卷的冲突骨架、反派套路、升级流程高度雷同引发审美疲劳。\n"
            "6. **核心设定与结局自洽性**：大结局终极真相或最终决战是否与前几百章底层世界观根本冲突？\n\n"
            "## 输出规范\n"
            "- 分 6 块以表格输出：`| 严重度(S/A/B) | 涉及章节区间 | 冲突详情（并列前后矛盾点） | 最小成本修补方案 | 核实检索词 |`。\n"
            "- **先核后改**：所有 S/A 条目须先运行 `ctx.py qc-grep --keywords <核实检索词>` 回查正文，排除 Map 漏记导致的假阳性。\n"
            "- **最小成本原则**：优先给出“局部加一两段补丁/微调台词即可圆回来”的修补方案，除非无解，勿建议重写整卷。\n"
        ),
        "06_mapreduce_stage3_volume_exam.md": (
            f"# 百万字 Stage 3：单卷节奏与爽感体检（《{title}》中观 4 拼抽检）\n\n"
            "## 输入材料（4 拼结构，堵死中段注水盲区）\n"
            "每卷独立窗口输入：**①该卷状态账本 + ②该卷开篇 3 章 + ③本卷中段张力最低/疑似灌水抽样 1–2 章 + ④该卷最高潮 3 章**（第 1 卷额外执行黄金前 3 章留存测试）。\n\n"
            "## 诊断维度\n"
            "1. **本卷存在价值与中段检视**：若将本卷砍掉 30% 篇幅，主线是否受损？结合中段抽样章判断究竟是“健康呼吸留白”还是“无效注水/弃书低谷”。\n"
            "2. **期待感与高潮兑现**：高潮爆发力是否配得上前期铺垫？有无前期拉满、结局泄气？\n"
            "3. **人物弧光与 OOC**：对比主角卷初与卷末状态，是否有实质成长或心境变化？有无强行降智、或因过度理性显得冷感割裂？\n"
            "4. **单卷反派与反模式评估**：核心反派压迫感够不够？动机是否脸谱化？是否存在台账流水账入侵正文或标志物动作宏复读？\n\n"
            "## 输出要求\n"
            "- 精确到章节区间，给出本卷 **阅读体验评分（1–10 分）** 与最致命的 2 个扣分项。\n"
            "- 给出可直接落地的**删减/增补清单**。\n"
        ),
    }

    written = []
    for fname, content in files_spec.items():
        fp = dest / fname
        fp.write_text(content, encoding="utf-8", newline="\n")
        written.append(cfg.rel_posix(fp))
    return {"output_dir": cfg.rel_posix(dest), "files": written}


def detect_platform_risk_words(chapters: list, risk_words=None, whitelist=None) -> dict:
    """0-Token 平台审核高敏词初筛（仅提示不硬阻塞，支持上下文白名单过滤常见误报）。"""
    words = [str(w).strip() for w in (risk_words or []) if str(w).strip()]
    wl = [str(x).strip() for x in (whitelist or []) if str(x).strip()]
    if not words:
        return {"hit_count": 0, "chapter_count": 0, "by_word": {}, "hits": []}
    hits = []
    by_word = Counter()
    ch_set = set()
    for ch in chapters:
        raw_lines = ch.get("lines") or str(ch.get("body") or "").split("\n")
        for lno, ln in enumerate(raw_lines, 1):
            masked = ln
            for ok_phrase in wl:
                if ok_phrase in masked:
                    masked = masked.replace(ok_phrase, "")
            for w in words:
                cnt = masked.count(w)
                if cnt > 0:
                    by_word[w] += cnt
                    ch_set.add((ch["volume"], ch["chapter"]))
                    hits.append({
                        "volume": ch["volume"],
                        "chapter": ch["chapter"],
                        "file": ch["file"],
                        "line": lno,
                        "word": w,
                        "snippet": ln.strip()[:80],
                    })
    return {
        "hit_count": sum(by_word.values()),
        "chapter_count": len(ch_set),
        "by_word": dict(by_word.most_common()),
        "hits": hits[:120],
    }


DEFAULT_AI_CLICHE_PATTERNS = [
    ("不是X而是Y", r"(?:并)?不是[^。！？\n]{1,35}[，,；]?\s*而是"),
    ("不是X是Y", r"不是[^，。！？；\n]{1,25}[，,]\s*是[^，。！？；\n]{1,25}"),
    ("不是X。是Y", r"不是[^。！？\n]{1,25}。\s*是[^。！？\n]{1,25}"),
    ("不是X。而是Y", r"不是[^。！？\n]{1,25}。\s*而是"),
    ("并非X而是Y", r"并非[^。！？\n]{1,35}[，,；]?\s*而是"),
    ("并非X是Y", r"并非[^，。！？；\n]{1,25}[，,]\s*是[^，。！？；\n]{1,25}"),
    ("不再是X而是Y", r"不再是[^。！？\n]{1,30}[，,]?\s*(?:而是|是)"),
    ("不只是X更是Y", r"不[只仅]是[^。！？\n]{1,30}[，,]?\s*更是"),
    ("没有X只有Y", r"没有[^。！？\n]{1,28}[，,]\s*只有"),
    ("既不是X也不是Y", r"既不是[^。！？\n]{1,25}[，,]?\s*也不是"),
    ("与其说X不如说Y", r"与其说[^。！？\n]{1,25}[，,]?\s*不如说"),
    ("一种X的Y", r"一种(?:近乎|类似|难以|无法|莫名|诡异|奇异|奇特|冰冷|沉重|压抑|微妙|说不清)[^，。！？\n]{1,14}的"),
    ("某种X的Y", r"某种(?:近乎|类似|难以|无法|莫名|诡异|奇异|微妙|未知|无形|更深|意义|程度)[^，。！？\n]{0,12}"),
    ("仿佛/宛如腔", r"仿佛在|仿佛要|仿佛连|宛如一[道座把张只个]"),
    ("那一刻/这一刻", r"[那这]一刻"),
    ("无声地/悄无声息", r"无声地|悄无声息"),
    ("套话微动作", r"瞳孔(?:骤缩|微缩|猛地一缩)|(?:身形|身体|心头|眼神)微微一震|心头一凛|倒吸一口凉气|嘴角(?:勾起|扬起|扯出|泛起)一[抹丝道]|(?:眼中|眼底|眸中)闪过一[丝抹道]|深吸了?一口气|喉结(?:微动|滚动)"),
    ("像一道无形的", r"像(?:一把|一道|一张|一只|一根)?无形的"),
]


def _compile_ai_cliche_patterns(custom_patterns=None) -> list:
    specs = list(DEFAULT_AI_CLICHE_PATTERNS)
    for item in (custom_patterns or []):
        if isinstance(item, dict) and item.get("name") and item.get("pattern"):
            specs.append((str(item["name"]), str(item["pattern"])))
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            specs.append((str(item[0]), str(item[1])))
    compiled = []
    for name, pat in specs:
        try:
            compiled.append((name, re.compile(pat)))
        except re.error:
            continue
    return compiled


def detect_ai_cliches(chapters: list, custom_patterns=None, max_samples: int = 120) -> dict:
    """0-Token 高频 AI 句式与套话探针（仅作可读性提示项，不硬阻塞，由作者决定是否清洗）。"""
    compiled = _compile_ai_cliche_patterns(custom_patterns)
    by_type = Counter()
    ch_hits_map = {}
    samples = []

    for ch in chapters:
        raw_lines = ch.get("lines") or str(ch.get("body") or "").split("\n")
        ch_hits = []
        for lno, ln in enumerate(raw_lines, 1):
            if lno == 1 and ln.strip().startswith("#"):
                continue
            for name, rx in compiled:
                for m in rx.finditer(ln):
                    by_type[name] += 1
                    snip = ln[max(0, m.start() - 12):min(len(ln), m.end() + 16)].strip()
                    rec = {
                        "volume": ch["volume"],
                        "chapter": ch["chapter"],
                        "file": ch["file"],
                        "line": lno,
                        "type": name,
                        "match": m.group(0),
                        "snippet": snip,
                    }
                    ch_hits.append(rec)
                    if len(samples) < max_samples:
                        samples.append(rec)
        if ch_hits:
            ch_hits_map[(ch["volume"], ch["chapter"])] = ch_hits

    return {
        "hit_count": sum(by_type.values()),
        "chapter_count": len(ch_hits_map),
        "by_type": dict(by_type.most_common()),
        "samples": samples,
        "by_chapter": ch_hits_map,
    }


def build_length_deai_plan(
    cfg,
    source=None,
    volumes=None,
    min_chars: int = None,
    target_buffer: int = 120,
    out_json=None,
) -> dict:
    """0-Token 生成全书短章补齐 + 去 AI 句式互斥分卷清单（供 workflows/length_deai_polish.py 消费）。"""
    loaded = load_manuscript_chapters(cfg, source=source, volumes=volumes)
    chapters = loaded["chapters"]
    threshold = int(min_chars if min_chars is not None else (cfg.style or {}).get("prose_chars_min", 2000))
    buf = max(0, int(target_buffer))
    custom_pats = (cfg.qc or {}).get("ai_cliche_patterns") or []
    ai_res = detect_ai_cliches(chapters, custom_patterns=custom_pats, max_samples=5000)
    ch_hits_map = ai_res["by_chapter"]

    by_vol = {}
    total_short = 0
    total_ai_only = 0
    for ch in chapters:
        v_key = f"卷{ch['volume']}"
        bucket = by_vol.setdefault(v_key, {"volume": ch["volume"], "short_chapters": [], "ai_only_chapters": []})
        hits = ch_hits_map.get((ch["volume"], ch["chapter"]), [])
        compact_hits = [{"line": h["line"], "type": h["type"], "snippet": h["snippet"]} for h in hits]
        p_chars = int(ch["platform_chars"]) if "platform_chars" in ch else _platform_cjk_alnum_count(ch.get("body_paras") or "")
        if ch["chars"] < threshold:
            total_short += 1
            bucket["short_chapters"].append({
                "volume": ch["volume"],
                "chapter": ch["chapter"],
                "title": ch["title"],
                "file": ch["file"],
                "chars": ch["chars"],
                "platform_chars": p_chars,
                "need": max(buf, (threshold + buf) - ch["chars"]),
                "target_min": threshold + buf,
                "ai_hits": compact_hits,
            })
        elif compact_hits:
            total_ai_only += 1
            bucket["ai_only_chapters"].append({
                "volume": ch["volume"],
                "chapter": ch["chapter"],
                "title": ch["title"],
                "file": ch["file"],
                "chars": ch["chars"],
                "platform_chars": p_chars,
                "ai_hits": compact_hits,
            })

    plan = {
        "schema": "novel-forge.length_deai_plan.v1",
        "title": str((cfg.book or {}).get("title") or "未命名长篇"),
        "min_chars": threshold,
        "target_buffer": buf,
        "total_chapters": len(chapters),
        "short_count": total_short,
        "ai_only_count": total_ai_only,
        "union_count": total_short + total_ai_only,
        "ai_hit_count": ai_res["hit_count"],
        "ai_by_type": ai_res["by_type"],
        "volumes": by_vol,
    }
    if out_json:
        p = Path(out_json)
        if not p.is_absolute():
            p = cfg.root / p
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        plan["plan_path"] = cfg.rel_posix(p)
    return plan


def sweep_manuscript(cfg, source=None, volumes=None, write_reports: bool = True) -> dict:
    """完本全书 0-Token 综合扫雷引擎（覆盖 90% 自动化机械排查 + 黄金 10% 分流 + 人物蒸发 + 形近漂移 + 微观探针）。"""
    loaded = load_manuscript_chapters(cfg, source=source, volumes=volumes)
    chapters = loaded["chapters"]

    min_c = int((cfg.style or {}).get("prose_chars_min", 2000))
    max_c = int((cfg.style or {}).get("prose_chars_max", 8000))
    pov_mode = str((cfg.book or {}).get("pov_mode") or "third_limited")
    prot = str((cfg.book or {}).get("protagonist") or "")
    watch_words = (cfg.qc or {}).get("tic_watch_words")
    tic_thresh = int((cfg.qc or {}).get("tic_repeat_threshold", 5))

    registered_names, auto_mined_names, dead_names, _ = _collect_registered_entities(cfg, chapters)
    all_cast = registered_names | auto_mined_names
    alias_map = _alias_to_canon_map(cfg)

    length_report = detect_length_outliers(chapters, min_chars=min_c, max_chars=max_c)
    name_drift = detect_entity_drift(chapters, registered_names, auto_mined_names, known_aliases=set(alias_map))
    tic_heatmap = detect_tic_heatmap(chapters, watch_words=watch_words, threshold=tic_thresh, entity_names=all_cast)
    micro_signals = detect_micro_prose_signals(
        chapters, pov_mode=pov_mode, default_pov=prot, known_cast=all_cast, alias_map=alias_map,
    )
    evaporation = detect_character_evaporation(chapters, all_cast, dead_names=dead_names, alias_map=alias_map)
    golden = select_golden_10_and_filler_risks(chapters, cfg)
    platform_risks = detect_platform_risk_words(
        chapters,
        risk_words=(cfg.qc or {}).get("platform_risk_words"),
        whitelist=(cfg.qc or {}).get("platform_risk_whitelist"),
    )
    ai_cliches_raw = (
        detect_ai_cliches(chapters, custom_patterns=(cfg.qc or {}).get("ai_cliche_patterns"))
        if (cfg.qc or {}).get("ai_cliche_scan_enabled", True)
        else {"hit_count": 0, "chapter_count": 0, "by_type": {}, "samples": []}
    )
    ai_cliches = {
        "hit_count": ai_cliches_raw["hit_count"],
        "chapter_count": ai_cliches_raw["chapter_count"],
        "by_type": ai_cliches_raw["by_type"],
        "samples": ai_cliches_raw["samples"],
    }

    world_violations = []
    if wk.has_world_ledger(cfg):
        try:
            conn, world_violations, _ = wk.materialize(cfg)
            conn.close()
        except Exception:
            pass

    hard_blocker_count = (
        len(loaded["missing_chapters"])
        + len(loaded["duplicate_chapters"])
        + len(loaded["sequence_jumps"])
        + len(length_report["hard_violations"])
        + micro_signals["typography_blocker_count"]
        + len(world_violations)
    )
    advisory_count = (
        len(length_report["statistical_outliers"])
        + len(name_drift)
        + tic_heatmap["hot_chapter_count"]
        + micro_signals["pov_drift_count"]
        + micro_signals["tell_dont_show_count"]
        + micro_signals["typography_warning_count"]
        + len(evaporation)
        + golden["filler_suspect_count"]
    )

    total_chars = length_report["stats"].get("total_chars", 0)
    recommended_mode = "MAP_REDUCE_4STAGE" if (total_chars >= 200000 or len(chapters) >= 60) else "FUNNEL_3ROUND"

    report = {
        "schema": "novel-forge.manuscript_sweep.v1",
        "title": str((cfg.book or {}).get("title") or "未命名长篇"),
        "source_mode": loaded["mode"],
        "recommended_qc_mode": recommended_mode,
        "ok_hard_gates": hard_blocker_count == 0 and len(chapters) > 0,
        "hard_blocker_count": hard_blocker_count,
        "advisory_count": advisory_count,
        "sequence": {
            "missing_chapters": loaded["missing_chapters"],
            "duplicate_chapters": loaded["duplicate_chapters"],
            "sequence_jumps": loaded["sequence_jumps"],
        },
        "length": length_report,
        "entity_drift": name_drift,
        "tic_heatmap": tic_heatmap,
        "micro_signals": micro_signals,
        "character_evaporation": evaporation,
        "golden_10": golden,
        "platform_risks": platform_risks,
        "ai_cliches": ai_cliches,
        "world_kernel_violations": world_violations,
        "cast_discovered_count": len(all_cast),
    }

    if write_reports:
        qdir = cfg.path("reports_dir") / "qc"
        qdir.mkdir(parents=True, exist_ok=True)
        jpath = qdir / "manuscript-sweep.json"
        mpath = qdir / "manuscript-sweep.md"
        jpath.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        mpath.write_text(_format_sweep_markdown(report), encoding="utf-8", newline="\n")
        report["report_json"] = cfg.rel_posix(jpath)
        report["report_md"] = cfg.rel_posix(mpath)
    return report


def _format_sweep_markdown(r: dict) -> str:
    st = r["length"].get("stats") or {}
    lines = [
        f"# 《{r['title']}》完本全书 0-Token 扫雷与二八分层报告",
        "",
        f"- 建议质检模式：**{r['recommended_qc_mode']}**｜总章数：{st.get('total_chapters', 0)}｜总字数：{st.get('total_chars', 0):,}（平台纯汉数：{st.get('total_platform_chars', 0):,}）",
        f"- 字数分布：均值 {st.get('mean', 0)}｜中位数 {st.get('median', 0)}｜标准差 {st.get('std', 0)}｜最小 {st.get('min', 0)}｜最大 {st.get('max', 0)}",
        f"- 硬阻塞项：{r['hard_blocker_count']} 条｜风格/体验提示项：{r['advisory_count']} 条｜已识别实体：{r['cast_discovered_count']} 个",
        "",
        "## 一、序列完整性与字数异常",
        f"- 缺章：{len(r['sequence']['missing_chapters'])}｜重复章号：{len(r['sequence']['duplicate_chapters'])}｜跳号断层：{len(r['sequence']['sequence_jumps'])}",
        f"- 硬字数超界：{len(r['length']['hard_violations'])} 章｜统计学离群章：{len(r['length']['statistical_outliers'])} 章｜平台全勤断档风险：{st.get('platform_under_min_count', 0)} 章",
    ]
    for o in r["length"]["statistical_outliers"][:15]:
        lines.append(f"  - [{o['kind']}] 卷{o['volume']} ch{o['chapter']}（{o['file']}）：{o['chars']} 字（平台纯汉数 {o.get('platform_chars', 0)}｜全书中位 {o['median']}）")
    for pr in (r["length"].get("platform_under_min_risks") or [])[:15]:
        lines.append(f"  - [PLATFORM_UNDER_MIN] 卷{pr['volume']} ch{pr['chapter']}（{pr['file']}）：含标点 {pr['chars']} 字 / 平台纯汉数 {pr['platform_chars']} 字（距 {pr['limit']} 差 {pr['gap']} 字）")

    lines += ["", f"## 二、人名/专名形近漂移嫌疑（{len(r['entity_drift'])} 组）"]
    for d in r["entity_drift"][:25]:
        h0 = d["hits"][0] if d["hits"] else {}
        loc = f"卷{h0.get('volume')} ch{h0.get('chapter')} L{h0.get('line', 0):03d}" if h0 else ""
        lines.append(f"- `{d['canonical']}`（{d['canonical_count']}次）↔ 疑似笔误 **`{d['suspect']}`**（{d['suspect_count']}次｜{d['kind']}｜首见 {loc}：`{h0.get('snippet', '')}`）")

    th = r["tic_heatmap"]
    lines += ["", f"## 三、单章高频口头禅与水词热力图（命中 {th['hot_chapter_count']} 章，阈值 ≥{th['threshold']} 次/章）"]
    if th["global_top_tics"]:
        lines.append("- 全书高频观察词：" + "、".join(f"「{x['term']}」×{x['total']}" for x in th["global_top_tics"][:12]))
    for hc in th["hot_chapters"][:20]:
        tags = "、".join(f"「{x['term']}」×{x['count']}" for x in hc["hotspots"][:5])
        lines.append(f"- 卷{hc['volume']} ch{hc['chapter']}（{hc['file']}）：{tags}")

    ms = r["micro_signals"]
    lines += [
        "",
        "## 四、微观文本质感与排版扫描（0-Token 探针）",
        f"- 排版/标点硬伤：{ms['typography_blocker_count']} 处｜排版提示（连续感叹/问号、Tab、空行）：{ms['typography_warning_count']} 处",
        f"- POV 限知视角偏移嫌疑：{ms['pov_drift_count']} 处｜Tell-Don't-Show 抽象情绪过度解释：{ms['tell_dont_show_count']} 处",
    ]
    for p in ms["pov_drift_alerts"][:15]:
        lines.append(f"  - [POV] 卷{p['volume']} ch{p['chapter']} L{p['line']:03d}（非视点「{p['actor']}」+{p['trigger']}）：{p['snippet']}")
    for t in ms["tell_dont_show_alerts"][:15]:
        lines.append(f"  - [Tell] 卷{t['volume']} ch{t['chapter']} L{t['line']:03d}（{t['phrase']}）：{t['snippet']}")

    lines += ["", f"## 五、正文级人物“蒸发”预警（{len(r['character_evaporation'])} 人）"]
    for ev in r["character_evaporation"][:20]:
        lines.append(f"- `{ev['name']}`：前中期出场 {ev['chapter_count']} 章，末次出现于 {ev['last_seen']}，此后末尾 {ev['silent_tail_chapters']} 章（{ev['silent_tail_pct']}%）彻底消失")

    g = r["golden_10"]
    lines += [
        "",
        f"## 六、二八分层：黄金 10% 精修队列（共 {g['golden_count']} 章，占全书 {g['golden_ratio_pct']}%，切为 {len(g['micro_batches'])} 批）",
        f"- 黄金前三章：{', '.join(g['golden_first_3'])}",
        f"- 低密度/灌水嫌疑章：{g['filler_suspect_count']} 章",
    ]
    for item in g["golden_queue"][:30]:
        lines.append(f"- 卷{item['volume']} ch{item['chapter']}《{item['title']}》（{item['chars']} 字）— {'、'.join(item['reasons'])}")

    pr = r.get("platform_risks") or {}
    if pr.get("hit_count", 0) > 0:
        lines += [
            "",
            f"## 七、平台审核高敏词初筛（提示项：命中 {pr['hit_count']} 处 / {pr['chapter_count']} 章，已按白名单排误报）",
            "- 词频统计：" + "、".join(f"「{w}」×{c}" for w, c in (pr.get("by_word") or {}).items()),
        ]
        for h in (pr.get("hits") or [])[:25]:
            lines.append(f"  - 卷{h['volume']} ch{h['chapter']} L{h['line']:03d}（{h['word']}）：{h['snippet']}")

    ac = r.get("ai_cliches") or {}
    if ac.get("hit_count", 0) > 0:
        lines += [
            "",
            f"## 八、高频 AI 句式与套话扫描（提示项：命中 {ac['hit_count']} 处 / {ac['chapter_count']} 章，可用 `ctx.py polish-plan` 生成清洗清单）",
            "- 句式分布：" + "、".join(f"「{k}」×{v}" for k, v in (ac.get("by_type") or {}).items()),
        ]
        for s in (ac.get("samples") or [])[:25]:
            lines.append(f"  - 卷{s['volume']} ch{s['chapter']} L{s['line']:03d} [{s['type']}]：{s['snippet']}")
    return "\n".join(lines) + "\n"


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Novel Forge 完本全书 0-Token 扫雷、Map 切片器与质检提示词工厂")
    ap.add_argument("--project", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("sweep", help="运行全书 0-Token 扫雷与二八分层（支持项目/单文件TXT/散章目录）")
    p1.add_argument("--source", default=None, help="可选：独立全本 .txt/.md 或散章目录路径")
    p1.add_argument("--volumes", default=None, help="卷范围，如 1-3")
    p1.add_argument("--no-write", action="store_true")
    p1.add_argument("--json", action="store_true")

    p2 = sub.add_parser("chunk", help="按 2 万字（约 6–8 章）章节边界切片并生成规范实体词典供 Map 建账")
    p2.add_argument("--source", default=None)
    p2.add_argument("--volumes", default=None)
    p2.add_argument("--chunk-chars", type=int, default=None)
    p2.add_argument("--out", default=None)
    p2.add_argument("--json", action="store_true")

    p3 = sub.add_parser("prompts", help="导出本作校准后的三轮漏斗 + 四阶段 Map-Reduce 完本质检提示词包")
    p3.add_argument("--out", default=None)
    p3.add_argument("--source", default=None)
    p3.add_argument("--volumes", default=None)
    p3.add_argument("--json", action="store_true")

    p4 = sub.add_parser("grep", help="0-Token 全书关键词精确检索（用于 Reduce 烂尾伏笔/人物蒸发前置排幻觉）")
    p4.add_argument("--keywords", required=True, help="逗号分隔的检索词列表")
    p4.add_argument("--source", default=None)
    p4.add_argument("--volumes", default=None)
    p4.add_argument("--json", action="store_true")

    a = ap.parse_args()
    cfg = load_config(a.project)

    if a.cmd == "sweep":
        res = sweep_manuscript(cfg, source=a.source, volumes=a.volumes, write_reports=not a.no_write)
        if a.json:
            print(json.dumps(res, ensure_ascii=False, indent=1))
        else:
            st = res["length"].get("stats") or {}
            print(
                f"完本 0-Token 扫雷完成：{st.get('total_chapters', 0)} 章 / {st.get('total_chars', 0):,} 字"
                f"｜推荐模式={res['recommended_qc_mode']}｜硬阻塞 {res['hard_blocker_count']}｜提示 {res['advisory_count']}"
                f"｜形近漂移 {len(res['entity_drift'])}｜人物蒸发 {len(res['character_evaporation'])}"
                f"｜黄金精修 {res['golden_10']['golden_count']} 章"
            )
            if res.get("report_md"):
                print(f"报告：{res['report_md']}")
        sys.exit(0 if res["ok_hard_gates"] else 2)

    if a.cmd == "chunk":
        loaded = load_manuscript_chapters(cfg, source=a.source, volumes=a.volumes)
        res = chunk_manuscript(cfg, loaded["chapters"], out_dir=a.out, target_chars=a.chunk_chars)
        if a.json:
            print(json.dumps(res, ensure_ascii=False, indent=1))
        else:
            print(f"Map 切片完成：{res['total_chapters']} 章 / {res['total_chars']:,} 字 → {res['batch_count']} 批（每批约 {res['target_chars']:,} 字）→ {res['manifest_path']}")
        return

    if a.cmd == "prompts":
        tot_ch, tot_c, g_md = 0, 0, ""
        try:
            loaded = load_manuscript_chapters(cfg, source=a.source, volumes=a.volumes)
            tot_ch = len(loaded["chapters"])
            tot_c = sum(c["chars"] for c in loaded["chapters"])
            g_md = build_canonical_entity_glossary(cfg, loaded["chapters"])["markdown"]
        except Exception:
            pass
        res = export_qc_prompt_kit(cfg, out_dir=a.out, total_chars=tot_c, total_chapters=tot_ch, glossary_md=g_md)
        if a.json:
            print(json.dumps(res, ensure_ascii=False, indent=1))
        else:
            print(f"完本质检提示词包已导出（{len(res['files'])} 份）→ {res['output_dir']}")
        return

    if a.cmd == "grep":
        loaded = load_manuscript_chapters(cfg, source=a.source, volumes=a.volumes)
        kws = [x.strip() for x in re.split(r"[，,\s/]+", a.keywords) if x.strip()]
        res = verify_keywords_in_manuscript(loaded["chapters"], kws)
        if a.json:
            print(json.dumps(res, ensure_ascii=False, indent=1))
        else:
            for item in res["results"]:
                print(f"「{item['keyword']}」：命中 {item['total_hits']} 次 / {item['chapter_count']} 章｜章位：{', '.join(item['chapters'][:10]) or '无'}")


if __name__ == "__main__":
    try:
        main()
    except ParamError as e:  # 参数错误（如反向卷区间）：一句中文提示并非零退出，不吐 traceback
        sys.exit(str(e))
