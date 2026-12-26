# -*- coding: utf-8 -*-
"""轻量 CLI + 共享装配层（v2）离线单测：**不联网**。

覆盖：
  1. 共享装配 `core/edge_app.build_edge_agent`：本地/云端档案选择、路径覆盖、
     MQTT/超时配置、联网搜索开关、与控制面 CC_HARNESS=claude 的兼容
  2. `bridge.py` 与 `cli.py` 共用同一套装配（源码结构判据；CLI 不依赖桥/平台）
  3. CLI 原生命令转发：/help /model /persona /memory /new /status /stop /quit
  4. CLI 对话流程：进度走 stderr、footer、错误/空回复/停止、Ctrl+C 中断、
     clear_stop 每轮调用、斜杠命令不进模型
  5. REPL 与单次模式（run_repl / run_single / main 基本参数）
  6. EdgeAgentRunner 把 KeyboardInterrupt 转给内层 kill_current

用法： python -X utf8 tools/test_cli.py
"""

import inspect
import io
import os
import shutil
import sys
import tempfile
import types
from contextlib import redirect_stderr, redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app"))

import cli  # noqa: E402
import bridge  # noqa: E402
from core.agent_models import ModelProfile  # noqa: E402
from core.agent_runner import EdgeAgentRunner  # noqa: E402
from core.edge_app import EdgeApp, build_edge_agent  # noqa: E402
from core.harness_edge import EdgeRunner  # noqa: E402

FAIL = []


def check(name, cond, extra=""):
    print(f"  {'✅' if cond else '❌'} {name}" + (f"  {extra}" if extra else ""))
    if not cond:
        FAIL.append(name)


def mk_getters(cfg_map):
    def get(key, default=""):
        v = cfg_map.get(key)
        if v is None or v == "":
            return default
        return v

    def get_int(key, default):
        try:
            return int(float(get(key, str(default))))
        except (TypeError, ValueError):
            return default

    def get_bool(key, default=True):
        v = str(get(key, "1" if default else "0")).strip().lower()
        return v not in ("0", "false", "no", "off", "")

    return get, get_int, get_bool


def make_edge(tmp, extra=None, env=None):
    base = {
        "CC_AGENT_MODELS_FILE": os.path.join(tmp, "data", "agent_models.json"),
        "CC_PERSONA_FILE": os.path.join(tmp, "data", "persona.json"),
        "CC_MEMORY_FILE": os.path.join(tmp, "data", "memory.json"),
    }
    if extra:
        base.update(extra)
    get, gi, gb = mk_getters(base)
    return build_edge_agent(get, gi, gb, env=env if env is not None else {},
                            root=tmp)


class FakeRunner:
    """替代 EdgeAgentRunner：记录调用并返回预设结果 / 抛预设异常。"""

    def __init__(self, results=None, exc=None):
        self.results = list(results or [])
        self.exc = exc
        self.calls = []
        self.cleared = 0
        self.killed = 0
        self.mqtt_host = "127.0.0.1"
        self.mqtt_port = 1883
        self.mqtt_ack_timeout = 30

    def clear_stop(self):
        self.cleared += 1
        return None

    def kill_current(self):
        self.killed += 1
        return True

    def model_command(self, arg, actor=""):
        self.calls.append({"model_command": arg, "actor": actor})
        return f"MODEL[{arg}][{actor}]"

    def run(self, prompt, session_id, cwd, on_progress=None, extra_env=None):
        self.calls.append({"prompt": prompt, "session_id": session_id,
                           "cwd": cwd})
        if on_progress:
            try:
                on_progress("调用工具 device_control", 1)
            except Exception:                      # noqa: BLE001
                pass
        if self.exc is not None:
            raise self.exc
        if self.results:
            return self.results.pop(0)
        return {"ok": True, "text": "好的", "is_error": False,
                "stopped": False, "timed_out": False, "usage_footer": ""}


def test_build_edge_agent():
    print("\n== 共享装配 build_edge_agent ==")
    tmp = tempfile.mkdtemp(prefix="bt_cli_")
    try:
        edge = make_edge(tmp)
        check("返回 EdgeApp", isinstance(edge, EdgeApp))
        cur = edge.model_manager.current()
        check("默认档案 local（ollama）", cur.id == "local"
              and cur.harness == "ollama", f"{cur.id}/{cur.harness}")
        check("默认模型/端点来自 .env 缺省",
              cur.model == "qwen3:4b"
              and cur.base_url == "http://127.0.0.1:11434")
        check("默认窗口/输出预留", cur.num_ctx == 8192 and cur.num_predict == 512)
        check("人格默认 default",
              edge.persona_manager.current_id() == "default")
        check("长期记忆为空", edge.memory_manager.count() == 0)
        check("联网搜索默认不启用", edge.web_service is None)
        check("外置记忆默认不启用", edge.ragbox_service is None)
        check("runner 是 EdgeAgentRunner",
              isinstance(edge.runner, EdgeAgentRunner))
        check("runner 拿到同一组 manager",
              edge.runner.manager is edge.model_manager
              and edge.runner.persona_manager is edge.persona_manager
              and edge.runner.memory_manager is edge.memory_manager
              and edge.runner.web_service is edge.web_service
              and edge.runner.ragbox_service is edge.ragbox_service)
        check("默认 data 路径落在 root 下",
              edge.model_manager.path == os.path.join(tmp, "data",
                                                      "agent_models.json")
              and edge.persona_manager.path == os.path.join(tmp, "data",
                                                            "persona.json")
              and edge.memory_manager.path == os.path.join(tmp, "data",
                                                           "memory.json"))
        check("模型档案文件已初始化落盘",
              os.path.isfile(os.path.join(tmp, "data", "agent_models.json")))

        # 配置覆盖
        tmp2 = tempfile.mkdtemp(prefix="bt_cli2_")
        try:
            edge2 = make_edge(tmp2, {
                "CC_MQTT_HOST": "10.0.0.9", "CC_MQTT_PORT": "1884",
                "CC_TIMEOUT_SEC": "42", "CC_MQTT_ACK_TIMEOUT": "7",
                "CC_MQTT_USER": "agent", "CC_MQTT_PASSWORD": "pw-test",
                "CC_MQTT_CA": "certs/ca.crt",
                "CC_MQTT_CERT": "certs/client.crt",
                "CC_MQTT_KEY": "certs/client.key",
                "CC_OLLAMA_MODEL": "qwen3:8b",
                "CC_OLLAMA_NUM_CTX": "16384",
            })
            check("MQTT/超时配置透传给 runner",
                  edge2.runner.mqtt_host == "10.0.0.9"
                  and edge2.runner.mqtt_port == 1884
                  and edge2.runner.timeout == 42
                  and edge2.runner.mqtt_ack_timeout == 7)
            check("MQTT TLS/账号配置透传且相对路径按 root 解析",
                  edge2.runner.mqtt_user == "agent"
                  and edge2.runner.mqtt_password == "pw-test"
                  and edge2.runner.mqtt_ca == os.path.join(tmp2, "certs", "ca.crt")
                  and edge2.runner.mqtt_cert == os.path.join(tmp2, "certs", "client.crt")
                  and edge2.runner.mqtt_key == os.path.join(tmp2, "certs", "client.key"))
            check("Ollama 模型/窗口来自配置",
                  edge2.model_manager.current().model == "qwen3:8b"
                  and edge2.model_manager.current().num_ctx == 16384)
        finally:
            shutil.rmtree(tmp2, ignore_errors=True)

        # 云端副线
        tmp3 = tempfile.mkdtemp(prefix="bt_cli3_")
        try:
            env = {"CC_CLOUD_API_KEY": "sk-test-key"}
            edge3 = make_edge(tmp3, {
                "CC_HARNESS": "openai",
                "CC_CLOUD_BASE_URL": "https://example.invalid/v1",
                "CC_CLOUD_MODEL": "glm-4-flash",
                "CC_CLOUD_NUM_CTX": "65536",
            }, env=env)
            c3 = edge3.model_manager.current()
            check("CC_HARNESS=openai ⇒ 默认 cloud 档案",
                  c3.id == "cloud" and c3.harness == "openai"
                  and c3.model == "glm-4-flash"
                  and c3.base_url == "https://example.invalid/v1",
                  f"{c3.id}/{c3.harness}/{c3.model}")
            check("云端 key 从 env 表解析",
                  edge3.runner._resolve_api_key(c3) == "sk-test-key")
            check("云端档案存在 local + cloud",
                  {p.id for p in edge3.model_manager.profiles()} == {"local",
                                                                     "cloud"})
        finally:
            shutil.rmtree(tmp3, ignore_errors=True)

        # 控制面 CC_HARNESS=claude 不拒绝启动，落本地主线
        tmp4 = tempfile.mkdtemp(prefix="bt_cli4_")
        try:
            edge4 = make_edge(tmp4, {"CC_HARNESS": "claude"})
            check("CC_HARNESS=claude ⇒ 仍装配 AO Agent，默认 local",
                  edge4.model_manager.current().id == "local")
        finally:
            shutil.rmtree(tmp4, ignore_errors=True)

        # 联网搜索
        tmp5 = tempfile.mkdtemp(prefix="bt_cli5_")
        try:
            edge5 = make_edge(tmp5, {"CC_SEARCH_PROVIDER": "searxng"})
            check("配置 CC_SEARCH_PROVIDER=searxng ⇒ web_service 启用",
                  edge5.web_service is not None
                  and edge5.web_service.provider_name == "searxng")
            check("runner 拿到同一个 web_service",
                  edge5.runner.web_service is edge5.web_service)
            edge6 = make_edge(tmp5, {
                "CC_SEARCH_PROVIDER": "searxng", "CC_WEB_SEARCH": "0"})
            check("CC_WEB_SEARCH=0 ⇒ 显式关闭",
                  edge6.web_service is None)

            # 外置记忆（RAGBox）
            edge7 = make_edge(tmp5, {
                "CC_RAGBOX_BIN": "C:/RAGBox/bin/ragbox.py"})
            check("配置 CC_RAGBOX_BIN ⇒ ragbox_service 启用",
                  edge7.ragbox_service is not None
                  and edge7.ragbox_service.python == "python")
            check("runner 拿到同一个 ragbox_service",
                  edge7.runner.ragbox_service is edge7.ragbox_service)
            edge8 = make_edge(tmp5, {
                "CC_RAGBOX_BIN": "C:/RAGBox/bin/ragbox.py",
                "CC_RAGBOX": "0"})
            check("CC_RAGBOX=0 ⇒ 显式关闭",
                  edge8.ragbox_service is None)
        finally:
            shutil.rmtree(tmp5, ignore_errors=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_single_source_assembly():
    print("\n== 桥与 CLI 共用同一套装配 ==")
    bsrc = inspect.getsource(bridge.main)
    check("bridge.main 调用 build_edge_agent",
          "build_edge_agent(cfg, cfg_int, cfg_bool" in bsrc)
    check("bridge.main 不再自己 new EdgeAgentRunner",
          "EdgeAgentRunner(" not in bsrc)
    csrc = inspect.getsource(cli)
    check("cli 调用 build_edge_agent", "build_edge_agent(" in csrc)
    check("cli 不依赖桥/平台模块",
          "import bridge" not in csrc and "from platforms" not in csrc
          and "from core.bridge_core" not in csrc)


def test_cli_commands():
    print("\n== CLI 原生命令 ==")
    tmp = tempfile.mkdtemp(prefix="bt_cli_cmd_")
    try:
        edge = make_edge(tmp)
        out, err = io.StringIO(), io.StringIO()
        sess = cli.CliSession(edge, session_id="cli-unit", out=out, err=err,
                              cwd=tmp)

        check("空行忽略", sess.handle_line("   ") == ("", None))

        t, c = sess.handle_line("/help")
        check("/help 返回帮助", "AO Agent 轻量 CLI" in t
              and "/memory" in t and "/model" in t, )
        check("/help 不退出", c is None)
        check("/h 等价", "/status" in sess.handle_line("/h")[0])

        t, c = sess.handle_line("/quit")
        check("/quit ⇒ 再见 + 退出码 0", "再见" in t and c == 0)
        t, c = sess.handle_line("/exit")
        check("/exit 等价", "再见" in t and c == 0)

        t, _ = sess.handle_line("/foo")
        check("未知斜杠命令报错且不进模型",
              "未知命令" in t and "`/foo`" in t
              and all("prompt" not in x for x in getattr(edge.runner, "calls", [])))

        t, _ = sess.handle_line("/stop")
        check("/stop 提示 Ctrl+C", "Ctrl+C" in t and "没有在途请求" in t)

        # /model（真实 transfer）
        t, _ = sess.handle_line("/model")
        check("/model 列表", "当前模型档案" in t and "local" in t)
        t, _ = sess.handle_line("/model 99")
        check("/model 越界报错", "不在" in t)
        t, _ = sess.handle_line("/model nonexistent")
        check("/model 未知档案报错", "没有名为" in t)

        # /persona
        t, _ = sess.handle_line("/persona")
        check("/persona 列表", "当前人格" in t and "default" in t
              and "warm" in t)
        t, _ = sess.handle_line("/persona warm")
        check("/persona 切到温柔", "温柔" in t
              and edge.persona_manager.current_id() == "warm")
        t, _ = sess.handle_line("/persona set 你是一只安静的小猫。")
        check("/persona set 自定义并启用",
              edge.persona_manager.current_id() == "custom"
              and "小猫" in edge.persona_manager.current_prompt())
        check("人格写入 actor=cli",
              edge.persona_manager.snapshot().get("updated_by") == "cli")
        t, _ = sess.handle_line("/persona reset")
        check("/persona reset 回默认",
              edge.persona_manager.current_id() == "default" and "默认" in t)
        t, _ = sess.handle_line("/persona 不存在")
        check("/persona 未知名字报错", "没有名为" in t)

        # /memory
        t, _ = sess.handle_line("/memory add 我早上喜欢喝美式咖啡，不加糖。")
        check("/memory add 写入", "已记住" in t
              and edge.memory_manager.count() == 1)
        check("记忆写入 actor=cli",
              edge.memory_manager.snapshot().get("updated_by") == "cli")
        t, _ = sess.handle_line("/memory")
        check("/memory 列表", "美式咖啡" in t and "m1" in t)
        t, _ = sess.handle_line("/memory search 咖啡")
        check("/memory search 命中", "美式咖啡" in t and "命中" in t)
        t, _ = sess.handle_line("/memory clear")
        check("/memory clear 先警告确认", "确认" in t and "clear confirm" in t
              and edge.memory_manager.count() == 1)
        t, _ = sess.handle_line("/memory clear confirm")
        check("/memory clear confirm 清空", edge.memory_manager.count() == 0
              and "已清空" in t)
        t, _ = sess.handle_line("/memory bogus")
        check("/memory 未知子命令报错", "未知子命令" in t)

        # /new
        old_sid = sess.session_id
        t, c = sess.handle_line("/new")
        check("/new 换会话 id 且不退出",
              sess.session_id != old_sid and sess.session_id.startswith("cli-")
              and c is None and "已开新会话" in t)
        check("人格/记忆不受 /new 影响",
              edge.persona_manager.current_id() == "default"
              and edge.memory_manager.count() == 0)

        # /status
        t, _ = sess.handle_line("/status")
        check("/status 包含关键项",
              all(k in t for k in ("模型：local", "人格：default",
                                   "长期记忆：0 条", "联网搜索：未启用",
                                   "外置记忆：未启用",
                                   "设备控制：未启用",
                                   "工具：remember",
                                   f"会话：{sess.session_id}"))
              and "device_control" not in t)

        # 异常与未启用
        orig_pm = edge.persona_manager
        edge.persona_manager = None
        t, _ = sess.handle_line("/persona")
        check("persona_manager=None ⇒ 如实说明", "没有启用" in t)
        edge.persona_manager = types.SimpleNamespace(
            command=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
        t, _ = sess.handle_line("/persona")
        check("manager 异常被捕获", "⚠️ 处理 /persona 时出错" in t
              and "RuntimeError" in t)
        edge.persona_manager = orig_pm

        # 联网搜索启用时的 /status
        tmp2 = tempfile.mkdtemp(prefix="bt_cli_cmd2_")
        try:
            edge2 = make_edge(tmp2, {"CC_SEARCH_PROVIDER": "searxng"})
            edge2.runner = FakeRunner()
            s2 = cli.CliSession(edge2, session_id="s2", out=io.StringIO(),
                                err=io.StringIO())
            t, _ = s2.handle_line("/status")
            check("搜索启用后 /status 与工具列表更新",
                  "联网搜索：已启用 · provider=searxng" in t
                  and "web_search / web_fetch" in t)
        finally:
            shutil.rmtree(tmp2, ignore_errors=True)

        # 外置记忆启用时的 /status
        tmp3 = tempfile.mkdtemp(prefix="bt_cli_cmd3_")
        try:
            edge3 = make_edge(tmp3, {
                "CC_RAGBOX_BIN": "C:/RAGBox/bin/ragbox.py"})
            edge3.runner = FakeRunner()
            s3 = cli.CliSession(edge3, session_id="s3", out=io.StringIO(),
                                err=io.StringIO())
            t, _ = s3.handle_line("/status")
            check("外置记忆启用后 /status 与工具列表更新",
                  "外置记忆：已启用" in t
                  and "ragbox_locate / ragbox_chunk" in t)
        finally:
            shutil.rmtree(tmp3, ignore_errors=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_cli_chat():
    print("\n== CLI 对话流程 ==")
    tmp = tempfile.mkdtemp(prefix="bt_cli_chat_")
    try:
        edge = make_edge(tmp)
        fr = FakeRunner(results=[
            {"ok": True, "text": "你好呀！", "is_error": False,
             "stopped": False, "timed_out": False,
             "usage_footer": "\n\n> 📊 上下文 1.0% (80/8.0k)"},
            {"ok": False, "text": "❌ 模型不可用", "is_error": True,
             "stopped": False, "timed_out": False, "usage_footer": ""},
            {"ok": False, "text": "", "is_error": False, "stopped": True,
             "timed_out": False, "usage_footer": ""},
            {"ok": True, "text": "", "is_error": False, "stopped": False,
             "timed_out": False, "usage_footer": ""},
        ])
        edge.runner = fr
        out, err = io.StringIO(), io.StringIO()
        sess = cli.CliSession(edge, session_id="cli-chat", out=out, err=err,
                              cwd=tmp)

        t, c = sess.handle_line("你好", single_shot=True)
        check("正常回复 + footer 合并", "你好呀！" in t
              and "📊 上下文" in t and c == 0)
        check("run 收到 prompt/session/cwd",
              fr.calls[-1] == {"prompt": "你好", "session_id": "cli-chat",
                               "cwd": tmp})
        check("每轮先 clear_stop", fr.cleared == 1)
        check("工具进度写到 stderr（不是 stdout）",
              "device_control" in err.getvalue() and "device_control" not in t)

        t, c = sess.handle_line("再问一次", single_shot=True)
        check("第二轮仍 clear_stop", fr.cleared == 2)
        check("错误结果 ⇒ 退出码 1 且文本透传",
              c == 1 and "模型不可用" in t)

        t, c = sess.handle_line("停止项", single_shot=True)
        check("stopped ⇒ 中断文案", t == "⏹ 已中断在途请求。" and c == 1)

        t, c = sess.handle_line("空回复", single_shot=True)
        check("空文本非错误 ⇒ 占位文案", t == "（没有返回内容）" and c == 0)

        # 未知斜杠命令不进模型
        n_before = len(fr.calls)
        sess.handle_line("/nope")
        check("斜杠命令不调用 runner.run", len(fr.calls) == n_before)

        # 斜杠 /model 走 runner.model_command
        t, _ = sess.handle_line("/model 2")
        check("/model 转发给 runner.model_command",
              t == "MODEL[2][cli]" and fr.calls[-1]["model_command"] == "2")

        # Ctrl+C（交互模式 ⇒ 继续；单次 ⇒ 130）
        edge.runner = FakeRunner(exc=KeyboardInterrupt())
        sess2 = cli.CliSession(edge, session_id="s-ctrlc", out=io.StringIO(),
                               err=io.StringIO(), cwd=tmp)
        t, c = sess2.handle_line("打断我")
        check("交互模式 Ctrl+C ⇒ 中断文案且继续",
              t == "⏹ 已中断在途请求。" and c is None
              and edge.runner.killed == 1)
        t, c = sess2.handle_line("再打断", single_shot=True)
        check("单次模式 Ctrl+C ⇒ 退出码 130",
              t == "⏹ 已中断在途请求。" and c == 130
              and edge.runner.killed == 2)

        # runner 抛普通异常
        edge.runner = FakeRunner(exc=RuntimeError("网络炸了"))
        sess3 = cli.CliSession(edge, session_id="s-err", out=io.StringIO(),
                               err=io.StringIO(), cwd=tmp)
        t, c = sess3.handle_line("hi", single_shot=True)
        check("普通异常被捕获（单次 ⇒ 1）",
              "⚠️ 处理消息时出错" in t and "网络炸了" in t and c == 1)
        t, c = sess3.handle_line("hi")
        check("普通异常（交互 ⇒ 不退出）", "网络炸了" in t and c is None)

        # runner 返回非 dict
        class BadRunner(FakeRunner):
            def run(self, *a, **k):
                return "oops"

        edge.runner = BadRunner()
        sess4 = cli.CliSession(edge, session_id="s-bad", out=io.StringIO(),
                               err=io.StringIO(), cwd=tmp)
        t, c = sess4.handle_line("hi", single_shot=True)
        check("非 dict 结果 ⇒ 明确报错", "意外的结果" in t and c == 1)

        # 长期记忆自动注入不是工具调用，CLI 用独立 stderr 提示显示命中
        edge.memory_manager.add("用户喜欢喝美式咖啡，不加糖。")
        edge.runner = FakeRunner()
        out5, err5 = io.StringIO(), io.StringIO()
        sess5 = cli.CliSession(edge, session_id="s-mem", out=out5, err=err5,
                               cwd=tmp)
        sess5.handle_line("我该喝什么咖啡")
        check("CLI 显示长期记忆注入证据（stderr 独立提示）",
              "长期记忆命中：m1" in err5.getvalue(),
              repr(err5.getvalue()))
        err6 = io.StringIO()
        sess6 = cli.CliSession(edge, session_id="s-mem2", out=io.StringIO(),
                               err=err6, cwd=tmp)
        sess6.handle_line("量子力学是什么")
        check("无关提问不显示长期记忆提示",
              "长期记忆" not in err6.getvalue())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_cli_repl_and_main():
    print("\n== REPL / 单次模式 / main 参数 ==")
    tmp = tempfile.mkdtemp(prefix="bt_cli_repl_")
    try:
        edge = make_edge(tmp)
        edge.runner = FakeRunner(results=[
            {"ok": True, "text": "收到啦", "is_error": False,
             "stopped": False, "timed_out": False, "usage_footer": ""},
        ])
        out, err = io.StringIO(), io.StringIO()
        sess = cli.CliSession(edge, session_id="cli-repl", out=out, err=err,
                              cwd=tmp)
        rc = cli.run_repl(sess, stdout=out,
                          stdin=io.StringIO("/status\n你好\n/quit\n"))
        text = out.getvalue()
        check("REPL 正常退出码 0", rc == 0)
        check("REPL 打横幅/状态/帮助提示",
              "AO Agent 轻量 CLI" in text and "输入 /help" in text
              and "模型：local" in text)
        check("REPL 回显对话结果与再见",
              "收到啦" in text and "再见。" in text)

        out2 = io.StringIO()
        sess2 = cli.CliSession(edge, session_id="cli-eof", out=out2,
                               err=io.StringIO(), cwd=tmp)
        rc2 = cli.run_repl(sess2, stdout=out2, stdin=io.StringIO(""))
        check("REPL 遇 EOF 正常退出", rc2 == 0)

        # 单次模式输出
        edge.runner = FakeRunner(results=[
            {"ok": True, "text": "单次回答", "is_error": False,
             "stopped": False, "timed_out": False, "usage_footer": ""},
            {"ok": False, "text": "❌ 失败", "is_error": True,
             "stopped": False, "timed_out": False, "usage_footer": ""},
        ])
        sess3 = cli.CliSession(edge, session_id="s1", out=io.StringIO(),
                               err=io.StringIO(), cwd=tmp)
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc3 = cli.run_single(sess3, "问一句")
        check("run_single 成功 ⇒ 0 且 stdout 只有回答",
              rc3 == 0 and buf.getvalue().strip() == "单次回答")
        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            rc4 = cli.run_single(sess3, "再问")
        check("run_single 失败 ⇒ 1 且文本透传",
              rc4 == 1 and "❌ 失败" in buf2.getvalue())
        buf3 = io.StringIO()
        with redirect_stdout(buf3):
            rc5 = cli.run_single(sess3, "/help")
        check("run_single 支持原生命令",
              rc5 == 0 and "AO Agent 轻量 CLI · 原生命令" in buf3.getvalue())

        # main 的纯参数路径（不装配、不碰 data/）
        buf4 = io.StringIO()
        with redirect_stdout(buf4):
            rc6 = cli.main(["--version"])
        check("main --version 打印版本", rc6 == 0
              and buf4.getvalue().startswith("ao-agent "))
        with redirect_stderr(io.StringIO()):
            rc7 = cli.main(["-p", "   "])
        check("main -p 空白 ⇒ 退出码 2", rc7 == 2)
        ap = cli.build_parser()
        a = ap.parse_args(["-p", "hi", "-v"])
        check("参数解析", a.prompt == "hi" and a.verbose is True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_edge_runner_keyboard_interrupt():
    print("\n== EdgeAgentRunner 处理 KeyboardInterrupt ==")

    class FakeManager:
        def current(self):
            return ModelProfile(id="local", harness="ollama", model="m")

    class FakeInner:
        def __init__(self):
            self.killed = 0
            self.stopped = False

        def run(self, *a, **k):
            raise KeyboardInterrupt()

        def kill_current(self):
            self.killed += 1
            return True

        def clear_stop(self):
            self.stopped = False

    r = EdgeAgentRunner(manager=FakeManager())
    inner = FakeInner()
    r._build_inner = lambda profile: inner
    raised = False
    try:
        r.run("hi", "s", "cwd")
    except KeyboardInterrupt:
        raised = True
    check("KeyboardInterrupt 透传", raised)
    check("内层 kill_current 被调用", inner.killed == 1)
    check("状态复位", r._active_inner is None and r._running is False)

    # 工具执行中途中断：历史里悬空的 tool_calls 要被补齐回执
    class ToolInterruptRunner(EdgeRunner):
        def _build_messages(self, history, retry=False, summary="",
                            device_retry=False, remember_retry=False):
            return [{"role": "system", "content": "x"}] + list(history)

        def _chat(self, messages):
            return {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "device_control",
                              "arguments": {"device": "p4", "cmd": "music"}}},
                {"function": {"name": "remember",
                              "arguments": {"text": "x"}}},
            ]}, "", False, False, {}

        def _exec_tool(self, name, args):
            raise KeyboardInterrupt()

    tr = ToolInterruptRunner()
    raised2 = False
    try:
        tr.run("开始", "sid-int", "cwd")
    except KeyboardInterrupt:
        raised2 = True
    hist = tr._shared["histories"].get("sid-int") or []
    roles = [m.get("role") for m in hist]
    check("工具中途中断也透传", raised2)
    check("悬空 tool_calls 补上 2 条 tool 回执",
          roles == ["user", "assistant", "tool", "tool"],
          str(roles))
    check("补的是中断错误回执",
          all("已中断" in (m.get("content") or "")
              for m in hist if m.get("role") == "tool"))

    # 已配对的轮次不动；部分回执补足差额
    h1 = [{"role": "assistant", "tool_calls": [{}, {}]},
          {"role": "tool", "content": "ok"},
          {"role": "tool", "content": "ok"}]
    EdgeRunner._repair_pending_tool_calls(h1)
    check("完整配对不改历史", len(h1) == 3)
    h2 = [{"role": "assistant", "tool_calls": [{}, {}]},
          {"role": "tool", "content": "ok"}]
    EdgeRunner._repair_pending_tool_calls(h2)
    check("缺一条补一条", len(h2) == 3
          and "已中断" in h2[2]["content"])
    h3 = [{"role": "user", "content": "hi"}]
    EdgeRunner._repair_pending_tool_calls(h3)
    check("没有悬空调用则不变", h3 == [{"role": "user", "content": "hi"}])


def main():
    test_build_edge_agent()
    test_single_source_assembly()
    test_cli_commands()
    test_cli_chat()
    test_cli_repl_and_main()
    test_edge_runner_keyboard_interrupt()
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
