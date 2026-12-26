#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AO Agent 轻量 CLI（v2）：本地终端入口 —— 直接跑 Agent 核心，不依赖桥 / 平台。

**定位**：与 `app/bridge.py`（企微 / 飞书 / Slack 入口）并列的第二种「薄入口」。
两者通过 `core/edge_app.py` 装配出**同一套**AO Agent 核心：模型档案（本地
Ollama 主线 + 云端 OpenAI 兼容副线）、人格、长期记忆、联网搜索、外置记忆（RAGBox）、
`EdgeAgentRunner`（工具：长期记忆 remember + 可选联网搜索 web_search/web_fetch
+ 可选外置记忆 ragbox_locate/ragbox_chunk + 视觉识图 look_at_image；
设备控制 device_control 需配置并开启 CC_DEVICE_CONTROL 后才启用）。
原生能力随时可被 AO 控制面接上（桥的 `/model` `/persona` `/memory` `/vision` 与这里
调用的是同一套 manager.command）。

用法（先在 `.env` 里按需配置 CC_OLLAMA_* / CC_CLOUD_* / CC_SEARCH_*）：
    python -X utf8 app/cli.py                 交互终端（REPL）
    python -X utf8 app/cli.py -p "你好"       单次问答后退出（stdout 只有结果）
    python -X utf8 app/cli.py -p "/model"     单次模式下也可执行原生命令
    python -X utf8 app/cli.py -v              交互模式并显示 INFO 日志（stderr）

原生命令：
    /help   /model [编号|档案名|reset|ctx ...]   /persona [编号|名字|set <文本>|reset]
    /memory [add|forget|search|clear ...]   /vision [local|cloud] [模型名]
    /compact [重点]   /new   /status   /stop   /quit

约定：
  · stdout 只放对话 / 命令回执；工具进度与日志一律走 stderr；
  · 对话历史仅保存在本进程内存里（退出即清；`/new` 开新会话）；
    人格 / 长期记忆 / 模型档案本来就是落盘的单真源，跨进程保留；
  · 运行中按 Ctrl+C 中断在途请求（等价桥里的 `/stop`，会关掉在途连接）；
  · 本地终端没有 IM 白名单 / 审批问题：能开这个终端的人本来就是本机用户。
"""

import argparse
import logging
from logging.handlers import RotatingFileHandler
import os
import sys
import uuid

from common import ENV, ROOT, cfg, cfg_bool, cfg_int, read_version
from core import context_footer
from core.edge_app import build_edge_agent
from core.harness_edge import format_compact_result

PROMPT_TEXT = "比特> "

HELP_TEXT = """\
AO Agent 轻量 CLI · 原生命令
  /help                                显示本帮助
  /model [编号|档案名|reset]           查看 / 切换模型档案（本地 Ollama / 云端 OpenAI 兼容，切换前会探测）
  /model ctx [档案名] <窗口大小>        调上下文窗口（如 131072 或 128k；写入模型档案，下一轮生效）
  /persona [编号|名字|set <文本>|reset] 查看 / 切换人格（默认 / 温柔 / 自定义）
  /memory [add|forget|search|clear ...] 查看 / 管理长期记忆
  /vision [local|cloud] [模型名]        查看 / 切换视觉识图后端（本地 Ollama / 云端视觉）
  /compact [重点]                      手动把当前会话压成摘要并清空历史（腾出上下文；可加关注点）
  /new                                 开新会话（清空当前对话上下文；人格 / 记忆 / 模型档案保留）
  /status                              查看当前模型 / 人格 / 记忆 / 联网搜索 / 外置记忆 / 视觉识图 / 设备控制状态
  /stop                                提示：运行中按 Ctrl+C 中断在途请求
  /quit  或  /exit                     退出

其余文字作为对话发给模型；工具：remember（长期记忆）
+ web_search / web_fetch（联网搜索，配置搜索源后才启用）
+ ragbox_locate / ragbox_chunk（外置记忆，配置 CC_RAGBOX_BIN 后才启用）
+ look_at_image（视觉识图，默认启用；CC_VISION=0 可关闭）
+ device_control（设备控制，默认关闭；配置 MQTT 并开启 CC_DEVICE_CONTROL 后启用）。"""


def _new_session_id():
    return "cli-" + uuid.uuid4().hex[:16]


def reconfigure_stdio():
    """Windows 控制台 / 重定向下尽量用 UTF-8，避免中文乱码。"""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            if stream is not None and hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:                          # noqa: BLE001
            pass


def setup_logging(verbose=False):
    """默认安静（WARNING→stderr）；`-v` 把 INFO 日志打到 stderr（不污染 stdout）。

    同时始终把 INFO 日志落盘到 `logs/cli.log`（轮转 2MB×3）——
    终端 stderr 出了窗口就没了，落盘日志便于事后核对（记忆命中/工具拦截/模型错误）。
    """
    level = logging.INFO if verbose else logging.WARNING
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
        try:
            h.close()
        except Exception:                          # noqa: BLE001
            pass
    stream = logging.StreamHandler(sys.stderr)
    stream.setLevel(level)
    stream.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S"))
    root.addHandler(stream)
    try:
        logdir = os.path.join(ROOT, "logs")
        os.makedirs(logdir, exist_ok=True)
        fh = RotatingFileHandler(
            os.path.join(logdir, "cli.log"), maxBytes=2 * 1024 * 1024,
            backupCount=3, encoding="utf-8")
        fh.setLevel(logging.INFO)
        fh.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S"))
        root.addHandler(fh)
    except Exception:                              # noqa: BLE001
        pass
    root.setLevel(logging.INFO)
    logging.getLogger("bridge").setLevel(logging.INFO)


class CliSession:
    """一次 CLI 进程的交互状态：一个内存会话 id + 对同一套 manager 的命令转发。"""

    def __init__(self, edge, session_id=None, out=None, err=None,
                 actor="cli", cwd=None, show_usage=True):
        self.edge = edge
        self.runner = edge.runner
        self.session_id = session_id or _new_session_id()
        self.out = out if out is not None else sys.stdout
        self.err = err if err is not None else sys.stderr
        self.actor = actor
        self.cwd = cwd or os.getcwd()
        # 上下文回显：内核统一开关（CC_SHOW_USAGE）；0 只关回复尾部，
        # /status 的上下文行仍显示最近一次真实数值。
        self.show_usage = bool(show_usage)
        self._last_usage = None

    # —— 输出辅助 ——

    def status_text(self):
        e = self.edge
        try:
            p = e.model_manager.current()
            model_line = (f"模型：{p.id} · {p.display_label} · "
                          f"{p.model or '（未配置）'} · 窗口 {p.num_ctx} · "
                          f"输出预留 {p.num_predict}"
                          + (" · 滚动摘要开" if p.summary else ""))
        except Exception as ex:                    # noqa: BLE001
            model_line = f"模型：（读取失败：{type(ex).__name__}: {ex}）"
        usage_text = context_footer.usage_summary(self._last_usage)
        usage_line = f"上下文：{usage_text or '—（本轮还没跑）'}"
        try:
            pm = e.persona_manager
            persona_line = f"人格：{pm.current_id()}（{pm.current_label()}）"
        except Exception as ex:                    # noqa: BLE001
            persona_line = f"人格：（读取失败：{type(ex).__name__}: {ex}）"
        try:
            mm = e.memory_manager
            memory_line = f"长期记忆：{mm.count()} 条 · {mm.path or '（内存）'}"
        except Exception as ex:                    # noqa: BLE001
            memory_line = f"长期记忆：（读取失败：{type(ex).__name__}: {ex}）"
        ws = e.web_service
        if ws is not None:
            web_line = (f"联网搜索：已启用 · provider={ws.provider_name} · "
                        f"超时 {ws.timeout}s · top {ws.default_count} · "
                        f"缓存 {ws.cache_ttl}s")
        else:
            web_line = "联网搜索：未启用（CC_SEARCH_PROVIDER 为空或 CC_WEB_SEARCH=0）"
        rs = getattr(e, "ragbox_service", None)
        if rs is not None:
            rag_line = (f"外置记忆：已启用 · {rs.bin_path} · "
                        f"超时 {rs.timeout}s")
        else:
            rag_line = "外置记忆：未启用（CC_RAGBOX_BIN 为空或 CC_RAGBOX=0）"
        vs = getattr(e, "vision_service", None)
        if vs is not None:
            try:
                vp = vs.current()
                vision_line = (f"视觉识图：已启用 · 后端 {vp.id} · {vp.model or '（未配置）'}"
                               f" · 超时 {vp.timeout}s")
            except Exception as ex:                # noqa: BLE001
                vision_line = f"视觉识图：（读取失败：{type(ex).__name__}: {ex}）"
        else:
            vision_line = "视觉识图：未启用（CC_VISION=0）"
        r = e.runner
        fn = getattr(r, "enabled_tool_names", None)
        if callable(fn):
            tools = list(fn())
        else:
            tools = []
            if getattr(r, "device_enabled", True):
                tools.append("device_control")
            if e.memory_manager is not None:
                tools.append("remember")
            if ws is not None:
                tools.extend(["web_search", "web_fetch"])
            if rs is not None:
                tools.extend(["ragbox_locate", "ragbox_chunk"])
            if vs is not None:
                tools.append("look_at_image")
        if getattr(r, "device_enabled", True):
            tls_on = bool(getattr(r, "mqtt_ca", "") or getattr(r, "mqtt_cert", "")
                          or getattr(r, "mqtt_key", ""))
            sec = "TLS 双向证书" if tls_on else "明文"
            if getattr(r, "mqtt_user", ""):
                sec += f" · 用户 {r.mqtt_user}"
            bus_line = (f"设备控制：已启用 · MQTT {getattr(r, 'mqtt_host', '?')}:"
                        f"{getattr(r, 'mqtt_port', '?')}（{sec}，"
                        f"ack 超时 {getattr(r, 'mqtt_ack_timeout', '?')}s）")
        else:
            bus_line = "设备控制：未启用（默认关闭；需配置 MQTT 并开启 CC_DEVICE_CONTROL）"
        return "\n".join([
            model_line, usage_line, persona_line, memory_line, web_line,
            rag_line, vision_line, bus_line,
            "工具：" + " / ".join(tools),
            f"会话：{self.session_id}",
        ])

    def _progress(self, desc, n_tools=0):
        try:
            print(f"  · {desc} (#{n_tools})", file=self.err, flush=True)
        except Exception:                          # noqa: BLE001
            pass

    def _note_memory(self, prompt):
        """把「长期记忆自动注入」显示在 stderr（它不是工具调用，没有 progress 行）。"""
        mm = getattr(self.edge, "memory_manager", None)
        if mm is None or not hasattr(mm, "recall_hits"):
            return
        try:
            hits, fallback = mm.recall_hits(prompt)
        except Exception:                          # noqa: BLE001
            return
        if not hits:
            return
        ids = ", ".join(e.get("id", "?") for e in hits)
        tag = "小库兜底注入" if fallback else "命中"
        logging.getLogger("bridge").info(
            "[memory] 检索 %r → %s %s", prompt, tag, ids)
        try:
            print(f"  · 长期记忆{tag}：{ids}", file=self.err, flush=True)
        except Exception:                          # noqa: BLE001
            pass

    def _call(self, label, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as e:                     # noqa: BLE001
            return f"⚠️ 处理 {label} 时出错：{type(e).__name__}: {e}"

    # —— 对话 ——

    def _chat(self, prompt):
        # 上一轮 Ctrl+C 留下的停止位必须先清掉，否则这一轮一开跑就会中止。
        self.runner.clear_stop()
        self._note_memory(prompt)
        res = self.runner.run(prompt, self.session_id, self.cwd,
                              on_progress=self._progress)
        if not isinstance(res, dict):
            return f"⚠️ 运行器返回了意外的结果：{res!r}", 1
        if res.get("stopped"):
            return "⏹ 已中断在途请求。", (0 if res.get("ok") else 1)
        text = (res.get("text") or "").strip()
        footer, status = context_footer.resolve_footer(res, show=self.show_usage)
        if status:
            self._last_usage = status
        if text and footer:
            out = text + footer
        elif text:
            out = text
        else:
            out = "（没有返回内容）" if not res.get("is_error") else "❌ 请求失败（没有返回内容）"
        return out, (0 if res.get("ok") else 1)

    # —— 行分派 ——

    def handle_line(self, line, single_shot=False):
        """处理一行输入，返回 `(输出文本, 退出码或 None)`。

        · `退出码 is None` ⇒ 继续（交互模式）；
        · `退出码` 是整数 ⇒ 处理完这一行退出（`/quit` ⇒ 0；单次模式失败 ⇒ 1）。
        """
        text = (line or "").strip()
        if not text:
            return "", None
        low = text.lower()

        if low in ("/quit", "/exit"):
            return "再见。", 0
        if low in ("/help", "/h", "/?"):
            return HELP_TEXT, None
        if low == "/new":
            self.session_id = _new_session_id()
            return ("已开新会话：下一轮不会记得之前的内容"
                    "（人格 / 长期记忆 / 模型档案不受影响）。"), None
        if low == "/status":
            return self.status_text(), None
        if low == "/stop":
            return "当前没有在途请求。运行中按 Ctrl+C 可中断（会关掉在途连接）。", None

        if (low == "/model" or low.startswith("/model ")
                or low.startswith("/model\t")):
            arg = text[len("/model"):].strip()
            fn = getattr(self.runner, "model_command", None)
            if fn is None:
                return "⚠️ 当前运行器没有模型档案能力。", None
            return self._call("/model", fn, arg, actor=self.actor), None
        if (low == "/persona" or low.startswith("/persona ")
                or low.startswith("/persona\t")):
            arg = text[len("/persona"):].strip()
            pm = self.edge.persona_manager
            if pm is None:
                return "当前没有启用 AO Agent 人格层。", None
            return self._call("/persona", pm.command, arg, actor=self.actor), None
        if (low == "/memory" or low.startswith("/memory ")
                or low.startswith("/memory\t")):
            arg = text[len("/memory"):].strip()
            mm = self.edge.memory_manager
            if mm is None:
                return "当前没有启用 AO Agent 长期记忆层。", None
            return self._call("/memory", mm.command, arg, actor=self.actor), None
        if (low == "/vision" or low.startswith("/vision ")
                or low.startswith("/vision\t")):
            arg = text[len("/vision"):].strip()
            vm = getattr(self.edge, "vision_service", None)
            if vm is None:
                return "当前没有启用 AO Agent 视觉识图层（CC_VISION=0）。", None
            return self._call("/vision", vm.command, arg, actor=self.actor), None
        if (low == "/compact" or low.startswith("/compact ")
                or low.startswith("/compact\t")):
            arg = text[len("/compact"):].strip()
            fn = getattr(self.runner, "compact", None)
            if not callable(fn):
                return "⚠️ 当前运行器没有手动压缩能力。", None
            clear = getattr(self.runner, "clear_stop", None)
            if callable(clear):
                clear()
            try:
                res = fn(self.session_id, arg)
            except KeyboardInterrupt:
                kill = getattr(self.runner, "kill_current", None)
                if callable(kill):
                    kill()
                return "⏹ 已中断压缩，原会话保持不变。", None
            except Exception as e:                 # noqa: BLE001
                return f"⚠️ 处理 /compact 时出错：{type(e).__name__}: {e}", None
            if isinstance(res, dict) and res.get("kind") == "ok":
                self._last_usage = None            # 旧占用数字不再代表压缩后的上下文
            return format_compact_result(res), None

        if text.startswith("/"):
            cmd = text.split(None, 1)[0]
            return (f"❌ 未知命令 `{cmd}`。发 /help 查看可用命令。\n"
                    "> 普通对话直接输入文字即可。"), None

        # 普通对话
        try:
            out, code = self._chat(text)
        except KeyboardInterrupt:
            self.runner.kill_current()
            return "⏹ 已中断在途请求。", (130 if single_shot else None)
        except Exception as e:                     # noqa: BLE001
            out = f"⚠️ 处理消息时出错：{type(e).__name__}: {e}"
            code = 1
        return out, (code if single_shot else None)


def run_repl(session, stdout=None, stdin=None):
    """交互终端循环。返回进程退出码。"""
    out = stdout if stdout is not None else sys.stdout
    inp = stdin if stdin is not None else sys.stdin

    def emit(s=""):
        try:
            print(s, file=out, flush=True)
        except Exception:                          # noqa: BLE001
            pass

    emit(f"AO Agent 轻量 CLI（v{read_version()}）· 直接运行 Agent 核心")
    emit(session.status_text())
    emit("输入 /help 查看命令；/quit 或 Ctrl+D 退出。")
    emit()
    while True:
        try:
            line = inp.readline() if inp is not None and not inp.isatty() \
                else input(PROMPT_TEXT)
        except EOFError:
            emit()
            return 0
        except KeyboardInterrupt:
            emit("\n（待在当前提示符；输入 /quit 或按 Ctrl+D 退出）")
            continue
        if line == "":
            # 非交互 stdin 读到 EOF
            return 0
        try:
            text, code = session.handle_line(line)
        except KeyboardInterrupt:
            emit("\n⏹ 已中断在途请求。")
            continue
        if text:
            emit(text)
        if code is not None:
            return code if isinstance(code, int) else 0


def run_single(session, prompt):
    """单次模式：处理一条输入后退出；stdout 只有结果。"""
    try:
        text, code = session.handle_line(prompt, single_shot=True)
    except KeyboardInterrupt:
        print("⏹ 已中断在途请求。", file=sys.stderr, flush=True)
        return 130
    if text:
        print(text, flush=True)
    if code is None:
        return 0
    return int(code)


def build_parser():
    ap = argparse.ArgumentParser(
        prog="ao-agent",
        description="AO Agent 轻量 CLI（本地终端入口，直接运行 Agent 核心）")
    ap.add_argument("-p", "--prompt", metavar="TEXT",
                    help="单次模式：处理这一条输入后退出，stdout 只输出结果")
    ap.add_argument("-v", "--verbose", action="store_true",
                    help="把 INFO 日志打到 stderr（真机排查用）")
    ap.add_argument("--version", action="store_true",
                    help="打印版本后退出")
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)
    reconfigure_stdio()
    if args.version:
        print(f"ao-agent {read_version()}")
        return 0
    if args.prompt is not None and not args.prompt.strip():
        print("❌ -p/--prompt 不能为空", file=sys.stderr)
        return 2
    setup_logging(args.verbose)
    try:
        edge = build_edge_agent(cfg, cfg_int, cfg_bool, env=ENV, root=ROOT)
    except Exception as e:                         # noqa: BLE001
        print(f"❌ 启动失败：{type(e).__name__}: {e}", file=sys.stderr)
        return 2
    session = CliSession(edge, show_usage=cfg_bool("CC_SHOW_USAGE", True))
    if args.prompt is not None:
        return run_single(session, args.prompt)
    return run_repl(session)


if __name__ == "__main__":
    sys.exit(main())
