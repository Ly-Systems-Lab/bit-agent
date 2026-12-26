#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AO Agent Web 控制台（v2 的第三种薄入口 —— 阶段 0）。

定位：
  · 与 `app/cli.py`（终端）和 `app/bridge.py`（聊天平台）并列，共用
    `core/edge_app.py` 装配出的同一套比特核心；
  · 给手机 / 小白用户一个网页：固定配置向导（`.env` 白名单字段）+ 气泡对话页
    （流式工具进度）+ 状态页；
  · 默认只监听 127.0.0.1，API 用启动时生成的随机令牌 + 同源校验保护；
  · 可在 PC / Android 薄壳上托管聊天平台机器人（企业微信 / 飞书，同进程线程、
    共享 EdgeApp；同一时间只托管一个平台，由配置页 PLATFORM 选择）。

用法：
    python -X utf8 app/web.py                 # http://127.0.0.1:8787
    python -X utf8 app/web.py --port 8787 --open
    python -X utf8 app/web.py --env-file /path/to/.env   # 测试/多实例（可选）

约定：
  · `.env` 在进程启动时读取；在配置页保存后会用新配置重建 EdgeApp，但当前会话与
    历史会保留；运行中的平台桥会先停止、保存后再按原状态/自动启动项拉起；
  · Web 会话与上传图片持久化在本机 `data/` 下（保留最近 50 个会话，刷新页面
    或服务重启后仍可继续）；平台桥自身不改动；
  · 密钥只写不读：浏览器只会看到「已保存 / 未填写」，不会拿到明文；
  · 不把 Web 控制台做成终端：对话页走 EdgeApp 流式工具进度，斜杠命令与 CLI 同语义。
"""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import html
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import queue
import secrets
import sys
import threading
import time
import urllib.parse
import webbrowser

from common import ROOT, read_version
from core import context_footer
from core.agent_models import ModelProfile, probe_profile
from core.agent_vision import (
    VISION_MAX_BYTES, build_image_prompt, detect_image_mime,
)
from core.edge_app import build_edge_agent
from core.harness_edge import format_compact_result
from web_bridge import (
    BridgeError, WeComBridgeHost, platform_from_env, platform_label,
)
from web_config import (
    ConfigError, config_view as _config_view, load_env_file, make_getters,
    save_config as _save_config_file, _atomic_write_bytes,
    sync_model_store, sync_vision_store, validate_and_prepare,
)
from web_sessions import MAX_SESSIONS, WebSessionStore, new_session_id
from update_check import check_for_update

import common as _common

WEB_PORT_DEFAULT = 8787
WEB_MAX_BODY = 2 * 1024 * 1024
WEB_IMAGE_MAX_BYTES = VISION_MAX_BYTES

PROJECT_GITHUB = "https://github.com/Ly-Systems-Lab/ao-agent"
PROJECT_GITEE = "https://gitee.com/LY115LY/ao-agent"
ATTRIBUTION_LINE = (
    "AO Agent · 比特 BiTe · Copyright 2026 Ly-Systems-Lab · "
    f"GitHub {PROJECT_GITHUB} · Gitee {PROJECT_GITEE}"
)
STATIC_FILES = {
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/assets/tx.png": ("assets/tx.png", "image/png"),
    "/markdown.js": ("markdown.js", "application/javascript; charset=utf-8"),
    "/vendor/markdown-it.min.js": (
        "vendor/markdown-it.min.js",
        "application/javascript; charset=utf-8"),
    "/vendor/katex/katex.min.js": (
        "vendor/katex/katex.min.js",
        "application/javascript; charset=utf-8"),
    "/vendor/katex/katex.min.css": (
        "vendor/katex/katex.min.css", "text/css; charset=utf-8"),
}
_KATEX_FONT_NAMES = (
    "KaTeX_AMS-Regular", "KaTeX_Caligraphic-Bold", "KaTeX_Caligraphic-Regular",
    "KaTeX_Fraktur-Bold", "KaTeX_Fraktur-Regular", "KaTeX_Main-Bold",
    "KaTeX_Main-BoldItalic", "KaTeX_Main-Italic", "KaTeX_Main-Regular",
    "KaTeX_Math-BoldItalic", "KaTeX_Math-Italic", "KaTeX_SansSerif-Bold",
    "KaTeX_SansSerif-Italic", "KaTeX_SansSerif-Regular",
    "KaTeX_Script-Regular", "KaTeX_Size1-Regular", "KaTeX_Size2-Regular",
    "KaTeX_Size3-Regular", "KaTeX_Size4-Regular", "KaTeX_Typewriter-Regular",
)
for _font_name in _KATEX_FONT_NAMES:
    _font_rel = f"vendor/katex/fonts/{_font_name}.woff2"
    STATIC_FILES[f"/{_font_rel}"] = (_font_rel, "font/woff2")


def _active_tools(edge):
    """状态页/接口展示的「当前真正启用的工具」（与 Runner 实际工具集同口径）。"""
    runner = getattr(edge, "runner", None)
    fn = getattr(runner, "enabled_tool_names", None)
    if callable(fn):
        try:
            return list(fn())
        except Exception:                          # noqa: BLE001
            pass
    tools = ["device_control"]
    if getattr(edge, "memory_manager", None) is not None:
        tools.append("remember")
    if getattr(edge, "web_service", None) is not None:
        tools.extend(["web_search", "web_fetch"])
    if getattr(edge, "ragbox_service", None) is not None:
        tools.extend(["ragbox_locate", "ragbox_chunk"])
    if getattr(edge, "vision_service", None) is not None:
        tools.append("look_at_image")
    return tools


def _new_session_id():
    return new_session_id()


def reconfigure_stdio():
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            if stream is not None and hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:                          # noqa: BLE001
            pass


def setup_logging(verbose=False):
    """Web 日志落 `logs/web.log`（轮转 2MB×3）；stderr 只显示 WARNING（-v 显示 INFO）。"""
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
            os.path.join(logdir, "web.log"), maxBytes=2 * 1024 * 1024,
            backupCount=3, encoding="utf-8")
        fh.setLevel(logging.INFO)
        fh.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)s %(name)s %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S"))
        root.addHandler(fh)
    except Exception:                              # noqa: BLE001
        pass
    root.setLevel(logging.INFO)
    logging.getLogger("bridge").setLevel(logging.INFO)


class BusyError(Exception):
    """当前有对话/压缩在进行，不能同时改配置或切换会话。"""


class SessionError(Exception):
    """会话不存在或不可操作。"""


class ImageError(Exception):
    """Web 图片上传 / 校验失败（中文，直接回给用户）。"""


HELP_TEXT = """\
比特 Web 控制台 · 斜杠命令（与 CLI 同语义）
  /help                                显示本帮助
  /model [编号|档案名|reset]           查看 / 切换模型档案（切换前会探测）
  /model ctx [档案名] <窗口大小>        调上下文窗口（如 131072 或 128k）
  /persona [编号|名字|set <文本>|reset] 查看 / 切换人格
  /memory [add|forget|search|clear ...] 查看 / 管理长期记忆
  /vision [local|cloud] [模型名]        查看 / 切换视觉识图后端
  /compact [重点]                      手动把当前会话压成摘要并清空历史
  /new                                 开新会话（清空当前对话上下文）
  /status                              查看当前模型 / 人格 / 记忆 / 工具 / 平台桥状态
  /stop                                中断在途请求

其余文字作为对话发给模型。配置改动请到「配置」页保存。"""


class WebRuntime:
    """一套 Web 进程内的运行态：EdgeApp + 当前会话 + 配置 + 企业微信桥。"""

    def __init__(self, root=None, env_path=None, environ=None,
                 sync_common_env=None, edge_factory=None, probe_fn=None,
                 bridge_factory=None, bridge_mutex_fn=None,
                 auto_start_bridge=None, bridge_environ=None,
                 session_store=None):
        self.root = os.path.abspath(root or ROOT)
        self.env_path = os.path.abspath(
            env_path or os.path.join(self.root, ".env"))
        self.environ = os.environ if environ is None else environ
        if sync_common_env is None:
            sync_common_env = (
                os.path.abspath(self.root) == os.path.abspath(ROOT))
        self._sync_common = bool(sync_common_env)
        self._log = logging.getLogger("web")
        self._edge_factory = edge_factory
        self._probe_fn = probe_fn or probe_profile
        self._notices = []
        self._notice_lock = threading.Lock()
        self._state_lock = threading.RLock()
        self._chat_lock = threading.Lock()
        self._active_lock = threading.Lock()
        self._active_runner = None
        self._config_lock = threading.Lock()
        self._started_at = time.time()

        self._env = load_env_file(self.env_path)
        # Web 控制台云优先：未显式指定 harness 时默认云端 OpenAI 兼容接口
        # （手机端没有本地 Ollama，且与配置向导 Schema 的默认值一致）。
        if not (self._env.get("CC_HARNESS") or "").strip():
            self._env["CC_HARNESS"] = "openai"
        self._sync_common_env()
        self._edge = self._build_edge(self._env)
        self._sessions = session_store or WebSessionStore(
            self.root, max_sessions=MAX_SESSIONS, log_fn=self._log)
        cur = self._sessions.get_current()
        if not cur:
            existing = self._sessions.list_sessions(limit=1)
            cur = existing[0]["id"] if existing else new_session_id()
        self.session_id = cur
        self._sessions.set_current(cur)
        self._last_usage = None
        self._restore_session_into_runner(cur)

        self._bridge = WeComBridgeHost(
            self.root, get_env=lambda: self._env,
            get_runner=lambda: self._edge.runner,
            factory=bridge_factory, mutex_fn=bridge_mutex_fn,
            log_fn=logging.getLogger("bridge"),
            environ=bridge_environ if bridge_environ is not None else self.environ)

        auto = (auto_start_bridge if auto_start_bridge is not None
                else self._get_bool(self._env, "CC_WEB_AUTOSTART_BRIDGE", False))
        if auto and self._has_bridge_creds(self._env):
            self._try_autostart_bridge()

    # ---------------- 装配 / 配置 ----------------

    def _sync_common_env(self):
        if self._sync_common:
            try:
                _common.ENV.clear()
                _common.ENV.update(self._env)
            except Exception:                      # noqa: BLE001
                pass

    def _get_bool(self, env, key, default=True):
        _, _, gb = make_getters(env, environ=self.environ)
        return gb(key, default)

    @staticmethod
    def _has_bridge_creds(env):
        platform = platform_from_env(env)
        if platform == "feishu":
            return bool((env.get("FEISHU_APP_ID") or "").strip()
                        and (env.get("FEISHU_APP_SECRET") or "").strip())
        if platform == "slack":
            return bool((env.get("SLACK_BOT_TOKEN") or "").strip()
                        and (env.get("SLACK_APP_TOKEN") or "").strip())
        return bool((env.get("WECOM_BOT_ID") or "").strip()
                    and (env.get("WECOM_BOT_SECRET") or "").strip())

    def _build_edge(self, env):
        get, gi, gb = make_getters(env, environ=self.environ)
        if self._edge_factory is not None:
            return self._edge_factory(env, get, gi, gb)
        return build_edge_agent(get, gi, gb, env=env, root=self.root)

    # ---------------- 本地会话 / 图片存储 ----------------

    def _restore_session_into_runner(self, sid):
        """把某会话的持久化上下文装回当前 Runner 的共享历史表。"""
        if not sid:
            return
        rec = self._sessions.get_session(sid)
        runner = getattr(self._edge, "runner", None)
        fn = getattr(runner, "session_restore", None)
        if not callable(fn):
            return
        try:
            fn(sid, (rec or {}).get("history") or [],
               (rec or {}).get("summary") or "")
        except Exception as e:                     # noqa: BLE001
            self._log.warning("[web] 恢复会话上下文失败：%s", e)

    def _snapshot_session(self, sid):
        """读取某会话当前的规范化历史与摘要；无能力/失败返回 `(None, None)`。"""
        runner = getattr(self._edge, "runner", None)
        fn = getattr(runner, "session_snapshot", None)
        if not callable(fn):
            return None, None
        try:
            hist, summary = fn(sid)
            return hist, summary
        except Exception as e:                     # noqa: BLE001
            self._log.warning("[web] 读取会话上下文失败：%s", e)
            return None, None

    @staticmethod
    def _detail_from_record(sid, rec):
        if rec is None:
            return {"id": sid, "title": "新会话", "messages": [],
                    "count": 0, "created_at": None, "updated_at": None}
        msgs = list(rec.get("messages") or [])
        return {"id": rec["id"], "title": rec.get("title") or "新会话",
                "messages": msgs, "count": len(msgs),
                "created_at": rec.get("created_at"),
                "updated_at": rec.get("updated_at")}

    def sessions_payload(self):
        with self._state_lock:
            cur = self.session_id
        return {"ok": True, "current_id": cur,
                "sessions": self._sessions.list_sessions()}

    def session_detail(self, sid=None):
        with self._state_lock:
            cur = self.session_id
        target = (sid or cur or "").strip() or cur
        rec = self._sessions.get_session(target)
        if rec is None and target != cur:
            return None
        return self._detail_from_record(target, rec)

    def switch_session(self, sid):
        sid = str(sid or "").strip()
        if not sid:
            raise SessionError("缺少会话 ID")
        if not self._chat_lock.acquire(blocking=False):
            raise BusyError("当前有对话在进行，请先等待完成或停止后再切换会话。")
        try:
            rec = self._sessions.get_session(sid)
            if rec is None:
                raise SessionError("会话不存在或已被删除")
            with self._state_lock:
                self.session_id = sid
                self._last_usage = None
                self._sessions.set_current(sid)
                self._restore_session_into_runner(sid)
            return self._detail_from_record(sid, rec)
        finally:
            self._chat_lock.release()

    def delete_session(self, sid):
        sid = str(sid or "").strip()
        if not sid:
            raise SessionError("缺少会话 ID")
        if not self._chat_lock.acquire(blocking=False):
            raise BusyError("当前有对话在进行，请先等待完成或停止后再删除会话。")
        try:
            with self._state_lock:
                cur = self.session_id
            exists = self._sessions.has_session(sid)
            if not exists and sid != cur:
                raise SessionError("会话不存在或已被删除")
            self._sessions.delete_session(sid)
            runner = getattr(self._edge, "runner", None)
            drop = getattr(runner, "session_drop", None)
            if callable(drop):
                try:
                    drop(sid)
                except Exception:                  # noqa: BLE001
                    pass
            if sid == cur:
                remaining = self._sessions.list_sessions(limit=1)
                new_sid = remaining[0]["id"] if remaining else new_session_id()
                with self._state_lock:
                    self.session_id = new_sid
                    self._last_usage = None
                    self._sessions.set_current(new_sid)
                    self._restore_session_into_runner(new_sid)
            with self._state_lock:
                now_sid = self.session_id
            return self._detail_from_record(
                now_sid, self._sessions.get_session(now_sid))
        finally:
            self._chat_lock.release()

    # ---------------- 上传图片 ----------------

    def upload_image(self, data, original_name=""):
        vs = getattr(self._edge, "vision_service", None)
        if vs is None:
            raise ImageError("视觉识图未启用（CC_VISION=0），暂时不能发送图片。")
        if not isinstance(data, (bytes, bytearray)) or not data:
            raise ImageError("图片内容为空")
        if len(data) > WEB_IMAGE_MAX_BYTES:
            raise ImageError(
                f"图片超过上限（{WEB_IMAGE_MAX_BYTES // (1024 * 1024)} MB）")
        mime, ext = detect_image_mime(data[:16])
        if not mime or not ext:
            raise ImageError("格式不支持：只支持 PNG / JPEG / GIF / WebP / BMP 图片")
        with self._state_lock:
            sid = self.session_id
        try:
            return self._sessions.save_upload(
                sid, bytes(data), mime, ext, original_name=original_name)
        except Exception as e:                     # noqa: BLE001
            raise ImageError(f"保存图片失败：{type(e).__name__}: {e}")

    def get_attachment(self, attachment_id):
        return self._sessions.get_attachment(attachment_id)

    def _prepare_image_chat(self, image_id, caption):
        aid = str(image_id or "").strip()
        if not aid:
            raise ImageError("缺少图片 ID")
        found = self._sessions.get_attachment(aid)
        if not found:
            raise ImageError("图片不存在或已被清理，请重新选择")
        meta, path = found
        with self._state_lock:
            sid = self.session_id
        if meta.get("session_id") != sid:
            raise ImageError("图片属于其他会话，请重新选择")
        vs = getattr(self._edge, "vision_service", None)
        if vs is None:
            raise ImageError("视觉识图未启用（CC_VISION=0），暂时不能发送图片。")
        try:
            with open(path, "rb") as f:
                head = f.read(16)
            size = os.path.getsize(path)
        except OSError as e:
            raise ImageError(f"读取图片失败：{e}")
        mime, ext = detect_image_mime(head)
        if not mime or not ext:
            raise ImageError("图片文件内容不是支持的格式")
        if size > WEB_IMAGE_MAX_BYTES:
            raise ImageError(
                f"图片超过上限（{WEB_IMAGE_MAX_BYTES // (1024 * 1024)} MB）")
        prompt = build_image_prompt(
            path, size, ext, caption=caption, vision_tool_enabled=True)
        display = {"id": meta["id"], "mime": mime,
                   "name": meta.get("name") or ("image" + ext), "size": size}
        return prompt, display

    def validate_image_input(self, image_id):
        # 仅做校验与归属检查（不触发模型调用）
        self._prepare_image_chat(image_id, "")

    def _note(self, text):
        with self._notice_lock:
            self._notices.append({
                "time": time.strftime("%H:%M:%S"), "text": str(text)})
            if len(self._notices) > 100:
                del self._notices[:-100]
        self._log.info("[web] %s", text)

    def config_view(self):
        env = load_env_file(self.env_path)
        view = _config_view(self.root, env)
        try:
            rel = os.path.relpath(self.env_path, self.root)
            if rel.startswith(".."):
                rel = os.path.basename(self.env_path)
        except ValueError:
            rel = os.path.basename(self.env_path)
        view["env_path"] = rel.replace("\\", "/")
        return view

    def save_config(self, values):
        result = None
        with self._config_lock:
            if not self._chat_lock.acquire(blocking=False):
                raise BusyError("当前有对话在进行，请先等待完成或停止后再保存配置。")
            try:
                with self._state_lock:
                    old_env = dict(self._env)
                    old_bytes = None
                    existed = os.path.exists(self.env_path)
                    if existed:
                        with open(self.env_path, "rb") as f:
                            old_bytes = f.read()
                    b_status = self._bridge.status()
                    was_running = b_status.get("state") in ("running", "starting")
                    if was_running:
                        self._bridge.stop()
                    new_edge = None
                    try:
                        new_env = _save_config_file(
                            self.env_path, values, root=self.root,
                            log_fn=self._log)
                        new_edge = self._build_edge(new_env)
                    except Exception as e:         # noqa: BLE001
                        # 回滚 .env 与运行档案，别留下“文件改了、进程没变”的半状态
                        try:
                            if existed and old_bytes is not None:
                                _atomic_write_bytes(self.env_path, old_bytes)
                            elif not existed and os.path.exists(self.env_path):
                                os.remove(self.env_path)
                        except Exception:          # noqa: BLE001
                            self._log.warning("[web] 回滚 .env 失败")
                        try:
                            sync_model_store(self.root, old_env, log_fn=self._log)
                            sync_vision_store(self.root, old_env, log_fn=self._log)
                        except Exception:          # noqa: BLE001
                            pass
                        if isinstance(e, ConfigError):
                            raise
                        raise ConfigError(
                            f"应用配置失败：{type(e).__name__}: {e}")
                    self._env = new_env
                    self._edge = new_edge
                    self._sync_common_env()
                    # 保存配置不再重置会话：新 Runner 的共享历史表是新的，
                    # 把当前会话的持久化上下文装回去，聊天记录继续保留。
                    self._last_usage = None
                    self._restore_session_into_runner(self.session_id)

                self._note("配置已保存并生效（当前会话与历史已保留）")
                restarted = False
                auto = self._get_bool(self._env, "CC_WEB_AUTOSTART_BRIDGE", False)
                label = platform_label(platform_from_env(self._env))
                if (was_running or auto) and self._has_bridge_creds(self._env):
                    try:
                        self._bridge.start()
                        restarted = True
                    except BridgeError as e:
                        self._note(f"配置已保存，但{label}启动失败：{e}")
                result = {
                    "ok": True,
                    "message": "配置已保存并生效（当前会话与历史已保留）" +
                               (f"；{label}已重新启动" if restarted else ""),
                    "restarted_bridge": restarted,
                }
            finally:
                self._chat_lock.release()
        result["status"] = self.status()
        return result

    def test_llm(self, values):
        current = load_env_file(self.env_path)
        _, errors, merged = validate_and_prepare(values, current, root=self.root)
        if errors:
            raise ConfigError(errors)
        base = (merged.get("CC_CLOUD_BASE_URL") or "").strip()
        model = (merged.get("CC_CLOUD_MODEL") or "").strip()
        key_env = ((merged.get("CC_CLOUD_API_KEY_ENV") or "").strip()
                   or "CC_CLOUD_API_KEY")
        if not base or not model:
            raise ConfigError(["请先填写云端 API 地址和模型名称再测试"])
        profile = ModelProfile(
            id="cloud", harness="openai", model=model, base_url=base,
            api_key_env=key_env,
            num_ctx=32768, num_predict=1024)
        probe_env = dict(merged)
        try:
            ok, detail = self._probe_fn(profile, env=probe_env, timeout=20)
            return {"ok": bool(ok), "detail": str(detail or "")}
        except Exception as e:                     # noqa: BLE001
            return {"ok": False, "detail": f"探测出错：{type(e).__name__}: {e}"}

    # ---------------- 平台桥 ----------------

    def start_bridge(self):
        try:
            st = self._bridge.start()
            label = (st or {}).get("platform_label") or "机器人"
            self._note(f"{label}已启动")
            return st
        except BridgeError as e:
            self._note(f"机器人启动失败：{e}")
            raise

    def stop_bridge(self):
        st = self._bridge.stop()
        label = (st or {}).get("platform_label") or "机器人"
        self._note(f"{label}已停止")
        return st

    def _try_autostart_bridge(self):
        try:
            st = self._bridge.start()
            label = (st or {}).get("platform_label") or "机器人"
            self._note(f"已按配置自动启动{label}")
        except BridgeError as e:
            self._note(f"自动启动机器人失败：{e}")

    def shutdown(self):
        try:
            if self.chat_busy():
                self.stop_chat()
        except Exception:                          # noqa: BLE001
            pass
        try:
            if self._bridge.status().get("state") in ("running", "starting"):
                self._bridge.stop()
        except Exception:                          # noqa: BLE001
            pass

    # ---------------- 会话 / 命令 ----------------

    def _clone_runner(self):
        runner = self._edge.runner
        return runner.clone() if hasattr(runner, "clone") else runner

    def chat_busy(self):
        return self._chat_lock.locked()

    def _set_active(self, runner):
        with self._active_lock:
            self._active_runner = runner

    def _get_active(self):
        with self._active_lock:
            return self._active_runner

    def stop_chat(self):
        r = self._get_active()
        if r is None:
            return False
        try:
            r.kill_current()
        except Exception as e:                     # noqa: BLE001
            self._log.warning("[web] 中断在途请求失败：%s", e)
        return True

    def new_session(self):
        if not self._chat_lock.acquire(blocking=False):
            raise BusyError("当前有对话在进行，请先等待完成或停止后再开新会话。")
        try:
            sid = new_session_id()
            with self._state_lock:
                self.session_id = sid
                self._last_usage = None
                self._sessions.set_current(sid)
                self._restore_session_into_runner(sid)
            return sid
        finally:
            self._chat_lock.release()

    def status_text(self):
        e = self._edge
        try:
            p = e.model_manager.current()
            model_line = (f"模型：{p.id} · {p.display_label} · {p.model or '（未配置）'}"
                          f" · 窗口 {p.num_ctx} · 输出预留 {p.num_predict}"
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
            memory_line = f"长期记忆：{mm.count()} 条"
        except Exception as ex:                    # noqa: BLE001
            memory_line = f"长期记忆：（读取失败：{type(ex).__name__}: {ex}）"
        ws = e.web_service
        web_line = (f"联网搜索：已启用 · provider={ws.provider_name}" if ws is not None
                    else "联网搜索：未启用")
        rs = getattr(e, "ragbox_service", None)
        rag_line = "外置记忆：已启用" if rs is not None else "外置记忆：未启用"
        vs = getattr(e, "vision_service", None)
        if vs is not None:
            try:
                vp = vs.current()
                vision_line = f"视觉识图：已启用 · 后端 {vp.id} · {vp.model or '（未配置）'}"
            except Exception as ex:                # noqa: BLE001
                vision_line = f"视觉识图：（读取失败：{type(ex).__name__}: {ex}）"
        else:
            vision_line = "视觉识图：未启用"
        tools = _active_tools(e)
        b = self._bridge.status()
        bridge_line = f"平台桥：{b.get('platform_label') or '机器人'} · {b.get('state')}"
        if b.get("detail"):
            bridge_line += f"（{b.get('detail')}）"
        return "\n".join([
            model_line, usage_line, persona_line, memory_line, web_line,
            rag_line, vision_line, bridge_line,
            "工具：" + " / ".join(tools),
            f"会话：{self.session_id}",
        ])

    def _run_command(self, text):
        low = text.lower()
        if low == "/stop":
            stopped = self.stop_chat()
            return ("⏹ 已请求中断在途请求。" if stopped else "当前没有在途请求。"), True
        if low in ("/quit", "/exit"):
            return "Web 控制台常驻运行；关闭浏览器页面即可（服务仍在后台）。", True
        if low in ("/help", "/h", "/?"):
            return HELP_TEXT, True
        if low == "/status":
            return self.status_text(), True
        if not self._chat_lock.acquire(blocking=False):
            return "⚠️ 当前有对话在进行，请先等待完成或停止后再执行该命令。", False
        try:
            if low == "/new":
                sid = new_session_id()
                with self._state_lock:
                    self.session_id = sid
                    self._last_usage = None
                    self._sessions.set_current(sid)
                    self._restore_session_into_runner(sid)
                return ("已开新会话：下一轮不会记得之前的内容"
                        "（人格 / 长期记忆 / 模型档案不受影响）。"), True
            if low == "/model" or low.startswith("/model ") or low.startswith("/model\t"):
                arg = text[len("/model"):].strip()
                fn = getattr(self._edge.runner, "model_command", None)
                if fn is None:
                    return "⚠️ 当前运行器没有模型档案能力。", False
                try:
                    return fn(arg, actor="web"), True
                except Exception as e:             # noqa: BLE001
                    return f"⚠️ 处理 /model 时出错：{type(e).__name__}: {e}", False
            if (low == "/persona" or low.startswith("/persona ")
                    or low.startswith("/persona\t")):
                arg = text[len("/persona"):].strip()
                pm = self._edge.persona_manager
                if pm is None:
                    return "当前没有启用 AO Agent 人格层。", False
                try:
                    return pm.command(arg, actor="web"), True
                except Exception as e:             # noqa: BLE001
                    return f"⚠️ 处理 /persona 时出错：{type(e).__name__}: {e}", False
            if (low == "/memory" or low.startswith("/memory ")
                    or low.startswith("/memory\t")):
                arg = text[len("/memory"):].strip()
                mm = self._edge.memory_manager
                if mm is None:
                    return "当前没有启用 AO Agent 长期记忆层。", False
                try:
                    return mm.command(arg, actor="web"), True
                except Exception as e:             # noqa: BLE001
                    return f"⚠️ 处理 /memory 时出错：{type(e).__name__}: {e}", False
            if (low == "/vision" or low.startswith("/vision ")
                    or low.startswith("/vision\t")):
                arg = text[len("/vision"):].strip()
                vm = getattr(self._edge, "vision_service", None)
                if vm is None:
                    return "当前没有启用 AO Agent 视觉识图层（CC_VISION=0）。", False
                try:
                    return vm.command(arg, actor="web"), True
                except Exception as e:             # noqa: BLE001
                    return f"⚠️ 处理 /vision 时出错：{type(e).__name__}: {e}", False
            if (low == "/compact" or low.startswith("/compact ")
                    or low.startswith("/compact\t")):
                arg = text[len("/compact"):].strip()
                clone = self._clone_runner()
                fn = getattr(clone, "compact", None)
                if not callable(fn):
                    return "⚠️ 当前运行器没有手动压缩能力。", False
                clear = getattr(clone, "clear_stop", None)
                if callable(clear):
                    clear()
                self._set_active(clone)
                try:
                    res = fn(self.session_id, arg)
                finally:
                    self._set_active(None)
                if isinstance(res, dict) and res.get("kind") == "ok":
                    self._last_usage = None
                return format_compact_result(res), bool(
                    isinstance(res, dict) and res.get("kind") == "ok")
            cmd = text.split(None, 1)[0]
            return (f"❌ 未知命令 `{cmd}`。发 /help 查看可用命令。\n"
                    "> 普通对话直接输入文字即可。"), False
        finally:
            self._chat_lock.release()

    def _result_event(self, res):
        if not isinstance(res, dict):
            return {"type": "done", "ok": False,
                    "text": f"⚠️ 运行器返回了意外的结果：{res!r}"}
        stopped = bool(res.get("stopped"))
        if stopped:
            return {"type": "done", "ok": True, "stopped": True,
                    "text": "⏹ 已中断在途请求。"}
        text = (res.get("text") or "").strip()
        footer, status = context_footer.resolve_footer(
            res, show=self._get_bool(self._env, "CC_SHOW_USAGE", True))
        if status:
            self._last_usage = status
        if text and footer:
            out = text + footer
        elif text:
            out = text
        else:
            out = ("（没有返回内容）" if not res.get("is_error")
                   else "❌ 请求失败（没有返回内容）")
        return {
            "type": "done", "ok": bool(res.get("ok")), "text": out,
            "stopped": False, "timed_out": bool(res.get("timed_out")),
            "meta": {
                "duration": res.get("duration"),
                "tools": res.get("tools"),
                "usage": context_footer.usage_summary(status) if status else "",
            },
        }

    def _persist_turn(self, sid, user_entry, assistant_text,
                      assistant_ok=True, assistant_stopped=False,
                      save_context=True, assistant_kind=""):
        """把一轮对话写入本地会话库（顺带更新模型上下文快照）。"""
        if not sid:
            return
        try:
            hist, summary = (self._snapshot_session(sid)
                             if save_context else (None, None))
            assistant = {"role": "assistant", "text": str(assistant_text or "")}
            if assistant_ok is False:
                assistant["kind"] = "error"
            elif assistant_kind:
                assistant["kind"] = str(assistant_kind)
            if assistant_stopped:
                assistant["stopped"] = True
            title_hint = (user_entry.get("text") or "").strip()
            if not title_hint and user_entry.get("image"):
                title_hint = "图片消息"
            self._sessions.add_messages(
                sid, [user_entry, assistant], title_hint=title_hint or None,
                history=hist, summary=summary)
        except Exception as e:                     # noqa: BLE001
            self._log.exception("[web] 保存会话失败：%s", e)

    def chat_events(self, text, image_id=""):
        """生成对话事件（start / progress / done）；供 HTTP 流式输出消费。

        支持一并传 `image_id`（`/api/upload` 的返回值）：只有图片没有文字也允许；
        内部会把图片提示拼好后交给模型，同时把用户原话 + 图片元数据写进展示记录。
        """
        text = (text or "").strip()
        image_id = str(image_id or "").strip()
        if not text and not image_id:
            yield {"type": "done", "ok": False, "text": "请输入内容。"}
            return

        model_text = text
        display_image = None
        if image_id:
            try:
                model_text, display_image = self._prepare_image_chat(
                    image_id, text)
            except ImageError as e:
                yield {"type": "done", "ok": False, "text": f"⚠️ {e}"}
                return
        elif text.startswith("/"):
            before = self.session_id
            out, ok = self._run_command(text)
            after = self.session_id
            changed = after != before
            low = text.lower()
            if low not in ("/stop", "/quit", "/exit"):
                ent = {"role": "user", "text": text}
                if changed:
                    if self._sessions.has_session(before):
                        self._persist_turn(before, ent, out, assistant_ok=ok,
                                           save_context=False,
                                           assistant_kind="command")
                else:
                    self._persist_turn(before, ent, out, assistant_ok=ok,
                                       assistant_kind="command")
            yield {"type": "command", "text": out}
            done = {"type": "done", "ok": bool(ok), "text": out,
                    "kind": "command"}
            if changed:
                done["session_id"] = after
                done["session_switched"] = True
            yield done
            return

        if not self._chat_lock.acquire(blocking=False):
            raise BusyError("当前已有一轮对话在进行，请等待完成或先停止。")
        runner = None
        worker = None
        try:
            runner = self._clone_runner()
            self._set_active(runner)
            clear = getattr(runner, "clear_stop", None)
            if callable(clear):
                clear()
            q = queue.Queue()
            with self._state_lock:
                session_id = self.session_id
            user_entry = {"role": "user", "text": text}
            if display_image:
                user_entry["image"] = display_image

            def on_progress(desc, n_tools=0):
                q.put({"type": "progress", "text": str(desc),
                       "n": int(n_tools or 0)})

            def work():
                ev = {"type": "done", "ok": False, "text": "⚠️ 未知错误"}
                try:
                    res = runner.run(model_text, session_id, self.root,
                                     on_progress=on_progress)
                    ev = self._result_event(res)
                except Exception as e:             # noqa: BLE001
                    self._log.exception("[web] 对话异常")
                    ev = {"type": "done", "ok": False,
                          "text": f"⚠️ 处理消息时出错：{type(e).__name__}: {e}"}
                finally:
                    self._set_active(None)
                self._persist_turn(
                    session_id, user_entry, ev.get("text", ""),
                    assistant_ok=ev.get("ok"),
                    assistant_stopped=bool(ev.get("stopped")))
                q.put(ev)

            worker = threading.Thread(target=work, daemon=True,
                                      name="web-chat")
            worker.start()
            yield {"type": "start", "session": session_id}
            while True:
                ev = q.get()
                yield ev
                if ev.get("type") == "done":
                    break
        finally:
            if worker is not None and worker.is_alive():
                try:
                    if runner is not None:
                        runner.kill_current()
                except Exception:                  # noqa: BLE001
                    pass
                worker.join(timeout=3.0)
            self._set_active(None)
            try:
                self._chat_lock.release()
            except RuntimeError:
                pass

    # ---------------- 状态 ----------------

    def status(self):
        with self._state_lock:
            edge = self._edge
            env = dict(self._env)
            session_id = self.session_id
        try:
            p = edge.model_manager.current()
            key_env = (p.api_key_env or "CC_CLOUD_API_KEY")
            key_set = bool((env.get(key_env) or
                            (self.environ or {}).get(key_env) or "").strip())
            model = {
                "id": p.id, "harness": p.harness, "label": p.display_label,
                "model": p.model or "", "base_url": p.base_url or "",
                "num_ctx": p.num_ctx, "num_predict": p.num_predict,
                "summary": bool(p.summary), "api_key_set": key_set,
            }
        except Exception as e:                     # noqa: BLE001
            model = {"error": f"{type(e).__name__}: {e}"}
        try:
            persona = {"id": edge.persona_manager.current_id(),
                       "label": edge.persona_manager.current_label()}
        except Exception as e:                     # noqa: BLE001
            persona = {"error": f"{type(e).__name__}: {e}"}
        try:
            memory_count = edge.memory_manager.count()
        except Exception:                          # noqa: BLE001
            memory_count = None
        ws = edge.web_service
        rs = getattr(edge, "ragbox_service", None)
        vs = getattr(edge, "vision_service", None)
        vision = None
        if vs is not None:
            try:
                vp = vs.current()
                vision = {"provider": vp.id, "model": vp.model or "",
                          "label": vp.display_label}
            except Exception as e:                 # noqa: BLE001
                vision = {"error": f"{type(e).__name__}: {e}"}
        tools = _active_tools(edge)
        with self._notice_lock:
            notices = list(self._notices[-60:])
        session_title = self._sessions.title_of(session_id) or "新会话"
        return {
            "ok": True,
            "version": read_version(),
            "uptime_sec": int(time.time() - self._started_at),
            "session_id": session_id,
            "session_title": session_title,
            "chat_busy": self.chat_busy(),
            "model": model,
            "persona": persona,
            "memory_count": memory_count,
            "tools": tools,
            "vision": vision,
            "web_search": ({"enabled": True,
                            "provider": ws.provider_name}
                           if ws is not None else {"enabled": False}),
            "ragbox": {"enabled": rs is not None},
            "bridge": self._bridge.status(),
            "notices": notices,
        }


# ---------------- HTTP 服务 ----------------

def _ui_dir():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "web_ui")


def _host_only(host_header):
    h = (host_header or "").strip().lower()
    if not h:
        return ""
    if h.startswith("["):
        end = h.find("]")
        return h[:end + 1] if end >= 0 else h
    return h.rsplit(":", 1)[0] if ":" in h else h


def _make_handler():
    class BitWebHandler(BaseHTTPRequestHandler):
        server_version = "BitWeb/1.0"
        protocol_version = "HTTP/1.0"

        # —— 基础 ——

        def log_message(self, fmt, *args):
            logging.getLogger("web").debug("%s " + fmt,
                                           self.address_string(), *args)

        def _send_json(self, code, obj):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(body)
            except Exception:                      # noqa: BLE001
                pass

        def _send_bytes(self, code, data, ctype):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(data)
            except Exception:                      # noqa: BLE001
                pass

        def _check_host(self):
            host = _host_only(self.headers.get("Host", ""))
            if host and host not in self.server.allowed_hosts:
                self._send_json(403, {"ok": False, "error": "Host 不允许"})
                return False
            return True

        def _check_origin(self):
            origin = (self.headers.get("Origin") or "").strip()
            if not origin:
                return True
            try:
                p = urllib.parse.urlparse(origin)
            except Exception:                      # noqa: BLE001
                p = None
            host = (self.headers.get("Host") or "").strip().lower()
            if p and p.scheme == "http" and p.netloc.lower() == host:
                return True
            self._send_json(403, {"ok": False, "error": "跨源请求被拒绝"})
            return False

        def _check_token(self):
            got = self.headers.get("X-Bit-Token", "")
            if not got or not secrets.compare_digest(got, self.server.token):
                self._send_json(401, {"ok": False, "error": "缺少或错误的访问令牌"})
                return False
            return True

        def _read_json(self):
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise ValueError("Content-Length 不合法")
            if n < 0 or n > WEB_MAX_BODY:
                raise ValueError("请求体过大")
            raw = self.rfile.read(n) if n else b"{}"
            try:
                obj = json.loads(raw.decode("utf-8"))
            except Exception:                      # noqa: BLE001
                raise ValueError("请求体不是合法 JSON")
            if not isinstance(obj, dict):
                raise ValueError("请求体必须是 JSON 对象")
            return obj

        # —— GET ——

        def do_GET(self):
            if not self._check_host():
                return
            path = urllib.parse.urlsplit(self.path).path
            if path == "/":
                self._serve_index()
                return
            if path in STATIC_FILES:
                self._serve_static(path)
                return
            if path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            if path.startswith("/api/"):
                if not self._check_token():
                    return
                if path == "/api/status":
                    self._send_json(200, self.server.runtime.status())
                    return
                if path == "/api/config":
                    self._send_json(200, self.server.runtime.config_view())
                    return
                if path == "/api/update":
                    qs = urllib.parse.parse_qs(
                        urllib.parse.urlsplit(self.path).query)
                    vc = (qs.get("version_code") or [""])[0]
                    self._send_json(200, check_for_update(vc))
                    return
                if path == "/api/sessions":
                    self._send_json(200, self.server.runtime.sessions_payload())
                    return
                if path == "/api/session/detail":
                    qs = urllib.parse.parse_qs(
                        urllib.parse.urlsplit(self.path).query)
                    sid = (qs.get("session_id") or [""])[0]
                    detail = self.server.runtime.session_detail(sid or None)
                    if detail is None:
                        self._send_json(404, {"ok": False,
                                              "error": "会话不存在"})
                    else:
                        self._send_json(200, {"ok": True, "session": detail})
                    return
                if path.startswith("/api/attachment/"):
                    aid = urllib.parse.unquote(
                        path[len("/api/attachment/"):])
                    found = self.server.runtime.get_attachment(aid)
                    if not found:
                        self._send_json(404, {"ok": False,
                                              "error": "图片不存在"})
                        return
                    meta, full = found
                    try:
                        with open(full, "rb") as f:
                            data = f.read()
                    except OSError:
                        self._send_json(404, {"ok": False,
                                              "error": "图片文件缺失"})
                        return
                    self._send_bytes(200, data, meta.get("mime")
                                     or "application/octet-stream")
                    return
            self._send_json(404, {"ok": False, "error": "未找到"})

        def _serve_index(self):
            path = os.path.join(self.server.ui_dir, "index.html")
            try:
                with open(path, "r", encoding="utf-8") as f:
                    text = f.read()
            except OSError as e:
                self._send_json(500, {"ok": False,
                                      "error": f"页面文件缺失：{e}"})
                return
            text = text.replace("__BIT_TOKEN__",
                                html.escape(self.server.token, quote=True))
            text = text.replace("__BIT_VERSION__",
                                html.escape(read_version(), quote=True))
            self._send_bytes(200, text.encode("utf-8"),
                             "text/html; charset=utf-8")

        def _serve_static(self, path):
            rel, ctype = STATIC_FILES.get(
                path, (path.lstrip("/"), "application/octet-stream"))
            full = os.path.join(self.server.ui_dir, rel)
            try:
                with open(full, "rb") as f:
                    data = f.read()
            except OSError:
                self._send_json(404, {"ok": False, "error": "静态文件缺失"})
                return
            self._send_bytes(200, data, ctype)

        # —— POST ——

        def do_POST(self):
            if not self._check_host():
                return
            if not self._check_origin():
                return
            path = urllib.parse.urlsplit(self.path).path
            if not path.startswith("/api/"):
                self._send_json(404, {"ok": False, "error": "未找到"})
                return
            if not self._check_token():
                return
            rt = self.server.runtime
            if path == "/api/upload":
                self._handle_upload(rt)
                return
            try:
                data = self._read_json()
            except ValueError as e:
                self._send_json(400, {"ok": False, "error": str(e)})
                return
            if path == "/api/chat":
                self._handle_chat(rt, data)
                return
            if path == "/api/config":
                values = data.get("values")
                if not isinstance(values, dict):
                    self._send_json(400, {"ok": False,
                                          "error": "缺少 values 对象"})
                    return
                try:
                    self._send_json(200, rt.save_config(values))
                except ConfigError as e:
                    self._send_json(400, {"ok": False, "errors": e.errors})
                except BusyError as e:
                    self._send_json(409, {"ok": False, "error": str(e)})
                except Exception as e:             # noqa: BLE001
                    logging.getLogger("web").exception("[web] 保存配置失败")
                    self._send_json(500, {
                        "ok": False,
                        "error": f"保存配置失败：{type(e).__name__}: {e}"})
                return
            if path == "/api/config/test":
                values = data.get("values")
                if not isinstance(values, dict):
                    self._send_json(400, {"ok": False,
                                          "error": "缺少 values 对象"})
                    return
                try:
                    self._send_json(200, rt.test_llm(values))
                except ConfigError as e:
                    self._send_json(400, {"ok": False, "errors": e.errors})
                except Exception as e:             # noqa: BLE001
                    self._send_json(500, {
                        "ok": False,
                        "detail": f"测试失败：{type(e).__name__}: {e}"})
                return
            if path == "/api/stop":
                self._send_json(200, {"ok": True,
                                      "stopped": rt.stop_chat()})
                return
            if path == "/api/session/new":
                try:
                    sid = rt.new_session()
                    self._send_json(200, {"ok": True, "session_id": sid})
                except BusyError as e:
                    self._send_json(409, {"ok": False, "error": str(e)})
                return
            if path == "/api/session/switch":
                try:
                    detail = rt.switch_session(data.get("session_id"))
                    self._send_json(200, {"ok": True, "session": detail})
                except BusyError as e:
                    self._send_json(409, {"ok": False, "error": str(e)})
                except SessionError as e:
                    self._send_json(404, {"ok": False, "error": str(e)})
                except Exception as e:             # noqa: BLE001
                    logging.getLogger("web").exception("[web] 切换会话失败")
                    self._send_json(500, {
                        "ok": False,
                        "error": f"切换会话失败：{type(e).__name__}: {e}"})
                return
            if path == "/api/session/delete":
                try:
                    detail = rt.delete_session(data.get("session_id"))
                    self._send_json(200, {
                        "ok": True, "session": detail,
                        "current_id": detail.get("id")})
                except BusyError as e:
                    self._send_json(409, {"ok": False, "error": str(e)})
                except SessionError as e:
                    self._send_json(404, {"ok": False, "error": str(e)})
                except Exception as e:             # noqa: BLE001
                    logging.getLogger("web").exception("[web] 删除会话失败")
                    self._send_json(500, {
                        "ok": False,
                        "error": f"删除会话失败：{type(e).__name__}: {e}"})
                return
            if path == "/api/bridge/start":
                try:
                    st = rt.start_bridge()
                    self._send_json(200, {"ok": True, "bridge": st})
                except BridgeError as e:
                    self._send_json(400, {"ok": False, "error": str(e),
                                          "bridge": rt.status().get("bridge")})
                return
            if path == "/api/bridge/stop":
                try:
                    st = rt.stop_bridge()
                    self._send_json(200, {"ok": True, "bridge": st})
                except Exception as e:             # noqa: BLE001
                    self._send_json(500, {"ok": False,
                                          "error": f"{type(e).__name__}: {e}"})
                return
            self._send_json(404, {"ok": False, "error": "未找到"})

        def _handle_chat(self, rt, data):
            text = data.get("text")
            if text is None:
                text = ""
            if not isinstance(text, str):
                self._send_json(400, {"ok": False, "error": "text 必须是字符串"})
                return
            image_id = data.get("image_id") or ""
            if not isinstance(image_id, str):
                self._send_json(400, {"ok": False, "error": "image_id 必须是字符串"})
                return
            image_id = image_id.strip()
            if not text.strip() and not image_id:
                self._send_json(400, {"ok": False, "error": "请输入内容"})
                return
            if image_id:
                try:
                    rt.validate_image_input(image_id)
                except ImageError as e:
                    self._send_json(400, {"ok": False, "error": str(e)})
                    return
            if text.strip().lower() != "/stop" and rt.chat_busy():
                self._send_json(409, {"ok": False,
                                      "error": "当前已有一轮对话在进行，请等待完成或先停止。"})
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True

            def emit(ev):
                line = (json.dumps(ev, ensure_ascii=False) + "\n").encode("utf-8")
                try:
                    self.wfile.write(line)
                    self.wfile.flush()
                    return True
                except Exception:                  # noqa: BLE001
                    return False

            broken = False
            try:
                for ev in rt.chat_events(text, image_id=image_id):
                    if not emit(ev):
                        if not broken:
                            broken = True
                            rt.stop_chat()
            except BusyError as e:
                emit({"type": "done", "ok": False, "text": f"⚠️ {e}"})
            except Exception as e:                 # noqa: BLE001
                logging.getLogger("web").exception("[web] 对话处理失败")
                emit({"type": "done", "ok": False,
                      "text": f"⚠️ 处理消息时出错：{type(e).__name__}: {e}"})

        def _handle_upload(self, rt):
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                self._send_json(400, {"ok": False,
                                      "error": "Content-Length 不合法"})
                return
            if n <= 0:
                self._send_json(400, {"ok": False, "error": "没有收到图片内容"})
                return
            if n > WEB_IMAGE_MAX_BYTES:
                self._send_json(413, {
                    "ok": False,
                    "error": f"图片超过上限（{WEB_IMAGE_MAX_BYTES // (1024 * 1024)} MB）"})
                return
            data = self.rfile.read(n)
            if len(data) != n:
                self._send_json(400, {"ok": False, "error": "图片没有完整上传"})
                return
            raw_name = self.headers.get("X-File-Name") or ""
            try:
                name = urllib.parse.unquote(raw_name)
            except Exception:                      # noqa: BLE001
                name = raw_name
            try:
                image = rt.upload_image(data, original_name=name)
                self._send_json(200, {"ok": True, "image": image})
            except ImageError as e:
                self._send_json(400, {"ok": False, "error": str(e)})
            except Exception as e:                 # noqa: BLE001
                logging.getLogger("web").exception("[web] 图片上传失败")
                self._send_json(500, {
                    "ok": False,
                    "error": f"上传失败：{type(e).__name__}: {e}"})

    return BitWebHandler


def create_server(runtime, host="127.0.0.1", port=WEB_PORT_DEFAULT,
                  token=None, ui_dir=None):
    """创建 Web 服务器（阶段 0 只允许回环地址）。返回 `(server, token)`。"""
    if (host or "").strip().lower() not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("阶段 0 只允许监听本机回环地址（127.0.0.1 / localhost）")
    token = token or secrets.token_urlsafe(24)
    server = ThreadingHTTPServer((host, int(port)), _make_handler())
    server.daemon_threads = True
    server.runtime = runtime
    server.token = token
    server.ui_dir = ui_dir or _ui_dir()
    server.allowed_hosts = {"127.0.0.1", "localhost", "::1", "[::1]"}
    return server, token


def build_parser():
    ap = argparse.ArgumentParser(
        prog="ao-agent-web",
        description="AO Agent Web 控制台（本地网页：配置 / 对话 / 状态）")
    ap.add_argument("--host", default="127.0.0.1",
                    help="监听地址（阶段 0 只允许 127.0.0.1 / localhost）")
    ap.add_argument("--port", type=int, default=WEB_PORT_DEFAULT,
                    help=f"监听端口（默认 {WEB_PORT_DEFAULT}；0 表示随机）")
    ap.add_argument("--env-file", default=None,
                    help="指定 .env 路径（默认仓库根 .env）")
    ap.add_argument("--open", action="store_true", help="启动后自动打开浏览器")
    ap.add_argument("-v", "--verbose", action="store_true",
                    help="把 INFO 日志打到 stderr")
    ap.add_argument("--version", action="store_true")
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)
    reconfigure_stdio()
    if args.version:
        print(f"ao-agent-web {read_version()}")
        return 0
    setup_logging(args.verbose)
    try:
        runtime = WebRuntime(env_path=args.env_file)
    except Exception as e:                         # noqa: BLE001
        print(f"❌ 启动失败：{type(e).__name__}: {e}", file=sys.stderr)
        return 2
    try:
        server, token = create_server(runtime, host=args.host, port=args.port)
    except Exception as e:                         # noqa: BLE001
        print(f"❌ 无法监听 {args.host}:{args.port}：{type(e).__name__}: {e}",
              file=sys.stderr)
        runtime.shutdown()
        return 2
    port = server.server_address[1]
    url = f"http://{args.host}:{port}/"
    st = runtime.status()
    m = st.get("model") or {}
    logging.getLogger("web").info("[web] %s", ATTRIBUTION_LINE)
    print(f"AO Agent Web 控制台（v{read_version()}）")
    print(f"  打开： {url}")
    print(f"  模型： {m.get('id')} · {m.get('label')} · {m.get('model') or '（未配置）'}")
    print(f"  平台桥：企业微信 · {(st.get('bridge') or {}).get('state')}")
    print(f"  {ATTRIBUTION_LINE}")
    print("  按 Ctrl+C 停止。")
    if args.open:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在停止…")
    finally:
        runtime.shutdown()
        try:
            server.server_close()
        except Exception:                          # noqa: BLE001
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
