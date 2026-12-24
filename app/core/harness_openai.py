# -*- coding: utf-8 -*-
"""OpenAI 兼容的云端 AI 运行器（v2 副线：便宜的 / 免费的云 API）。

**只做一个协议适配器**：绝大多数云服务商都提供 OpenAI 兼容的
`/v1/chat/completions`（DeepSeek、通义/百炼兼容模式、智谱 GLM、Kimi、
SiliconFlow、OpenRouter、Groq、Gemini 兼容端点、GitHub Models 等），
靠 `base_url + api_key + model` 三件套覆盖，不写厂商专属代码。

传输走标准库 `http.client`（HTTPS），**零新依赖**，并沿用 `EdgeRunner`
的全部骨架：会话历史（与本地共享）、工具循环、`/stop` 关连接打断、超时、
上下文 footer、截断重试。

与本地 Ollama 协议的差异（都在这里吸收掉）：
  · 请求是 `POST {base_url}/chat/completions`，带 `Authorization: Bearer`；
    `max_tokens` 对应本地的 `num_predict`；不发送 `/no_think`（Qwen 本地专属）；
  · assistant 的 `tool_calls` 要带 `id` / `type`，`arguments` 是 **JSON 字符串**；
    tool 回执要带 `tool_call_id` —— 历史里没有 id 时按顺序补确定性 id；
  · `reasoning_content` 一律丢弃（不混进正文）；正文里的 `<think>` 由基类剥掉；
  · 错误映射成中文可懂的回执（鉴权失败 / 限流 429 / 模型或接口不存在 / 5xx /
    超时 / 网络错误），日志与回执里不出现 API Key。

⚠️ 准入：云端模型需要支持 **function calling**（`tools` 参数），否则设备控制
不可用 —— 文档与 `/model` 探测都要求选支持的模型。
"""

import http.client
import json
import urllib.parse

from common import log
from core.harness_edge import EdgeRunner


def normalize_base_url(base_url):
    """把 `base_url` 规范化：去尾斜杠；缺协议时本地补 http、其余补 https。"""
    base = (base_url or "").strip().rstrip("/")
    if not base:
        return ""
    if "://" not in base:
        host = base.split("/", 1)[0].split(":", 1)[0].lower()
        scheme = "http" if host in ("127.0.0.1", "localhost", "::1") else "https"
        base = f"{scheme}://{base}"
    return base


def describe_http_error(status, body, prefix="云端 AI"):
    """把 HTTP 状态码 + 响应体翻成一句可懂的话（不夹带任何密钥）。"""
    snippet = (body or "").strip().replace("\n", " ")[:300]
    if status in (401, 403):
        head = "鉴权失败（检查 API Key）"
    elif status == 429:
        head = "限流 / 配额用尽，稍后再试"
    elif status == 404:
        head = "接口或模型不存在（检查 base_url 与模型名）"
    elif status == 400:
        head = "请求被拒绝（模型可能不支持 tools/function calling）"
    elif status >= 500:
        head = "服务端错误"
    else:
        head = "请求失败"
    text = f"{prefix} {head}：HTTP {status}"
    if snippet:
        text += f" {snippet}"
    return text


def _redact(text, secret):
    if secret and text and len(secret) >= 4 and secret in text:
        return text.replace(secret, "***")
    return text


def _content_to_text(content):
    """OpenAI 的 content 可能是 str / None / 多段列表，统一取文本。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for p in content:
            if isinstance(p, str):
                parts.append(p)
            elif isinstance(p, dict) and isinstance(p.get("text"), str):
                parts.append(p["text"])
        return "".join(parts)
    return ""


def _try_parse_args(raw):
    """解析 tool_calls.function.arguments（JSON 字符串）。

    有些模型会在 JSON 外面包 ```json 围栏或加一句说明 —— 剥一次围栏再试。
    仍解析不了就返回 `{}` 并留日志（由工具参数校验给出明确错误）。
    """
    s = (raw or "").strip()
    if not s:
        return {}
    try:
        v = json.loads(s)
        return v if isinstance(v, dict) else {}
    except Exception:                              # noqa: BLE001
        pass
    t = s
    if t.startswith("```"):
        t = t.split("\n", 1)[-1] if "\n" in t else t
        if t.endswith("```"):
            t = t[:-3]
        t = t.strip()
        if t.startswith("json"):
            t = t[4:].strip()
    i, j = t.find("{"), t.rfind("}")
    if 0 <= i < j:
        try:
            v = json.loads(t[i:j + 1])
            return v if isinstance(v, dict) else {}
        except Exception:                          # noqa: BLE001
            pass
    log.warning("[openai] 工具参数不是合法 JSON，按空参数处理：%.120r", raw)
    return {}


class OpenAiRunner(EdgeRunner):
    """OpenAI 兼容 API 的 Runner 适配器（云端副线）。"""

    name = "openai"
    label = "云端 AI (OpenAI 兼容)"
    model_hint = "云端 AI 的模型请用 `/model` 切换，或改 `.env` 的 `CC_CLOUD_*` 后重启桥。"
    trunc_label = "云端模型"

    def __init__(self, model="", base_url="", api_key="", api_key_env_name="",
                 mqtt_host="127.0.0.1", mqtt_port=1883,
                 num_ctx=32768, num_predict=1024, timeout=600,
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
        self.base_url = normalize_base_url(base_url)
        self.api_key = api_key or ""
        self.api_key_env_name = api_key_env_name or "CC_CLOUD_API_KEY"

    def clone(self):
        return OpenAiRunner(
            model=self.model, base_url=self.base_url, api_key=self.api_key,
            api_key_env_name=self.api_key_env_name,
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
        return self.model or "(未配置模型)"

    # —— 消息格式 ——

    def _build_messages(self, history, retry=False, summary="",
                        device_retry=False, remember_retry=False,
                        vision_retry=False):
        """把规范历史编成 OpenAI chat/completions 的 messages（副本）。"""
        memory = self._memory_text_for(history)
        msgs = [{"role": "system",
                 "content": self._system_prompt_for(
                     retry, summary, memory=memory,
                     device_retry=device_retry,
                     remember_retry=remember_retry,
                     vision_retry=vision_retry)}]
        pending_ids = []
        seq = 0
        orphan = 0
        for m in history:
            role = m.get("role")
            if role == "system":
                continue                        # 系统提示由上面统一生成
            if role == "assistant":
                content = m.get("content") or ""
                tcs = m.get("tool_calls") or []
                if not tcs:
                    msgs.append({"role": "assistant", "content": content})
                    continue
                out_tcs = []
                pending_ids = []
                for tc in tcs:
                    fn = tc.get("function") or {}
                    name = fn.get("name", "")
                    args = fn.get("arguments")
                    if isinstance(args, str):
                        args_str = args
                    else:
                        args_str = json.dumps(
                            args if args is not None else {}, ensure_ascii=False)
                    cid = tc.get("id") or f"call_{seq}_{len(out_tcs)}"
                    out_tcs.append({
                        "id": cid,
                        "type": "function",
                        "function": {"name": name, "arguments": args_str},
                    })
                    pending_ids.append(cid)
                seq += 1
                entry = {"role": "assistant", "tool_calls": out_tcs}
                if content:
                    entry["content"] = content
                msgs.append(entry)
            elif role == "tool":
                if pending_ids:
                    tid = pending_ids.pop(0)
                elif m.get("tool_call_id"):
                    tid = m["tool_call_id"]
                else:
                    tid = f"call_orphan_{orphan}"
                    orphan += 1
                msgs.append({
                    "role": "tool",
                    "tool_call_id": tid,
                    "content": m.get("content") or "",
                })
            else:
                msgs.append({"role": role, "content": m.get("content") or ""})
        note = self._memory_user_note(memory)
        retry_note = (self._remember_retry_user_note(remember_retry)
                      + self._vision_retry_user_note(vision_retry))
        if note or retry_note:
            for i in range(len(msgs) - 1, -1, -1):
                if (msgs[i].get("role") == "user"
                        and isinstance(msgs[i].get("content"), str)):
                    if note:
                        msgs[i]["content"] = msgs[i]["content"] + note
                    if retry_note:
                        msgs[i]["content"] = msgs[i]["content"] + retry_note
                    break
        return msgs

    # —— HTTP ——

    def _new_conn(self):
        base = normalize_base_url(self.base_url)
        u = urllib.parse.urlsplit(base)
        scheme = (u.scheme or "https").lower()
        host = u.hostname or ""
        port = u.port or (443 if scheme == "https" else 80)
        path = (u.path or "").rstrip("/") + "/chat/completions"
        cls = (http.client.HTTPSConnection if scheme == "https"
               else http.client.HTTPConnection)
        conn = cls(host, port, timeout=min(max(1, int(self.timeout)), 10))
        return conn, path

    def _chat(self, messages, tools=None):
        """一次 `/chat/completions` 调用（`stream: False`，跑在辅助线程里）。

        `tools=None` ⇒ 用默认 `self.tools`；传 `[]` ⇒ 无工具（摘要请求用）。
        """
        if not self.base_url:
            return {}, "云端 AI 未配置 base_url（`.env` 的 `CC_CLOUD_BASE_URL`）", \
                False, False, {}
        if not self.model:
            return {}, "云端 AI 未配置模型名（`.env` 的 `CC_CLOUD_MODEL`）", \
                False, False, {}
        if not self.api_key:
            return {}, (f"云端 AI 缺少 API Key：请设置环境变量 "
                        f"`{self.api_key_env_name}`"), False, False, {}

        body = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "max_tokens": self.num_predict,
        }
        use_tools = self.tools if tools is None else tools
        if use_tools:
            body["tools"] = use_tools
        payload = json.dumps(body).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Authorization": "Bearer " + self.api_key,
        }
        kind, a, b = self._http_exchange(payload, headers)

        if kind == "stopped":
            return {}, "", False, True, {}
        if kind == "timeout":
            return {}, f"云端 AI 超时（{self.timeout}s）", True, False, {}
        if kind == "http":
            return {}, _redact(describe_http_error(a, b, "云端 AI"),
                               self.api_key), False, False, {}
        if kind == "err":
            return {}, _redact(f"云端 AI 请求失败：{b}", self.api_key), \
                False, False, {}

        try:
            data = json.loads(a.decode("utf-8"))
        except Exception as e:                     # noqa: BLE001
            return {}, _redact(f"云端 AI 返回无法解析：{e}", self.api_key), \
                False, False, {}
        if not isinstance(data, dict):
            return {}, "云端 AI 返回格式异常（顶层不是对象）", False, False, {}
        if data.get("error") and not data.get("choices"):
            err = data.get("error")
            if isinstance(err, dict):
                err = err.get("message") or json.dumps(err, ensure_ascii=False)
            return {}, _redact(f"云端 AI 返回错误：{err}", self.api_key), \
                False, False, {}

        choices = data.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            return {}, "云端 AI 返回里没有 choices", False, False, {}
        choice = choices[0]
        msg = choice.get("message") or {}
        content = _content_to_text(msg.get("content"))
        # reasoning_content 等思考字段直接丢弃 —— 不混进正文

        canon_tcs = []
        for tc in (msg.get("tool_calls") or []):
            if not isinstance(tc, dict):
                continue
            fn = tc.get("function") or {}
            raw_args = fn.get("arguments")
            args = _try_parse_args(raw_args) if isinstance(raw_args, str) \
                else (raw_args if isinstance(raw_args, dict) else {})
            entry = {"function": {"name": fn.get("name", ""), "arguments": args}}
            if tc.get("id"):
                entry["id"] = str(tc["id"])
            canon_tcs.append(entry)

        out_msg = {"role": "assistant", "content": content}
        if canon_tcs:
            out_msg["tool_calls"] = canon_tcs

        usage_raw = data.get("usage") or {}
        usage = {
            "prompt_eval_count": int(usage_raw.get("prompt_tokens") or 0),
            "eval_count": int(usage_raw.get("completion_tokens") or 0),
            "done_reason": choice.get("finish_reason") or "",
        }
        if usage["done_reason"] == "length":
            log.warning("[openai] 生成长度触顶（num_predict=%s），本轮可能截断",
                        self.num_predict)
        return out_msg, "", False, False, usage
