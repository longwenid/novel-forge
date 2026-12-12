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
    "style_guide": """# 《{title}》正文文风守则（执行版）

## 写手必读

1. 只读本章写作包，不读整卷细纲与其他章包。
2. 「剧情」字段逐句落实、顺序不变；末段逐字落位「章末钩子」。
3. 严格限知：只写当前视点人物看得见、听得见、记得、推得出的内容。
4. 禁写总纲说明腔与现代出戏词；字数不够不硬凑，删净注水仍不足则如实写缺口报告。

## 用法与约定

- **冲突顺序**：口径裁定 > 本卷架构〇 > 本章细纲 > 文风守则。

## 执行摘要

- **迁移边界**：一切叙事服从当前卷的时间、地点与人物已知范围。
- **场景重心**：每章只立一至两个核心场面，过程写实，过渡极简。
- **悬念**：只给线索表象，不到回收章不提前点破含义。
- **描写**：多用动作与五感细节，少用抽象形容词。
- **行动与规则**：动作先交代工具与空间，冲突必留后果与消耗。
- **幽默和情绪**：情绪克制落地，借行为与停顿表现而非直接抒情。
- **承诺与后果**：主角做出的选择必有即时或延迟代价。
- **正文与核账**：钱数、人数、时间、物件位置与细纲保持一致。

## 限知的十条检查

1. 不偷看非视点人物内心。
2. 不提前泄露未到回收章的伏笔含义。
3. 不使用视点人物尚未掌握的专名或情报。

## 双声部

- 叙述声部保持克制、准确、有画面感；人物对白严格遵循各人声纹卡，叙述不借人物口癖。

## 对白规范

- 对白一律使用中文弯引号“”，禁止 ASCII 直引号。
- 避免多人同腔；每句对白须体现说话人身份、立场与当下情绪。

## 句段节奏

- 长短句交替；避免连续三段超过 250 字；对白与动作交替切分。

## 语域与用词

**Y1 禁用总纲词**
正文禁止出现总纲说明词（如：承担、核验、既有、交割、履约范围、实际完成）。

**Y2 语域总禁**
禁止说明书腔、汇报体与抽象情绪标签（以具体动作、停顿、感官与对白替代）。

**Y3 固定写法**

| 口径 | 规范 |
| --- | --- |
| 文风禁词 | 以 banned-words.txt 与本卷 ctx.json 为准 |
| 币制 | 使用 novel.config.json 中配置的币制单位 |

**Y4 现代词与说明腔清单**
避免与世界观不符的现代网文梗与公文腔。

**Y5 物性与常识**
动作、光影、气候、行程耗时须符合世界观物理常识。

**Y6 币制与钱数**
大额收支须与章内事件及架构账目一致。

## 开头与结尾

- **8.1 开头**：以动作、声音、物件或对白切入，首段禁止裸写日期。
- **8.4 工具先露面**：关键道具与环境要素提前自然露面，避免机械降神。
- **8.6 结尾**：末段逐字落实细纲「章末钩子」。

## 篇幅规则

- **9.1 字数**：参考区间 {pmin}—{pmax} 字；不够不硬凑，删净注水仍不足则如实写缺口报告。

## 交稿前自检

1. 标题行格式为 `# 第 K 章 章名`。
2. 细纲「剧情」节拍全部落实、顺序无颠倒。
3. 末段逐字包含章末钩子。
4. 在场人物与声纹卡、称谓表一致。
5. 未泄露未来情节与未揭伏笔含义。
6. 首段未以裸日期开头，无半角标点与不成对括号。
""",
    "style_profile": """# 《{title}》文风档案

## 六、场面与叙事手法

### 6.1 镜头

用具体动作和物理细节推进场面，避免概括式总结。

### 6.2 日常如何产生重量

通过器物、习惯、微小的重复与变化承载情绪与时间流逝。

### 6.3 程序如何帮助代入

制度、手续、流程的真实细节可增强可信度，只写与冲突相关的关键步骤。

### 6.4 证据留账，戏写变化

静态信息压缩到一两句，篇幅留给认知反转与人物反应。

## 七、专项场景

### 7.1 陌生化的层次

异常现象从感官微差切入，先给违和感再逐步显露全貌。

### 7.2 调查与披露

信息沿“发现异常→交叉验证→受限推断”展开，不跳步。

### 7.3 对抗与能力

交锋讲究空间、时机、消耗与代价，杜绝无代价碾压。

### 多人有限视角

切换视点时明确建立新视点锚点，仅保留该人物可知信息。

## 八、幽默、悲剧与情感温度

克制处理情绪峰值，用对比与留白放大张力。

## 九、场景单元

### 9.1 场景单元

每章以 1—3 个连贯场景单元构成，场景切换用时间/空间锚点自然衔接。
""",
    "style_exemplars": """# 《{title}》文风正反例库（按场景按需装入）

> 每次写稿只装入「通用基调」+ 命中的 1—2 个场景样例（每段建议 ≤350 字），以少字数提供高浓度标杆锚点。
> 建议在黄金前三章试写定稿后，用真实定稿句替换下方占位样例。

## 通用基调

- **【正例】** 用具象动作、器物状态与感官微差交代处境，让读者自行推断人物情绪。
- **【反例】** 用“他感到十分震惊、内心百感交集”一类抽象结论替代现场表演。
- **【要点】** 动词落地、定语克制、保留适度留白。

## 对抗与动作

- **【正例】** 先亮空间距离与手中工具，再写攻防换手、呼吸节奏与即时消耗。
- **【反例】** 抽象喊招式名或跳过过程直接写“双方大战三百回合”。

## 对白博弈

- **【正例】** 潜台词藏在停顿、转移话题与称谓微调里，遮住人名仍能辨清说话人。
- **【反例】** 所有角色用同一种整齐句式轮流解释设定（“众所周知……”）。

## 悬疑与异常

- **【正例】** 从日常秩序里的一处微小违和切入，线索只给表象不提前揭谜底。
- **【反例】** 旁白直接点破异常背后的真相或过度铺陈形容词强行渲染恐怖。

## 情感与关系

- **【正例】** 情绪峰值处放慢镜头、落在细微器物或旧习惯的对照上，克制收尾。
- **【反例】** 连续堆砌感叹号与直白心理独白反复强调难过或愤怒。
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
| {protagonist} | 自称“我” | 克制、少废话 | 短句为主 | 平静：简洁／施压：发问短促／失控：冷硬停顿 | — |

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
