# -*- coding: utf-8 -*-
"""比特 Agent 的档案路由 Runner（v2）：每轮按当前模型档案选本地 / 云端 harness。

对桥它仍是同一个 `Runner` 接口（`clone / run / kill_current / clear_stop /
caps / live_model / label / name / model_manager`）。每次 `run()` 开头**现读**
`AgentModelManager.current()`：
  · 档案是 `ollama` ⇒ 建 `OllamaRunner`（本地主线）；
  · 档案是 `openai` ⇒ 建 `OpenAiRunner`（云端副线 / OpenAI 兼容）；
  · 所有 harness 共用同一份 `shared["histories"]` ⇒ `/model` 切档案时
    **同一会话继续**，不会因为换了协议而失忆；
  · `/stop` 落到本会话的 clone 上 ⇒ 转给当前在途的 inner runner 关连接。
"""

import os
import threading
import time

from common import log
from core.harness_caps import HarnessCaps
from core.harness_edge import (
    REMEMBER_TOOL, TOOLS, build_hard_rules, new_shared,
    session_drop, session_restore, session_snapshot)
from core.harness_ollama import OllamaRunner
from core.harness_openai import OpenAiRunner
from core.agent_vision import VISION_TOOLS
from core.ragbox_memory import RAGBOX_TOOLS
from core.web_search import WEB_TOOLS


class EdgeAgentRunner:
    """比特 Agent 的统一 Runner（本地 / 云端按模型档案路由）。"""

    family = "edge"
    perm_mode = "off"
    sources = ""
    stop_noun = "请求"
    stop_done_word = "已中止"
    stop_fail_word = "未中止"
    stop_suffix = "（在途请求已中止）"
    model_hint = "请用 `/model` 切换模型档案（本地 / 云端）。"

    def __init__(self, manager, mqtt_host="127.0.0.1", mqtt_port=1883,
                 mqtt_ack_timeout=30, timeout=600, shared=None, env=None,
                 persona_manager=None, memory_manager=None, web_service=None,
                 ragbox_service=None, vision_service=None,
                 device_enabled=True,
                 mqtt_user="", mqtt_password="", mqtt_ca="",
                 mqtt_cert="", mqtt_key=""):
        self.manager = manager
        # 人格层（v2 第二层）：Agent 级单真源；None = 只用内置默认人格（测试/旧调用）
        self.persona_manager = persona_manager
        # 长期记忆层（v2 第三层）：Agent 级单真源；None = 不启用记忆检索/remember 工具
        self.memory_manager = memory_manager
        # 联网搜索层（v2 第四层）：None = 未配置搜索源（不暴露 web_search/web_fetch）
        self.web_service = web_service
        # 外置记忆层（v2）：None = 未配置 RAGBox（不暴露 ragbox_locate/ragbox_chunk）
        self.ragbox_service = ragbox_service
        # 视觉识图层（v2）：None = 未启用（不暴露 look_at_image）；VisionManager
        self.vision_service = vision_service
        # 设备控制：生产装配（build_edge_agent）按配置显式传入；默认关闭。
        # 直接构造本类（测试 / 旧调用）默认沿用旧行为（True）。
        self.device_enabled = bool(device_enabled)
        self.mqtt_host = mqtt_host
        self.mqtt_port = int(mqtt_port)
        self.mqtt_ack_timeout = int(mqtt_ack_timeout)
        self.mqtt_user = (mqtt_user or "").strip()
        self.mqtt_password = mqtt_password or ""
        self.mqtt_ca = (mqtt_ca or "").strip()
        self.mqtt_cert = (mqtt_cert or "").strip()
        self.mqtt_key = (mqtt_key or "").strip()
        self.timeout = timeout
        self._shared = shared if shared is not None else new_shared()
        self._env = env if env is not None else {}

        self._lock = threading.Lock()
        self._stopped = False
        self._running = False
        self.kill_status = "idle"
        self._active_inner = None

    # —— 对外属性（桥按活跃档案读）——

    @property
    def name(self):
        try:
            return self.manager.current().harness
        except Exception:                          # noqa: BLE001
            return "edge"

    @property
    def label(self):
        try:
            return self.manager.current().display_label
        except Exception:                          # noqa: BLE001
            return "比特 Agent"

    @property
    def model_manager(self):
        return self.manager

    def model_command(self, arg, actor=""):
        return self.manager.command(arg, actor=actor)

    def clone(self):
        return EdgeAgentRunner(
            manager=self.manager, mqtt_host=self.mqtt_host,
            mqtt_port=self.mqtt_port, mqtt_ack_timeout=self.mqtt_ack_timeout,
            timeout=self.timeout, shared=self._shared, env=self._env,
            persona_manager=self.persona_manager,
            memory_manager=self.memory_manager, web_service=self.web_service,
            ragbox_service=self.ragbox_service,
            vision_service=self.vision_service,
            device_enabled=self.device_enabled,
            mqtt_user=self.mqtt_user, mqtt_password=self.mqtt_password,
            mqtt_ca=self.mqtt_ca, mqtt_cert=self.mqtt_cert,
            mqtt_key=self.mqtt_key)

    def enabled_tool_names(self):
        """当前真正会暴露给模型的工具名（与 `_build_inner` 保持同一口径）。"""
        names = []
        if self.device_enabled:
            names.append("device_control")
        if self.memory_manager is not None:
            names.append("remember")
        if self.web_service is not None:
            names.extend(["web_search", "web_fetch"])
        if self.ragbox_service is not None:
            names.extend(["ragbox_locate", "ragbox_chunk"])
        if self.vision_service is not None:
            names.append("look_at_image")
        return names

    def live_model(self):
        try:
            return self.manager.current().model or "(未配置)"
        except Exception:                          # noqa: BLE001
            return "(未知)"

    def session_snapshot(self, sid):
        return session_snapshot(self._shared, sid)

    def session_restore(self, sid, history=None, summary=""):
        session_restore(self._shared, sid, history, summary)

    def session_drop(self, sid):
        session_drop(self._shared, sid)

    def clear_stop(self):
        with self._lock:
            self._stopped = False
            self.kill_status = "idle"
            inner = self._active_inner
        if inner is not None:
            try:
                inner.clear_stop()
            except Exception:                      # noqa: BLE001
                pass

    def kill_current(self):
        with self._lock:
            was_running = self._running
            self._stopped = True
            inner = self._active_inner
            if not was_running:
                self.kill_status = "idle"
        if inner is not None:
            try:
                inner.kill_current()
            except Exception as e:                 # noqa: BLE001
                log.warning("[edge] 中止内层 runner 失败：%s", e)
        with self._lock:
            if was_running:
                ist = getattr(inner, "kill_status", "") if inner is not None else ""
                self.kill_status = "failed" if ist == "failed" else "killed"
            else:
                self.kill_status = "idle"
        return was_running

    def caps(self, cwd, sources=None):
        p = self.manager.current()
        return HarnessCaps(
            name=p.harness,
            approval_gate=False,
            token_gate=False,
            action_log=False,
            stream_events=False,
            interrupt=True,
            resume=True,
            why_approval="比特 Agent 工具集固定（仅设备控制/长期记忆/联网搜索/外置记忆/视觉识图），无 shell/文件，无 HITL 审批循环",
            why_token="比特 Agent 无执行端令牌拦截点",
            why_action_log="比特 Agent 无逐动作证据流",
        )

    # —— 主入口 ——

    def _resolve_api_key(self, profile):
        name = profile.api_key_env or "CC_CLOUD_API_KEY"
        v = (self._env or {}).get(name) if self._env else None
        if not v:
            v = os.environ.get(name, "")
        return v or ""

    def _build_inner(self, profile):
        persona_fn = (self.persona_manager.current_prompt
                      if self.persona_manager is not None else None)
        memory_fn = remember_fn = web_fn = rag_fn = vision_fn = None
        extra_tools = []
        if self.memory_manager is not None:
            memory_fn = self.memory_manager.recall_text
            remember_fn = self.memory_manager.add_from_tool
            extra_tools.append(REMEMBER_TOOL)
        if self.web_service is not None:
            web_fn = self.web_service.run_tool
            extra_tools.extend(WEB_TOOLS)
        if self.ragbox_service is not None:
            rag_fn = self.ragbox_service.run_tool
            extra_tools.extend(RAGBOX_TOOLS)
        if self.vision_service is not None:
            vision_fn = self.vision_service.run_tool
            extra_tools.extend(VISION_TOOLS)
        base_tools = list(TOOLS) if self.device_enabled else []
        tools = base_tools + extra_tools
        # 没有启用的能力段（设备 / 搜索 / 外置记忆）不写进系统提示词，
        # 避免模型自称拥有未配置的工具或写死具体设备名。
        hard_rules = build_hard_rules(
            device_enabled=self.device_enabled,
            remember_enabled=self.memory_manager is not None,
            web_enabled=self.web_service is not None,
            ragbox_enabled=self.ragbox_service is not None)
        common = dict(
            mqtt_host=self.mqtt_host, mqtt_port=self.mqtt_port,
            num_ctx=profile.num_ctx, num_predict=profile.num_predict,
            timeout=self.timeout, mqtt_ack_timeout=self.mqtt_ack_timeout,
            shared=self._shared, summary=getattr(profile, "summary", False),
            persona_fn=persona_fn, tools=tools, hard_rules=hard_rules,
            memory_fn=memory_fn, remember_fn=remember_fn, web_fn=web_fn,
            rag_fn=rag_fn, vision_fn=vision_fn,
            mqtt_user=self.mqtt_user, mqtt_password=self.mqtt_password,
            mqtt_ca=self.mqtt_ca, mqtt_cert=self.mqtt_cert,
            mqtt_key=self.mqtt_key)
        if profile.harness == "ollama":
            return OllamaRunner(
                model=profile.model or "qwen3:4b",
                base_url=profile.base_url or "http://127.0.0.1:11434",
                **common)
        if profile.harness == "openai":
            return OpenAiRunner(
                model=profile.model, base_url=profile.base_url,
                api_key=self._resolve_api_key(profile),
                api_key_env_name=profile.api_key_env or "CC_CLOUD_API_KEY",
                **common)
        raise ValueError(f"未知 harness：{profile.harness!r}")

    def run(self, prompt, session_id, cwd, on_progress=None, extra_env=None):
        t0 = time.time()
        profile = self.manager.current()
        try:
            inner = self._build_inner(profile)
        except Exception as e:                     # noqa: BLE001
            log.error("[edge] 模型档案 %r 无法启动：%s", profile.id, e)
            return {
                "ok": False,
                "text": f"❌ 模型档案 `{profile.id}` 无法启动：{type(e).__name__}: {e}",
                "session_id": session_id,
                "init_session_id": session_id,
                "is_error": True,
                "subtype": "error",
                "denials": [],
                "context_usage": None,
                "usage_footer": "",
                "timed_out": False,
                "stopped": False,
                "rc": 0,
                "duration": round(time.time() - t0, 1),
                "tools": 0,
                "events": 1,
                "raw_path": None,
                "stream_failed": False,
            }

        with self._lock:
            self._running = True
            self._active_inner = inner
            stopped_before = self._stopped
        if stopped_before:
            # 排队期间收到的 `/stop`：让内层一开跑就收口
            inner.kill_current()
        try:
            return inner.run(prompt, session_id, cwd,
                             on_progress=on_progress, extra_env=extra_env)
        except KeyboardInterrupt:
            # 终端入口（CLI）用 Ctrl+C 打断：把中止传给内层，关掉在途连接。
            # 桥跑在子线程里，收不到主线程的 SIGINT，这里对它没有影响。
            try:
                inner.kill_current()
            except Exception:                      # noqa: BLE001
                pass
            raise
        finally:
            with self._lock:
                self._running = False
                if self._active_inner is inner:
                    self._active_inner = None

    def compact(self, session_id, instruction=""):
        """手动压缩当前会话上下文（`/compact`）：按当前模型档案建内层再压。

        与 `run()` 一样共用 `shared` 的会话历史 / 摘要表，切档案/换 harness
        不会把会话拆开；`kill_current()` 在压缩过程中同样能中断在途请求。
        """
        profile = self.manager.current()
        try:
            inner = self._build_inner(profile)
        except Exception as e:                     # noqa: BLE001
            log.error("[edge] 模型档案 %r 无法启动（压缩）：%s", profile.id, e)
            return {"ok": False, "kind": "error",
                    "error": f"模型档案 `{profile.id}` 无法启动："
                             f"{type(e).__name__}: {e}"}
        with self._lock:
            self._running = True
            self._active_inner = inner
            stopped_before = self._stopped
        if stopped_before:
            inner.kill_current()
        try:
            return inner.compact(session_id, instruction=instruction)
        finally:
            with self._lock:
                self._running = False
                if self._active_inner is inner:
                    self._active_inner = None
