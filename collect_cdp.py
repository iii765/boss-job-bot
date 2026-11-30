# -*- coding: utf-8 -*-
"""collect_cdp.py —— 用裸 CDP 采集岗位（替代 Playwright 版 collect）

背景（2026-11-27 实测）：Playwright 通过 CDP 附着时 Runtime.enable + 注入初始化
脚本，会被 BOSS 的 browser-check 抓到，/web/geek/jobs 导航 2 秒后被弹回首页。
同样的导航改用裸 CDP 的 Page.navigate 就能正常渲染。

所以采集改走裸 CDP：navigate（URL 直接翻页，不点按钮）→ 等卡片 → evaluate 提取。

用法：
    python collect_cdp.py                # 按 config 走 max_navigations_per_run 页
    python collect_cdp.py --pages 3      # 本次只走 3 页
    python collect_cdp.py --current      # 零导航，只读当前页
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import boss_bot
from cdp_client import CDP, CDPError

ROOT = Path(__file__).resolve().parent
CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
SEL = CFG["selectors"]
FIELDS = {k: SEL.get(k, []) for k in
          ("f_title", "f_salary", "f_company", "f_tags", "f_area", "f_hr", "f_link")}

EXTRACT_EXPR = "(%s)(%s)" % (
    boss_bot.JS_EXTRACT,
    json.dumps({"cardSel": "li.job-card-box", "fields": FIELDS}, ensure_ascii=False),
)


def extract(c: CDP) -> list[dict]:
    v = c.ev(EXTRACT_EXPR)
    if isinstance(v, dict) and v.get("__error"):
        print(f"  [warn] 提取异常: {v['__error'][:100]}")
        return []
    return v if isinstance(v, list) else []


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pages", type=int, default=0, help="本次最多走几页（默认取 config）")
    ap.add_argument("--current", action="store_true", help="零导航，只读当前页")
    ap.add_argument("--out", default="data/jobs_cdp.json")
    args = ap.parse_args()

    s = CFG["search"]
    cities = s.get("cities") or [{"name": s.get("city_name", "全国"), "code": s.get("city", "100010000")}]
    kws = s.get("keywords") or ["嵌入式软件"]
    pages = int(s.get("pages_per_keyword", 1))
    nav_max = args.pages or int(s.get("max_navigations_per_run", 12))
    lo, hi = (float(x) for x in (s.get("nav_delay_sec") or [12, 35]))

    all_tasks = [(c0, k, p) for k in kws for c0 in cities for p in range(1, pages + 1)]
    off_file = ROOT / "data" / "collect_offset.json"
    try:
        start = int(json.loads(off_file.read_text(encoding="utf-8")).get("offset", 0))
    except Exception:
        start = 0
    start %= max(1, len(all_tasks))
    tasks = (all_tasks[start:] + all_tasks[:start])

    collected: list[dict] = []

    with CDP() as c:
        print(f"[CDP] 已连接，当前页 {c.page_url()[:90]}")

        if args.current:
            print("[采集] 零导航：只读当前页")
            rows = extract(c)
            for r in rows:
                r["source_keyword"] = "当前页"
                r["source_city"] = ""
            collected = [r for r in rows if r.get("title") and r.get("company")]
            print(f"[采集] 取到 {len(collected)} 条")
        else:
            todo = tasks[:nav_max]
            print(f"[采集] 本次 {len(todo)} 页（第 {start + 1}/{len(all_tasks)} 组起），"
                  f"页间 {lo:.0f}~{hi:.0f} 秒")
            for idx, (city, kw, pno) in enumerate(todo, 1):
                cname = city.get("name", "")
                ccode = str(city.get("code", "100010000"))
                # 轮换排序方式：BOSS 默认按相关度排，新发布/不同排序会命中不同结果集。
                # 2026-11-30 实测 sort=1 / sortType=time 能捞出默认排序里没有的岗位。
                SORTS = ["", "&sort=1", "&sortType=time", "&sort=time"]
                sort_suffix = SORTS[(start + idx) % len(SORTS)]
                url = ("https://www.zhipin.com/web/geek/jobs?"
                       f"query={quote(kw)}&city={ccode}&page={pno}{sort_suffix}")
                sort_label = sort_suffix or "(默认排序)"
                print(f"[{idx}/{len(todo)}] {cname} / 「{kw}」 第 {pno} 页{sort_label} ...", end=" ", flush=True)
                try:
                    c.navigate(url, timeout=30)
                except CDPError as e:
                    print(f"导航失败 {str(e)[:60]}")
                    continue

                got = c.wait_for("li.job-card-box", timeout=15, min_count=1)
                if not got:
                    n2 = c.count('[class*="job-card"]')
                    print(f"无卡片（job-card*={n2}） url={c.page_url()[:70]}")
                    if "_security_check" in c.page_url():
                        print("  [中止] 命中 browser-check，停止本轮")
                        break
                    continue

                rows = extract(c)
                ok = 0
                for r in rows:
                    if r.get("title") and r.get("company"):
                        r["source_keyword"] = kw
                        r["source_city"] = cname
                        collected.append(r)
                        ok += 1
                print(f"{ok} 条，累计 {len(collected)}")

                if idx < len(todo):
                    wait = random.uniform(lo, hi)
                    print(f"     等待 {wait:.0f}s")
                    time.sleep(wait)

            off_file.parent.mkdir(parents=True, exist_ok=True)
            off_file.write_text(json.dumps(
                {"offset": (start + len(todo)) % max(1, len(all_tasks)),
                 "updated": datetime.now().isoformat(timespec="seconds")},
                ensure_ascii=False, indent=2), encoding="utf-8")

    # 写结果（按 job_id 去重合并）
    out = ROOT / args.out
    old: list[dict] = []
    if out.exists():
        try:
            old = json.loads(out.read_text(encoding="utf-8"))
        except Exception:
            old = []

    def jid(r: dict) -> str:
        u = r.get("url") or ""
        if "/job_detail/" in u:
            return u.split("/job_detail/")[1].split(".")[0]
        return (r.get("title", "") + "|" + r.get("company", ""))

    merged = {jid(r): r for r in old}
    new_n = 0
    for r in collected:
        k = jid(r)
        if k not in merged:
            new_n += 1
        merged[k] = r
    out.write_text(json.dumps(list(merged.values()), ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\n[结果] 本次 {len(collected)} 条，新增 {new_n} 条，库内共 {len(merged)} 条 -> {out}")

    # 打印前几条看看质量
    for r in collected[:6]:
        print(f"   {r['title'][:22]:<22} | {r['salary']:<22} | {r['company'][:14]:<14} | {r['area'][:10]}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
