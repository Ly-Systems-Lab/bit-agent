# -*- coding: utf-8 -*-
"""Web 控制台托管的平台桥（同进程线程运行）。

为什么不是“再起一个 `app/bridge.py` 子进程”：
  · 手机端最终只有一个常驻入口，Web 对话与平台机器人必须共用同一套 EdgeApp，
    避免两个进程同时改 `data/persona.json` / `memory.json` / `agent_models.json`；
  · 同进程还能共享模型档案 / 人格 / 长期记忆，配置保存后一起重建。

这里只做“装配 + 生命周期管理 + 状态回报”，所有平台协议仍走现有的
`app/platforms/*` 适配器与 `bridge.Bridge`（不复制聊天逻辑）。

⚠️ 同一时间**只托管一个平台**，由配置页的 `PLATFORM` 选择（wecom / feishu）。
   不并发托管多条长连接：独立桥也是“一个进程一个平台”，且飞书同一应用的
   多条长连接会分摊事件（见 platforms/feishu/transport.py 模块头 ③）。
"""

import logging
import threading
import time

from common import (
    DEFAULT_DB, MUTEX_NAME, PROGRESS_HEARTBEAT_SEC, ROOT, STALE_RX_SEC,
    read_version,
)
from host import acquire_single_instance, release_single_instance
from web_config import make_getters

PLATFORM_LABELS = {
    "wecom": "企业微信机器人",
    "feishu": "飞书机器人",
}
SUPPORTED_PLATFORMS = ("wecom", "feishu")
_CRED_KEYS = {
    "wecom": ("WECOM_BOT_ID", "WECOM_BOT_SECRET", "企业微信"),
    "feishu": ("FEISHU_APP_ID", "FEISHU_APP_SECRET", "飞书"),
}


def platform_from_env(env):
    """从配置里读当前平台；未配置时默认企业微信（与 Web 模板一致）。"""
    p = str((env or {}).get("PLATFORM") or "wecom").strip().lower()
    return p or "wecom"


def platform_label(platform):
    p = str(platform or "").strip().lower()
    return PLATFORM_LABELS.get(p, p or "机器人")


class BridgeError(Exception):
    """平台桥启动失败（凭据不全 / 白名单 / 单实例冲突 / 依赖缺失）。"""


def _resolve_path(root, raw):
    raw = (raw or "").strip()
    if not raw:
        return ""
    if not raw.startswith(("/", "\\")) and ":" not in raw[:3]:
        return root.rstrip("/\\") + "/" + raw
    return raw


def _store_and_cwd(ctx, bridge_mod, get):
    root = ctx["root"]
    db_path = _resolve_path(root, get("CC_DB", "") or DEFAULT_DB)
    store = bridge_mod.Store(db_path)
    # 比特 Agent 不依赖工作目录；固定用仓库根，避免 .env 里的 PC 路径在手机上不存在
    return store, root


def _real_wecom_bridge_factory(ctx):
    """企业微信装配。"""
    import bridge as bridge_mod

    env = ctx["env"]
    get, gi, gb = make_getters(env, environ=ctx.get("environ"))
    store, cc_cwd = _store_and_cwd(ctx, bridge_mod, get)
    cc_cwd_dm = cc_cwd
    return bridge_mod.Bridge(
        get("WECOM_BOT_ID", ""), get("WECOM_BOT_SECRET", ""),
        # 本地白名单已移除：入口鉴权由企微后台「可使用成员 / 可见范围」控制。
        # 即使 `.env` 里残留旧的 WECOM_ALLOWED_USERIDS / WECOM_ALLOWED_CHATIDS 也不再生效。
        "", "",
        get("WECOM_BOT_NAME", "比特"),
        store, ctx["runner"], cc_cwd,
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


def _real_feishu_bridge_factory(ctx):
    """飞书装配（与 `_real_wecom_bridge_factory` 同构，只换平台类和字段）。"""
    import bridge as bridge_mod

    env = ctx["env"]
    get, gi, gb = make_getters(env, environ=ctx.get("environ"))
    store, cc_cwd = _store_and_cwd(ctx, bridge_mod, get)
    cc_cwd_dm = cc_cwd
    return bridge_mod.FeishuBridge(
        get("FEISHU_APP_ID", ""), get("FEISHU_APP_SECRET", ""),
        # 入口鉴权由飞书后台「可用范围」控制，桥不做本地 open_id 白名单。
        "", "",
        get("FEISHU_BOT_NAME", "比特"),
        store, ctx["runner"], cc_cwd,
        gi("CHUNK_BYTES", 18000), gi("QUEUE_MAX", 20),
        gi("CC_PROGRESS_SEC", 90), dump_raw=False,
        stale_rx_sec=gi("CC_STALE_RX_SEC", STALE_RX_SEC),
        progress_hb_sec=gi("CC_PROGRESS_HEARTBEAT_SEC", PROGRESS_HEARTBEAT_SEC),
        approval_dir="", approval_wait_sec=gi("CC_APPROVAL_WAIT_SEC", 120),
        approval_allow=get("CC_APPROVAL_ALLOW", ""),
        user_labels=get("FEISHU_USER_LABELS", ""),
        cc_cwd_dm=cc_cwd_dm,
        approval_auto_users=get("CC_APPROVAL_AUTO_USERS", ""),
        model_store=None, platform_name="feishu",
        platform_switcher=None, control_dir="",
        feishu_chunk_bytes=gi("FEISHU_CHUNK_BYTES", 130000))


def _real_bridge_factory(ctx):
    """按 ctx['platform'] 装配当前平台。"""
    platform = str(ctx.get("platform") or platform_from_env(ctx.get("env"))).strip().lower()
    if platform == "feishu":
        return _real_feishu_bridge_factory(ctx)
    if platform == "wecom":
        return _real_wecom_bridge_factory(ctx)
    raise BridgeError(
        "PLATFORM=%r 不支持 —— Web 控制台目前只托管企业微信 / 飞书机器人" % platform)


class WeComBridgeHost:
    """在 Web 进程里跑一条平台长连接；状态可查询、可启停。

    类名保留历史名称以兼容既有调用方；实际平台由 `PLATFORM` 配置决定
    （wecom / feishu），每次 `start()` 重新读取配置。
    """

    def __init__(self, root, get_env, get_runner, factory=None, mutex_fn=None,
                 log_fn=None, environ=None, instance=None, release_fn=None,
                 platform=None):
        self.root = root or ROOT
        self._get_env = get_env
        self._get_runner = get_runner
        self._factory = factory or _real_bridge_factory
        self._mutex_fn = mutex_fn or acquire_single_instance
        self._release_fn = release_fn or release_single_instance
        self._log = log_fn or logging.getLogger("bridge")
        self._environ = environ
        self._instance = instance
        self._platform_arg = platform

        self._lock = threading.Lock()
        self._obj = None
        self._thread = None
        self._state = "stopped"
        self._detail = ""
        self._started_at = ""
        self._last_error = ""
        self._mutex_held = False
        self._platform = self._resolve_platform()

    def _resolve_platform(self, env=None):
        if self._platform_arg:
            return str(self._platform_arg).strip().lower()
        if env is None:
            try:
                env = self._get_env() or {}
            except Exception:                      # noqa: BLE001
                env = {}
        return platform_from_env(env)

    # ---------------- 状态 ----------------

    def status(self):
        with self._lock:
            obj = self._obj
            thread = self._thread
            st = self._state
            detail = self._detail
            started = self._started_at
            err = self._last_error
            platform = self._platform
        label = platform_label(platform)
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
            "platform": platform,
            "platform_label": label,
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

        env = dict(self._get_env() or {})
        get, gi, gb = make_getters(env, environ=self._environ)
        platform = self._resolve_platform(env)
        label = platform_label(platform)
        with self._lock:
            self._platform = platform
            self._state = "starting"
            self._detail = "正在启动%s…" % label
            self._last_error = ""

        acquired_here = False
        try:
            if platform not in SUPPORTED_PLATFORMS:
                raise BridgeError(
                    "PLATFORM=%r 不支持 —— Web 控制台目前只托管企业微信 / 飞书机器人"
                    % platform)
            key1, key2, display = _CRED_KEYS[platform]
            if not (get(key1, "") or "").strip() or not (get(key2, "") or "").strip():
                raise BridgeError(
                    "缺少 %s / %s —— 请先在配置页填写%s机器人凭据"
                    % (key1, key2, display))
            inst = (self._instance if self._instance is not None
                    else get("BRIDGE_INSTANCE", "")).strip()
            bad_chars = sorted({c for c in inst
                                if c not in ("0123456789abcdefghijklmnopqrstuvwxyz"
                                             "ABCDEFGHIJKLMNOPQRSTUVWXYZ._-")})
            if bad_chars:
                raise BridgeError(
                    "BRIDGE_INSTANCE=%r 含不支持的字符 %s；只允许字母 / 数字 / . _ -"
                    % (inst, "".join(bad_chars)))
            mutex = MUTEX_NAME + "-" + platform + (f"-{inst}" if inst else "")
            if not self._mutex_held:
                if not self._mutex_fn(mutex):
                    raise BridgeError(
                        "已有另一个%s实例在运行（互斥量 %s）；"
                        "请先停掉它，避免同一个机器人重复回复" % (label, mutex))
                self._mutex_held = True
                acquired_here = True
            runner = self._get_runner()
            if runner is None:
                raise BridgeError("比特核心尚未就绪")
            ctx = {"env": env, "get": get, "get_int": gi, "get_bool": gb,
                   "root": self.root, "runner": runner,
                   "instance": inst, "environ": self._environ,
                   "platform": platform}
            obj = self._factory(ctx)
            thread = threading.Thread(
                target=self._run, args=(obj, platform), daemon=True,
                name="web-%s-bridge" % platform)
            with self._lock:
                self._obj = obj
                self._thread = thread
                self._state = "running"
                self._detail = "%s线程已启动" % label
                self._started_at = time.strftime("%Y-%m-%d %H:%M:%S")
            thread.start()
            self._log.info("[web-bridge] %s已启动（同进程托管）", label)
            return self.status()
        except BridgeError as e:
            self._release_after_failure(acquired_here)
            self._set_state("error", str(e), error=str(e))
            self._log.error("[web-bridge] 启动失败：%s", e)
            raise
        except ImportError as e:
            self._release_after_failure(acquired_here)
            dep = getattr(e, "name", None) or str(e)
            msg = ("缺少依赖 %s —— %s需要它（手机包已内置；PC 请先安装）"
                   % (dep, label))
            self._set_state("error", msg, error=msg)
            self._log.error("[web-bridge] 启动失败：%s", msg)
            raise BridgeError(msg)
        except Exception as e:                     # noqa: BLE001
            self._release_after_failure(acquired_here)
            msg = "%s: %s" % (type(e).__name__, e)
            self._set_state("error", "%s启动失败：%s" % (label, msg), error=msg)
            self._log.exception("[web-bridge] 启动异常")
            raise BridgeError("%s启动失败：%s" % (label, msg))

    def _release_after_failure(self, acquired_here):
        if not acquired_here or not self._mutex_held:
            return
        self._mutex_held = False
        try:
            self._release_fn()
        except Exception:                          # noqa: BLE001
            pass

    def _run(self, obj, platform="wecom"):
        label = platform_label(platform)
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
                self._detail = "%s已停止" % label
                self._obj = None
        self._log.info("[web-bridge] %s线程已结束", label)

    def stop(self):
        held = False
        with self._lock:
            obj = self._obj
            thread = self._thread
            label = platform_label(self._platform)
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
                self._detail = "正在停止%s…" % label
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
                self._detail = "%s已停止" % label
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


# 语义更准确的别名（旧名字保留给既有调用方 / 测试）
PlatformBridgeHost = WeComBridgeHost
