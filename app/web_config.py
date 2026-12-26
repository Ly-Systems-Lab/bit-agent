# -*- coding: utf-8 -*-
"""Web 控制台的固定配置模板、`.env` 安全读写与运行档案同步。

设计口径（阶段 0）：
  · 前端只看到白名单字段，不能任意读写环境变量；想加配置项必须改这里的 Schema。
  · 密钥字段只写不读：`config_view()` 只返回 `is_set`，绝不把明文回传给浏览器。
  · 写 `.env` 保留原有注释 / 顺序 / 换行（CRLF 不改成 LF），原子替换，权限收紧。
  · 模型档案 / 视觉档案是运行时的真源：对应 JSON 存在时，保存配置要同步更新
    云端档案，否则只改 `.env` 会被旧档案覆盖（manager 只在文件缺失时用 `.env` 种子）。

本模块不依赖平台层、不发起网络请求；测试可以独立 import。
"""

import json
import os
import re
import tempfile
import time
import urllib.parse

from common import ROOT
from core.agent_vision import default_vision_provider
from core.harness_edge import device_control_enabled

# ---------------- Schema ----------------
# 第一版 Web 向导：云端大模型（必填）+「聊天平台机器人」总开关（可选）直接展示；
# 各平台具体凭据（企业微信 / 飞书 / Slack）折叠在「高级设置」里各自成组，
# 保持小白用户看到的首屏简单，也避免某平台的凭据混进总开关。
SCHEMA = [
    {
        "id": "llm",
        "title": "云端大模型",
        "desc": "比特默认使用云端 OpenAI 兼容接口；API Key 只保存在本机 .env，不会回传浏览器。",
        "collapsed": False,
        "fields": [
            {
                "key": "CC_HARNESS", "label": "默认模型", "type": "select",
                "default": "openai",
                "options": [["openai", "云端 API（OpenAI 兼容）"],
                            ["ollama", "本地 Ollama（仅 PC）"]],
                "help": "手机端请选云端 API；本地 Ollama 留着给 PC 使用。",
            },
            {
                "key": "CC_CLOUD_BASE_URL", "label": "API 地址", "type": "text",
                "placeholder": "例如 https://api.deepseek.com/v1",
                "help": "OpenAI 兼容接口地址，通常以 /v1 或 /v4 结尾。",
            },
            {
                "key": "CC_CLOUD_MODEL", "label": "模型名称", "type": "text",
                "placeholder": "例如 glm-4-flash / deepseek-chat",
                "help": "所选模型需要支持工具调用（function calling）。",
            },
            {
                "key": "CC_CLOUD_API_KEY", "label": "API Key", "type": "secret",
                "placeholder": "sk-...",
                "help": "只写入本机 .env；已保存时这里显示留空即保持不变。",
            },
            {
                "key": "CC_CLOUD_NUM_CTX", "label": "上下文窗口", "type": "number",
                "default": "32768",
                "help": "模型支持的上下文 token 数；不确定就用默认值。",
            },
            {
                "key": "CC_CLOUD_NUM_PREDICT", "label": "最大输出 token", "type": "number",
                "default": "1024",
                "help": "单次回复最多生成的 token 数；默认 1024 一般够用，需要更长回答时可调大。",
            },
        ],
    },
    {
        "id": "platform",
        "title": "聊天平台机器人（总开关）",
        "desc": "Web 控制台同一时间只托管一个聊天平台（企业微信 / 飞书）。这里只做平台选择：选好后，到下方「企业微信机器人」或「飞书机器人」分组填写对应凭据；填好可在「状态」页启动/停止机器人。它和网页对话共用同一个比特核心；谁可以使用由各平台后台的「可用范围」控制。",
        "collapsed": False,
        "fields": [
            {
                "key": "PLATFORM", "label": "当前启用的机器人平台", "type": "select",
                "default": "wecom",
                "options": [["wecom", "企业微信机器人"], ["feishu", "飞书机器人"]],
                "help": "切换平台后保存配置：正在运行的旧平台桥会停止，新平台凭据齐全时会自动启动。",
            },
            {
                "key": "CC_WEB_AUTOSTART_BRIDGE", "label": "打开 Web 控制台时自动启动机器人",
                "type": "bool", "default": "0",
                "help": "默认关闭；确认不会和另一套桥重复连接同一个机器人后再开启。",
            },
        ],
    },
    {
        "id": "vision",
        "title": "视觉识图",
        "collapsed": True,
        "fields": [
            {"key": "CC_VISION", "label": "启用视觉识图", "type": "bool", "default": "1"},
            {
                "key": "CC_VISION_PROVIDER", "label": "视觉后端", "type": "select",
                "default": "cloud",
                "options": [["cloud", "云端视觉（OpenAI 兼容）"],
                            ["local", "本地 Ollama 视觉（仅 PC）"]],
            },
            {"key": "CC_VISION_CLOUD_MODEL", "label": "云端视觉模型", "type": "text",
             "default": "glm-4v-flash"},
            {"key": "CC_VISION_API_KEY", "label": "云端视觉 API Key（留空不开启云端识图）",
             "type": "secret",
             "help": "留空 = 未配置云端视觉 API Key（纯文本主模型无法识图）；同厂商可与主云端填同一个 Key，不同厂商填各自 Key。"},
            {"key": "CC_VISION_BASE_URL", "label": "云端视觉 API 地址", "type": "text",
             "placeholder": "留空沿用云端大模型 API 地址"},
            {"key": "CC_VISION_LOCAL_MODEL", "label": "本地视觉模型", "type": "text",
             "default": "qwen2.5vl:7b", "placeholder": "仅 PC 本地 Ollama 后端使用"},
        ],
    },
    {
        "id": "search",
        "title": "联网搜索",
        "collapsed": True,
        "fields": [
            {"key": "CC_WEB_SEARCH", "label": "启用联网搜索", "type": "bool", "default": "1"},
            {
                "key": "CC_SEARCH_PROVIDER", "label": "搜索源", "type": "select",
                "default": "",
                "options": [["", "不启用"], ["bocha", "博查 Bocha"],
                            ["tavily", "Tavily"], ["searxng", "SearXNG（自建）"]],
            },
            {"key": "CC_SEARCH_BASE_URL", "label": "搜索接口地址", "type": "text",
             "placeholder": "留空使用搜索源默认地址"},
            {"key": "CC_SEARCH_API_KEY", "label": "搜索 API Key", "type": "secret"},
        ],
    },
    {
        "id": "wecom",
        "title": "企业微信机器人",
        "desc": "先在「聊天平台机器人」里把当前平台选为「企业微信机器人」，这里填写企业微信智能机器人的 Bot ID / Secret。谁可以使用由企业微信后台的「可使用成员 / 可见范围」控制。",
        "collapsed": True,
        "fields": [
            {
                "key": "WECOM_BOT_ID", "label": "机器人 Bot ID", "type": "text",
                "placeholder": "企微智能机器人管理页里的 bot id",
            },
            {
                "key": "WECOM_BOT_SECRET", "label": "机器人 Secret", "type": "secret",
                "placeholder": "机器人密钥",
            },
            {
                "key": "WECOM_BOT_NAME", "label": "机器人显示名", "type": "text",
                "default": "比特",
            },
        ],
    },
    {
        "id": "feishu",
        "title": "飞书机器人",
        "desc": "先在「聊天平台机器人」里把当前平台选为「飞书机器人」，这里填写飞书开放平台的机器人 Bot ID（App ID）/ App Secret。飞书开发者后台需要为应用开通「获取与发送单聊、群组消息」「以应用的身份发消息」；若想用原生流式回复气泡，再开通「创建与更新卡片（cardkit:card:write）」（未开通时会自动改用普通消息卡片更新，仍保留话题内回复）。谁可以使用由飞书开发者后台的「可用范围」控制。",
        "collapsed": True,
        "fields": [
            {"key": "FEISHU_APP_ID", "label": "机器人 Bot ID（App ID）", "type": "text",
             "placeholder": "cli_…（飞书开放平台 App ID）"},
            {"key": "FEISHU_APP_SECRET", "label": "App Secret", "type": "secret"},
            {"key": "FEISHU_BOT_NAME", "label": "机器人显示名", "type": "text",
             "default": "比特"},
        ],
    },
    {
        "id": "slack",
        "title": "Slack 机器人",
        "desc": "谁可以使用由 Slack 工作区成员与 App 访问权限控制。",
        "collapsed": True,
        "fields": [
            {"key": "SLACK_BOT_NAME", "label": "机器人显示名", "type": "text",
             "default": "比特"},
            {"key": "SLACK_BOT_TOKEN", "label": "Bot Token（xoxb-）", "type": "secret"},
            {"key": "SLACK_APP_TOKEN", "label": "App Token（xapp-）", "type": "secret"},
        ],
    },
    {
        "id": "mqtt",
        "title": "设备控制 MQTT（客户端）",
        "desc": "默认关闭；需要控制端侧设备时填写 broker 地址与凭据并打开开关。MQTT broker 应部署在 PC / Linux 服务器上；手机不运行 broker。",
        "collapsed": True,
        "fields": [
            {"key": "CC_DEVICE_CONTROL", "label": "启用设备控制（MQTT）", "type": "bool",
             "default": "0",
             "help": "默认关闭；关闭时不会向模型暴露设备控制工具。填好下面的 MQTT 地址/凭据后再打开。"},
            {"key": "CC_MQTT_HOST", "label": "Broker 地址", "type": "text",
             "default": "127.0.0.1"},
            {"key": "CC_MQTT_PORT", "label": "Broker 端口", "type": "number",
             "default": "1883"},
            {"key": "CC_MQTT_ACK_TIMEOUT", "label": "等待设备 ack（秒）", "type": "number",
             "default": "30"},
            {"key": "CC_MQTT_USER", "label": "MQTT 用户名", "type": "text"},
            {"key": "CC_MQTT_PASSWORD", "label": "MQTT 密码", "type": "secret"},
        ],
    },
    {
        "id": "runtime",
        "title": "运行参数",
        "collapsed": True,
        "fields": [
            {"key": "CC_SHOW_USAGE", "label": "回复尾部显示上下文占用", "type": "bool",
             "default": "1"},
            {"key": "CC_IMAGE_KEEP", "label": "临时图片保留张数", "type": "number",
             "default": "30", "help": "0 表示一张不留；默认保留最近 30 张。"},
            {"key": "CC_TIMEOUT_SEC", "label": "单次请求超时（秒）", "type": "number",
             "default": "600"},
        ],
    },
]

SECRET_KEYS = {
    f["key"] for sec in SCHEMA for f in sec["fields"] if f["type"] == "secret"
}
FIELD_BY_KEY = {
    f["key"]: f for sec in SCHEMA for f in sec["fields"]
}
FIELD_ORDER = [f["key"] for sec in SCHEMA for f in sec["fields"]]

_KEY_LINE_RE = re.compile(r"^(\s*)([A-Za-z_][A-Za-z0-9_]*)(\s*)=(.*)$")
_HTTP_SCHEMES = ("http", "https")


class ConfigError(Exception):
    """配置校验 / 写入失败；`errors` 是给用户看的中文提示列表。"""

    def __init__(self, errors):
        self.errors = [str(e) for e in (errors if isinstance(errors, (list, tuple))
                                         else [errors])]
        super().__init__("；".join(self.errors))


# ---------------- 基础工具 ----------------

def _resolve_path(root, raw, default_rel):
    raw = (raw or "").strip()
    if raw:
        path = os.path.expanduser(raw)
        if not os.path.isabs(path):
            path = os.path.normpath(os.path.join(root, path))
        return path
    return os.path.join(root, default_rel)


def _atomic_write_bytes(path, data, mode=0o600):
    directory = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=os.path.basename(path) + ".",
                               suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.chmod(tmp, mode)
        except OSError:
            pass
        os.replace(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


# ---------------- .env 读写 ----------------

def load_env_file(path):
    """读 `.env` 为 dict（口径与 `common.load_env` 一致）。"""
    out = {}
    if not path or not os.path.exists(path):
        return out
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        text = f.read()
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def _encode_env_value(value):
    """把值编码成 `.env` 的单行值；不合法（换行/首尾引号）返回 None。"""
    if value is None:
        return ""
    s = str(value).strip()
    if any(ch in s for ch in ("\r", "\n", "\x00")):
        return None
    if s and (s[0] in ('"', "'") or s[-1] in ('"', "'")):
        return None
    if s and (any(ch.isspace() for ch in s) or "#" in s):
        return '"' + s + '"'
    return s


def _new_env_text(updates):
    """新 `.env`：按 Schema 分组生成带注释的固定模板。"""
    lines = [
        "# ============================================================",
        "# AO Agent · Web 控制台生成",
        "# 可以继续手工编辑；密钥只保存在本机，不要提交到版本库。",
        "# ============================================================",
        "",
    ]
    written = set()
    for sec in SCHEMA:
        lines.append("# ---------- %s ----------" % sec["title"])
        if sec.get("desc"):
            lines.append("# %s" % sec["desc"])
        for field in sec["fields"]:
            key = field["key"]
            val = updates.get(key)
            if val is None:
                val = field.get("default", "")
            enc = _encode_env_value(val)
            if enc is None:
                enc = ""
            lines.append("%s=%s" % (key, enc))
            written.add(key)
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def update_env_file(path, updates):
    """按白名单更新 `.env`，保留原注释/顺序/换行；文件不存在时按模板新建。"""
    updates = {k: v for k, v in (updates or {}).items() if k in FIELD_BY_KEY}
    if not os.path.exists(path):
        data = _new_env_text(updates).encode("utf-8")
        _atomic_write_bytes(path, data)
        return

    with open(path, "rb") as f:
        raw = f.read()
    text = raw.decode("utf-8-sig", errors="replace")
    newline = "\r\n" if "\r\n" in text else "\n"
    had_bom = raw.startswith(b"\xef\xbb\xbf")
    lines = text.splitlines()
    seen = set()
    out = []
    for line in lines:
        m = _KEY_LINE_RE.match(line)
        if m and m.group(2) in updates:
            key = m.group(2)
            enc = _encode_env_value(updates[key])
            if enc is None:
                enc = ""
            out.append("%s%s=%s" % (m.group(1), key, enc))
            seen.add(key)
        else:
            out.append(line)

    missing = [k for k in FIELD_ORDER if k in updates and k not in seen]
    if missing:
        if out and out[-1].strip():
            out.append("")
        out.append("# ---------- Web 控制台补充 ----------")
        for key in missing:
            enc = _encode_env_value(updates[key])
            if enc is None:
                enc = ""
            out.append("%s=%s" % (key, enc))

    body = newline.join(out).rstrip("\r\n") + newline
    data = body.encode("utf-8")
    if had_bom:
        data = b"\xef\xbb\xbf" + data
    _atomic_write_bytes(path, data)


# ---------------- 读取生效值 / 脱敏展示 ----------------

def _load_json_dict(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except Exception:                              # noqa: BLE001
        return None


def read_effective(root, env):
    """返回给表单展示的生效值：`.env` 为底，存在的运行档案叠加（只叠暴露字段）。"""
    eff = {k: str(v) for k, v in (env or {}).items()}
    # 模型档案：显示当前激活档案的 harness / 云端字段
    models_path = _resolve_path(root, env.get("CC_AGENT_MODELS_FILE", ""),
                                os.path.join("data", "agent_models.json"))
    d = _load_json_dict(models_path)
    if d and isinstance(d.get("profiles"), dict):
        active = str(d.get("active") or "").strip()
        prof = d["profiles"].get(active)
        if not isinstance(prof, dict):
            prof = None
        harness = str((prof or {}).get("harness") or "").strip().lower()
        if harness in ("openai", "ollama"):
            eff["CC_HARNESS"] = harness
        cloud_prof = d["profiles"].get("cloud")
        if isinstance(cloud_prof, dict) and \
                str(cloud_prof.get("harness") or "").strip().lower() == "openai":
            for src, dst in (("model", "CC_CLOUD_MODEL"),
                             ("base_url", "CC_CLOUD_BASE_URL")):
                if cloud_prof.get(src) is not None:
                    eff[dst] = str(cloud_prof.get(src) or "")
            for src, dst in (("num_ctx", "CC_CLOUD_NUM_CTX"),
                             ("num_predict", "CC_CLOUD_NUM_PREDICT")):
                if cloud_prof.get(src) is not None:
                    eff[dst] = str(cloud_prof.get(src))
    # 视觉档案：显示当前后端的 provider / 模型；base_url 仍以 .env 显式值为准
    vision_path = _resolve_path(root, env.get("CC_VISION_FILE", ""),
                                os.path.join("data", "agent_vision.json"))
    vd = _load_json_dict(vision_path)
    if vd and isinstance(vd.get("profiles"), dict):
        vactive = str(vd.get("active") or "").strip()
        vprof = vd["profiles"].get(vactive)
        if isinstance(vprof, dict):
            prov = str(vprof.get("provider") or "").strip().lower()
            if prov in ("openai", "cloud"):
                eff["CC_VISION_PROVIDER"] = "cloud"
            elif prov in ("ollama", "local"):
                eff["CC_VISION_PROVIDER"] = "local"
        for pid, dst in (("cloud", "CC_VISION_CLOUD_MODEL"),
                         ("local", "CC_VISION_LOCAL_MODEL")):
            p = vd["profiles"].get(pid)
            if isinstance(p, dict):
                model = str(p.get("model") or "").strip()
                if model:
                    eff[dst] = model
    # 设备控制总开关：未显式写入时按「旧配置是否已填 MQTT 凭据」迁移展示，
    # 这样已部署的旧用户打开配置页看到的是已勾选，保存时不会意外关掉。
    if not str(eff.get("CC_DEVICE_CONTROL") or "").strip():
        eff["CC_DEVICE_CONTROL"] = (
            "1" if device_control_enabled(env or {}) else "0")
    return eff


def config_view(root, env):
    """给前端的配置视图：Schema + 生效值（密钥仅 is_set）。"""
    eff = read_effective(root, env)
    sections = []
    for sec in SCHEMA:
        fields = []
        for f in sec["fields"]:
            key = f["key"]
            view = dict(f)
            if f["type"] == "secret":
                view["value"] = ""
                view["is_set"] = bool((env or {}).get(key, "").strip())
            else:
                val = eff.get(key)
                if val is None or (val == "" and key not in eff):
                    val = f.get("default", "")
                view["value"] = str(val)
            fields.append(view)
        sections.append({
            "id": sec["id"], "title": sec["title"],
            "desc": sec.get("desc", ""), "collapsed": bool(sec.get("collapsed", False)),
            "fields": fields,
        })
    return {"sections": sections, "env_path": "", "secret_keys": sorted(SECRET_KEYS)}


# ---------------- 校验 / 保存 ----------------

def _as_bool(v, default=False):
    if isinstance(v, bool):
        return v
    s = str(v if v is not None else "").strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off", ""):
        return False
    return default


def _valid_url(url):
    try:
        p = urllib.parse.urlparse(url)
    except Exception:                              # noqa: BLE001
        return False
    return p.scheme in _HTTP_SCHEMES and bool(p.netloc)


def normalize_values(raw, current_env, root=None, env_path=None):
    """校验并规范化表单值，返回 `(updates, errors)`。

    `updates` 只包含本次提交的字段；密钥字段提交为空 = 保持旧值（不写入）。
    """
    raw = raw if isinstance(raw, dict) else {}
    errors = []
    updates = {}
    for key in raw:
        if key not in FIELD_BY_KEY:
            errors.append(f"不支持的配置项：{key}")
    root = root or ROOT
    eff = read_effective(root, current_env or {})

    for key in FIELD_ORDER:
        if key not in raw:
            continue
        field = FIELD_BY_KEY[key]
        val = raw.get(key)
        ftype = field["type"]
        if ftype == "secret":
            s = "" if val is None else str(val).strip()
            if not s:
                continue                      # 留空 = 保持旧值
            if any(ch in s for ch in ("\r", "\n", "\x00")):
                errors.append(f"{field.get('label', key)} 不能包含换行")
                continue
            if _encode_env_value(s) is None:
                errors.append(f"{field.get('label', key)} 不能以引号开头或结尾")
                continue
            updates[key] = s
            continue

        if ftype == "bool":
            if isinstance(val, bool):
                b = val
            else:
                s = str(val if val is not None else "").strip().lower()
                if s not in ("1", "0", "true", "false", "yes", "no", "on", "off", ""):
                    errors.append(f"{field.get('label', key)} 只能是开或关")
                    continue
                b = _as_bool(s, False)
            updates[key] = "1" if b else "0"
            continue

        if ftype == "select":
            s = "" if val is None else str(val).strip()
            allowed = [o[0] for o in field.get("options", [])]
            if s not in allowed:
                errors.append(f"{field.get('label', key)} 的取值不合法")
                continue
            updates[key] = s
            continue

        if ftype == "number":
            s = "" if val is None else str(val).strip()
            if s == "":
                if field.get("default") is not None:
                    updates[key] = str(field["default"])
                continue
            try:
                n = int(float(s))
                if str(n) != s and not re.fullmatch(r"\d+", s):
                    raise ValueError
            except (TypeError, ValueError):
                errors.append(f"{field.get('label', key)} 必须是整数")
                continue
            if n < 0 or (n == 0 and key != "CC_IMAGE_KEEP"):
                errors.append(f"{field.get('label', key)} 必须大于 0")
                continue
            if key in ("CC_MQTT_PORT",) and n > 65535:
                errors.append(f"{field.get('label', key)} 必须在 1~65535 之间")
                continue
            updates[key] = str(n)
            continue

        # text
        s = "" if val is None else str(val).strip()
        if any(ch in s for ch in ("\r", "\n", "\x00")):
            errors.append(f"{field.get('label', key)} 不能包含换行")
            continue
        if _encode_env_value(s) is None:
            errors.append(f"{field.get('label', key)} 不能以引号开头或结尾")
            continue
        updates[key] = s
        if key == "CC_VISION_BASE_URL" and s and not _valid_url(s):
            errors.append("云端视觉 API 地址必须是 http:// 或 https:// 开头（留空沿用主云端地址）")
            continue

    # 合并视图 = 生效值 + 本次更新（密钥留空用已保存值）
    merged = dict(eff)
    for key, val in updates.items():
        merged[key] = val
    for key in SECRET_KEYS:
        if key not in merged:
            merged[key] = (current_env or {}).get(key, "")

    harness = (merged.get("CC_HARNESS") or "openai").strip().lower()
    if harness not in ("openai", "ollama"):
        errors.append("默认模型只能是 openai 或 ollama")

    base = (merged.get("CC_CLOUD_BASE_URL") or "").strip()
    model = (merged.get("CC_CLOUD_MODEL") or "").strip()
    key_present = bool((merged.get("CC_CLOUD_API_KEY") or "").strip())
    if harness == "openai" or base or model or key_present:
        if not base:
            errors.append("请填写云端大模型的 API 地址")
        elif not _valid_url(base):
            errors.append("云端大模型的 API 地址必须是 http:// 或 https:// 开头")
        if not model:
            errors.append("请填写云端大模型的模型名称")
        if harness == "openai" and not key_present:
            errors.append("请填写云端大模型的 API Key")

    # 企业微信：要么整段留空（不启用），要么把机器人凭据填齐。
    # 入口鉴权由企微后台的「可使用成员 / 可见范围」控制，桥不再要求本地白名单。
    wecom_keys = ("WECOM_BOT_ID", "WECOM_BOT_SECRET")
    wecom_any = any(bool((merged.get(k) or "").strip()) for k in wecom_keys)
    if wecom_any:
        if not (merged.get("WECOM_BOT_ID") or "").strip():
            errors.append("已填写企业微信配置，但缺少机器人 Bot ID")
        if not (merged.get("WECOM_BOT_SECRET") or "").strip():
            errors.append("已填写企业微信配置，但缺少机器人 Secret")

    # 飞书：要么整段留空，要么 App ID / App Secret 填齐（同企微口径）。
    feishu_keys = ("FEISHU_APP_ID", "FEISHU_APP_SECRET")
    feishu_any = any(bool((merged.get(k) or "").strip()) for k in feishu_keys)
    if feishu_any:
        if not (merged.get("FEISHU_APP_ID") or "").strip():
            errors.append("已填写飞书配置，但缺少 App ID")
        if not (merged.get("FEISHU_APP_SECRET") or "").strip():
            errors.append("已填写飞书配置，但缺少 App Secret")

    platform = (merged.get("PLATFORM") or "wecom").strip().lower()
    if platform not in ("wecom", "feishu"):
        errors.append("聊天平台只能是 wecom（企业微信）或 feishu（飞书）")
    elif platform == "feishu" and not feishu_any:
        errors.append("已选择飞书平台，请填写飞书 App ID 和 App Secret")

    if "CC_IMAGE_KEEP" in updates:
        try:
            if int(updates["CC_IMAGE_KEEP"]) < 0:
                errors.append("临时图片保留张数不能为负数")
        except ValueError:
            pass

    return updates, errors


def _write_json_atomic(path, data):
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    _atomic_write_bytes(path, payload.encode("utf-8"), mode=0o600)


def _as_pos_int(v, default):
    try:
        n = int(v)
        return n if n > 0 else default
    except (TypeError, ValueError):
        return default


def sync_model_store(root, env, log_fn=None):
    """存在 `data/agent_models.json` 时，把表单里的云端配置同步进 cloud 档案。

    文件不存在返回 False（由 build_edge_agent 用 `.env` 种子生成）。
    """
    path = _resolve_path(root, env.get("CC_AGENT_MODELS_FILE", ""),
                         os.path.join("data", "agent_models.json"))
    if not os.path.exists(path):
        return False
    d = _load_json_dict(path)
    if not d or not isinstance(d.get("profiles"), dict):
        if log_fn:
            log_fn.warning("[web] 模型档案文件不可解析，跳过同步：%s", path)
        return False
    profiles = d["profiles"]
    cloud = profiles.get("cloud")
    if not isinstance(cloud, dict):
        cloud = {}
    cloud.update({
        "harness": "openai",
        "model": (env.get("CC_CLOUD_MODEL") or "").strip(),
        "base_url": (env.get("CC_CLOUD_BASE_URL") or "").strip(),
        "api_key_env": ((env.get("CC_CLOUD_API_KEY_ENV") or "").strip()
                        or "CC_CLOUD_API_KEY"),
        "num_ctx": _as_pos_int(env.get("CC_CLOUD_NUM_CTX"), 32768),
        "num_predict": _as_pos_int(env.get("CC_CLOUD_NUM_PREDICT"), 1024),
    })
    cloud.setdefault("label", "云端 AI (OpenAI 兼容)")
    cloud.setdefault("summary", False)
    profiles["cloud"] = cloud

    harness = (env.get("CC_HARNESS") or "").strip().lower()
    if harness == "openai" and "cloud" in profiles:
        d["active"] = "cloud"
    elif harness in ("", "ollama") and "local" in profiles:
        d["active"] = "local"
    elif d.get("active") not in profiles:
        d["active"] = next(iter(profiles))
    d["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    try:
        _write_json_atomic(path, d)
        return True
    except Exception as e:                         # noqa: BLE001
        if log_fn:
            log_fn.warning("[web] 同步模型档案失败：%s", e)
        return False


def sync_vision_store(root, env, log_fn=None):
    """存在 `data/agent_vision.json` 时同步视觉档案（否则由 `.env` 种子生成）。"""
    path = _resolve_path(root, env.get("CC_VISION_FILE", ""),
                         os.path.join("data", "agent_vision.json"))
    if not os.path.exists(path):
        return False
    d = _load_json_dict(path)
    if not d or not isinstance(d.get("profiles"), dict):
        if log_fn:
            log_fn.warning("[web] 视觉档案文件不可解析，跳过同步：%s", path)
        return False
    profiles = d["profiles"]
    local_model = ((env.get("CC_VISION_LOCAL_MODEL")
                    or env.get("CC_OLLAMA_VISION_MODEL")
                    or "qwen2.5vl:7b").strip())
    local_url = ((env.get("CC_VISION_LOCAL_BASE_URL")
                  or env.get("CC_OLLAMA_BASE_URL")
                  or "http://127.0.0.1:11434").strip())
    cloud_model = ((env.get("CC_VISION_CLOUD_MODEL")
                    or env.get("CC_VISION_MODEL")
                    or "glm-4v-flash").strip())
    cloud_url = ((env.get("CC_VISION_BASE_URL")
                  or env.get("CC_CLOUD_BASE_URL")
                  or "").strip())
    cloud_key_env = ((env.get("CC_VISION_API_KEY_ENV") or "").strip()
                     or "CC_VISION_API_KEY")

    local = profiles.get("local")
    if not isinstance(local, dict):
        local = {}
    local.update({
        "provider": "ollama", "model": local_model, "base_url": local_url,
        "api_key_env": "",
    })
    local.setdefault("label", "本地视觉模型 (Ollama)")
    local.setdefault("num_ctx", 16384)
    local.setdefault("num_predict", 512)
    local.setdefault("timeout", 120)
    profiles["local"] = local

    cloud = profiles.get("cloud")
    if not isinstance(cloud, dict):
        cloud = {}
    cloud.update({
        "provider": "openai", "model": cloud_model, "base_url": cloud_url,
        "api_key_env": cloud_key_env,
    })
    cloud.setdefault("label", "云端视觉模型 (OpenAI 兼容)")
    cloud.setdefault("num_ctx", 16384)
    cloud.setdefault("num_predict", 512)
    cloud.setdefault("timeout", 120)
    profiles["cloud"] = cloud

    prov = default_vision_provider(env=env, local_url=local_url)
    default_id = {"cloud": "cloud", "openai": "cloud", "online": "cloud",
                  "local": "local", "ollama": "local"}.get(prov, "local")
    d["active"] = default_id if default_id in profiles else next(iter(profiles))
    d["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    try:
        _write_json_atomic(path, d)
        return True
    except Exception as e:                         # noqa: BLE001
        if log_fn:
            log_fn.warning("[web] 同步视觉档案失败：%s", e)
        return False


def validate_and_prepare(raw, current_env, root=None):
    """返回 `(updates, errors, merged_env)`；供保存与连接测试共用。"""
    updates, errors = normalize_values(raw, current_env, root=root)
    merged = dict(current_env or {})
    merged.update(updates)
    return updates, errors, merged


def save_config(env_path, raw, root=None, log_fn=None):
    """校验 + 写 `.env` + 同步运行档案；失败抛 ConfigError，成功返回新 env dict。"""
    root = root or ROOT
    current = load_env_file(env_path)
    updates, errors, merged = validate_and_prepare(raw, current, root=root)
    if errors:
        raise ConfigError(errors)
    # 密钥留空 = 保持旧值（merged 里已有 current 的密钥）
    if not updates and os.path.exists(env_path):
        # 没有任何字段变化：仍同步一次运行档案，保持幂等
        sync_model_store(root, merged, log_fn=log_fn)
        sync_vision_store(root, merged, log_fn=log_fn)
        return merged
    try:
        update_env_file(env_path, updates)
    except Exception as e:                         # noqa: BLE001
        raise ConfigError(f"写入 .env 失败：{type(e).__name__}: {e}")
    sync_model_store(root, merged, log_fn=log_fn)
    sync_vision_store(root, merged, log_fn=log_fn)
    return load_env_file(env_path)


# ---------------- 运行时 getter ----------------

def make_getters(env, environ=None):
    """构造与 `common.cfg/cfg_int/cfg_bool` 同语义的读取函数（进程环境优先）。"""
    env = env if isinstance(env, dict) else {}
    environ = os.environ if environ is None else environ

    def get(key, default=""):
        v = environ.get(key)
        if v:
            return v
        v = env.get(key)
        if v not in (None, ""):
            return v
        return default

    def get_int(key, default):
        try:
            return int(float(get(key, str(default))))
        except (TypeError, ValueError):
            return default

    def get_bool(key, default=True):
        v = str(get(key, "1" if default else "0")).strip().lower()
        return v not in ("0", "false", "no", "off", "")

    return get, get_int, get_bool
