# -*- coding: utf-8 -*-
"""上下文预算器·滚动摘要 离线单测（v2 第一包后半段）。

覆盖：
  1. 默认关（summary=False）⇒ 仍走纯裁剪、不多发一次请求（Pi v1 行为不变）
  2. 开启后超预算：先无工具摘要请求，再把摘要写进 system 提示；旧轮被裁掉
  3. 摘要合并已有摘要（第二次压缩带「已有摘要」）
  4. 摘要失败 / 空返回 ⇒ 退化成纯裁剪，对话照常成功
  5. 摘要在生成中被 /stop ⇒ 本轮按 stopped 收口，不再发正式请求
  6. 摘要长度硬上限（SUMMARY_MAX_TOKENS）
  7. 档案字段 summary / CC_CONTEXT_SUMMARY 传递到内层 runner

用法： python -X utf8 tools/test_context_summary.py
"""

import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "app"))

from core.agent_models import (  # noqa: E402
    AgentModelManager, ModelProfile, profiles_from_env, spec_to_profile)
from core.agent_runner import EdgeAgentRunner  # noqa: E402
from core.context_budget import est_tokens  # noqa: E402
from core.harness_edge import SUMMARY_MAX_TOKENS, new_shared  # noqa: E402
from core.harness_ollama import OllamaRunner  # noqa: E402
from core.harness_openai import OpenAiRunner  # noqa: E402

FAIL = []


def check(name, cond, extra=""):
    print(f"  {'✅' if cond else '❌'} {name}" + (f"  {extra}" if extra else ""))
    if not cond:
        FAIL.append(name)


class ChatStub:
    """按调用类型分派的假 `_chat`：tools==[] 是摘要请求，其余是正式请求。"""

    def __init__(self, summary_text="摘要：用户在聊旧话题", normal_text="好的",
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


def seed_history(runner, sid, turns=4):
    hist = runner._histories_get(sid)
    for i in range(turns):
        hist.append({"role": "user", "content": f"旧问{i} " + "问" * 150})
        hist.append({"role": "assistant", "content": f"旧答{i} " + "答" * 150})
    return hist


def test_disabled_by_default():
    print("\n== 默认关闭：纯裁剪，不多发请求（Pi v1 行为不变）==")
    shared = new_shared()
    r = OllamaRunner(num_ctx=1500, num_predict=200, shared=shared)
    check("summary_enabled 默认 False", r.summary_enabled is False)
    seed_history(r, "s-off")
    stub = ChatStub()
    r._chat = stub
    res = r.run("新问题", "s-off", ".")
    check("正常回答", res["ok"] is True and res["text"] == "好的")
    check("只发了一次正式请求（没有摘要请求）",
          len(stub.calls) == 1 and stub.calls[0]["tools"] is None)
    hist = r._histories_get("s-off")
    check("旧轮被裁掉", all("旧问0" not in (m.get("content") or "") for m in hist))
    check("没有生成摘要", r._get_summary("s-off") == "")
    check("system 不含摘要块",
          "此前对话摘要" not in stub.calls[0]["messages"][0]["content"])


def test_enabled_summarize():
    print("\n== 开启：无工具摘要请求 + 摘要进 system + 旧轮被替换 ==")
    shared = new_shared()
    r = OllamaRunner(num_ctx=3000, num_predict=200, shared=shared, summary=True)
    check("summary_enabled 开启", r.summary_enabled is True)
    seed_history(r, "s-on", turns=6)
    stub = ChatStub(summary_text="摘要：用户在聊旧话题")
    r._chat = stub
    res = r.run("新问题", "s-on", ".")
    check("最终回答正常", res["ok"] is True and res["text"] == "好的")
    check("发生了两次请求：摘要 + 正式", len(stub.calls) == 2,
          str(len(stub.calls)))
    sm = stub.calls[0]
    check("摘要请求不带工具", sm["tools"] == [])
    check("摘要请求 system 是摘要器提示",
          "对话摘要器" in sm["messages"][0]["content"])
    check("摘要输入含被丢掉的旧轮（旧问0）",
          "旧问0" in sm["messages"][1]["content"])
    check("摘要输入不含还在窗口里的旧轮（旧问5）",
          "旧问5" not in sm["messages"][1]["content"])
    normal = stub.calls[1]
    check("正式请求仍带工具", normal["tools"] is None)
    check("摘要写进了正式请求 system",
          "摘要：用户在聊旧话题" in normal["messages"][0]["content"]
          and "【此前对话摘要" in normal["messages"][0]["content"])
    check("摘要存进会话表", r._get_summary("s-on") == "摘要：用户在聊旧话题")
    hist = r._histories_get("s-on")
    check("被摘要覆盖的旧轮已从历史移除",
          all("旧问0" not in (m.get("content") or "") for m in hist))
    check("最新一轮与问题还在",
          any(m.get("content") == "新问题" for m in hist)
          and any("旧答5" in (m.get("content") or "") for m in hist))


def test_summary_merge_and_retrim():
    print("\n== 第二次压缩合并已有摘要 ==")
    shared = new_shared()
    r = OllamaRunner(num_ctx=1500, num_predict=200, shared=shared, summary=True)
    r._set_summary("s-m", "旧摘要：用户喜欢简洁")
    seed_history(r, "s-m", turns=4)
    stub = ChatStub(summary_text="新摘要：合并了旧摘要与新对话")
    r._chat = stub
    r._histories_get("s-m").append({"role": "user", "content": "问" * 300})
    r._trim_history(r._histories_get("s-m"), sid="s-m")
    check("摘要输入带「已有摘要」",
          "已有摘要" in stub.calls[0]["messages"][1]["content"]
          and "旧摘要：用户喜欢简洁" in stub.calls[0]["messages"][1]["content"])
    check("摘要已更新", r._get_summary("s-m") == "新摘要：合并了旧摘要与新对话")
    check("last_trim 标出 summarized",
          r.last_trim.get("summarized") is True, str(r.last_trim))


def test_summary_failure_fallback():
    print("\n== 摘要失败 ⇒ 退化为纯裁剪，对话照常 ==")
    shared = new_shared()
    r = OllamaRunner(num_ctx=1500, num_predict=200, shared=shared, summary=True)
    seed_history(r, "s-fail")
    stub = ChatStub(summary_err="HTTP 500 boom")
    r._chat = stub
    res = r.run("新问题", "s-fail", ".")
    check("正式回答不受影响", res["ok"] is True and res["text"] == "好的")
    check("摘要请求失败后仍发了正式请求",
          len(stub.calls) == 2 and res["ok"] is True)
    check("没有留下坏摘要", r._get_summary("s-fail") == "")
    hist = r._histories_get("s-fail")
    check("老轮仍被纯裁剪掉",
          all("旧问0" not in (m.get("content") or "") for m in hist))
    check("正式请求 system 不带摘要块",
          "此前对话摘要" not in stub.calls[1]["messages"][0]["content"])

    r2 = OllamaRunner(num_ctx=1500, num_predict=200, shared=new_shared(),
                      summary=True)
    seed_history(r2, "s-empty")
    stub2 = ChatStub(summary_text="   ")
    r2._chat = stub2
    res2 = r2.run("新问题", "s-empty", ".")
    check("摘要为空 ⇒ 同样退化为纯裁剪",
          res2["ok"] is True and r2._get_summary("s-empty") == "")


def test_summary_stop():
    print("\n== 摘要生成中被 /stop ==")
    shared = new_shared()
    r = OllamaRunner(num_ctx=1500, num_predict=200, shared=shared, summary=True)
    seed_history(r, "s-stop")
    stub = ChatStub(summary_stopped=True)
    r._chat = stub
    res = r.run("新问题", "s-stop", ".")
    check("本轮按 stopped 收口", res["stopped"] is True and res["ok"] is False)
    check("不再发正式请求", len(stub.calls) == 1)
    check("没有写摘要", r._get_summary("s-stop") == "")


def test_summary_cap_and_build():
    print("\n== 摘要长度硬上限 / 提示词拼装 ==")
    shared = new_shared()
    r = OllamaRunner(num_ctx=1500, num_predict=200, shared=shared, summary=True)
    seed_history(r, "s-cap")
    stub = ChatStub(summary_text="长" * 2000)
    r._chat = stub
    r._trim_history(r._histories_get("s-cap"), sid="s-cap")
    s = r._get_summary("s-cap")
    check("摘要被截断到硬上限附近",
          0 < est_tokens(s) <= SUMMARY_MAX_TOKENS + 2,
          f"{est_tokens(s)} tokens")

    ro = OllamaRunner()
    msgs = ro._build_messages([{"role": "user", "content": "hi"}],
                              summary="摘要X")
    check("Ollama：摘要并入 system prompt",
          msgs[0]["role"] == "system" and "摘要X" in msgs[0]["content"]
          and "【此前对话摘要" in msgs[0]["content"])
    half = OllamaRunner()._build_messages([{"role": "user", "content": "hi"}])
    check("无摘要时不出现摘要块", "此前对话摘要" not in half[0]["content"])

    ra = OpenAiRunner(model="m", base_url="https://x/v1", api_key="k")
    amsgs = ra._build_messages([{"role": "user", "content": "hi"}],
                               summary="摘要Y")
    check("OpenAI：摘要同样并入 system prompt",
          amsgs[0]["role"] == "system" and "摘要Y" in amsgs[0]["content"])


def test_profile_flag():
    print("\n== 档案字段 summary → 内层 runner ==")
    p = spec_to_profile("x", {"harness": "ollama", "model": "m",
                              "summary": True})
    check("档案解析 summary=true", p.summary is True and p.to_dict()["summary"] is True)
    ps = profiles_from_env(lambda k, d="": {"CC_CONTEXT_SUMMARY": "1"}.get(k, d),
                           lambda k, d: d, lambda k, d=False: k == "CC_CONTEXT_SUMMARY")
    check("CC_CONTEXT_SUMMARY=1 传给种子档案", ps[0].summary is True)
    ps0 = profiles_from_env(lambda k, d="": d, lambda k, d: d,
                            lambda k, d=False: False)
    check("默认关闭", ps0[0].summary is False)

    tmp = tempfile.mkdtemp(prefix="summary-profile-")
    try:
        mgr = AgentModelManager(os.path.join(tmp, "agent_models.json"), ps,
                                default_id="local")
        base = EdgeAgentRunner(manager=mgr, env={})
        inner = base._build_inner(mgr.current())
        check("OllamaRunner 内层拿到 summary=True",
              isinstance(inner, OllamaRunner) and inner.summary_enabled is True)
        pcloud = ModelProfile(id="c", harness="openai", model="m",
                              base_url="https://x/v1", api_key_env="K",
                              summary=True)
        inner2 = base._build_inner(pcloud)
        check("OpenAiRunner 内层拿到 summary=True",
              isinstance(inner2, OpenAiRunner) and inner2.summary_enabled is True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    test_disabled_by_default()
    test_enabled_summarize()
    test_summary_merge_and_retrim()
    test_summary_failure_fallback()
    test_summary_stop()
    test_summary_cap_and_build()
    test_profile_flag()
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
