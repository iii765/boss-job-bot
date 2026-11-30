"""
scheduler.py —— 发送节奏调度：时段窗口 / 日内配额 / 爬坡 / 熔断

为什么不能简单把 max_per_day 改成 130：
  BOSS 的日沟通额度确实是 130 上下，但"用满额度"和"像人一样用满额度"是两件事。
  125 条摊在 9~10 小时里 = 平均 4~5 分钟一条，这个密度本身是可信的（海投就是这个节奏），
  真正暴露的是：均匀间隔、全天在线、单窗口爆发、同一句话。

所以这一层的职责是：
  1. 把总量拆进 3 个活跃窗口（上午/下午/晚上），窗口之间真的停；
  2. 窗口内用「理想均速 ± 对数正态抖动」追赶配额 —— 落后就加快、超前就拉长；
  3. 新账号按 daily_ramp 爬坡，不要第一天就怼满；
  4. 命中验证码/额度耗尽后写当日熔断标记，当天不再跑。

对外接口（main.py 用）：
  plan(cfg, root, sent_rows)      -> Plan(day_quota, sent_today, windows, ...)
  can_send(cfg, root, plan, now)  -> (bool, reason)
  sleep_seconds(cfg, plan, now)   -> 距离下一次可发要等多久
  next_gap(cfg, plan, now)        -> 本条发完后该等多久
  mark_block(root, kind, why)     -> 写熔断标记
  blocked_today(root)             -> 读当日熔断
"""

from __future__ import annotations

import json
import math
import random
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

STATE = "scheduler_state.json"
BLOCK = "risk_block.json"


# ------------------------------------------------------------------ 基础

def _hm(s: str) -> dtime:
    h, m = str(s).split(":")
    return dtime(int(h), int(m))


def windows(cfg: dict) -> list[dict]:
    ws = (cfg.get("windows") or [])
    out = []
    for w in ws:
        try:
            out.append({
                "name": w.get("name", "win"),
                "start": _hm(w["start"]),
                "end": _hm(w["end"]),
                "quota": int(w.get("quota", 0)),
            })
        except Exception:
            continue
    return out


def _state_path(root: Path) -> Path:
    return Path(root) / "data" / STATE


def _read_state(root: Path) -> dict:
    p = _state_path(root)
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_state(root: Path, st: dict) -> None:
    p = _state_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")


def first_day(root: Path) -> date:
    """账号在这里第一次跑发送的日期（用来算爬坡第几天）。"""
    st = _read_state(root)
    d = st.get("first_day")
    if not d:
        d = date.today().isoformat()
        st["first_day"] = d
        _write_state(root, st)
    try:
        return date.fromisoformat(d)
    except Exception:
        return date.today()


# ------------------------------------------------------------------ 配额

def day_quota(cfg: dict, root: Path) -> int:
    lim = cfg.get("limits", {})
    cap_day = int(lim.get("max_per_day", 30))
    ramp = lim.get("daily_ramp") or []
    if not ramp:
        return cap_day
    idx = (date.today() - first_day(root)).days
    idx = max(0, min(idx, len(ramp) - 1))
    return min(cap_day, int(ramp[idx]))


def _win_key(w: dict) -> str:
    return w["name"]


def sent_in_window(rows: list[dict], day: str, w: dict) -> int:
    """统计某天某窗口内已成功发出的条数（按 sent.jsonl 的 time 字段）。"""
    n = 0
    for r in rows:
        if not r.get("ok"):
            continue
        ts = str(r.get("time", ""))
        if not ts.startswith(day):
            continue
        try:
            t = datetime.fromisoformat(ts).time()
        except Exception:
            continue
        if w["start"] <= t <= w["end"]:
            n += 1
    return n


class Plan:
    def __init__(self, cfg, root, rows):
        self.cfg = cfg
        self.root = Path(root)
        self.rows = rows
        self.today = date.today().isoformat()
        self.day_quota = day_quota(cfg, self.root)
        self.sent_today = sum(1 for r in rows
                              if r.get("ok") and str(r.get("time", "")).startswith(self.today))
        lim = cfg.get("limits", {})
        floor_ratio = float(lim.get("gap_floor_ratio", 0.8))
        all_wins = windows(cfg)
        total_q = sum(w["quota"] for w in all_wins) or 1
        # 当日目标（含爬坡）小于窗口配额总和时，按比例缩每个窗口，
        # 让少量条数也分散在上午/下午，而不是全塞进第一个窗口。
        scale = min(1.0, self.day_quota / float(total_q))
        self.wins = []
        for w in all_wins:
            eff_q = max(1, int(round(w["quota"] * scale)))
            done = sent_in_window(rows, self.today, w)
            dur = (datetime.combine(date.today(), w["end"]) -
                   datetime.combine(date.today(), w["start"])).total_seconds()
            base = dur / max(1, w["quota"])
            self.wins.append({**w, "quota": eff_q, "done": done,
                              "left": max(0, eff_q - done),
                              "min_gap": max(60.0, base * floor_ratio)})
        self.day_left = max(0, self.day_quota - self.sent_today)

    def describe(self) -> str:
        parts = [f"{w['name']} {w['start']:%H:%M}-{w['end']:%H:%M} "
                 f"{w['done']}/{w['quota']}" for w in self.wins]
        return (f"今日 {self.sent_today}/{self.day_quota}（剩 {self.day_left}）  "
                + " | ".join(parts))


def plan(cfg: dict, root: Path, rows: list[dict]) -> Plan:
    return Plan(cfg, root, rows)


# ------------------------------------------------------------------ 熔断

def _block_path(root: Path) -> Path:
    return Path(root) / "data" / BLOCK


def mark_block(root: Path, kind: str, why: str) -> None:
    p = _block_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({
        "time": datetime.now().isoformat(timespec="seconds"),
        "date": date.today().isoformat(),
        "kind": kind,
        "why": str(why)[:500],
    }, ensure_ascii=False, indent=2), encoding="utf-8")


def blocked_today(root: Path) -> dict | None:
    p = _block_path(root)
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None
    if d.get("date") != date.today().isoformat():
        return None          # 昨天的熔断不算今天
    return d


def clear_block(root: Path) -> None:
    try:
        _block_path(root).unlink()
    except Exception:
        pass


# ------------------------------------------------------------------ 时点判断

def current_window(pl: Plan, now: datetime | None = None):
    now = now or datetime.now()
    t = now.time()
    for w in pl.wins:
        if w["start"] <= t <= w["end"]:
            return w
    return None


def next_window(pl: Plan, now: datetime | None = None):
    """返回 (窗口, 开始时间)。今天没有剩余窗口则返回 (None, 明天第一个窗口开始)。"""
    now = now or datetime.now()
    t = now.time()
    for w in pl.wins:
        if w["start"] > t:
            return w, datetime.combine(now.date(), w["start"])
    if pl.wins:
        w = pl.wins[0]
        return w, datetime.combine(now.date() + timedelta(days=1), w["start"])
    return None, None


def can_send(pl: Plan, root: Path, now: datetime | None = None) -> tuple[bool, str]:
    if blocked_today(root):
        b = blocked_today(root) or {}
        return False, f"今日已熔断（{b.get('kind')}：{str(b.get('why'))[:60]}）"
    if pl.day_left <= 0:
        return False, f"今日额度已用完（{pl.sent_today}/{pl.day_quota}）"
    w = current_window(pl, now)
    if not w:
        return False, "当前不在活跃时段"
    if w["left"] <= 0:
        return False, f"{w['name']} 窗口配额已用完（{w['done']}/{w['quota']}）"
    # 中途启动时不能为了追配额把密度拉到不自然：剩余时间不足一整个最密间隔就收工
    end_dt = datetime.combine((now or datetime.now()).date(), w["end"])
    remain = (end_dt - (now or datetime.now())).total_seconds()
    if remain <= w["min_gap"]:
        return False, f"{w['name']} 窗口剩余时间不足（{max(0, int(remain / 60))} 分钟），本窗口收工"
    return True, ""


def sleep_seconds(pl: Plan, now: datetime | None = None) -> float:
    """当前不能发时，要睡多久才进下一个可用窗口。"""
    now = now or datetime.now()
    w = current_window(pl, now)
    if w and w["left"] > 0 and pl.day_left > 0:
        # 还在窗口里，但要留够一个「最密间隔」的余量，否则本条发一半就跨窗了
        end_dt = datetime.combine(now.date(), w["end"])
        remain = (end_dt - now).total_seconds()
        if remain > w["min_gap"]:
            return 0.0
    nw, start = next_window(pl, now)
    if not start:
        return 0.0
    delta = (start - now).total_seconds()
    return max(0.0, delta)


# ------------------------------------------------------------------ 间隔

def next_gap(pl: Plan, now: datetime | None = None) -> float:
    """窗口内「理想均速 ± 对数正态抖动」。

    理想均速 = 窗口剩余时间 / 剩余配额。落后就加快、超前就拉长，
    这样既能在窗口内跑满配额，间隔分布又不是均匀的。
    """
    now = now or datetime.now()
    lim = pl.cfg.get("limits", {})
    lo = float(lim.get("delay_min_sec", 90))
    hi = float(lim.get("delay_max_sec", 720))

    w = current_window(pl, now)
    if not w:
        return lo

    end_dt = datetime.combine(now.date(), w["end"])
    remain = max(1.0, (end_dt - now).total_seconds())
    # 日额度可能小于窗口配额（新号爬坡第一天），按更小的那个算均速，
    # 否则前面铺得太慢、后面被窗口切断，跑不满当日额度。
    feasible = int(remain // max(1.0, w["min_gap"]))
    left = max(1, min(w["left"], pl.day_left, max(1, feasible)))
    ideal = remain / left

    sigma = float(lim.get("gap_sigma", 0.55))
    g = random.lognormvariate(math.log(max(ideal * 0.88, 30.0)), sigma)

    # 夹在 [下限, min(上限, 理想*2.2)]，保证窗口内能追回来
    # 下限跟着窗口均速走：最密不超过「均速×0.7」，避免中途启动时把节奏压成 1.5 分钟一条
    lower = max(lo, w["min_gap"] * 0.7)
    cap = min(hi, ideal * 2.2)
    return float(min(max(g, lower), max(cap, lower)))


def log_progress(pl: Plan, msg: str) -> None:
    print(f"[调度] {pl.describe()}  {msg}")
