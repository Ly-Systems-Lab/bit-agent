# -*- coding: utf-8 -*-
"""Web 控制台托管的平台桥（阶段 0：企业微信机器人，同进程线程运行）。

为什么不是“再起一个 `app/bridge.py` 子进程”：
  · 手机端最终只有一个常驻入口，Web 对话与平台机器人必须共用同一套 EdgeApp，
    避免两个进程同时改 `data/persona.json` / `memory.json` / `agent_models.json`；
  · 同进程还能共享模型档案 / 人格 / 长期记忆，配置保存后一起重建。

这里只做“装配 + 生命周期管理 + 状态回报”，所有平台协议仍走现有的
`app/platforms/wecom` 适配器与 `bridge.Bridge`（不复制聊天逻辑）。
"""

import logging
import threading
import time

from common import (
    DEFAULT_DB, MUTEX_NAME, PROGRESS_HEARTBEAT_SEC, ROOT, STALE_RX_SEC,
    read_version, whitelist_gate,
)
from host import acquire_single_instance, release_single_instance
from web_config import make_getters


class BridgeError(Exception):
    """企业微信桥启动失败（凭据不全 / 白名单 / 单实例冲突 / 依赖缺失）。"""


def _resolve_path(root, raw):
    raw = (raw or "").strip()
    if not raw:
        return ""
    if not raw.startswith(("/", "\\")) and ":" not in raw[:3]:
        return root.rstrip("/\\") + "/" + raw
    return raw


def _real_wecom_bridge_factory(ctx):
    """真正的装配：延迟 import bridge，避免只用 Web 对话时也拉起平台依赖。"""
    import bridge as bridge_mod

    env = ctx["env"]
    get, gi, gb = make_getters(env, environ=ctx.get("environ"))
    root = ctx["root"]
    db_path = _resolve_path(root, get("CC_DB", "") or DEFAULT_DB)
    store = bridge_mod.Store(db_path)
    runner = ctx["runner"]
    # 比特 Agent 不依赖工作目录；固定用仓库根，避免 .env 里的 PC 路径在手机上不存在
    cc_cwd = root
    cc_cwd_dm = root
    return bridge_mod.Bridge(
        get("WECOM_BOT_ID", ""), get("WECOM_BOT_SECRET", ""),
        get("WECOM_ALLOWED_USERIDS", ""), get("WECOM_ALLOWED_CHATIDS", ""),
        get("WECOM_BOT_NAME", "比特"),
        store, runner, cc_cwd,
        gi("CHUNK_BYTES", 18000), gi("QUEUE_MAX", 20),
        gi("CC_PROGRESS_SEC", 90), dump_raw=False,
        stale_rx_sec=gi("CC_STALE_RX_SEC", STALE_RX_SEC),
        progress_hb_sec=gi("CC_PROGRESS_HEARTBEAT_SEC", PROGRESS_HEARTBEAT_SEC),
        approval_dir="", approval_wait_sec=gi("CC_APPROVAL_WAIT_SEC", 120),
        approval_allow=get("CC_APPROVAL_ALLOW", ""),
        user_labels=get("WECOM_USER_LABELS", ""),
        cc_cwd_dm=cc_cwd_dm,
        approval_auto_users=get("CC_APPROVAL_AUTO_USERS", ""),
        model_store=None, platform_name="wecom",
        platform_switcher=None, control_dir="")


class WeComBridgeHost:
    """在 Web 进程里跑一条企微长连接；状态可查询、可启停。"""

    def __init__(self, root, get_env, get_runner, factory=None, mutex_fn=None,
                 log_fn=None, environ=None, instance=None, release_fn=None):
        self.root = root or ROOT
        self._get_env = get_env
        self._get_runner = get_runner
        self._factory = factory or _real_wecom_bridge_factory
        self._mutex_fn = mutex_fn or acquire_single_instance
        self._release_fn = release_fn or release_single_instance
        self._log = log_fn or logging.getLogger("bridge")
        self._environ = environ
        self._instance = instance

        self._lock = threading.Lock()
        self._obj = None
        self._thread = None
        self._state = "stopped"
        self._detail = ""
        self._started_at = ""
        self._last_error = ""
        self._mutex_held = False

    # ---------------- 状态 ----------------

    def status(self):
        with self._lock:
            obj = self._obj
            thread = self._thread
            st = self._state
            detail = self._detail
            started = self._started_at
            err = self._last_error
        alive = bool(thread is not None and thread.is_alive())
        connected = None
        if obj is not None:
            ev = getattr(obj, "subscribed", None)
            if ev is not None and hasattr(ev, "is_set"):
                try:
                    connected = bool(ev.is_set())
                except Exception:                  # noqa: BLE001
                    connected = None
        if st == "running" and not alive and obj is not None:
            st = "error"
            if not err:
                err = "平台桥线程已退出"
        return {
            "platform": "wecom",
            "state": st,
            "detail": detail,
            "error": err,
            "started_at": started,
            "thread_alive": alive,
            "connected": connected,
            "version": read_version(),
        }

    def _set_state(self, state, detail="", error=None):
        with self._lock:
            self._state = state
            self._detail = detail
            if error is not None:
                self._last_error = error

    # ---------------- 启停 ----------------

    def start(self):
        with self._lock:
            if self._state in ("running", "starting") and \
                    self._thread is not None and self._thread.is_alive():
                return self.status()
            self._state = "starting"
            self._detail = "正在启动企业微信机器人…"
            self._last_error = ""

        acquired_here = False
        try:
            env = dict(self._get_env() or {})
            get, gi, gb = make_getters(env, environ=self._environ)
            bot_id = (get("WECOM_BOT_ID", "") or "").strip()
            secret = (get("WECOM_BOT_SECRET", "") or "").strip()
            if not bot_id or not secret:
                raise BridgeError("缺少 WECOM_BOT_ID / WECOM_BOT_SECRET —— 请先在配置页填写企业微信机器人凭据")
            refusal = whitelist_gate(
                get("WECOM_ALLOWED_USERIDS", ""),
                gb("WECOM_ALLOW_ANYONE", False),
                key="WECOM_ALLOWED_USERIDS")
            if refusal:
                raise BridgeError(refusal)
            inst = (self._instance if self._instance is not None
                    else get("BRIDGE_INSTANCE", "")).strip()
            bad_chars = sorted({c for c in inst
                                if c not in ("0123456789abcdefghijklmnopqrstuvwxyz"
                                             "ABCDEFGHIJKLMNOPQRSTUVWXYZ._-")})
            if bad_chars:
                raise BridgeError(
                    "BRIDGE_INSTANCE=%r 含不支持的字符 %s；只允许字母 / 数字 / . _ -"
                    % (inst, "".join(bad_chars)))
            mutex = MUTEX_NAME + "-wecom" + (f"-{inst}" if inst else "")
            if not self._mutex_held:
                if not self._mutex_fn(mutex):
                    raise BridgeError(
                        "已有另一个企业微信桥实例在运行（互斥量 %s）；"
                        "请先停掉它，避免同一个机器人重复回复" % mutex)
                self._mutex_held = True
                acquired_here = True
            runner = self._get_runner()
            if runner is None:
                raise BridgeError("比特核心尚未就绪")
            ctx = {"env": env, "get": get, "get_int": gi, "get_bool": gb,
                   "root": self.root, "runner": runner,
                   "instance": inst, "environ": self._environ}
            obj = self._factory(ctx)
            thread = threading.Thread(
                target=self._run, args=(obj,), daemon=True,
                name="web-wecom-bridge")
            with self._lock:
                self._obj = obj
                self._thread = thread
                self._state = "running"
                self._detail = "企业微信机器人线程已启动"
                self._started_at = time.strftime("%Y-%m-%d %H:%M:%S")
            thread.start()
            self._log.info("[web-bridge] 企业微信机器人已启动（同进程托管）")
            return self.status()
        except BridgeError as e:
            self._release_after_failure(acquired_here)
            self._set_state("error", str(e), error=str(e))
            self._log.error("[web-bridge] 启动失败：%s", e)
            raise
        except Exception as e:                     # noqa: BLE001
            self._release_after_failure(acquired_here)
            msg = "%s: %s" % (type(e).__name__, e)
            self._set_state("error", "启动失败：%s" % msg, error=msg)
            self._log.exception("[web-bridge] 启动异常")
            raise BridgeError("启动企业微信机器人失败：%s" % msg)

    def _release_after_failure(self, acquired_here):
        if not acquired_here or not self._mutex_held:
            return
        self._mutex_held = False
        try:
            self._release_fn()
        except Exception:                          # noqa: BLE001
            pass

    def _run(self, obj):
        try:
            obj.plat_run()
        except Exception as e:                     # noqa: BLE001
            msg = "%s: %s" % (type(e).__name__, e)
            self._log.exception("[web-bridge] 线程异常退出")
            with self._lock:
                if self._obj is obj:
                    self._state = "error"
                    self._detail = "平台线程异常退出"
                    self._last_error = msg
            return
        with self._lock:
            if self._obj is obj:
                self._state = "stopped"
                self._detail = "企业微信机器人已停止"
                self._obj = None
        self._log.info("[web-bridge] 企业微信机器人线程已结束")

    def stop(self):
        held = False
        with self._lock:
            obj = self._obj
            thread = self._thread
            if obj is None and (thread is None or not thread.is_alive()):
                self._state = "stopped"
                self._detail = "未运行"
                self._thread = None
                held = self._mutex_held
                self._mutex_held = False
                early = True
            else:
                early = False
                self._state = "stopping"
                self._detail = "正在停止企业微信机器人…"
        if early:
            if held:
                try:
                    self._release_fn()
                except Exception:                  # noqa: BLE001
                    pass
            return self.status()
        try:
            if obj is not None and hasattr(obj, "plat_stop"):
                obj.plat_stop()
        except Exception as e:                     # noqa: BLE001
            self._log.warning("[web-bridge] 停止平台桥异常：%s", e)
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=6.0)
        still_alive = bool(thread is not None and thread.is_alive())
        with self._lock:
            if still_alive:
                self._state = "stopping"
                self._detail = "仍在退出（平台线程未结束）"
            else:
                self._state = "stopped"
                self._detail = "企业微信机器人已停止"
                self._obj = None
                self._thread = None
                held = self._mutex_held
                self._mutex_held = False
        if not still_alive and held:
            try:
                self._release_fn()
            except Exception:                      # noqa: BLE001
                pass
        self._log.info("[web-bridge] 停止流程结束（alive=%s）", still_alive)
        return self.status()
