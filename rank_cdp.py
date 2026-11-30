# -*- coding: utf-8 -*-
"""rank_cdp.py —— 把 collect_cdp.py 抓到的原始岗位过一遍 matcher，生成 jobs.json + Excel。

collect_cdp.py 只负责"抓"，筛选/打分/去重仍然是 matcher 的活。

用法：
    python rank_cdp.py                 # 读 data/jobs_cdp.json
    python rank_cdp.py --in data/x.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="inp", default="data/jobs_cdp.json")
    ap.add_argument("--out", dest="out", default="data/jobs.json")
    args = ap.parse_args()

    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    prof = json.loads((ROOT / "profile.json").read_text(encoding="utf-8"))
    src = ROOT / args.inp
    if not src.exists():
        print(f"缺少 {src}，先跑 collect_cdp.py")
        return 2
    raw = json.loads(src.read_text(encoding="utf-8"))
    print(f"[rank] 原始 {len(raw)} 条")

    from matcher import rank_jobs
    jobs = rank_jobs(raw, prof, cfg)
    print(f"[rank] 通过筛选 {len(jobs)} 条（阈值 {cfg['match']['min_score']} 分）")

    out = ROOT / args.out
    out.write_text(json.dumps(jobs, ensure_ascii=False, indent=2), encoding="utf-8")

    # 已投递的不算可投
    sent_ids: set[str] = set()
    sp = ROOT / "data" / "sent.jsonl"
    if sp.exists():
        for line in sp.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
                if r.get("ok"):
                    sent_ids.add(r.get("job_id", ""))
            except Exception:
                pass
    todo = [j for j in jobs if j.get("job_id") not in sent_ids]
    print(f"[rank] 未投递 {len(todo)} 条  ->  {out}")

    for j in jobs[:12]:
        print(f"  {j['score']:>3}分 | {j['title'][:20]:<20} | {j['company'][:14]:<14} | {j['salary']}")
    if len(jobs) > 12:
        print(f"  ... 其余 {len(jobs) - 12} 条")
    return 0


if __name__ == "__main__":
    sys.exit(main())
