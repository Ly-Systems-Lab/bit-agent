# -*- coding: utf-8 -*-
"""Web 控制台（阶段 0）离线单测：**不联网、不启动真实模型 / 平台长连接**。

覆盖：
  1. 固定配置模板 + `.env` 安全读写（保留注释/CRLF、原子写、密钥只写不读）
  2. 校验规则（云端必填、企业微信凭据、布尔/数字、未知字段）
  3. 运行档案同步（agent_models.json / agent_vision.json 存在时不被旧档案覆盖）
  4. WebRuntime：流式对话事件、斜杠命令、停止、忙碌保护、配置保存重建与回滚、探测
  5. WeComBridgeHost：启停状态、凭据/单实例失败、线程异常（鉴权交给企微后台）
  6. HTTP 服务：静态页、令牌、同源校验、Host 校验、配置 / 对话 NDJSON / 桥启停接口

用法： python -X utf8 tools/test_web.py
"""

import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app"))

import web  # noqa: E402
import web_bridge  # noqa: E402
import web_config  # noqa: E402
from web_bridge import BridgeError, WeComBridgeHost  # noqa: E402
from web_config import ConfigError  # noqa: E402

FAIL = []


def check(name, cond, extra=""):
    print(f"  {'✅' if cond else '❌'} {name}" + (f"  {extra}" if extra else ""))
    if not cond:
        FAIL.append(name)


def tmpdir(prefix="bt_web_"):
    return tempfile.mkdtemp(prefix=prefix)


def base_env():
    return {
        "CC_HARNESS": "openai",
        "CC_CLOUD_BASE_URL": "https://api.example.com/v1",
        "CC_CLOUD_MODEL": "model-a",
        "CC_CLOUD_API_KEY": "sk-secret-12345",
        "CC_CLOUD_NUM_CTX": "32768",
        "CC_CLOUD_NUM_PREDICT": "1024",
        "WECOM_BOT_ID": "",
        "WECOM_BOT_SECRET": "",
    }


def write_env(path, env):
    text = "\n".join(f"{k}={v}" for k, v in env.items()) + "\n"
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


# ---------------- 假 EdgeApp / Runner ----------------

class FakeRunner:
    def __init__(self, results=None, block_event=None):
        self.results = list(results or [])
        self.calls = []
        self.cleared = 0
        self.killed = 0
        self.block_event = block_event
        self.started = threading.Event()
        self.compact_calls = []
        self._stop = False
        self._histories = {}
        self._summaries = {}

    def clone(self):
        r = FakeRunner(block_event=self.block_event)
        r._parent = self
        r._histories = self._histories
        r._summaries = self._summaries
        return r

    def session_snapshot(self, sid):
        return [dict(m) for m in self._histories.get(sid, [])], \
            self._summaries.get(sid, "")

    def session_restore(self, sid, history=None, summary=""):
        if history:
            self._histories[sid] = list(history)
        else:
            self._histories.pop(sid, None)
        if summary:
            self._summaries[sid] = summary
        else:
            self._summaries.pop(sid, None)

    def session_drop(self, sid):
        self._histories.pop(sid, None)
        self._summaries.pop(sid, None)

    def _record(self, item):
        self.calls.append(item)
        if hasattr(self, "_parent"):
            self._parent.calls.append(item)

    def clear_stop(self):
        self.cleared += 1
        self._stop = False
        return None

    def kill_current(self):
        self.killed += 1
        if hasattr(self, "_parent"):
            self._parent.killed += 1
        self._stop = True
        return True

    def model_command(self, arg, actor=""):
        self._record({"model_command": arg, "actor": actor})
        return f"MODEL[{arg}]"

    def run(self, prompt, session_id, cwd, on_progress=None, extra_env=None):
        self._record({"prompt": prompt, "session_id": session_id, "cwd": cwd})
        self._histories.setdefault(session_id, []).append(
            {"role": "user", "content": prompt})
        self.started.set()
        if on_progress:
            on_progress("调用工具 remember", 1)
        if self.block_event is not None:
            # 直到 kill_current 或外部放行
            while not self._stop and not self.block_event.is_set():
                time.sleep(0.01)
            if self._stop:
                res = {"ok": False, "text": "", "stopped": True,
                       "is_error": False, "timed_out": False,
                       "context_usage": None, "usage_footer": ""}
            else:
                res = {"ok": True, "text": "解除阻塞", "is_error": False,
                       "stopped": False, "timed_out": False,
                       "context_usage": None, "usage_footer": ""}
        elif self.results:
            res = self.results.pop(0)
        else:
            res = {"ok": True, "text": "你好呀", "is_error": False,
                   "stopped": False, "timed_out": False,
                   "context_usage": None, "usage_footer": ""}
        self._histories.setdefault(session_id, []).append(
            {"role": "assistant", "content": res.get("text", "")})
        return res

    def compact(self, session_id, instruction=""):
        self._record({"compact": session_id, "instruction": instruction})
        return {"kind": "ok", "summary": "压缩完成", "turns": 2}


class FakeManagers:
    class _Model:
        def __init__(self, env=None):
            self._env = env or {}

        def current(self):
            env = self._env
            return SimpleNamespace(
                id="cloud", harness="openai", label="云端 AI (OpenAI 兼容)",
                display_label="云端 AI (OpenAI 兼容)",
                model=env.get("CC_CLOUD_MODEL", "model-a"),
                base_url=env.get("CC_CLOUD_BASE_URL", "https://api.example.com/v1"),
                num_ctx=int(env.get("CC_CLOUD_NUM_CTX", 32768)),
                num_predict=int(env.get("CC_CLOUD_NUM_PREDICT", 1024)),
                summary=False, api_key_env="CC_CLOUD_API_KEY")

        def command(self, arg, actor=""):
            return f"模型列表[{arg}]"

    class _Persona:
        def current_id(self):
            return "default"

        def current_label(self):
            return "比特"

        def command(self, arg, actor=""):
            return f"人格[{arg}]"

    class _Memory:
        def __init__(self):
            self.items = ["m1"]

        def count(self):
            return len(self.items)

        def command(self, arg, actor=""):
            return f"记忆[{arg}]"

    class _Vision:
        def current(self):
            return SimpleNamespace(id="cloud", model="glm-4v-flash",
                                   display_label="云端视觉模型")

        def command(self, arg, actor=""):
            return f"视觉[{arg}]"

    def __init__(self, runner, env=None):
        self.runner = runner
        self.model_manager = self._Model(env)
        self.persona_manager = self._Persona()
        self.memory_manager = self._Memory()
        self.web_service = None
        self.ragbox_service = None
        self.vision_service = self._Vision()


class RuntimeFactory:
    """记录 build 次数，每次返回假 EdgeApp；可指定 runner。"""

    def __init__(self, runner=None):
        self.calls = []
        self.runner = runner or FakeRunner()

    def __call__(self, env, get, gi, gb):
        self.calls.append(dict(env))
        return FakeManagers(self.runner, env)


class FreshRuntimeFactory:
    """每次 build 都返回一个全新 FakeRunner（验证真实跨重启/重建恢复）。"""

    def __init__(self):
        self.calls = []
        self.runners = []

    def __call__(self, env, get, gi, gb):
        self.calls.append(dict(env))
        runner = FakeRunner()
        self.runners.append(runner)
        return FakeManagers(runner, env)


# ---------------- 1/2/3 配置层 ----------------

def test_config_io():
    print("\n== 配置模板 / .env 读写 / 脱敏 ==")
    tmp = tmpdir()
    try:
        env = base_env()
        env["WECOM_BOT_SECRET"] = "wecom-secret-xyz"
        view = web_config.config_view(tmp, env)
        dump = json.dumps(view, ensure_ascii=False)
        check("配置视图不泄漏 API Key", "sk-secret-12345" not in dump)
        check("配置视图不泄漏企微 Secret", "wecom-secret-xyz" not in dump)
        keys = {f["key"]: f for sec in view["sections"] for f in sec["fields"]}
        check("密钥字段只给 is_set",
              keys["CC_CLOUD_API_KEY"]["is_set"] is True
              and keys["CC_CLOUD_API_KEY"]["value"] == "")
        check("未设置的密钥标未填写",
              keys["WECOM_BOT_SECRET"]["is_set"] is True
              and keys["CC_MQTT_PASSWORD"]["is_set"] is False)
        check("首屏只展开云端大模型 + 聊天平台总开关",
              [s["id"] for s in view["sections"] if not s["collapsed"]]
              == ["llm", "platform"])
        by_id = {s["id"]: s for s in view["sections"]}
        master_keys = [f["key"] for f in by_id["platform"]["fields"]]
        wecom_keys = [f["key"] for f in by_id["wecom"]["fields"]]
        check("总开关只放平台选择与自启，不含企微凭据",
              master_keys == ["PLATFORM", "CC_WEB_AUTOSTART_BRIDGE"]
              and "WECOM_BOT_ID" not in master_keys
              and wecom_keys == ["WECOM_BOT_ID", "WECOM_BOT_SECRET",
                                 "WECOM_BOT_NAME"])
        check("企微 / 飞书统一提供机器人 Bot ID 入口（Slack 不需要）",
              all(by_id[sid]["fields"][0]["label"].startswith("机器人 Bot ID")
                  for sid in ("wecom", "feishu"))
              and by_id["feishu"]["fields"][0]["key"] == "FEISHU_APP_ID"
              and [f["key"] for f in by_id["slack"]["fields"]]
              == ["SLACK_BOT_NAME", "SLACK_BOT_TOKEN", "SLACK_APP_TOKEN"],
              str({sid: [(f["key"], f["label"]) for f in by_id[sid]["fields"]]
                   for sid in ("wecom", "feishu", "slack")}))
        check("企微 / 飞书 / Slack 都提供机器人显示名入口",
              [(f["key"], f["label"]) for f in by_id["wecom"]["fields"]][-1]
              == ("WECOM_BOT_NAME", "机器人显示名")
              and [(f["key"], f["label"]) for f in by_id["feishu"]["fields"]][-1]
              == ("FEISHU_BOT_NAME", "机器人显示名")
              and [(f["key"], f["label"]) for f in by_id["slack"]["fields"]][0]
              == ("SLACK_BOT_NAME", "机器人显示名"),
              str({sid: [(f["key"], f["label"]) for f in by_id[sid]["fields"]]
                   for sid in ("wecom", "feishu", "slack")}))
        check("平台说明不再写「无需填写用户 ID」",
              all("无需填写" not in (s.get("desc") or "")
                  for s in view["sections"]))
        check("最大输出 token 带简述",
              bool(keys["CC_CLOUD_NUM_PREDICT"].get("help"))
              and keys["CC_CLOUD_NUM_PREDICT"]["default"] == "1024")

        path = os.path.join(tmp, ".env")
        with open(path, "wb") as f:
            f.write(("# 我的注释\r\n"
                     "PLATFORM=wecom\r\n"
                     "CC_CLOUD_MODEL=old-model\r\n"
                     "UNKNOWN_KEY=keepme\r\n"
                     "CC_CLOUD_API_KEY=sk-old-secret\r\n").encode("utf-8"))
        web_config.update_env_file(path, {"CC_CLOUD_MODEL": "new-model",
                                          "CC_CLOUD_NUM_CTX": "65536"})
        raw = open(path, "rb").read()
        text = raw.decode("utf-8")
        check("保留原注释与未知键", "# 我的注释" in text and "UNKNOWN_KEY=keepme" in text)
        check("保留 CRLF", b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b""))
        check("更新已有键", "CC_CLOUD_MODEL=new-model" in text and "old-model" not in text)
        check("追加缺失键", "CC_CLOUD_NUM_CTX=65536" in text)
        loaded = web_config.load_env_file(path)
        check("读回新值且旧密钥未变",
              loaded.get("CC_CLOUD_MODEL") == "new-model"
              and loaded.get("CC_CLOUD_API_KEY") == "sk-old-secret")
        check("密钥文件权限收紧（非 Windows）",
              os.name == "nt" or (os.stat(path).st_mode & 0o777) == 0o600)

        # 重复键：后写覆盖前写，更新必须覆盖所有出现
        dup = os.path.join(tmp, "dup.env")
        with open(dup, "w", encoding="utf-8") as f:
            f.write("CC_CLOUD_MODEL=one\nCC_CLOUD_MODEL=two\n")
        web_config.update_env_file(dup, {"CC_CLOUD_MODEL": "three"})
        d = web_config.load_env_file(dup)
        check("重复键全部更新（避免旧值反超）", d.get("CC_CLOUD_MODEL") == "three")

        # 新建 .env
        newp = os.path.join(tmp, "new.env")
        web_config.update_env_file(newp, {"CC_CLOUD_MODEL": "m",
                                          "CC_CLOUD_BASE_URL": "u",
                                          "CC_CLOUD_API_KEY": "k"})
        txt = open(newp, encoding="utf-8").read()
        check("新建模板含 PLATFORM=wecom 与分组",
              "PLATFORM=wecom" in txt and "云端大模型" in txt
              and "CC_CLOUD_MODEL=m" in txt)
        check("空值 / 特殊值编码可读回",
              web_config.load_env_file(dup).get("CC_CLOUD_MODEL") == "three")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_validation():
    print("\n== 配置校验 / 保存 ==")
    tmp = tmpdir()
    try:
        env = base_env()
        ok, errors = web_config.normalize_values(
            {"CC_CLOUD_BASE_URL": "https://api.example.com/v1",
             "CC_CLOUD_MODEL": "m2", "CC_CLOUD_API_KEY": ""}, env, root=tmp)
        check("密钥留空保留旧值，不写入 updates",
              not errors and "CC_CLOUD_API_KEY" not in ok, f"{errors}")

        ok, errors = web_config.normalize_values(
            {"CC_CLOUD_MODEL": "m2"}, {"CC_HARNESS": "openai"}, root=tmp)
        check("云端缺地址/Key 报错", bool(errors) and any("API 地址" in e for e in errors))
        ok, errors = web_config.normalize_values(
            {"CC_CLOUD_BASE_URL": "ftp://x", "CC_CLOUD_MODEL": "m",
             "CC_CLOUD_API_KEY": "k"}, {"CC_HARNESS": "openai"}, root=tmp)
        check("非法 URL 报错", any("http://" in e for e in errors))
        ok, errors = web_config.normalize_values(
            {"CC_CLOUD_BASE_URL": "https://x/v1", "CC_CLOUD_MODEL": "m",
             "CC_CLOUD_API_KEY": "k", "CC_IMAGE_KEEP": "0",
             "CC_MQTT_PORT": "1883", "WECOM_BOT_ID": "id",
             "WECOM_BOT_SECRET": "s"},
            {"CC_HARNESS": "openai"}, root=tmp)
        check("合法配置通过（含 keep=0 与企微，无本地白名单）", not errors, f"{errors}")
        ok, errors = web_config.normalize_values(
            {"WECOM_BOT_ID": "id"}, {"CC_HARNESS": "openai",
                                     "CC_CLOUD_BASE_URL": "https://x",
                                     "CC_CLOUD_MODEL": "m",
                                     "CC_CLOUD_API_KEY": "k"},
            root=tmp)
        check("企微半配置报错", any("Secret" in e for e in errors))
        ok, errors = web_config.normalize_values(
            {"WECOM_BOT_ID": "id", "WECOM_BOT_SECRET": "s"},
            {"CC_HARNESS": "openai", "CC_CLOUD_BASE_URL": "https://x",
             "CC_CLOUD_MODEL": "m", "CC_CLOUD_API_KEY": "k"}, root=tmp)
        check("企微凭据齐全即可保存（不要求 userid 白名单）", not errors, f"{errors}")
        ok, errors = web_config.normalize_values(
            {"FEISHU_APP_ID": "cli_x"},
            {"CC_HARNESS": "openai", "CC_CLOUD_BASE_URL": "https://x",
             "CC_CLOUD_MODEL": "m", "CC_CLOUD_API_KEY": "k"}, root=tmp)
        check("飞书半配置报错", any("Secret" in e for e in errors), f"{errors}")
        ok, errors = web_config.normalize_values(
            {"PLATFORM": "feishu"},
            {"CC_HARNESS": "openai", "CC_CLOUD_BASE_URL": "https://x",
             "CC_CLOUD_MODEL": "m", "CC_CLOUD_API_KEY": "k"}, root=tmp)
        check("选飞书平台但缺凭据报错",
              any("飞书 App ID" in e for e in errors), f"{errors}")
        ok, errors = web_config.normalize_values(
            {"PLATFORM": "feishu", "FEISHU_APP_ID": "cli_x",
             "FEISHU_APP_SECRET": "sec_x"},
            {"CC_HARNESS": "openai", "CC_CLOUD_BASE_URL": "https://x",
             "CC_CLOUD_MODEL": "m", "CC_CLOUD_API_KEY": "k"}, root=tmp)
        check("选飞书平台且凭据齐全可保存", not errors, f"{errors}")
        ok, errors = web_config.normalize_values(
            {"FEISHU_BOT_NAME": "比特", "SLACK_BOT_NAME": "比特"},
            {"CC_HARNESS": "openai", "CC_CLOUD_BASE_URL": "https://x",
             "CC_CLOUD_MODEL": "m", "CC_CLOUD_API_KEY": "k"}, root=tmp)
        check("机器人显示名可单独保存（不触发平台半配置）",
              not errors and ok.get("FEISHU_BOT_NAME") == "比特"
              and ok.get("SLACK_BOT_NAME") == "比特", f"{errors}")
        ok, errors = web_config.normalize_values(
            {"PLATFORM": "slack"},
            {"CC_HARNESS": "openai", "CC_CLOUD_BASE_URL": "https://x",
             "CC_CLOUD_MODEL": "m", "CC_CLOUD_API_KEY": "k"}, root=tmp)
        check("Web 平台选择拒绝未托管平台",
              any(("只能是" in e or "取值不合法" in e) for e in errors), f"{errors}")
        schema_keys = {f["key"] for sec in web_config.SCHEMA for f in sec["fields"]}
        check("Web 模板已移除平台本地白名单字段",
              not ({"WECOM_ALLOWED_USERIDS", "FEISHU_ALLOWED_OPENIDS",
                    "SLACK_ALLOWED_USERIDS"} & schema_keys))
        ok, errors = web_config.normalize_values(
            {"NOT_A_KEY": "x"}, env, root=tmp)
        check("未知字段报错", any("不支持" in e for e in errors))
        ok, errors = web_config.normalize_values(
            {"CC_SHOW_USAGE": "maybe"}, env, root=tmp)
        check("非法布尔报错", bool(errors))
        ok, errors = web_config.normalize_values(
            {"CC_CLOUD_NUM_CTX": "abc"}, env, root=tmp)
        check("非法数字报错", bool(errors))

        # 保存 + 运行档案同步
        os.makedirs(os.path.join(tmp, "data"), exist_ok=True)
        env_path = os.path.join(tmp, ".env")
        write_env(env_path, env)
        models = {
            "active": "local", "profiles": {
                "local": {"harness": "ollama", "model": "qwen3:4b",
                          "base_url": "http://127.0.0.1:11434",
                          "label": "本地自定义", "num_ctx": 8192,
                          "num_predict": 512, "summary": True},
                "cloud": {"harness": "openai", "model": "old",
                          "base_url": "https://old", "api_key_env": "CC_CLOUD_API_KEY",
                          "label": "我的云端", "summary": True}}}
        with open(os.path.join(tmp, "data", "agent_models.json"), "w",
                  encoding="utf-8") as f:
            json.dump(models, f, ensure_ascii=False)
        vision = {
            "active": "local", "profiles": {
                "local": {"provider": "ollama", "model": "qwen2.5vl:7b"},
                "cloud": {"provider": "openai", "model": "old-vl",
                          "base_url": "https://old"}}}
        with open(os.path.join(tmp, "data", "agent_vision.json"), "w",
                  encoding="utf-8") as f:
            json.dump(vision, f, ensure_ascii=False)
        new_env = web_config.save_config(env_path, {
            "CC_HARNESS": "openai",
            "CC_CLOUD_BASE_URL": "https://new.example/v1",
            "CC_CLOUD_MODEL": "new-model",
            "CC_CLOUD_API_KEY": "",
            "CC_CLOUD_NUM_CTX": "65536",
            "CC_VISION_PROVIDER": "cloud",
            "CC_VISION_CLOUD_MODEL": "glm-4v-new",
        }, root=tmp)
        check("保存后密钥保持旧值", new_env.get("CC_CLOUD_API_KEY") == "sk-secret-12345")
        mfile = json.load(open(os.path.join(tmp, "data", "agent_models.json"),
                               encoding="utf-8"))
        check("模型档案云端已同步并激活 cloud",
              mfile["active"] == "cloud"
              and mfile["profiles"]["cloud"]["model"] == "new-model"
              and mfile["profiles"]["cloud"]["base_url"] == "https://new.example/v1"
              and mfile["profiles"]["cloud"]["num_ctx"] == 65536)
        check("同步不覆盖其他档案与标签",
              mfile["profiles"]["local"]["model"] == "qwen3:4b"
              and mfile["profiles"]["cloud"]["label"] == "我的云端"
              and mfile["profiles"]["cloud"]["summary"] is True)
        vfile = json.load(open(os.path.join(tmp, "data", "agent_vision.json"),
                               encoding="utf-8"))
        check("视觉档案已同步并激活 cloud",
              vfile["active"] == "cloud"
              and vfile["profiles"]["cloud"]["model"] == "glm-4v-new"
              and vfile["profiles"]["cloud"]["base_url"] == "https://new.example/v1")
        eff = web_config.read_effective(tmp, new_env)
        check("表单读取生效值来自档案",
              eff.get("CC_HARNESS") == "openai"
              and eff.get("CC_CLOUD_MODEL") == "new-model"
              and eff.get("CC_VISION_PROVIDER") == "cloud")
        try:
            web_config.save_config(env_path, {"CC_CLOUD_MODEL": ""},
                                   root=tmp)
            check("保存空模型名被拒绝", False)
        except ConfigError:
            check("保存空模型名被拒绝", True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------- 4 运行时 ----------------

def make_runtime(tmp, env=None, factory=None, **kw):
    env_path = os.path.join(tmp, ".env")
    write_env(env_path, env or base_env())
    return web.WebRuntime(root=tmp, env_path=env_path, environ={},
                          edge_factory=factory or RuntimeFactory(), **kw)


def test_runtime_chat():
    print("\n== WebRuntime 对话 / 命令 / 停止 / 忙碌 ==")
    tmp = tmpdir()
    try:
        fac = RuntimeFactory()
        rt = make_runtime(tmp, factory=fac)
        view = rt.config_view()
        check("config_view 返回相对 .env 路径", view.get("env_path") == ".env")
        st = rt.status()
        check("status 汇总模型/人格/工具",
              st["model"]["model"] == "model-a"
              and st["model"]["api_key_set"] is True
              and st["persona"]["id"] == "default"
              and "remember" in st["tools"]
              and "look_at_image" in st["tools"])
        check("status 不包含密钥", "sk-secret-12345" not in json.dumps(st))

        evs = list(rt.chat_events("你好"))
        types = [e["type"] for e in evs]
        check("聊天事件顺序 start → progress → done",
              types[0] == "start" and "progress" in types
              and types[-1] == "done", str(types))
        check("进度含工具名", any("remember" in e.get("text", "") for e in evs))
        check("done 返回回复正文", evs[-1]["text"] == "你好呀" and evs[-1]["ok"])
        check("对话未触发模型调用", fac.calls)  # 只建了一次 edge
        check("builder 调用一次", len(fac.calls) == 1)

        sid0 = rt.session_id
        out, ok = rt._run_command("/new")
        check("/new 换会话", ok and rt.session_id != sid0 and "新会话" in out)
        out, ok = rt._run_command("/model list")
        check("/model 转发到模型管理器", "MODEL[list]" in out)
        out, ok = rt._run_command("/persona x")
        check("/persona 转发", "人格[x]" in out)
        out, ok = rt._run_command("/memory add hi")
        check("/memory 转发", "记忆[add hi]" in out)
        out, ok = rt._run_command("/vision")
        check("/vision 转发", "视觉[]" in out)
        out, ok = rt._run_command("/compact 重点")
        check("/compact 返回结果", ok and "压缩完成" in out)
        out, ok = rt._run_command("/model")
        check("/model 列表格式", "MODEL[" in out)
        out, ok = rt._run_command("/help")
        check("/help 有命令列表", "/status" in out and "/compact" in out)
        out, ok = rt._run_command("/status")
        check("/status 显示工具", "工具：" in out and "平台桥" in out)
        out, ok = rt._run_command("/unknown")
        check("未知命令提示", not ok and "未知命令" in out)

        evs = list(rt.chat_events("/status"))
        check("命令走 command + done 事件",
              [e["type"] for e in evs] == ["command", "done"]
              and evs[-1]["kind"] == "command")
        detail = rt.session_detail()
        check("命令回复持久化标 kind=command（刷新后按纯文本显示）",
              bool(detail["messages"])
              and detail["messages"][-1].get("role") == "assistant"
              and detail["messages"][-1].get("kind") == "command",
              str(detail["messages"][-1:] if detail["messages"] else []))

        evs = list(rt.chat_events("   "))
        check("空消息返回错误 done", evs[-1]["type"] == "done" and not evs[-1]["ok"])

        # 忙碌保护 + 停止
        block = threading.Event()
        runner = FakeRunner(block_event=block)
        fac2 = RuntimeFactory(runner)
        tmp2 = tmpdir()
        try:
            rt2 = make_runtime(tmp2, factory=fac2)
            got = []
            err = []

            def consume():
                try:
                    for ev in rt2.chat_events("长任务"):
                        got.append(ev)
                except Exception as e:             # noqa: BLE001
                    err.append(e)

            th = threading.Thread(target=consume, daemon=True)
            th.start()
            # 等 worker 开始
            for _ in range(100):
                if rt2.chat_busy() and any(e.get("type") == "progress" for e in got):
                    break
                time.sleep(0.01)
            check("对话中标记 busy", rt2.chat_busy())
            check("忙碌时 /new 不抢跑",
                  "在进行" in rt2._run_command("/model")[0])
            try:
                rt2.new_session()
                check("忙碌时新会话被拒", False)
            except web.BusyError:
                check("忙碌时新会话被拒", True)
            try:
                rt2.save_config({})
                check("忙碌时保存配置被拒", False)
            except web.BusyError:
                check("忙碌时保存配置被拒", True)
            check("停止接口命中在途 runner", rt2.stop_chat())
            th.join(timeout=5)
            check("停止后得到 stopped done",
                  any(e.get("type") == "done" and e.get("stopped") for e in got),
                  str(got[-1] if got else err))
            check("停止后释放锁", not rt2.chat_busy())
            # 第二轮正常可跑（放行阻塞事件）
            block.set()
            got.clear()
            for _ in rt2.chat_events("/new"):
                pass
            for ev in rt2.chat_events("再来"):
                got.append(ev)
            check("停止后可继续对话", got and got[-1].get("text") == "解除阻塞",
                  str(got[-1] if got else ""))
        finally:
            shutil.rmtree(tmp2, ignore_errors=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_runtime_config_and_bridge():
    print("\n== WebRuntime 配置保存 / 重建 / 测试 / 平台桥托管 ==")
    tmp = tmpdir()
    try:
        events = []

        class FakeBridge:
            def __init__(self, ctx):
                self.ctx = ctx
                self.subscribed = threading.Event()
                self._stop = threading.Event()
                self.stopped = False
                events.append(("init", ctx["env"].get("CC_CLOUD_MODEL")))

            def plat_run(self):
                events.append(("run", None))
                self._stop.wait(2.0)

            def plat_stop(self):
                self.stopped = True
                events.append(("stop", None))
                self._stop.set()

        def factory(ctx):
            return FakeBridge(ctx)

        probes = []

        def fake_probe(profile, env=None, timeout=20):
            probes.append((profile, dict(env or {})))
            return True, "探测通过"

        fac = RuntimeFactory()
        rt = make_runtime(tmp, factory=fac, bridge_factory=factory,
                          probe_fn=fake_probe,
                          bridge_mutex_fn=lambda name: True)
        check("未配置企微时桥为 stopped", rt.status()["bridge"]["state"] == "stopped")
        try:
            rt.start_bridge()
            check("缺企微凭据拒绝启动", False)
        except BridgeError as e:
            check("缺企微凭据拒绝启动", "WECOM_BOT_ID" in str(e))

        res = rt.test_llm({
            "CC_CLOUD_BASE_URL": "https://api.example.com/v1",
            "CC_CLOUD_MODEL": "model-b",
            "CC_CLOUD_API_KEY": "",
        })
        check("探测走注入函数且返回成功", res["ok"] and "探测通过" in res["detail"])
        check("探测使用已保存密钥（不回传浏览器）",
              probes and probes[-1][1].get("CC_CLOUD_API_KEY") == "sk-secret-12345"
              and probes[-1][0].model == "model-b")
        try:
            rt.test_llm({"CC_CLOUD_MODEL": ""})
            check("探测缺字段被校验拦下", False)
        except ConfigError:
            check("探测缺字段被校验拦下", True)

        sid0 = rt.session_id
        saved = rt.save_config({
            "CC_CLOUD_BASE_URL": "https://api.example.com/v1",
            "CC_CLOUD_MODEL": "model-new",
            "CC_CLOUD_API_KEY": "sk-new-secret",
            "WECOM_BOT_ID": "bot-1",
            "WECOM_BOT_SECRET": "sec-1",
        })
        check("保存配置后重建核心", len(fac.calls) == 2
              and fac.calls[-1].get("CC_CLOUD_MODEL") == "model-new")
        check("保存后密钥已写入新 env",
              fac.calls[-1].get("CC_CLOUD_API_KEY") == "sk-new-secret")
        check("保存后保留会话", rt.session_id == sid0
              and "已保留" in saved.get("message", ""))
        check("保存结果含状态", saved.get("ok") and saved.get("status"))

        # 启停桥
        st = rt.start_bridge()
        check("启动企微桥进入 running", st["state"] == "running")
        for _ in range(50):
            if rt.status()["bridge"]["thread_alive"]:
                break
            time.sleep(0.01)
        check("桥线程已起", rt.status()["bridge"]["thread_alive"])
        st = rt.stop_bridge()
        check("停止企微桥回到 stopped", st["state"] == "stopped"
              and not st["thread_alive"])

        # 保存配置时若桥在运行应自动重启（同进程重建）
        rt.start_bridge()
        time.sleep(0.05)
        saved = rt.save_config({"CC_CLOUD_MODEL": "model-v2"})
        check("配置保存时重启运行中的桥",
              saved.get("restarted_bridge") is True
              and rt.status()["bridge"]["state"] == "running")
        rt.stop_bridge()

        # 非法保存：不重建、不改 .env
        before_calls = len(fac.calls)
        before_env = open(os.path.join(tmp, ".env"), encoding="utf-8").read()
        try:
            rt.save_config({"CC_CLOUD_BASE_URL": "not-a-url"})
            check("非法保存抛 ConfigError", False)
        except ConfigError as e:
            check("非法保存抛 ConfigError", any("http://" in x for x in e.errors))
        check("非法保存未重建 / 未改文件",
              len(fac.calls) == before_calls
              and open(os.path.join(tmp, ".env"), encoding="utf-8").read() == before_env)

        # 自动启动开关
        tmp2 = tmpdir()
        try:
            env = base_env()
            env.update({"WECOM_BOT_ID": "b", "WECOM_BOT_SECRET": "s",
                        "CC_WEB_AUTOSTART_BRIDGE": "1"})
            env_path = os.path.join(tmp2, ".env")
            write_env(env_path, env)
            rt2 = web.WebRuntime(
                root=tmp2, env_path=env_path, environ={},
                edge_factory=RuntimeFactory(), bridge_factory=factory,
                bridge_mutex_fn=lambda n: True)
            check("CC_WEB_AUTOSTART_BRIDGE=1 自动启动桥",
                  rt2.status()["bridge"]["state"] == "running")
            rt2.shutdown()

            tmp3 = tmpdir()
            try:
                env3 = base_env()
                env3.update({"PLATFORM": "feishu",
                             "FEISHU_APP_ID": "cli_x",
                             "FEISHU_APP_SECRET": "sec_x",
                             "CC_WEB_AUTOSTART_BRIDGE": "1"})
                env_path3 = os.path.join(tmp3, ".env")
                write_env(env_path3, env3)
                rt3 = web.WebRuntime(
                    root=tmp3, env_path=env_path3, environ={},
                    edge_factory=RuntimeFactory(), bridge_factory=factory,
                    bridge_mutex_fn=lambda n: True)
                st3 = rt3.status()["bridge"]
                check("PLATFORM=feishu 时自动启动飞书桥",
                      st3["state"] == "running" and st3["platform"] == "feishu"
                      and st3["platform_label"] == "飞书机器人", f"{st3}")
                saved3 = rt3.save_config({
                    "CC_CLOUD_BASE_URL": "https://api.example.com/v1",
                    "CC_CLOUD_MODEL": "model-feishu",
                    "CC_CLOUD_API_KEY": "",
                    "PLATFORM": "wecom",
                    "WECOM_BOT_ID": "b",
                    "WECOM_BOT_SECRET": "s",
                })
                st3b = rt3.status()["bridge"]
                check("切换平台保存后重启为企微桥",
                      saved3.get("restarted_bridge") is True
                      and st3b["state"] == "running"
                      and st3b["platform"] == "wecom", f"{st3b}")
                rt3.shutdown()
            finally:
                shutil.rmtree(tmp3, ignore_errors=True)
        finally:
            shutil.rmtree(tmp2, ignore_errors=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------- 5 桥宿主 ----------------

def test_bridge_host():
    print("\n== WeComBridgeHost 状态机 ==")
    tmp = tmpdir()
    try:
        class FakeBridge:
            def __init__(self, ctx):
                self.ctx = ctx
                self.subscribed = threading.Event()
                self._stop = threading.Event()
                self.fail_run = bool(ctx["env"].get("FAKE_FAIL"))

            def plat_run(self):
                if self.fail_run:
                    raise RuntimeError("boom")
                self._stop.wait(5.0)

            def plat_stop(self):
                self._stop.set()

        env = {"WECOM_BOT_ID": "b", "WECOM_BOT_SECRET": "s",
               "WECOM_ALLOWED_USERIDS": "u1", "WECOM_BOT_NAME": "比特"}  # 旧键残留也不再用
        mutex_calls = []

        def mutex_fn(name):
            mutex_calls.append(name)
            return True

        host = WeComBridgeHost(
            tmp, get_env=lambda: env, get_runner=lambda: object(),
            factory=lambda ctx: FakeBridge(ctx), mutex_fn=mutex_fn,
            environ={})
        st = host.start()
        check("启动后 running", st["state"] == "running")
        for _ in range(50):
            if host.status()["thread_alive"]:
                break
            time.sleep(0.01)
        check("互斥量带 -wecom 后缀",
              mutex_calls and mutex_calls[0].endswith("-wecom"))
        st = host.stop()
        check("停止后 stopped 且线程退出",
              st["state"] == "stopped" and not st["thread_alive"])

        # 不再要求本地白名单：留空也能启动（鉴权由企微后台控制）
        env2 = dict(env, WECOM_ALLOWED_USERIDS="")
        h2 = WeComBridgeHost(tmp, get_env=lambda: env2, get_runner=lambda: object(),
                             factory=lambda ctx: FakeBridge(ctx),
                             mutex_fn=lambda n: True, environ={})
        try:
            st2 = h2.start()
            check("白名单为空也能启动（由企微后台鉴权）", st2["state"] == "running")
            h2.stop()
        except BridgeError as e:
            check("白名单为空也能启动（由企微后台鉴权）", False, str(e))

        # 旧 WECOM_ALLOWED_USERIDS / WECOM_ALLOWED_CHATIDS 不再被装配进桥
        import bridge as bridge_mod
        captured = {}

        class _CapBridge:
            def __init__(self, *args, **kwargs):
                captured["allow_users"] = args[2]
                captured["allow_chats"] = args[3]

        orig_bridge, orig_store = bridge_mod.Bridge, bridge_mod.Store
        try:
            bridge_mod.Bridge = _CapBridge
            bridge_mod.Store = lambda path: object()
            old_env = dict(env, WECOM_ALLOWED_USERIDS="u1",
                           WECOM_ALLOWED_CHATIDS="c1")
            ctx = {"env": old_env,
                   "get": lambda k, d="": old_env.get(k, d),
                   "get_int": lambda k, d=0: d,
                   "get_bool": lambda k, d=False: d,
                   "root": tmp, "runner": object(), "instance": "",
                   "environ": {}}
            web_bridge._real_wecom_bridge_factory(ctx)
        finally:
            bridge_mod.Bridge, bridge_mod.Store = orig_bridge, orig_store
        check("装配时忽略旧白名单键（allow_users/allow_chats 为空）",
              captured.get("allow_users") == "" and captured.get("allow_chats") == "")

        # 单实例冲突
        h3 = WeComBridgeHost(tmp, get_env=lambda: env, get_runner=lambda: object(),
                             factory=lambda ctx: FakeBridge(ctx),
                             mutex_fn=lambda n: False, environ={})
        try:
            h3.start()
            check("互斥量被占拒绝启动", False)
        except BridgeError as e:
            check("互斥量被占拒绝启动", "另一个" in str(e))

        # 线程异常
        env4 = dict(env, FAKE_FAIL="1")
        h4 = WeComBridgeHost(tmp, get_env=lambda: env4, get_runner=lambda: object(),
                             factory=lambda ctx: FakeBridge(ctx),
                             mutex_fn=lambda n: True, environ={})
        h4.start()
        for _ in range(100):
            st = h4.status()
            if st["state"] == "error":
                break
            time.sleep(0.01)
        check("线程异常被记录为 error", st["state"] == "error" and "boom" in st["error"])

        # 飞书平台：PLATFORM=feishu 走飞书凭据 / 互斥量 / 状态标签
        captured_feishu = {}

        class FakeFeishuBridge:
            def __init__(self, ctx):
                captured_feishu["platform"] = ctx.get("platform")
                self.subscribed = threading.Event()
                self._stop = threading.Event()

            def plat_run(self):
                self._stop.wait(5.0)

            def plat_stop(self):
                self._stop.set()

        fenv = {"PLATFORM": "feishu", "FEISHU_APP_ID": "cli_x",
                "FEISHU_APP_SECRET": "sec_x"}
        fmutex = []

        def fmutex_fn(name):
            fmutex.append(name)
            return True

        hf = WeComBridgeHost(
            tmp, get_env=lambda: fenv, get_runner=lambda: object(),
            factory=lambda ctx: FakeFeishuBridge(ctx), mutex_fn=fmutex_fn,
            environ={})
        stf = hf.start()
        check("飞书平台启动后 running 且标签正确",
              stf["state"] == "running" and stf["platform"] == "feishu"
              and stf["platform_label"] == "飞书机器人")
        check("飞书互斥量带 -feishu 后缀",
              fmutex and fmutex[0].endswith("-feishu"))
        check("飞书工厂收到 platform=feishu",
              captured_feishu.get("platform") == "feishu")
        stf = hf.stop()
        check("飞书平台停止后 stopped", stf["state"] == "stopped")

        hf2 = WeComBridgeHost(
            tmp, get_env=lambda: {"PLATFORM": "feishu"},
            get_runner=lambda: object(),
            factory=lambda ctx: FakeFeishuBridge(ctx),
            mutex_fn=lambda n: True, environ={})
        try:
            hf2.start()
            check("飞书缺凭据拒绝启动", False)
        except BridgeError as e:
            check("飞书缺凭据拒绝启动", "FEISHU_APP_ID" in str(e))

        # 飞书装配分发：_real_bridge_factory 按 platform 选 FeishuBridge
        fcap = {}

        class _CapFeishu:
            def __init__(self, *args, **kwargs):
                fcap["app_id"] = args[0]
                fcap["app_secret"] = args[1]
                fcap["platform_name"] = kwargs.get("platform_name")

        orig_fb, orig_store2 = bridge_mod.FeishuBridge, bridge_mod.Store
        try:
            bridge_mod.FeishuBridge = _CapFeishu
            bridge_mod.Store = lambda path: object()
            ctxf = {"env": fenv,
                    "get": lambda k, d="": fenv.get(k, d),
                    "get_int": lambda k, d=0: d,
                    "get_bool": lambda k, d=False: d,
                    "root": tmp, "runner": object(), "instance": "",
                    "environ": {}, "platform": "feishu"}
            web_bridge._real_bridge_factory(ctxf)
        finally:
            bridge_mod.FeishuBridge, bridge_mod.Store = orig_fb, orig_store2
        check("飞书工厂装配 FeishuBridge 且平台名正确",
              fcap.get("app_id") == "cli_x" and fcap.get("app_secret") == "sec_x"
              and fcap.get("platform_name") == "feishu", f"{fcap}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------- 6 HTTP ----------------

def _http(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    hdrs = dict(headers or {})
    payload = None
    if body is not None:
        payload = json.dumps(body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    conn.request(method, path, body=payload, headers=hdrs)
    resp = conn.getresponse()
    raw = resp.read()
    hs = dict(resp.getheaders())
    conn.close()
    return resp.status, raw, hs


def _http_raw(port, method, path, payload=b"", headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request(method, path, body=payload, headers=dict(headers or {}))
    resp = conn.getresponse()
    raw = resp.read()
    hs = dict(resp.getheaders())
    conn.close()
    return resp.status, raw, hs


def test_http():
    print("\n== HTTP 控制台接口 / 安全 ==")
    tmp = tmpdir()
    server = None
    try:
        fac = RuntimeFactory()
        probes = []

        def fake_probe(profile, env=None, timeout=20):
            probes.append(profile.model)
            return False, "模拟失败：密钥无效"

        rt = make_runtime(tmp, factory=fac, probe_fn=fake_probe,
                          bridge_factory=lambda ctx: (_ for _ in ()).throw(
                              RuntimeError("unexpected start")),
                          bridge_mutex_fn=lambda n: True)
        server, token = web.create_server(rt, host="127.0.0.1", port=0)
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        auth = {"X-Bit-Token": token}

        code, raw, hs = _http(port, "GET", "/")
        page = raw.decode("utf-8")
        check("GET / 返回页面并注入令牌",
              code == 200 and token in page and "__BIT_TOKEN__" not in page
              and "text/html" in hs.get("Content-Type", ""))
        code, raw, hs = _http(port, "GET", "/app.js")
        check("GET /app.js 200", code == 200 and b"sendMessage" in raw)
        check("切换标签同步 body data-tab（对话页锁定布局）",
              b"document.body.dataset.tab = name" in raw)
        code, raw, hs = _http(port, "GET", "/style.css")
        check("GET /style.css 200", code == 200 and b"--accent" in raw)
        check("hidden 不会被气泡样式覆盖（修复常驻转圈）",
              b"[hidden] { display: none !important; }" in raw)
        check("KaTeX 外层设为定位祖先（防止 MathML 隐藏层撑出页面底部空白）",
              b".msg .text.md .katex { font-size: 1.06em; position: relative; }" in raw)
        check("对话页 AI 提示为极浅色小字",
              b".ai-disclaimer" in raw and b"#a3adbd" in raw
              and b"font-size: 11px" in raw)
        check("对话页锁定视口高度：仅消息区滚动、输入区固定底部",
              b'body[data-tab="chat"] {' in raw
              and b"height: 100dvh" in raw
              and b'body[data-tab="chat"] .messages {' in raw
              and b"overscroll-behavior: contain" in raw
              and 'data-tab="chat"' in page)
        check("页面按顺序加载本地 markdown-it 与渲染器，不静态加载 KaTeX",
              "/vendor/markdown-it.min.js" in page
              and "/markdown.js" in page
              and "/vendor/katex/katex.min.js" not in page
              and 'src="/app.js"' in page)
        chat_panel = page.split('id="panel-chat"', 1)[1].split("</section>", 1)[0]
        config_panel = page.split('id="panel-config"', 1)[1].split("</section>", 1)[0]
        status_panel = page.split('id="panel-status"', 1)[1].split("</section>", 1)[0]
        check("对话页保持干净：仅保留 AI 生成提示，不放存储说明与署名",
              "回答由 AI 生成，仅供参考" in chat_panel
              and "对话记录与图片保存在本机" not in chat_panel
              and "site-footer" not in chat_panel
              and "Copyright 2026" not in chat_panel)
        check("配置页与状态页保留项目源与署名",
              all("site-footer" in p
                  and "github.com/Ly-Systems-Lab/bit-agent" in p
                  and "gitee.com/LY115LY/bit-agent" in p
                  for p in (config_panel, status_panel)))
        code, raw, hs = _http(port, "GET", "/markdown.js")
        check("GET /markdown.js 200",
              code == 200 and b"BitMarkdown" in raw
              and "javascript" in hs.get("Content-Type", ""))
        code, raw, hs = _http(port, "GET", "/vendor/markdown-it.min.js")
        check("GET /vendor/markdown-it.min.js 200",
              code == 200 and len(raw) > 100000
              and "javascript" in hs.get("Content-Type", ""))
        code, raw, hs = _http(port, "GET", "/vendor/katex/katex.min.css")
        check("GET /vendor/katex/katex.min.css 200",
              code == 200 and b".katex" in raw
              and "text/css" in hs.get("Content-Type", ""))
        code, raw, hs = _http(port, "GET", "/vendor/katex/katex.min.js")
        check("GET /vendor/katex/katex.min.js 200",
              code == 200 and len(raw) > 200000
              and "javascript" in hs.get("Content-Type", ""))
        code, raw, hs = _http(port, "GET",
                              "/vendor/katex/fonts/KaTeX_Main-Regular.woff2")
        check("GET KaTeX woff2 字体 200",
              code == 200 and raw.startswith(b"wOF2")
              and hs.get("Content-Type", "") == "font/woff2")
        check("页面含头像与署名链接",
              "/assets/tx.png" in page
              and "github.com/Ly-Systems-Lab/bit-agent" in page
              and "gitee.com/LY115LY/bit-agent" in page
              and "Ly-Systems-Lab" in page)
        code, raw, hs = _http(port, "GET", "/assets/tx.png")
        check("GET /assets/tx.png 200 且是干净 PNG",
              code == 200 and hs.get("Content-Type", "").startswith("image/png")
              and raw.startswith(b"\x89PNG\r\n\x1a\n")
              and b"Exif\x00\x00" not in raw and b"ICC_PROFILE" not in raw)
        check("Web 启动署名常量含版权与双仓链接",
              "Copyright 2026 Ly-Systems-Lab" in web.ATTRIBUTION_LINE
              and "github.com/Ly-Systems-Lab/bit-agent" in web.ATTRIBUTION_LINE
              and "gitee.com/LY115LY/bit-agent" in web.ATTRIBUTION_LINE)

        code, raw, _ = _http(port, "GET", "/api/status")
        check("API 无令牌 401", code == 401)
        code, raw, _ = _http(port, "GET", "/api/status",
                             headers={"X-Bit-Token": "wrong"})
        check("API 错误令牌 401", code == 401)
        code, raw, _ = _http(port, "GET", "/api/status", headers=auth)
        st = json.loads(raw.decode("utf-8"))
        check("GET /api/status 正常", code == 200 and st["model"]["model"] == "model-a")
        check("status 不回传密钥", "sk-secret-12345" not in raw.decode("utf-8"))

        code, raw, _ = _http(port, "GET", "/api/config", headers=auth)
        cfg = json.loads(raw.decode("utf-8"))
        check("GET /api/config 脱敏",
              code == 200 and "sk-secret-12345" not in raw.decode("utf-8")
              and any(f["key"] == "CC_CLOUD_API_KEY" and f["is_set"]
                      for s in cfg["sections"] for f in s["fields"]))

        # 检查更新端点：把 version_code 传进检查函数（外网请求在单测里替换掉）
        orig_update = web.check_for_update
        seen_vc = []
        web.check_for_update = lambda vc: (
            seen_vc.append(vc) or
            {"ok": True, "has_update": str(vc) == "14",
             "current_version_code": 14,
             "latest": {"versionCode": 15, "versionName": "0.2.3",
                        "downloadUrl": "https://example.com/a.apk",
                        "mirrorUrl": "", "notes": ""}})
        try:
            code, raw, _ = _http(port, "GET",
                                 "/api/update?version_code=14", headers=auth)
            upd = json.loads(raw.decode("utf-8"))
            check("GET /api/update 返回是否有新版",
                  code == 200 and upd.get("ok") and upd.get("has_update")
                  and seen_vc == ["14"], f"{code} {upd} {seen_vc}")
        finally:
            web.check_for_update = orig_update

        # 跨源 / Host 校验
        code, raw, _ = _http(port, "POST", "/api/config",
                             body={"values": {}},
                             headers=dict(auth, Origin="http://evil.example"))
        check("跨源 POST 被拒 403", code == 403)
        code, raw, _ = _http(port, "GET", "/api/status",
                             headers=dict(auth, Host="evil.example"))
        check("非法 Host 被拒 403", code == 403)

        # 保存配置
        code, raw, _ = _http(port, "POST", "/api/config", headers=auth, body={
            "values": {
                "CC_CLOUD_BASE_URL": "https://api.example.com/v1",
                "CC_CLOUD_MODEL": "model-http",
                "CC_CLOUD_API_KEY": "",
            }})
        data = json.loads(raw.decode("utf-8"))
        check("POST /api/config 保存成功",
              code == 200 and data["ok"] and data["status"]["model"]["model"] == "model-http",
              f"{code} {data}")
        env_after = web_config.load_env_file(os.path.join(tmp, ".env"))
        check("HTTP 保存保留旧密钥", env_after.get("CC_CLOUD_API_KEY") == "sk-secret-12345")
        check("HTTP 保存重建核心", len(fac.calls) == 2)

        code, raw, _ = _http(port, "POST", "/api/config", headers=auth, body={
            "values": {"CC_CLOUD_BASE_URL": "ftp://bad"}})
        data = json.loads(raw.decode("utf-8"))
        check("非法配置 400 且带 errors",
              code == 400 and data.get("errors") and not data.get("ok"))

        # 测试连接（注入假探测）
        code, raw, _ = _http(port, "POST", "/api/config/test", headers=auth, body={
            "values": {"CC_CLOUD_BASE_URL": "https://api.example.com/v1",
                       "CC_CLOUD_MODEL": "model-test",
                       "CC_CLOUD_API_KEY": ""}})
        data = json.loads(raw.decode("utf-8"))
        check("POST /api/config/test 返回探测结果",
              code == 200 and data.get("ok") is False
              and "模拟失败" in data.get("detail", "") and probes == ["model-test"])

        # 对话流
        code, raw, hs = _http(port, "POST", "/api/chat", headers=auth,
                              body={"text": "你好"})
        lines = [json.loads(x) for x in raw.decode("utf-8").splitlines() if x.strip()]
        check("POST /api/chat 返回 NDJSON 流",
              code == 200 and "application/x-ndjson" in hs.get("Content-Type", "")
              and lines[0]["type"] == "start"
              and any(x["type"] == "progress" for x in lines)
              and lines[-1]["type"] == "done"
              and lines[-1]["text"] == "你好呀", str(lines))
        code, raw, _ = _http(port, "POST", "/api/chat", headers=auth,
                             body={"text": ""})
        check("空消息 400", code == 400)

        code, raw, _ = _http(port, "POST", "/api/chat", headers=auth,
                             body={"text": "/status"})
        lines = [json.loads(x) for x in raw.decode("utf-8").splitlines() if x.strip()]
        check("命令走流式 command + done",
              lines[0]["type"] == "command" and lines[-1]["kind"] == "command")

        code, raw, _ = _http(port, "POST", "/api/session/new", headers=auth, body={})
        check("新会话接口", code == 200 and json.loads(raw)["ok"])

        # 桥启动失败回报 400
        code, raw, _ = _http(port, "POST", "/api/bridge/start", headers=auth, body={})
        data = json.loads(raw.decode("utf-8"))
        check("桥启动失败返回 400 + 错误信息",
              code == 400 and not data.get("ok") and "WECOM_BOT_ID" in data.get("error", ""))

        # 忙碌对话返回 409（用阻塞 runner 单独起一个 runtime）
        tmp2 = tmpdir()
        server2 = None
        try:
            block = threading.Event()
            rt2 = make_runtime(tmp2, factory=RuntimeFactory(FakeRunner(block_event=block)))
            server2, token2 = web.create_server(rt2, port=0)
            port2 = server2.server_address[1]
            threading.Thread(target=server2.serve_forever, daemon=True).start()
            auth2 = {"X-Bit-Token": token2}
            result = {}

            def first_chat():
                result["first"] = _http(port2, "POST", "/api/chat", headers=auth2,
                                        body={"text": "长任务"})
            th1 = threading.Thread(target=first_chat, daemon=True)
            th1.start()
            for _ in range(150):
                if rt2.chat_busy():
                    break
                time.sleep(0.01)
            code, raw, _ = _http(port2, "POST", "/api/chat", headers=auth2,
                                 body={"text": "第二条"})
            check("并发对话 409", code == 409, f"{code} {raw[:80]}")
            _http(port2, "POST", "/api/stop", headers=auth2, body={})
            th1.join(timeout=5)
            check("首条对话被停止并返回流", result.get("first", (0, b""))[0] == 200)
        finally:
            if server2 is not None:
                server2.shutdown()
                server2.server_close()
            shutil.rmtree(tmp2, ignore_errors=True)

        try:
            web.create_server(rt, host="0.0.0.0", port=0)
            check("非回环地址被拒", False)
        except ValueError:
            check("非回环地址被拒", True)
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        try:
            rt.shutdown()
        except Exception:                          # noqa: BLE001
            pass
        shutil.rmtree(tmp, ignore_errors=True)


def test_web_sessions_persistence():
    print("\n== Web 会话持久化 / 切换 / 保留 50 个 / 配置保存保留 ==")
    tmp = tmpdir()
    try:
        from web_sessions import WebSessionStore
        store = WebSessionStore(tmp, max_sessions=3)
        t0 = time.time()
        for i in range(4):
            store.add_messages(
                "s%d" % i,
                [{"role": "user", "text": "会话 %d" % i},
                 {"role": "assistant", "text": "回复 %d" % i}],
                title_hint="会话 %d" % i,
                history=[{"role": "user", "content": "历史 %d" % i}],
                summary="摘要 %d" % i)
            time.sleep(0.01)
        names = [s["id"] for s in store.list_sessions()]
        check("会话库只保留最近 N 个", names == ["s3", "s2", "s1"], str(names))
        check("会话标题取首条用户消息",
              store.get_session("s3")["title"] == "会话 3")
        rec = store.get_session("s3")
        check("会话同时保存上下文与展示记录",
              rec["history"] == [{"role": "user", "content": "历史 3"}]
              and rec["summary"] == "摘要 3"
              and rec["messages"][1]["text"] == "回复 3")

        # 标题：纯图片消息
        store.add_messages("img-only",
                           [{"role": "user", "text": "",
                             "image": {"id": "abc"}}],
                           title_hint="图片消息")
        check("纯图片会话标题为图片消息",
              store.get_session("img-only")["title"] == "图片消息")
        check("时间戳为新值", rec["updated_at"] >= t0)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # —— 运行时 + 重启恢复 + 切换 + 配置保存保留 ——
    tmp = tmpdir()
    try:
        fac = FreshRuntimeFactory()
        rt = make_runtime(tmp, factory=fac)
        sid0 = rt.session_id
        list(rt.chat_events("第一句话"))
        detail = rt.session_detail()
        check("首轮对话写入会话库", detail["id"] == sid0
              and detail["title"] == "第一句话"
              and len(detail["messages"]) == 2
              and detail["messages"][0]["role"] == "user"
              and detail["messages"][1]["text"] == "你好呀",
              str(detail))
        check("规范化上下文已保存",
              fac.runners[0]._histories.get(sid0)
              and fac.runners[0]._histories[sid0][0]["role"] == "user")

        sid1 = rt.new_session()
        list(rt.chat_events("第二个会话"))
        check("新会话不删除旧会话",
              len(rt.sessions_payload()["sessions"]) == 2
              and rt.sessions_payload()["current_id"] == sid1)
        # 旧会话上下文还在，新会话上下文独立
        check("两个会话上下文相互隔离",
              fac.runners[0]._histories.get(sid0)
              and fac.runners[0]._histories.get(sid1)
              and len(fac.runners[0]._histories[sid0]) == 2
              and len(fac.runners[0]._histories[sid1]) == 2)

        # 模拟进程重启：同一 root 新建 runtime，当前会话与气泡/上下文恢复
        fac2 = FreshRuntimeFactory()
        rt2 = make_runtime(tmp, factory=fac2)
        check("重启后恢复上次当前会话", rt2.session_id == sid1)
        d2 = rt2.session_detail()
        check("重启后气泡记录恢复",
              d2["title"] == "第二个会话"
              and [m["text"] for m in d2["messages"]] == ["第二个会话", "你好呀"],
              str(d2))
        check("重启后模型上下文装回新 Runner",
              fac2.runners[0]._histories.get(sid1)
              and fac2.runners[0]._histories[sid1][0]["content"] == "第二个会话")

        # 切回旧会话：气泡 + 上下文都恢复，继续对话接在同一 session_id 上
        sw = rt2.switch_session(sid0)
        check("切换回旧会话返回旧气泡",
              sw["id"] == sid0 and sw["messages"][0]["text"] == "第一句话")
        check("切换后旧上下文装回 Runner",
              fac2.runners[0]._histories.get(sid0)
              and fac2.runners[0]._histories[sid0][0]["content"] == "第一句话")
        calls_before = len(fac2.runners[0].calls)
        list(rt2.chat_events("接着聊"))
        calls = fac2.runners[0].calls[calls_before:]
        check("切换后下一轮使用旧 session_id",
              calls and calls[-1]["session_id"] == sid0, str(calls[-1:]))
        check("切换后继续对话写入旧会话",
              rt2.session_detail(sid0)["messages"][-1]["text"] == "你好呀")

        # 保存配置：不换 session_id，新 Runner 也能接上旧上下文
        sid_before = rt2.session_id
        saved = rt2.save_config({"CC_CLOUD_MODEL": "model-preserve"})
        check("保存配置保留当前会话 ID", rt2.session_id == sid_before
              and "已保留" in saved.get("message", ""))
        new_runner = fac2.runners[-1]
        check("保存配置后新 Runner 接上旧上下文",
              new_runner._histories.get(sid_before)
              and new_runner._histories[sid_before][0]["content"] == "第一句话")
        check("保存配置后界面气泡还在",
              rt2.session_detail()["messages"][0]["text"] == "第一句话")

        # 删除当前会话：自动切到剩余最新会话（或新会话），并删掉上下文
        cur_before = rt2.session_id
        nxt = rt2.delete_session(cur_before)
        check("删除当前会话后切到其他会话",
              nxt["id"] != cur_before
              and rt2.session_id == nxt["id"]
              and not rt2._sessions.has_session(cur_before))
        check("删除会话后重装新当前上下文",
              nxt["id"] == sid1 and rt2.session_detail()["title"] == "第二个会话")

        # /new 命令：旧会话保留为历史，新会话为空
        old_sid = rt2.session_id
        evs = list(rt2.chat_events("/new"))
        done = evs[-1]
        check("/new 命令发出切换事件",
              done.get("session_switched") is True
              and done.get("session_id") == rt2.session_id
              and rt2.session_id != old_sid)
        check("/new 后旧会话仍在会话列表",
              any(s["id"] == old_sid for s in rt2.sessions_payload()["sessions"]))
        check("/new 后新会话为空",
              rt2.session_detail()["messages"] == [])

        # 忙碌时切换 / 删除被拒
        tmp2 = tmpdir()
        try:
            block = threading.Event()
            rt3 = make_runtime(tmp2, factory=RuntimeFactory(
                FakeRunner(block_event=block)))
            th = threading.Thread(target=lambda: list(rt3.chat_events("长任务")),
                                  daemon=True)
            th.start()
            for _ in range(150):
                if rt3.chat_busy():
                    break
                time.sleep(0.01)
            try:
                rt3.switch_session(rt3.session_id)
                check("忙碌时切换会话被拒", False)
            except web.BusyError:
                check("忙碌时切换会话被拒", True)
            try:
                rt3.delete_session(rt3.session_id)
                check("忙碌时删除会话被拒", False)
            except web.BusyError:
                check("忙碌时删除会话被拒", True)
            rt3.stop_chat()
            th.join(timeout=3)
        finally:
            shutil.rmtree(tmp2, ignore_errors=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_web_images():
    print("\n== Web 图片上传 / 视觉链路 / 历史回放 ==")
    tmp = tmpdir()
    server = None
    try:
        fac = FreshRuntimeFactory()
        rt = make_runtime(tmp, factory=fac)
        png_path = os.path.join(ROOT, "app", "web_ui", "assets", "tx.png")
        png = open(png_path, "rb").read()
        server, token = web.create_server(rt, host="127.0.0.1", port=0)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        auth = {"X-Bit-Token": token}

        # 上传：鉴权 / 非法内容 / 正常图片
        code, raw, _ = _http_raw(port, "POST", "/api/upload", payload=png,
                                 headers={"Content-Type": "image/png"})
        check("上传无令牌被拒", code == 401)
        code, raw, _ = _http_raw(port, "POST", "/api/upload",
                                 payload=b"not-an-image",
                                 headers=dict(auth, **{
                                     "Content-Type": "image/png"}))
        check("非图片内容被拒", code == 400, str(raw[:120]))
        headers = dict(auth, **{
            "Content-Type": "image/png",
            "X-File-Name": "my%20photo.png"})
        code, raw, _ = _http_raw(port, "POST", "/api/upload", payload=png,
                                 headers=headers)
        data = json.loads(raw.decode("utf-8"))
        img = data.get("image") or {}
        check("正常上传返回图片元数据", code == 200 and data.get("ok")
              and img.get("id") and img.get("mime") == "image/png"
              and img.get("name") == "my photo.png"
              and img.get("size") == len(png), str(data))
        aid = img.get("id")
        code, raw, hs = _http_raw(port, "GET", "/api/attachment/" + str(aid),
                                  headers=auth)
        check("附件可按令牌读回原图", code == 200 and raw == png
              and hs.get("Content-Type", "").startswith("image/png"))
        code, raw, _ = _http_raw(port, "GET", "/api/attachment/" + str(aid))
        check("附件无令牌被拒", code == 401)

        # 带图对话：模型提示里出现本机路径 + 图片标记，历史保留元数据
        code, raw, hs = _http(port, "POST", "/api/chat", headers=auth,
                              body={"text": "请看看这张图", "image_id": aid})
        lines = [json.loads(x) for x in raw.decode("utf-8").splitlines()
                 if x.strip()]
        check("带图对话返回流式结果", code == 200
              and "application/x-ndjson" in hs.get("Content-Type", "")
              and lines[0]["type"] == "start"
              and lines[-1]["type"] == "done", str(lines))
        call = fac.runners[0].calls[-1]
        check("模型提示含图片标记与本机路径",
              "[用户在聊天里发来一张图片，已存到本机：" in call["prompt"]
              and call["prompt"].find(os.path.join("data", "web_uploads")) >= 0
              and "请看看这张图" in call["prompt"], str(call.get("prompt"))[:200])
        detail = rt.session_detail()
        u = detail["messages"][0]
        check("历史记录保存用户原话与图片元数据",
              u.get("text") == "请看看这张图"
              and (u.get("image") or {}).get("id") == aid
              and detail["title"] == "请看看这张图", str(u))
        check("带图会话上下文进入模型历史",
              fac.runners[0]._histories.get(rt.session_id)
              and "[用户在聊天里发来一张图片" in
              fac.runners[0]._histories[rt.session_id][0]["content"])

        # 纯图片消息：允许空文字；新会话标题为「图片消息」
        rt.new_session()
        headers2 = dict(auth, **{"Content-Type": "image/png",
                                 "X-File-Name": "only.png"})
        code, raw, _ = _http_raw(port, "POST", "/api/upload", payload=png,
                                 headers=headers2)
        aid2 = json.loads(raw.decode("utf-8"))["image"]["id"]
        code, raw, _ = _http(port, "POST", "/api/chat", headers=auth,
                             body={"text": "", "image_id": aid2})
        lines = [json.loads(x) for x in raw.decode("utf-8").splitlines()
                 if x.strip()]
        check("纯图片消息可发送", code == 200 and lines[-1]["type"] == "done")
        d_img = rt.session_detail()
        check("纯图片会话标题为图片消息",
              d_img["title"] == "图片消息"
              and d_img["messages"][0].get("text") == ""
              and (d_img["messages"][0].get("image") or {}).get("id") == aid2,
              str(d_img))

        # 图片归属当前会话：切换会话后旧图片不能再发给新会话
        rt.new_session()
        code, raw, _ = _http(port, "POST", "/api/chat", headers=auth,
                             body={"text": "旧图", "image_id": aid2})
        data = json.loads(raw.decode("utf-8"))
        check("其他会话的图片被拒发", code == 400
              and "其他会话" in data.get("error", ""), str(data))

        # 无视觉能力时拒绝上传
        vs = rt._edge.vision_service
        rt._edge.vision_service = None
        try:
            try:
                rt.upload_image(png, "x.png")
                check("视觉关闭时拒绝上传", False)
            except web.ImageError as e:
                check("视觉关闭时拒绝上传", "未启用" in str(e))
        finally:
            rt._edge.vision_service = vs
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        shutil.rmtree(tmp, ignore_errors=True)


def test_session_http_api_and_cleanup():
    print("\n== 会话 HTTP 接口 / 删除清理附件 ==")
    tmp = tmpdir()
    server = None
    try:
        rt = make_runtime(tmp, factory=FreshRuntimeFactory())
        server, token = web.create_server(rt, host="127.0.0.1", port=0)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        auth = {"X-Bit-Token": token}

        code, raw, _ = _http(port, "POST", "/api/chat", headers=auth,
                             body={"text": "会话甲"})
        sid_a = rt.session_id
        code, raw, _ = _http(port, "GET", "/api/sessions", headers=auth)
        data = json.loads(raw.decode("utf-8"))
        check("GET /api/sessions 返回当前会话和列表", code == 200
              and data["current_id"] == sid_a
              and len(data["sessions"]) == 1
              and data["sessions"][0]["title"] == "会话甲", str(data))
        code, raw, _ = _http(port, "POST", "/api/session/new", headers=auth,
                             body={})
        sid_b = json.loads(raw.decode("utf-8"))["session_id"]
        _http(port, "POST", "/api/chat", headers=auth, body={"text": "会话乙"})
        code, raw, _ = _http(port, "GET", "/api/session/detail?session_id=" +
                             sid_a, headers=auth)
        d = json.loads(raw.decode("utf-8"))["session"]
        check("GET /api/session/detail 按 id 返回历史", code == 200
              and d["id"] == sid_a and d["title"] == "会话甲"
              and d["messages"][0]["text"] == "会话甲")
        code, raw, _ = _http(port, "POST", "/api/session/switch", headers=auth,
                             body={"session_id": sid_a})
        d = json.loads(raw.decode("utf-8"))["session"]
        check("POST /api/session/switch 切换成功", code == 200
              and rt.session_id == sid_a and d["title"] == "会话甲")
        code, raw, _ = _http(port, "POST", "/api/session/switch", headers=auth,
                             body={"session_id": "web-does-not-exist"})
        check("切换到不存在会话返回 404", code == 404)
        code, raw, _ = _http(port, "POST", "/api/session/delete", headers=auth,
                             body={"session_id": sid_a})
        data = json.loads(raw.decode("utf-8"))
        check("POST /api/session/delete 删除并切到剩余会话", code == 200
              and data.get("ok") and rt.session_id == sid_b
              and data["session"]["id"] == sid_b)
        check("删除后会话列表只剩另一个",
              [s["id"] for s in rt.sessions_payload()["sessions"]] == [sid_b])

        # 删除带图片的会话：附件从磁盘与数据库一起清掉
        png = open(os.path.join(ROOT, "app", "web_ui", "assets", "tx.png"),
                   "rb").read()
        code, raw, _ = _http_raw(port, "POST", "/api/upload", payload=png,
                                 headers=dict(auth, **{
                                     "Content-Type": "image/png"}))
        aid = json.loads(raw.decode("utf-8"))["image"]["id"]
        _http(port, "POST", "/api/chat", headers=auth,
              body={"text": "带图", "image_id": aid})
        meta, path = rt.get_attachment(aid)
        check("上传文件落在 data/web_uploads",
              os.path.isfile(path) and "web_uploads" in path)
        code, raw, _ = _http(port, "POST", "/api/session/delete", headers=auth,
                             body={"session_id": sid_b})
        check("删除会话后附件一并清理",
              code == 200 and rt.get_attachment(aid) is None
              and not os.path.isfile(path))
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        shutil.rmtree(tmp, ignore_errors=True)


def test_real_edge_integration():
    print("\n== 与真实 EdgeApp 装配集成（不联网） ==")
    tmp = tmpdir()
    try:
        env_path = os.path.join(tmp, ".env")
        write_env(env_path, base_env())
        rt = web.WebRuntime(root=tmp, env_path=env_path, environ={})
        st = rt.status()
        check("真实装配默认激活云端档案",
              st["model"]["id"] == "cloud"
              and st["model"]["harness"] == "openai"
              and st["model"]["model"] == "model-a"
              and st["model"]["api_key_set"] is True,
              str(st.get("model")))
        check("模型档案已由 .env 种子落盘",
              os.path.isfile(os.path.join(tmp, "data", "agent_models.json")))
        res = rt.save_config({
            "CC_CLOUD_MODEL": "model-m2",
            "CC_CLOUD_NUM_CTX": "65536",
            "CC_VISION_PROVIDER": "cloud",
        })
        check("真实装配保存后重建为 m2 / 65536",
              res["ok"] and res["status"]["model"]["model"] == "model-m2"
              and res["status"]["model"]["num_ctx"] == 65536,
              str(res.get("status", {}).get("model")))
        mfile = json.load(open(os.path.join(tmp, "data", "agent_models.json"),
                               encoding="utf-8"))
        check("真实模型档案同步 cloud",
              mfile["active"] == "cloud"
              and mfile["profiles"]["cloud"]["model"] == "model-m2"
              and mfile["profiles"]["cloud"]["num_ctx"] == 65536)
        vfile = json.load(open(os.path.join(tmp, "data", "agent_vision.json"),
                               encoding="utf-8"))
        check("真实视觉档案同步 cloud",
              vfile["active"] == "cloud"
              and vfile["profiles"]["cloud"]["api_key_env"] == "CC_VISION_API_KEY")
        check("保存后状态视觉后端已切 cloud",
              res["status"]["vision"]["provider"] == "cloud")
        check("视觉允许目录包含 Web 上传目录",
              any("web_uploads" in os.path.basename(d.rstrip("/\\"))
                  for d in (rt._edge.vision_service.allowed_dirs or [])))

        # 真实 EdgeAgentRunner：持久化上下文能装回新进程的共享历史表
        sid = rt.session_id
        hist = [{"role": "user", "content": "持久化问题"},
                {"role": "assistant", "content": "持久化回答"}]
        rt._sessions.add_messages(sid, [{"role": "user", "text": "持久化"}],
                                  history=hist, summary="持久化摘要")
        rt2 = web.WebRuntime(root=tmp, env_path=env_path, environ={})
        got, summ = rt2._edge.runner.session_snapshot(sid)
        check("真实 Runner 重启后恢复历史/摘要",
              got == hist and summ == "持久化摘要", f"{got!r} {summ!r}")
        rt2.shutdown()
        rt.shutdown()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_empty_env_defaults_cloud():
    print("\n== 无 .env 时 Web 默认云优先 ==")
    tmp = tmpdir()
    try:
        env_path = os.path.join(tmp, ".env")
        rt = web.WebRuntime(root=tmp, env_path=env_path, environ={})
        st = rt.status()
        check("无 .env 默认激活云端档案",
              st["model"]["id"] == "cloud"
              and st["model"]["harness"] == "openai",
              str(st.get("model")))
        cfg = web_config.config_view(tmp, rt._env)
        h = [f["value"] for s in cfg["sections"]
             for f in s["fields"] if f["key"] == "CC_HARNESS"]
        check("配置向导显示云端默认", h == ["openai"], str(h))
        dc = [f["value"] for s in cfg["sections"]
              for f in s["fields"] if f["key"] == "CC_DEVICE_CONTROL"]
        check("设备控制开关默认关闭", dc == ["0"], str(dc))
        check("新装状态工具不含 device_control",
              "device_control" not in st["tools"]
              and "remember" in st["tools"], str(st["tools"]))
        inner = rt._edge.runner._build_inner(
            rt._edge.model_manager.current())
        prompt = inner._system_prompt_for(False)
        check("新装系统提示词不含具体设备名/device_control",
              not any(x in prompt for x in ("P4", "曼波", "平衡小车",
                                            "ESP32", "device_control")))
        check("无 .env 不主动写磁盘", not os.path.exists(env_path))
        rt.shutdown()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    test_config_io()
    test_validation()
    test_runtime_chat()
    test_runtime_config_and_bridge()
    test_bridge_host()
    test_http()
    test_web_sessions_persistence()
    test_web_images()
    test_session_http_api_and_cleanup()
    test_empty_env_defaults_cloud()
    test_real_edge_integration()
    print()
    if FAIL:
        print(f"❌ 失败 {len(FAIL)} 项：")
        for f in FAIL:
            print("  -", f)
        return 1
    print("✅ Web 控制台离线单测全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
