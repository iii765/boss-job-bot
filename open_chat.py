# -*- coding: utf-8 -*-
"""open_chat.py —— 把脚本用的 Chrome 导航到 BOSS 消息页，方便直接看回复。

避免"人用自己浏览器登 BOSS → 把脚本 session 挤掉"的问题：
统一用这个窗口看消息，全账号只有一个 session。
"""
import sys
import time

from cdp_client import CDP

URL = "https://www.zhipin.com/web/geek/chat"


def main() -> int:
    try:
        with CDP(connect_timeout=8) as c:
            c.navigate(URL, timeout=25)
            time.sleep(2)
            print(f"已打开消息页：{c.page_url()[:80]}")
            n = c.count("[class*='chat-item'], .chat-record, li[role='listitem']")
            print(f"会话元素约 {n} 个")
            print("\n现在去那个 Chrome 窗口看回复即可（窗口别最小化）。")
            print("看完直接关掉这个标签页都行，不影响采集/发送。")
    except Exception as e:
        print(f"失败：{str(e)[:100]}")
        print("先运行 python main.py browser 启动 Chrome")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
