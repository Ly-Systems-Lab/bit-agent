# -*- coding: utf-8 -*-
"""Ollama 本地 AI 运行器（本地主线：聊天 + MQTT 设备控制）。

v2 起，工具循环 / 历史 / MQTT / 停止 / 超时 / footer 全部抽到
`core/harness_edge.py`（`EdgeRunner`），这里只保留 Ollama 协议相关：
  · `POST {base_url}/api/chat`（`stream: False`，标准库 http.client，零额外依赖）
  · 非思考模式兜底：`think:false` + 最后一条 user 消息尾部 `/no_think`
    （只加在请求副本里，不进历史）；仍输出触顶且没有工具调用/最终答案时
    收紧提示重试一次，两次都截断就如实报错，不把半截思考当答案发出去；
  · `_usage_footer` 的 `prompt_eval_count + eval_count` 来自 Ollama 响应。

对外接口与 v1 完全一致（`OllamaRunner` / `SYSTEM_PROMPT` / `TOOLS` /
`OllamaMqttError` / `_clean_answer` / `_msg_tokens`），Pi v1 侧行为不变。
"""

import json
import urllib.parse

from common import log
from core.harness_caps import HarnessCaps  # noqa: F401  （老调用/测试可能间接依赖）
from core.harness_edge import (  # noqa: F401
    DEVICE_TOOL, DEVICE_TOPICS, EdgeMqttError, EdgeRunner, MAX_SESSIONS,
    P4_ACK_TOPIC, P4_CMD_TOPIC, P4_TOOL,
    SYSTEM_PROMPT, TOOLS, _clean_answer, _est_tokens, _msg_tokens,
)

# 兼容旧名：测试与调用方 import 的是 OllamaMqttError。
OllamaMqttError = EdgeMqttError


class OllamaRunner(EdgeRunner):
    """Ollama 本地 AI 的 Runner 适配器。

    桥每次任务都会 `clone()` 出一份新实例；**会话历史**放在所有 clone 共享的
    `shared["histories"]` 里，按 `session_id` 索引（见 `harness_edge.py`）。
    `session_id` 为空时 `run()` 会现生成一个并随结果返回，桥会把它落库
    （`store.save_session`）—— 下一轮带回来的就是同一个 id。
    """

    name = "ollama"
    label = "本地 AI (Ollama)"
    model_hint = "本地 AI 的模型请改 `.env` 的 `CC_OLLAMA_MODEL` 后重启桥。"
    trunc_label = "本地模型"

    def __init__(self, model="qwen3:4b", base_url="http://127.0.0.1:11434",
                 mqtt_host="127.0.0.1", mqtt_port=1883,
                 num_ctx=8192, num_predict=512, timeout=600,
                 mqtt_ack_timeout=30, shared=None, summary=False,
                 persona_fn=None, tools=None, memory_fn=None, remember_fn=None,
                 web_fn=None, rag_fn=None, vision_fn=None,
                 hard_rules=None,
                 mqtt_user="", mqtt_password="",
                 mqtt_ca="", mqtt_cert="", mqtt_key=""):
        super().__init__(
            model=model, mqtt_host=mqtt_host, mqtt_port=mqtt_port,
            num_ctx=num_ctx, num_predict=num_predict, timeout=timeout,
            mqtt_ack_timeout=mqtt_ack_timeout, shared=shared, tools=tools,
            summary=summary, persona_fn=persona_fn, memory_fn=memory_fn,
            remember_fn=remember_fn, web_fn=web_fn, rag_fn=rag_fn,
            vision_fn=vision_fn, hard_rules=hard_rules,
            mqtt_user=mqtt_user, mqtt_password=mqtt_password,
            mqtt_ca=mqtt_ca, mqtt_cert=mqtt_cert, mqtt_key=mqtt_key)
        self.base_url = base_url.rstrip("/")

    def clone(self):
        return OllamaRunner(
            model=self.model, base_url=self.base_url,
            mqtt_host=self.mqtt_host, mqtt_port=self.mqtt_port,
            num_ctx=self.num_ctx, num_predict=self.num_predict,
            timeout=self.timeout, mqtt_ack_timeout=self.mqtt_ack_timeout,
            shared=self._shared, summary=self.summary_enabled,
            persona_fn=self._persona_fn, tools=self.tools,
            memory_fn=self._memory_fn, remember_fn=self._remember_fn,
            web_fn=self._web_fn, rag_fn=self._rag_fn,
            vision_fn=self._vision_fn,
            hard_rules=(self.hard_rules if self._dynamic_rules else None),
            mqtt_user=self.mqtt_user, mqtt_password=self.mqtt_password,
            mqtt_ca=self.mqtt_ca, mqtt_cert=self.mqtt_cert,
            mqtt_key=self.mqtt_key)

    def live_model(self):
        return self.model or "(Ollama 默认)"

    # —— 消息格式 ——

    def _build_messages(self, history, retry=False, summary="",
                        device_retry=False, remember_retry=False,
                        vision_retry=False):
        """组装发给 Ollama 的 messages（**副本**，不改历史）。

        · 最后一条 user 消息尾部附 Qwen3 软开关 `/no_think`（模型层非思考模式；
          `think:false` 之外多一道保险；只加在请求副本里，不进历史）。
        · `retry=True` 时在系统提示后追加一句收紧指令（截断重试那一轮）；
          `device_retry=True` / `remember_retry=True` / `vision_retry=True`
          时追加对应的强制重试提示。
        · `summary` 非空时把它附在 system prompt 尾部（滚动摘要）。
        · 长期记忆：按最后一条 user 消息做关键词 top-k 检索后附在 system prompt。
        """
        memory = self._memory_text_for(history)
        msgs = [{"role": "system",
                 "content": self._system_prompt_for(
                     retry, summary, memory=memory,
                     device_retry=device_retry,
                     remember_retry=remember_retry,
                     vision_retry=vision_retry)}]
        for m in history:
            role = m.get("role")
            if role == "assistant":
                entry = {"role": "assistant", "content": m.get("content") or ""}
                tcs = m.get("tool_calls")
                if tcs:
                    norm = []
                    for tc in tcs:
                        fn = tc.get("function") or {}
                        args = fn.get("arguments")
                        if isinstance(args, str):
                            try:
                                args = json.loads(args)
                            except Exception:      # noqa: BLE001
                                args = {}
                        norm.append({"function": {
                            "name": fn.get("name", ""),
                            "arguments": args if isinstance(args, dict) else {},
                        }})
                    entry["tool_calls"] = norm
                msgs.append(entry)
            elif role == "tool":
                msgs.append({"role": "tool", "content": m.get("content") or ""})
            else:
                msgs.append({"role": role,
                             "content": m.get("content") or ""})
        note = self._memory_user_note(memory)
        retry_note = (self._remember_retry_user_note(remember_retry)
                      + self._vision_retry_user_note(vision_retry))
        for i in range(len(msgs) - 1, -1, -1):
            if msgs[i].get("role") == "user" and isinstance(msgs[i].get("content"), str):
                if note:
                    msgs[i]["content"] = msgs[i]["content"] + note
                if retry_note:
                    msgs[i]["content"] = msgs[i]["content"] + retry_note
                if "/no_think" not in msgs[i]["content"]:
                    msgs[i]["content"] = msgs[i]["content"] + "\n/no_think"
                break
        return msgs

    # —— HTTP ——

    def _new_conn(self):
        """按 base_url 建一个 http.client 连接对象（还没 connect）。"""
        import http.client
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

    def _chat(self, messages, tools=None):
        """一次原生 /api/chat 调用（`stream: False`，跑在辅助线程里）。

        `tools=None` ⇒ 用默认 `self.tools`；传 `[]` ⇒ 无工具（摘要请求用）。
        返回 `(message_dict, error_text, timed_out, stopped, usage)`。
        `usage` 来自响应顶层：`{"prompt_eval_count": N, "eval_count": M}`。
        """
        use_tools = self.tools if tools is None else tools
        body = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "think": False,
            "options": {"num_ctx": self.num_ctx, "num_predict": self.num_predict},
        }
        if use_tools:
            body["tools"] = use_tools
        payload = json.dumps(body).encode("utf-8")
        kind, a, b = self._http_exchange(
            payload, {"Content-Type": "application/json"})

        if kind == "stopped":
            return {}, "", False, True, {}
        if kind == "timeout":
            return {}, f"本地 AI 超时（{self.timeout}s）", True, False, {}
        if kind == "http":
            return {}, f"本地 AI 请求失败：HTTP {a} {b}".strip(), False, False, {}
        if kind == "err":
            return {}, f"本地 AI 请求失败：{b}", False, False, {}

        try:
            data = json.loads(a.decode("utf-8"))
        except Exception as e:                     # noqa: BLE001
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
