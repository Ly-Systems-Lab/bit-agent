# -*- coding: utf-8 -*-
"""Ollama 本地 AI 运行器（本地聊天 + MQTT 设备控制）。

它扮演 `Runner`（Claude Code）那个位置：同样的 `run / kill_current /
clear_stop / clone / caps` 接口，但驱动形态是 **Ollama 原生 /api/chat**
（标准库 http.client，零额外依赖）+ **paho-mqtt** 发布设备指令。

与 Claude / OpenCode 的关键差异：
  · 工具集是**固定的**（`p4_control`），没有 shell / 文件工具；
  · 没有 HITL 审批循环 ⇒ `caps()` 里 `approval_gate=False`（合同模式 fail-closed，
    不影响普通聊天/设备控制）；
  · 上下文管理在 `run()` 里做：**每个会话一份滑动窗口、跨消息保留**。
    桥每条入队消息都会 `_attach_runner()` → `clone()` 一份新的 Runner，所以
    历史不能挂在实例上（那样每轮都会是空的）—— 它放在 clone 共享的表里、
    按 `session_id` 索引；`session_id` 由桥落库，`/new` 清掉它之后下一轮
    自动落到一个全新会话；
  · 每次请求在辅助线程里跑，主线程每 0.2s 看一次停止位 / 总时限：
    `/stop` 会**关掉在途连接**（让 Ollama 随之中断生成），不是只置个位等它跑完；
  · 回复尾部带 `📊 上下文 x% (used/win)` —— 取 Ollama 返回的
    `prompt_eval_count + eval_count` 与请求的 `num_ctx`，与 Claude 路径同格式；
  · **非思考模式兜底**：`think:false` 在部分 Ollama/qwen3 组合下仍会漏思考
    （qwen3:4b 把推理写进正文、512 token 全花在思考里 ⇒ 没工具调用、被截断）。
    请求副本里在最后一条 user 消息尾部加 Qwen3 软开关 `/no_think`；
    若仍输出触顶且没拿到工具调用/最终答案（且没有 `</think>`），收紧提示重试一次，
    两次都截断就如实报错，不把半截思考当回答发出去。
"""

import collections
import http.client
import json
import queue
import socket
import threading
import time
import urllib.parse
import uuid

from common import log
from core.harness_caps import HarnessCaps

# —— 提示词与工具定义（与 /home/pi/local-agent/local_agent.py 实测一致）——
# 注意：聊天场景下**不能**照抄 local_agent 那句"只输出工具调用"——那会压掉聊天。
# 这里改成"先判断意图"：聊天就答，控设备就调工具。
SYSTEM_PROMPT = (
    "你是运行在树莓派上的本地智能助手，能用中文聊天，也能控制 ESP32-P4 设备。\n"
    "【控制设备】当用户要求控制设备（如播放音乐、停止音乐、打开小智、关闭小智）时，"
    "必须立即直接调用 p4_control 工具——不要输出任何思考、解释或多余文字，"
    "调用工具拿到结果后，再用一句话汇报结果。\n"
    "【聊天】只有用户是普通聊天时才直接简洁作答。\n"
    "所有回答用中文、简短。"
)

P4_TOOL = {
    "type": "function",
    "function": {
        "name": "p4_control",
        "description": (
            "控制 ESP32 P4 设备。cmd: music/aichat/close_all；arg 可选 open/close。"
            "「播放音乐」=cmd music 不带arg；「打开音乐」=cmd music,arg open；"
            "「停止音乐」=cmd music,arg close；「开启小智」=cmd aichat 不带arg；"
            "「关闭小智」=cmd aichat,arg close；「全部关闭」=cmd close_all。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "cmd": {"type": "string", "enum": ["music", "aichat", "close_all"]},
                "arg": {"type": "string", "enum": ["open", "close"]},
            },
            "required": ["cmd"],
        },
    },
}

TOOLS = [P4_TOOL]

P4_CMD_TOPIC = "hub/command/p4"
P4_ACK_TOPIC = "hub/command/p4/ack"

# 共享表最多保留多少个会话的历史（超出丢最久没用过的）。一次历史被
# `_trim_history()` 压在 num_ctx 以内（最多几 KB 文本），16 份对内存无感。
MAX_SESSIONS = 16


class OllamaMqttError(Exception):
    """MQTT 连接类错误（broker 未运行等），与「设备没回 ack」区分开。"""


_THINK_CLOSE = ("</think>", "｣")


def _clean_answer(text):
    """去掉 qwen3 混进 content 里的思考尾巴（`</think>` 之前的部分）。

    实测：`think:false` 并不能 100% 压掉 qwen3 的思考，它常把「推理 + </think>
    + 最终回答」一起塞进 content。这里只留 `</think>` 之后的部分。
    """
    if not text:
        return ""
    for m in _THINK_CLOSE:
        if m in text:
            text = text.rsplit(m, 1)[-1]
            break
    for m in ("<think>", "｢", "</think>", "｣"):
        text = text.replace(m, "")
    return text.strip()


def _est_tokens(text):
    """粗略 token 估计：CJK 字符 ≈ 1 token，其余 ≈ 0.25 token（4 字符/token）。

    不需要精确 —— 只要**偏保守**，保证不会撑爆 num_ctx 就行。
    """
    if not text:
        return 0
    cjk = 0
    other = 0
    for ch in text:
        if "一" <= ch <= "鿿" or "　" <= ch <= "〿" or \
                "＀" <= ch <= "￯":
            cjk += 1
        else:
            other += 1
    return cjk + (other + 3) // 4


def _msg_tokens(msg):
    """一条 Ollama 消息的粗略 token 数（含 role 与 tool_calls 的序列化开销）。"""
    n = 4  # role + 结构开销
    c = msg.get("content")
    n += _est_tokens(c) if isinstance(c, str) else 0
    for tc in msg.get("tool_calls") or []:
        try:
            n += _est_tokens(json.dumps(tc, ensure_ascii=False))
        except Exception:
            n += 40
    return n


class OllamaRunner:
    """Ollama 本地 AI 的 Runner 适配器。

    桥每次任务都会 `clone()` 出一份新实例；**会话历史**放在所有 clone 共享的
    `shared["histories"]` 里，按 `session_id` 索引（见模块 docstring）。
    `session_id` 为空时 `run()` 会现生成一个并随结果返回，桥会把它落库
    （`store.save_session`）—— 下一轮带回来的就是同一个 id。
    """

    name = "ollama"
    label = "本地 AI (Ollama)"
    model_hint = "本地 AI 的模型请改 `.env` 的 `CC_OLLAMA_MODEL` 后重启桥。"
    # /stop 回执用词：本地 AI 没有子进程/进程树，停的是在途 HTTP 请求
    # （关连接让 Ollama 中止生成）—— 回执里别写"进程树已清理"。
    stop_noun = "请求"
    stop_done_word = "已中止"
    stop_fail_word = "未中止"
    stop_suffix = "（在途请求已中止）"

    def __init__(self, model="qwen3:4b", base_url="http://127.0.0.1:11434",
                 mqtt_host="127.0.0.1", mqtt_port=1883,
                 num_ctx=8192, num_predict=512, timeout=600,
                 mqtt_ack_timeout=30, shared=None):
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.mqtt_host = mqtt_host
        self.mqtt_port = int(mqtt_port)
        self.num_ctx = int(num_ctx)
        self.num_predict = int(num_predict)
        self.timeout = int(timeout)
        self.mqtt_ack_timeout = int(mqtt_ack_timeout)
        # 桥会读这两个字段（启动日志 / 审批自检）。Ollama 无 Claude 档位语义，
        # 给个不会触发"直接执行本机命令"警告的值即可。
        self.perm_mode = "off"
        self.sources = ""
        # 会话历史表：clone 之间共享（每个 clone 一个实例，但历史要跨消息保留）。
        self._shared = shared if shared is not None else {
            "lock": threading.Lock(),
            "histories": collections.OrderedDict(),   # session_id -> list[msg]
        }

        self._lock = threading.Lock()
        self._stopped = False
        self._running = False
        self.kill_status = "idle"   # 与 Runner / OpencodeRunner 同名的停止结果
        # 在途 HTTP 连接：`kill_current()` / 超时从别的线程 close 它来打断阻塞读
        self._conn_lock = threading.Lock()
        self._active_conn = None

    # —— 桥要的通用接口 ——

    def clone(self):
        return OllamaRunner(
            model=self.model, base_url=self.base_url,
            mqtt_host=self.mqtt_host, mqtt_port=self.mqtt_port,
            num_ctx=self.num_ctx, num_predict=self.num_predict,
            timeout=self.timeout, mqtt_ack_timeout=self.mqtt_ack_timeout,
            shared=self._shared)

    def live_model(self):
        return self.model or "(Ollama 默认)"

    def clear_stop(self):
        with self._lock:
            self._stopped = False

    def kill_current(self):
        """打断当前一轮：置停止位 + 关掉在途连接（Ollama 随之中断生成）。"""
        with self._lock:
            was_running = self._running
            self._stopped = True
            self.kill_status = "killed" if was_running else "idle"
        self._abort_conn()
        if was_running:
            log.info("[ollama] 收到停止请求，中止当前请求")
        return was_running

    def caps(self, cwd, sources=None):
        return HarnessCaps(
            name="ollama",
            approval_gate=False,
            token_gate=False,
            action_log=False,
            stream_events=False,
            interrupt=True,
            resume=True,
            why_approval="本地 AI 工具集固定（仅设备控制），无 shell/文件，无 HITL 审批循环",
            why_token="本地 AI 无执行端令牌拦截点",
            why_action_log="本地 AI 无逐动作证据流",
        )

    # —— 主入口 ——

    def run(self, prompt, session_id, cwd, on_progress=None, extra_env=None):
        t0 = time.time()
        # 会话 id：桥给就用它（落过库）；没有就现生成一个，随结果返回让桥落库。
        # ⚠️ 不生成 id 的话 `_report` 永远不 save_session ⇒ 每条消息都是新会话。
        sid = session_id or ("ollama-" + uuid.uuid4().hex[:16])
        with self._lock:
            self._running = True
            # 注意：**不在这里清 `_stopped`** —— 桥在开跑前会调 `clear_stop()`；
            # 在这里清会把"排队期间收到的 /stop"抹掉。

        text = (prompt or "").strip()
        if not text:
            res = self._result(False, "（空消息）", sid, t0, 0, 0,
                               stopped=False, timed_out=False, is_error=False)
            with self._lock:
                self._running = False
            return res

        history = self._histories_get(sid)
        history.append({"role": "user", "content": text})

        n_tools = 0
        n_events = 1
        timed_out = False
        stopped = False
        final_text = ""
        is_error = False
        last_usage = {}

        try:
            retried_trunc = False
            retry_attempt = False
            for _ in range(4):  # 工具链最多 3 轮 + 1 次截断重试
                if self._is_stopped():
                    stopped = True
                    break

                self._trim_history(history)
                messages = self._build_messages(history, retry=retry_attempt)
                retry_attempt = False
                msg, err, timed_out, stopped, usage = self._chat(messages)
                if usage:
                    last_usage = usage
                if stopped:
                    break
                if err:
                    is_error = True
                    final_text = err
                    break

                tool_calls = msg.get("tool_calls") or []
                content = (msg.get("content") or "").strip()

                if not tool_calls:
                    # 输出触顶且没有 `</think>`：多半是 qwen3 把思考写进正文、还没吐到
                    # 工具调用/最终答案（非思考模式没兜住）。收紧提示重试一次。
                    if (usage.get("done_reason") == "length"
                            and "</think>" not in content):
                        log.warning("[ollama] 输出触顶（num_predict=%s）且没拿到工具调用/"
                                    "最终答案 ⇒ %s", self.num_predict,
                                    "重试一次" if not retried_trunc else "重试后仍截断")
                        if not retried_trunc:
                            retried_trunc = True
                            retry_attempt = True
                            continue
                        # 重试后还是截断：如实报错，别把半截思考当答案发出去
                        is_error = True
                        final_text = (
                            f"（本地模型输出被截断：{self.num_predict} token 上限内没有"
                            "给出最终答复或工具调用。本次没有执行任何设备操作；"
                            "请重试，或发 `/new` 开新会话。）")
                        break
                    final_text = _clean_answer(content) or "（模型没有返回内容）"
                    if final_text:
                        history.append({"role": "assistant", "content": final_text})
                    break

                # 执行工具（思考尾巴不进历史，只留工具调用本身）
                assistant_msg = {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": tool_calls,
                }
                history.append(assistant_msg)

                responded = 0
                for tc in tool_calls:
                    if self._is_stopped():
                        stopped = True
                        break
                    n_tools += 1
                    fn = tc.get("function") or {}
                    name = fn.get("name", "")
                    args = fn.get("arguments") or {}
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except Exception:
                            args = {}
                    if not isinstance(args, dict):
                        args = {}
                    if on_progress:
                        try:
                            on_progress(f"控制设备 {name}", n_tools)
                        except Exception:  # noqa: BLE001
                            pass
                    result = self._exec_tool(name, args)
                    tool_msg = {"role": "tool",
                                "content": json.dumps(result, ensure_ascii=False)}
                    history.append(tool_msg)
                    responded += 1
                    if self._is_stopped():
                        # 工具刚发出去就收到 /stop：按停止收口，不喂回模型
                        stopped = True
                        break
                if stopped:
                    # 同一条 assistant 消息里没执行的 tool_calls 也要补 tool 回执，
                    # 否则下一轮历史是"assistant(tool_calls) 后直接跟 user"的非法序列。
                    while responded < len(tool_calls):
                        history.append({"role": "tool", "content": json.dumps(
                            {"ok": False, "error": "已停止（/stop）"},
                            ensure_ascii=False)})
                        responded += 1
                    break
            else:
                # 循环 3 次还没拿到纯文本 ⇒ 兜底：用最后一轮 content
                final_text = final_text or "（已达工具调用上限）"
        finally:
            with self._lock:
                self._running = False

        self._trim_history(history)
        footer = (self._usage_footer(last_usage)
                  if (last_usage and not is_error and not timed_out and not stopped)
                  else "")
        return self._result(
            ok=(bool(final_text) and not is_error and not timed_out and not stopped),
            text=final_text, session_id=sid, t0=t0, tools=n_tools,
            events=n_events, stopped=stopped, timed_out=timed_out, is_error=is_error,
            usage_footer=footer)

    # —— 会话历史 ——

    def _histories_get(self, sid):
        """取（或新建）某个会话的历史列表；整个表按最久未用淘汰。"""
        with self._shared["lock"]:
            hist = self._shared["histories"].get(sid)
            if hist is None:
                hist = []
                self._shared["histories"][sid] = hist
            self._shared["histories"].move_to_end(sid)
            while len(self._shared["histories"]) > MAX_SESSIONS:
                self._shared["histories"].popitem(last=False)
            return hist

    def _build_messages(self, history, retry=False):
        """组装发给 Ollama 的 messages（**副本**，不改历史）。

        · 最后一条 user 消息尾部附 Qwen3 软开关 `/no_think`（模型层非思考模式；
          `think:false` 之外多一道保险；只加在请求副本里，不进历史）。
        · `retry=True` 时在系统提示后追加一句收紧指令（截断重试那一轮）。
        """
        sys_prompt = SYSTEM_PROMPT
        if retry:
            sys_prompt += (
                "\n【重试】上一轮输出被截断而没有给出最终结果。"
                "如果是控制设备，现在直接调用 p4_control 工具，不要写任何分析；"
                "如果是聊天，请用更简短的话直接回答。"
            )
        msgs = [{"role": "system", "content": sys_prompt}]
        msgs += [dict(m) for m in history]
        for i in range(len(msgs) - 1, -1, -1):
            if msgs[i].get("role") == "user" and isinstance(msgs[i].get("content"), str):
                if "/no_think" not in msgs[i]["content"]:
                    msgs[i]["content"] = msgs[i]["content"] + "\n/no_think"
                break
        return msgs

    def _trim_history(self, hist):
        """把一段会话历史压进 num_ctx 预算：**按整轮丢**最老的，system 与最后一轮永不丢。

        预算口径与 `_build_messages` 一致（system + 历史 + 给输出留 num_predict）。
        按整轮（user 开头到下一个 user 之前）丢：零散删单条会把
        assistant(tool_calls) 删掉、却留下后面的 tool 消息 —— 那是非法消息序列。
        """
        budget = max(1024, self.num_ctx - self.num_predict - 256)
        total = (_msg_tokens({"role": "system", "content": SYSTEM_PROMPT})
                 + sum(_msg_tokens(m) for m in hist))
        while total > budget:
            # 下一个 user 的位置 = 最老一轮的终点；找不到 ⇒ 只剩当前这一轮，保留
            cut = next((i for i in range(1, len(hist))
                        if hist[i].get("role") == "user"), len(hist))
            if cut >= len(hist):
                break
            for m in hist[:cut]:
                total -= _msg_tokens(m)
            del hist[:cut]

    def _usage_footer(self, usage):
        """`📊 上下文 x% (used/win)` —— 与 Claude 路径同格式，`/status` 卡片也读它。

        used = 本轮最后一次 /api/chat 返回的 `prompt_eval_count + eval_count`
        （Ollama 响应顶层字段；拿不到就不显示，不编数）。分母 = 请求的 `num_ctx`。
        """
        used = (int(usage.get("prompt_eval_count") or 0)
                + int(usage.get("eval_count") or 0))
        win = int(self.num_ctx or 0)
        if used <= 0 or win <= 0:
            return ""
        pct = used * 100.0 / win

        def k(n):
            return f"{n / 1_000_000:.1f}M" if n >= 1_000_000 else f"{n / 1000:.1f}k"

        return f"\n\n> 📊 上下文 {pct:.1f}% ({k(used)}/{k(win)})"

    # —— 内部实现 ——

    def _is_stopped(self):
        with self._lock:
            return self._stopped

    def _abort_conn(self):
        """关掉在途连接（可能在另一个线程的正 blocking read 上）。"""
        with self._conn_lock:
            conn = self._active_conn
            self._active_conn = None
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass

    def _new_conn(self):
        """按 base_url 建一个 http.client 连接对象（还没 connect）。"""
        u = urllib.parse.urlsplit(self.base_url)
        scheme = (u.scheme or "http").lower()
        host = u.hostname or "127.0.0.1"
        port = u.port or (443 if scheme == "https" else 80)
        path = ((u.path or "").rstrip("/") + "/api/chat") or "/api/chat"
        cls = (http.client.HTTPSConnection if scheme == "https"
               else http.client.HTTPConnection)
        # 建连单独限时（本地 Ollama 是 127.0.0.1，应瞬连）；连上后再放宽读超时
        conn = cls(host, port, timeout=min(max(1, int(self.timeout)), 10))
        return conn, path

    def _chat(self, messages):
        """一次原生 /api/chat 调用（`stream: False`，但跑在辅助线程里）。

        主线程每 0.2s 看一次停止位 / 总时限：`/stop` 或总超时会关掉在途连接
        （Ollama 的 handler 随连接断开中止生成）。worker 自己管读超时/错误。

        返回 `(message_dict, error_text, timed_out, stopped, usage)`。
        `usage` 来自响应顶层：`{"prompt_eval_count": N, "eval_count": M}`。
        """
        body = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "think": False,
            "tools": TOOLS,
            "options": {"num_ctx": self.num_ctx, "num_predict": self.num_predict},
        }
        payload = json.dumps(body).encode("utf-8")
        result = queue.Queue(maxsize=1)
        deadline = time.time() + max(1, int(self.timeout))

        def worker():
            conn = None
            try:
                conn, path = self._new_conn()
                with self._conn_lock:
                    if self._is_stopped():
                        result.put(("stopped", 0, ""))
                        return
                    self._active_conn = conn
                conn.connect()
                if conn.sock is not None:
                    # 连上之后读超时放到整轮预算：模型预填充期间可能几十秒没有字节
                    conn.sock.settimeout(max(1, int(self.timeout)))
                if self._is_stopped():
                    result.put(("stopped", 0, ""))
                    return
                conn.request("POST", path, body=payload,
                             headers={"Content-Type": "application/json"})
                resp = conn.getresponse()
                raw = resp.read()
                if resp.status != 200:
                    result.put(("http", resp.status,
                                raw[:300].decode("utf-8", "replace")))
                else:
                    result.put(("ok", raw, ""))
            except (TimeoutError, socket.timeout) as e:
                result.put(("timeout", 0, str(e)))
            except Exception as e:  # noqa: BLE001
                result.put(("err", 0, f"{type(e).__name__}: {e}"))
            finally:
                with self._conn_lock:
                    if self._active_conn is conn:
                        self._active_conn = None
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:  # noqa: BLE001
                        pass

        t = threading.Thread(target=worker, daemon=True, name="ollama-chat")
        t.start()

        kind, a, b = "timeout", 0, ""
        while True:
            if self._is_stopped():
                self._abort_conn()
                t.join(timeout=1.0)
                return {}, "", False, True, {}
            remaining = deadline - time.time()
            if remaining <= 0:
                self._abort_conn()
                t.join(timeout=1.0)
                return {}, f"本地 AI 超时（{self.timeout}s）", True, False, {}
            try:
                kind, a, b = result.get(timeout=min(0.2, remaining))
                break
            except queue.Empty:
                continue
        t.join(timeout=1.0)

        if self._is_stopped() or kind == "stopped":
            return {}, "", False, True, {}
        if kind == "timeout":
            return {}, f"本地 AI 超时（{self.timeout}s）", True, False, {}
        if kind == "http":
            return {}, f"本地 AI 请求失败：HTTP {a} {b}".strip(), False, False, {}
        if kind == "err":
            return {}, f"本地 AI 请求失败：{b}", False, False, {}

        try:
            data = json.loads(a.decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            return {}, f"本地 AI 返回无法解析：{e}", False, False, {}
        msg = data.get("message") or {}
        usage = {
            "prompt_eval_count": int(data.get("prompt_eval_count") or 0),
            "eval_count": int(data.get("eval_count") or 0),
            "done_reason": data.get("done_reason") or "",
        }
        # 生成到上限 / 没给内容 ⇒ 视为截断，给出明确提示
        if data.get("done_reason") == "length":
            log.warning("[ollama] 生成长度触顶（num_predict=%s），本轮可能截断",
                        self.num_predict)
        return msg, "", False, False, usage

    def _exec_tool(self, name, args):
        """执行工具。目前只有 p4_control：发 MQTT 并等 ack。"""
        if name != "p4_control":
            return {"ok": False, "error": f"未知工具 {name}"}

        cmd = args.get("cmd")
        if cmd not in ("music", "aichat", "close_all"):
            return {"ok": False, "error": f"未知 cmd {cmd!r}"}
        arg = args.get("arg")
        if arg not in (None, "", "open", "close"):
            return {"ok": False, "error": f"未知 arg {arg!r}"}

        payload = {"v": 1, "id": f"ollama-{uuid.uuid4().hex[:12]}", "cmd": cmd}
        if arg:
            payload["arg"] = arg

        log.info("[ollama] p4_control → %s", json.dumps(payload, ensure_ascii=False))
        try:
            ack = self._mqtt_publish_ack(payload)
        except OllamaMqttError as e:
            return {"ok": False, "error": str(e)}
        if ack is None:
            if self._is_stopped():
                return {"ok": False, "error": "已停止（/stop）"}
            return {"ok": False,
                    "error": f"{self.mqtt_ack_timeout} 秒内没收到设备 ack"}
        return {"ok": bool(ack.get("ok")), "ack": ack}

    def _mqtt_publish_ack(self, payload, timeout=None):
        """发布到 hub/command/p4，等待匹配 id 的 ack。

        连接类错误抛 `OllamaMqttError`（让模型能如实汇报"MQTT 连不上"而不是
        抛穿成"桥内部错误"）；等 ack 超时返回 None（设备离线/没响应）。
        """
        timeout = self.mqtt_ack_timeout if timeout is None else timeout
        import paho.mqtt.client as mqtt  # 延迟 import：不开工具时无需 paho

        result = {"ack": None, "connect_error": None}
        subscribed = threading.Event()

        try:
            c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        except AttributeError:                     # paho 1.x 兜底
            c = mqtt.Client()

        def on_connect(client, userdata, flags, reason_code, properties=None):
            failed = getattr(reason_code, "is_failure", None)
            if failed is None:                     # 1.x：reason_code 是 int rc
                failed = reason_code != 0
            if failed:
                result["connect_error"] = f"MQTT connect rc={reason_code}"
                return
            client.subscribe(P4_ACK_TOPIC, qos=1)

        def on_subscribe(client, userdata, mid, reason_code_list=None,
                         properties=None):
            subscribed.set()

        def on_message(client, userdata, msg):
            try:
                p = json.loads(msg.payload.decode("utf-8"))
            except Exception:  # noqa: BLE001
                return
            if p.get("id") == payload.get("id"):
                result["ack"] = p

        c.on_connect = on_connect
        c.on_subscribe = on_subscribe
        c.on_message = on_message
        try:
            try:
                c.connect(self.mqtt_host, self.mqtt_port, keepalive=60)
            except OSError as e:
                raise OllamaMqttError(f"MQTT 连接失败（broker 未运行？）：{e}")
            c.loop_start()
            # 等订阅真正生效再发（原先固定 sleep 0.8s）。最多等 3s，超时继续发。
            if not subscribed.wait(3.0):
                log.warning("[ollama] MQTT 订阅生效等待超时（3s），继续发布")
            if result["connect_error"]:
                raise OllamaMqttError(result["connect_error"])
            c.publish(P4_CMD_TOPIC, json.dumps(payload, ensure_ascii=False), qos=1)
            deadline = time.time() + timeout
            while time.time() < deadline and result["ack"] is None:
                if self._is_stopped():
                    break
                time.sleep(0.1)
        finally:
            try:
                c.loop_stop()
                c.disconnect()
            except Exception:  # noqa: BLE001
                pass
        return result["ack"]

    def _result(self, ok, text, session_id, t0, tools, events,
                stopped=False, timed_out=False, is_error=False,
                usage_footer=""):
        return {
            "ok": ok,
            "text": text,
            "session_id": session_id,
            "init_session_id": session_id,
            "is_error": is_error,
            "subtype": "success" if ok else "error",
            "denials": [],
            "usage_footer": usage_footer,
            "timed_out": timed_out,
            "stopped": stopped,
            "rc": 0,
            "duration": round(time.time() - t0, 1),
            "tools": tools,
            "events": events,
            "raw_path": None,
            "stream_failed": False,
        }
