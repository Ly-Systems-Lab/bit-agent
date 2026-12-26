# -*- coding: utf-8 -*-
"""上下文预算器离线单测（v2 第一层）。

覆盖：token 估算 / 预算公式 / 工具 schema 计入预算 / 按整轮裁剪不产生孤儿 tool /
统计字段 / 与 OllamaRunner 的裁剪对接。

用法： python -X utf8 tools/test_context_budget.py
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "app"))

from core.context_budget import (  # noqa: E402
    MIN_BUDGET_TOKENS, compute_budget, est_tokens, msg_tokens,
    tool_schema_tokens, trim_history)
from core.harness_ollama import SYSTEM_PROMPT, TOOLS  # noqa: E402

FAIL = []


def check(name, cond, extra=""):
    print(f"  {'✅' if cond else '❌'} {name}" + (f"  {extra}" if extra else ""))
    if not cond:
        FAIL.append(name)


def test_est_and_budget():
    print("\n== token 估算 / 预算公式 ==")
    check("空串 0", est_tokens("") == 0 and est_tokens(None) == 0)
    check("4 个 ASCII = 1 token", est_tokens("abcd") == 1, str(est_tokens("abcd")))
    check("中文按 1 token/字", est_tokens("你好世界") == 4)
    check("消息含结构开销", msg_tokens({"role": "user", "content": ""}) == 4)
    check("工具调用计入消息",
          msg_tokens({"role": "assistant", "content": "",
                      "tool_calls": [{"function": {"name": "device_control",
                                                   "arguments": {"device": "p4",
                                                                 "cmd": "music"}}}]}) > 4)
    check("预算 = ctx - predict - 256", compute_budget(8192, 512) == 8192 - 512 - 256)
    check("小窗口有下限", compute_budget(512, 512) == MIN_BUDGET_TOKENS)
    tt = tool_schema_tokens(TOOLS)
    check("工具 schema 计入预算（>0）", tt > 0, str(tt))
    check("无工具 = 0", tool_schema_tokens([]) == 0 and tool_schema_tokens(None) == 0)


def test_trim():
    print("\n== 裁剪：按整轮丢、不产生孤儿 tool、最后一轮保留 ==")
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

    budget = compute_budget(1500, 200)
    stats = trim_history(
        hist, budget,
        system_tokens=msg_tokens({"role": "system", "content": SYSTEM_PROMPT}),
        tools_tokens=tool_schema_tokens(TOOLS))
    check("最后一轮保留", hist[-1] is last)
    check("确实裁掉了旧轮", stats["dropped_turns"] > 0 and len(hist) < 17,
          f"剩 {len(hist)} 条 / 丢 {stats['dropped_turns']} 轮")
    check("开头是 user（整轮边界）", hist[0]["role"] == "user")
    check("无孤儿 tool 消息", all(
        m["role"] != "tool" or (i > 0 and (
            (hist[i - 1]["role"] == "assistant" and hist[i - 1].get("tool_calls"))
            or hist[i - 1]["role"] == "tool"))
        for i, m in enumerate(hist)))
    check("统计字段齐全",
          set(stats) >= {"budget", "used", "dropped_turns", "dropped_msgs"})
    check("used 为裁剪后总量（含固定开销）",
          stats["used"] ==
          msg_tokens({"role": "system", "content": SYSTEM_PROMPT})
          + tool_schema_tokens(TOOLS) + sum(msg_tokens(m) for m in hist),
          f"{stats['used']} / {stats['budget']}")

    # 预算大到装得下 ⇒ 一条不动
    hist2 = [{"role": "user", "content": "你好"},
             {"role": "assistant", "content": "在"}]
    s2 = trim_history(hist2, 4096)
    check("预算够时不动历史", len(hist2) == 2 and s2["dropped_turns"] == 0)

    # 只剩最后一轮但单轮超预算 ⇒ 不删（system 与最后一轮永不丢）
    hist3 = [{"role": "user", "content": "长" * 2000},
             {"role": "assistant", "content": "答" * 2000}]
    s3 = trim_history(hist3, 100)
    check("最后一轮永不丢", len(hist3) == 2 and s3["dropped_turns"] == 0)


def test_runner_uses_budget():
    print("\n== OllamaRunner._trim_history 走预算器 ==")
    from core.harness_ollama import OllamaRunner
    # 窗口需容得下「硬规则 + 人格 + 工具 schema + 最后一轮」（文案更新后
    # base ≈ 2000 tokens，2400 窗口的预算 1944 已装不下）
    r = OllamaRunner(num_ctx=2800, num_predict=200)
    hist = [{"role": "user", "content": "问" * 250},
            {"role": "assistant", "content": "答" * 250},
            {"role": "user", "content": "最后一句"}]
    r._trim_history(hist)
    check("last_trim 有统计", isinstance(r.last_trim, dict)
          and r.last_trim.get("budget") == compute_budget(2800, 200),
          str(r.last_trim))
    check("工具 schema 被计入（预算比旧公式更紧）",
          r.last_trim["used"] <= r.last_trim["budget"]
          and r.last_trim["used"] >= est_tokens(SYSTEM_PROMPT)
          + tool_schema_tokens(TOOLS))


def main():
    test_est_and_budget()
    test_trim()
    test_runner_uses_budget()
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
