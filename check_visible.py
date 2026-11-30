# -*- coding: utf-8 -*-
"""check_visible.py —— 启动前自检：Chrome 窗口是否可见、登录态是否还在。

2026-11-28 的教训：Chrome 被最小化时 document.visibilityState = "hidden"，
Chrome 暂停渲染，Vue 的 UI 更新不执行 —— 点击「立即沟通」后弹窗根本不会出现，
表现为"所有发送都失败"，但代码完全正常。

用法：
    python check_visible.py
退出码：0 正常 / 1 需要处理
"""

from __future__ import annotations

import sys

from cdp_client import CDP


def main() -> int:
    try:
        c = CDP(connect_timeout=8)
    except Exception as e:
        print(f"  [X] 连不上 Chrome（127.0.0.1:9222）：{str(e)[:80]}")
        print("      先运行 python main.py browser 启动 Chrome")
        return 1

    ok = True
    try:
        vis = c.ev("document.visibilityState")
        outer_w = c.ev("window.outerWidth")
        url = c.ev("location.href")
        # zp_at / wt2 是 HttpOnly，JS 的 document.cookie 读不到，必须走 CDP 的 cookie 接口
        try:
            cks = c.call("Network.getCookies", {"urls": ["https://www.zhipin.com"]}).get("cookies", [])
            names = {ck.get("name") for ck in cks}
        except Exception:
            names = set()
        cdp_state = bool(names & {"zp_at", "wt2", "__zp_stoken__"})

        print(f"  页面地址 : {str(url)[:72]}")
        print(f"  窗口宽度 : {outer_w}")
        print(f"  可见性   : {vis}")

        if vis != "visible":
            ok = False
            print("  [X] 窗口不可见！点击不会生效，必须处理：")
            print("      把 Chrome 窗口从任务栏恢复出来，放在前台，不要最小化")
            print("      （现在已自动尝试 setWebLifecycleState(active) 兜底，但仍建议手动恢复）")
        else:
            print("  [OK] 窗口可见")

        if outer_w in (0, None):
            print("  [!] outerWidth = 0，窗口尺寸异常，可能被隐藏")

        if cdp_state:
            print(f"  [OK] 登录态 cookie 在（{'/'.join(sorted(names & {'zp_at','wt2','__zp_stoken__'}))}）")
        else:
            print("  [!] 没检测到登录 cookie —— 页面右上角若显示「登录/注册」请扫码登录")

    finally:
        c.close()

    print()
    if ok:
        print("  自检通过，可以开始采集/发送")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
