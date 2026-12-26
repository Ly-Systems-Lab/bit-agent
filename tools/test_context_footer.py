"""上下文回显通用契约（core/context_footer.py，与 AO v2.3.1 同步）离线测试。

验证边界：
  · 开关归内核统一管：CC_SHOW_USAGE=0 只关回复尾部 footer，/status 仍显示数值
  · harness 只交真实数值 context_usage={used,size}；默认文案由内核模板统一渲染
  · 文案可自定义（改 DEFAULT_TEMPLATE 或结果里带 usage_footer）；不提供配置项
  · 非法 / 缺失数值绝不显示假读数
  · AO Agent 的桥（CoreMixin）与 CLI（CliSession）都走同一套开关/渲染

用法： python -X utf8 tools/test_context_footer.py
"""

import os
import queue
import sys
import threading
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app"))

from core import context_footer as cf            # noqa: E402
from core.bridge_core import CoreMixin           # noqa: E402

FAIL = []


def check(name, cond, extra=""):
    print(f"  {'✅' if cond else '❌'} {name}" + (f"  {extra}" if extra else ""))
    if not cond:
        FAIL.append(name)


def test_render_default_and_custom():
    print("\n== 默认模板 / 自定义文案 ==")
    f = cf.render_footer(5000, 200000)
    check("默认文案逐字契约不变", f == "\n\n> 📊 上下文 2.5% (5.0k/200.0k)", repr(f))
    check("100% 边界", cf.render_footer(200000, 200000)
          == "\n\n> 📊 上下文 100.0% (200.0k/200.0k)")
    check("M 单位", cf.render_footer(1000000, 2000000)
          == "\n\n> 📊 上下文 50.0% (1.0M/2.0M)")

    check("非法数值返回空串",
          cf.render_footer(0, 0) == "" and cf.render_footer(None, None) == ""
          and cf.render_footer(-1, 100) == "" and cf.render_footer("x", 100) == "")

    # 文案自定义：一处模板即可换风格（README 写的是「可自定义」，不做配置项）
    tpl = "\n\n> ⚡ 活力值 {pct:.1f}%"
    check("自定义俏皮模板", cf.render_footer(5000, 200000, template=tpl)
          == "\n\n> ⚡ 活力值 2.5%")
    check("模板可用原始 token 数",
          cf.render_footer(5000, 200000, template="{used_raw}/{size_raw}")
          == "5000/200000")
    check("模板写坏退回默认（不拖垮回复）",
          cf.render_footer(5000, 200000, template="{no_such_key}")
          == "\n\n> 📊 上下文 2.5% (5.0k/200.0k)")


def test_resolve_contract():
    print("\n== 内核统一入口 resolve_footer ==")
    res = {"context_usage": {"used": 5000, "size": 200000}}
    footer, status = cf.resolve_footer(res, show=True)
    check("只交真实数值 ⇒ 默认模板渲染",
          footer == "\n\n> 📊 上下文 2.5% (5.0k/200.0k)", repr(footer))
    check("status 保留结构化数值", status == {"used": 5000, "size": 200000}, repr(status))

    # 接入方 Agent 自定义文案：提供 usage_footer 优先于默认渲染
    res_custom = dict(res, usage_footer="\n\n> 🐟 鱼力值 2.5%")
    footer2, status2 = cf.resolve_footer(res_custom, show=True)
    check("自定义文案优先", footer2 == "\n\n> 🐟 鱼力值 2.5%", repr(footer2))
    check("自定义文案不影响 /status 真实数值",
          status2 == {"used": 5000, "size": 200000}, repr(status2))

    # 旧 harness 只返回字符串：仍可用，且受内核开关约束
    legacy = {"usage_footer": "\n\n> 📊 上下文 2.5% (5.0k/200.0k)"}
    f_leg, s_leg = cf.resolve_footer(legacy, show=True)
    check("旧 harness 字符串字段兼容", f_leg.startswith("\n\n> 📊 上下文"), repr(f_leg))
    check("旧字符串也能进 /status", isinstance(s_leg, str) and "2.5%" in s_leg, repr(s_leg))

    # 开关（内核统一）
    f_off, s_off = cf.resolve_footer(res, show=False)
    check("CC_SHOW_USAGE=0 ⇒ 不返回 footer", f_off == "", repr(f_off))
    check("CC_SHOW_USAGE=0 ⇒ 仍返回数值给 /status",
          s_off == {"used": 5000, "size": 200000}, repr(s_off))
    f_off2, _ = cf.resolve_footer(res_custom, show=False)
    check("CC_SHOW_USAGE=0 ⇒ 自定义文案也不显示", f_off2 == "", repr(f_off2))

    # 缺失 / 非法
    check("没有数值也没文案 ⇒ 空", cf.resolve_footer({}, show=True) == ("", None))
    check("非法数值 ⇒ 空",
          cf.resolve_footer({"context_usage": {"used": 0, "size": 200000}},
                            show=True) == ("", None))


def test_claude_extraction():
    print("\n== Claude result → context_usage（harness 侧抽取） ==")
    from core.runner import claude_context_usage
    data = {"modelUsage": {
        "m": {"contextWindow": 200000},
        "m[1m]": {"contextWindow": 1000000},
    }}
    usage = {"input_tokens": 75700}
    u = claude_context_usage(data, usage, "m", want_model="m[1M]")
    check("按请求模型取窗口（[1m] ⇒ 1.0M）",
          u == {"used": 75700, "size": 1000000}, repr(u))
    u2 = claude_context_usage(data, usage, "m", want_model="m")
    check("基础模型 ⇒ 200k", u2 == {"used": 75700, "size": 200000}, repr(u2))
    check("没有 last_usage ⇒ None（不拿累计值冒充）",
          claude_context_usage(data, None, "m") is None)


class StubBridge(CoreMixin):
    """只装 `_report` / `_status_pairs` 用到的那点状态。"""

    def __init__(self, show=True):
        self.show_usage = show
        self._last_usage = {}
        self._stopped_by_deny = {}
        self._job_lock = threading.Lock()
        self._current = {}
        self._q = queue.Queue(maxsize=10)
        self.runner = types.SimpleNamespace(
            timeout=600, perm_mode="dontAsk", live_model=lambda: "m")
        self.store = types.SimpleNamespace(
            get_session=lambda chatid, userid, cwd: (None, cwd),
            save_session=lambda *a, **k: None)
        self.cc_cwd = "/tmp"
        self.platform_name = "test"
        self.sent = []

    def _finish(self, st, chatid, chat_type, msg, since=None):
        self.sent.append(msg)

    def _mode_get(self, chatid, chat_type):
        return "inherit"

    def _cwd_for(self, chat_type):
        return "/tmp"


def _result(**kw):
    res = {"fatal": False, "timed_out": False, "stopped": False, "is_error": False,
           "subtype": "success", "rc": 0, "text": "ok", "denials": [],
           "context_usage": {"used": 5000, "size": 200000}}
    res.update(kw)
    return res


def test_bridge_integration():
    print("\n== 回执集成：开关只关尾部；/status 行照常显示 ==")
    job = {"chatid": "cid", "chat_type": 2, "userid": "u1", "text": "x"}

    b_on = StubBridge(show=True)
    b_on._report(job, _result(), "/tmp", None)
    check("默认开启：回复尾部有上下文回显",
          b_on.sent[-1].endswith("\n\n> 📊 上下文 2.5% (5.0k/200.0k)"),
          repr(b_on.sent[-1][-40:]))
    status_on = dict(b_on._status_pairs("cid", 2, "u1"))["上下文"]
    check("/status 行显示真实数值（不带 > / 上下文 前缀）",
          status_on == "2.5% (5.0k/200.0k)", repr(status_on))

    b_off = StubBridge(show=False)
    b_off._report(job, _result(), "/tmp", None)
    check("CC_SHOW_USAGE=0：回复尾部没有 footer",
          b_off.sent[-1] == "ok", repr(b_off.sent[-1]))
    status_off = dict(b_off._status_pairs("cid", 2, "u1"))["上下文"]
    check("CC_SHOW_USAGE=0：/status 上下文行仍显示数值",
          status_off == "2.5% (5.0k/200.0k)", repr(status_off))

    # 另一个窗口的数值（本地 / 云端 / Claude 同一路径、同一开关）
    b_other_off = StubBridge(show=False)
    b_other_off._report(job, _result(context_usage={"used": 11900, "size": 1000000}),
                        "/tmp", None)
    check("其他 harness 的数值同样受开关约束", b_other_off.sent[-1] == "ok",
          repr(b_other_off.sent[-1]))
    check("对应窗口的 /status 仍显示数值",
          dict(b_other_off._status_pairs("cid", 2, "u1"))["上下文"]
          == "1.2% (11.9k/1.0M)")

    # 自定义文案走内核追加（仍受开关约束）
    b_custom = StubBridge(show=True)
    b_custom._report(job, _result(usage_footer="\n\n> 🧠 记忆装载 2.5%"), "/tmp", None)
    check("自定义文案生效", b_custom.sent[-1].endswith("\n\n> 🧠 记忆装载 2.5%"),
          repr(b_custom.sent[-1][-30:]))

    # 远程回执也走同一条开关（只验 footer 有无）
    f = StubBridge(show=False)
    f._remote_result = lambda job, text, is_error=False, stopped=False: f.sent.append(text)
    f._report_remote({"chatid": "remote:win", "chat_type": 9, "userid": "remote:win"},
                     _result(), "/tmp", "")
    check("远程回执也受内核开关约束", f.sent[-1] == "ok", repr(f.sent[-1]))

    # usage_summary 兼容旧字符串（/status 从老格式里取数值）
    check("usage_summary 兼容旧字符串",
          cf.usage_summary("📊 上下文 783.8% (7.8M/1.0M)") == "783.8% (7.8M/1.0M)",
          repr(cf.usage_summary("📊 上下文 783.8% (7.8M/1.0M)")))


def test_cli_integration():
    print("\n== CLI：开关只关尾部；/status 上下文行仍显示 ==")
    import io as _io
    import cli

    class FakeRunner:
        def __init__(self):
            self.kwargs = {}

        def run(self, prompt, session_id, cwd, on_progress=None, extra_env=None):
            return {"ok": True, "text": "ok", "is_error": False,
                    "stopped": False, "timed_out": False,
                    "context_usage": {"used": 5000, "size": 200000},
                    "usage_footer": ""}

        def clear_stop(self):
            pass

        def kill_current(self):
            return True

    def make_edge():
        runner = FakeRunner()
        prof = types.SimpleNamespace(id="local", display_label="本地 AI (Ollama)",
                                     model="qwen3:4b", num_ctx=8192,
                                     num_predict=512, summary=False)
        edge = types.SimpleNamespace(
            runner=runner,
            model_manager=types.SimpleNamespace(current=lambda: prof),
            persona_manager=types.SimpleNamespace(
                current_id=lambda: "default", current_label=lambda: "默认"),
            memory_manager=types.SimpleNamespace(
                count=lambda: 0, path="mem.json"),
            web_service=None)
        return edge

    e_on = make_edge()
    s_on = cli.CliSession(e_on, session_id="cli-on", out=_io.StringIO(),
                          err=_io.StringIO(), cwd=".", show_usage=True)
    out, code = s_on.handle_line("你好", single_shot=True)
    check("CLI 默认开启：尾部渲染默认模板",
          out == "ok\n\n> 📊 上下文 2.5% (5.0k/200.0k)" and code == 0, repr(out))
    st_on, _ = s_on.handle_line("/status")
    check("CLI /status 显示真实数值",
          "上下文：2.5% (5.0k/200.0k)" in st_on, repr(st_on[:160]))

    e_off = make_edge()
    s_off = cli.CliSession(e_off, session_id="cli-off", out=_io.StringIO(),
                           err=_io.StringIO(), cwd=".", show_usage=False)
    out2, _ = s_off.handle_line("你好", single_shot=True)
    check("CLI CC_SHOW_USAGE=0：尾部没有 footer", out2 == "ok", repr(out2))
    st_off, _ = s_off.handle_line("/status")
    check("CLI CC_SHOW_USAGE=0：/status 上下文行仍显示数值",
          "上下文：2.5% (5.0k/200.0k)" in st_off, repr(st_off[:160]))


def main():
    test_render_default_and_custom()
    test_resolve_contract()
    test_claude_extraction()
    test_bridge_integration()
    test_cli_integration()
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
