# -*- coding: utf-8 -*-
"""jd_message.py —— 按岗位 JD + 本人简历生成差异化招呼语

原来的做法是 16 条固定模板，虽然开头不同，但**内容没有引用岗位 JD**，
20 个 HR 收到的是"我熟悉 STM32/FreeRTOS"这种放之四海皆准的自我介绍。
内容风控一算跨会话相似度就知道是群发，回复率也上不去。

这个模块做三件事：
  1. analyze_jd()  从 JD 正文里抽技能要求，跟 profile.core_skills 的 aliases 求交
  2. compose()     用「称呼 × 引子 × 匹配句 × JD 呼应 × 收尾」组合生成，引用的都是真 JD 内容
  3. is_duplicate() 与最近 N 条做 3-gram Jaccard，超阈值就换一套句式重生成

全部本地规则，不依赖任何 API；有 LLM key 时可以替换 compose()。

用法：
    from jd_message import build_jd_message
    text = build_jd_message(job, jd_text, profile, recent_texts)
"""

from __future__ import annotations

import random
import re

# ---------------------------------------------------------------- JD 解析

# JD 里出现这些词，说明它在强调某类能力（用于"JD 呼应"句）
STACK_WORDS = [
    "STM32", "GD32", "MCU", "Cortex-M", "FreeRTOS", "RTOS", "uC/OS", "ThreadX",
    "UART", "USART", "SPI", "I2C", "I²C", "CAN", "CANopen", "Modbus", "RS485", "RS232",
    "DMA", "ADC", "PWM", "DAC", "定时器", "中断", "看门狗",
    "Bootloader", "OTA", "IAP", "Flash", "EEPROM", "低功耗", "电源管理",
    "传感器", "电机控制", "PID", "FOC", "编码器", "步进",
    "蓝牙", "BLE", "WiFi", "LoRa", "ZigBee", "4G", "NB-IoT", "TCP/IP", "LwIP", "MQTT",
    "Linux", "Ubuntu", "Qt", "Python", "C++", "汇编", "Makefile", "Git",
    "PCB", "原理图", "示波器", "逻辑分析仪", "EMC", "硬件调试",
]

# 对应 profile.core_skills 里的 name，用于判断"我会不会"
_ALIAS_INDEX: dict[str, str] = {}


def configure(cfg: dict) -> None:
    """由调用方在启动时注入技能词典（config.direction.skill_dict）。

    没配置就沿用默认的嵌入式词表。
    """
    global STACK_WORDS
    d = cfg.get("direction") or {}
    skills = d.get("skill_dict")
    if isinstance(skills, list) and skills:
        STACK_WORDS = [str(x) for x in skills]


def _build_alias_index(profile: dict) -> dict[str, str]:
    """alias(小写) -> core_skill name"""
    idx = {}
    for s in profile.get("core_skills", []):
        name = s.get("name", "")
        for a in [name] + list(s.get("aliases", [])):
            a = str(a).strip().lower()
            if a:
                idx[a] = name
    return idx


def _norm(t: str) -> str:
    return re.sub(r"\s+", "", (t or "")).lower()


def analyze_jd(jd_text: str, job: dict, profile: dict) -> dict:
    """返回 {matched:[(skill, weight)], asks:[jd词], unmet:[jd词], junior_ok:bool}"""
    idx = _ALIAS_INDEX or _build_alias_index(profile)
    weights = {s.get("name", ""): int(s.get("weight", 1)) for s in profile.get("core_skills", [])}

    blob = _norm(" ".join([
        jd_text or "",
        job.get("title", "") or "",
        " ".join(job.get("tags") or []),
    ]))

    matched: list[tuple[str, int]] = []
    unmet: list[str] = []
    seen = set()

    for w in STACK_WORDS:
        key = w.lower()
        if key in blob:
            skill = idx.get(key)
            if skill and skill not in seen:
                seen.add(skill)
                matched.append((skill, weights.get(skill, 1)))
            elif not skill and w not in unmet:
                unmet.append(w)

    # 若 STACK_WORDS 一个都没命中，退回到 alias 直接扫
    if not matched:
        for alias, skill in idx.items():
            if len(alias) >= 3 and alias in blob and skill not in seen:
                seen.add(skill)
                matched.append((skill, weights.get(skill, 1)))

    matched.sort(key=lambda x: -x[1])

    junior_ok = bool(re.search(r"应届|在校|经验不限|无经验|1年以内|实习", jd_text or ""))

    asks = [w for w in STACK_WORDS if w.lower() in blob][:8]
    # 关键：不能对「JD 要求但我不会」的技术吹牛——HR 一问就露馅，比模板群发更糟。
    strong = [w for w in asks if idx.get(w.lower())]
    gap = [w for w in asks if not idx.get(w.lower())]

    return {
        "matched": matched,
        "asks": asks,
        "strong": strong,
        "gap": gap,
        "unmet": unmet[:4],
        "junior_ok": junior_ok,
        "has_jd": bool((jd_text or "").strip()),
    }


# ---------------------------------------------------------------- 素材切分

def _clip(text: str, n: int = 34) -> str:
    """把长句截成可嵌入的短语，尽量在标点处断开。"""
    text = re.sub(r"\s+", " ", (text or "").strip())
    if len(text) <= n:
        return text
    cut = text[:n]
    for p in "，。；、,;":
        k = cut.rfind(p)
        if k >= 12:
            return cut[:k]
    return cut


def _highlight_variants(profile: dict) -> list[str]:
    """把 highlights 拆成适合放进招呼语的短句。"""
    out = []
    for h in profile.get("highlights", []):
        # 取逗号/顿号分成的小段，挑信息量最大的
        parts = [p.strip() for p in re.split(r"[，,；;]", h) if len(p.strip()) >= 10]
        if parts:
            out.append(_clip(parts[0], 30))
        if len(parts) > 1:
            out.append(_clip(parts[1], 30))
    return [x for x in out if x]


def _project_variants(profile: dict) -> list[str]:
    out = []
    for p in profile.get("projects", []):
        m = re.match(r"^(.*?)[（(]", p)
        out.append(_clip(m.group(1) if m else p, 28))
    return [x for x in out if x]


# ---------------------------------------------------------------- 组合

OPENERS = ["{hr}您好", "您好", "{hr}好", "您好，打扰一下", "{hr}您好，冒昧打扰"]

LEADS = [
    "看到您在招「{job}」",
    "{company}的「{job}」我仔细看了下",
    "关注到「{job}」这个岗位",
    "「{job}」的岗位描述我看过了",
]

# 匹配句只用「项目名」和「技能名」——这两类素材是干净的短语，
# 直接拼不会出现「我做过做过…」「实习时负责过队长）…」这种残句。
MATCH_TPL = [
    "我做过{proj}",
    "之前手上是{proj}",
    "学校项目做过{proj}",
    "比较对口的是{proj}",
    "手上项目是{proj}",
    "我用{skill}做过底层驱动开发",
]

ECHO_S = [
    "JD 里提到的 {kw} 我用得比较多",
    "看到要求 {kw}，这块正好做过",
    "JD 里 {kw} 那部分我对得上",
    "岗位要的 {kw} 我有实际项目经验",
]

ECHO_Q = [
    "您这边主要用 {kw} 吗",
    "想请教下，{kw} 这块团队用得深吗",
]

CLOSERS = [
    "方便聊两句吗？",
    "想请您看下简历，可以吗？",
    "期待您的回复。",
    "简历我随时可以发您。",
    "想了解下这个岗位的具体方向。",
]

FALLBACK_ECHO = [
    "这个方向和我在做的比较接近",
    "岗位内容和我的项目经历一致",
]

_TIDY_1 = re.compile(r"\s+([，。！？；、）」])")
_TIDY_2 = re.compile(r"([（「])\s+")
_TIDY_3 = re.compile(r"\s{2,}")


_CJK_ALNUM_1 = re.compile(r"([\u4e00-\u9fa5])([A-Za-z0-9])")
_CJK_ALNUM_2 = re.compile(r"([A-Za-z0-9])([\u4e00-\u9fa5])")


def _cjk_space(text: str) -> str:
    text = _CJK_ALNUM_1.sub(r"\1 \2", text)
    text = _CJK_ALNUM_2.sub(r"\1 \2", text)
    # "1 年以内" 这类不要拆，还原数字+单位
    text = re.sub(r"(\d) (年|月|届|寸|位|个|人|条|天)", r"\1\2", text)
    # 中文词之间不该有空格（"看到要求 中断" -> "看到要求中断"）
    text = re.sub(r"([\u4e00-\u9fa5]) ([\u4e00-\u9fa5])", r"\1\2", text)
    return text


def _tidy(text: str) -> str:
    text = _TIDY_1.sub(r"\1", text)
    text = _TIDY_2.sub(r"\1", text)
    text = _TIDY_3.sub(" ", text).strip()
    text = text.replace("。。", "。").replace("，，", "，").replace("，。", "。")
    return _cjk_space(text)


def _fill(tpl: str, ctx: dict) -> str:
    out = tpl
    for k, v in ctx.items():
        out = out.replace("{" + k + "}", str(v))
    return out


def compose(job: dict, info: dict, profile: dict, rng: random.Random | None = None) -> str:
    rng = rng or random.Random()
    hr = (job.get("hr") or "").strip()
    hr = re.sub(r"[|·].*$", "", hr).strip()[:10]

    proj_pool = _project_variants(profile) or ["相关的控制类项目"]
    matched = info.get("matched") or []
    asks = info.get("asks") or []
    # 只拿「我会的」具体技术词（UART / SPI / I2C…）做技能槽，
    # 不能把 JD 里我不会的（Flash/OTA/Bootloader）说成"我用它做过"
    skill_pool = (info.get("strong") or [n for n, _ in matched]
                  or [profile.get("intent", "嵌入式")])

    # 项目按与 JD 技术词的重合度排序，避免给通信岗推"视觉测量系统"
    raw_projects = [p for p in profile.get("projects", [])] or proj_pool
    def _pscore(pr: str) -> int:
        low = pr.lower()
        return sum(1 for w in (asks + [n for n, _ in matched]) if str(w).lower() in low)
    scored = sorted(raw_projects, key=_pscore)
    top = [p for p in scored if _pscore(p) == _pscore(scored[-1])]
    if top and _pscore(scored[-1]) > 0:
        best_proj = _project_variants({"projects": top}) or proj_pool
        proj_pool = best_proj + proj_pool

    ctx = {"hr": hr, "job": _clip(job.get("title", "这个岗位"), 26),
           "company": _clip(job.get("company", "贵公司"), 18), "kw": "",
           "proj": rng.choice(proj_pool), "skill": rng.choice(skill_pool)}

    opener = rng.choice(OPENERS)
    if not hr:
        opener = opener.replace("{hr}您好", "您好").replace("{hr}好", "您好")

    match = rng.choice(MATCH_TPL)
    # "我用 X 做过底层驱动开发" 里的 skill 不能带斜杠组合，替换成第一个词
    if "{skill}" in match:
        ctx["skill"] = re.split(r"[/／]", ctx["skill"])[0].strip() or "STM32"

    strong = info.get("strong") or []
    gap = info.get("gap") or []
    matched = info.get("matched") or []

    if strong:
        ctx["kw"] = rng.choice(strong)
        if rng.random() < 0.25:
            echo, tail = rng.choice(ECHO_Q), "？"
        else:
            echo, tail = rng.choice(ECHO_S), "。"
    elif gap:
        # JD 要求但我没做过：只能问，不能说自己会
        ctx["kw"] = rng.choice(gap)
        echo, tail = rng.choice(ECHO_Q), "？"
    elif matched:
        ctx["kw"] = matched[0][0]
        echo, tail = rng.choice(ECHO_S), "。"
    else:
        echo, tail = rng.choice(FALLBACK_ECHO), "。"

    closer = rng.choice(CLOSERS)
    text = "".join([
        _fill(opener, ctx) + "！",
        _fill(rng.choice(LEADS), ctx) + "。",
        _fill(match, ctx) + "，",
        _fill(echo, ctx) + tail,
        closer,
    ])
    text = _tidy(text)

    if len(text) < 72:
        skills = profile.get("top_skills", "")
        if skills:
            text = _tidy(text.replace(closer, f"我熟悉{_clip(skills, 26)}。{closer}"))
    if len(text) > 165:
        text = _tidy(_fill(opener, ctx) + "！" + _fill(rng.choice(LEADS), ctx) + "。" +
                     _fill(match, ctx) + "。" + closer)
    return text


# ---------------------------------------------------------------- 去重

def _grams(s: str, n: int = 3) -> set[str]:
    s = re.sub(r"[\s，。！？、；：「」（）()\-—·]", "", s)
    if len(s) < n:
        return {s}
    return {s[i:i + n] for i in range(len(s) - n + 1)}


def similarity(a: str, b: str) -> float:
    ga, gb = _grams(a), _grams(b)
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / len(ga | gb)


def is_duplicate(text: str, recent: list[str], limit: float = 0.45) -> bool:
    return any(similarity(text, r) >= limit for r in recent if r)


# ---------------------------------------------------------------- 对外入口

def build_jd_message(job: dict, jd_text: str, profile: dict,
                     recent: list[str] | None = None,
                     tries: int = 12, limit: float = 0.45) -> str:
    """生成一条引用 JD 的招呼语，并尽量避开与最近消息的高相似度。"""
    recent = recent or []
    info = analyze_jd(jd_text, job, profile)
    rng = random.Random()

    best, best_sim = "", 9.9
    for _ in range(tries):
        t = compose(job, info, profile, rng)
        if not is_duplicate(t, recent, limit):
            return t
        cur = max((similarity(t, r) for r in recent), default=0.0)
        if cur < best_sim:
            best, best_sim = t, cur
    return best or compose(job, info, profile, rng)


def describe(jd_text: str, job: dict, profile: dict) -> str:
    """调试用：打印 JD 解析结果。"""
    info = analyze_jd(jd_text, job, profile)
    m = "、".join(f"{n}(w{w})" for n, w in info["matched"]) or "无"
    return (f"JD长度={len(jd_text or '')} 命中技能={m} "
            f"JD词={info['asks']} 未覆盖={info['unmet']} 接受应届={info['junior_ok']}")
