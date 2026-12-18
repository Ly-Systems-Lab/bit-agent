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
                     "tool_calls": [{"function": {"name": "p4_control",
                                                  "arguments": {"cmd": "music"}}}]})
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
    res = r._exec_tool("p4_control", {"cmd": "spin"})
    check("未知 cmd 被拒", not res["ok"] and "未知 cmd" in res["error"])
    res = r._exec_tool("p4_control", {"cmd": "music", "arg": "start"})
    check("未知 arg 被拒", not res["ok"] and "未知 arg" in res["error"])

    def boom(payload, timeout=None):
        raise OllamaMqttError("MQTT 连接失败（broker 未运行？）：refused")

    r._mqtt_publish_ack = boom
    res = r._exec_tool("p4_control", {"cmd": "music"})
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
    check("footer 有 📊 上下文", "📊 上下文 1.5% (0.1k/8.2k)" in res["usage_footer"],
          repr(res["usage_footer"]))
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
          "tool_calls": [{"function": {"name": "p4_control",
                                       "arguments": {"cmd": "music"}}}]},
         "", False, False, {"prompt_eval_count": 200, "eval_count": 10}),
        ({"role": "assistant", "content": "音乐已开始播放"},
         "", False, False, {"prompt_eval_count": 260, "eval_count": 8}),
    ], seen)
    acked = []

    def fake_mqtt(payload, timeout=None):
        acked.append(payload)
        return {"ok": True, "id": payload["id"], "cmd": payload["cmd"]}

    r._mqtt_publish_ack = fake_mqtt
    res = r.run("播放音乐", None, ".")
    check("调了两轮 chat", len(seen) == 2)
    check("执行了 p4_control", len(acked) == 1 and acked[0]["cmd"] == "music"
          and "arg" not in acked[0])
    check("最终文本是模型汇报", res["text"] == "音乐已开始播放")
    check("tools=1", res["tools"] == 1)
    check("第二轮 messages 带 tool 角色",
          any(m.get("role") == "tool" for m in seen[1]))
    check("footer 取最后一次调用（268 而非 210）",
          "上下文 3.3%" in res["usage_footer"]
          and "2.6%" not in res["usage_footer"], repr(res["usage_footer"]))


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
