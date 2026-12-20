# -*- coding: utf-8 -*-
"""OpenAiRunner（v2 云端副线 / OpenAI 兼容）离线单测：**不联网、不连 broker**。

覆盖：
  1. 请求线格式：路径 / Bearer / model / tools / max_tokens / 无 `/no_think`
  2. 响应解析：content / reasoning_content 丢弃 / `<think>` 剥离 / usage footer
  3. 工具链两轮：tool_calls arguments 字符串 → 规范 dict；tool_call_id 配对
  4. 跨 harness 会话连续性（Ollama ⇄ OpenAI 共用一份历史）
  5. 错误映射：401 / 429 / 404 / 400 / 缺 key / 缺 base_url / 超时 / `/stop`
  6. 截断重试与两次截断如实报错
  7. 工具参数带 ```json 围栏也能解析
  8. 真实 `_new_conn()` 的路径拼接（不发起连接）

用法： python -X utf8 tools/test_openai_harness.py
"""

import json
import os
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "app"))

from core import context_footer  # noqa: E402
from core.harness_edge import SYSTEM_PROMPT, new_shared  # noqa: E402
from core.harness_ollama import OllamaRunner  # noqa: E402
from core.harness_openai import OpenAiRunner  # noqa: E402

FAIL = []


def check(name, cond, extra=""):
    print(f"  {'✅' if cond else '❌'} {name}" + (f"  {extra}" if extra else ""))
    if not cond:
        FAIL.append(name)


class FakeAiConn:
    """假 http.client 连接：记录请求，返回固定响应；`block=True` 模拟在途生成。"""

    def __init__(self, body=None, status=200, block=False, capture=None):
        if isinstance(body, (bytes, bytearray)):
            self.body = bytes(body)
        elif body is not None:
            self.body = json.dumps(body).encode("utf-8")
        else:
            self.body = b""
        self.status = status
        self.block = block
        self.closed = threading.Event()
        self.sock = None
        self.capture = capture if capture is not None else []
        self.method = ""
        self.path = ""
        self.req_body = None
        self.req_headers = {}

    def connect(self):
        pass

    def request(self, method, path, body=None, headers=None):
        self.method = method
        self.path = path
        self.req_headers = dict(headers or {})
        try:
            self.req_body = json.loads(body.decode("utf-8")) if body else None
        except Exception:                          # noqa: BLE001
            self.req_body = body
        self.capture.append({"method": method, "path": path,
                             "body": self.req_body, "headers": self.req_headers})

    def getresponse(self):
        if self.block:
            self.closed.wait(timeout=10)
            raise OSError("connection closed by abort")
        return self

    def read(self):
        return self.body

    def close(self):
        self.closed.set()


def ok_body(text, p_tok=100, c_tok=20, tool_calls=None, finish="stop",
            reasoning=None, content_list=False):
    msg = {"role": "assistant",
           "content": ([{"type": "text", "text": text}] if content_list else text)}
    if reasoning is not None:
        msg["reasoning_content"] = reasoning
    if tool_calls is not None:
        msg["tool_calls"] = tool_calls
    return {"choices": [{"message": msg, "finish_reason": finish}],
            "usage": {"prompt_tokens": p_tok, "completion_tokens": c_tok,
                      "total_tokens": p_tok + c_tok}}


def set_conns(r, conns, path="/v1/chat/completions"):
    state = {"i": 0}

    def _new_conn():
        i = min(state["i"], len(conns) - 1)
        state["i"] += 1
        return conns[i], path

    r._new_conn = _new_conn


def make_runner(**kw):
    args = dict(model="deepseek-chat", base_url="https://api.deepseek.com/v1",
                api_key="sk-secret-1234", api_key_env_name="CC_CLOUD_API_KEY",
                num_ctx=32768, num_predict=1024, timeout=30)
    args.update(kw)
    return OpenAiRunner(**args)


def test_wire_format():
    print("\n== 请求线格式 ==")
    cap = []
    r = make_runner()
    set_conns(r, [FakeAiConn(ok_body("你好", p_tok=110, c_tok=12), capture=cap)])
    res = r.run("你好", None, ".")
    check("ok=True 且文本正确", res["ok"] is True and res["text"] == "你好")
    check("session_id 以 openai- 开头",
          res["session_id"].startswith("openai-"), str(res["session_id"]))
    req = cap[0]
    check("POST /v1/chat/completions",
          req["method"] == "POST" and req["path"] == "/v1/chat/completions",
          req["path"])
    check("Authorization: Bearer <key>",
          req["headers"].get("Authorization") == "Bearer sk-secret-1234")
    check("Content-Type json", req["headers"].get("Content-Type") == "application/json")
    body = req["body"]
    check("model / stream=False / max_tokens=num_predict",
          body["model"] == "deepseek-chat" and body["stream"] is False
          and body["max_tokens"] == 1024)
    check("带 tools 且是 device_control",
          body.get("tools")
          and body["tools"][0]["function"]["name"] == "device_control")
    check("system prompt 是共用提示词",
          body["messages"][0]["role"] == "system"
          and body["messages"][0]["content"] == SYSTEM_PROMPT)
    check("不发送 /no_think（Qwen 本地专属）",
          "/no_think" not in json.dumps(body, ensure_ascii=False))
    check("context_usage 分母是档案窗口 32768",
          res.get("context_usage") == {"used": 122, "size": 32768},
          repr(res.get("context_usage")))
    footer, _ = context_footer.resolve_footer(res, show=True)
    check("内核渲染 📊 上下文且分母 32.8k",
          "📊 上下文" in footer and "32.8k" in footer, repr(footer))
    # 真实 _new_conn 的路径拼接（创建对象不发起连接）
    conn, path = make_runner(base_url="https://api.deepseek.com/v1/")._new_conn()
    check("_new_conn 路径拼接 /v1/chat/completions",
          path == "/v1/chat/completions" and conn.port == 443, f"{path} {conn.port}")
    try:
        conn.close()
    except Exception:                              # noqa: BLE001
        pass


def test_reasoning_and_content_list():
    print("\n== reasoning_content 丢弃 / <think> 剥离 / content 列表 ==")
    r = make_runner()
    set_conns(r, [FakeAiConn(ok_body(
        "<think>内部推理</think>最终回答", reasoning="隐藏思考"))])
    res = r.run("你好", None, ".")
    check("文本剥掉 <think> 只留最终回答", res["text"] == "最终回答", res["text"])
    check("reasoning_content 不混进回答",
          "隐藏思考" not in res["text"] and "内部推理" not in res["text"])
    hist = r._histories_get(res["session_id"])
    check("历史里也没有思考内容",
          all("隐藏思考" not in json.dumps(m, ensure_ascii=False) for m in hist))

    r2 = make_runner()
    set_conns(r2, [FakeAiConn(ok_body("分段回答", content_list=True))])
    res2 = r2.run("你好", None, ".")
    check("content 为列表时拼接文本", res2["text"] == "分段回答", res2["text"])


def test_tool_roundtrip():
    print("\n== 工具链：tool_calls ↔ tool_call_id，arguments 字符串化 ==")
    cap = []
    r = make_runner()
    tc = [{"id": "call_abc", "type": "function",
           "function": {"name": "device_control",
                        "arguments": "{\"device\": \"p4\", \"cmd\": \"music\"}"}}]
    set_conns(r, [
        FakeAiConn(ok_body("", tool_calls=tc, finish="tool_calls",
                           p_tok=200, c_tok=10), capture=cap),
        FakeAiConn(ok_body("音乐已开始播放", p_tok=260, c_tok=8), capture=cap),
    ])
    acked = []

    def fake_mqtt(payload, timeout=None, device="p4"):
        acked.append(payload)
        return {"ok": True, "id": payload["id"], "cmd": payload["cmd"]}

    r._mqtt_publish_ack = fake_mqtt
    res = r.run("播放音乐", None, ".")
    check("两次请求", len(cap) == 2)
    check("执行了 device_control p4 music",
          len(acked) == 1 and acked[0]["cmd"] == "music" and "arg" not in acked[0])
    check("最终文本是模型汇报", res["text"] == "音乐已开始播放")
    check("tools=1", res["tools"] == 1)
    msgs2 = cap[1]["body"]["messages"]
    roles2 = [m["role"] for m in msgs2]
    check("第二轮 messages 含 tool 角色", roles2 == ["system", "user", "assistant", "tool"],
          str(roles2))
    asst = msgs2[2]
    check("assistant tool_calls 带 id/type 且 arguments 是字符串",
          asst["tool_calls"][0]["id"] == "call_abc"
          and asst["tool_calls"][0]["type"] == "function"
          and isinstance(asst["tool_calls"][0]["function"]["arguments"], str)
          and json.loads(asst["tool_calls"][0]["function"]["arguments"])
          == {"device": "p4", "cmd": "music"})
    tool_msg = msgs2[3]
    check("tool 回执带匹配的 tool_call_id",
          tool_msg["tool_call_id"] == "call_abc"
          and json.loads(tool_msg["content"]).get("ok") is True)
    check("context_usage 取最后一次 usage（268 / 32768）",
          res.get("context_usage") == {"used": 268, "size": 32768},
          repr(res.get("context_usage")))
    footer, _ = context_footer.resolve_footer(res, show=True)
    check("渲染 0.8%", "0.8%" in footer, repr(footer))
    hist = r._histories_get(res["session_id"])
    a_hist = [m for m in hist if m.get("role") == "assistant" and m.get("tool_calls")]
    check("规范历史里 arguments 存成 dict",
          a_hist and isinstance(a_hist[0]["tool_calls"][0]["function"]["arguments"], dict))


def test_fence_args():
    print("\n== 工具参数带 ```json 围栏也能解析 ==")
    r = make_runner()
    tc = [{"id": "call_f", "type": "function",
           "function": {"name": "device_control",
                        "arguments": "```json\n{\"device\": \"p4\", \"cmd\": \"music\", \"arg\": \"close\"}\n```"}}]
    set_conns(r, [FakeAiConn(ok_body("", tool_calls=tc, finish="tool_calls")),
                  FakeAiConn(ok_body("已关闭音乐"))])
    acked = []
    r._mqtt_publish_ack = lambda payload, timeout=None, device="p4": (
        acked.append(payload) or {"ok": True, "id": payload["id"]})
    res = r.run("停止音乐", None, ".")
    check("围栏参数被解析并执行",
          len(acked) == 1 and acked[0]["cmd"] == "music"
          and acked[0].get("arg") == "close", str(acked))
    check("给出最终汇报", res["text"] == "已关闭音乐")


def test_cross_harness_history():
    print("\n== 跨 harness 会话连续性（Ollama ⇄ OpenAI 共用历史）==")
    shared = new_shared()
    seen_ol = []
    r_ol = OllamaRunner(shared=shared, num_ctx=8192, num_predict=512)
    fake = [({"role": "assistant", "content": "本地答"},
             "", False, False, {"prompt_eval_count": 10, "eval_count": 5})]

    def _fake_chat(messages):
        seen_ol.append(messages)
        return fake[0]

    r_ol._chat = _fake_chat
    res1 = r_ol.run("你好", None, ".")
    sid = res1["session_id"]

    cap = []
    r_oa = make_runner(shared=shared)
    set_conns(r_oa, [FakeAiConn(ok_body("云端答", p_tok=50, c_tok=5), capture=cap)])
    res2 = r_oa.run("继续聊", sid, ".")
    msgs = cap[0]["body"]["messages"]
    check("云端请求带上了本地那轮历史",
          [m["role"] for m in msgs] == ["system", "user", "assistant", "user"]
          and msgs[1]["content"] == "你好" and msgs[2]["content"] == "本地答",
          str([m["role"] for m in msgs]))
    check("云端请求不带 /no_think",
          "/no_think" not in json.dumps(msgs, ensure_ascii=False))
    check("session_id 保持同一个", res2["session_id"] == sid)

    # 再切回本地：OpenAI 那轮也进了历史，且 Ollama 消息里没有 tool_call_id 等字段
    seen_ol.clear()
    r_ol2 = OllamaRunner(shared=shared, num_ctx=8192, num_predict=512)
    fake2 = [({"role": "assistant", "content": "本地再答"},
              "", False, False, {"prompt_eval_count": 30, "eval_count": 5})]
    r_ol2._chat = lambda messages: (seen_ol.append(messages), fake2[0])[1]
    r_ol2.run("第三句", sid, ".")
    msgs3 = seen_ol[0]
    check("切回本地仍记得云端那轮",
          [m["role"] for m in msgs3] ==
          ["system", "user", "assistant", "user", "assistant", "user"]
          and any(m.get("content") == "云端答" for m in msgs3),
          str([m["role"] for m in msgs3]))
    check("Ollama 消息不带 tool_call_id 等 OpenAI 专属字段",
          all("tool_call_id" not in m and "id" not in m for m in msgs3))


def test_errors():
    print("\n== 错误映射 / 缺配置 / 超时 / /stop ==")
    cases = [
        (401, b'{"error":{"message":"invalid api key"}}', "鉴权失败", "HTTP 401"),
        (429, b'{"error":{"message":"rate limited"}}', "限流", "HTTP 429"),
        (404, b'{"error":{"message":"model not exist"}}', "接口或模型不存在", "HTTP 404"),
        (400, b'{"error":{"message":"tools not supported"}}', "请求被拒绝", "function calling"),
        (500, b'upstream exploded', "服务端错误", "HTTP 500"),
    ]
    for status, body, kw, http_kw in cases:
        r = make_runner()
        set_conns(r, [FakeAiConn(body, status=status)])
        res = r.run("你好", None, ".")
        check(f"HTTP {status} → is_error + {kw}",
              res["is_error"] is True and kw in res["text"]
              and http_kw in res["text"] and "sk-secret-1234" not in res["text"],
              res["text"][:100])

    r = make_runner(api_key="")
    set_conns(r, [FakeAiConn(ok_body("x"))])
    res = r.run("你好", None, ".")
    check("缺 API Key ⇒ 点出环境变量名",
          res["is_error"] is True and "缺少 API Key" in res["text"]
          and "CC_CLOUD_API_KEY" in res["text"], res["text"])

    r = make_runner(base_url="")
    res = r.run("你好", None, ".")
    check("缺 base_url 报错", res["is_error"] is True and "base_url" in res["text"])

    r = make_runner(model="")
    res = r.run("你好", None, ".")
    check("缺模型名报错", res["is_error"] is True and "模型名" in res["text"])

    r = make_runner()
    set_conns(r, [FakeAiConn({"error": {"message": "quota exhausted"}})])
    res = r.run("你好", None, ".")
    check("200 但带 error 没有 choices ⇒ 报错",
          res["is_error"] is True and "quota exhausted" in res["text"], res["text"])

    r = make_runner(timeout=1)
    set_conns(r, [FakeAiConn(block=True)])
    t0 = time.time()
    res = r.run("你好", None, ".")
    check("超时判成 timed_out=True 且文案带超时",
          res["timed_out"] is True and res["ok"] is False and "超时" in res["text"],
          f"{time.time() - t0:.1f}s")

    r2 = make_runner(timeout=30)
    set_conns(r2, [FakeAiConn(block=True)])
    box = {}

    def _go():
        box["res"] = r2.run("比较长的一段生成", None, ".")

    th = threading.Thread(target=_go)
    th.start()
    time.sleep(0.3)
    killed = r2.kill_current()
    th.join(timeout=3)
    res2 = box.get("res") or {}
    check("kill_current 报告在跑", killed is True)
    check("/stop 后很快收口为 stopped",
          res2.get("stopped") is True and res2.get("is_error") is False,
          str(res2.get("text")))


def test_truncation_retry():
    print("\n== 截断重试：finish_reason=length ==")
    cap = []
    r = make_runner()
    set_conns(r, [
        FakeAiConn(ok_body("半截思考", finish="length", p_tok=100, c_tok=1024),
                   capture=cap),
        FakeAiConn(ok_body("好的", p_tok=320, c_tok=8), capture=cap),
    ])
    res = r.run("播放音乐", None, ".")
    check("截断后重试了一次", len(cap) == 2)
    check("重试带【重试】提示",
          "【重试】" in cap[1]["body"]["messages"][0]["content"])
    check("重试结果正常", res["ok"] is True and res["text"] == "好的")
    hist = r._histories_get(res["session_id"])
    check("历史没存半截回答",
          all("半截思考" not in (m.get("content") or "") for m in hist))

    r3 = make_runner()
    set_conns(r3, [
        FakeAiConn(ok_body("半截一", finish="length")),
        FakeAiConn(ok_body("半截二", finish="length")),
    ])
    res3 = r3.run("播放音乐", None, ".")
    check("两次截断 ⇒ is_error 且说「云端模型」截断",
          res3["is_error"] is True and "截断" in res3["text"]
          and "云端模型" in res3["text"] and "半截" not in res3["text"],
          res3["text"])


def main():
    test_wire_format()
    test_reasoning_and_content_list()
    test_tool_roundtrip()
    test_fence_args()
    test_cross_harness_history()
    test_errors()
    test_truncation_retry()
    print()
    if FAIL:
        print("❌ 失败 %d 项：" % len(FAIL))
        for n in FAIL:
            print("  - " + n)
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
