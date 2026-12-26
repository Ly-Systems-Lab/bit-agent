# -*- coding: utf-8 -*-
"""手动压缩 `/compact` 离线单测：**不联网**。

覆盖：
  1. EdgeRunner.compact：成功把历史压成摘要、清空历史、摘要写进 system、下一轮生效
  2. 无历史 / 已压缩过 / 空指令等边界；已有摘要合并；关注点 instruction 透传
  3. 失败 / 空摘要 / 中断：原历史与旧摘要保持不变（不丢上下文）
  4. 摘要长度硬上限 SUMMARY_MAX_TOKENS
  5. 手动压缩与自动滚动摘要互补（summary_enabled=False 也能用）
  6. EdgeAgentRunner.compact 按当前档案建内层并共用 shared 会话表
  7. 控制面 `_compact_async`：忙碌拒绝 / 无会话 / 成功回执 / 不支持提示 + 源码拦截
  8. CLI `/compact`：转发 runner.compact、渲染回执、Ctrl+C 中断

用法： python -X utf8 tools/test_compact.py
"""

import inspect
import io
import os
import shutil
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "app"))

import cli  # noqa: E402
from core.agent_models import AgentModelManager, ModelProfile  # noqa: E402
from core.agent_runner import EdgeAgentRunner  # noqa: E402
from core.bridge_core import CoreMixin  # noqa: E402
from core.harness_edge import (  # noqa: E402
    SUMMARY_MAX_TOKENS, format_compact_result, new_shared)
from core.harness_ollama import OllamaRunner  # noqa: E402
from core.harness_openai import OpenAiRunner  # noqa: E402

FAIL = []


def check(name, cond, extra=""):
    print(f"  {'✅' if cond else '❌'} {name}" + (f"  {extra}" if extra else ""))
    if not cond:
        FAIL.append(name)


class ChatStub:
    """按调用类型分派的假 `_chat`：tools==[] 是摘要请求，其余是正式请求。"""

    def __init__(self, summary_text="摘要：用户在聊猫咪", normal_text="记得你喜欢猫",
                 summary_err="", summary_stopped=False):
        self.calls = []
        self.summary_text = summary_text
        self.normal_text = normal_text
        self.summary_err = summary_err
        self.summary_stopped = summary_stopped

    def __call__(self, messages, tools=None):
        self.calls.append({"messages": messages, "tools": tools})
        if tools == []:
            if self.summary_stopped:
                return {}, "", False, True, {}
            if self.summary_err:
                return {}, self.summary_err, False, False, {}
            return ({"role": "assistant", "content": self.summary_text}, "",
                    False, False,
                    {"prompt_eval_count": 60, "eval_count": 20})
        return ({"role": "assistant", "content": self.normal_text}, "",
                False, False,
                {"prompt_eval_count": 100, "eval_count": 10})


def seed_history(runner, sid, turns=3):
    hist = runner._histories_get(sid)
    for i in range(turns):
        hist.append({"role": "user", "content": f"旧问{i} " + "问" * 40})
        hist.append({"role": "assistant", "content": f"旧答{i} " + "答" * 40})
    return hist


def test_compact_success():
    print("\n== compact 成功：摘要+清空历史+下一轮生效 ==")
    shared = new_shared()
    # 手动压缩不依赖自动滚动摘要开关：summary 默认 False 也能用
    r = OllamaRunner(num_ctx=3000, num_predict=200, shared=shared, summary=False)
    hist = seed_history(r, "s1", turns=3)
    stub = ChatStub(summary_text="摘要：用户喜欢猫，正在学 Python")
    r._chat = stub
    res = r.compact("s1", "保留猫咪和学习的偏好")
    check("返回 ok / kind=ok", res.get("ok") is True and res.get("kind") == "ok")
    check("摘要正确写入结果", res.get("summary") == "摘要：用户喜欢猫，正在学 Python")
    check("统计字段齐全",
          res.get("before_messages") == 6
          and res.get("summary_tokens", 0) > 0
          and res.get("summary_chars") == len(res["summary"])
          and res.get("window") == 3000)
    check("估算上下文下降",
          res.get("before_tokens", 0) > res.get("after_tokens", 0) > 0,
          f"{res.get('before_tokens')} → {res.get('after_tokens')}")
    check("只发了一次无工具摘要请求",
          len(stub.calls) == 1 and stub.calls[0]["tools"] == [])
    prompt = stub.calls[0]["messages"][1]["content"]
    check("摘要输入含全部旧轮",
          "旧问0" in prompt and "旧答2" in prompt)
    check("关注点 instruction 透传进摘要提示",
          "保留猫咪和学习的偏好" in prompt)
    check("历史被清空", r._histories_get("s1") == [])
    check("摘要存进会话表",
          r._get_summary("s1") == "摘要：用户喜欢猫，正在学 Python")

    # 下一轮：system 带摘要继续对话
    r._chat = ChatStub(normal_text="当然，你喜欢猫。")
    out = r.run("我之前喜欢什么？", "s1", ".")
    check("下一轮正常回答", out.get("ok") is True and "猫" in out.get("text", ""))
    sys_msg = r._chat.calls[0]["messages"][0]["content"]
    check("下一轮 system 带入摘要",
          "【此前对话摘要" in sys_msg and "用户喜欢猫" in sys_msg)
    check("下一轮历史只有新的一轮",
          len(r._histories_get("s1")) == 2)


def test_compact_empty_and_existing_summary():
    print("\n== 空历史 / 已摘要 / 无 sid ==")
    r = OllamaRunner(num_ctx=3000, num_predict=200, shared=new_shared())
    r._chat = ChatStub()
    res = r.compact("nope")
    check("无历史 ⇒ ok + kind=empty",
          res.get("ok") is True and res.get("kind") == "empty"
          and res.get("has_summary") is False)
    check("空回执文案", "当前没有可压缩的对话" in format_compact_result(res))
    check("无 sid 同样 kind=empty",
          r.compact("").get("kind") == "empty")
    check("空 sid 不发请求", r._chat.calls == [])

    seed_history(r, "s-empty", turns=1)
    r._chat = ChatStub(summary_text="摘要：只有一轮")
    r.compact("s-empty")
    # 已经压缩过（历史为空、有摘要）再压一次
    r._chat = ChatStub()
    res2 = r.compact("s-empty")
    check("已压缩过 ⇒ kind=empty + has_summary",
          res2.get("kind") == "empty" and res2.get("has_summary") is True
          and res2.get("summary_tokens", 0) > 0)
    txt2 = format_compact_result(res2)
    check("已压缩回执提示已有摘要", "没有新的对话可压缩" in txt2 and "已有" in txt2)
    check("二次压缩没有发模型请求", r._chat.calls == [])


def test_compact_merge_and_truncate():
    print("\n== 已有摘要合并 / 摘要上限 ==")
    r = OllamaRunner(num_ctx=3000, num_predict=200, shared=new_shared())
    r._set_summary("s-m", "旧摘要：用户在学 Python")
    seed_history(r, "s-m", turns=2)
    stub = ChatStub(summary_text="新摘要：合并后内容")
    r._chat = stub
    res = r.compact("s-m")
    check("成功并替换摘要", res.get("ok") is True
          and r._get_summary("s-m") == "新摘要：合并后内容")
    check("摘要请求带「已有摘要」",
          "已有摘要" in stub.calls[0]["messages"][1]["content"]
          and "旧摘要：用户在学 Python" in stub.calls[0]["messages"][1]["content"])

    seed_history(r, "s-long", turns=2)
    r._chat = ChatStub(summary_text="长" * 2000)
    res2 = r.compact("s-long")
    check("超长摘要被截断并标记",
          res2.get("ok") is True and res2.get("truncated") is True
          and 0 < res2.get("summary_tokens", 0) <= SUMMARY_MAX_TOKENS + 2)
    check("截断回执有提示",
          "截断" in format_compact_result(res2))


def test_compact_failures_preserve_history():
    print("\n== 失败 / 空摘要 / 中断：历史与旧摘要保持不变 ==")
    r = OllamaRunner(num_ctx=3000, num_predict=200, shared=new_shared())
    r._set_summary("s-f", "旧摘要：不能丢")
    hist = seed_history(r, "s-f", turns=2)
    before = [dict(m) for m in hist]

    r._chat = ChatStub(summary_err="HTTP 500 boom")
    res = r.compact("s-f")
    check("请求失败 ⇒ ok=False kind=error",
          res.get("ok") is False and res.get("kind") == "error")
    check("错误原因带回执", "HTTP 500 boom" in res.get("error", ""), res.get("error"))
    check("历史保持不变", r._histories_get("s-f") == before)
    check("旧摘要保持不变", r._get_summary("s-f") == "旧摘要：不能丢")
    txt = format_compact_result(res)
    check("失败回执说明原会话未动", "压缩失败" in txt and "原会话保持不变" in txt)

    r._chat = ChatStub(summary_stopped=True)
    res2 = r.compact("s-f")
    check("被中断 ⇒ kind=stopped",
          res2.get("ok") is False and res2.get("kind") == "stopped")
    check("中断后历史仍不变", r._histories_get("s-f") == before)
    check("中断回执", "已中断压缩" in format_compact_result(res2))

    r._chat = ChatStub(summary_text="   ")
    res3 = r.compact("s-f")
    check("空摘要 ⇒ 按 error 处理（不是「没有对话」）",
          res3.get("ok") is False and res3.get("kind") == "error"
          and "空摘要" in res3.get("error", ""))
    check("空摘要后历史仍不变", r._histories_get("s-f") == before)
    check("空摘要回执是失败而非空会话",
          "压缩失败" in format_compact_result(res3)
          and "没有可压缩的对话" not in format_compact_result(res3))


def test_agent_runner_compact():
    print("\n== EdgeAgentRunner.compact 按当前档案建内层 ==")
    tmp = tempfile.mkdtemp(prefix="compact-runner-")
    try:
        profiles = [ModelProfile(id="local", harness="ollama", model="qwen3:4b",
                                 base_url="http://127.0.0.1:11434",
                                 num_ctx=3000, num_predict=200)]
        mgr = AgentModelManager(os.path.join(tmp, "agent_models.json"),
                                profiles, default_id="local")
        base = EdgeAgentRunner(manager=mgr, env={})
        stub_inner = OllamaRunner(num_ctx=3000, num_predict=200,
                                  shared=base._shared)
        stub_inner._chat = ChatStub(summary_text="摘要：runner 级压缩")
        seed_history(stub_inner, "sid-r", turns=2)
        real_build = base._build_inner
        base._build_inner = lambda profile: stub_inner
        try:
            res = base.compact("sid-r", "保留数字")
        finally:
            base._build_inner = real_build
        check("runner.compact 成功", res.get("ok") is True
              and res.get("kind") == "ok")
        check("摘要写入共享会话表",
              base._shared["summaries"].get("sid-r") == "摘要：runner 级压缩")
        check("历史已清空",
              base._shared["histories"].get("sid-r") == [])
        check("内层收到关注点",
              "保留数字" in stub_inner._chat.calls[0]["messages"][1]["content"])
        check("压缩结束 running/inner 复位",
              base._running is False and base._active_inner is None)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


class FakeCompactRunner:
    def __init__(self, result=None):
        self.result = result or {
            "ok": True, "kind": "ok", "summary": "摘要：bridge 压缩",
            "summary_tokens": 12, "summary_chars": 10,
            "before_messages": 4, "before_tokens": 900,
            "after_tokens": 300, "truncated": False, "window": 32768}
        self.calls = []
        self.cleared = 0
        self.clone_n = 0

    def clone(self):
        self.clone_n += 1
        return self

    def clear_stop(self):
        self.cleared += 1

    def compact(self, session_id, instruction=""):
        self.calls.append((session_id, instruction))
        return self.result


class StubCore(CoreMixin):
    def __init__(self, runner, sid="sid-bridge"):
        self.runner = runner
        self._job_lock = threading.Lock()
        self._current = {}
        self._runners = {}
        self.max_concurrent = 4
        self._last_usage = {}
        self.replies = []
        self.sid = sid

    def plat_reply(self, response_url, text):
        self.replies.append(text)

    def _session_for(self, chatid, chat_type, userid):
        return self.sid, "."


def wait_until(fn, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if fn():
            return True
        time.sleep(0.02)
    return bool(fn())


def test_bridge_compact():
    print("\n== 控制面 /compact ==")
    src = inspect.getsource(CoreMixin.core_handle_incoming)
    check("core_handle_incoming 拦截 /compact 并调用 _compact_async",
          'lowered == "/compact"' in src and "_compact_async" in src)

    r = FakeCompactRunner()
    stub = StubCore(r)
    stub._last_usage[("chat1", "u1")] = {"used": 500, "size": 32768}
    stub._compact_async("保留要点", "chat1", 1, "u1", "url")
    check("异步线程完成并回执",
          wait_until(lambda: len(stub.replies) == 1))
    check("回执是压缩成功文案",
          "已压缩当前会话上下文" in stub.replies[0]
          and "摘要：bridge 压缩" in stub.replies[0])
    check("转发 sid + instruction",
          r.calls == [("sid-bridge", "保留要点")])
    check("压缩前 clear_stop / clone 一份 runner",
          r.cleared == 1 and r.clone_n == 1)
    check("成功后清掉旧 context_usage",
          ("chat1", "u1") not in stub._last_usage)
    check("占位与 runner 登记已收回",
          wait_until(lambda: not stub._current and not stub._runners))

    # 忙碌拒绝
    r2 = FakeCompactRunner()
    stub2 = StubCore(r2)
    stub2._current[("chat2", 1)] = {"started": time.time() - 5,
                                    "text": "旧任务", "userid": "u1",
                                    "chatid": "chat2"}
    stub2._compact_async("", "chat2", 1, "u1", "url")
    check("本会话忙碌 ⇒ 拒绝且明确",
          len(stub2.replies) == 1 and "忙碌中" in stub2.replies[0]
          and r2.calls == [])
    check("忙碌拒绝不占/不抢运行槽",
          ("chat2", 1) in stub2._current and not stub2._runners)

    # 无会话
    r3 = FakeCompactRunner()
    stub3 = StubCore(r3, sid=None)
    stub3._compact_async("", "chat3", 1, "u1", "url")
    check("没有会话 ⇒ 提示先聊几句",
          wait_until(lambda: len(stub3.replies) == 1)
          and "还没有可压缩的对话" in stub3.replies[0]
          and r3.calls == [])
    check("无会话路径也收回占位",
          wait_until(lambda: not stub3._current and not stub3._runners))

    # 非 AO Agent harness（无 compact）
    r4 = FakeCompactRunner()
    stub4 = StubCore(type("NoCompact", (), {})())
    stub4._compact_async("", "chat4", 1, "u1", "url")
    check("无 compact 能力的 harness 如实说明",
          len(stub4.replies) == 1 and "不支持" in stub4.replies[0])


class CliCompactRunner:
    def __init__(self, result=None, exc=None):
        self.result = result
        self.exc = exc
        self.calls = []
        self.cleared = 0
        self.killed = 0

    def clear_stop(self):
        self.cleared += 1

    def kill_current(self):
        self.killed += 1
        return True

    def compact(self, session_id, instruction=""):
        self.calls.append((session_id, instruction))
        if self.exc is not None:
            raise self.exc
        return self.result


def test_cli_compact():
    print("\n== CLI /compact ==")
    res = {"ok": True, "kind": "ok", "summary": "摘要：cli 压缩",
           "summary_tokens": 8, "summary_chars": 8,
           "before_messages": 2, "before_tokens": 500, "after_tokens": 200,
           "truncated": False, "window": 32768}
    r = CliCompactRunner(result=res)
    edge = type("Edge", (), {"model_manager": None, "persona_manager": None,
                             "memory_manager": None, "web_service": None,
                             "ragbox_service": None, "runner": r})()
    sess = cli.CliSession(edge, session_id="cli-c", out=io.StringIO(),
                          err=io.StringIO(), cwd=".")
    sess._last_usage = {"used": 500, "size": 32768}
    t, code = sess.handle_line("/compact 保留要点")
    check("/compact 转发 runner.compact", r.calls == [("cli-c", "保留要点")])
    check("回执渲染成功 + 摘要 + 旧占用清空",
          "已压缩当前会话上下文" in t and "摘要：cli 压缩" in t
          and sess._last_usage is None and code is None)
    check("调用前 clear_stop", r.cleared == 1)

    # 空历史结果
    r2 = CliCompactRunner(result={"ok": True, "kind": "empty",
                                  "has_summary": False})
    edge.runner = r2
    sess.runner = r2
    t2, _ = sess.handle_line("/compact")
    check("kind=empty 回执", "当前没有可压缩的对话" in t2)

    # Ctrl+C 中断
    r3 = CliCompactRunner(exc=KeyboardInterrupt())
    sess.runner = r3
    t3, _ = sess.handle_line("/compact")
    check("Ctrl+C ⇒ 中断文案且 kill_current",
          "已中断压缩" in t3 and r3.killed == 1)

    # 运行器没有 compact
    sess.runner = object()
    t4, _ = sess.handle_line("/compact")
    check("无 compact 能力 ⇒ 如实说明", "没有手动压缩能力" in t4)

    # 帮助文本
    h, _ = cli.CliSession(edge, session_id="h", out=io.StringIO(),
                          err=io.StringIO()).handle_line("/help")
    check("/help 列出 /compact 与 /model ctx",
          "/compact" in h and "/model ctx" in h)


def main():
    test_compact_success()
    test_compact_empty_and_existing_summary()
    test_compact_merge_and_truncate()
    test_compact_failures_preserve_history()
    test_agent_runner_compact()
    test_bridge_compact()
    test_cli_compact()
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
