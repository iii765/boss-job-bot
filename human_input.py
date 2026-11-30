"""
human_input.py —— 人类化输入模块（可直接被 boss_bot.py / chat_direct_send.py import）

背景：原实现用
    inp.fill(message)              # 一次赋值，零按键事件
    keyboard.insert_text(message)  # CDP Input.insertText，零 keydown/keyup
    loc.click()                    # 单点瞬移，无轨迹
    loc.set_input_files(path)      # 无 click、无文件选择器事件
这四样在风控埋点里都是"一眼假"。本模块给出等价的可信实现。

用法（替换 boss_bot.py:856-866）：
    from human_input import human_click, human_type, human_wait
    human_click(page, inp)          # 先人类点击聚焦
    human_type(page, message)       # 逐字，自动处理中文 IME
    human_click(page, send_btn)     # 或 page.keyboard.press("Enter")

关键事实（别踩）：
  * Playwright 的 keyboard.type() 对 ASCII 会真的发 keydown/keypress/input/keyup；
    对中文等非 ASCII 字符会 fallback 到 insertText，**依然没有 keydown**。
  * 真人输入中文必然产生 compositionstart/compositionupdate/compositionend。
    要复现这个，只能用 CDP 的 Input.imeSetComposition，见 ImeTyper。
"""

from __future__ import annotations

import math
import random
import time

from playwright.sync_api import Locator, Page

# ------------------------------------------------------------------ 节奏参数

CHAR_DELAY = (0.06, 0.20)      # 字符间隔（秒），真人在 70~260ms
WORD_PAUSE = (0.15, 0.45)      # 词组/标点后停顿
ACTION_HOVER = (0.22, 0.55)    # 点击前悬停
CLICK_HOLD = (0.05, 0.13)      # 按下到抬起
TYPO_RATE = 0.04               # 打错再改的概率
IME_CHUNK = (2, 4)             # 每次中文上屏的字数


def human_wait(median_s: float = 2.0, sigma: float = 0.6, cap_x: float = 8.0) -> float:
    """对数正态等待：拟合真人操作间隔的长尾，而不是均匀分布。"""
    ms = random.lognormvariate(math.log(median_s * 1000), sigma)
    ms = min(ms, median_s * 1000 * cap_x)
    time.sleep(ms / 1000.0)
    return ms / 1000.0


def send_gap(median_s: float = 300.0, sigma: float = 0.85) -> float:
    """两条消息之间的间隔。中位数默认 5 分钟，长尾到 40 分钟量级。"""
    s = random.lognormvariate(math.log(median_s), sigma)
    return max(60.0, min(s, 3600.0))


# ------------------------------------------------------------------ 鼠标

def _bezier(p0, p1, p2, p3, t: float):
    mt = 1 - t
    return (
        mt**3 * p0[0] + 3 * mt**2 * t * p1[0] + 3 * mt * t**2 * p2[0] + t**3 * p3[0],
        mt**3 * p0[1] + 3 * mt**2 * t * p1[1] + 3 * mt * t**2 * p2[1] + t**3 * p3[1],
    )


def _cursor(page: Page) -> tuple[float, float]:
    """记住上一次鼠标位置（真实浏览器里鼠标不会凭空跳到新位置）。"""
    try:
        p = page.evaluate("() => ({x: window.__hi_x ?? null, y: window.__hi_y ?? null})")
        if p and p.get("x") is not None:
            return float(p["x"]), float(p["y"])
    except Exception:
        pass
    return float(random.randint(80, 600)), float(random.randint(80, 400))


def _store(page: Page, x: float, y: float) -> None:
    try:
        page.evaluate("([x,y]) => { window.__hi_x = x; window.__hi_y = y; }", [x, y])
    except Exception:
        pass


def human_move(page: Page, x: float, y: float) -> None:
    x0, y0 = _cursor(page)
    dist = math.hypot(x - x0, y - y0)
    steps = max(10, min(90, int(dist / 8)))

    ang = math.atan2(y - y0, x - x0)
    bend = random.uniform(-0.5, 0.5) * max(dist, 40)
    nx, ny = -math.sin(ang), math.cos(ang)
    c1 = (x0 + dist * 0.3 * math.cos(ang) + nx * bend, y0 + dist * 0.3 * math.sin(ang) + ny * bend)
    c2 = (x0 + dist * 0.7 * math.cos(ang) + nx * bend, y0 + dist * 0.7 * math.sin(ang) + ny * bend)

    for i in range(1, steps + 1):
        t = i / steps
        te = t * t * (3 - 2 * t)                       # ease-in-out
        px, py = _bezier((x0, y0), c1, c2, (x, y), te)
        page.mouse.move(px + random.gauss(0, 0.7), py + random.gauss(0, 0.7))
        time.sleep(random.uniform(0.004, 0.016))

    # 落点微调：真人最后会小幅修正几次
    for _ in range(random.randint(1, 3)):
        page.mouse.move(x + random.gauss(0, 1.2), y + random.gauss(0, 1.2))
        time.sleep(random.uniform(0.02, 0.06))
    page.mouse.move(x, y)
    _store(page, x, y)


def human_click(page: Page, target: "Locator | str | tuple", double: bool = False) -> None:
    """贝塞尔轨迹移动 + 偏移元素中心 + 悬停停顿 + 真实按下时长。"""
    if isinstance(target, (tuple, list)):
        x, y = float(target[0]), float(target[1])
    else:
        loc = page.locator(target).first if isinstance(target, str) else target
        try:
            loc.scroll_into_view_if_needed(timeout=4000)
        except Exception:
            pass
        box = loc.bounding_box()
        if not box:
            raise RuntimeError(f"元素不可见，无法人类化点击: {target}")
        # 不点几何中心：高斯采样在中心附近，真人落点是分散的
        cx = box["x"] + box["width"] * random.uniform(0.34, 0.66)
        cy = box["y"] + box["height"] * random.uniform(0.34, 0.66)
        x = cx + random.gauss(0, max(box["width"] * 0.07, 1.2))
        y = cy + random.gauss(0, max(box["height"] * 0.07, 1.2))
        x = min(max(x, box["x"] + 2), box["x"] + box["width"] - 2)
        y = min(max(y, box["y"] + 2), box["y"] + box["height"] - 2)

    human_move(page, x, y)
    time.sleep(random.uniform(*ACTION_HOVER))
    page.mouse.down()
    time.sleep(random.uniform(*CLICK_HOLD))
    page.mouse.up()
    if double:
        time.sleep(random.uniform(0.04, 0.09))
        page.mouse.down()
        page.mouse.up()
    time.sleep(random.uniform(0.15, 0.5))


# ------------------------------------------------------------------ 键盘 / IME

_NEIGHBORS = {
    "q": "wa", "w": "qes", "e": "wrd", "r": "etf", "t": "ryg", "y": "tuh",
    "u": "yij", "i": "uok", "o": "ipl", "p": "ol", "a": "qsz", "s": "awdx",
    "d": "sefc", "f": "drgv", "g": "fthb", "h": "gyjn", "j": "hukm",
    "k": "jil", "l": "kop", "z": "asx", "x": "zsdc", "c": "xdfv",
    "v": "cfgb", "b": "vghn", "n": "bhjm", "m": "njk",
}


class ImeTyper:
    """用 CDP 的 imeSetComposition 复现中文输入法上屏：

        keydown(229) → compositionstart → compositionupdate → input → compositionend

    这是真人打中文的必经事件序列。只用 insert_text 时一个 composition 都没有，
    是比"打字太快"更硬的破绽。
    """

    def __init__(self, page: Page):
        self.page = page
        self.cdp = None
        try:
            self.cdp = page.context.new_cdp_session(page)
        except Exception:
            self.cdp = None

    def type_chunk(self, chunk: str) -> bool:
        if not self.cdp:
            return False
        try:
            n = len(chunk)
            # 真实中文输入法：敲拼音的每个键都是 keydown(keyCode=229, unmapped)，
            # 全部敲完后候选上屏。imeSetComposition 本身不发键盘事件，这里补上。
            # 按「每个字 2~4 次拼音按键」估算。
            presses = n * random.randint(2, 4)
            for _ in range(presses):
                self.cdp.send("Input.dispatchKeyEvent", {
                    "type": "rawKeyDown",
                    "windowsVirtualKeyCode": 229,
                    "nativeVirtualKeyCode": 229,
                    "key": "Process",
                    "code": "",
                    "text": "",
                    "unmodifiedText": "",
                })
                time.sleep(random.uniform(0.03, 0.10))
                self.cdp.send("Input.dispatchKeyEvent", {
                    "type": "keyUp",
                    "windowsVirtualKeyCode": 229,
                    "nativeVirtualKeyCode": 229,
                    "key": "Process",
                    "code": "",
                })
                time.sleep(random.uniform(0.02, 0.06))

            # 候选态 → 上屏
            self.cdp.send("Input.imeSetComposition", {
                "text": chunk, "selectionStart": n, "selectionEnd": n,
            })
            time.sleep(random.uniform(0.08, 0.22))
            self.cdp.send("Input.insertText", {"text": chunk})
            return True
        except Exception:
            return False


_IME_CACHE: dict = {}


def _ime_for(page: Page) -> ImeTyper:
    """复用 CDP session，避免每输入一条消息就新建一个（会累积会话）。"""
    key = id(page)
    it = _IME_CACHE.get(key)
    if it is None or it.page is not page:
        it = ImeTyper(page)
        _IME_CACHE[key] = it
    return it


def human_type(page: Page, text: str, clear_first: bool = False, typo_rate: float = TYPO_RATE) -> None:
    """逐字输入。ASCII 走真实按键，中文走 IME 上屏，都带人类节奏。"""
    if clear_first:
        page.keyboard.press("Control+A")
        time.sleep(random.uniform(0.1, 0.25))
        page.keyboard.press("Backspace")
        time.sleep(random.uniform(0.15, 0.3))

    ime = _ime_for(page) if any(ord(c) > 127 for c in text) else None
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]

        # 偶发打错再退格（只对 ASCII，中文打错不符合拼音上屏特征）
        if ord(ch) < 128 and random.random() < typo_rate and ch.lower() in _NEIGHBORS:
            wrong = random.choice(_NEIGHBORS[ch.lower()])
            page.keyboard.type(wrong, delay=random.randint(40, 130))
            time.sleep(random.uniform(0.15, 0.45))
            page.keyboard.press("Backspace")
            time.sleep(random.uniform(0.1, 0.3))

        if ord(ch) < 128:
            page.keyboard.type(ch, delay=0)
            i += 1
        else:
            # 攒一小段中文一起上屏（真人按词输入，不是一字一 commit）
            k = random.randint(*IME_CHUNK)
            chunk = text[i:i + k]
            if not (ime and ime.type_chunk(chunk)):
                page.keyboard.insert_text(chunk)   # 降级：至少保留真实节奏
            i += k

        d = random.uniform(*CHAR_DELAY)
        if ch in " ,，。.!！?？、；;：:":
            d += random.uniform(*WORD_PAUSE)
        time.sleep(d)


# ------------------------------------------------------------------ 浏览行为

def human_scroll(page: Page, screens: float = 2.0) -> None:
    """分段滚动 + 停顿 + 偶发回滚（真人会来回看）。"""
    for _ in range(int(screens * 8)):
        page.mouse.wheel(0, random.randint(150, 450))
        time.sleep(random.uniform(0.12, 0.45))
        if random.random() < 0.12:
            page.mouse.wheel(0, -random.randint(60, 200))
            time.sleep(random.uniform(0.2, 0.6))
        if random.random() < 0.08:
            human_wait(1.5, 0.5)


def human_read(page: Page, seconds: float = 6.0) -> None:
    """模拟阅读 JD：小幅移动 + 滚动 + 停留，不发任何请求。"""
    end = time.time() + seconds
    while time.time() < end:
        r = random.random()
        if r < 0.5:
            x, y = _cursor(page)
            human_move(page, x + random.randint(-160, 160), y + random.randint(-120, 120))
        elif r < 0.75:
            page.mouse.wheel(0, random.randint(80, 240))
        human_wait(1.2, 0.7)


def human_upload(page: Page, button: "Locator | str | None", file_input: "Locator | str", path: str) -> None:
    """图片上传：先人类点击"图片"按钮（真实 click 事件），再塞文件。

    直接 set_input_files 而没有任何 click，埋点里就是"文件凭空出现"。
    """
    if button is not None:
        try:
            human_click(page, button)
        except Exception:
            pass
        time.sleep(random.uniform(0.5, 1.1))
    loc = page.locator(file_input).first if isinstance(file_input, str) else file_input
    loc.set_input_files(path)
    time.sleep(random.uniform(0.8, 1.8))
