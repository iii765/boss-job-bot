# -*- coding: utf-8 -*-
"""岗位与简历画像的可解释匹配打分。

用户 2026-11-07 20:19 明确的硬性应聘条件：
1. 方向必须是 MCU + RTOS（简历只学过 FreeRTOS，不做纯 Linux 应用/驱动、算法、硬件、测试）；
2. 经验要求：无经验 / 应届生（在校、应届、经验不限、1 年以内、无经验）；
3. 薪资 7K–13K/月；
4. 深圳、上海、珠海优先（加分不排除）；
5. 公司规模 ≥100 人；规模查不到时，注册资本 <200 万元直接过滤。

设计原则：
1. 硬过滤优先（方向不符、经验门槛过高、薪资越界、规模过小）；
2. 打分分维度可解释，理由写进 Excel 便于人工复核；
3. 不做任何"包装/夸大"，只按简历里真实存在的内容计分。
"""
from __future__ import annotations

import hashlib
import re
from urllib.parse import urljoin

BASE = "https://www.zhipin.com"

# 岗位方向：MCU + RTOS
MCU_RTOS_STRONG = [
    "嵌入式软件", "嵌入式开发", "嵌入式工程师", "单片机", "mcu", "固件",
    "rtos", "freertos", "底层软件", "嵌入式应用", "嵌入式系统", "bsp",
]
MCU_RTOS_WEAK = ["嵌入式", "电子工程师", "驱动开发", "c语言开发", "物联网", "iot"]

# 明确排除的方向（即使在"嵌入式"名下也不投）
DIRECTION_EXCLUDE = [
    "linux应用", "linux 应用", "应用层开发", "内核开发", "bsp驱动开发工程师",
    "算法", "图像", "视觉", "机器学习", "深度学习", "ai工程师",
    "硬件工程师", "硬件开发", "结构工程师", "射频", "模拟电路", "pcb layout",
    "测试工程师", "软件测试", "自动化测试", "产品经理", "项目管理",
    "web", "前端", "后端", "java", "python开发", "android", "ios",
    "销售", "采购", "工艺", "品质", "售后", "fae", "技术支持",
    "销售", "采购", "工艺", "品质", "售后", "fae", "技术支持",
    "紧固件", "五金件", "外贸", "客服", "运营"]

# 经验硬门槛（应届/无经验才投）
EXP_REJECT = [
    "1-3年", "1—3年", "2年以上", "2年及以上", "3-5年", "3年以上",
    "5-10年", "5年以上", "10年以上", "经验丰富",
]
EXP_ACCEPT = ["在校/应届", "应届生", "应届", "经验不限", "无经验", "1年以内", "在校生", "不限"]

# 双休相关
WEEKEND_OK = ["双休", "周末双休", "五天工作制", "朝九晚五"]
WEEKEND_BAD = ["单休", "大小周", "6天制", "六天制", "做六休一", "5.5天"]


def parse_salary(text: str) -> tuple[float, float]:
    """返回 (下限K/月, 上限K/月)，解析不了返回 (0, 0)。"""
    if not text:
        return 0.0, 0.0
    s = str(text).replace(" ", "").lower()
    # "15k-25k"（两端都带单位）优先，否则会被单值分支吃成 15-15
    m = re.search(r"(\d+(?:\.\d+)?)\s*[k千]\s*[-~至]\s*(\d+(?:\.\d+)?)\s*[k千]", s)
    if m:
        return float(m.group(1)), float(m.group(2))
    m = re.search(r"(\d+(?:\.\d+)?)\s*[-~至]\s*(\d+(?:\.\d+)?)\s*[k千]", s)
    if m:
        return float(m.group(1)), float(m.group(2))
    m = re.search(r"(\d+(?:\.\d+)?)\s*[-~至]\s*(\d+(?:\.\d+)?)\s*万", s)
    if m:
        return float(m.group(1)) * 10, float(m.group(2)) * 10
    m = re.search(r"(\d+(?:\.\d+)?)\s*[k千]", s)
    if m:
        v = float(m.group(1))
        return v, v
    m = re.search(r"(\d+(?:\.\d+)?)\s*万", s)
    if m:
        v = float(m.group(1)) * 10
        return v, v
    return 0.0, 0.0


def parse_company_size(text: str) -> int:
    """从「100-499人」「1000-9999人」「10000人以上」解析规模下限。解析不了返回 0。"""
    if not text:
        return 0
    s = str(text).replace(" ", "")
    m = re.search(r"(\d+)\s*[-~—]\s*(\d+)\s*人", s)
    if m:
        return int(m.group(1))
    m = re.search(r"(\d+)\s*人以上", s)
    if m:
        return int(m.group(1))
    m = re.search(r"少于\s*(\d+)\s*人", s)
    if m:
        return 1
    return 0


def parse_capital_wan(text: str) -> float:
    """从「注册资本 500 万元」「1000万人民币」解析注册资本（万元）。解析不了返回 0。"""
    if not text:
        return 0.0
    s = str(text).replace(" ", "").replace(",", "")
    m = re.search(r"(\d+(?:\.\d+)?)\s*亿元", s)
    if m:
        return float(m.group(1)) * 10000
    m = re.search(r"(\d+(?:\.\d+)?)\s*万", s)
    if m:
        return float(m.group(1))
    return 0.0


def normalize_job(raw: dict) -> dict:
    tags = [str(t).strip() for t in (raw.get("tags") or []) if str(t).strip()]
    tag_text = " ".join(tags)
    blob = " ".join([tag_text, str(raw.get("tag_text") or ""), str(raw.get("company_info") or "")])
    url = raw.get("url") or ""
    if url and url.startswith("/"):
        url = urljoin(BASE, url)
    jid_m = re.search(r"job_detail/([^.?/]+)", url)
    if jid_m:
        job_id = jid_m.group(1)
    else:
        seed = "|".join([raw.get("title", ""), raw.get("company", ""), raw.get("area", "")])
        job_id = hashlib.md5(seed.encode("utf-8")).hexdigest()[:12]

    exp = ""
    for pat in [r"\d+-\d+年", r"\d+年以上", r"经验不限", r"在校/应届", r"应届生?", r"1年以内", r"无经验", r"在校生"]:
        mm = re.search(pat, blob)
        if mm:
            exp = mm.group(0)
            break
    edu = ""
    for e in ["博士", "硕士", "本科", "大专", "学历不限", "中专"]:
        if e in blob:
            edu = e
            break

    smin, smax = parse_salary(raw.get("salary", ""))
    size = parse_company_size(blob)
    capital = parse_capital_wan(str(raw.get("registered_capital") or "") + " " + blob)

    return {
        "job_id": job_id,
        "title": (raw.get("title") or "").strip(),
        "company": (raw.get("company") or "").strip(),
        "salary": (raw.get("salary") or "").strip(),
        "salary_min": smin,
        "salary_max": smax,
        "area": (raw.get("area") or "").strip(),
        "hr": (raw.get("hr") or "").strip(),
        "tags": tags,
        "tag_text": tag_text,
        "company_size": size,
        "registered_capital": capital,
        "experience": exp,
        "education": edu,
        "jd": (raw.get("jd") or "").strip(),
        "url": url,
        "source_keyword": raw.get("source_keyword", ""),
        "source_city": raw.get("source_city", ""),
    }


# ============================================================
# 方向词表的默认值（嵌入式方向）
#
# 这些默认值等价于原硬编码常量。要转向其他岗位方向，不需要改这个文件，
# 在 config.json 里加 "direction" 节覆盖对应字段即可：
#
#   "direction": {
#     "strong": ["java", "spring", "后端开发"],
#     "weak":   ["服务端", "api"],
#     "exclude": ["前端", "算法", "嵌入式"],
#     "skill_dict": ["Java", "Spring Boot", "MySQL", "Redis"],
#     "llm_background": "Java 后端方向，熟悉 Spring Boot、MySQL、Redis"
#   }
# ============================================================
DEFAULTS: dict[str, list[str]] = {
    "strong": MCU_RTOS_STRONG,
    "weak": MCU_RTOS_WEAK,
    "exclude": DIRECTION_EXCLUDE,
    "exp_reject": EXP_REJECT,
    "exp_accept": EXP_ACCEPT,
    "weekend_ok": WEEKEND_OK,
    "weekend_bad": WEEKEND_BAD,
    "school_bad": ["985", "211", "双一流", "统招一本", "重点本科", "硕士"],
    # 标题含 linux 时，只有命中这些词才放行（避免纯 Linux/应用层岗位混进来）
    "linux_guard": ["mcu", "单片机", "stm32", "rtos", "freertos"],
    "senior_bad": ["高级", "资深", "专家", "主管", "经理", "架构师", "主任", "组长",
                   "负责人", "总监", "senior", "leader", "principal", "staff"],
}


def direction_cfg(cfg: dict) -> dict:
    """合并用户配置与默认词表。config 里给了的非空列表优先。"""
    out = {k: list(v) for k, v in DEFAULTS.items()}
    user = cfg.get("direction") or {}
    for k in out:
        v = user.get(k)
        if isinstance(v, list) and v:
            out[k] = [str(x) for x in v]
    out["skill_dict"] = list(user.get("skill_dict") or [])
    out["llm_background"] = str(user.get("llm_background") or "")
    return out


def _reject(reason: str, matched: list[str] | None = None) -> dict:
    return {"score": 0, "reasons": [reason], "rejected": True,
            "reject_reason": reason, "matched_skills": matched or []}


def score_job(job: dict, profile: dict, cfg: dict) -> dict:
    """返回 {score, reasons, rejected, reject_reason, matched_skills}。"""
    f = cfg.get("filters", {})
    s = cfg.get("search", {})
    title = job["title"]
    company = job["company"]
    title_l = title.lower()
    reasons: list[str] = []
    D = direction_cfg(cfg)          # 方向词表（可由 config.direction 覆盖）

    # ---------- 1. 方向硬过滤（MCU + RTOS） ----------
    if any(kw in title_l for kw in D["exclude"]):
        hit = next(kw for kw in D["exclude"] if kw in title_l)
        return _reject(f"方向不符：岗位标题含「{hit}」")

    strong_hit = [k for k in D["strong"] if k in title_l]
    weak_hit = [k for k in D["weak"] if k in title_l]
    # 纯 Linux 方向（标题含 linux 且无 MCU/单片机/RTOS 字眼）不符合"MCU+RTOS"
    if "linux" in title_l and not any(k in title_l for k in D["linux_guard"]):
        return _reject("方向不符：纯 Linux 应用层方向，与目标方向不匹配")
    if not strong_hit and not weak_hit:
        # 标题完全不含嵌入式相关词 → 直接拒绝。
        # 之前用 JD 兜底，结果把「阿里巴巴外贸业务员（五金紧固件）」放进来了
        # （JD 里提到五金件的规格/电控，混过了关键词检查）。
        return _reject("方向不符：标题不含目标方向的关键词")

    # ---------- 1a2. 学历门槛过滤（用户是民办二本） ----------
    # 标题明写 985/211/双一流/统招一本 的岗位，简历关就过不了，别浪费沟通额度
    school_hit = [k for k in D["school_bad"] if k in title]
    if school_hit:
        return _reject(f"学历门槛：标题含「{school_hit[0]}」")

    # ---------- 1b. 级别硬过滤（用户是 2027 届应届生，中高级岗不适合） ----------
    senior_hit = [k for k in D["senior_bad"] if k in title_l]
    if senior_hit:
        return _reject(f"岗位级别偏高：标题含「{senior_hit[0]}」")

    for kw in f.get("exclude_company_keywords", []):
        if kw in company:
            return _reject(f"公司类型排除：命中「{kw}」")

    # ---------- 2. 经验硬过滤（应届/无经验） ----------
    exp_all = (job["experience"] + " " + job["tag_text"]).replace(" ", "")
    for kw in D["exp_reject"]:
        if kw.replace(" ", "") in exp_all:
            return _reject(f"经验门槛不符：要求「{kw}」")

    # ---------- 3. 双休硬过滤（写了单休/大小周才拦，没写视为待核实） ----------
    wk_text = (job["tag_text"] + " " + job["jd"]).lower()
    for kw in D["weekend_bad"]:
        if kw in wk_text:
            return _reject(f"作息不符：岗位标注「{kw}」")

    # ---------- 4. 薪资硬过滤（严格口径：岗位区间必须整体落在 7K–13K 内） ----------
    # 用户 2026-11-07 20:57 明确：超出或低于 7–13K 的都不投，不给任何容忍带。
    # 例：7-9K / 8-12K / 9-13K 通过；6-9K（低于下限）、10-15K（超上限）一律排除。
    lo = float(s.get("salary_min_k", 7) or 7)
    hi = float(s.get("salary_max_k", 13) or 13)
    smin, smax = job["salary_min"], job["salary_max"]
    if smin > 0 and smax > 0:
        if smax > hi + 1e-6:
            return _reject(f"薪资超标：岗位 {job['salary']}，上限 {smax:.0f}K 超过 {hi:.0f}K")
        if smin < lo - 1e-6:
            return _reject(f"薪资偏低：岗位 {job['salary']}，下限 {smin:.0f}K 低于 {lo:.0f}K")
    elif smin > 0:
        if smin > hi + 1e-6 or smin < lo - 1e-6:
            return _reject(f"薪资不符：岗位 {job['salary']}，不在 {lo:.0f}-{hi:.0f}K 内")

    # ---------- 4. 公司规模硬过滤（≥100 人；无规模则看注册资本 ≥200 万） ----------
    size = int(job.get("company_size") or 0)
    cap = float(job.get("registered_capital") or 0)
    size_note = ""
    if size and size < 100:
        return _reject(f"公司规模不符：{size} 人以下（要求 ≥100 人）")
    if not size:
        if cap and cap < 200:
            return _reject(f"公司规模无法确认且注册资本仅 {cap:.0f} 万元（<200 万），已过滤")
        size_note = "规模待核实" if not cap else f"注册资本 {cap:.0f} 万"

    # ---------- 打分（满分 100） ----------
    # 标题方向 30 + 技能 30 + 经验 12 + 薪资 12 + 城市 8 + 规模/双休 8
    score = 0.0

    # A. 标题方向 (30)
    if strong_hit:
        score += 30
        reasons.append("方向高度对口（MCU/RTOS）：" + "、".join(strong_hit[:3]))
    elif weak_hit:
        score += 18
        reasons.append("标题相关：" + "、".join(weak_hit[:3]))
    else:
        score += 10
        reasons.append("标题为泛嵌入式，需看 JD")

    # A2. 应届友好 (6)：标题明写应届/校招/实习/助理的优先
    FRESH_BONUS = ["应届", "校招", "实习", "助理", "初级", "培训生",
                   "2027", "27届", "毕业生", "学徒"]
    fresh = [k for k in FRESH_BONUS if k in title]
    if fresh:
        score += 6
        reasons.append("应届友好：" + "、".join(fresh[:2]))

    # B. 技能重合 (30)：只认简历真实技能，MCU/FreeRTOS 权重最高
    hay = (title + " " + job["tag_text"] + " " + job["jd"]).lower()
    matched: list[str] = []
    weight_sum = 0.0
    for skill in profile.get("core_skills", []):
        aliases = [a.lower() for a in skill.get("aliases", [])] + [skill["name"].lower()]
        if any(a in hay for a in aliases):
            matched.append(skill["name"])
            weight_sum += float(skill.get("weight", 1))
    skill_score = 30.0 * min(1.0, weight_sum / 12.0)
    score += skill_score
    if matched:
        reasons.append("技能命中：" + "、".join(matched[:6]) + f"（{skill_score:.0f}/30）")
    else:
        reasons.append("未命中简历技能（0/30）")

    # C. 经验 (12)
    if any(k in exp_all for k in ["在校", "应届", "无经验", "1年以内", "经验不限", "不限"]):
        score += 12
        reasons.append("经验要求适合应届/无经验")
    elif not job["experience"]:
        score += 8
        reasons.append("未标注经验要求，可尝试")
    else:
        score += 3
        reasons.append(f"经验标注不明确：{job['experience'][:16]}")

    # D. 薪资 (12)：区间越贴合 7–13K 越高
    if smin and smax:
        if smin <= hi and smax >= lo:
            if smin >= lo * 0.85:
                score += 12
                reasons.append(f"薪资 {job['salary']} 落在 {lo:.0f}-{hi:.0f}K 区间")
            else:
                score += 8
                reasons.append(f"薪资 {job['salary']} 低于预期下限，仅作备选")
        else:
            score += 4
    else:
        score += 6
        reasons.append("薪资面议/未解析")

    # E. 城市 (8)：深圳/上海/珠海
    pref = [c if isinstance(c, str) else c.get("name", "") for c in profile.get("city_preference", [])]
    area = job["area"] + " " + company + " " + job.get("source_city", "")
    if any(c and c in area for c in pref):
        score += 8
        reasons.append("城市优先：" + (job["area"] or job.get("source_city", "")))
    else:
        score += 2
        reasons.append("城市不在优先范围")

    # F. 规模 / 双休 (8)
    if size >= 100:
        score += 5
        reasons.append(f"公司规模 {size} 人以上，符合要求")
    elif size_note:
        score += 3
        reasons.append(size_note)
    wk = job["tag_text"] + " " + job["jd"]
    if any(k in wk for k in D["weekend_bad"]):
        score -= 6
        reasons.append("标签/JD 出现单休或大小周")
    elif any(k in wk for k in D["weekend_ok"]):
        score += 3
        reasons.append("标明双休")

    score = max(0, min(100, round(score)))
    return {
        "score": score,
        "reasons": reasons,
        "rejected": False,
        "reject_reason": "",
        "matched_skills": matched,
    }


def rank_jobs(jobs: list[dict], profile: dict, cfg: dict) -> list[dict]:
    """去重 -> 打分 -> 过滤 -> 排序，返回带 score 字段的岗位列表。"""
    seen: set[str] = set()
    out: list[dict] = []
    min_score = int(cfg.get("match", {}).get("min_score", 60))
    for raw in jobs:
        job = normalize_job(raw)
        if not job["title"] or not job["company"]:
            continue
        if job["job_id"] in seen:
            continue
        seen.add(job["job_id"])
        verdict = score_job(job, profile, cfg)
        if verdict["rejected"]:
            continue
        if verdict["score"] < min_score:
            continue
        job.update(verdict)
        out.append(job)
    out.sort(key=lambda x: (-x["score"], x["company"]))
    return out[:int(cfg.get("match", {}).get("max_results", 40))]
