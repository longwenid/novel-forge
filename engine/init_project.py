# -*- coding: utf-8 -*-
"""Novel Forge 项目脚手架（零模型额度）：一键初始化 novel.config.json、目录结构与中性文档模板。

用法：
  python init_project.py --project <目录> --title "书名" --protagonist "主角名" \
      [--volumes 3] [--acts 5] [--chapters-per-act 18] [--start-year 2025] \
      [--currency "元,万元"] [--enable-canon] [--enable-special-ledger "系统名"] [--force]
"""
import argparse
import copy
import datetime
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config_loader import CONFIG_FILENAME, DEFAULT_CONFIG, num_to_cn  # noqa: E402


TEMPLATES = {
    "outline_master": """# 《{title}》总纲

## 核心定位与世界观

- 题材与基调：待填写
- 主角：{protagonist}
- 核心冲突：待填写

## 成长与关键落点

| 阶段 | 落点卷章 | 关键条件与代价 |
| --- | --- | --- |
| 第一阶段 | 卷一 ch1—ch30 | 待填写 |

## 分卷规划

| 卷次 | 卷名 | 年份/时间跨度 | 核心事件与目标 |
| --- | --- | --- | --- |
{vol_rows}
""",
    "series_seams": """# 《{title}》全书串联总表

## 一、卷际接缝总表

### 卷一接缝

| 栏 | 内容 |
| --- | --- |
| ① 时间与关键日期 | 开卷 {start_year}-01-01（ch1） |
| ④ 入场状态 | 主角初始状态 |
| ⑤ 事件骨架 | 1. 开端（ch1—ch18） |
| ⑦ 离场状态 | 卷末状态 |
| ⑧ 交给下一卷的钩子 | 悬念与伏笔 |
| 本卷禁写 | 无 |

## 三、人物接力表

| 人物 | 卷一 | 声纹要点 |
| --- | --- | --- |
| {protagonist} | 主角全程 | 待填写 |

## 四、伏笔接力账本

### 4.1 遗留接口落点

| 编号 | 线索 | 后卷落点 |
| --- | --- | --- |

### 4.2 新长线

| 编号 | 线索 | 埋设 | 加强 | 回收 | 说明 |
| --- | --- | --- | --- | --- | --- |

### 4.3 各卷短伏笔编号区间

| 卷 | 短伏笔区间 | 长线区间 |
| --- | --- | --- |
| 一 | S1—S20 | C1—C5 |

## 五、全书时间线

| 年-月 | 卷 | 事件 |
| --- | --- | --- |
| {start_year}-01 | 一 | 开卷 |

## 六、关键转折与代价节奏表

| 卷 | 节点 | 代价 | 后续呼应 |
| --- | --- | --- | --- |

## 七、待作者定项分配

| 编号 | 议题 | 所在卷 | 推荐默认 | 备选 | 状态 |
| --- | --- | --- | --- | --- | --- |
""",
    "ruling": """# 《{title}》口径裁定表

| 编号 | 涉及卷 | 议题 | 裁定口径 | 状态 |
| --- | --- | --- | --- | --- |
| Z-01 | 全书 | 叙事基调与视角 | 第三人称有限视角，严禁全知旁白 | 生效 |
""",
    "style_profile": """# 《{title}》文风档案（唯一真源）

> **冲突顺序**：口径裁定 > 本卷架构〇 > 本章细纲 > 本档案。
> **核心铁律**：**克制 ≠ 冰冷，硬核 ≠ 说明书，简洁 ≠ 碎句电报，润色 ≠ AI 满分作文腔。**

## 一、去 AI 味与真人笔法（读起来舒服的八条铁律）

1. **大白话讲事，砍掉四字成语堆砌**：每 500 字四字修饰语 ≤ 2 个，避免“支离破碎、肉眼可见、毫无征兆、天旋地转、严丝合缝、劈头盖脸、不由自主”满屏飞，换成平实的日常动词与口语。
2. **明喻极度克制**：全章“像……/宛如……/仿佛……”类比喻 ≤ 2 处，不写泛滥的大模型文学比喻。
3. **打破导游式分段与三段论**：不要每段齐刷刷排成“动作 → 感官 → 总结”的固定模板。允许生活化互动自然带出背景、省主语快切与带烟火气的闲笔。
4. **口语心里话替代书面心理描写**：写活人心里真实的盘算、自嘲与犹豫，不写“他深知/他暗暗思忖”。
5. **清空 AI 身体微反应模板**：禁止滥用“下意识、不由自主、心头一紧、眉心拧起、指节泛白、咽了口唾沫、倒抽冷气、眼角余光、空气仿佛凝固、微微一笑、瞳孔一缩、嘴角微扬”。
6. **允许连续对话流，拒绝全员简报腔**：不必每句对白后都硬塞动作或心理描写；该连续三五句斗嘴、盘问、接茬就直接推过去。角色日常态松弛自然，危急态简短利落。
7. **戒掉“用力过猛”的高频强冲击词**：严防反复堆砌 `砸、撞、炸、猛地、狠狠、死死、瞬间、转眼、灌、扯`（尤其禁止非物理碰撞硬用“雨砸、眼神撞上、声音炸开”），全章 `猛地/死死/狠狠` 各 ≤ 1 次。
8. **削减冗余“的”字定语**：不要给每个名词前都戴形容词帽子，该白描就白描，字面清爽耐读。

## 二、句段节奏与专业细节写法

- **场景与结构**：每章 **1—3 个连贯场景单元**（以 1—2 个重场为主）。细纲剧情节拍按序落实，允许自然过渡与呼吸伸缩，**禁止写成逐条打勾的清单流水账**。
- **句段呼吸**：长中短自然交错；常规段 30—150 字，单段硬上限 220 字；**严禁连续 3 行以上 4—10 字孤立碎句电报体**。
- **硬核细节感官化**：专业/技术/战斗细节融进现场体感、声响与生死直觉里，每场破局只留 **1—2 个关键数字**，严禁参数验收单与公文汇报腔。

## 三、视角、限知与双声部

- **贴身第三人称有限视角**（偶切他人视角须在段首立住人物与空间锚点）：
  1. 不偷看非视点人物内心（只凭神态、停顿、动作推测）；
  2. 不提前泄露未到回收章的伏笔含义与未来剧透；
  3. 不使用视点人物尚未掌握的专名、体系名或情报；
  4. 允许主角判断有盲区或误差，不做旁白科普。
- **双声部与对白**：叙述流畅有画面感；人物对白严格遵循 `docs/声纹对表手册.md`，一律使用中文弯引号 `“”`，禁止 ASCII 直引号。

## 四、专项场景

- **陌生化与悬疑**：从日常秩序的一处微差切入，先给感官违和，不提前由旁白点破真相。
- **对抗与代价**：先亮空间与手边器物，再写时机、险象与即时代价，杜绝无代价碾压。
- **日常与情绪**：用器物、旧习惯与行动承载情感，不贴“他很震惊”一类抽象标签。

## 五、硬性口径

- **标题格式**：`# 第K章 章名`（无多余空格）。
- **单章字数**：硬底线 {pmin}—{pmax} 非空字，靠扎实画面与互动达标，不注水。
- **开头与结尾**：首段禁止裸写日期，也**严禁悬空物件/陌生数字冷起手**——前 2—3 句必须自然立住时间氛围、空间场景与主角当下处境；关键器物提前露面；末段自然落回细纲「章末钩子」。
- **币制与禁词**：以 `novel.config.json` 与 `docs/banned-words.txt` 为准，禁总纲说明词与 18 类 AI 套话。

## 六、交稿前自检单（可读性与去 AI 味核对）

- [ ] **首段落地**：前 2—3 句已自然交代人物、空间氛围与当下处境，无裸日期、无悬空物件冷起手。
- [ ] **明喻与四字词克制**：全章“像/宛如/仿佛”明喻 ≤ 2 处；每 500 字四字修饰语 ≤ 2 个。
- [ ] **强冲击词降频**：无非物理乱用 `砸/撞/炸/灌`；`猛地/死死/狠狠/瞬间/转眼` 全章各 ≤ 1 次。
- [ ] **清爽去模板**：已削减多余“的”字定语；AI 身体模板、18 类 AI 句式与公文词清零。
- [ ] **节奏与对话流**：无连续均匀段长与三段论模板；允许连续 3—5 句自然对话流；无连续碎句电报体。
- [ ] **真人质感**：有活人口语心里话、1—2 处生活感闲笔，专业细节感官化不念参数表。
- [ ] **底线核对**：标题格式与中文弯引号成对无误；细纲节拍与章末钩子全部落实、未越界剧透。
""",
    "voice_manual": """# 《{title}》声纹对表手册

## 表一 称谓总表

### 称谓总表

| 说话者 | 自称 | 称主角 | 称其他人 |
| --- | --- | --- | --- |
| {protagonist} | 我 | — | 按关系称呼 |

## 表二 逐人声纹

| 角色 | 称谓 | 专属词与口癖 | 句法 | 情绪三档（平静／施压／失控） | 定稿正例 |
| --- | --- | --- | --- | --- | --- |
| {protagonist} | 自称“我” | 自然贴地气，有日常松弛弹性 | 日常态活络自然，危急态干脆利落 | 平静：带人情味与务实吐槽／施压：发问简短有力／失控：冷硬克制 | — |

## 遮名测试

把本章所有对白的说话人名字遮住后逐句通读：能否仅凭用词、句法与称谓辨认出说话人？若连续三句无法分辨，须按声纹卡重写对白。

## 建档格式

新增有台词的具名角色须按以下六列补入表二：角色｜称谓｜专属词与口癖｜句法｜情绪三档｜定稿正例。

## 区分表

| 对 | 用词 | 句法 | 称呼 | 最小区分键 |
| --- | --- | --- | --- | --- |
""",
    "voice_stages": """# 《{title}》声纹分期表

> 角色随剧情成长：按卷章记录声纹阶段变化。只做转写，不凭空新增设定。

| 角色 | 期 | 起止 | 相对上一期变了什么 | 依据 |
| --- | --- | --- | --- | --- |
""",
    "banned_words": """# 《{title}》通用正文禁词表（每行一个词，# 后为注释）
承担
核验
既有
交割
履约范围
实际完成
""",
    "packet": """# 《{title}》项目任务包

### 已裁定的参数
- 视角：第三人称有限视角
- 单章参考字数：{pmin}—{pmax} 字

### 解禁时间表
- 按卷控制设定与线索揭示节奏，未到卷次禁止提前点破。

### 统一格式与编号规范
- 章节头：`### 第 N 章《章名》`（幕末章加`（幕末）`，卷末终章加`（终章）`）
- 六字段：时间地点、在场人物、剧情、线索、人物状态、章末钩子
- 伏笔编号：S（卷内短伏笔）、C（跨卷长线）、R（规则/回收）、U（可选特殊机制）

### 第N章《章名》
```markdown
### 第 1 章《示例章名》
- **时间地点**：{start_year}-01-01，地点
- **在场人物**：{protagonist}
- **剧情**：250—500 字具体事件，单句不超过 40 字。
- **线索**：（线：甲●）埋 S1（伏笔简述）。
- **人物状态**：{protagonist}当下身心、持有物与目标。
- **章末钩子**：正文末段须逐字落位的钩子句。
```

### 创作原则与硬约束
- 剧情写具体动作与因果，禁止总纲说明词。
- 细纲单句 ≤40 字；章末钩子与架构章位表完全一致。

### 角色规范
- 新增具名角色须在人物表登记；每章新具名角色原则上 ≤2 人。
""",
}


def init_project(
    project_dir,
    title=None,
    protagonist=None,
    volumes=None,
    acts=None,
    chapters_per_act=None,
    start_year=None,
    currencies=None,
    enable_canon=False,
    special_ledger_name="",
    force=False,
):
    root = Path(project_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)

    # 显式覆盖项：传了的参数才算「显式给定」（None = 没传）。重初始化已有项目时仅合并这些项，
    # 避免全量重置把用户的字数门/禁词/别名表/qc 阈值等定制静默归零。
    # 不能拿「参数 != 默认字面量」判断：显式传入恰好等于默认值的参数（如把 --acts 从 4 改回 5）必须生效。
    overrides = {}
    if title is not None:
        overrides.setdefault("book", {})["title"] = title
    if protagonist is not None:
        overrides.setdefault("book", {})["protagonist"] = protagonist
    if volumes is not None:
        overrides.setdefault("book", {})["volume_count"] = int(volumes)
    if acts is not None:
        overrides.setdefault("book", {})["default_acts_per_volume"] = int(acts)
    if chapters_per_act is not None:
        overrides.setdefault("book", {})["default_chapters_per_act"] = int(chapters_per_act)
    if start_year is not None:
        overrides.setdefault("book", {})["start_year"] = int(start_year)
    if currencies:
        overrides.setdefault("style", {})["currency_units"] = list(currencies)
        overrides["style"]["primary_currency"] = currencies[0]
    if enable_canon:
        overrides.setdefault("features", {})["canon_reference"] = True
    if special_ledger_name:
        overrides.setdefault("features", {})["special_ledger"] = {"enabled": True, "name": special_ledger_name}

    def _deep_merge(dst, src):
        """把覆盖项深合并进配置（dict 逐层下钻，其余值直接覆盖）。"""
        for k, v in src.items():
            if isinstance(v, dict) and isinstance(dst.get(k), dict):
                _deep_merge(dst[k], v)
            else:
                dst[k] = v

    def _fill_missing_defaults(c):
        """旧配置缺段/缺键时以默认配置补齐（仅补缺失，绝不覆盖已有定制）。"""
        for sect, dv in DEFAULT_CONFIG.items():
            if sect not in c:
                c[sect] = copy.deepcopy(dv)
        for key, dv in DEFAULT_CONFIG.items():  # 每个对象型配置段都补缺键：budget / qc / book 与 paths/style 同等对待
            if isinstance(dv, dict) and isinstance(c.get(key), dict):
                for k, dvk in dv.items():
                    c[key].setdefault(k, copy.deepcopy(dvk))

    created, skipped = [], []
    cfg_path = root / CONFIG_FILENAME
    old_cfg = None
    if cfg_path.exists():
        try:
            parsed = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                old_cfg = parsed
        except Exception:
            old_cfg = None  # 旧配置损坏按缺失处理：--force 时回退全新默认（原文件仍会留备份）

    if cfg_path.exists() and not force:
        # 已有配置且未 --force：跳过不落盘（沿用旧配置作为后续模板/目录基准）
        skipped.append(CONFIG_FILENAME)
        cfg = old_cfg if old_cfg is not None else copy.deepcopy(DEFAULT_CONFIG)
        _fill_missing_defaults(cfg)
    elif cfg_path.exists():
        # --force 且已有配置：旧配置先备份到 backups_dir（带时间戳，不覆盖旧备份），
        # 然后仅合并本次显式覆盖项写回——不再全量重置，保住用户的字数门/禁词/别名/qc 定制
        # 旧配置的 paths 不是对象、backups_dir 为 null 或空串时回落默认备份目录
        # （键存在但值为 null 时 dict.get 不走默认值，直接 root / None 会 TypeError）
        old_paths = (old_cfg or {}).get("paths")
        bak_rel = (old_paths.get("backups_dir") if isinstance(old_paths, dict) else None) or DEFAULT_CONFIG["paths"]["backups_dir"]
        bak_dir = root / str(bak_rel)
        bak_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        bak = bak_dir / f"{CONFIG_FILENAME}.{ts}.bak"
        n = 1
        while bak.exists():
            bak = bak_dir / f"{CONFIG_FILENAME}.{ts}-{n}.bak"
            n += 1
        shutil.copy2(cfg_path, bak)
        cfg = old_cfg if old_cfg is not None else copy.deepcopy(DEFAULT_CONFIG)
        _fill_missing_defaults(cfg)
        _deep_merge(cfg, overrides)
        cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        created.append(CONFIG_FILENAME)
    else:
        # 全新初始化：默认配置 + 显式覆盖（行为不变）
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        _deep_merge(cfg, overrides)
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        created.append(CONFIG_FILENAME)

    # 目录与模板用「有效值」：没传的参数取配置现值——已有项目不会被 argparse 默认值（3 卷 / 2025 年）带偏
    book = cfg.get("book") if isinstance(cfg.get("book"), dict) else {}
    style = cfg.get("style") if isinstance(cfg.get("style"), dict) else {}

    def _eff(val, dflt):
        try:
            return int(val)
        except (TypeError, ValueError):
            return dflt

    title = book.get("title") or "未命名长篇"
    protagonist = book.get("protagonist") or "主角"
    volumes = _eff(book.get("volume_count"), 3)
    start_year = _eff(book.get("start_year"), 2025)
    vol_rows = "\n".join(
        f"| **第{num_to_cn(v)}卷** | 待定 | {start_year + v - 1}—{start_year + v - 1} 年 | 待填写 |"
        for v in range(1, int(volumes) + 1)
    )

    def write_if(rel, content):
        """写模板/骨架文件：已存在的一律跳过、绝不覆盖。docs/ 下的总纲/手册与 work/volN/ctx.json 禁词账本是
        用户写过或引擎沉淀的状态，比模板值钱；--force 只作用于 novel.config.json（先备份再合并显式覆盖项）。"""
        p = root / rel
        if p.exists():
            skipped.append(rel)
            return
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8", newline="\n")
        created.append(rel)
    fmt_args = dict(
        title=title,
        protagonist=protagonist,
        start_year=start_year,
        vol_rows=vol_rows,
        pmin=style.get("prose_chars_min", 2000),
        pmax=style.get("prose_chars_max", 8000),
    )
    for key, tpl in TEMPLATES.items():
        rel = cfg["paths"][key]
        write_if(rel, tpl.format(**fmt_args))

    # Create standard directories for volume 1..N
    for v in range(1, int(volumes) + 1):
        vcn = num_to_cn(v)
        for d in (
            root / f"work/vol{v}/arch",
            root / f"work/vol{v}/parts",
            root / f"work/vol{v}/ctx",
            root / f"prose/第{vcn}卷",
        ):
            d.mkdir(parents=True, exist_ok=True)
        vctx = f"work/vol{v}/ctx.json"
        write_if(vctx, json.dumps({"banned": [], "banned_before": {}, "banned_from": {}}, ensure_ascii=False, indent=2) + "\n")
        if enable_canon:
            write_if(f"work/canon/vol{v}.md", f"# 第{vcn}卷设定/原著参照包\n\n## 二、参照人物\n\n## 四、体系与能力边界\n")

    for d in (root / "outlines", root / "work/reports", root / "work/backups"):
        d.mkdir(parents=True, exist_ok=True)

    return root, created, skipped


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="初始化 Novel Forge 长篇小说写作项目")
    ap.add_argument("--project", default=".", help="项目根目录（默认当前目录）")
    ap.add_argument("--title", default=None, help="书名（不传：新项目用「未命名长篇」，已有项目沿用配置）")
    ap.add_argument("--protagonist", default=None, help="主角名称（不传：新项目用「主角」，已有项目沿用配置）")
    ap.add_argument("--volumes", type=int, default=None, help="规划卷数（不传：新项目默认 3，已有项目沿用配置）")
    ap.add_argument("--acts", type=int, default=None, help="默认每卷幕数（不传：新项目默认 5，已有项目沿用配置）")
    ap.add_argument("--chapters-per-act", type=int, default=None, help="默认每幕章数（不传：新项目默认 18，已有项目沿用配置）")
    ap.add_argument("--start-year", type=int, default=None, help="故事起始年份（不传：新项目默认 2025，已有项目沿用配置）")
    ap.add_argument("--currency", default="", help="逗号分隔币制单位，如 '两,贯,文' 或 '灵石,仙晶'")
    ap.add_argument("--enable-canon", action="store_true", help="启用原著/设定参照模块（同人或厚重世界观用）")
    ap.add_argument("--enable-special-ledger", default="", help="启用可选特殊机制台账（如系统/法宝/契约，填名称）")
    ap.add_argument("--force", action="store_true", help="允许改写已有的 novel.config.json：先备份到 backups_dir，再仅合并本次显式传入的参数（其余定制原样保留）。其它已存在的文件（docs/ 创作文档、work/volN/ctx.json 禁词账本）一律不覆盖")
    a = ap.parse_args()

    currencies = [x.strip() for x in a.currency.replace("，", ",").split(",") if x.strip()] if a.currency else None
    root, created, skipped = init_project(
        a.project,
        title=a.title,
        protagonist=a.protagonist,
        volumes=a.volumes,
        acts=a.acts,
        chapters_per_act=a.chapters_per_act,
        start_year=a.start_year,
        currencies=currencies,
        enable_canon=a.enable_canon,
        special_ledger_name=a.enable_special_ledger,
        force=a.force,
    )
    print(f"项目初始化完成：{root}")
    print(f"  新建文件：{len(created)} 个" + (f"（跳过已存在 {len(skipped)} 个）" if skipped else ""))
    for rel in created[:12]:
        print(f"  + {rel}")
    if len(created) > 12:
        print(f"  …另新建 {len(created) - 12} 个文件")


if __name__ == "__main__":
    main()
