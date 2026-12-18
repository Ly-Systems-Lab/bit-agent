<p align="center">
  <a href="https://ly-systems-lab.github.io/Agent-Ops-Architecture/">
    <img src="assets/banner.png" alt="Bit Agent · 比特" width="100%">
  </a>
</p>

<h1 align="center">bit-agent</h1>

<p align="center"><b>比特 bit —— AO 系统的边缘执行体：跑在树莓派上的本地 AI 轻量 Agent</b></p>

<p align="center">
  <a href="LICENSE"><img alt="License: Apache-2.0" title="许可证：Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-2E7D32?style=flat-square"></a>
  <a href="../../releases"><img alt="Version 1.0.0" title="最新发行版：v1.0.0" src="https://img.shields.io/badge/version-1.0.0-0A7EA4?style=flat-square"></a>
  <a href="#快速开始树莓派"><img alt="Platform: Raspberry Pi 5" title="目标平台：树莓派 5（纯 CPU 可跑）" src="https://img.shields.io/badge/platform-Raspberry%20Pi%205-C51A4A?style=flat-square&logo=raspberrypi&logoColor=white"></a>
  <a href="app/core/harness_ollama.py"><img alt="Harness: Ollama" title="执行器：本地 AI（Ollama 原生 /api/chat，qwen3:4b）" src="https://img.shields.io/badge/harness-Ollama-4B67B4?style=flat-square"></a>
  <a href="#设备控制协议mqtt--设备可自定义"><img alt="Devices: MQTT · custom" title="设备：MQTT 抽象，任意端侧设备可自定义（P4 为参考实现）" src="https://img.shields.io/badge/devices-MQTT%20%C2%B7%20custom-660066?style=flat-square"></a>
  <a href="requirements.txt"><img alt="Dependencies: 4" title="第三方依赖：4 个（其余为标准库）" src="https://img.shields.io/badge/dependencies-4-lightgrey?style=flat-square"></a>
</p>

🔗 **AO 系统** · [🔭 总蓝图 · Architecture](https://github.com/Ly-Systems-Lab/Agent-Ops-Architecture) · [🧠 控制面 · Nexus](https://github.com/Ly-Systems-Lab/Agent-Ops-Nexus) · [🔌 数据面 · Edge-Hub](https://github.com/Ly-Systems-Lab/Agent-Ops-Edge-Hub) · [🖥️ 端侧终端 · P4-Terminal](https://github.com/Ly-Systems-Lab/Agent-Ops-P4-Terminal)

> 本仓是 **边缘执行体 v1（树莓派专用版）**：以 [Agent-Ops-Nexus](https://github.com/Ly-Systems-Lab/Agent-Ops-Nexus) **v2.2.0 控制面快照**为内核（企微入口、会话、`/stop`、`/status` 等全套保留），
> 在其上叠加 `OllamaRunner` 胶水层（`app/core/harness_ollama.py`）与可自定义的设备工具（参考实现 `p4_control`）——
> 在树莓派上纯 CPU 跑本地模型，主打 **聊天 + 设备调度**。

---

## 它能做什么

| | |
|---|---|
| 💬 **聊天** | 企微「比特 BOT」私聊 / 群聊；流式气泡；多轮记忆（按会话保留，跨消息不清零）；`/new` 开新会话 |
| 🎮 **设备调度** | 固定工具集（v1 参考实现 `p4_control`：`music` / `aichat` / `close_all`）→ MQTT `hub/command/<device>` → 等设备 `ack`（成功 / 失败 / 超时三态）；**设备与指令集可自定义**，见[设备控制协议](#设备控制协议mqtt--设备可自定义) |
| 🧠 **本地推理** | Ollama 原生 `/api/chat` + `qwen3:4b`；`think:false` + Qwen3 软开关 `/no_think` + 截断重试兜底（不把半截思考当回答发出去） |
| 📊 **上下文可见** | 回复尾部 `> 📊 上下文 x% (used/win)`（`prompt_eval_count + eval_count` / `num_ctx`），`/status` 同源 |
| ⏹ **随时可停** | `/stop` 关闭在途 HTTP 连接让 Ollama 立即中止生成；回执按 harness 说实情（「请求 本地 AI (Ollama)：已中止」） |
| 🪶 **轻** | 工具集固定（单工具）；无 shell / 文件 / 编码工具；零新增重依赖（`paho-mqtt` 只在工具调用时 import） |

### 在 AO 系统里的位置

| 仓 | 角色 |
|---|---|
| [Agent-Ops-Architecture](https://github.com/Ly-Systems-Lab/Agent-Ops-Architecture) | 总蓝图（只有文档） |
| [Agent-Ops-Nexus](https://github.com/Ly-Systems-Lab/Agent-Ops-Nexus) | 控制面 · 人 ⇄ Agent（本仓内核的上游） |
| [Agent-Ops-Edge-Hub](https://github.com/Ly-Systems-Lab/Agent-Ops-Edge-Hub) | 数据面 · MQTT 边缘底座 |
| **bit-agent（本仓）** | **边缘执行体 · 本地 AI 聊天 + 设备调度** |
| [Agent-Ops-P4-Terminal](https://github.com/Ly-Systems-Lab/Agent-Ops-P4-Terminal) | 端侧参考终端（被控设备） |

```
企业微信「比特 BOT」（或其它已接入的聊天平台）
        │
        ▼
   bit-agent（树莓派 5）
   ├─ 控制面内核（Agent-Ops-Nexus v2.2.0 快照）
   ├─ OllamaRunner（app/core/harness_ollama.py）
   ├─ qwen3:4b（Ollama /api/chat，think:false）
   └─ 设备工具（参考实现 p4_control）
        │  MQTT publish  hub/command/<device>（参考：hub/command/p4）
        ▼
   Mosquitto / Edge-Hub（数据面）
        │  hub/command/<device>/ack
        ▼
   端侧设备（参考实现：P4 终端；执行并回 ack）
```

---

## 快速开始（树莓派）

**前置**：Raspberry Pi 5（8GB 推荐，纯 CPU 无 NPU）、Python 3.11、[Ollama](https://ollama.com/)（`qwen3:4b`）、[Mosquitto](https://mosquitto.org/)（本机 `127.0.0.1:1883`，匿名即可）。

```bash
# 1) 拉模型
ollama pull qwen3:4b

# 2) 拉代码 + 建 venv
git clone https://github.com/Ly-Systems-Lab/bit-agent.git
cd bit-agent
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 3) 配置（模板已按「本地 AI 实例」写好：CC_HARNESS=ollama、CC_OLLAMA_*、CC_MQTT_*）
cp ENV_SKELETON.txt .env
# 填：WECOM_BOT_ID / WECOM_BOT_SECRET / WECOM_ALLOWED_USERIDS / CC_CWD（按实际目录）

# 4) 前台试跑
.venv/bin/python -X utf8 app/bridge.py

# 5) 装成系统服务（独立服务名 agent-ops-ollama.service，不与同机 CC 桥冲突）
sudo bash deploy/install-ollama-service.sh install
```

服务管理：`sudo bash deploy/install-ollama-service.sh status | logs | uninstall`。

> `WECOM_ALLOWED_USERIDS` 留空 = **拒绝启动**（fail-closed）—— 只放行你指定的 userid；想对所有人开放需显式写 `WECOM_ALLOW_ANYONE=1`。
> 多平台配置（飞书 / Slack 等）见 `.env.example` 与[上游控制面文档](https://github.com/Ly-Systems-Lab/Agent-Ops-Nexus)。

<details>
<summary><b>聊天指令与回执口径</b></summary>

<br>

| 指令 | 作用 |
|---|---|
| `/new` | 清掉当前会话的 `session_id`，下一条消息开新会话（历史不保留） |
| `/stop` | 中止在途请求。回执示例：`· 请求 本地 AI (Ollama)：已中止` / `⏹ 已按 /stop 停止（在途请求已中止）。` |
| `/status` | 查看会话、模型与上下文用量（含「上下文」行） |
| `/model` | 本地 AI **不生效** —— 模型与上下文窗口由 `.env` 的 `CC_OLLAMA_MODEL` / `CC_OLLAMA_NUM_CTX` 决定，改完重启桥 |

</details>

<details>
<summary><b>本地 AI 配置项（CC_HARNESS=ollama）</b></summary>

<br>

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `CC_HARNESS` | `claude` | 设为 `ollama` 启用本地 AI 执行器 |
| `CC_OLLAMA_MODEL` | `qwen3:4b` | 本地模型名（改后重启桥） |
| `CC_OLLAMA_BASE_URL` | `http://127.0.0.1:11434` | Ollama 地址 |
| `CC_OLLAMA_NUM_CTX` | `8192` | 上下文窗口（上下文占比的分母） |
| `CC_OLLAMA_NUM_PREDICT` | `512` | 单轮生成上限 |
| `CC_MQTT_HOST` | `127.0.0.1` | 设备控制 MQTT broker |
| `CC_MQTT_PORT` | `1883` | MQTT 端口 |
| `CC_MQTT_ACK_TIMEOUT` | `30` | 发出指令后等设备 ack 的秒数 |
| `CC_TIMEOUT_SEC` | `600` | 单轮请求总超时（秒） |

> ⚠️ 本地 AI 没有审批闸门（工具集固定，仅设备控制）—— 设 `CC_APPROVAL=1` 不会弹卡，启动日志会明确提示。

</details>

---

## 设备控制协议（MQTT · 设备可自定义）

协议层**不绑定任何特定设备**：`<device>` 名称、`cmd` / `arg` 的取值都由你自己的端侧设备定义 ——
P4 平板只是我们的参考实现与闭环验证，不是限制。任何设备只要在同一 MQTT broker 上按下面的信封应答，就能接进来。

- **命令下行**：`hub/command/<device>` —— `{"v":1,"id":"...","cmd":"...","arg":"..."}`（`arg` 可选；`cmd` / `arg` 由设备自定义）
- **回执上行**：`hub/command/<device>/ack` —— `{"v":1,"id":"...","cmd":"...","ok":true/false,"error":"..."}`（按 `id` 匹配）
- **三态处理**：成功 / 设备回 `ok:false` / 超时未回 ack（`CC_MQTT_ACK_TIMEOUT` 秒 ⇒「超时（设备可能离线）」）；broker 连不上 ⇒ 工具错误「MQTT 连接失败（broker 未运行？）」，不会把桥打崩

### 换成你的设备

v1 自带的 `p4_control` 是**参考实现**。接入你自己的设备很直接：

1. 在 `app/core/harness_ollama.py` 里改工具 schema（`P4_TOOL` 的名称 / 描述 / 参数枚举）与 topic（`P4_CMD_TOPIC` / `P4_ACK_TOPIC`）—— 或者照着新增一个工具（schema → 参数校验 → MQTT 发布各一层）；
2. 在 `SYSTEM_PROMPT` 里告诉模型这个工具何时调用；
3. 设备侧按上面的请求 / 回执信封应答即可（沿用同一台 broker）。

> 工具集保持「少而固定」是 v1 的设计取舍（见下「设计边界」）：**加一个设备 = 加一个工具配置**，而不是把 shell / 文件这类通用能力塞给本地小模型。

<details>
<summary><b>参考实现：P4 平板指令集（p4_control）</b></summary>

<br>

| 你说 | 模型调用 |
|---|---|
| 播放音乐 | `p4_control {cmd:"music"}` |
| 打开音乐 | `p4_control {cmd:"music", arg:"open"}` |
| 停止音乐 | `p4_control {cmd:"music", arg:"close"}` |
| 开启小智 | `p4_control {cmd:"aichat"}` |
| 关闭小智 | `p4_control {cmd:"aichat", arg:"close"}` |
| 全部关闭 | `p4_control {cmd:"close_all"}` |

- 命令 topic：`hub/command/p4`；回执 topic：`hub/command/p4/ack`
- `cmd` ∈ `music` / `aichat` / `close_all`；`arg` ∈ `open` / `close`（可选）
- 设备端实现参考：[Agent-Ops-P4-Terminal](https://github.com/Ly-Systems-Lab/Agent-Ops-P4-Terminal)

</details>

---

## 设计边界（v1 刻意不做的事）

- ❌ **联网搜索**（留给 v2）
- ❌ **shell / 文件读写 / 编码**（属于控制面的 Claude Code / OpenCode harness，不放进本地 AI 的工具集）
- ❌ 开箱即用的多设备并发（v1 参考实现只带 `p4` 单设备单工具；换设备 / 加设备的方法见上）
- ❌ `/model` 热切换

**为什么？** 树莓派无 NPU，瓶颈在提示词 prefill（每轮先把系统提示 + 工具 schema 算一遍），而不是生成速度。每加一个工具 schema 就多算一轮；qwen3:4b 很小，工具一多路由就会乱。所以 v1 把「轻」做成招牌：固定单工具、短系统提示、零重依赖。

---

## 测试

```bash
.venv/bin/python -X utf8 tools/test_ollama_harness.py
```

离线单测（58 项断言，不依赖真实 Ollama / MQTT / 网络）：caps 契约、共享历史跨 clone、`/new` 新会话、上下文裁剪、工具参数校验、MQTT 连接失败与 ack、`/stop` 打断、截断与 `/no_think` 重试、上下文 footer、`/stop` 回执口径、`/model` 文案。

内核的其余回归套件在 `tools/test_*.py`（源自控制面 v2.2.0 快照）。

---

## 目录

| 路径 | 内容 |
|---|---|
| [`app/core/harness_ollama.py`](app/core/harness_ollama.py) | **OllamaRunner**：本地聊天 + 设备工具（参考实现 `p4_control`）+ 上下文管理 + MQTT 设备控制 |
| [`assets/banner.png`](assets/banner.png) | 首页宣传图 |
| [`app/bridge.py`](app/bridge.py) | 入口与装配（`CC_HARNESS=ollama` 分支、`CC_MQTT_ACK_TIMEOUT`、启动日志） |
| [`app/core/bridge_core.py`](app/core/bridge_core.py) | 控制面内核（停止回执按 harness 措辞、`/model` 提示走 `model_hint`） |
| [`deploy/install-ollama-service.sh`](deploy/install-ollama-service.sh) | systemd 安装脚本（`agent-ops-ollama.service`） |
| [`ENV_SKELETON.txt`](ENV_SKELETON.txt) | 本地 AI 实例 `.env` 模板 |
| [`tools/test_ollama_harness.py`](tools/test_ollama_harness.py) | 离线单测 |
| `app/core/` `app/platforms/` `interop/` `platforms/` | 控制面内核与多平台适配（源自 Agent-Ops-Nexus v2.2.0 快照） |
| `logs/` `data/` `.env` | 运行产物与凭证，**不入库** |

---

## 与上游的关系 · 许可

本仓内核代码取自 [Agent-Ops-Nexus](https://github.com/Ly-Systems-Lab/Agent-Ops-Nexus) **v2.2.0**（Apache-2.0），在其上增加：

- `app/core/harness_ollama.py`（Ollama 本地 AI Runner）
- `app/bridge.py` / `app/core/bridge_core.py` / `app/core/harness_opencode.py` / `.env.example` / `requirements.txt` 的 Ollama 接入改动
- `deploy/install-ollama-service.sh`、`ENV_SKELETON.txt`、`tools/test_ollama_harness.py`

控制面的完整文档（接入教程、平台契约、联邦式中枢等）见上游仓库 [`Agent-Ops-Nexus`](https://github.com/Ly-Systems-Lab/Agent-Ops-Nexus)。

**Apache License 2.0** —— 全文见 [`LICENSE`](LICENSE)，版权与来源声明见 [`NOTICE`](NOTICE)。© Ly-Systems-Lab

---

## Roadmap

- **v1.0.0（本仓）**：树莓派本地 AI 版 —— 聊天 + 设备控制（参考实现 `p4_control`，多轮记忆、`/new`、`/stop`、上下文余量回显、思考泄漏兜底）。
- **v2.0.0（Windows 强算力版）**：与 v1 **同一个 harness、配置化分档**（Pi 侧保持轻）；顺序：上下文预算器 → 人格层 → 长期记忆 → 联网搜索。仍不做 shell / 文件 / 编码工具。
