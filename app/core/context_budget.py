# -*- coding: utf-8 -*-
"""上下文预算器（v2 第一层）：token 估算 / 预算计算 / 按整轮裁剪。

**为什么要有它**（v2）：
    v1 的裁剪只算了 `system + 历史`，把工具 schema 和模板开销都漏在预算之外；
    切到云端模型后窗口大小又各不相同（8k ~ 128k）。预算器统一回答三个问题：

    1. 这个模型档案能给「历史」留多少 token？
       `预算 = 窗口(num_ctx) - 输出预留(num_predict) - 安全余量(256)`
       再扣掉 system prompt 与工具 schema 本身占的部分。
    2. 超了怎么裁？
       **按整轮丢最老的**（user 开头到下一个 user 之前）—— 零散删单条会把
       `assistant(tool_calls)` 删掉、却留下后面的 tool 消息，那是非法消息序列。
       system 与最后一轮永不丢。
    3. 用了多少（给 footer / `/status`）？
       由各 harness 从 API 返回的 usage 取，拿不到就不显示，不编数。

⚠️ token 估算**偏保守**即可（CJK ≈ 1 token，其余 ≈ 0.25 token / 4 字符）：
    目标是不撑爆窗口，不追求和某个 tokenizer 逐 token 相等。
"""

import json

# 给聊天模板 / 消息封装 / 估算误差留的余量。
MARGIN_TOKENS = 256
MIN_BUDGET_TOKENS = 1024


def est_tokens(text):
    """粗略 token 估计：CJK 字符 ≈ 1 token，其余 ≈ 0.25 token（4 字符/token）。"""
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


def msg_tokens(msg):
    """一条消息的粗略 token 数（含 role 与 tool_calls 的序列化开销）。"""
    n = 4  # role + 结构开销
    c = msg.get("content")
    n += est_tokens(c) if isinstance(c, str) else 0
    for tc in msg.get("tool_calls") or []:
        try:
            n += est_tokens(json.dumps(tc, ensure_ascii=False))
        except Exception:                          # noqa: BLE001
            n += 40
    return n


def tool_schema_tokens(tools):
    """工具 schema 本身也占窗口（v2 起计入预算）。"""
    if not tools:
        return 0
    try:
        return est_tokens(json.dumps(tools, ensure_ascii=False))
    except Exception:                              # noqa: BLE001
        return 0


def compute_budget(num_ctx, num_predict, margin=MARGIN_TOKENS):
    """给「system + 工具 schema + 历史」的总预算（token）。"""
    try:
        num_ctx = int(num_ctx)
        num_predict = int(num_predict)
    except (TypeError, ValueError):
        num_ctx, num_predict = 8192, 512
    return max(MIN_BUDGET_TOKENS, num_ctx - num_predict - int(margin))


def truncate_tokens(text, max_tokens, keep="head", ellipsis="…"):
    """按估算 token 截断文本（`keep="head"` 保留开头 / `"tail"` 保留结尾）。"""
    if not text or max_tokens <= 0:
        return ""
    if est_tokens(text) <= max_tokens:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        part = text[:mid] if keep == "head" else text[-mid:]
        if est_tokens(part) <= max_tokens:
            lo = mid
        else:
            hi = mid - 1
    if lo <= 0:
        return ""
    part = text[:lo] if keep == "head" else text[-lo:]
    return (part + ellipsis) if keep == "head" else (ellipsis + part)


def trim_history(hist, budget, system_tokens=0, tools_tokens=0):
    """原地把 `hist` 按整轮裁进预算，返回统计。

    返回：{"budget", "used", "dropped_turns", "dropped_msgs"}
    `used` 是裁剪完成后 `system + 工具 schema + 历史` 的估算总量。
    """
    count = msg_tokens
    fixed = int(system_tokens or 0) + int(tools_tokens or 0)
    used = fixed + sum(count(m) for m in hist)
    dropped_turns = 0
    dropped_msgs = 0
    while used > budget:
        # 下一个 user 的位置 = 最老一轮的终点；找不到 ⇒ 只剩当前这一轮，保留
        cut = next((i for i in range(1, len(hist))
                    if hist[i].get("role") == "user"), len(hist))
        if cut >= len(hist):
            break
        for m in hist[:cut]:
            used -= count(m)
        del hist[:cut]
        dropped_msgs += cut
        dropped_turns += 1
    return {
        "budget": int(budget),
        "used": int(used),
        "dropped_turns": dropped_turns,
        "dropped_msgs": dropped_msgs,
    }
