# -*- coding: utf-8 -*-
"""llm_message.py —— 用大模型按 JD + 简历写打招呼第一句

相比 jd_message.py 的规则组合版：
  * 规则版：模板骨架拼装，句子结构可辨认，但零成本、零延迟、绝不编造
  * LLM 版：真读 JD 和简历后自由生成，自然度高；代价是每条一次调用，且**可能编造**

所以这个模块的重点不是"调 API"，是**把编造和跑偏的可能性压到最低**：
  1. prompt 里明确区分「可以声称会的」和「只能提问的」技术项
  2. 输出必须过后处理：长度、联系方式、AI 腔、与最近消息的相似度
  3. 任何一步失败都返回 None，由调用方回退到规则版
  4. 按 job_id+JD 哈希缓存，同一岗位重试不重复烧钱
  5. 每日调用计数，超过 daily_cap 直接降级

支持任何 OpenAI 兼容端点（DeepSeek / 通义 / Kimi / 智谱 / 硅基流动 / Ollama / LM Studio）。
本机 ollama 可免 key。

自检：
    python llm_message.py --check
生成一条看看（不写入任何文件）：
    python llm_message.py --try "JD 文本或留空"
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
USAGE = DATA / "llm_usage.jsonl"
CACHE = DATA / "llm_cache.json"

BAD_PATTERNS = [
    r"1[3-9]\d{9}",                       # 手机号
    r"(微信|vx|VX|wechat|QQ|qq)\s*[:：]?\s*\w{5,}",
    r"[\w.+-]+@[\w-]+\.[\w.]+",           # 邮箱
    r"https?://",                          # 链接
    r"作为(一个)?(AI|人工智能|语言模型)",
    r"^(好的|当然|没问题)[，,。]",
    r"尊敬的",
]

AI_TASTE = [
    "致力于", "贵公司的发展", "个人优势", "综上所述", "希望能为贵公司",
    "期待能有这个机会", "如有幸", "百忙之中",
]


# ------------------------------------------------------------------ 配置

def _llm_cfg(cfg: dict) -> dict:
    return (cfg or {}).get("llm") or {}


def _win_user_env(name: str) -> str:
    """当前进程没继承到新设的 User 环境变量时，直接从注册表读（Windows）。"""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            v, _ = winreg.QueryValueEx(k, name)
            return str(v or "").strip()
    except Exception:
        return ""


def _getenv(name: str) -> str:
    return (os.environ.get(name) or "").strip() or _win_user_env(name)


def resolve_key(c: dict) -> str:
    k = str(c.get("api_key") or "").strip()
    if k:
        return k
    env = str(c.get("api_key_env") or "").strip()
    if env:
        v = _getenv(env)
        if v:
            return v
    for e in ("LLM_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY", "DASHSCOPE_API_KEY"):
        v = _getenv(e)
        if v:
            return v
    return ""


def _is_local(base: str) -> bool:
    return any(h in base for h in ("127.0.0.1", "localhost", "0.0.0.0", "::1"))


def available(cfg: dict) -> tuple[bool, str]:
    c = _llm_cfg(cfg)
    if not c.get("enabled"):
        return False, "llm.enabled=false（用规则版）"
    base = str(c.get("base_url") or "").rstrip("/")
    if not base:
        return False, "未配置 llm.base_url"
    model = str(c.get("model") or "")
    if not model:
        return False, "未配置 llm.model"
    if not resolve_key(c) and not _is_local(base):
        return False, "未配置 api_key（本机 ollama 可免）"
    return True, f"{base} / {model}"


# ------------------------------------------------------------------ 用量 / 缓存

def _today_calls() -> int:
    if not USAGE.exists():
        return 0
    today = date.today().isoformat()
    n = 0
    try:
        for line in USAGE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                if json.loads(line).get("date") == today:
                    n += 1
            except Exception:
                pass
    except Exception:
        return 0
    return n


def _log_usage(ok: bool, model: str, ms: int, note: str = "") -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    rec = {"date": date.today().isoformat(),
           "time": datetime.now().strftime("%H:%M:%S"),
           "model": model, "ok": bool(ok), "ms": ms, "note": note[:120]}
    try:
        with USAGE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _cache_key(job: dict, jd: str) -> str:
    raw = f"{job.get('job_id','')}|{job.get('title','')}|{job.get('company','')}|{(jd or '')[:300]}"
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def _load_cache() -> dict:
    try:
        return json.loads(CACHE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_cache(cache: dict) -> None:
    try:
        DATA.mkdir(parents=True, exist_ok=True)
        if len(cache) > 800:                      # 粗 LRU：留最近 800 条
            items = sorted(cache.items(), key=lambda kv: kv[1].get("ts", 0))[-800:]
            cache = dict(items)
        CACHE.write_text(json.dumps(cache, ensure_ascii=False, indent=0), encoding="utf-8")
    except Exception:
        pass


# ------------------------------------------------------------------ prompt

_BG = ""   # 方向背景，可由 config.direction.llm_background 注入


def configure(cfg: dict) -> None:
    """由调用方在启动时注入方向背景（可选）。"""
    global _BG
    d = cfg.get("direction") or {}
    _BG = str(d.get("llm_background") or "").strip()


SYSTEM = (
    "你是一名 2027 届应届生，在 BOSS直聘 上给 HR 发**第一条消息**。\n"
    "这不是寒暄，是一封 250~380 字的短信：让对方看出你真的读了 JD，并且愿意回一句。\n"
    "\n"
    "结构（严格按顺序，内容必须来自事实表）：\n"
    "1) 开头一句自报：姓名 + 学校 + 专业 + 届别 + 想投这个岗（可带\"实习/校招\"字样）。\n"
    "2) 先引用 JD 的原话或技术点（直接抄对方写的那个词），\n"
    "   要像真读过一样具体），再用 2~4 句逐条对应\"我做过的一件具体事\"。\n"
    "   必须落到具体名词（产品型号 / 框架名 / 工具名 / 量化结果），不能只写\"熟悉 XX\"。\n"
        "   颗粒度参考：把某指标从 A 优化到 B、用某方案解决某问题、踩过某个坑。\n"
    "3) 可选一句软性匹配：语言能力、读一手文档的习惯、AI 工具辅助等。\n"
    "4) 最后一句必须是**一个具体的、对方一句话就能回答的问题**，例如：\n"
    "   \"实习的到岗时间能不能按学期安排\"\"这个岗后续是笔试还是直接面试\"\n"
    "   \"2027 届是否开放\"\"团队这块目前主要用什么技术栈\"\n"
    "\n"
    "硬性要求：\n"
    "- 只能使用事实表里的内容；表里没有的器件、项目、公司、奖项一律不许编。\n"
    "- JD 要求但候选人没做过的技术：写成\"这块我还没接触过，想了解一下…\"，绝不能说做过。\n"
    "- 不要 emoji、不要\"尊敬的\"、不要排比句、不要感叹号堆砌。\n"
    "- 禁止这些空话：很感兴趣、方便进一步交流吗、期待能有这个机会、致力于、百忙之中、个人优势、贵公司的发展。\n"
    "- \"贵司\"\"贵公司\"最多出现一次。\n"
    "- 不要臆测岗位性质（实习/校招/全职/外包）：JD 没写就只说\"想投这个岗\"，不要自己加\"实习\"。\n"
    "- 只输出正文，不要标题、不要解释。"
)


def _trim(s: str, n: int) -> str:
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s[:n]


_RESUME_CACHE: dict = {}


def load_resume_text(cfg: dict, limit: int = 1600) -> str:
    """读简历正文（用于给模型更多细节素材）。找不到就返回空串，不影响主流程。"""
    key = str(cfg.get("resume_path") or "")
    if key in _RESUME_CACHE:
        return _RESUME_CACHE[key]
    cands = []
    if key:
        cands.append(Path(key))
    # 简历文件名从 config.llm.resume_files 读，不再写死
    for fn in (cfg.get("llm", {}).get("resume_files") or []):
        cands.append(ROOT / "data" / str(fn))
    try:
        cands += sorted((ROOT / "data").glob("*简历*.docx"),
                        key=lambda p: p.stat().st_mtime, reverse=True)[:2]
    except Exception:
        pass
    text = ""
    for p in cands:
        try:
            if p.exists():
                from resume_profile import read_resume_text
                t = read_resume_text(p)
                if len(t) > 300:
                    text = t
                    break
        except Exception:
            continue
    text = _trim(text, limit)
    _RESUME_CACHE[key] = text
    return text


def build_prompts(job: dict, jd: str, profile: dict, info: dict,
                  recent: list[str], cfg: dict | None = None) -> tuple[str, str]:
    strong = info.get("strong") or []
    gap = info.get("gap") or []
    matched = [n for n, _ in (info.get("matched") or [])]

    facts = [
        f"姓名：{profile.get('name','')}",
        f"学校/专业：{profile.get('school','')} · {profile.get('major','')}",
        f"届别：{profile.get('grade','')}",
        f"求职意向：{profile.get('intent','')}",
        f"技能：{profile.get('top_skills','')}",
    ]
    for p in (profile.get("projects") or [])[:4]:
        facts.append(f"项目：{_trim(p, 80)}")
    for h in (profile.get("highlights") or []):
        facts.append(f"亮点：{_trim(h, 90)}")
    for it in (profile.get("internships") or []):
        facts.append(f"实习：{_trim(it, 80)}")
    for h in (profile.get("honors") or [])[:6]:
        facts.append(f"证书/荣誉：{_trim(h, 40)}")

    hr_name = job.get("hr", "") or "（未知，可用「您好」）"
    lines = [
        f"岗位：{job.get('title','')}",
        f"公司：{job.get('company','')}",
        f"HR 称呼：{hr_name}",
    ]
    if job.get("area"):
        lines.append(f"地点：{job.get('area')}")
    if job.get("tags"):
        lines.append("标签：" + "、".join(job.get("tags")[:6]))
    lines.append("")
    lines.append("【JD 摘录】")
    lines.append(_trim(jd, 700) or "（未拿到 JD 正文，只能依据岗位标题和标签）")
    lines.append("")
    lines.append("【候选人事实（只能使用这些）】")
    lines.extend(facts)
    rt = load_resume_text(cfg or {})
    if rt:
        lines.append("")
        lines.append("【简历原文摘录（可从中挑最相关的细节，但不得编造）】")
        lines.append(rt)
    lines.append("")
    lines.append("【可以声称会的技术】" + ("、".join(strong) if strong else "、".join(matched) or "无"))
    if gap:
        lines.append("【JD 要求但候选人没做过的（只能提问，不能声称会）】" + "、".join(gap))
    if recent:
        lines.append("")
        heads = "｜".join(_trim(r, 12) for r in recent[-5:])
        lines.append(f"【已发消息的开头（这次开场必须不同）】{heads}")
        lines.append("【最近发过的招呼语（不要与这些雷同，不要复用句式）】")
        for r in recent[-5:]:
            lines.append("- " + _trim(r, 90))
    lines.append("")
    lines.append("现在写这一条招呼语（60~110 字），只输出正文：")
    return SYSTEM, "\n".join(lines)


# ------------------------------------------------------------------ 调用

def _chat(system: str, user: str, c: dict, temperature: float | None = None) -> str:
    base = str(c.get("base_url") or "").rstrip("/")
    url = base + "/chat/completions"
    payload = {
        "model": c.get("model"),
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "temperature": float(c.get("temperature", 0.9)) if temperature is None else temperature,
        "max_tokens": int(c.get("max_tokens", 220)),
        "stream": False,
    }
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    key = resolve_key(c)
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    timeout = int(c.get("timeout_sec", 45))
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = json.loads(resp.read().decode("utf-8", "replace"))
    try:
        return (body["choices"][0]["message"]["content"] or "").strip()
    except Exception:
        raise RuntimeError(f"返回结构异常: {str(body)[:160]}")


# ------------------------------------------------------------------ 后处理

def sanitize(text: str) -> str:
    t = str(text or "").strip()
    t = re.sub(r"^```.*?\n|```$", "", t, flags=re.S)      # 代码块
    t = re.sub(r"^\s*(招呼语|话术|回复|答案)\s*[:：]\s*", "", t)
    t = t.strip().strip('"“”「」\'')
    t = re.sub(r"\s*\n+\s*", " ", t)
    t = re.sub(r"\s{2,}", " ", t)
    # 中英之间留单空格，中文之间不留
    t = re.sub(r"([\u4e00-\u9fa5])([A-Za-z0-9])", r"\1 \2", t)
    t = re.sub(r"([A-Za-z0-9])([\u4e00-\u9fa5])", r"\1 \2", t)
    t = re.sub(r"([\u4e00-\u9fa5]) ([\u4e00-\u9fa5])", r"\1\2", t)
    t = t.strip()
    # 模型偶尔忘了句末标点
    if t and t[-1] not in "。！？!?…":
        t += "？" if re.search(r"(吗|呢|么)$", t) else "。"
    return t


def validate(text: str, recent: list[str], min_len: int, max_len: int,
             sim_limit: float) -> tuple[bool, str]:
    if not text:
        return False, "空输出"
    if len(text) < min_len:
        return False, f"过短({len(text)}字)"
    if len(text) > max_len:
        return False, f"过长({len(text)}字)"
    for p in BAD_PATTERNS:
        if re.search(p, text, re.I):
            return False, f"命中禁用模式 {p}"
    hits = [w for w in AI_TASTE if w in text]
    if hits:
        return False, f"套话：{hits[0]}"
    if text.count("！") > 2 or text.count("!") > 2:
        return False, "感叹号过多"
    try:
        from jd_message import similarity
        for r in recent[-80:]:
            if r and similarity(text, r) >= sim_limit:
                return False, f"与历史相似度 {similarity(text, r):.2f}"
    except Exception:
        pass
    return True, ""


# ------------------------------------------------------------------ 对外入口

def generate(job: dict, jd: str, profile: dict, cfg: dict,
             recent: list[str] | None = None, force: bool = False) -> str | None:
    """生成一条招呼语。任何环节失败返回 None，由调用方回退规则版。"""
    recent = recent or []
    ok, why = available(cfg)
    if not ok:
        return None
    c = _llm_cfg(cfg)
    model = str(c.get("model") or "")

    ck = _cache_key(job, jd)
    cache = _load_cache() if c.get("cache", True) else {}
    if not force and ck in cache:
        cached = cache[ck].get("text", "")
        if cached:
            return cached

    if _today_calls() >= int(c.get("daily_cap", 150)):
        return None

    try:
        from jd_message import analyze_jd
        info = analyze_jd(jd, job, profile)
    except Exception:
        info = {"strong": [], "gap": [], "matched": []}

    system, user = build_prompts(job, jd, profile, info, recent, cfg)
    min_len = int(c.get("min_len", 60))
    max_len = int(c.get("max_len", 170))
    sim_limit = float(c.get("sim_limit", 0.45))
    retries = int(c.get("retries", 1))

    last_reason = ""
    for attempt in range(retries + 1):
        t0 = time.time()
        try:
            raw = _chat(system, user, c)
        except urllib.error.HTTPError as e:
            _log_usage(False, model, int((time.time() - t0) * 1000), f"HTTP {e.code}")
            last_reason = f"HTTP {e.code}"
            break
        except Exception as e:
            _log_usage(False, model, int((time.time() - t0) * 1000), str(e))
            last_reason = str(e)[:80]
            break

        text = sanitize(raw)
        good, reason = validate(text, recent, min_len, max_len, sim_limit)
        _log_usage(good, model, int((time.time() - t0) * 1000), reason or "ok")
        if good:
            if c.get("cache", True):
                cache[ck] = {"text": text, "ts": time.time()}
                _save_cache(cache)
            return text

        last_reason = reason
        # 不合规就再要一次，并把原因写进 user，让模型自己避开
        user = user + f"\n\n上一次输出被拒：{reason}。请重写，严格满足字数与禁止项。"

    if last_reason:
        print(f"[LLM] 放弃（{last_reason}），回退规则版")
    return None


# ------------------------------------------------------------------ 自检

def _check() -> int:
    cfg = {}
    try:
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    except Exception as e:
        print(f"读 config.json 失败：{e}")
        return 2
    ok, why = available(cfg)
    c = _llm_cfg(cfg)
    print(f"enabled   : {c.get('enabled')}")
    print(f"base_url  : {c.get('base_url')}")
    print(f"model     : {c.get('model')}")
    print(f"api_key   : {'已配置' if resolve_key(c) else '未配置'}")
    print(f"今日调用  : {_today_calls()} / {c.get('daily_cap', 150)}")
    print(f"可用      : {ok}  {why}")
    if not ok:
        print("\n配置方法（config.json 的 llm 段）：")
        print('  "enabled": true,')
        print('  "base_url": "https://api.deepseek.com/v1",')
        print('  "model": "deepseek-chat",')
        print('  "api_key_env": "DEEPSEEK_API_KEY"   // 或直接填 "api_key"')
        print("本机 ollama 示例：base_url=http://127.0.0.1:11434/v1, model=qwen2.5:7b，不需要 key")
        return 1
    print("\n发一次最小请求测试 ...")
    try:
        t0 = time.time()
        r = _chat("只回复两个字：收到", "测试", c, temperature=0)
        print(f"OK  {int((time.time()-t0)*1000)}ms  ->  {r[:60]}")
        return 0
    except Exception as e:
        print(f"调用失败：{e}")
        return 3


def _try_one(jd_arg: str) -> int:
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    prof = json.loads((ROOT / "profile.json").read_text(encoding="utf-8"))
    job = {"job_id": "demo", "title": "嵌入式软件工程师（电机控制）",
           "company": "深浦电气", "hr": "张女士", "area": "深圳"}
    jd = jd_arg or ("负责无刷电机驱动控制软件开发，基于 STM32 完成 FOC 算法实现；熟悉 PID 闭环、"
                    "霍尔编码器测速、PWM 输出与 ADC 采样；会用示波器调试；"
                    "有 FreeRTOS 多任务开发经验优先。本科及以上，应届可投。")
    print("JD:", jd[:120], "...\n")
    recent = []
    for i in range(3):
        t = generate(job, jd, prof, cfg, recent=recent, force=True)
        if t:
            recent.append(t)
            print(f"[{i+1}] {len(t)}字", t)
        else:
            print(f"[{i+1}]", "（LLM 不可用或输出不合规 -> 调用方会回退规则版）")
    return 0


if __name__ == "__main__":
    if "--check" in sys.argv:
        raise SystemExit(_check())
    if "--try" in sys.argv:
        i = sys.argv.index("--try")
        arg = sys.argv[i + 1] if len(sys.argv) > i + 1 else ""
        raise SystemExit(_try_one(arg))
    print(__doc__)
