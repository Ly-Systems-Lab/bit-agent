# -*- coding: utf-8 -*-
"""比特 Agent 的模型档案（本地主线 + 云端副线）与原生 `/model` 能力。

**设计口径（2026-12-18 对齐）**：
  · 模型档案是 **Agent 自己的单真源**：`data/agent_models.json`
        {"active": "local", "profiles": {
            "local": {"harness": "ollama", "model": "qwen3:4b", ...},
            "cloud": {"harness": "openai", "model": "deepseek-chat",
                      "base_url": "https://api.deepseek.com/v1",
                      "api_key_env": "CC_CLOUD_API_KEY", ...}}}
    每个档案含 `harness`（`ollama` 本地 / `openai` 云端 OpenAI 兼容）、模型名、
    端点、上下文窗口与输出预留。**明文 API Key 不进这个文件** —— 只写
    `api_key_env`（环境变量名），密钥留在 `.env` / 环境变量里。
  · 文件不存在时用 `.env` 的 `CC_OLLAMA_*` / `CC_CLOUD_*` 生成种子并落盘；
    默认档案 = `CC_HARNESS`（`ollama`→`local`，`openai`→`cloud`）。
  · `/model` 是 **Agent 层能力**（将来轻量 CLI 也调同一个 `command()`）：
    列表 / 按编号或档案名切换 / `reset`；**切换前先探测**，探测不过不写、
    原档案不动；写入后下一条消息起生效。AO 控制面的 `/model` 只做转发。

⚠️ 档案文件名不要和 Claude/OpenCode 的 `data/model_profiles.json` 混用：
    那份供控制面 Runner 注入 ANTHROPIC_* 环境变量，schema 与用途都不同。
"""

import http.client
import json
import os
import re
import threading
import time
import urllib.parse
from dataclasses import dataclass

from common import log

DEFAULT_LOCAL_LABEL = "本地 AI (Ollama)"
DEFAULT_CLOUD_LABEL = "云端 AI (OpenAI 兼容)"
DEFAULT_CLOUD_API_KEY_ENV = "CC_CLOUD_API_KEY"
EDGE_HARNESSES = ("ollama", "openai")

_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


@dataclass
class ModelProfile:
    id: str
    harness: str            # "ollama"（本地）| "openai"（云端 OpenAI 兼容）
    model: str
    label: str = ""
    base_url: str = ""
    api_key_env: str = ""   # 环境变量名，不是密钥本身
    num_ctx: int = 8192
    num_predict: int = 512
    summary: bool = False   # 上下文预算器：窗口满时将旧轮压成滚动摘要（Pi v1 默认关）

    @property
    def display_label(self):
        if self.label:
            return self.label
        return DEFAULT_CLOUD_LABEL if self.harness == "openai" else DEFAULT_LOCAL_LABEL

    def to_dict(self):
        d = {
            "harness": self.harness,
            "model": self.model,
            "label": self.label,
            "base_url": self.base_url,
            "num_ctx": int(self.num_ctx),
            "num_predict": int(self.num_predict),
            "summary": bool(self.summary),
        }
        if self.harness == "openai":
            d["api_key_env"] = self.api_key_env or DEFAULT_CLOUD_API_KEY_ENV
        return d


def _as_bool(v, default=False):
    if isinstance(v, bool):
        return v
    if v is None:
        return default
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def _as_pos_int(v, default):
    try:
        n = int(v)
        return n if n > 0 else default
    except (TypeError, ValueError):
        return default


def _parse_ctx_size(raw):
    """解析上下文窗口大小：纯数字或带 k（1k = 1024，如 128k → 131072）。"""
    s = str(raw or "").strip().lower().replace("_", "")
    if not s:
        return None
    mult = 1
    if s.endswith("k"):
        s, mult = s[:-1].strip(), 1024
    try:
        n = int(s)
    except (TypeError, ValueError):
        return None
    return n * mult if n > 0 else None


def spec_to_profile(pid, spec, log_fn=None):
    """校验一条档案配置；不合法返回 None（并记日志）。"""
    logf = log_fn or log
    if not isinstance(pid, str) or not _ID_RE.match(pid):
        logf.error("[model] 档案 id %r 不合法（只允许字母数字 _ . -，≤64 字符）⇒ 忽略",
                   pid)
        return None
    if not isinstance(spec, dict):
        logf.error("[model] 档案 %r 的配置不是对象 ⇒ 忽略", pid)
        return None
    harness = str(spec.get("harness") or "").strip().lower()
    if harness not in EDGE_HARNESSES:
        logf.error("[model] 档案 %r 的 harness=%r 不认识（只支持 ollama / openai）⇒ 忽略",
                   pid, harness)
        return None
    if spec.get("api_key"):
        # 明文密钥不落盘（README/安全口径）：只认 api_key_env。
        logf.error("[model] 档案 %r 里写了明文 `api_key` —— 已忽略。"
                   "请改用 `api_key_env` 指环境变量名，密钥放 `.env`", pid)
    model = str(spec.get("model") or "").strip()
    base_url = str(spec.get("base_url") or "").strip()
    if harness == "ollama" and not base_url:
        base_url = "http://127.0.0.1:11434"
    default_ctx = 8192 if harness == "ollama" else 32768
    default_pred = 512 if harness == "ollama" else 1024
    num_ctx = _as_pos_int(spec.get("num_ctx"), default_ctx)
    num_predict = _as_pos_int(spec.get("num_predict"), default_pred)
    label = str(spec.get("label") or "").strip()
    if harness == "openai":
        api_key_env = str(spec.get("api_key_env") or DEFAULT_CLOUD_API_KEY_ENV).strip()
    else:
        api_key_env = ""
    return ModelProfile(
        id=pid, harness=harness, model=model, label=label,
        base_url=base_url, api_key_env=api_key_env,
        num_ctx=num_ctx, num_predict=num_predict,
        summary=_as_bool(spec.get("summary"), False))


def profiles_from_env(get, get_int, get_bool=None):
    """没有档案文件时，从 `.env` 生成种子档案。

    · 永远有 `local`（本地 Ollama 主线）；
    · 只要配了任一 `CC_CLOUD_*`，或 `CC_HARNESS=openai`，就有 `cloud` 副线；
    · 滚动摘要由 `CC_CONTEXT_SUMMARY=1` 开启（默认关，Pi v1 不开）。
    """
    local_model = (get("CC_OLLAMA_MODEL", "qwen3:4b") or "qwen3:4b").strip()
    local_url = (get("CC_OLLAMA_BASE_URL", "http://127.0.0.1:11434")
                 or "http://127.0.0.1:11434").strip()
    if get_bool is not None:
        summary_on = bool(get_bool("CC_CONTEXT_SUMMARY", False))
    else:
        summary_on = _as_bool(get("CC_CONTEXT_SUMMARY", ""), False)
    out = [ModelProfile(
        id="local", harness="ollama", label=DEFAULT_LOCAL_LABEL,
        model=local_model, base_url=local_url,
        num_ctx=_as_pos_int(get_int("CC_OLLAMA_NUM_CTX", 8192), 8192),
        num_predict=_as_pos_int(get_int("CC_OLLAMA_NUM_PREDICT", 512), 512),
        summary=summary_on,
    )]
    harness = (get("CC_HARNESS", "") or "").strip().lower()
    cloud_configured = any(
        (get(k, "") or "").strip()
        for k in ("CC_CLOUD_BASE_URL", "CC_CLOUD_MODEL", "CC_CLOUD_API_KEY"))
    if harness == "openai" or cloud_configured:
        api_key_env = (get("CC_CLOUD_API_KEY_ENV", DEFAULT_CLOUD_API_KEY_ENV)
                       or DEFAULT_CLOUD_API_KEY_ENV).strip()
        out.append(ModelProfile(
            id="cloud", harness="openai", label=DEFAULT_CLOUD_LABEL,
            model=(get("CC_CLOUD_MODEL", "") or "").strip(),
            base_url=(get("CC_CLOUD_BASE_URL", "") or "").strip(),
            api_key_env=api_key_env,
            num_ctx=_as_pos_int(get_int("CC_CLOUD_NUM_CTX", 32768), 32768),
            num_predict=_as_pos_int(get_int("CC_CLOUD_NUM_PREDICT", 1024), 1024),
            summary=summary_on,
        ))
    return out


def default_profile_id(harness, profiles):
    """`.env` 的 CC_HARNESS 决定默认档案；没有就取第一个。"""
    ids = [p.id for p in profiles]
    h = (harness or "").strip().lower()
    if h == "openai" and "cloud" in ids:
        return "cloud"
    if h in ("ollama", ""):
        if "local" in ids:
            return "local"
    return ids[0] if ids else ""


# ---------------- 探测 ----------------

def _url_parts(base_url):
    base = (base_url or "").strip().rstrip("/")
    if not base:
        return None
    if "://" not in base:
        host = base.split("/", 1)[0].split(":", 1)[0].lower()
        scheme = "http" if host in ("127.0.0.1", "localhost", "::1") else "https"
        base = f"{scheme}://{base}"
    u = urllib.parse.urlsplit(base)
    scheme = (u.scheme or "http").lower()
    host = u.hostname or ""
    port = u.port or (443 if scheme == "https" else 80)
    return scheme, host, port, (u.path or "").rstrip("/")


def _env_value(env, name):
    if env is not None:
        v = env.get(name)
        if v:
            return str(v)
    return os.environ.get(name, "")


def _redact(text, secret):
    if secret and text and len(secret) >= 4 and secret in text:
        return text.replace(secret, "***")
    return text


def _http_request(method, url, headers=None, body=None, timeout=20):
    """极简 HTTP 请求（标准库），返回 `(status, raw_bytes)`。"""
    parts = _url_parts(url)
    if parts is None:
        raise ValueError("base_url 为空")
    scheme, host, port, path = parts
    if not host:
        raise ValueError(f"base_url 无法解析：{url!r}")
    cls = (http.client.HTTPSConnection if scheme == "https"
           else http.client.HTTPConnection)
    t = max(1, int(timeout))
    conn = cls(host, port, timeout=t)
    try:
        conn.request(method, path or "/", body=body, headers=headers or {})
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        try:
            conn.close()
        except Exception:                          # noqa: BLE001
            pass


def probe_profile(profile, env=None, timeout=20):
    """切换前探测这个档案到底能不能用。返回 `(ok, detail)`。"""
    if profile.harness == "ollama":
        base = (profile.base_url or "http://127.0.0.1:11434").strip()
        try:
            status, raw = _http_request("GET", base + "/api/tags", timeout=timeout)
        except Exception as e:                     # noqa: BLE001
            return False, f"连不上本地 Ollama（{base}）：{type(e).__name__}: {e}"
        if status != 200:
            body = raw[:200].decode("utf-8", "replace").strip()
            return False, f"Ollama /api/tags 返回 HTTP {status} {body}".strip()
        try:
            data = json.loads(raw.decode("utf-8"))
            models = data.get("models") or []
            names = [str(m.get("name") or m.get("model") or "") for m in models
                     if isinstance(m, dict)]
        except Exception as e:                     # noqa: BLE001
            return False, f"Ollama /api/tags 返回无法解析：{e}"
        want = profile.model
        ok = want in names or (want + ":latest") in names
        if not ok and want and ":" not in want:
            ok = any(n.startswith(want + ":") for n in names)
        if not ok:
            avail = "、".join(names[:8]) if names else "（空）"
            return False, f"本地 Ollama 里没有模型 `{want}`（已安装：{avail}）"
        return True, f"Ollama 已安装 `{want}`"

    if profile.harness == "openai":
        base = (profile.base_url or "").strip().rstrip("/")
        if not base:
            return False, "未配置 base_url（档案的 base_url / `.env` 的 CC_CLOUD_BASE_URL）"
        if not profile.model:
            return False, "未配置模型名（档案的 model / `.env` 的 CC_CLOUD_MODEL）"
        key_env = profile.api_key_env or DEFAULT_CLOUD_API_KEY_ENV
        key = _env_value(env, key_env)
        if not key:
            return False, f"环境变量 `{key_env}` 为空（云端 API Key）"
        body = json.dumps({
            "model": profile.model,
            "messages": [{"role": "user", "content": "ping"}],
            "max_tokens": 8,
            "stream": False,
        }).encode("utf-8")
        headers = {"Content-Type": "application/json",
                   "Authorization": "Bearer " + key}
        try:
            status, raw = _http_request(
                "POST", base + "/chat/completions", headers=headers,
                body=body, timeout=timeout)
        except Exception as e:                     # noqa: BLE001
            return False, _redact(
                f"连不上云端接口（{base}）：{type(e).__name__}: {e}", key)
        text = raw[:300].decode("utf-8", "replace")
        if status != 200:
            from core.harness_openai import describe_http_error
            return False, _redact(describe_http_error(status, text, "云端 AI"), key)
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception as e:                     # noqa: BLE001
            return False, f"云端返回无法解析：{e}"
        if isinstance(data, dict) and data.get("choices"):
            return True, "HTTP 200"
        err = data.get("error") if isinstance(data, dict) else None
        if err:
            return False, _redact(f"云端返回错误：{err}", key)
        return False, "云端返回里没有 choices"

    return False, f"未知 harness：{profile.harness}"


# ---------------- 档案管理器 ----------------

class AgentModelManager:
    """模型档案 + 当前选择 + 原生 `/model` 命令。线程安全（写加锁）。"""

    def __init__(self, path, env_profiles, default_id="local",
                 log_fn=None, env=None, probe_fn=None):
        self.path = path or ""
        self._log = log_fn or log
        self._env = env if env is not None else {}
        self._probe = probe_fn
        self._lock = threading.Lock()
        self._profiles = {}
        self._file_ok = False
        self._loaded_from_file = False
        self._active = ""
        self._default_id = ""

        loaded = self._load_file()
        active = ""
        if loaded is not None:
            self._profiles, active = loaded
            self._loaded_from_file = True
        else:
            for p in (env_profiles or []):
                if isinstance(p, ModelProfile):
                    self._profiles[p.id] = p
                else:
                    pp = spec_to_profile(getattr(p, "id", ""), p, self._log)
                    if pp is not None:
                        self._profiles[pp.id] = pp
        if not self._profiles:
            self._log.error("[model] 没有任何可用的模型档案")
            return
        self._default_id = default_id if default_id in self._profiles \
            else next(iter(self._profiles))
        if active and active in self._profiles:
            self._active = active
        else:
            if active:
                self._log.warning("[model] 档案文件里的 active=%r 不存在 ⇒ 用默认档案 %r",
                                  active, self._default_id)
            self._active = self._default_id
        if not self._loaded_from_file and self.path and not os.path.exists(self.path):
            self._save(self._active)
            self._log.info("[model] 初始化模型档案 %s（%s；默认 %s）",
                           self.path, "、".join(self._profiles), self._default_id)
        elif self._loaded_from_file:
            self._log.info("[model] 载入 %d 个模型档案：%s（当前 %s）",
                           len(self._profiles), "、".join(self._profiles),
                           self._active)

    # —— 读文件 ——

    def _load_file(self):
        if not self.path or not os.path.exists(self.path):
            return None
        try:
            with open(self.path, encoding="utf-8") as f:
                raw = json.load(f)
        except Exception as e:                     # noqa: BLE001
            self._log.error("[model] 读 %s 失败（%s: %s）⇒ 改用 .env 种子档案",
                            self.path, type(e).__name__, e)
            return None
        if not isinstance(raw, dict) or not isinstance(raw.get("profiles"), dict):
            self._log.error("[model] %s 顶层缺少 profiles 对象 ⇒ 改用 .env 种子档案",
                            self.path)
            return None
        profiles = {}
        for pid, spec in raw["profiles"].items():
            p = spec_to_profile(pid, spec, self._log)
            if p is not None:
                profiles[p.id] = p
        if not profiles:
            self._log.error("[model] %s 里没有合法档案 ⇒ 改用 .env 种子档案",
                            self.path)
            return None
        self._file_ok = True
        return profiles, str(raw.get("active") or "").strip()

    # —— 写文件 ——

    def _save(self, active_id):
        if not self.path:
            return True
        payload = {
            "active": active_id,
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "profiles": {pid: p.to_dict() for pid, p in self._profiles.items()},
        }
        tmp = self.path + ".tmp"
        try:
            parent = os.path.dirname(self.path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
            return True
        except Exception as e:                     # noqa: BLE001
            self._log.error("[model] 写 %s 失败：%s", self.path, e)
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            return False

    # —— 查询 ——

    def profiles(self):
        return list(self._profiles.values())

    def get(self, pid):
        return self._profiles.get(pid)

    def current_id(self):
        return self._active

    def current(self):
        p = self._profiles.get(self._active)
        if p is None:
            if not self._profiles:
                # 极端兜底：没有任何档案时给一个不可用的本地档案，让错误可读
                return ModelProfile(id="local", harness="ollama",
                                    model="", label=DEFAULT_LOCAL_LABEL,
                                    base_url="http://127.0.0.1:11434")
            p = next(iter(self._profiles.values()))
        return p

    @property
    def default_id(self):
        return self._default_id

    def snapshot(self):
        return {
            "active": self.current_id(),
            "default_id": self._default_id,
            "path": self.path,
            "file_ok": self._file_ok,
            "profiles": [{"id": p.id, **p.to_dict(),
                          "label": p.display_label} for p in self._profiles.values()],
        }

    # —— 切换 ——

    def set(self, pid, actor=""):
        with self._lock:
            p = self._profiles.get(pid)
            if p is None:
                return False, f"没有名为 `{pid}` 的模型档案"
            prev = self._active
            if not self._save(pid):
                return False, "写不进档案文件（见日志）；这次切换**没有生效**"
            self._active = pid
            self._log.info("[model] 切换档案 %r → %r（by %s）", prev, pid,
                           actor or "?")
            return True, f"已切换到 `{pid}`（{p.display_label} · `{p.model or '（未配置）'}`）"

    def reset(self, actor=""):
        if not self._default_id:
            return False, "没有默认档案可回退"
        with self._lock:
            prev = self._active
            if not self._save(self._default_id):
                return False, "写不进档案文件（见日志）；这次 reset **没有生效**"
            self._active = self._default_id
            p = self.current()
            self._log.info("[model] reset 档案 %r → %r（默认档案，by %s）",
                           prev, self._default_id, actor or "?")
            return True, (f"已回到默认档案 `{self._default_id}`"
                          f"（{p.display_label} · `{p.model or '（未配置）'}`）")

    def set_ctx(self, pid, n, actor=""):
        """修改某个档案的上下文窗口并落盘（`/model ctx`）。"""
        with self._lock:
            p = self._profiles.get(pid)
            if p is None:
                return False, f"没有名为 `{pid}` 的模型档案"
            try:
                n = int(n)
            except (TypeError, ValueError):
                return False, f"窗口大小 `{n}` 不是整数"
            min_ctx = max(1024, int(p.num_predict) + 512)
            if n < min_ctx:
                return False, (f"窗口 {n} 太小：至少 {min_ctx}"
                               f"（需大于输出预留 num_predict={p.num_predict} 并留余量）")
            if n > 10_000_000:
                return False, f"窗口 {n} 过大（上限 10,000,000）"
            old = int(p.num_ctx)
            if n == old:
                return True, f"`{pid}` 的上下文窗口已经是 {n}，没有改动"
            p.num_ctx = n
            if not self._save(self._active):
                p.num_ctx = old
                return False, "写不进档案文件（见日志）；这次修改**没有生效**"
            self._log.info("[model] 修改档案 %r 上下文窗口 %s → %s（by %s）",
                           pid, old, n, actor or "?")
            return True, f"已把 `{pid}` 的上下文窗口设为 {n}"

    # —— 原生 `/model` 命令（Agent 层，CLI / 控制面共用）——

    def _run_probe(self, profile):
        try:
            if self._probe is not None:
                ok, detail = self._probe(profile)
            else:
                ok, detail = probe_profile(profile, env=self._env)
            return bool(ok), str(detail or "")
        except Exception as e:                     # noqa: BLE001
            return False, f"探测出错：{type(e).__name__}: {e}"

    def command(self, arg, actor=""):
        """处理 `/model [参数]`，返回给用户看的文本。"""
        arg = (arg or "").strip()
        if not self._profiles:
            return "❌ 没有任何可用的模型档案（见日志）。"
        cur = self.current()
        parts = arg.split()
        if parts and parts[0].lower() in ("ctx", "context", "window"):
            return self._ctx_command(parts[1:], actor=actor)
        if not arg or arg.lower() in ("list", "ls"):
            return self._list_text()
        if arg.lower() in ("reset", "default"):
            ok, msg = self.reset(actor=actor)
            if not ok:
                return f"❌ {msg}"
            return f"✅ {msg}\n\n> 下一条消息起生效。"

        pid = arg
        plist = self.profiles()
        if arg.isdigit():
            i = int(arg)
            if not (1 <= i <= len(plist)):
                return (f"❌ 编号 {i} 不在 1~{len(plist)} 之间。\n\n"
                        "> 发 `/model` 看列表。")
            pid = plist[i - 1].id
        elif pid not in self._profiles:
            matches = [p for p in plist if p.model == arg]
            if len(matches) == 1:
                pid = matches[0].id
            else:
                return (f"❌ 没有名为 `{arg}` 的模型档案。\n\n"
                        "> 发 `/model` 看列表。")

        p = self._profiles[pid]
        if pid == cur.id:
            return (f"当前已经是 `{pid}`（{p.display_label} · "
                    f"`{p.model or '（未配置）'}`），没有改动。")

        ok, detail = self._run_probe(p)
        if not ok:
            return (f"❌ `{pid}` **不可用**：{detail}\n\n"
                    f"> 当前档案没变，仍是 `{cur.id}`（{cur.display_label} · "
                    f"`{cur.model or '（未配置）'}`）。\n"
                    "> 发 `/model` 看列表。")
        ok, msg = self.set(pid, actor=actor)
        if not ok:
            return f"❌ {msg}"
        return (f"✅ {msg}（探测通过，{detail}）\n\n"
                "> **下一条消息起生效**；同一会话继续，上下文预算按新窗口重算。")

    def _ctx_command(self, rest, actor=""):
        cur = self.current()
        if not rest:
            lines = [f"当前档案 `{cur.id}` 上下文窗口：{cur.num_ctx} tokens"
                     f"（输出预留 {cur.num_predict}）"]
            if len(self.profiles()) > 1:
                lines.append("全部档案窗口：" + "；".join(
                    f"`{p.id}` {p.num_ctx}" for p in self.profiles()))
            lines += [
                "",
                "用法：`/model ctx <窗口大小>`（改当前档案）或 "
                "`/model ctx <档案名> <窗口大小>`；支持 `32k` / `128k` 写法（1k = 1024）。",
                "修改会写入模型档案文件，下一轮生效。",
            ]
            return "\n".join(lines)
        if len(rest) == 1:
            pid, raw = cur.id, rest[0]
        elif len(rest) == 2:
            pid, raw = rest[0], rest[1]
        else:
            return ("❌ 用法：`/model ctx <窗口大小>` 或 "
                    "`/model ctx <档案名> <窗口大小>`（例如 `/model ctx 131072`）。")
        if pid not in self._profiles:
            return f"❌ 没有名为 `{pid}` 的模型档案。\n\n> 发 `/model` 看列表。"
        n = _parse_ctx_size(raw)
        if n is None:
            return f"❌ 窗口大小 `{raw}` 不是合法数字（示例：`131072` 或 `128k`）。"
        ok, msg = self.set_ctx(pid, n, actor=actor)
        if not ok:
            return f"❌ {msg}"
        p = self._profiles[pid]
        return (f"✅ {msg}\n"
                f"> 预算按「窗口 − 输出预留 {p.num_predict} − 256 余量」计算；"
                f"下一轮请求起生效。\n"
                f"> 请确认模型实际支持的上下文窗口 ≥ {p.num_ctx}："
                f"本地 Ollama 会按此值发送 `num_ctx`，云端超限可能被服务端拒绝。")

    def _list_text(self):
        cur = self.current()

        def k(n):
            try:
                n = int(n)
            except (TypeError, ValueError):
                return "?"
            return f"{n / 1000:.1f}k" if n >= 1000 else str(n)

        lines = [
            f"🧠 **当前模型档案**：`{cur.id}` — {cur.display_label} · "
            f"`{cur.model or '（未配置）'}`",
            f"> 窗口 {k(cur.num_ctx)} · 输出预留 {cur.num_predict} token",
            "",
            "**可选档案**：",
        ]
        for i, p in enumerate(self.profiles(), 1):
            mark = "  ← 当前" if p.id == cur.id else ""
            extra = " · 滚动摘要开" if p.summary else ""
            lines.append(
                f"{i}. `{p.id}` — {p.display_label} · "
                f"`{p.model or '（未配置）'}` · 窗口 {k(p.num_ctx)}{extra}{mark}")
        lines += [
            "",
            "发 `/model <编号>` 或 `/model <档案名>` 切换（切换前会探测一次）；"
            f"`/model reset` 回到默认档案 `{self._default_id}`。",
            "调上下文窗口：`/model ctx <窗口大小>`（当前档案，如 `131072` 或 `128k`），"
            "或 `/model ctx <档案名> <窗口大小>`。",
        ]
        return "\n".join(lines)
