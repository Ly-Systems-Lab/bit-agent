"""上下文回显（context footer）—— 与 AO 控制面 v2.3.1 同步的通用契约。

不绑定任何 harness / 平台（AO Agent 的桥与 CLI 共用同一套规则）。

边界只有三条（换 Agent / 换平台，这三条不变）：

1. **开关归内核统一管**：`.env` 的 `CC_SHOW_USAGE`（默认 1）由内核在追加回执时判定。
   harness 自己返回什么都不该、也不能绕过这个开关；`CC_SHOW_USAGE=0` 只关「回复尾部
   的 footer」，`/status` 的上下文行仍按真实数值显示。
2. **真实数值归具体 harness / 接入方 Agent**：结果里交
   `context_usage = {"used": int, "size": int}`（本轮真实上下文占用 / 窗口大小）。
   拿不到就省略或给 None —— **不许拿累计 token 冒充上下文**。
3. **文案有默认模板，可自定义**：默认参考模板就是 `DEFAULT_TEMPLATE`（下方一行）。
   接入方 Agent 可以按自己的平台 / 风格改这一处模板，或者在结果里直接带
   `usage_footer` 自定义文本（会优先于默认模板渲染）。**不提供 .env / UI 配置项**。

渲染优先级：`res["usage_footer"]`（接入方自定）→ `context_usage` + 默认模板 → 不显示。
任何非法 / 缺失数值一律返回空串，绝不输出假读数。
"""

from common import log

# ⚠️ **默认文案模板（可自定义）**：想换成俏皮风 / 别的平台口吻，就改这一行。
# 可用占位符：{pct}（百分比，如 {pct:.1f}）、{used}/{win}（k/M 缩写）、
# {used_raw}/{size_raw}（原始整数 token 数）。
# 示例：
#   "\n\n> ⚡ 活力值 {pct:.1f}%"
#   "\n\n> 🧠 记忆装载 {pct:.0f}% ({used}/{win})"
#   "\n\n> 🐟 鱼力值 {pct:.1f}% ({used}/{win})"
DEFAULT_TEMPLATE = "\n\n> 📊 上下文 {pct:.1f}% ({used}/{win})"


def _k(n):
    return f"{n / 1_000_000:.1f}M" if n >= 1_000_000 else f"{n / 1000:.1f}k"


def normalize_usage(value):
    """把 `context_usage` 规整成 `{"used": int, "size": int}`；非法返回 None。"""
    if not isinstance(value, dict):
        return None
    try:
        used = int(value.get("used") or 0)
        size = int(value.get("size") or 0)
    except (TypeError, ValueError):
        return None
    if used <= 0 or size <= 0:
        return None
    return {"used": used, "size": size}


def render_footer(used, size, template=None):
    """按模板把真实数值渲染成一行回显；数值非法返回空串。

    模板写坏（占位符拼错等）时退回 `DEFAULT_TEMPLATE`，**不让文案错误拖垮回复**。
    """
    norm = normalize_usage({"used": used, "size": size})
    if not norm:
        return ""
    pct = norm["used"] * 100.0 / norm["size"]
    fields = {
        "pct": pct,
        "used": _k(norm["used"]),
        "win": _k(norm["size"]),
        "used_raw": norm["used"],
        "size_raw": norm["size"],
    }
    tpl = DEFAULT_TEMPLATE if template is None else str(template)
    try:
        return tpl.format(**fields)
    except Exception as e:                         # noqa: BLE001
        log.warning("[context-footer] 自定义模板无效（%s），退回默认模板", e)
        return DEFAULT_TEMPLATE.format(**fields)


def resolve_footer(res, show=True):
    """内核统一入口：从 harness 结果里取回显文本 + /status 用的数值。

    返回 `(footer_text, status_value)`：
    - `show=False`（`CC_SHOW_USAGE=0`）：**永不返回 footer**，但仍返回 status_value，
      这样 `/status` 卡片照常显示上下文占用（只关回复尾部回显）。
    - 文案：优先 harness 自带的 `usage_footer`（接入方自定文案）；
      否则用 `context_usage` + 默认模板渲染；都没有 ⇒ 空串。
    - `status_value`：优先结构化 `context_usage`（dict），旧 harness 只给字符串时退回
      该字符串（给 `/status` 做兼容展示）。
    """
    if not isinstance(res, dict):
        return "", None
    usage = normalize_usage(res.get("context_usage"))
    raw_custom = res.get("usage_footer") or ""
    if not isinstance(raw_custom, str):
        raw_custom = str(raw_custom)
    custom = raw_custom if raw_custom.strip() else ""
    if not show:
        return "", (usage if usage else (custom or None))
    footer = custom
    if not footer and usage:
        footer = render_footer(usage["used"], usage["size"])
    status = usage if usage else (footer or None)
    return footer, status


def usage_summary(value):
    """给 `/status` 的「上下文」行用的一句数值（与文案模板无关）。

    接受 `{"used", "size"}`（新）或旧的字符串（去掉 📊 / `> 上下文` 前缀后原样显示）。
    """
    norm = normalize_usage(value)
    if norm:
        pct = norm["used"] * 100.0 / norm["size"]
        return f"{pct:.1f}% ({_k(norm['used'])}/{_k(norm['size'])})"
    if isinstance(value, str):
        t = value.replace("📊 ", "").strip()
        for prefix in ("> ", "上下文 ", "上下文"):
            if t.startswith(prefix):
                t = t[len(prefix):]
                break
        return t.strip()
    return ""
