# -*- coding: utf-8 -*-
"""send_cdp.py —— 用裸 CDP 完成"打开岗位 → 读 JD → 生成话术 → 打招呼 → 输入 → 发送"

为什么另起一份：Playwright 附着会被 browser-check 抓（2026-11-27 实测导航 2 秒被弹回），
而裸 CDP 的 Page.navigate / Input.* 没有这个问题。

流程里每一步都对应真实用户动作：
    navigate(详情页) → 读 JD/薪资 → 点「立即沟通」→ 等聊天页 → 点输入框 → 逐字输入 → 回车

用法：
    python send_cdp.py --limit 1 --dry      # 只跑流程到生成话术，不点沟通
    python send_cdp.py --limit 1            # 真发 1 条
    python send_cdp.py --limit 3
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
import time
from datetime import datetime
from pathlib import Path

import requests

from cdp_client import CDP, CDPError

ROOT = Path(__file__).resolve().parent
CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))

# 把 config.direction 注入到话术模块（技能词典 / 方向背景）
try:
    import llm_message as _lm, jd_message as _jm
    _lm.configure(CFG)
    _jm.configure(CFG)
except Exception:
    pass
PROF = json.loads((ROOT / "profile.json").read_text(encoding="utf-8"))
SENT = ROOT / "data" / "sent.jsonl"


# ------------------------------------------------------------------ 薪资

def parse_salary_k(text: str) -> tuple[float, float, str]:
    """返回 (minK, maxK, 口径)。口径: month/hour/day/unknown"""
    s = (text or "").replace(" ", "")
    if not s:
        return 0.0, 0.0, "unknown"
    if re.search(r"元/时|元/小时|/时", s):
        return 0.0, 0.0, "hour"
    if re.search(r"元/天|/天", s):
        return 0.0, 0.0, "day"
    m = re.search(r"(\d+(?:\.\d+)?)\s*[-~至]\s*(\d+(?:\.\d+)?)\s*元/?月", s)
    if m:
        return float(m.group(1)) / 1000, float(m.group(2)) / 1000, "month"
    m = re.search(r"(\d+(?:\.\d+)?)\s*[k千]\s*[-~至]\s*(\d+(?:\.\d+)?)\s*[k千]", s, re.I)
    if m:
        return float(m.group(1)), float(m.group(2)), "month"
    m = re.search(r"(\d+(?:\.\d+)?)\s*[-~至]\s*(\d+(?:\.\d+)?)\s*[k千]", s, re.I)
    if m:
        return float(m.group(1)), float(m.group(2)), "month"
    m = re.search(r"(\d+(?:\.\d+)?)\s*[-~至]\s*(\d+(?:\.\d+)?)\s*万", s)
    if m:
        return float(m.group(1)) * 10, float(m.group(2)) * 10, "month"
    m = re.search(r"(\d+(?:\.\d+)?)\s*[k千]", s, re.I)
    if m:
        return float(m.group(1)), float(m.group(1)), "month"
    if "面议" in s:
        return 0.0, 0.0, "unknown"
    return 0.0, 0.0, "unknown"


# ------------------------------------------------------------------ DOM 读取

READ_JD = r"""(() => {
  const q = s => { const e = document.querySelector(s); return e ? (e.innerText || '').trim() : ''; };
  const jd = q('.job-sec-text') || q('.job-detail-body') || q('.job-detail-section .text') || '';
  return {title: q('h1') || q('.name'), salary: q('.salary') || q('.job-primary .salary'),
          jd: jd.slice(0, 1600), len: jd.length};
})()"""

FIND_CHAT_INPUT = r"""(() => {
  const sels = ['.startchat-dialog textarea', 'textarea.input-area', '.chat-dialog textarea',
                '#chat-input', '.chat-input', 'div[contenteditable="true"]', 'textarea'];
  for (const s of sels) {
    const e = document.querySelector(s);
    if (e) {
      const r = e.getBoundingClientRect();
      if (r.width > 40 && r.height > 10) {
        return {sel: s, x: r.x + r.width / 2, y: r.y + r.height / 2, w: r.width,
                val: (e.value !== undefined ? e.value : e.innerText) || ''};
      }
    }
  }
  return null;
})()"""

READY_SEL = '.startchat-dialog, textarea.input-area, #chat-input, .chat-input'

FIND_SEND = r"""(() => {
  const sels = ['.startchat-dialog .send-message', '.send-message', '.btn-send', '.chat-op .btn-sure'];
  const all = [];
  for (const s of sels) {
    document.querySelectorAll(s).forEach(e => {
      const r = e.getBoundingClientRect();
      if (r.width < 8 || r.height < 8) return;
      const cls = String(e.className || '');
      all.push({sel: s, x: r.x + r.width / 2, y: r.y + r.height / 2, cls: cls,
                disabled: /disable|disabled/.test(cls)});
    });
  }
  const live = all.find(x => !x.disabled);
  return live || all[0] || null;
})()"""

CHECK_SENT = r"""(() => {
  const body = document.body.innerText || '';
  return {has: body.indexOf(PROBE_TEXT) >= 0, len: body.length,
          tail: body.slice(-180).replace(/\n/g, ' | ')};
})()"""

FIND_STARTCHAT = r"""(() => {
  const sels = ['.btn-startchat', '.btn-v2.btn-startchat', '.op-btn-chat', '.btn-startchat-wrap'];
  for (const s of sels) {
    const e = document.querySelector(s);
    if (e) {
      const r = e.getBoundingClientRect();
      if (r.width > 10 && r.height > 10) {
        return {sel: s, x: r.x + r.width / 2, y: r.y + r.height / 2, text: (e.innerText || '').trim()};
      }
    }
  }
  return null;
})()"""

CHAT_STATE = r"""(() => ({
  url: location.href,
  hasInput: !!document.querySelector('#chat-input, .chat-input, div[contenteditable="true"], textarea'),
  bodyHead: (document.body.innerText || '').slice(0, 160)
}))()"""


def find_chat_target(port: int = 9222, timeout: float = 8.0) -> str | None:
    """点击「立即沟通」后可能新开标签页，找 chat 页的 target id。"""
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            ts = requests.get(f"http://127.0.0.1:{port}/json", timeout=3).json()
            for t in ts:
                if t.get("type") == "page" and "/web/geek/chat" in (t.get("url") or ""):
                    return t["webSocketDebuggerUrl"]
        except Exception:
            pass
        time.sleep(0.6)
    return None


# ------------------------------------------------------------------ 主流程

def _gen_message(job: dict, jd: str) -> str:
    """生成话术。

    2026-11-30 起：用户改为固定招呼语（config.message.fixed_text），
    所有岗位都发同一条，不再按 JD 定制、也不再调 LLM。
    配了固定文案就直接返回，后面那套 LLM/规则逻辑只作为没配时的兜底。
    """
    fixed = str(CFG.get("message", {}).get("fixed_text") or "").strip()
    if fixed:
        return fixed

    from jd_message import build_jd_message
    import llm_message
    recent = []
    if SENT.exists():
        for line in SENT.read_text(encoding="utf-8").splitlines()[-60:]:
            try:
                r = json.loads(line)
                if r.get("message"):
                    recent.append(r["message"])
            except Exception:
                pass
    ok_llm, _ = llm_message.available(CFG)
    msg = None
    if ok_llm:
        msg = llm_message.generate(job, jd, PROF, CFG, recent=recent)
    if not msg:
        msg = build_jd_message(job, jd, PROF, recent=recent, limit=0.45)
    return msg


def send_one(c: CDP, job: dict, dry: bool = False, out: dict | None = None) -> dict:
    """顺序刻意设计成：navigate → 读 JD → **立刻点击** → 等聊天窗 → 再生成话术。

    之前把 LLM 生成放在点击之前，那 2~3 秒的空档会让「立即沟通」的点击失效
    （单独跑诊断脚本能弹出聊天窗，插进完整流程就弹不出来）。所以把耗时的
    LLM 调用挪到点击之后、输入之前。
    """
    res = {"ok": False, "skipped": False, "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "job_id": job.get("job_id", ""), "title": job.get("title", ""),
           "company": job.get("company", ""), "url": job.get("url", ""),
           "stage": "", "error": "", "message": "", "salary_detail": "", "jd_len": 0}

    c.navigate(job["url"], timeout=30)
    res["stage"] = "打开岗位页"
    if "job_detail" not in c.page_url():
        res["error"] = f"导航后地址异常：{c.page_url()[:80]}"
        return res

    if not c.wait_for(".btn-startchat", timeout=12):
        res["error"] = "未找到「立即沟通」按钮（可能岗位下线/需要完善简历）"
        return res
    # 关键：按钮出现 ≠ 事件已绑定，静置一下再点，否则偶发点空
    time.sleep(random.uniform(0.6, 1.0))

    # ---- 一次 evaluate 取 JD + 薪资 ----
    info = c.ev(READ_JD) or {}
    if not isinstance(info, dict) or info.get("__error"):
        info = {}
    jd = str(info.get("jd") or "")
    sal = str(info.get("salary") or "")
    res["jd_len"] = len(jd)
    res["salary_detail"] = sal

    smin, smax, kind = parse_salary_k(sal)
    lo = float(CFG.get("search", {}).get("salary_min_k", 7) or 7)
    hi = float(CFG.get("search", {}).get("salary_max_k", 13) or 13)
    if kind in ("hour", "day"):
        res.update(skipped=True, stage="薪资口径", error=f"非月薪制：{sal}")
        return res
    if smin > 0 and smax > 0 and (smax > hi + 1e-6 or smin < lo - 1e-6):
        res.update(skipped=True, stage="薪资不符", error=f"详情页 {sal} 不在 {lo:.0f}-{hi:.0f}K")
        return res
    print(f"    [JD] {len(jd)} 字  薪资 {sal or '未标注'}", flush=True)

    if dry:
        msg = _gen_message(job, jd)
        res.update(ok=True, stage="dry-run", message=msg)
        print(f"    [话术] {len(msg)} 字：{msg[:56]}...")
        return res

    # ---- 立刻点击（紧跟页面就绪，中间不插任何耗时操作）----
    res["stage"] = "点击立即沟通"
    probe = c.ev("""(() => {
      const e = document.querySelector('.btn-startchat');
      if (!e) return null;
      const r = e.getBoundingClientRect();
      const x = r.x + r.width / 2, y = r.y + r.height / 2;
      const at = document.elementFromPoint(x, y);
      const ok = at && (at === e || e.contains(at) || at.contains(e));
      return {x: x, y: y, covered: !ok, text: (e.innerText || '').trim(),
              top: at ? (at.tagName + '.' + String(at.className).slice(0, 30)) : null};
    })()""")
    if not probe:
        res["error"] = "按钮消失"
        return res
    if probe.get("covered"):
        print(f"    [遮挡] {probe.get('top')} 挡住按钮，Esc 后重试", flush=True)
        c.press("Escape")
        time.sleep(0.6)
        probe = c.ev("""(() => {
          const e = document.querySelector('.btn-startchat');
          if (!e) return null;
          const r = e.getBoundingClientRect();
          return {x: r.x + r.width / 2, y: r.y + r.height / 2, text: (e.innerText || '').trim()};
        })()""") or probe

    was_chat = "继续" in str(probe.get("text") or "")

    # 「继续沟通」按钮带 redirect-url（聊天页完整地址，含 securityId）。
    # 它的点击是 JS 跳转，CDP 点击常常不生效 —— 直接读属性导航过去更稳。
    redirect = c.ev("""(() => {
      const b = document.querySelector('.btn-startchat');
      return b ? (b.getAttribute('redirect-url') || '') : '';
    })()""")
    # 只有「继续沟通」（已建立会话）才用 redirect-url 直达聊天页；
    # 「立即沟通」（首次）跳过去聊天页是空的，没有选中会话，必须点按钮走 startchat-dialog。
    if was_chat and isinstance(redirect, str) and "/web/geek/chat" in redirect:
        url = "https://www.zhipin.com" + redirect if redirect.startswith("/") else redirect
        print(f"    [跳转] 直接导航到聊天页（绕过点击）", flush=True)
        try:
            c.navigate(url, timeout=30)
        except Exception as e:
            print(f"    [跳转失败] {str(e)[:60]}", flush=True)
        time.sleep(2.0)
    else:
        print(f"    [点击] 「{probe.get('text')}」 @ ({probe['x']:.0f},{probe['y']:.0f})", flush=True)
        c.click_at(probe["x"], probe["y"], settle=1.0)

    # ---- 等输入区 ----
    res["stage"] = "等待输入区"
    # 已沟通的岗位也可能打开 startchat-dialog（不是聊天页），所以两种情况都找
    wait_sel = READY_SEL
    time.sleep(2.0)          # 给 dialog / 聊天页渲染时间，别急着判失败
    retried = 0
    # 重试前先看弹窗是不是已经出来了（第一次点击常常是成功的）
    while retried < 3 and not c.wait_for(wait_sel, timeout=6):
        if c.count(wait_sel) > 0:
            break
        retried += 1
        print(f"    [重试 {retried}/3] 未出现输入区，重新取坐标再点", flush=True)
        p2 = c.ev("""(() => {
          const e = document.querySelector('.btn-startchat');
          if (!e) return null;
          const r = e.getBoundingClientRect();
          return {x: r.x + r.width / 2, y: r.y + r.height / 2};
        })()""")
        if not p2:
            break
        c.click_at(p2["x"], p2["y"], settle=1.6)
    if not c.wait_for(wait_sel, timeout=4):
            # 不再尝试切换标签页（会替换掉主连接，导致后续全部"未连接"），
            # redirect-url 已经是直达聊天页，这里只延长等待。
            if not c.wait_for(wait_sel, timeout=12):
                res["error"] = f"输入区未出现（url={c.page_url()[:70]}）"
                return res

                res["error"] = f"输入区未出现（url={c.page_url()[:70]}）"
                return res

    # ---- 现在才生成话术（点击已经完成，耗时不影响交互）----
    res["stage"] = "生成话术"
    msg = _gen_message(job, jd)
    res["message"] = msg
    print(f"    [话术] {len(msg)} 字：{msg[:56]}...", flush=True)

    # ---- 输入 ----
    res["stage"] = "输入话术"
    inp = c.ev(FIND_CHAT_INPUT)
    if not inp:
        res["error"] = "输入框不可定位"
        return res
    print(f"    [输入] {inp['sel']} @ ({inp['x']:.0f},{inp['y']:.0f})", flush=True)
    c.click_at(inp["x"], inp["y"], settle=0.4)
    if (inp.get("val") or "").strip():
        print("    [清空] 输入框有残留文本", flush=True)
        c.call("Input.dispatchKeyEvent", {"type": "rawKeyDown", "key": "a",
                                          "windowsVirtualKeyCode": 65, "modifiers": 2})
        c.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "a",
                                          "windowsVirtualKeyCode": 65, "modifiers": 2})
        time.sleep(0.2)
        c.press("Backspace")
        time.sleep(0.3)
    t0 = time.time()
    c.type_text(msg, per_char=(0.05, 0.11))
    print(f"    [输入] 完成 {time.time() - t0:.0f}s", flush=True)
    time.sleep(random.uniform(0.5, 1.2))

    # ---- 发送 ----
    res["stage"] = "发送"
    sb = None
    for _ in range(8):
        sb = c.ev(FIND_SEND)
        if sb and not sb.get("disabled"):
            break
        time.sleep(0.5)
    if sb and not sb.get("disabled"):
        print(f"    [发送] {sb.get('cls','')[:30]} @ ({sb['x']:.0f},{sb['y']:.0f})", flush=True)
        c.click_at(sb["x"], sb["y"], settle=1.0)
    else:
        print("    [发送] 按钮不可用，用 Enter", flush=True)
        c.press("Enter")
    time.sleep(random.uniform(1.5, 2.5))

    # ---- 校验 ----
    res["stage"] = "校验"
    probe_txt = json.dumps(msg[:26], ensure_ascii=False)
    chk = c.ev(CHECK_SENT.replace("PROBE_TEXT", probe_txt)) or {}
    after = c.ev(FIND_CHAT_INPUT) or {}
    left = (after.get("val") or "").strip()
    if left and left[:20] == msg[:20]:
        res["error"] = "文本仍在输入框，发送未成功"
        return res
    if not chk.get("has"):
        res["error"] = f"页面未出现该消息（尾部：{str(chk.get('tail'))[:70]}）"
        return res
    res.update(ok=True, stage="完成", sent_text_verified=True)
    return res


def main() -> int:
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=1)
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--start", type=int, default=0, help="跳过前 N 条")
    args = ap.parse_args()

    jobs = json.loads((ROOT / "data" / "jobs.json").read_text(encoding="utf-8"))
    sent_ids = set()
    if SENT.exists():
        for line in SENT.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
                if r.get("ok"):
                    sent_ids.add(r.get("job_id"))
            except Exception:
                pass
    SKIP_FILE = ROOT / "data" / "skip_jobs.json"
    skipped_ids: set[str] = set()
    if SKIP_FILE.exists():
        try:
            skipped_ids = set(json.loads(SKIP_FILE.read_text(encoding="utf-8")))
        except Exception:
            skipped_ids = set()

    todo = [j for j in jobs
            if j.get("job_id") not in sent_ids and j.get("job_id") not in skipped_ids][args.start:]
    if not todo:
        print("没有可投递的岗位")
        return 1

    print(f"[批量] 目标成功 {args.limit} 条，候选 {len(todo)} 条（dry={args.dry}）；"
          f"薪资不符的会跳过且不占额度")
    ok = 0
    with CDP() as c:
        i = 0
        while i < len(todo) and ok < args.limit:
            job = todo[i]
            i += 1
            idx_label = f"{i}/{len(todo)}"
            print(f"\n[{idx_label}] {job['title'][:24]} @ {job['company'][:14]}", flush=True)
            try:
                rec = send_one(c, job, dry=args.dry)
            except CDPError as e:
                print(f"    [CDP错误] {str(e)[:120]}")
                rec = {"ok": False, "job_id": job.get("job_id"), "title": job.get("title"),
                       "company": job.get("company"), "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                       "error": f"CDP: {str(e)[:120]}", "stage": "cdp"}
            except Exception as e:
                print(f"    [异常] {str(e)[:120]}")
                rec = {"ok": False, "job_id": job.get("job_id"), "title": job.get("title"),
                       "company": job.get("company"), "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                       "error": str(e)[:160], "stage": "exception"}

            if rec.get("ok"):
                ok += 1
                print("    [OK] 已发送")
            elif rec.get("skipped"):
                print(f"    [跳过] {rec.get('error')}")
                skipped_ids.add(job.get("job_id"))
                SKIP_FILE.parent.mkdir(parents=True, exist_ok=True)
                SKIP_FILE.write_text(json.dumps(sorted(x for x in skipped_ids if x),
                                                ensure_ascii=False, indent=1), encoding="utf-8")
            else:
                print(f"    [FAIL] {rec.get('stage')}: {rec.get('error')}")

            if not args.dry:
                SENT.parent.mkdir(parents=True, exist_ok=True)
                with SENT.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")

            if i < len(todo) and ok < args.limit and not args.dry:
                wait = random.uniform(60, 180) if rec.get("ok") else random.uniform(6, 14)
                print(f"    ... 等下一条 {wait:.0f}s")
                time.sleep(wait)

    print(f"\n[完成] 成功 {ok}/{len(todo)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
