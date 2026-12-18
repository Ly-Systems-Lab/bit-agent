# bit-agent

**比特 `bit` —— AO 系统的边缘执行体：跑在树莓派上的本地 AI 轻量 Agent。**

🔗 **AO 系统** · [🔭 总蓝图 · Architecture](https://github.com/Ly-Systems-Lab/Agent-Ops-Architecture) · [🧠 控制面 · Nexus](https://github.com/Ly-Systems-Lab/Agent-Ops-Nexus) · [🔌 数据面 · Edge-Hub](https://github.com/Ly-Systems-Lab/Agent-Ops-Edge-Hub) · [🖥️ 端侧终端 · P4-Terminal](https://github.com/Ly-Systems-Lab/Agent-Ops-P4-Terminal)

> 本仓是 **边缘执行体 v1（树莓派专用版）**：以 [Agent-Ops-Nexus](https://github.com/Ly-Systems-Lab/Agent-Ops-Nexus) **v2.2.0 控制面快照**为内核（企微入口、会话、`/stop`、`/status` 等全套保留），
> 在其上叠加 `OllamaRunner` 胶水层（`app/core/harness_ollama.py`）与 `p4_control` 设备工具 ——
> 在树莓派上纯 CPU 跑本地模型，主打 **聊天 + 设备调度**。

---

## 它能做什么

| | |
|---|---|
| 💬 **聊天** | 企微「比特 BOT」私聊 / 群聊；流式气泡；多轮记忆（按会话保留，跨消息不清零）；`/new` 开新会话 |
| 🎮 **设备调度** | 唯一工具 `p4_control`（`music` / `aichat` / `close_all`，可选 `arg: open / close`）→ MQTT `hub/command/p4` → 等设备 `ack`（成功 / 失败 / 超时三态） |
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
   └─ p4_control 工具
        │  MQTT publish  hub/command/p4
        ▼
   Mosquitto / Edge-Hub（数据面）
        │  hub/command/p4/ack
        ▼
   P4 终端（执行并回 ack）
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

## 设备控制协议（MQTT）

- **发布**：`hub/command/p4`，载荷 `{"v":1,"id":"...","cmd":"music|aichat|close_all","arg":"open|close"}`（`arg` 可选）
- **回执**：`hub/command/p4/ack`，载荷 `{"v":1,"id":"...","cmd":"...","ok":true/false,"error":"..."}`（按 `id` 匹配）
- 超时（`CC_MQTT_ACK_TIMEOUT` 秒）⇒ 工具如实报「超时（设备可能离线）」；broker 连不上 ⇒ 工具错误「MQTT 连接失败（broker 未运行？）」，不会把桥打崩

| 你说 | 模型调用 |
|---|---|
| 播放音乐 | `p4_control {cmd:"music"}` |
| 打开音乐 | `p4_control {cmd:"music", arg:"open"}` |
| 停止音乐 | `p4_control {cmd:"music", arg:"close"}` |
| 开启小智 | `p4_control {cmd:"aichat"}` |
| 关闭小智 | `p4_control {cmd:"aichat", arg:"close"}` |
| 全部关闭 | `p4_control {cmd:"close_all"}` |

---

## 设计边界（v1 刻意不做的事）

- ❌ **联网搜索**（留给 v2）
- ❌ **shell / 文件读写 / 编码**（属于控制面的 Claude Code / OpenCode harness，不放进本地 AI 的工具集）
- ❌ 多设备话题（v1 固定 `p4`）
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
| [`app/core/harness_ollama.py`](app/core/harness_ollama.py) | **OllamaRunner**：本地聊天 + `p4_control` + 上下文管理 + MQTT 设备工具 |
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

- **v1.0.0（本仓）**：树莓派本地 AI 版 —— 聊天 + `p4_control` 设备控制（多轮记忆、`/new`、`/stop`、上下文余量回显、思考泄漏兜底）。
- **v2.0.0（Windows 强算力版）**：与 v1 **同一个 harness、配置化分档**（Pi 侧保持轻）；顺序：上下文预算器 → 人格层 → 长期记忆 → 联网搜索。仍不做 shell / 文件 / 编码工具。
