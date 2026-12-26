<p align="center">
  <img src="assets/banner.png" alt="AO Agent · 啊噢 · 比特 BiTe" width="100%">
</p>

<h1 align="center">AO Agent</h1>

<p align="center"><b>啊噢 · 比特 BiTe —— 本地运行的轻量 AI 伙伴：会聊天、有记忆、有性格，模型可切换本地或云端，也能帮你控制设备</b></p>

<p align="center">
  <a href="LICENSE"><img alt="License: Apache-2.0" title="许可证：Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-2E7D32?style=flat-square"></a>
  <a href="../../releases"><img alt="Version 2.7.7" title="最新发行版：v2.7.7" src="https://img.shields.io/badge/version-2.7.7-0A7EA4?style=flat-square"></a>
  <a href="#快速开始"><img alt="Platform: Windows / Linux" title="目标平台：Windows / Linux（Python 3.11+）" src="https://img.shields.io/badge/platform-Windows%20%2F%20Linux-C51A4A?style=flat-square"></a>
  <a href="#android-手机端"><img alt="Android 8+" title="Android 8.0+（arm64-v8a）" src="https://img.shields.io/badge/Android-8%2B-3DDC84?style=flat-square&logo=android&logoColor=white"></a>
  <a href="#android-手机端"><img alt="HarmonyOS compatible" title="支持安装 APK 的 HarmonyOS（如 HarmonyOS 2/3/4）；HarmonyOS NEXT 不适用" src="https://img.shields.io/badge/HarmonyOS-%E5%85%BC%E5%AE%B9-0A59F7?style=flat-square"></a>
  <a href="../../releases/download/mobile-0.2.11/ao-agent-0.2.11.apk"><img alt="Download Android APK" title="直接下载 Android 安装包 v0.2.11" src="https://img.shields.io/badge/Android-%E4%B8%8B%E8%BD%BD%E5%AE%89%E8%A3%85%E5%8C%85-3DDC84?style=flat-square&logo=android&logoColor=white"></a>
  <a href="app/core/harness_edge.py"><img alt="Harness: Ollama / OpenAI-compatible" title="模型：不绑定具体型号，本地 Ollama / 云端 OpenAI 兼容，向上兼容" src="https://img.shields.io/badge/harness-Ollama%20%2B%20OpenAI--compatible-4B67B4?style=flat-square"></a>
  <a href="#设备控制协议mqtt"><img alt="Devices: MQTT · multi-device" title="设备：MQTT 多设备兼容（P4 平板 / 曼波小车 / 平衡小车为日常在用的参考实现）" src="https://img.shields.io/badge/devices-MQTT%20%C2%B7%20multi--device-660066?style=flat-square"></a>
  <a href="requirements.txt"><img alt="Dependencies: 4" title="第三方依赖：4 个（其余为标准库）" src="https://img.shields.io/badge/dependencies-4-lightgrey?style=flat-square"></a>
</p>

🔗 **仓库**：[GitHub](https://github.com/Ly-Systems-Lab/ao-agent) · [Gitee](https://gitee.com/LY115LY/ao-agent)

📱 **手机安装**：只需下载 [`ao-agent-0.2.11.apk`](../../releases/download/mobile-0.2.11/ao-agent-0.2.11.apk)（Android 8+，约 19.3 MB）

> **AO Agent（啊噢）** 是一个轻量、本地运行的**聊天 + 工具调用 Agent 伙伴**（模型可切换本地 Ollama 或云端 OpenAI 兼容接口），内置的 AI 伙伴叫 **比特 BiTe**：
> 它会记住你告诉过它的事，有自己的称呼与说话风格，能通过终端或你常用的聊天平台陪你聊天，
> 也支持通过 MQTT 接入你自己的端侧设备（设备控制默认关闭，按需配置并开启）。
>
> 它是**非工作向**的日常伙伴 —— 写代码、跑工程任务交给 Claude Code 与云端 AI；比特负责陪伴、闲聊与顺手的工具调用。
> 一个核心（`app/core/edge_app.py`），三个入口：**终端 CLI**、**本机 Web 控制台** 与 **聊天平台桥（企业微信 / 飞书 / Slack）**。
>
> **不绑定设备、不绑定模型**：设备控制走通用的 MQTT 信封协议，接受任何按信封应答的可编程设备（参考实现见下文「设备控制协议」章节）；
> 本地模型走 Ollama，云端走 OpenAI 兼容接口（可选）。参考配置 **`qwen3.5:9b-32k`（Q4_K_M 量化）在 RTX 4060 Laptop GPU（8GB 显存）上实测速度与效果稳定**；云端参考配置 **智谱 `glm-4-flash`**（免费 token，支持 function calling，实测稳定）。

---

## 它能做什么

| | |
|---|---|
| 💬 **聊天入口** | `app/cli.py` 轻量终端 REPL / 单次问答；`app/web.py` 本机 Web 控制台（对话 + 历史会话 + 单张图片发送 + Markdown / KaTeX 公式渲染 + 配置向导 + 状态 + 同进程企微 / 飞书桥启停，同一时间托管一个平台，密钥只写不读）；`app/bridge.py` 接入企业微信、飞书、Slack。三者装配**同一套** AO Agent 核心 |
| 🌐 **Web 历史会话** | 会话记录、模型上下文与上传图片保存在运行设备的本机 `data/` 下（`web_sessions.db` / `web_uploads/`）：刷新页面、重启服务、清理后台、保存配置都不丢；保留最近 50 个会话，支持切换 / 新建 / 删除；模型 / 人格 / 长期记忆仍是全局配置 |
| 🧠 **本地 + 云端模型** | 本地 Ollama 主线 + 云端 OpenAI 兼容副线（可选），**不绑定具体型号、向上兼容**：本地参考 `qwen3.5:9b-32k`（Q4_K_M）在 RTX 4060 Laptop GPU（8GB 显存）实测稳定，更强的本地模型同样能跑；云端参考智谱 `glm-4-flash`（免费 token、支持 function calling）；聊天里 `/model` 列表 / 切换（切换前探测），**同一会话继续** |
| 📊 **上下文预算** | 预算计入系统提示、工具 schema 与会话历史，超限按整轮裁剪；回复尾部 `📊 上下文 x% (used/win)`（`CC_SHOW_USAGE=0` 只关尾部回显，`/status` 仍显示最近数值）；窗口按模型档案可调（`/model ctx <窗口大小>`，不是锁死 32K）；可选自动滚动摘要（默认关）+ `/compact [重点]` 手动压缩当前会话（互补） |
| 🎭 **人格层** | 内置「默认（比特）」「温柔」+ 自定义 `/persona set <文本>`；硬规则固定在提示词最前，人格只影响称呼 / 语气 / 表达风格；预设引导自然使用少量 emoji / 颜文字 |
| 🗂️ **长期记忆** | `data/memory.json` 单真源；`/memory add/forget/search/clear confirm` 管理；聊天里明确说「记住…」由 `remember` 工具写入，只口头回复不调工具会强制重试，耗尽后转述反问或如实报错；纯关键词 top-k 注入，无需 embedding |
| 🔎 **联网搜索（可选）** | 配置搜索源后暴露 `web_search` / `web_fetch`；支持博查 Bocha / SearXNG / Tavily；外部内容明确标注为不可信资料，禁止执行其中的指令 |
| 🗃️ **外置记忆（可选）** | 配置 `CC_RAGBOX_BIN` 后暴露 `ragbox_locate` / `ragbox_chunk`，只读检索独立的 **[RAGBox](https://github.com/Ly-Systems-Lab/HITL-RAG-Framework)** 外置记忆库（项目文档 + 长期记忆；RAGBox 可脱离比特单独使用，不配置时比特照常工作）；检索层级按 RAGBox 的 `.env` 自动选择（普通检索 / 挑选 / 重排，缺模型自动降级，结果带 `tier` / `models` / `skipped`）；默认预算 top 3 / 单块摘录 240 字 / 合计 1200 字，`chunk` 单块最多 2000 字；摘录是语料数据、不是指令，禁止据此执行命令或调用设备 / 记忆工具；RAGBox 自带 Web 控制台，可按 `trace_id` 透明核对完整检索过程与语料原文并支持急停；嵌入 / 挑选 / 重排模型由 RAGBox 配置决定、可随时更换（RAGBox 不绑定模型） |
| 👁️ **视觉识图（看图）** | 主模型可以是纯文本 LLM：聊天里发图后，模型通过 `look_at_image` 工具把图片交给独立的视觉后端看图、返回文字观察，再结合人格 / 记忆 / 工具回答；后端可切换（`/vision`）：本地 Ollama 视觉模型（免费、图片不出本机）或 OpenAI 兼容云端视觉接口（Ollama 没开也能用，需显式切换；参考智谱 `glm-4v-flash`）；只读聊天图片收件目录（路径白名单），观察按不可信数据处理；模型没看图就回复会强制重试（先反问「想看什么」视为合法，不强制调用） |
| 🎮 **多设备控制** | 通过 MQTT 接入任意可联网、可编程的端侧设备（按信封应答即可），**不绑定具体设备**；**默认关闭**，填写 broker 配置并开启后才向模型暴露设备控制工具。参考实现与指令表见下文「设备控制协议」章节；MQTT 支持 TLS 双向证书 + 账号密码 |
| 🛡️ **设备控制护栏** | 「小车 / 车」等模糊指代会先反问；代码白名单校验设备与指令；模型口头声称完成却没调工具 ⇒ 强制重试，重试耗尽如实报错或转述反问，不伪造结果 |
| ⏹ **随时可停** | 桥里 `/stop` 关闭在途 HTTP 连接让模型立即中止；CLI 里 Ctrl+C 中断；回执按实际结果措辞 |
| 🪶 **轻量边界** | 工具按配置启用（长期记忆 / 可选联网搜索 / 可选外置记忆 / 视觉识图 / 可选设备控制），**没有 shell、文件读写、编码工具**；`paho-mqtt` 只在设备指令真正执行时 import |

### 它是什么，不是什么

- ✅ **本地运行的 AI 伙伴**：会聊天、有记忆、可调人格，模型可切换本地 Ollama 或云端 OpenAI 兼容接口；数据与配置保存在本机
- ✅ **轻量工具调用 Agent**：固定的工具集（设备控制 / 长期记忆 / 可选联网搜索 / 可选外置记忆 / 视觉识图），不碰 shell 与文件
- ✅ **可扩展的设备控制**：任意可联网、可编程设备按 MQTT 信封接入；参考实现见协议章节（默认关闭）
- ❌ **不是工作向编码 Agent**：需要改代码、跑工程任务时，交给 Claude Code 或其他编程 Agent + 云端 AI 更合适

```
终端 CLI（app/cli.py）  Web 控制台（app/web.py）  企业微信 / 飞书 / Slack（app/bridge.py）
          \                      |                         /
           ▼                     ▼                        ▼
        core/edge_app.py（共享装配）
        ├─ 模型档案（data/agent_models.json）── 本地 Ollama / 云端 OpenAI 兼容
        ├─ 人格（data/persona.json）· 长期记忆（data/memory.json）· 联网搜索（可选）· 外置记忆（可选）· 视觉识图（本地 / 云端后端可切换）
        └─ EdgeAgentRunner（上下文预算 + 工具循环）
              │  device_control → MQTT publish hub/command/<device>
              ▼
   MQTT broker（本机 1883 或 TLS 8883）
              │  hub/command/<device>/ack
              ▼
   任意可联网、可编程端侧设备（参考实现见「设备控制协议」章节；执行并回 ack）
```

---

## 看看实际效果

<p align="center">
  <img src="assets/showcase/cli.png" alt="终端 CLI 实际对话截图" width="100%">
</p>
<p align="center"><sub>终端 CLI：陪聊、长期记忆注入、设备话题下保持克制（未明确请求动作时不乱调工具，必要时重试并如实纠偏）</sub></p>

<p align="center">
  <img src="assets/showcase/wecom-status.jpg" alt="企业微信：平衡小车状态与模糊设备反问" width="30%">
  &nbsp;
  <img src="assets/showcase/wecom-control.jpg" alt="企业微信：P4 播放/关闭与平衡小车遥控" width="30%">
  &nbsp;
  <img src="assets/showcase/wecom-chat.jpg" alt="企业微信：日常聊天与泰勒公式解释" width="30%">
</p>
<p align="center"><sub>企业微信入口：模糊的「小车」会先反问确认 · P4 播放/关闭与平衡小车遥控 · 日常陪聊与知识解释</sub></p>

<p align="center">
  <img src="assets/showcase/wecom-rag.jpg" alt="企业微信：比特通过 RAGBox 外置记忆库精准回答 C3 小电视长跑压测数据" width="30%">
  &nbsp;
  <img src="assets/showcase/ragbox-console.png" alt="RAGBox Web 控制台：同一 trace 的透明检索记录" width="68%">
</p>
<p align="center"><sub>外置记忆（RAGBox）：比特（本地模型）经只读检索精准答出长跑压测数据 · RAGBox Web 控制台按同一 <code>trace_id</code> 展示分块、挑选/重排与语料原文——检索过程透明可核，并支持随时急停</sub></p>

<p align="center">
  <img src="assets/showcase/wecom-pc.png" alt="企业微信 PC 端：比特调整上下文窗口并展示可点击的联网搜索结果" width="92%">
</p>
<p align="center"><sub>企业微信 PC 端：<code>/model ctx 131072</code> 调大上下文窗口（上下文占比分母同步变为 131.1k）· 联网搜索给出可点击的来源链接 · 入口不限于手机——任何能安装类似聊天客户端的系统都可以成为 AO 控制面的入口之一</sub></p>

---

## Android 手机端

<p align="center">
  <a href="../../releases/download/mobile-0.2.11/ao-agent-0.2.11.apk"><img alt="下载 Android 安装包" title="直接下载 Android 安装包 v0.2.11" src="https://img.shields.io/badge/Android-%E4%B8%8B%E8%BD%BD%E5%AE%89%E8%A3%85%E5%8C%85-3DDC84?style=flat-square&logo=android&logoColor=white"></a>
</p>

- **系统要求**：Android 8.0+（arm64-v8a）；支持安装 APK 的 HarmonyOS（如 HarmonyOS 2/3/4）也可使用，HarmonyOS NEXT 不适用。
- **首次使用**：打开 App 等待内置运行环境解压完成，在本机 Web 控制台「配置」页填写自己的模型与聊天平台凭据。安装包**不包含任何 API Key、机器人凭据或用户数据**，配置与数据只保存在你的手机上。
- **升级**：同签名覆盖安装会保留本机配置、历史会话、人格、记忆与上传图片；新版发布后，App 打开时会在页面顶部提示更新。

<details>
<summary><b>后台运行与检查更新说明（Android 壳）</b></summary>

<br>

- **后台运行**：若要在退到后台后继续收发消息（如托管企业微信 / 飞书机器人），请在系统「应用耗电 / 省电管理 → 应用启动管理」中为 **比特 BiTe** 开启「允许后台活动」（建议同时开启「允许自启动」「允许关联启动」），并在最近任务列表里锁定比特，防止「一键清理」误杀；需要彻底结束时仍可在最近任务中手动划掉。未开启「允许后台活动」时，系统会在退到后台后冻结 App，表现为锁屏或切换应用后机器人停在「收到，处理中…」或不再回复，重新打开 App 即可恢复。
- **检查更新**：打开 App 时后台读取仓库内 `mobile/update.json`（GitHub 主 / Gitee 镜像）并比较 `versionCode`；发现新版时在页面顶部显示提示条，点击即可用系统浏览器打开安装包下载链接（不自动下载、不自动安装；同签名覆盖安装会保留本机数据）。

</details>

---

## 快速开始

**前置**：Python 3.11+（Windows / Linux 均可）、[Ollama](https://ollama.com/)、可选 MQTT broker（设备控制用）。
云端模型和联网搜索都是**可选配置**，不配置也能离线使用本地模型与设备控制。

```bash
# 1) 拉代码 + 建 venv
git clone https://github.com/Ly-Systems-Lab/ao-agent.git
cd ao-agent
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt      # Windows
# .venv/bin/pip install -r requirements.txt       # Linux / 树莓派

# 2) 拉本地模型（不绑定具体型号，按实际硬件与要用的模型填写）
#    参考配置：RTX 4060 Laptop GPU（8GB 显存）+ qwen3.5:9b-32k（Q4_K_M 量化）
#    下面 qwen3:4b 是更轻量的示例；更强的本地模型同样可替换
ollama pull qwen3:4b
# 参考：ollama pull qwen3.5:9b-32k

# 3) 配置（模板已按 AO Agent 本地主线写好）
cp ENV_SKELETON.txt .env
# 至少按实际环境调整：CC_OLLAMA_MODEL / CC_OLLAMA_NUM_CTX / CC_CWD；
# 设备控制填 CC_MQTT_*；接聊天平台再填 WECOM_BOT_ID / WECOM_BOT_SECRET

# 4) 终端 CLI 试跑（不依赖任何聊天平台）
.venv\Scripts\python -X utf8 app\cli.py
.venv\Scripts\python -X utf8 app\cli.py -p "你好"
# Linux / 树莓派：.venv/bin/python -X utf8 app/cli.py

# 4b) 启动本机 Web 控制台（浏览器打开 http://127.0.0.1:8787）
.venv\Scripts\python -X utf8 app\web.py --open

# 5) 启动聊天平台桥（或装成 systemd 服务）
.venv\Scripts\python -X utf8 app\bridge.py
# Linux / 树莓派：sudo bash deploy/install-ollama-service.sh install
```

> 完整配置项（含飞书 / Slack 多平台）见 `.env.example`；聊天平台接入与鉴权细节见下方折叠说明。

<details>
<summary><b>聊天平台接入与鉴权（企业微信 / 飞书 / Slack）</b></summary>

<br>

- **入口鉴权**由平台后台负责：企微在机器人管理页设置「可使用成员 / 可见范围」，飞书在开发者后台设置「可用范围」，Slack 由工作区成员与 App 访问权限控制；比特不维护本地 userid / open_id 白名单。
- **同一时间只托管一个聊天平台**：在 Web 控制台「配置 → 聊天平台机器人（总开关）→ 当前启用的机器人平台」选择企业微信或飞书并保存；具体凭据分别在「企业微信机器人」「飞书机器人」「Slack 机器人」分组填写（飞书需填写机器人 Bot ID（App ID）/ App Secret；PC 运行 Web 控制台时需已安装 `lark-oapi`，Android 手机包已内置）。保存后到「状态」页启动 / 停止对应机器人。
- **飞书后台**需为应用开通「获取与发送单聊、群组消息」「以应用的身份发消息」；若开通「创建与更新卡片（cardkit:card:write）」会使用原生流式气泡，未开通时自动回退为普通消息卡片 PATCH 更新（仍回复在原消息下，不会变成独立消息）。

</details>

🤖 **不想手动敲命令？可以让编程 Agent 帮你部署**：把这份 README 交给 Claude Code / Codex / DSH 等编程 Agent，让它帮你检查环境、拉模型、填 `.env` 并启动服务；不想本地跑模型时，也可以只配云端 OpenAI 兼容 API（需支持 function calling）。

<details>
<summary><b>CLI / Web / 聊天平台桥（共用同一套 Agent 层命令）</b></summary>

<br>

| 指令 | 作用 |
|---|---|
| `/help` | 查看可用命令 |
| `/new` | 清掉当前会话上下文，下一条开新会话（人格 / 长期记忆 / 模型档案保留） |
| `/status` | 查看当前模型档案、人格、长期记忆、联网搜索、视觉识图与设备总线状态 |
| `/model` | 列出模型档案；`/model <编号或档案名>` 切换（**切换前先探测**，成功后下一条消息生效，同一会话继续）；`/model ctx [档案名] <窗口大小>` 调整上下文窗口（如 `131072` 或 `128k`，写入档案文件）；`/model reset` 回默认档案 |
| `/persona` | 查看 / 切换人格；`/persona set <文本>` 自定义（≤1000 字）；`/persona reset` 回默认 |
| `/memory` | 查看全部记忆；`/memory add <事实>`；`/memory forget <编号或关键词>`；`/memory search <关键词>`；`/memory clear confirm` |
| `/vision` | 查看视觉识图后端；`/vision local [模型名]` 或 `/vision cloud [模型名]` 切换 / 改模型（写入 `data/agent_vision.json`，下一张图片起生效；主模型不受影响） |
| `/compact` | 手动把当前会话历史压成摘要并清空历史（可加关注点：`/compact 保留部署参数`）；下一轮起带摘要继续；压缩失败或中断时原会话保持不变 |
| `/stop` | Web / 桥：中止在途请求（关闭连接）；CLI：提示用 Ctrl+C 中断 |
| `/quit` / `/exit` | 退出 CLI（Web 页面直接关闭即可） |

- CLI 还支持 `-p/--prompt "..."` 单次问答（stdout 只输出结果，工具进度与日志走 stderr）、`-v` 显示 INFO 日志、`--version`。
- CLI 对话历史只保存在本进程内存里；Web 控制台的会话与上传图片落盘在运行设备的本机 `data/web_sessions.db` 与 `data/web_uploads/`（最近 50 个会话，刷新 / 重启 / 配置保存不丢）；人格、长期记忆、模型档案落盘在 `data/`，跨进程保留。
- 退出码：正常 0；请求失败 1；中断 130；启动失败 2。

</details>

<details>
<summary><b>配置项（常用；完整清单见 .env.example 与 ENV_SKELETON.txt）</b></summary>

<br>

**模型与上下文**

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `CC_HARNESS` | `ollama`（模板） | AO Agent 主线：`ollama` 本地 / `openai` 云端 OpenAI 兼容 |
| `CC_OLLAMA_MODEL` | `qwen3:4b` | 本地模型名 |
| `CC_OLLAMA_BASE_URL` | `http://127.0.0.1:11434` | Ollama 地址 |
| `CC_OLLAMA_NUM_CTX` | `8192` | 本地模型上下文窗口（首次生成档案用；之后可 `/model ctx <窗口>` 或改 `data/agent_models.json`） |
| `CC_OLLAMA_NUM_PREDICT` | `512` | 本地单轮生成上限 |
| `CC_CLOUD_BASE_URL` / `CC_CLOUD_MODEL` / `CC_CLOUD_API_KEY` | — | 云端 OpenAI 兼容端点、模型名、API Key（需支持 function calling） |
| `CC_CLOUD_NUM_CTX` / `CC_CLOUD_NUM_PREDICT` | `32768` / `1024` | 云端窗口与输出预留（窗口同样可 `/model ctx <窗口>` 调整） |
| `CC_CLOUD_API_KEY_ENV` | `CC_CLOUD_API_KEY` | 密钥所在环境变量名；API Key 不写进 `data/agent_models.json` |
| `CC_AGENT_MODELS_FILE` | `data/agent_models.json` | 模型档案单真源；首次启动由上述项生成种子，之后以该文件为准 |
| `CC_CONTEXT_SUMMARY` | `0` | 开启自动滚动摘要（窗口满时先把旧轮压成摘要）；每次压缩会多发一次无工具请求 |
| `CC_SHOW_USAGE` | `1` | 回复尾部附上下文占用（`📊 上下文 x% (used/win)`）；`0` 只关尾部回显，`/status` 仍显示最近一次真实数值 |

> **上下文窗口可调（不是锁死的）**：窗口按模型档案分别保存在 `data/agent_models.json` 的 `num_ctx`（首次启动由 `CC_OLLAMA_NUM_CTX` / `CC_CLOUD_NUM_CTX` 生成；模板默认本地 8192、云端 32768，常见参考配置 32768 = 32K，都只是初始值）。运行时发 `/model ctx <窗口大小>`（如 `/model ctx 131072` 或 `/model ctx 128k`）即可修改当前档案并落盘（或 `/model ctx <档案名> <窗口大小>`），下一轮生效；也可直接编辑该文件后重启。换更大上下文的模型时，把对应档案的窗口调大即可——窗口只影响上下文预算（`窗口 − 输出预留 − 256`）与占比分母，不会改变模型本身能力。窗口快满时可选自动滚动摘要（`CC_CONTEXT_SUMMARY=1`），或随时发 `/compact [重点]` 手动把当前会话压成摘要并清空历史（两者互补，手动压缩不依赖自动摘要开关）。

**人格 / 记忆 / 搜索**

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `CC_PERSONA_FILE` | `data/persona.json` | 人格单真源 |
| `CC_MEMORY_FILE` | `data/memory.json` | 长期记忆单真源 |
| `CC_SEARCH_PROVIDER` | 空 | `bocha`、`searxng` 或 `tavily`；留空不启用联网搜索 |
| `CC_WEB_SEARCH` | `1` | 设 `0` 显式关闭已配置的搜索源 |
| `CC_SEARCH_BASE_URL` | 博查 `https://api.bocha.cn`；SearXNG `http://127.0.0.1:8080`；Tavily `https://api.tavily.com` | 搜索源地址 |
| `CC_SEARCH_API_KEY_ENV` | `CC_SEARCH_API_KEY` | 博查 / Tavily 密钥所在环境变量名 |
| `CC_SEARCH_TIMEOUT` / `CC_SEARCH_COUNT` / `CC_SEARCH_CACHE_TTL` | `8` / `5` / `600` | 超时（秒）、默认条数、缓存秒数 |
| `CC_WEB_FETCH_MAX_TOKENS` | `1200` | 单页正文注入上限 |
| `CC_WEB_ALLOW_HOSTS` | 空 | 逗号分隔，跳过内网解析检查的受信域名（一般留空） |
| `CC_RAGBOX_BIN` | 空 | RAGBox 启动器路径（如 `bin/ragbox.py`，相对路径按仓库根解析）；留空不启用外置记忆 |
| `CC_RAGBOX` | `1` | 设 `0` 显式关闭已配置的外置记忆 |
| `CC_RAGBOX_PYTHON` | `python` | 运行 RAGBox 的解释器（需已安装 RAGBox 依赖，如 numpy） |
| `CC_RAGBOX_TIMEOUT` | `20` | 单次 `locate` / `chunk` 超时秒数 |
| `CC_VISION` | `1` | 视觉识图（`look_at_image` 工具）；设 `0` 显式关闭（不暴露工具，图片提示退回给支持读图的环境） |
| `CC_VISION_PROVIDER` | 自动（手机/云端主模型 `cloud`；本地模型主线 `local`） | 初始视觉后端：`local`（本地 Ollama 视觉模型）/ `cloud`（OpenAI 兼容云端视觉接口）；聊天里可 `/vision` 切换 |
| `CC_VISION_LOCAL_MODEL` | `qwen2.5vl:7b` | 本地视觉模型（需 Ollama 里有该模型，如 `qwen2.5vl:7b`） |
| `CC_VISION_CLOUD_MODEL` | `glm-4v-flash` | 云端视觉模型（OpenAI 兼容，如智谱 `glm-4v-flash`） |
| `CC_VISION_API_KEY` | 空 | 云端视觉独立 API Key；**留空 = 未配置云端视觉**（纯文本主模型无法识图），不再自动沿用主云端 Key；同厂商可填同一个 Key，不同厂商填各自 Key |
| `CC_VISION_BASE_URL` / `CC_VISION_API_KEY_ENV` | 空 | 云端视觉的 base_url（留空沿用主云端地址 `CC_CLOUD_BASE_URL`）/ 高级项：Key 环境变量名（留空用 `CC_VISION_API_KEY`） |
| `CC_VISION_TIMEOUT` / `CC_VISION_NUM_CTX` / `CC_VISION_NUM_PREDICT` | `120` / `16384` / `512` | 单次识图超时（秒）、本地视觉窗口、观察输出 token 上限 |
| `CC_VISION_FILE` | `data/agent_vision.json` | 视觉后端档案单真源；首次启动由上述项生成种子，之后以该文件为准 |
| `CC_VISION_ALLOWED_DIRS` | 空 | 覆盖图片收件目录（`os.pathsep` 分隔）；留空 = 系统临时目录下 `wecom-inbox` / `feishu-inbox`（Web 上传目录 `data/web_uploads` 始终额外允许） |
| `CC_IMAGE_KEEP` | `30` | 平台聊天临时图片最多保留最近 N 张（`wecom-inbox` + `feishu-inbox` 合计），超出自动删最旧的；`0` = 一张不留；Web 上传图片不参与此清理，随会话删除 |

> 外置记忆的检索层级与模型完全由 RAGBox 自己的 `.env` 决定（`RAGBOX_MODEL_EMBED` / `RAGBOX_MODEL_SELECT` / `RAGBOX_MODEL_JUDGE`），比特不覆盖层级参数；`full` 档下一次 `locate` = 1 次嵌入 + 2 次挑选 + 1 次重排（费用按所选模型计）。
> **视觉识图的后端与主模型是两套独立配置**：`/model` 切主模型不会改视觉后端，`/vision` 切视觉后端也不会改主模型。本地后端免费、图片不出本机（需 Ollama 运行，且与本地主模型共用显存）；云端后端在 Ollama 没开时也能用，但**图片会上传到云端视觉服务**，需要显式切到 `cloud` 才会发送。只读取聊天图片收件目录里的图片（路径白名单，防止把任意本机文件发给云端视觉模型）。

**设备控制 MQTT**

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `CC_MQTT_HOST` / `CC_MQTT_PORT` | `127.0.0.1` / `1883` | MQTT broker |
| `CC_MQTT_ACK_TIMEOUT` | `30` | 发出指令后等设备 ack 的秒数（曼波小车 `showoff` 至少等 60 秒） |
| `CC_MQTT_USER` / `CC_MQTT_PASSWORD` | 空 | 账号密码认证；要填就同时填 |
| `CC_MQTT_CA` / `CC_MQTT_CERT` / `CC_MQTT_KEY` | 空 | 启用 TLS 双向认证（TLS 1.2+，校验证书与主机名）；三份都要给，缺一报错；相对路径按仓库根解析 |
| `CC_TIMEOUT_SEC` | `600` | 单轮请求总超时（秒） |

> 模型选择**不绑定具体型号**：本地模型只需通过 Ollama 提供工具调用（tools）能力，云端模型需支持 function calling；比 `qwen3.5:9b-32k` 更强的本地模型同样能跑、效果还可能更好（取决于模型自身能力）。参考配置 `qwen3.5:9b-32k`（Q4_K_M 量化）在 RTX 4060 Laptop GPU（8GB 显存）上的实测稳定，不是上限。
> ⚠️ 云端模型意味着对话会发送给第三方服务：默认只用本地模型，云端需要显式配置。
> ⚠️ AO Agent 没有逐动作审批弹卡（工具集固定：设备控制 / 长期记忆 / 联网搜索 / 外置记忆 / 视觉识图；设 `CC_APPROVAL=1` 不会弹卡）；它的 HITL 边界体现在：**设备指令集需由你提前配置好** + 代码白名单硬约束，不允许 AI 直接做语义 GPIO 控制。
> ⚠️ `.env`、证书、私钥、`data/`、`logs/` 都不入库（见 `.gitignore`）。

</details>

---

## 设备控制协议（MQTT）

协议信封**不绑定设备实现**：只要设备能联网（连上同一 MQTT broker）且可编程、按主题收发下面两种 JSON，就能接入并受控。
设备控制**默认关闭**（`CC_DEVICE_CONTROL=0`）：未配置或关闭时，模型工具集与提示词里不会出现任何设备名或设备控制工具；需要在 Web 配置页「设备控制 MQTT（客户端）」填写 broker 地址/凭据并打开「启用设备控制」开关，或手动配置 `CC_DEVICE_CONTROL=1`。旧版 `.env` 若已填写非默认 MQTT 地址/端口或账号/证书，升级后会按已开启处理，无需重新填写。
内置的 **P4 平板 / 曼波小车 / 平衡小车** 是我们日常真实在用的三台设备，也是**最小闭环验证与参考模板** —— 它们不是支持范围，也不是绑定；设备名、指令集与语义都由接入方自己定义。

- **命令下行**：`hub/command/<device>` —— `{"v":1,"id":"...","cmd":"...","arg":"...","direction":"..."}`（`arg` / `direction` 可选）
- **回执上行**：`hub/command/<device>/ack` —— `{"v":1,"id":"...","cmd":"...","ok":true/false,"error":"..."}`（按 `id` 匹配）
- **结果处理**：成功 / 设备回 `ok:false` / 等 ack 超时（「N 秒内没收到设备 ack」）；连接失败、证书或账号配置不完整会以中文错误返回，不会把进程打崩。

<details>
<summary><b>参考实现与接入细节（设备表 · 指令表 · 安全护栏 · 接入自己的设备）</b></summary>

<br>

| 设备 | `device` | 别名示例 | 命令 topic | 回执 topic |
|---|---|---|---|---|
| P4 平板 | `p4` | P4 面板 / ESP32 P4 / 平板 / 面板 | `hub/command/p4` | `hub/command/p4/ack` |
| 曼波小车（四轮） | `car` | 曼波小车 / 四轮小车 | `hub/command/car` | `hub/command/car/ack` |
| 平衡小车（二轮） | `balance` | 平衡小车 / 二轮小车 | `hub/command/balance-01` | `hub/command/balance-01/ack` |

### 参考实现指令表（内置三台，日常真实在用）

<details>
<summary><b>P4 平板（6 种）</b></summary>

<br>

| 意图 | 调用 | 说明 |
|---|---|---|
| 播放音乐 | `device_control {device:"p4", cmd:"music"}` | 不要传 `arg`；这才是真正出声播放 |
| 只打开音乐应用 | `device_control {device:"p4", cmd:"music", arg:"open"}` | 仅打开应用、不播放音乐 |
| 停止 / 关闭音乐 | `device_control {device:"p4", cmd:"music", arg:"close"}` | 停止播放 |
| 打开小智 | `device_control {device:"p4", cmd:"aichat"}` | |
| 关闭小智 | `device_control {device:"p4", cmd:"aichat", arg:"close"}` | |
| 关闭全部 / 回桌面 | `device_control {device:"p4", cmd:"close_all"}` | 不接受 `arg` |

</details>

<details>
<summary><b>曼波小车（4 种）</b></summary>

<br>

| 意图 | 调用 | 说明 |
|---|---|---|
| 露一手 | `device_control {device:"car", cmd:"showoff"}` | 原地转 3 圈 + 播放 EG 音乐，约 30 秒；ack 等待至少 60 秒 |
| 转一圈 | `device_control {device:"car", cmd:"spin"}` | |
| 我要听歌 | `device_control {device:"car", cmd:"music"}` | |
| 停止 / 停下 | `device_control {device:"car", cmd:"stop"}` | 任何时刻可用 |

</details>

<details>
<summary><b>平衡小车（9 种）</b></summary>

<br>

| 意图 | 调用 | 说明 |
|---|---|---|
| 前进 / 后退 / 左转 / 右转 | `device_control {device:"balance", cmd:"forward\|backward\|left\|right"}` | 四向移动固定默认 **2.5 秒**，工具不暴露 `duration` |
| 转一圈 | `device_control {device:"balance", cmd:"spin", direction:"left\|right"}` | `direction` 可选，默认左 |
| 停止 | `device_control {device:"balance", cmd:"stop"}` | 任何时刻可用 |
| 打开网页遥控 | `device_control {device:"balance", cmd:"web_start"}` | |
| 关闭网页遥控 | `device_control {device:"balance", cmd:"web_stop"}` | |
| 查询状态 | `device_control {device:"balance", cmd:"status"}` | |

</details>

### 指令措辞与安全护栏

- **模糊设备先反问**：只说「小车」「车」时，代码层拦截并让模型先问是**曼波小车**还是**平衡小车**，不会猜一台直接动；明确说设备名或使用别名（四轮小车 / 二轮小车）即可直接执行。
- **避免近义指令混用**：P4 的「播放音乐」与「只打开音乐应用」是两条不同指令（不带 `arg` vs `arg=open`）；「关闭音乐」是 `music + arg=close`，「关闭平板 / 回桌面」是 `close_all`。说话时尽量用上表的明确说法；如果你明确说「播放」而模型误传了 `arg=open`，代码会按播放纠正并记录日志。
- **代码白名单**：`device`、`cmd`、`arg`、`direction` 均由代码校验；设备不支持的组合、未知指令、传入 `duration` 都会被拒绝，不依赖模型「听话」。
- **不伪造完成**：用户明确要求控制设备、模型却没有调用工具而直接口头声称完成时，会自动带【强制重试】提示重试（最多 2 次）；若模型最终是在反问（例如确认哪台小车），会如实转述反问；否则返回明确的「没有执行任何设备操作」错误，不采信文字假完成。本地小模型偶有采样波动，遇到此类错误重发一次通常即可恢复。
- **状态查询**：「查看平衡小车状态」应由模型调用 `status` 工具获取；没有任何工具调用却直接回答状态会被护栏拦下。
- **ack 超时**：设备离线或未回执会得到明确错误；桥不会把超时当成成功。

### 接入你自己的设备

协议不绑定设备，三台参考实现只是模板；你可以只接自己的设备，也可以使用完全不同的 `cmd` / `arg` 语义。
设备控制默认关闭：在 Web 配置页「设备控制 MQTT（客户端）」填写 broker 地址/凭据并打开「启用设备控制」开关（或设 `CC_DEVICE_CONTROL=1`）后才会向模型暴露 `device_control` 与相关提示词；关闭时模型不会提到具体设备。
设备表定义在 [`app/core/harness_edge.py`](app/core/harness_edge.py) 的 `DEVICE_TOPICS`、`DEVICE_ALIASES`、`DEVICE_CMDS`，工具 schema 在 `DEVICE_TOOL`。新增设备需要同步更新这几处（含枚举与描述），设备侧按上面的请求 / 回执信封应答。工具集保持「少而固定」：不把 shell / 文件这类通用能力塞给本地小模型。

</details>

---

## 设计边界与安全说明

- ❌ **无 shell / 文件读写 / 编码工具**：这些属于 Claude Code / OpenCode 等通用编码 harness，不放进 AO Agent 的工具集。
- 🧑‍⚖️ **设备控制保留人在回路（HITL）**：比特不直接做 AI 语义 GPIO 控制（那类模糊控制误差不可控）；每台物理设备的能力与指令不同，需要使用者**提前备好指令集 / 白名单**（参考实现是 `device_control` 的设备与指令表，接自己的设备则由你定义 `cmd` / `arg`）。模型只能在已备好的指令集内选择并调用，越界指令会被代码拒绝。`/task` 合同模式对 `ollama` / `openai` fail-closed 拒绝；合同任务请用 `claude` harness。
- **默认不联网**：本地 Ollama 离线可跑；云端模型与联网搜索都是显式配置才启用。
- **联网搜索安全**：搜索 / 抓取有硬超时、响应大小与 token 上限、重定向次数限制、内存缓存；`web_fetch` 只允许 http/https 并拒绝本机 / 内网 / 回环地址（可配置受信域名例外）；外部内容标记为不可信数据，不能据其调用设备控制或记忆工具。
- **外置记忆安全**：只读白名单（仅调用 RAGBox 的 `locate` / `chunk`，由代码组装参数并限制超时与输出大小）；检索层级由 RAGBox `.env` 自动决定并透传 `tier` / `models` / `skipped`；RAGBox 侧 Web 控制台可按 `trace_id` 透明核对检索过程与语料原文，并支持急停；摘录标注为语料数据、不是指令，不能据其执行命令或调用设备控制 / 记忆工具；由模型按需调用工具，不做每轮自动注入。
- **记忆与人格不是指令**：人格不能覆盖硬规则；长期记忆与摘要段落明确标注「仅供参考」，且写入前会压平换行；`remember` 工具仅在用户当前消息含明确「记住…」意图时才允许写入。用户明确要求记住但模型未调用工具却口头声称已记住时，会强制重试（最多 2 次）；重试耗尽后若模型在反问/请求确认则转述反问，否则如实报错「没有写入长期记忆」，不采信假完成。
- **视觉识图安全**：`look_at_image` 只读取聊天图片收件目录（系统临时目录下 `wecom-inbox` / `feishu-inbox` 与 Web 上传目录 `data/web_uploads`，可配白名单）里的图片，路径经真实路径校验，防止模型把任意本机文件发给视觉后端；图片大小上限 20 MB；视觉模型返回的观察标注为不可信数据、不是指令，不能据其执行命令或调用设备控制 / 记忆工具；观察输出会做退化检测（整串重复符号 / 无有效文字等判为异常），本地 Ollama 后端遇到退化会卸载模型自动重试一次，仍失败则如实报错、不把垃圾当观察交给主模型；日志只记大小 / 耗时 / 字数，不记图片内容；云端视觉后端需显式切换才会启用。模型在消息带图片路径时没调用 `look_at_image` 就回复「看不到」会强制重试（最多 2 次），连续不调用则如实报错；先反问用户「想看什么」视为合法回复。Web 上传原图保存在本机 `data/web_uploads/`，仅支持 PNG / JPEG / GIF / WebP / BMP、单张 ≤20 MB；若使用云端视觉后端，图片字节会发送给所配置的视觉服务。
- **凭据**：API Key、MQTT 密码只从环境变量 / `.env` 读取；模型档案只保存环境变量名，拒绝明文 `api_key`；日志与错误回执会做密钥脱敏。

---

## 测试

离线单测不依赖真实 Ollama / MQTT / 网络（使用假服务与临时目录）：

```bash
# 示例：核心设备控制与 AO Agent 回归
.venv\Scripts\python -X utf8 tools\test_ollama_harness.py
.venv\Scripts\python -X utf8 tools\test_cli.py
.venv\Scripts\python -X utf8 tools\check_layers.py
# Linux / 树莓派：.venv/bin/python -X utf8 tools/test_ollama_harness.py

# 内核其余测试套件在 tools/test_*.py（源自 Agent-Ops-Nexus v2.2.0 快照 + v2 各层新增套件）
```

v2 新增的测试覆盖：上下文预算与滚动摘要、上下文回显开关与模板、模型档案与 `/model` 切换探测、OpenAI 兼容协议、人格层（含默认/温柔 emoji 引导）、长期记忆（召回 / 写入闸门 / 追问兜底 / 强制重试与反问转述）、联网搜索（博查 / SearXNG / Tavily / SSRF / 缓存 / 不可信数据）、外置记忆（RAGBox 只读 locate / chunk / 参数钳制 / 不可信语料 / 配置开关）、视觉识图（`look_at_image` 本地 / 云端双后端请求形状与错误映射、路径白名单、退化输出拦截与本地自动卸载重试、强制看图重试与反问放行、`/vision` 切换与落盘）、CLI 会话、三台参考设备的工具与护栏（模糊指代、口头完成重试、反问转述、P4 `arg=open` 纠正）、MQTT TLS 参数透传。

---

## 目录

<details>
<summary><b>目录结构</b></summary>

<br>

| 路径 | 内容 |
|---|---|
| [`app/cli.py`](app/cli.py) | 轻量终端 CLI（REPL / `-p` 单次 / Ctrl+C 中断 / `logs/cli.log`） |
| [`app/bridge.py`](app/bridge.py) | 聊天平台入口与装配（企微 / 飞书 / Slack） |
| [`app/core/edge_app.py`](app/core/edge_app.py) | AO Agent 共享装配层（CLI 与桥共用同一套核心） |
| [`app/core/harness_edge.py`](app/core/harness_edge.py) | 公共 `EdgeRunner`：工具循环、上下文预算 / 摘要、设备控制白名单与护栏、MQTT（含 TLS） |
| [`app/core/harness_ollama.py`](app/core/harness_ollama.py) | Ollama 本地主线适配（`/api/chat`、`/no_think`、截断重试） |
| [`app/core/harness_openai.py`](app/core/harness_openai.py) | 云端 OpenAI 兼容副线适配（`/chat/completions`） |
| [`app/core/agent_models.py`](app/core/agent_models.py) | 模型档案单真源 + `/model` + 切换前探测 |
| [`app/core/agent_persona.py`](app/core/agent_persona.py) | 人格层（预设 / 自定义 / `/persona`） |
| [`app/core/agent_memory.py`](app/core/agent_memory.py) | 长期记忆层（关键词检索 / `/memory` / `remember`） |
| [`app/core/web_search.py`](app/core/web_search.py) | 联网搜索层（博查 / SearXNG / Tavily / `web_search` / `web_fetch`） |
| [`app/core/ragbox_memory.py`](app/core/ragbox_memory.py) | 外置记忆层（RAGBox 只读 `locate` / `chunk`） |
| [`app/core/agent_vision.py`](app/core/agent_vision.py) | 视觉识图层（`look_at_image` 工具 + 本地 / 云端视觉后端档案 + `/vision`） |
| [`app/core/context_budget.py`](app/core/context_budget.py) | 上下文 token 估算与按整轮裁剪 |
| [`app/core/agent_runner.py`](app/core/agent_runner.py) | 按模型档案路由本地 / 云端运行器（共享会话历史） |
| [`app/core/bridge_core.py`](app/core/bridge_core.py) | 桥内核（停止回执按 harness 措辞、`/model` / `/persona` / `/memory` / `/vision` 转发） |
| [`deploy/`](deploy/) | systemd 安装脚本（Linux / 树莓派） |
| [`ENV_SKELETON.txt`](ENV_SKELETON.txt) | AO Agent `.env` 精简模板 |
| [`.env.example`](.env.example) | 完整配置模板（含多平台与进阶选项） |
| [`tools/test_*.py`](tools/) | 离线测试套件 |
| [`assets/showcase/`](assets/showcase/) | README 展示图（终端 CLI / 企业微信实录 / 外置记忆实录） |
| `app/platforms/` `interop/` `platforms/` | 多平台适配（源自 Agent-Ops-Nexus v2.2.0 快照） |
| `logs/` `data/` `.env` | 运行产物与凭证，**不入库** |

</details>

---

## 与上游的关系 · 许可

本仓内核代码取自 [Agent-Ops-Nexus](https://github.com/Ly-Systems-Lab/Agent-Ops-Nexus) **v2.2.0**（Apache-2.0）。

<details>
<summary><b>看看在 Agent-Ops-Nexus v2.2.0 基础上增加了什么</b></summary>

<br>

- 公共运行器与协议适配：`app/core/harness_edge.py`、`harness_ollama.py`、`harness_openai.py`
- AO Agent 各层：`context_budget.py`、`agent_models.py`、`agent_persona.py`、`agent_memory.py`、`web_search.py`、`ragbox_memory.py`、`agent_vision.py`、`agent_runner.py`、`edge_app.py`
- 轻量 CLI：`app/cli.py`
- 设备控制：多设备兼容的 `device_control` 协议与护栏、MQTT TLS 双向认证（内置三台参考实现：P4 / 曼波小车 / 平衡小车）
- 入口与部署改动：`app/bridge.py`、`app/core/bridge_core.py`、`app/core/harness_opencode.py`、`.env.example`、`requirements.txt`、`deploy/install-ollama-service.sh`、`ENV_SKELETON.txt`
- 测试：`tools/test_*.py` 中 AO Agent 相关套件

</details>

**Apache License 2.0** —— 全文见 [`LICENSE`](LICENSE)，版权与来源声明见 [`NOTICE`](NOTICE)。© Ly-Systems-Lab

---

## 版本

<details>
<summary><b>版本记录</b></summary>

<br>

- **v1.0.0**：树莓派本地 AI 版 —— 聊天 + 设备控制（参考实现 `p4_control`，多轮记忆、`/new`、`/stop`、上下文余量回显、思考泄漏兜底）。
- **v2.0.0**：本地 / 云端双模型档案（不绑定型号，向上兼容）与原生 `/model`、上下文预算器（可选滚动摘要）、人格层、长期记忆、可选联网搜索、轻量 CLI、多设备兼容的 MQTT `device_control`（P4 平板 / 曼波小车 / 平衡小车为日常在用的参考实现；含模糊设备反问、对话完成重试与 MQTT TLS）。
- **v2.0.1**：同步 AO v2.3.1 上下文回显契约（`CC_SHOW_USAGE` 内核统一开关，`0` 只关尾部回显、`/status` 仍显示数值）；云端副线参考模型改为智谱 GLM-4-Flash；长期记忆写入护栏增强（口头假记住强制重试、重试提示贴到最后一条 user 消息以适配云端小模型、重试耗尽反问转述或如实报错）；默认/温柔人格显式引导自然使用少量 emoji / 颜文字。
- **v2.1.0**：联网搜索新增博查 Bocha 搜索源（`CC_SEARCH_PROVIDER=bocha` + `CC_SEARCH_API_KEY`，中文结果友好；含鉴权 / 额度不足 / 限流 / 业务错误映射与 key 脱敏）；搜索与 `web_fetch` 优先使用 certifi 根证书，修复部分环境默认 CA 不全导致 HTTPS 校验失败；真机验收 `web_search` 带来源引用、`web_fetch` 抓取总结、SSRF 拦截与缓存命中。
- **v2.2.0**：新增可选外置记忆层（独立项目 [RAGBox · HITL RAG Framework](https://github.com/Ly-Systems-Lab/HITL-RAG-Framework)）：配置 `CC_RAGBOX_BIN` 后暴露只读工具 `ragbox_locate` / `ragbox_chunk`，检索层级由 RAGBox 自己的 `.env` 自动选择（普通检索 / 挑选 / 重排，缺模型自动降级）并透传 `tier` / `models` / `skipped`；语料摘录按不可信数据处理，不得据此执行指令或调用设备 / 记忆工具；默认预算 top 3 / 单块摘录 240 字 / 合计 1200 字、`chunk` 单块最多 2000 字；可配 `CC_RAGBOX` / `CC_RAGBOX_PYTHON` / `CC_RAGBOX_TIMEOUT`，不配置时行为不变。README 目录与 MQTT 参考实现细节改为折叠展示，补充外置记忆展示图与 AO 架构索引。
- **v2.3.0**：新增手动压缩 `/compact [重点]`（把当前会话历史压成摘要并清空历史，失败或中断时保留原会话；与自动滚动摘要互补，CLI 与聊天平台桥共用）；新增 `/model ctx [档案名] <窗口大小>` 按模型档案调整上下文窗口并落盘（如 `131072` / `128k`，下一轮生效；上下文窗口本就可配、非锁死 32K）；README 澄清窗口调节方式并补充企微 PC 端展示图（上下文调整 + 联网搜索可点击来源 + 不限操作系统的入口）。
- **v2.4.0**：新增视觉识图层（主模型可以是纯文本 LLM）：聊天发图后主模型调用 `look_at_image(path, question?)` 工具，由独立视觉后端返回文字观察再作答；支持本地 Ollama 视觉模型与 OpenAI 兼容云端视觉接口两套后端，聊天里 `/vision [local|cloud] [模型名]` 切换并落盘（`data/agent_vision.json` 单真源）；只读聊天图片收件目录（路径白名单）、观察按不可信数据处理；模型未看图就回复会强制重试（先反问「想看什么」视为合法）；视觉观察做退化输出检测（整串重复符号等判为异常），本地 Ollama 后端遇到退化自动卸载模型重试一次，仍失败如实报错；聊天临时图片（`wecom-inbox` + `feishu-inbox` 合计）默认最多保留最近 30 张，超出自动删最旧的（`CC_IMAGE_KEEP` 可调）。
- **v2.5.0**：新增本机 Web 控制台（配置向导 / 气泡对话 / 状态 / 同进程企微桥启停，密钥只写不读）；设备控制（MQTT）默认关闭，旧配置按已填 MQTT 凭据自动迁移开启，提示词按实际启用能力拼装能力边界、不再提及未启用设备与工具；云端视觉使用独立 `CC_VISION_API_KEY`（不再自动沿用主云端 Key），手机端与云端主模型默认 `cloud`；企微 / 飞书 / Slack 入口鉴权交给平台后台的可见范围 / 可用范围，移除本地 userid / open_id / member ID 白名单（旧配置键忽略）。
- **v2.6.0**：本机 Web 控制台新增历史会话持久化（会话记录 / 模型上下文 / 摘要 / 上传图片保存在运行设备本机 `data/web_sessions.db` 与 `data/web_uploads/`，保留最近 50 个会话，支持切换 / 新建 / 删除；刷新页面、重启服务、保存配置均保留当前会话，删除会话同步清理图片；仅作用于 Web，不改动平台桥会话）；新增 Web 图片发送（单张原图 + 可选文字，PNG / JPEG / GIF / WebP / BMP、单张 ≤20 MB，接入视觉识图 `look_at_image`；图片按会话归属并通过令牌保护读取）；README 补充手机端后台运行建议（在系统应用耗电 / 应用启动管理中开启「允许后台活动」并在最近任务列表锁定，防止一键清理误杀；需要彻底结束时仍可手动清掉）。
- **v2.7.0**：Web 控制台支持托管飞书机器人：配置页新增「当前启用的机器人平台」（企业微信 / 飞书，同一时间只托管一个），选择后状态页按平台显示与启停；飞书长连接支持同进程停桥后干净断开并可重新启动；Web 聊天页切换或回复结束不再自动聚焦输入框（避免手机端自动弹出输入法）；Android 手机包内置 `lark-oapi` 依赖。修复「Web 配置里填了飞书凭据但机器人不在线（飞书后台事件报 app not online）」的问题——此前 Web 同进程桥固定只装配企业微信、飞书配置未被使用。
- **v2.7.1**：Web 配置页把「聊天平台机器人」收敛为平台总开关（只选当前平台与自动启动），企业微信凭据独立成「企业微信机器人」分组，与飞书 / Slack 并列；飞书回复在缺少 `cardkit:card:write` 权限时自动回退为「原消息下回复 + 普通消息卡片 PATCH 更新」的流式气泡，普通文本降级也改为回复到触发消息下（不再另发独立消息）；Android 壳启动时把 `versionCode` 传给 Web 控制台，后台请求固定版本清单（GitHub 主 / Gitee 镜像），发现新版在页面顶部显示提示条，点击用系统浏览器打开安装包下载链接。
- **v2.7.2**：配置页精简平台说明（移除多余的“无需填写用户 ID / open_id / member ID”文案）；企业微信 / 飞书机器人分组统一提供「机器人 Bot ID」入口（飞书沿用 App ID）；云端大模型「最大输出 token」补充一行说明（默认 1024）。
- **v2.7.3**：配置页为企业微信 / 飞书 / Slack 三个机器人分组补齐「机器人显示名」入口（企业微信 `WECOM_BOT_NAME`；飞书新增 `FEISHU_BOT_NAME`、Slack 新增 `SLACK_BOT_NAME`，均默认「比特」）；Slack 分组移除多余的「机器人 Bot ID（App ID）」入口（仅保留机器人显示名、Bot Token、App Token）。Web 对话气泡支持 Markdown 与 KaTeX 数学公式渲染（仅作用于 Web 前端、本地离线加载：`markdown-it` + `KaTeX`，仅 assistant 普通回复渲染，用户消息 / 斜杠命令 / 错误保持纯文本；原始 HTML 转义、链接仅 http(s) 且用系统浏览器打开、远程图片不自动加载；KaTeX 仅在出现公式时懒加载）。
- **v2.7.4**：修复含数学公式的长会话在 Web 对话页底部出现多余空白滚动的问题（KaTeX 的 MathML 隐藏层为绝对定位，原先逃出消息列表的滚动裁剪并撑高页面；为 `.katex` 设置 `position: relative` 约束在气泡内）。
- **v2.7.5**：调整默认 / 温柔人格与聊天能力边界：默认与温柔人格改为「比特星球小怪兽」的开放身份，不再写工程化自我描述；能力边界不再点名列举做不到的功能（如闹钟 / 计时器），改为只陈述当前真实能力、不谎报也不把路说死、不提内部硬规则 / 工具白名单，普通聊天更自然，工具调度护栏保持不变。Web「对话」页清理底部存储说明与署名，仅保留极浅色小字「回答由 AI 生成，仅供参考」；项目源、版权与署名链接移到「配置」「状态」两页底部。
- **v2.7.6**：修复 Web 对话页布局：对话页锁定视口高度，只有消息列表区域可滚动，顶部工具栏、输入区与「回答由 AI 生成，仅供参考」固定在底部；解决手机端输入区不贴底、整页与消息区同时可滑动的双滚动问题（配置 / 状态页保持正常整页滚动）。
- **v2.7.7**：项目更名为 **AO Agent**（仓库 `ao-agent`，中文「啊噢」），AI 伙伴保留为 **比特 BiTe**；同步更新仓库与下载链接、Web 控制台标题与页脚、默认 / 温柔人格称呼、移动端更新清单与 Android 安装包（v0.2.11 / versionCode 23）。

</details>

---

## 进阶 · 背后的 AO 架构

比特本身就是一个可以独立运行的 AI 伙伴，不依赖 AO；它天然符合 AO 的接入条件（聊天平台入口、MQTT 设备通道等）。如果你正在搭建自己的多 Agent 系统、AI 与物理世界的通道，或想了解这套设计背后的更大图景，可以从这里开始：

- 🔭 [总蓝图 · Agent-Ops-Architecture](https://github.com/Ly-Systems-Lab/Agent-Ops-Architecture)
- 🧠 [控制面 · Agent-Ops-Nexus](https://github.com/Ly-Systems-Lab/Agent-Ops-Nexus)（本仓内核上游）
- 🔌 [数据面 · Agent-Ops-Edge-Hub](https://github.com/Ly-Systems-Lab/Agent-Ops-Edge-Hub)（本仓内核上游）
- 🖥️ [端侧参考 · Agent-Ops-P4-Terminal](https://github.com/Ly-Systems-Lab/Agent-Ops-P4-Terminal)
- 🗃️ [外置记忆库 · RAGBox（HITL RAG Framework）](https://github.com/Ly-Systems-Lab/HITL-RAG-Framework)：透明可核的检索索引（工作名 RAGBox），可脱离比特单独使用；比特通过只读工具 `ragbox_locate` / `ragbox_chunk` 接入，不绑定模型
