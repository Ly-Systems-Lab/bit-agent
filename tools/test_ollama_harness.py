"""OllamaRunner（v1 本地 AI）离线单测：**不联网、不连 broker**。

覆盖：
  1. caps()：合同模式 fail-closed
  2. 会话历史跨 clone 保留 / session_id 生成并返回（`/new` 的语义）
  3. 裁剪按整轮丢、不产生孤儿 tool 消息
  4. 工具参数校验 / MQTT 连接失败兜底
  5. 超时判定与 `/stop` 中止在途请求（关连接）
  6. 上下文用量 footer（📊 上下文 x% (used/win)）与工具链两轮
  7. `/model` 在 ollama harness 下的提示文案

用法： python -X utf8 tools/test_ollama_harness.py
"""

import json
import os
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "app"))

from core import context_footer  # noqa: E402
from core.bridge_core import CoreMixin  # noqa: E402
from core.harness_ollama import (  # noqa: E402
    OllamaMqttError, OllamaRunner, SYSTEM_PROMPT, _clean_answer, _msg_tokens)

FAIL = []


def check(name, cond, extra=""):
    print(f"  {'✅' if cond else '❌'} {name}" + (f"  {extra}" if extra else ""))
    if not cond:
        FAIL.append(name)


class FakeConn:
    """假的 http.client 连接。

    `body` 给定时返回固定 JSON；`block=True` 时 getresponse() 一直等到被
    close()（模拟"模型在生成/预填充、无字节返回"）。
    """

    def __init__(self, body=None, status=200, block=False):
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

    def connect(self):
        pass

    def request(self, *a, **k):
        pass

    def getresponse(self):
        if self.block:
            self.closed.wait(timeout=10)
            raise OSError("connection closed by abort")
        return self

    def read(self):
        return self.body

    def close(self):
        self.closed.set()


def ok_body(text, p_tok=100, e_tok=20, tool_calls=None):
    msg = {"role": "assistant", "content": text}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return {"message": msg, "done_reason": "stop",
            "prompt_eval_count": p_tok, "eval_count": e_tok}


def fake_chat_seq(responses, seen=None):
    """返回一个可挂到实例上的 `_chat` 假实现（按调用顺序吐 responses）。"""
    calls = []

    def _fake(messages):
        calls.append(messages)
        if seen is not None:
            seen.append(messages)
        i = min(len(calls) - 1, len(responses) - 1)
        return responses[i]

    return _fake


def test_caps():
    print("\n== caps()：合同模式 fail-closed ==")
    r = OllamaRunner()
    caps = r.caps(".")
    check("name=ollama", caps.name == "ollama")
    check("合同模式不可用", caps.contract_ok is False)
    check("三项理由都写了", bool(caps.why_approval and caps.why_token
                                and caps.why_action_log))


def test_history_and_session():
    print("\n== 会话历史：跨 clone 保留 / session_id 生成 ==")
    base = OllamaRunner()
    r1 = base.clone()
    seen1 = []
    r1._chat = fake_chat_seq([({"role": "assistant", "content": "第一答"},
                               "", False, False, {"prompt_eval_count": 10,
                                                  "eval_count": 5})], seen1)
    res1 = r1.run("你好", None, ".")
    sid = res1["session_id"]
    check("首轮生成 session_id 并随结果返回", bool(sid) and sid.startswith("ollama-"),
          str(sid))

    # 桥每条消息都在新的 clone 上跑
    r2 = base.clone()
    seen2 = []
    r2._chat = fake_chat_seq([({"role": "assistant", "content": "第二答"},
                               "", False, False, {"prompt_eval_count": 20,
                                                  "eval_count": 5})], seen2)
    res2 = r2.run("刚才我说了什么", sid, ".")
    msgs = seen2[0]
    roles = [m["role"] for m in msgs]
    contents = [m.get("content") for m in msgs]
    check("新 clone 带上了上一轮", roles == ["system", "user", "assistant", "user"], roles)
    check("上一轮内容在", "你好" in contents and "第一答" in contents)
    check("session_id 原样带回", res2["session_id"] == sid)

    # /new 之后：桥会传 session_id=None（store.clear_session）⇒ 全新会话
    r3 = base.clone()
    seen3 = []
    r3._chat = fake_chat_seq([({"role": "assistant", "content": "新会话答"},
                               "", False, False, {"prompt_eval_count": 10,
                                                  "eval_count": 5})], seen3)
    res3 = r3.run("新话题", None, ".")
    msgs3 = seen3[0]
    check("新会话只有 system + 本轮 user",
          [m["role"] for m in msgs3] == ["system", "user"]
          and "你好" not in json.dumps(msgs3, ensure_ascii=False))
    check("新 session_id 不同", res3["session_id"] and res3["session_id"] != sid)


def test_trim():
    print("\n== 裁剪：按整轮丢，不产生孤儿 tool、最后一轮保留 ==")
    r = OllamaRunner(num_ctx=1500, num_predict=200)
    hist = []
    for _ in range(4):
        hist.append({"role": "user", "content": "问" * 250})
        hist.append({"role": "assistant", "content": "",
                     "tool_calls": [{"function": {"name": "device_control",
                                                  "arguments": {"device": "p4",
                                                                "cmd": "music"}}}]})
        hist.append({"role": "tool", "content": '{"ok": true}'})
        hist.append({"role": "assistant", "content": "答" * 100})
    last = {"role": "user", "content": "最后一句"}
    hist.append(last)
    r._trim_history(hist)
    check("最后一轮保留", hist[-1] is last)
    check("确实裁掉了旧轮", len(hist) < 17, f"剩 {len(hist)} 条")
    check("开头是 user（整轮边界）", hist[0]["role"] == "user")
    orphan = False
    for i, m in enumerate(hist):
        if m["role"] != "tool":
            continue
        prev = hist[i - 1] if i > 0 else None
        ok_prev = prev is not None and (
            (prev["role"] == "assistant" and prev.get("tool_calls"))
            or prev["role"] == "tool")
        if not ok_prev:
            orphan = True
    check("没有孤儿 tool 消息", not orphan)
    budget = max(1024, 1500 - 200 - 256)
    total = (_msg_tokens({"role": "system", "content": SYSTEM_PROMPT})
             + sum(_msg_tokens(m) for m in hist))
    check("总量压进预算（或只剩最后一轮）", total <= budget or len(hist) == 1,
          f"{total} / {budget}")


def test_tool_validation_and_mqtt():
    print("\n== 工具参数校验 / MQTT 连接失败兜底 ==")
    r = OllamaRunner()
    res = r._exec_tool("nope", {})
    check("未知工具被拒", not res["ok"] and "未知工具" in res["error"])
    res = r._exec_tool("device_control", {"device": "p4", "cmd": "spin"})
    check("未知 cmd 被拒", not res["ok"] and "未知 cmd" in res["error"])
    res = r._exec_tool("device_control",
                       {"device": "p4", "cmd": "music", "arg": "start"})
    check("未知 arg 被拒", not res["ok"] and "未知 arg" in res["error"])
    res = r._exec_tool("device_control", {"device": "nope", "cmd": "music"})
    check("未知 device 被拒", not res["ok"] and "未知 device" in res["error"])
    res = r._exec_tool("device_control",
                       {"device": "p4", "cmd": "close_all", "arg": "close"})
    check("close_all 不接受 arg",
          not res["ok"] and "不接受 arg" in res["error"])
    res = r._exec_tool("device_control",
                       {"device": "car", "cmd": "spin", "direction": "left"})
    check("direction 只允许 balance spin",
          not res["ok"] and "direction" in res["error"])
    res = r._exec_tool("device_control",
                       {"device": "balance", "cmd": "forward",
                        "direction": "left"})
    check("direction 只用于 spin",
          not res["ok"] and "只用于" in res["error"])
    res = r._exec_tool("device_control",
                       {"device": "balance", "cmd": "forward", "duration": 2})
    check("工具不暴露 duration", not res["ok"] and "duration" in res["error"])

    # 三设备命令路由 + 模糊设备指代保护
    calls = []

    def fake(payload, timeout=None, device="p4"):
        calls.append((device, dict(payload), timeout))
        return {"ok": True, "id": payload["id"], "cmd": payload["cmd"]}

    r._mqtt_publish_ack = fake
    res = r._exec_tool("device_control", {"device": "car", "cmd": "stop"})
    check("car stop 路由到 car 主题",
          res["ok"] and calls[-1][0] == "car" and calls[-1][1]["cmd"] == "stop")
    res = r._exec_tool("device_control",
                       {"device": "balance", "cmd": "forward"})
    check("balance forward 不带 duration",
          res["ok"] and calls[-1][0] == "balance"
          and calls[-1][1]["cmd"] == "forward"
          and "duration" not in calls[-1][1])
    res = r._exec_tool("device_control",
                       {"device": "balance", "cmd": "spin",
                        "direction": "right"})
    check("balance spin 带 direction=right",
          res["ok"] and calls[-1][1].get("direction") == "right")
    res = r._exec_tool("device_control",
                       {"device": "曼波小车", "cmd": "spin"})
    check("device 中文别名归一", res["ok"] and calls[-1][0] == "car")
    before = len(calls)
    r._current_user_text = "让小车停一下"
    res = r._exec_tool("device_control", {"device": "balance", "cmd": "stop"})
    check("只说「小车」⇒ 不执行、要求反问",
          not res["ok"] and "反问" in res["error"] and len(calls) == before,
          res.get("error"))
    res = r._exec_tool("device_control", {"device": "p4", "cmd": "close_all"})
    check("只说「小车」不能落到 P4",
          not res["ok"] and "不是 P4" in res["error"] and len(calls) == before)
    r._current_user_text = "让曼波小车停一下"
    res = r._exec_tool("device_control", {"device": "car", "cmd": "stop"})
    check("明确说曼波小车 ⇒ 放行", res["ok"] and len(calls) == before + 1)
    r._current_user_text = "让平衡小车报个状态"
    res = r._exec_tool("device_control",
                       {"device": "balance", "cmd": "status"})
    check("明确说平衡小车 ⇒ 放行",
          res["ok"] and calls[-1][0] == "balance")
    # P4 播放音乐却误传 arg=open ⇒ 代码兜底去掉 arg（不带 arg 才是播放）
    r._current_user_text = "帮我让平板来播放音乐吧"
    res = r._exec_tool("device_control",
                       {"device": "p4", "cmd": "music", "arg": "open"})
    check("播放意图下 arg=open 被纠正为播放（不带 arg）",
          res["ok"] and calls[-1][1]["cmd"] == "music"
          and "arg" not in calls[-1][1], str(calls[-1]))
    r._current_user_text = "帮我让p4打开音乐应用，先不播放"
    res = r._exec_tool("device_control",
                       {"device": "p4", "cmd": "music", "arg": "open"})
    check("明确只打开不播放时保留 arg=open",
          res["ok"] and calls[-1][1].get("arg") == "open", str(calls[-1]))
    r._current_user_text = "帮我关闭这个音乐吧"
    res = r._exec_tool("device_control",
                       {"device": "p4", "cmd": "music", "arg": "close"})
    check("关闭音乐保留 arg=close",
          res["ok"] and calls[-1][1].get("arg") == "close", str(calls[-1]))
    r._current_user_text = ""

    def boom(payload, timeout=None, device="p4"):
        raise OllamaMqttError("MQTT 连接失败（broker 未运行？）：refused")

    r._mqtt_publish_ack = boom
    res = r._exec_tool("device_control", {"device": "p4", "cmd": "music"})
    check("MQTT 连接失败变成工具错误（不抛穿）",
          not res["ok"] and "MQTT 连接失败" in res["error"], res.get("error"))

    # 真走 paho 的 connect 失败路径（用假 paho 模块，不连网）
    import types
    saved = {k: sys.modules.get(k)
             for k in ("paho", "paho.mqtt", "paho.mqtt.client")}
    fake_mqtt = types.ModuleType("paho.mqtt")
    fake_client_mod = types.ModuleType("paho.mqtt.client")
    used_api = []

    class _FakeClient:
        def __init__(self, *a, **k):
            used_api.append(a)

        def connect(self, host, port, keepalive=60):
            raise ConnectionRefusedError(111, "Connection refused")

    fake_client_mod.CallbackAPIVersion = types.SimpleNamespace(VERSION2=2)
    fake_client_mod.Client = _FakeClient
    fake_mqtt.client = fake_client_mod
    fake_paho = types.ModuleType("paho")
    fake_paho.mqtt = fake_mqtt
    sys.modules["paho"] = fake_paho
    sys.modules["paho.mqtt"] = fake_mqtt
    sys.modules["paho.mqtt.client"] = fake_client_mod
    try:
        r2 = OllamaRunner()
        err = ""
        try:
            r2._mqtt_publish_ack({"v": 1, "id": "x", "cmd": "music"})
        except OllamaMqttError as e:
            err = str(e)
        check("connect 失败 ⇒ OllamaMqttError", "MQTT 连接失败" in err, err)
        check("用 paho 2.x 的 CallbackAPIVersion.VERSION2", used_api == [(2,)],
              str(used_api))
        # TLS / 账号配置校验（不联网；缺项或文件不存在都要明确报错）
        probes = (
            ("TLS 缺项被拒",
             OllamaRunner(mqtt_ca="a", mqtt_cert="b", mqtt_key=""),
             "TLS 配置不完整"),
            ("账号只有用户没密码被拒",
             OllamaRunner(mqtt_host="x", mqtt_port=8883,
                          mqtt_user="agent", mqtt_password=""),
             "账号配置不完整"),
            ("TLS 文件不存在被拒",
             OllamaRunner(mqtt_host="x", mqtt_port=8883,
                          mqtt_ca="__no_ca__", mqtt_cert="__no_cert__",
                          mqtt_key="__no_key__"),
             "文件不存在"),
        )
        for label, rx, want in probes:
            got = ""
            try:
                rx._mqtt_publish_ack({"v": 1, "id": "x", "cmd": "music"})
            except OllamaMqttError as e:
                got = str(e)
            check(label, want in got, got)
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v


def test_timeout_and_stop():
    print("\n== 超时判定 / /stop 中止在途请求 ==")
    r = OllamaRunner(timeout=1)
    r._new_conn = lambda: (FakeConn(block=True), "/api/chat")
    t0 = time.time()
    res = r.run("你好", None, ".")
    dt = time.time() - t0
    check("超时判成 timed_out=True", res["timed_out"] is True and res["ok"] is False,
          f"{dt:.1f}s")
    check("超时文案带超时", "超时" in res["text"])

    r2 = OllamaRunner(timeout=30)
    r2._new_conn = lambda: (FakeConn(block=True), "/api/chat")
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
    check("/stop 后很快收口为 stopped", res2.get("stopped") is True
          and res2.get("is_error") is False, res2.get("text"))


def test_success_and_usage_footer():
    print("\n== 成功响应 / 上下文用量 footer ==")
    r = OllamaRunner()
    r._new_conn = lambda: (FakeConn(ok_body("好的", p_tok=100, e_tok=20)), "/api/chat")
    res = r.run("你好", None, ".")
    check("ok=True", res["ok"] is True and res["text"] == "好的")
    check("只上报结构化 context_usage（不自己拼文案）",
          res.get("context_usage") == {"used": 120, "size": 8192}
          and res.get("usage_footer") == "",
          repr((res.get("context_usage"), res.get("usage_footer"))))
    footer, _ = context_footer.resolve_footer(res, show=True)
    check("内核按默认模板渲染 📊 上下文",
          "📊 上下文 1.5% (0.1k/8.2k)" in footer, repr(footer))
    check("session_id 非空", bool(res["session_id"]))

    # HTTP 错误
    r1 = OllamaRunner()
    r1._new_conn = lambda: (FakeConn(b'{"error":"model not found"}', status=404),
                            "/api/chat")
    res1 = r1.run("你好", None, ".")
    check("HTTP 非 200 报错（is_error）", res1["is_error"] is True
          and "HTTP 404" in res1["text"], res1["text"][:80])


def test_tool_roundtrip():
    print("\n== 工具链：两轮 chat + tool 消息 + footer 取最后一轮 ==")
    r = OllamaRunner()
    seen = []
    r._chat = fake_chat_seq([
        ({"role": "assistant", "content": "",
          "tool_calls": [{"function": {"name": "device_control",
                                       "arguments": {"device": "p4",
                                                     "cmd": "music"}}}]},
         "", False, False, {"prompt_eval_count": 200, "eval_count": 10}),
        ({"role": "assistant", "content": "音乐已开始播放"},
         "", False, False, {"prompt_eval_count": 260, "eval_count": 8}),
    ], seen)
    acked = []
    devices = []

    def fake_mqtt(payload, timeout=None, device="p4"):
        acked.append(payload)
        devices.append(device)
        return {"ok": True, "id": payload["id"], "cmd": payload["cmd"]}

    r._mqtt_publish_ack = fake_mqtt
    res = r.run("播放音乐", None, ".")
    check("调了两轮 chat", len(seen) == 2)
    check("执行了 device_control (p4)",
          len(acked) == 1 and acked[0]["cmd"] == "music"
          and "arg" not in acked[0] and devices == ["p4"])
    check("最终文本是模型汇报", res["text"] == "音乐已开始播放")
    check("tools=1", res["tools"] == 1)
    check("第二轮 messages 带 tool 角色",
          any(m.get("role") == "tool" for m in seen[1]))
    check("context_usage 取最后一次调用（268 而非 210）",
          res.get("context_usage") == {"used": 268, "size": 8192},
          repr(res.get("context_usage")))
    footer, _ = context_footer.resolve_footer(res, show=True)
    check("渲染取最后一次调用（3.3% 而非 2.6%）",
          "上下文 3.3%" in footer and "2.6%" not in footer, repr(footer))


def test_no_think_and_truncation_retry():
    print("\n== /no_think 软开关 + 截断重试 ==")
    r = OllamaRunner()
    hist = [{"role": "user", "content": "你好"}]
    msgs = r._build_messages(hist)
    check("最后一条 user 带 /no_think", msgs[-1]["content"].endswith("/no_think"))
    check("历史本身不被改", hist[0]["content"] == "你好")

    # 首轮触顶、无工具调用、无 </think> ⇒ 重试一次（带【重试】提示），第二轮正常
    r2 = OllamaRunner()
    seen = []
    r2._chat = fake_chat_seq([
        ({"role": "assistant", "content": "好的，用户让我帮忙让P4播放音乐。首先"},
         "", False, False, {"prompt_eval_count": 300, "eval_count": 512,
                            "done_reason": "length"}),
        ({"role": "assistant", "content": "好的"},
         "", False, False, {"prompt_eval_count": 320, "eval_count": 8,
                            "done_reason": "stop"}),
    ], seen)
    res = r2.run("播放音乐", None, ".")
    check("截断后重试了一次", len(seen) == 2)
    check("重试带【重试】提示", "【重试】" in seen[1][0]["content"])
    check("重试结果正常", res["ok"] is True and res["text"] == "好的")
    check("历史没存半截思考",
          all("好的，用户" not in (m.get("content") or "") for m in seen[1][1:]))

    # 重试后仍截断 ⇒ 如实报错，不把半截思考当答案
    r3 = OllamaRunner()
    seen3 = []
    r3._chat = fake_chat_seq([
        ({"role": "assistant", "content": "思考一" + "…" * 50},
         "", False, False, {"prompt_eval_count": 300, "eval_count": 512,
                            "done_reason": "length"}),
        ({"role": "assistant", "content": "思考二" + "…" * 50},
         "", False, False, {"prompt_eval_count": 300, "eval_count": 512,
                            "done_reason": "length"}),
    ], seen3)
    res3 = r3.run("播放音乐", None, ".")
    check("两次截断 ⇒ is_error 且不展示半截",
          res3["is_error"] is True and "思考" not in res3["text"]
          and "截断" in res3["text"], res3["text"])
    check("两次截断只调了两轮", len(seen3) == 2)


def test_device_skip_guard():
    print("\n== 设备控制：模型未调工具却口头声称完成 ⇒ 强制重试 ==")
    # 1) 首次偷懒，重试后调用工具，再正常汇报
    r = OllamaRunner()
    seen = []
    r._chat = fake_chat_seq([
        ({"role": "assistant", "content": "好的，已为你关闭平衡小车的网页遥控。"},
         "", False, False, {"done_reason": "stop", "eval_count": 12}),
        ({"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "device_control",
                          "arguments": {"device": "balance", "cmd": "web_stop"}}}]},
         "", False, False, {"done_reason": "stop", "eval_count": 38}),
        ({"role": "assistant", "content": "平衡小车网页遥控已关闭。"},
         "", False, False, {"done_reason": "stop", "eval_count": 8}),
    ], seen)
    calls = []
    r._exec_tool = lambda name, args: (calls.append((name, args)) or
                                       {"ok": True, "ack": {"ok": True}})
    res = r.run("现在帮我让平衡小车关闭遥控吧", None, ".")
    check("第一次偷懒被识别并重试", len(seen) == 3, str(len(seen)))
    check("重试请求带【强制重试】提示",
          "强制重试" in seen[1][0]["content"], seen[1][0]["content"][-120:])
    check("重试后真的调了 device_control", len(calls) == 1
          and calls[0][1].get("device") == "balance"
          and calls[0][1].get("cmd") == "web_stop", str(calls))
    check("最终正常汇报", res["ok"] is True
          and res["text"] == "平衡小车网页遥控已关闭。" and res["tools"] == 1)
    hist = r._shared["histories"].get(res["session_id"]) or []
    check("假回复没进历史",
          all("已为你关闭" not in (m.get("content") or "") for m in hist))

    # 2) 连续偷懒 ⇒ 如实报错，绝不把假完成当结果
    r2 = OllamaRunner()
    seen2 = []
    r2._chat = fake_chat_seq([
        ({"role": "assistant", "content": "好的，已关闭。"},
         "", False, False, {"done_reason": "stop", "eval_count": 8}),
    ], seen2)
    res2 = r2.run("让 P4 停止音乐", None, ".")
    check("连续偷懒只试 1+2 次",
          len(seen2) == 3, str(len(seen2)))
    check("连续偷懒 ⇒ is_error 且不采信文字回复",
          res2["is_error"] is True and "没有执行任何设备操作" in res2["text"]
          and "已关闭" not in res2["text"], res2["text"])

    # 3) 模糊「小车」按规范反问 ⇒ 是正确行为，不重试
    r3 = OllamaRunner()
    seen3 = []
    r3._chat = fake_chat_seq([
        ({"role": "assistant", "content": "您说的是曼波小车还是平衡小车呢？"},
         "", False, False, {"done_reason": "stop", "eval_count": 15}),
    ], seen3)
    res3 = r3.run("让小车停一下", None, ".")
    check("模糊指代反问不重试", len(seen3) == 1)
    check("反问被正常采纳", res3["ok"] is True
          and "曼波小车还是平衡小车" in res3["text"])

    # 4) 模糊「小车」却口头声称完成 ⇒ 重试，直到反问或报错
    r4 = OllamaRunner()
    seen4 = []
    r4._chat = fake_chat_seq([
        ({"role": "assistant", "content": "好的，已帮你停下来了。"},
         "", False, False, {"done_reason": "stop", "eval_count": 8}),
        ({"role": "assistant", "content": "请问您说的是曼波小车还是平衡小车？"},
         "", False, False, {"done_reason": "stop", "eval_count": 15}),
    ], seen4)
    res4 = r4.run("让小车停一下", None, ".")
    check("模糊指代假完成被重试", len(seen4) == 2)
    check("重试后按规范反问", res4["ok"] is True
          and "曼波小车还是平衡小车" in res4["text"])

    # 5) 普通聊天 / 能力询问不触发
    r5 = OllamaRunner()
    seen5 = []
    r5._chat = fake_chat_seq([
        ({"role": "assistant", "content": "平衡小车可以前进、后退、转圈等。"},
         "", False, False, {"done_reason": "stop", "eval_count": 15}),
    ], seen5)
    res5 = r5.run("平衡小车能做什么？", None, ".")
    check("能力询问不强制调工具", len(seen5) == 1 and res5["ok"] is True)

    r6 = OllamaRunner()
    seen6 = []
    r6._chat = fake_chat_seq([
        ({"role": "assistant", "content": "你好！"},
         "", False, False, {"done_reason": "stop", "eval_count": 5}),
    ], seen6)
    res6 = r6.run("你好", None, ".")
    check("普通聊天不触发", len(seen6) == 1 and res6["text"] == "你好！")

    # 6) 重试耗尽但最后一句是在反问/确认 ⇒ 转述反问，不报技术错误
    r7 = OllamaRunner()
    seen7 = []
    r7._chat = fake_chat_seq([
        ({"role": "assistant", "content": "好的，已关闭。"},
         "", False, False, {"done_reason": "stop", "eval_count": 8}),
        ({"role": "assistant", "content": "好的，已帮你关闭P4面板。"},
         "", False, False, {"done_reason": "stop", "eval_count": 10}),
        ({"role": "assistant", "content": (
            "好的，正在为P4面板关闭音乐应用并返回桌面。请确认是否只需关闭P4上的"
            "所有应用（包括音乐），还是希望完全关机？")},
         "", False, False, {"done_reason": "stop", "eval_count": 30}),
    ], seen7)
    res7 = r7.run("OK，现在帮我让平板关闭吧", None, ".")
    check("重试耗尽但模型反问 ⇒ 转述反问而非报错",
          len(seen7) == 3 and res7["ok"] is True
          and res7["is_error"] is False and "请确认" in res7["text"],
          res7["text"][:80])
    hist7 = r7._shared["histories"].get(res7["session_id"]) or []
    check("转述反问后假完成不进历史",
          all("已关闭" not in (m.get("content") or "") for m in hist7))

    # 7) 假完成 + 结尾问句仍应报错（不能把带问句的假成功当成反问转述）
    r8 = OllamaRunner()
    seen8 = []
    r8._chat = fake_chat_seq([
        ({"role": "assistant", "content": "好的，已关闭。还需要关闭其他吗？"},
         "", False, False, {"done_reason": "stop", "eval_count": 15}),
    ], seen8)
    res8 = r8.run("让 P4 关闭音乐", None, ".")
    check("带问句的假完成仍如实报错",
          len(seen8) == 3 and res8["is_error"] is True
          and "没有执行任何设备操作" in res8["text"]
          and "已关闭" not in res8["text"], res8["text"][:80])


def test_clean_answer():
    print("\n== _clean_answer：剥掉 qwen3 思考尾巴 ==")
    check("取 </think> 之后", _clean_answer("想一想</think>\n最终答案") == "最终答案")
    check("无思考尾巴原样返回", _clean_answer(" 你好 ") == "你好")


def test_stop_receipt_wording():
    print("\n== /stop 回执措辞：按 harness 说实情（Ollama 不说「claude / 进程 / 进程树」）==")

    class Stub(CoreMixin):
        def __init__(self, runner=None, control_dir=""):
            self._job_lock = threading.Lock()
            self._approval_lock = threading.Lock()
            self._runners = {}
            self._current = {}
            self._approvals = {}
            self.approval_dir = ""
            self.control_dir = control_dir
            self._ledger = None
            self._ledger_broken = False
            if runner is not None:
                self.runner = runner

        def _cancel_pending_approvals(self, chatid, chat_type, why="任务已停止"):
            return 0

        def _finish(self, st, chatid, chat_type, msg, since=None):
            self.last_msg = msg

        def _epoch_of(self, chatid, userid):
            return 0

    b = Stub()
    r = OllamaRunner()
    b._runners[("u1", 1)] = r
    with r._lock:      # 模拟在途请求
        r._running = True
    ack = b._stop_scope({"kind": "session", "chat_id": "u1", "chat_type": 1},
                        actor="user:u1")
    check("verdict=all_stopped", ack["verdict"] == "all_stopped", ack["verdict"])
    e = ack["inventory"][0]
    check("entry 标成「请求」", e.get("noun") == "请求", str(e))
    check("label 是本地 AI 而不是 claude",
          e.get("label") == "本地 AI (Ollama)", str(e.get("label")))
    check("kill_status 写 killed", r.kill_status == "killed", r.kill_status)
    text = b._stop_ack_text(ack)
    check("回执写「请求 本地 AI (Ollama)：已中止」",
          "请求 本地 AI (Ollama)：已中止" in text, text.replace("\n", " / "))
    check("回执不含 claude / 进程",
          "claude" not in text and "进程" not in text, text.replace("\n", " / "))

    b2 = Stub()
    b2._runners[("u1", 1)] = OllamaRunner()      # 占位但没在跑
    ack2 = b2._stop_scope({"kind": "session", "chat_id": "u1", "chat_type": 1})
    check("idle 不算失败", ack2["verdict"] == "all_stopped", ack2["verdict"])
    t2 = b2._stop_ack_text(ack2)
    check("idle 说「本来就没在跑」", "本来就没在跑" in t2, t2.replace("\n", " / "))

    b3 = Stub(runner=OllamaRunner())
    b3._stopped_by_deny = {}
    b3._last_usage = {}
    res = {"fatal": False, "timed_out": False, "stopped": True, "is_error": False,
           "text": "", "denials": [], "usage_footer": "", "session_id": None}
    job = {"chatid": "u1", "chat_type": 1, "userid": "u1", "_side0": 0}
    b3._report(job, res, ".", "")
    check("收口文案：⏹ 已按 /stop 停止（在途请求已中止）。",
          b3.last_msg == "⏹ 已按 `/stop` 停止（在途请求已中止）。", repr(b3.last_msg))
    check("收口文案不含「进程树」", "进程树" not in b3.last_msg)
    check("_stop_text 同口径",
          b3._stop_text(True) == "⏹ 已停止当前任务（在途请求已中止）。",
          repr(b3._stop_text(True)))

    class ClaudeLike:
        exe = r"C:\x\claude.exe"

    b4 = Stub(runner=ClaudeLike())
    check("默认 harness 仍是「进程树已清理」",
          "进程树已清理" in b4._stop_text(True))


def test_model_command_text():
    print("\n== /model：ollama harness 的提示文案 ==")
    class Stub(CoreMixin):
        def __init__(self, runner):
            self.runner = runner

    msg = Stub(OllamaRunner())._model_command("", "u1")
    check("提示改 CC_OLLAMA_MODEL", "CC_OLLAMA_MODEL" in msg, msg)
    check("不再误写 OpenCode", "OpenCode" not in msg)


def main():
    test_caps()
    test_history_and_session()
    test_trim()
    test_tool_validation_and_mqtt()
    test_timeout_and_stop()
    test_success_and_usage_footer()
    test_tool_roundtrip()
    test_no_think_and_truncation_retry()
    test_device_skip_guard()
    test_clean_answer()
    test_stop_receipt_wording()
    test_model_command_text()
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
