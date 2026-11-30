# BOSS 直聘批量投递自动化 · 嵌入式软件方向

> **本项目专为「嵌入式软件 / 单片机 / MCU / 固件」方向设计**，筛选规则、技能词典、话术模板都是按这个方向的招聘特点打磨的。
> 换其他方向（Java 后端、前端、产品等）需要改 `matcher.py` 的方向词表，详见文末「适配其他方向」。

一个基于 **裸 CDP**（Chrome DevTools Protocol）的求职自动化工具，2026 年 11 月实测跑通。
四天投递 70 家公司，零风控触发。

> 第一次用请看 **[使用教程](TUTORIAL.md)**｜市场数据见 **[就业市场分析](就业市场分析_v2.md)**

> 项目起点很朴素：手动在 BOSS 上翻岗位、读 JD、写招呼语，一天只能投 5-10 家，还经常读到薪资虚标的岗位浪费额度。
> 于是把「采集 → 筛选 → 定制招呼 → 投递」整条链路自动化。

---

## 实测数据

| 指标 | 数值 |
|---|---|
| 采集岗位 | 2,661 条（26 个城市 × 12 个关键词） |
| 通过筛选 | 284 条 |
| 实际投递 | 70 家 / 70 条消息 |
| 风控触发 | 0 次 |
| 单人日峰值 | 30 家（人工盯盘）/ 11 家（自动） |

完整市场分析见 [`就业市场分析_2026-11-30.md`](就业市场分析_2026-11-30.md)。

---

## 这个项目踩过的四个坑

这是最有价值的部分——**网上大多数 BOSS 自动化教程都死在第一个坑上**。

### 坑 1：Playwright 会被浏览器指纹检测直接踢回首页

用 `playwright.chromium.connect_over_cdp()` 连上去之后，导航到 `/web/geek/jobs`，大约 2 秒后页面自动跳回首页。

原因：BOSS 的 `browser-check` 脚本检测到 `Runtime.enable`、初始化脚本注入、console 钩子等 Playwright 特征。

**解法**：放弃 Playwright，自己写一个最小 CDP 客户端（`cdp_client.py`，约 300 行），只用四个 domain：

```python
Page.navigate      # 导航
Runtime.evaluate   # 读 DOM / 取坐标
Input.dispatchMouseEvent  # 真实鼠标事件
Input.dispatchKeyEvent    # 真实键盘事件
```

实测同一套动作，裸 CDP 能正常停留在列表页，15 张卡片完整加载。

### 坑 2：列表页薪资是字体加密的

列表页的 `15-25K` 实际渲染成私有区码点（U+E031–U+E039），字体是 `kanzhun-mix`。

尝试过 canvas glyph matching 做 OCR 还原，但 `kanzhun-mix` 里根本没有真实数字字形（fallback 到系统字体，宽度不一致），匹配率极低。

**解法**：不破解字体，改为**进详情页读明文薪资**。代价是每条候选多一次导航，但换来 100% 准确率。

### 坑 3：Chrome 窗口不可见时，点击会「成功但无效」

这是最坑的一个。代码完全正确，昨天跑得好好的，今天全部失败：

```javascript
document.visibilityState === "hidden"   // 窗口被最小化
window.outerWidth === 0
```

Chrome 会**暂停不可见页面的渲染**，Vue 的 UI 更新不执行——点击「立即沟通」后，弹窗在 DOM 层面**根本没有被创建**，`querySelectorAll` 自然什么都找不到。

更迷惑的是：截图（`Page.captureScreenshot`）会强制渲染一帧，所以「点一下 → 截图 → 看起来成功了」，但真实流程跑起来就是不行。

**解法**：

```python
Page.setWebLifecycleState({"state": "active"})
Emulation.setFocusEmulationEnabled({"enabled": True})
```

在 `connect()` 和每次 `navigate()` 后执行。加上之后成功率从 0% 回到 100%。

### 坑 4：「继续沟通」按钮点不动

已建立沟通的岗位，按钮是 `<a href="javascript:;">`，点击走 JS 跳转，CDP 合成点击经常不生效。

**解法**：读按钮上的 `redirect-url` 属性（里面有完整的聊天页 URL 和 securityId），直接 `Page.navigate` 过去：

```javascript
document.querySelector('.btn-startchat').getAttribute('redirect-url')
// → /web/geek/chat?id=xxx&jobId=yyy&securityId=zzz...
```

注意：只有「继续沟通」能这么干。「立即沟通」跳过去聊天页是空的（没有选中会话），必须点按钮走弹窗。

---

## 人类化输入

为了不触发行为检测，所有输入都模拟真人：

```
每字符延迟   60~200ms 随机
中文输入法   compositionstart / compositionupdate / compositionend
按键事件     keydown + keyCode 229（IME 真实按键的 keyCode）
点击前       随机停留 0.6~1.0 秒（等 Vue 事件绑定完成）
操作间隔     60~170 秒随机（单条投递）
```

实测一条 115 字的招呼语，输入耗时 8-9 秒，与真人打字速度接近。

---

## 架构

```
collect_cdp.py    搜索页翻页 → 提取卡片 → data/jobs_cdp.json
      ↓
rank_cdp.py       打分筛选（方向/经验/级别/学历/公司规模） → data/jobs.json
      ↓
send_cdp.py       逐条：进详情 → 读 JD+薪资 → 薪资校验 → 生成招呼语
                  → 点击沟通 → 等输入框 → 人类化输入 → 发送 → 校验送达
      ↓
data/sent.jsonl   投递记录
```

关键模块：

| 文件 | 职责 |
|---|---|
| `cdp_client.py` | 裸 CDP 客户端（连接/导航/JS/点击/输入/上传） |
| `collect_cdp.py` | 采集器，支持排序轮换、断点续采 |
| `matcher.py` | 岗位打分与硬过滤（五道闸门） |
| `send_cdp.py` | 投递器，含两条路径（弹窗 / 聊天页） |
| `human_input.py` | 人类化输入法（IME + 按键） |
| `check_visible.py` | 启动自检（窗口可见性 + 登录态） |

---

## 筛选逻辑（五道闸门）

```
① 方向    标题必须含 嵌入式/单片机/MCU/固件开发 等；不含直接拒
② 学历    标题含 985/211/双一流/硕士 → 拒
③ 级别    标题含 高级/资深/架构师/主管/经理 → 拒
④ 经验    标签含 1-3年/2年以上/3-5年 → 拒
⑤ 薪资    详情页明文薪资必须整体落在 [下限, 上限] 区间
```

外加公司名黑名单（可配置），用于排除大厂和中介/培训/咨询类公司。

---

## 适用方向

**开箱即用**：嵌入式软件、单片机开发、MCU、固件、驱动/BSP。

**切换其他方向**：在 `config.json` 的 `direction` 节填入目标方向的词表即可，
**不需要改代码**（2026-11-30 已完成词表外置）。详见文末「适配其他方向」。

配置项一览：

| 项 | 位置 | 是否可配 |
|---|---|---|
| 搜索关键词 | `config.json` → `search.keywords` | ✅ |
| 目标城市 | `config.json` → `search.cities` | ✅ |
| 薪资区间 | `config.json` → `search.salary_*` | ✅ |
| 公司黑名单 | `config.json` → `filters.exclude_company_keywords` | ✅ |
| 标题排除词 | `config.json` → `filters.exclude_title_keywords` | ✅ |
| 招呼语（固定/LLM） | `config.json` → `message` / `llm` | ✅ |
| 简历信息 | `profile.json` | ✅ |
| 方向白名单 | `config.json` → `direction.strong` / `direction.weak` | ✅ |
| 方向排除表 | `direction.exclude` | ✅ |
| 经验/学历/级别过滤 | `direction.exp_reject` / `school_bad` / `senior_bad` | ✅ |
| 技能词典 | `direction.skill_dict` | ✅ |
| 方向背景描述 | `direction.llm_background` | ✅ |

以上全部有嵌入式默认值，留空就用默认。

## 快速开始

> **第一次用建议先看 [使用教程](TUTORIAL.md)** —— 里面写了 `profile.json` 怎么填、
> API Key 怎么配、dry-run 输出怎么看、常见报错怎么排查，以及 26 个城市的 code 对照表。
> 下面是精简版四步。

### 环境

```bash
pip install -r requirements.txt
# websocket-client, requests, python-docx, openpyxl
```

### 启动 Chrome（必须独立实例 + 独立 profile）

```bash
python main.py browser
# 会启动：chrome --remote-debugging-port=9222 --user-data-dir=./data/chrome_profile
```

在打开的窗口里扫码登录 BOSS。

### 自检

```bash
python check_visible.py
```

输出：

```
页面地址 : https://www.zhipin.com/web/geek/jobs?...
窗口宽度 : 1022
可见性   : visible
[OK] 窗口可见
[OK] 登录态 cookie 在（__zp_stoken__/wt2/zp_at）
自检通过，可以开始采集/发送
```

**窗口不可见会直接报错**——这是坑 3 的防线。

### 采集 → 打分 → 投递

```bash
cp config.example.json config.json
cp profile.example.json profile.json     # 填你自己的信息

python collect_cdp.py --pages 12         # 采集（约 6 分钟）
python rank_cdp.py                       # 打分筛选
python send_cdp.py --limit 10 --dry      # 先 dry-run 看会发什么
python send_cdp.py --limit 10            # 真发
```

---

## 配置说明

`config.json` 关键字段：

```jsonc
{
  "search": {
    "keywords": ["嵌入式软件", "单片机", "嵌入式开发"],
    "cities": [{"name": "深圳", "code": "101280600"}],
    "pages_per_keyword": 3,
    "salary_min_k": 7,
    "salary_max_k": 15
  },
  "limits": {
    "max_per_run": 10,
    "delay_min_sec": 90,
    "delay_max_sec": 900
  },
  "llm": {
    "enabled": true,
    "api_key_env": "DEEPSEEK_API_KEY",
    "min_len": 180,
    "max_len": 430
  },
  "message": {
    "fixed_text": ""    // 填了就固定发这条，忽略 LLM
  }
}
```

城市 code 可以直接在 BOSS 搜索 URL 的 `city=` 参数里看到。

---

## 定时任务

`AUTO.bat` 配合 Windows 任务计划：

```bat
AUTO.bat prepare        启动 Chrome + 自检
AUTO.bat collect        采集 + 打分
AUTO.bat send 10        投递 10 条
```

`lock_guard.py` 处理单实例互斥（含残留锁自动清理——任务崩溃时不会把后面几天的运行全部堵死）。

---

## 注意事项

1. **不要同时登录**。脚本用独立 profile，如果你在自己浏览器登录同一个 BOSS 账号，会把脚本的 session 挤掉（BOSS 单点登录）。
2. **窗口别最小化**。见坑 3。
3. **控制频率**。这个项目四天投了 70 家没被风控，但不代表无限制。建议单日 ≤ 20 家，单条间隔 ≥ 60 秒。
4. **数据留痕**。`data/` 目录里有完整的投递记录和采集数据，可以自己做市场分析。

---

## 免责声明

本项目仅供**个人求职效率优化**使用。使用时请遵守目标平台的用户协议，控制请求频率，不要用于骚扰 HR、批量注册、爬取售卖数据等用途。因使用不当导致的账号风险由使用者自行承担。

---

## 适配其他方向

**只改 `config.json`，不用动代码。** 在 `direction` 节填目标方向的词表：

```jsonc
"direction": {
  "strong":  ["java", "spring", "后端开发", "服务端", "微服务"],
  "weak":    ["后端", "api", "分布式"],
  "exclude": ["前端", "算法", "嵌入式", "单片机", "测试", "销售"],
  "skill_dict": ["Java", "Spring Boot", "MySQL", "Redis", "Kafka"],
  "llm_background": "Java 后端方向，熟悉 Spring Boot、MySQL、Redis"
}
```

同时记得改 `search.keywords`（搜索词）和 `search.cities`（城市）。

**验证**：先跑 dry-run 看判定结果对不对

```bash
python collect_cdp.py --pages 4
python rank_cdp.py            # 看筛选出来的岗位是否符合预期
python send_cdp.py --limit 1 --dry
```

以下字段没配就走嵌入式默认值，不会报错：

| 字段 | 默认值 |
|---|---|
| `strong` | 嵌入式软件/嵌入式开发/单片机/mcu/固件开发/rtos… |
| `weak` | 嵌入式/电子工程师/驱动开发/c语言开发/物联网/iot |
| `exclude` | 48 项，含算法/前端/后端/测试/销售等 |
| `exp_reject` | 1-3年/3-5年/5年以上… |
| `school_bad` | 985/211/双一流/统招一本/重点本科/硕士 |
| `senior_bad` | 高级/资深/专家/主管/经理/架构师… |
| `linux_guard` | mcu/单片机/stm32/rtos/freertos |
| `skill_dict` | STM32/GD32/MCU/Cortex-M/FreeRTOS/UART/SPI/I2C… |

## 已知限制

- **只适配 BOSS 直聘网页端**版式。平台改版后 DOM 选择器可能要跟着调。
- **不做简历投递**，只发文字招呼语（图片简历功能默认关闭）。
- **不处理验证码**，遇到安全验证会直接失败退出。
- 单账号单实例，不支持并发多账号。

## License

MIT
