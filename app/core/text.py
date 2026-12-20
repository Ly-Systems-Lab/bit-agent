"""文本后处理：按字节切分、上下文用量 footer、resume 失败判据。

这里**只做纯字符串运算**，不碰网络、不碰数据库 ⇒ 可单独测、可被任何平台复用。
⚠️ `chunk_md` 的默认上限是**调用方给的**（企微 20480 字节），不是本模块的假设。
"""

import re

def _hard_split(s, limit):
    """按 UTF-8 字节硬切，绝不切开一个字符。"""
    out, cur, n = [], [], 0
    for ch in s:
        b = len(ch.encode("utf-8"))
        if n + b > limit and cur:
            out.append("".join(cur))
            cur, n = [], 0
        cur.append(ch)
        n += b
    if cur:
        out.append("".join(cur))
    return out


def split_half(s):
    """按 UTF-8 字节尽量对半切（绝不切开一个字符）。切不动就原样返回。"""
    total = len(s.encode("utf-8"))
    if total < 1024:
        return [s]
    target = total // 2
    acc = 0
    for i, ch in enumerate(s):
        acc += len(ch.encode("utf-8"))
        if acc >= target:
            head, tail = s[:i + 1], s[i + 1:]
            return [head, tail] if head and tail else [s]
    return [s]


def chunk_md(text, limit_bytes=18000, reserve=24):
    """按 **UTF-8 字节**切分（不是字符数 —— 中文 3 字节/字）。优先在段落处切。"""
    lim = max(256, limit_bytes - reserve)
    if len((text or "").encode("utf-8")) <= lim:
        return [text or ""]
    paras = re.split(r"(\n{2,})", text)
    chunks, cur, cur_b = [], "", 0
    for p in paras:
        pb = len(p.encode("utf-8"))
        if pb > lim:
            if cur:
                chunks.append(cur)
                cur, cur_b = "", 0
            pieces = _hard_split(p, lim)
            # 除最后一片外都已塞满，直接落定；**最后一片留作当前片**，
            # 后面的段落还能接上 —— 否则会多出一条只含尾声（比如一行 END 标记）的
            # 空荡荡的留言（实测 21KB 被切成 17976 + 2957 + 35 三片）。
            chunks.extend(pieces[:-1])
            cur = pieces[-1]
            cur_b = len(cur.encode("utf-8"))
            continue
        if cur_b + pb > lim:
            chunks.append(cur)
            cur, cur_b = "", 0
        cur += p
        cur_b += pb
    if cur:
        chunks.append(cur)
    return chunks or [""]


# 上下文回显已抽成通用契约：`core/context_footer.py`；
# Claude 的 result 抽取在 `core/runner.py`（具体 harness 的适配不放进通用契约）。
# 这里保留旧的 `usage_footer()` 入口，老调用方（单测 / 下游适配器）不用改。
def usage_footer(data, last_usage=None, last_model=None, want_model=None,
                 template=None):
    """兼容旧入口：Claude result → 默认/自定义模板回显文本。"""
    from core.context_footer import render_footer
    from core.runner import claude_context_usage
    u = claude_context_usage(data, last_usage, last_model, want_model)
    return render_footer(u["used"], u["size"], template=template) if u else ""


def _looks_like_resume_failure(text):
    t = (text or "").lower()
    return any(s in t for s in ("no conversation found", "session not found",
                                "could not find session", "invalid session"))


def safe_to_retry_resume(res):
    """resume 失效时，**这一轮能不能安全重跑**？返回 (ok, 原因)。

    判据是"第一轮到底动没动手"，不是"错误文本像不像"（2026-10-29 复核 #3）：
      · `tools > 0`        —— 调过工具，可能已经改了文件 / 提交过 / 发过消息
      · `stream_failed`    —— 流断了，执行到哪一步不知道
      · `stopped`          —— 被 `/stop` 打断过
      · `timed_out`        —— 超时过，可能已执行了一部分
    占任意一条就**不能**重跑：重跑 = 把整条指令再执行一遍 ⇒ 副作用重复
    （重复写入、重复提交、重复调外部服务）。宁可让用户自己核实后再发。
    """
    if not (res.get("is_error") and _looks_like_resume_failure(res.get("text") or "")):
        return False, "不是 resume 失效"
    if res.get("tools"):
        return False, f"本轮已执行 {res['tools']} 次工具调用"
    if res.get("stream_failed"):
        return False, "流中断，结果未知"
    if res.get("stopped"):
        return False, "本轮被 /stop 打断过"
    if res.get("timed_out"):
        return False, "本轮超时过"
    return True, "确认这一轮没动手"
