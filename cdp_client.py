# -*- coding: utf-8 -*-
"""cdp_client.py —— 裸 CDP 客户端（不依赖 Playwright）

为什么要有这个：Playwright 通过 CDP 附着时会 Runtime.enable、注入初始化脚本、
hook console，BOSS 的 browser-check 抓到这些特征后会把 /web/geek/jobs 的导航
弹回首页（2026-11-27 实测）。

裸 CDP 只发 Page.navigate / Runtime.evaluate / Input.* 这些必需命令，不 enable
额外 domain，同样的导航能正常通过。

能力：
    navigate(url)          导航
    ev(js)                 evaluate，返回 JSON 值
    count(sel)             数元素
    click_at(x, y)         真实鼠标事件（移动 → 按下 → 抬起）
    type_text(text)        逐字输入（keydown/keyup + 文本）
    press(key)             按单个功能键
    upload_file(sel, path) 给 input[type=file] 设文件
    wait_idle(ms)          等页面稳定

用法：
    from cdp_client import CDP
    with CDP() as c:
        c.navigate("https://www.zhipin.com/web/geek/jobs?...")
        print(c.count("li.job-card-box"))
"""

from __future__ import annotations

import json
import time
from typing import Any

import requests
import websocket


class CDPError(RuntimeError):
    pass


class CDP:
    def __init__(self, port: int = 9222, host: str = "127.0.0.1",
                 url_contains: str = "zhipin", connect_timeout: float = 10.0):
        self.port = port
        self.host = host
        self.url_contains = url_contains
        self._id = 0
        self._ws = None
        self.target = None
        self.connect(connect_timeout)

    # ---------------- 连接 ----------------
    def _prepare_page(self) -> None:
        """让页面处于 active 状态。

        Chrome 窗口被最小化/完全遮挡时 document.visibilityState = "hidden"，
        此时点击触发的 Vue UI 更新不会渲染，弹窗/输入框都出不来（2026-11-28 实测：
        同一份代码昨天全成功、今天全失败，唯一差异就是窗口看不见）。
        """
        for cmd, params in (("Page.setWebLifecycleState", {"state": "active"}),
                            ("Emulation.setFocusEmulationEnabled", {"enabled": True})):
            try:
                self.call(cmd, params, timeout=5)
            except Exception:
                pass

    def page_visible(self) -> bool:
        st = self.ev("() => document.visibilityState")
        return st == "visible"

    def _list_targets(self) -> list[dict]:
        r = requests.get(f"http://{self.host}:{self.port}/json", timeout=5)
        return r.json()

    def connect(self, timeout: float = 10.0) -> None:
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            try:
                targets = [t for t in self._list_targets()
                           if t.get("type") == "page" and self.url_contains in (t.get("url") or "")]
                if targets:
                    t = targets[0]
                    self._ws = websocket.create_connection(t["webSocketDebuggerUrl"], timeout=25)
                    self.target = t
                    self._prepare_page()
                    return
            except Exception as e:
                last = e
            time.sleep(0.5)
        raise CDPError(f"连不上 CDP（{self.host}:{self.port}），最后错误：{last}")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        try:
            if self._ws:
                self._ws.close()
        except Exception:
            pass
        self._ws = None

    # ---------------- 基础调用 ----------------
    def call(self, method: str, params: dict | None = None, timeout: float = 25.0) -> dict:
        if self._ws is None:
            raise CDPError("未连接")
        self._id += 1
        mid = self._id
        self._ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                raw = self._ws.recv()
            except websocket.WebSocketTimeoutException:
                continue
            if not raw:
                continue
            msg = json.loads(raw)
            if msg.get("id") == mid:                     # 跳过事件帧
                if "error" in msg:
                    raise CDPError(f"{method}: {msg['error']}")
                return msg.get("result", {})
        raise CDPError(f"{method} 超时")

    def ev(self, expression: str, timeout: float = 25.0) -> Any:
        """执行 JS，returnByValue；异常返回 None 并带 __error。"""
        r = self.call("Runtime.evaluate", {
            "expression": expression,
            "returnByValue": True,
            "awaitPromise": True,
            "userGesture": True,
        }, timeout)
        if "exceptionDetails" in r:
            return {"__error": str(r["exceptionDetails"])[:300]}
        return r.get("result", {}).get("value")

    # ---------------- 导航 ----------------
    def page_url(self) -> str:
        return str(self.ev("location.href") or "")

    def navigate(self, url: str, wait_load: bool = True, timeout: float = 30.0) -> None:
        self.call("Page.navigate", {"url": url}, timeout=timeout)
        if wait_load:
            self.wait_idle(timeout=timeout)
        self._prepare_page()

    def wait_idle(self, timeout: float = 30.0, settle: float = 1.2) -> None:
        """等 document 就绪 + 再静置一会儿（SPA 渲染）。"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            st = self.ev("document.readyState")
            if st == "complete":
                break
            time.sleep(0.3)
        time.sleep(settle)

    def reload(self, **kw) -> None:
        self.call("Page.reload", {"ignoreCache": True})
        self.wait_idle(**kw)

    # ---------------- DOM ----------------
    def count(self, selector: str) -> int:
        """返回匹配数；-1 表示本次探测失败（页面重绘/上下文重建），不是"没有"。"""
        try:
            v = self.ev(f"document.querySelectorAll({json.dumps(selector)}).length")
            return int(v) if isinstance(v, (int, float)) else -1
        except Exception:
            return -1

    def text(self, selector: str) -> str:
        js = ("(() => { const e = document.querySelector(%s); "
              "return e ? (e.innerText || '').trim() : ''; })()" % json.dumps(selector))
        return str(self.ev(js) or "")

    def box(self, selector: str) -> dict | None:
        js = ("(() => { const e = document.querySelector(%s); if (!e) return null; "
              "const r = e.getBoundingClientRect(); "
              "return {x: r.x, y: r.y, w: r.width, h: r.height, "
              "cx: r.x + r.width/2, cy: r.y + r.height/2}; })()" % json.dumps(selector))
        v = self.ev(js)
        return v if isinstance(v, dict) else None

    def wait_for(self, selector: str, timeout: float = 12.0, min_count: int = 1) -> bool:
        deadline = time.time() + timeout
        hits = 0
        while time.time() < deadline:
            n = self.count(selector)
            if n >= min_count:
                hits += 1
                if hits >= 2:          # 连续两次命中才算稳定（避开瞬间的重绘状态）
                    return True
            time.sleep(0.4)
        return False

    # ---------------- 输入 ----------------
    def move(self, x: float, y: float) -> None:
        self.call("Input.dispatchMouseEvent",
                  {"type": "mouseMoved", "x": x, "y": y, "button": "none", "clickCount": 0})

    def bring_front(self) -> None:
        try:
            self.call("Page.bringToFront", {}, timeout=5)
        except Exception:
            pass

    def click_at(self, x: float, y: float, settle: float = 0.4) -> None:
        self.bring_front()
        self.move(x, y)
        time.sleep(0.08)
        self.call("Input.dispatchMouseEvent",
                  {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1})
        time.sleep(0.07)
        self.call("Input.dispatchMouseEvent",
                  {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1})
        if settle:
            time.sleep(settle)

    def click_sel(self, selector: str, settle: float = 0.5) -> bool:
        b = self.box(selector)
        if not b:
            return False
        self.click_at(b["cx"], b["cy"], settle=settle)
        return True

    def scroll(self, dy: int) -> None:
        self.ev(f"window.scrollBy(0, {int(dy)})")

    def type_text(self, text: str, per_char: tuple[float, float] = (0.05, 0.12)) -> None:
        """逐字输入：先 keydown（带 text），触发输入法/输入事件，再 keyup。"""
        import random
        for ch in text:
            params = {
                "type": "keyDown",
                "text": ch,
                "unmodifiedText": ch,
                "key": ch,
                "windowsVirtualKeyCode": ord(ch) if ord(ch) < 0x10000 else 0,
            }
            try:
                self.call("Input.dispatchKeyEvent", params, timeout=8)
            except CDPError:
                # 部分字符（中文）走 insertText
                self.call("Input.insertText", {"text": ch}, timeout=8)
            time.sleep(random.uniform(*per_char))
        # 收尾 keyup
        try:
            self.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Unidentified",
                                                 "windowsVirtualKeyCode": 0}, timeout=8)
        except CDPError:
            pass

    def press(self, key: str = "Enter") -> None:
        vk = {"Enter": 13, "Backspace": 8, "Tab": 9, "Escape": 27}[key]
        self.call("Input.dispatchKeyEvent", {"type": "rawKeyDown", "key": key,
                                             "windowsVirtualKeyCode": vk, "nativeVirtualKeyCode": vk})
        self.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": key,
                                             "windowsVirtualKeyCode": vk, "nativeVirtualKeyCode": vk})

    def upload_file(self, selector: str, path: str) -> bool:
        """给 input[type=file] 设置文件（DOM.setFileInputFiles）。"""
        js = ("(() => { const e = document.querySelector(%s); if (!e) return null; "
              "e.setAttribute('data-zp-up','1'); return true; })()" % json.dumps(selector))
        if not self.ev(js):
            return False
        doc = self.call("DOM.getDocument", {"depth": 1})
        root = doc.get("root", {}).get("nodeId")
        q = self.call("DOM.querySelector", {"nodeId": root, "selector": "[data-zp-up='1']"})
        node = q.get("nodeId")
        if not node:
            return False
        self.call("DOM.setFileInputFiles", {"nodeId": node, "files": [path]})
        self.ev("document.querySelector(\"[data-zp-up='1']\").removeAttribute('data-zp-up')")
        return True


if __name__ == "__main__":
    with CDP() as c:
        print("URL:", c.page_url())
        print("卡片:", c.count("li.job-card-box"))
        print("薪资元素:", c.count(".job-salary"))
