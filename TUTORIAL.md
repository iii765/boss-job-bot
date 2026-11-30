# 使用教程（从零到发出第一条消息）

> 面向第一次使用的人。按顺序做完，大约 20 分钟能跑通。
> 遇到问题先看最后一节「常见问题」。

---

## 目录

1. [准备工作](#一准备工作)
2. [启动 Chrome 并登录](#二启动-chrome-并登录)
3. [填写个人资料](#三填写个人资料)
4. [配置岗位搜索](#四配置岗位搜索)
5. [配置招呼语（可选）](#五配置招呼语可选)
6. [跑通第一次投递](#六跑通第一次投递)
7. [看懂 dry-run 输出](#七看懂-dry-run-输出)
8. [常见问题](#八常见问题)
9. [城市 Code 对照表](#九城市-code-对照表)

---

## 一、准备工作

### 1.1 安装依赖

```bash
pip install -r requirements.txt
```

需要：Python 3.10+、Chrome 浏览器。

### 1.2 复制配置文件

```bash
cp config.example.json config.json
cp profile.example.json profile.json
```

**`config.json` 和 `profile.json` 已经在 `.gitignore` 里**，不会被提交，可以放心填真实信息。

### 1.3（可选）配置 DeepSeek API Key

如果想让 AI 按每个岗位的 JD 生成个性化招呼语：

1. 去 https://platform.deepseek.com 注册，在「API Keys」页面创建 key
2. 设置成环境变量：

**Windows（推荐，永久生效）**
```powershell
[Environment]::SetEnvironmentVariable("DEEPSEEK_API_KEY", "sk-你的key", "User")
```
设置完要**重开终端**才生效。

**临时（只对当前终端有效）**
```powershell
$env:DEEPSEEK_API_KEY = "sk-你的key"
```

3. 验证：

```bash
python llm_message.py --check
```

看到 `可用` 就说明配好了。

**不想用 AI 就跳过这一步**，把 `config.json` 里的 `llm.enabled` 设成 `false`，然后在 `message.fixed_text` 填一句固定招呼语。

---

## 二、启动 Chrome 并登录

### 2.1 启动

```bash
python main.py browser
```

会自动启动一个**独立的 Chrome 实例**：

```
chrome --remote-debugging-port=9222
       --user-data-dir=./data/chrome_profile
```

这个 profile 和你的日常浏览器**完全隔离**，不会影响你平时的书签和登录。

### 2.2 登录

在弹出的窗口里，用 BOSS 直聘 App 扫码登录。

登录成功后，右上角应该显示「消息 / 简历 / 你的名字」。

### 2.3 自检

```bash
python check_visible.py
```

预期输出：

```
页面地址 : https://www.zhipin.com/web/geek/jobs?...
窗口宽度 : 1022
可见性   : visible
[OK] 窗口可见
[OK] 登录态 cookie 在（__zp_stoken__/wt2/zp_at）
自检通过，可以开始采集/发送
```

### ⚠️ 两个必须注意的点

**① Chrome 窗口不能最小化**

窗口最小化时 `document.visibilityState` 变成 `hidden`，Chrome 会**暂停页面渲染**，点击「立即沟通」后弹窗在 DOM 层面根本不会创建——所有投递都会静默失败。

`check_visible.py` 会拦住这种情况，但你自己操作时也要注意。

**② 不要同时在别的浏览器登录同一个 BOSS 账号**

BOSS 是单点登录。你在自己平时用的浏览器登录，会把脚本这边的 session 挤掉，下次运行就提示未登录。

想看消息就运行：

```bash
python open_chat.py
```

它会把脚本用的 Chrome 导航到消息页，全程只有一个 session。

---

## 三、填写个人资料

编辑 `profile.json`：

```jsonc
{
  "name": "你的名字",
  "phone": "your-phone-number",
  "email": "your@email.com",
  "school": "你的大学",
  "major": "电子信息工程",
  "grade": "2027届本科",
  "intent": "嵌入式软件开发工程师",
  "city_preference": ["深圳", "东莞", "宁波"],

  // 技能，按熟练度排序。matcher.py 用它算技能匹配分
  "top_skills": ["STM32", "FreeRTOS", "C 语言", "UART/SPI/I2C 驱动"],
  "core_skills": [ ... ],   // 结构见 profile.example.json

  // 岗位标题里出现这些词会加分
  "title_positive": ["嵌入式", "单片机", "固件", "mcu", "电子工程师", "驱动"],
  "title_strong": ["嵌入式软件", "嵌入式开发", "单片机开发", "嵌入式工程师"],

  // 简历亮点，AI 生成话术时会引用
  "highlights": [
    "用 STM32F103 的 UART + DMA + 空闲中断接收不定长数据，解决过高帧率下的丢包问题",
    "用 SPI Flash 做参数存储，实现了双区备份 + CRC 校验，掉电后配置不丢",
    "在 Cortex-M4 平台移植 FreeRTOS，按 BSP / 中间件 / 应用分三层，任务间用队列和信号量通信"
  ],

  "internships": [ ... ],   // 实习经历
  "projects": [ ... ],      // 项目经历
  "honors": [ ... ]         // 奖项
}
```

完整字段见仓库里的 `profile.example.json`。

**重点**：`highlights` 决定 AI 生成的话术质量。

每条都要包含三样东西：

| 要素 | 例子 |
|---|---|
| 具体名词（型号/框架/工具） | STM32F103、SPI Flash、FreeRTOS |
| 做了什么 | UART + DMA + 空闲中断接收不定长数据 |
| 结果或踩过的坑 | 解决过高帧率下的丢包问题 |

对比一下：

```
❌ 熟悉 STM32、FreeRTOS，有嵌入式开发经验
✅ 在 Cortex-M4 平台移植 FreeRTOS，按 BSP / 中间件 / 应用分三层，任务间用队列通信
```

第二句 AI 能直接引用进招呼语，第一句它只能编。

---

## 四、配置岗位搜索

编辑 `config.json` 的 `search` 节：

```jsonc
"search": {
  // 搜索关键词。建议用泛词，不要用具体芯片型号
  "keywords": ["嵌入式软件", "单片机", "嵌入式开发"],
  //  为什么不用 "STM32"？因为岗位标题里 STM32 只占 0.8%，
  //  技能要求都写在 JD 正文里，用具体型号会漏掉 99% 的岗位。

  // 目标城市（code 见文末对照表）
  "cities": [
    {"name": "深圳", "code": "101280600"},
    {"name": "东莞", "code": "101281600"}
  ],

  "pages_per_keyword": 3,     // 每个关键词翻几页，3 页约 45 条
  "salary_min_k": 7,          // 薪资下限（K）
  "salary_max_k": 15,         // 薪资上限（K）
  "max_navigations_per_run": 12   // 单次运行最多翻几页
}
```

### 薪资口径说明

筛选是**严格区间**：岗位的薪资范围必须**整体落在 [下限, 上限] 内**。

```
7-15K 上限下：
  7-9K     ✅ 通过
  8-12K    ✅ 通过
  6-10K    ❌ 下限 6K 低于 7K
  10-15K   ✅ 通过
  12-18K   ❌ 上限 18K 超过 15K
```

如果想宽松一点，把 `salary_max_k` 调高，但要接受更多「超出你水平」的岗位。

---

## 五、配置招呼语（可选）

### 方案 A：固定招呼语（简单，零成本）

```jsonc
"llm": { "enabled": false },
"message": {
  "fixed_text": "HR您好！我是2027届电子信息工程本科生，有嵌入式软件研发及硬件调试实习经历..."
}
```

所有岗位发同一条。

### 方案 B：AI 按 JD 定制（推荐）

```jsonc
"llm": {
  "enabled": true,
  "model": "deepseek-chat",
  "api_key_env": "DEEPSEEK_API_KEY",
  "min_len": 180,
  "max_len": 430,
  "temperature": 0.85
},
"message": { "fixed_text": "" }   // 留空，走 AI
```

AI 会读 JD，引用岗位里提到的具体技术点，再对应你 `profile.highlights` 里的经历，生成 200-280 字的招呼语。

**注意**：`message.fixed_text` 一旦填了内容，就会**忽略 AI**，直接发固定文案。

---

## 六、跑通第一次投递

### 6.1 采集岗位

```bash
python collect_cdp.py --pages 6
```

预期输出：

```
[CDP] 已连接，当前页 https://www.zhipin.com/web/geek/jobs?...
[采集] 本次 6 页（第 1/72 组起），页间 12~35 秒
[1/6] 深圳 / 「嵌入式软件」第 1 页 ... 15 条，累计 15
     等待 21s
...
[结果] 本次 90 条，新增 78 条，库内共 78 条 -> data/jobs_cdp.json
```

产出的 `data/jobs_cdp.json` 就是原始岗位库。

### 6.2 打分筛选

```bash
python rank_cdp.py
```

预期输出：

```
[rank] 原始 78 条
[rank] 通过筛选 23 条（阈值 57 分）
[rank] 未投递 23 条  ->  data/jobs.json
   72分 | 嵌入式软件工程师（mcu驱动）  | 某某科技  | 薪资待核实（平台字体加密）
   66分 | 单片机开发工程师          | 某某电子  | 薪资待核实（平台字体加密）
```

### 6.3 先 dry-run（强烈建议）

```bash
python send_cdp.py --limit 2 --dry
```

**不会真的发消息**，只走到「生成话术」那一步然后退出。用来检查：

- 薪资校验有没有误判
- 招呼语内容对不对
- 有没有匹配到完全不相关的岗位

### 6.4 真发

```bash
python send_cdp.py --limit 3
```

预期输出：

```
[批量] 目标成功 3 条，候选 23 条（dry=False）；薪资不符的会跳过且不占额度

[1/23] 嵌入式软件工程师 @ 某某科技
    [JD] 605 字  薪资 7-12K·13薪
    [点击] 「立即沟通」 @ (323,223)
    [话术] 245 字：您好，我是张三，XX 大学电子信息工程 2027 届本科...
    [输入] .startchat-dialog textarea @ (558,605)
    [输入] 完成 19s
    [发送] send-message @ (735,656)
    [OK] 已发送
    ... 等下一条 96s
```

**`--limit 3` 指成功发送 3 条**，薪资不符被跳过的岗位不计入。所以候选 23 条可能要跑十几条才凑够 3 次成功。

---

## 七、看懂 dry-run 输出

dry-run 的每一行都有含义：

| 输出 | 含义 | 要不要处理 |
|---|---|---|
| `[跳过] 详情页 15-30K 不在 7-15K` | 薪资超范围，正常过滤 | 不用 |
| `[跳过] 非月薪制：200-300元/天` | 日薪/时薪岗位，不是正式岗 | 不用 |
| `[FAIL] 未找到「立即沟通」按钮` | 岗位已下线 | 不用，会自动加入跳过缓存 |
| `[FAIL] 输入区未出现` | 页面结构变了，或窗口不可见 | **要看**，先跑 `check_visible.py` |
| `[话术] 88 字：...` | 话术太短，回退了规则版 | 检查 `profile.highlights` 是否太单薄 |
| `[LLM] 放弃（过短(196字)）` | AI 生成的长度不达标 | 调低 `llm.min_len` |

---

## 八、常见问题

### Q1：跑起来所有投递都失败，但代码没报错

**99% 是窗口最小化了。**

```bash
python check_visible.py
```

如果显示 `可见性: hidden`，把 Chrome 窗口恢复出来。

### Q2：提示「未登录」或页面跳回首页

两种可能：

1. **你在别的浏览器登录了同一个账号** → BOSS 单点登录把它挤掉了，重新扫码
2. **触发了安全验证** → 在 Chrome 里手动点一下验证

### Q3：导航到职位列表后自动跳回首页

说明被识别成自动化了。检查：

- 是不是用了 Playwright/Selenium？（本项目用裸 CDP，不应该出现）
- 是不是 `data/chrome_profile` 被换过？（deviceId 变了等于新设备）

### Q4：采集到的岗位薪资全是「薪资待核实（平台字体加密）」

**这是正常的。** BOSS 列表页的薪资是字体加密的，读不出真实数字。

真实薪资要进详情页才拿得到，投递流程（`send_cdp.py`）会自动处理，采集阶段读不到不影响。

### Q5：AI 生成的招呼语太短，一直回退到规则版

三个办法：

1. 调低 `llm.min_len`（比如 180 → 160）
2. 在 `profile.highlights` 里多写 2-3 条具体经历
3. 调高 `llm.max_tokens`（确保有足够空间）

### Q6：想清空跳过缓存重新筛一遍

```bash
rm data/skip_jobs.json
```

下次运行会重新访问那些被跳过的岗位（会慢一些）。

### Q7：怎么知道投了哪些公司

```bash
python -c "import json;from pathlib import Path;rows=[json.loads(l) for l in Path('data/sent.jsonl').read_text(encoding='utf-8').splitlines() if l.strip()];ok=[r for r in rows if r.get('ok')];u={};[u.setdefault(r['company'],r) for r in ok];print(f'共 {len(u)} 家');[print(f\"  {r['time'][11:16]} {c} {r['title']}\") for c,r in u.items()]"
```

或者直接看 `data/sent.jsonl`，每行一条 JSON 记录。

---

## 九、城市 Code 对照表

这些是实测可用的 code（直接填进 `config.json` 的 `cities`）：

| 城市 | code | 城市 | code |
|---|---|---|---|
| 深圳 | `101280600` | 上海 | `101020100` |
| 广州 | `101280100` | 东莞 | `101281600` |
| 珠海 | `101280700` | 佛山 | `101280800` |
| 惠州 | `101280300` | 苏州 | `101190400` |
| 杭州 | `101210100` | 南京 | `101190100` |
| 无锡 | `101190200` | 宁波 | `101210400` |
| 厦门 | `101230200` | 福州 | `101230100` |
| 武汉 | `101200100` | 长沙 | `101250100` |
| 成都 | `101270100` | 重庆 | `101040100` |
| 西安 | `101110100` | 郑州 | `101180100` |
| 合肥 | `101220100` | 济南 | `101120100` |
| 青岛 | `101120200` | 天津 | `101030100` |
| 大连 | `101070200` | 南昌 | `101240100` |

**不在表里的城市怎么找 code**：

1. 在 BOSS 网页上手动搜一个岗位
2. 看地址栏的 URL，找 `city=101xxxxxx` 这一段
3. 那串数字就是 code

---

## 附：完整的一次运行流程

```bash
# 1. 启动并登录（只需一次，之后登录态会保存）
python main.py browser

# 2. 自检
python check_visible.py

# 3. 采集
python collect_cdp.py --pages 12

# 4. 筛选
python rank_cdp.py

# 5. 预演
python send_cdp.py --limit 3 --dry

# 6. 正式投递
python send_cdp.py --limit 10

# 7. 看结果
cat data/sent.jsonl
```

日常使用只需要 3-6 步。

---

## 想自动化？

`AUTO.bat` 配合 Windows 任务计划可以每天定时跑：

```bat
AUTO.bat prepare        启动 Chrome + 自检
AUTO.bat collect        采集 + 打分
AUTO.bat send 10        投递 10 条
```

注意事项：

- **电脑要开机且已登录桌面**（交互式任务，锁屏会失败）
- 定时任务崩溃时 `lock_guard.py` 会在 90 分钟后自动清理残留锁
- 日志在 `data/auto_log/auto.log`
