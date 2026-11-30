# -*- coding: utf-8 -*-
"""lock_guard.py —— 计划任务用的互斥锁守卫

背景（2026-11-29 事故）：
  09:20 的 BOSS_Collect 以 0xC0000142（STATUS_DLL_INIT_FAILED，很可能是锁屏导致
  交互式会话的 GUI 子系统初始化失败）崩溃，AUTO.bat 里的 rmdir 没执行到，
  锁目录残留。之后 09:45 / 13:45 两次任务都判定"another instance is running"
  直接跳过 —— 一天的计划任务全部空转。

用法（AUTO.bat 开头调用）：
    python lock_guard.py acquire     # 拿锁，拿不到返回 1
    python lock_guard.py release     # 放锁
返回码：0 拿到/释放成功，1 有实例在跑，2 异常
"""

from __future__ import annotations

import json
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LOCK = ROOT / "data" / "auto_log" / "lock"
META = LOCK / "owner.json"
STALE_MINUTES = 90          # 超过 90 分钟视为残留锁（单次任务最长 2 小时，留余量）


def _write_meta() -> None:
    try:
        LOCK.mkdir(parents=True, exist_ok=True)
        META.write_text(json.dumps({
            "pid": __import__("os").getpid(),
            "time": datetime.now().isoformat(timespec="seconds"),
        }, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _age_minutes() -> float | None:
    try:
        t = json.loads(META.read_text(encoding="utf-8")).get("time", "")
        dt = datetime.fromisoformat(t)
        return (datetime.now() - dt).total_seconds() / 60.0
    except Exception:
        # 没有元数据就按目录 mtime 算
        try:
            return (time.time() - LOCK.stat().st_mtime) / 60.0
        except Exception:
            return None


def acquire() -> int:
    LOG = ROOT / "data" / "auto_log" / "auto.log"
    LOG.parent.mkdir(parents=True, exist_ok=True)

    def log(msg: str) -> None:
        try:
            with LOG.open("a", encoding="utf-8") as f:
                f.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}\n")
        except Exception:
            pass

    try:
        LOCK.mkdir(parents=True, exist_ok=False)     # 原子：已存在会抛异常
        _write_meta()
        return 0
    except FileExistsError:
        pass
    except Exception as e:
        log(f"lock error: {e}")
        return 2

    age = _age_minutes()
    if age is not None and age > STALE_MINUTES:
        log(f"stale lock ({age:.0f} min), removing")
        try:
            shutil.rmtree(LOCK, ignore_errors=True)
            LOCK.mkdir(parents=True, exist_ok=False)
            _write_meta()
            return 0
        except Exception as e:
            log(f"stale lock remove failed: {e}")
            return 1

    log(f"another instance running (lock age {age:.0f} min), skip")
    return 1


def release() -> int:
    try:
        shutil.rmtree(LOCK, ignore_errors=True)
        return 0
    except Exception:
        return 2


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "acquire"
    sys.exit(acquire() if cmd == "acquire" else release())
