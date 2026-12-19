# -*- coding: utf-8 -*-
"""EdgeAgentRunner（v2 档案路由 Runner）离线单测：**不联网、不连 broker**。

覆盖：
  1. 按当前模型档案路由到本地 / 云端 harness（同一 clone、共享会话历史）
  2. `/model` 切换档案后，下一个 clone / 下一轮 run 即生效
  3. `name / label / live_model / caps` 跟着活跃档案变
  4. 控制面 `/model` 转发到 Agent 层管理器
  5. `/stop`（kill_current）能打断正在跑的调用；排队期间收到的 stop 也生效
  6. 云端缺 API Key 时的错误可读（不抛穿）

用法： python -X utf8 tools/test_agent_runner.py
"""

import os
import shutil
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "app"))

import core.agent_runner as ar  # noqa: E402
from core.agent_models import (  # noqa: E402
    AgentModelManager, ModelProfile, profiles_from_env)
from core.agent_runner import EdgeAgentRunner  # noqa: E402
from core.bridge_core import CoreMixin  # noqa: E402
from core.harness_ollama import OllamaRunner  # noqa: E402

FAIL = []


def check(name, cond, extra=""):
    print(f"  {'✅' if cond else '❌'} {name}" + (f"  {extra}" if extra else ""))
    if not cond:
        FAIL.append(name)


def make_manager(tmp, probe_ok=True, cloud_key_env="CC_CLOUD_API_KEY"):
    path = os.path.join(tmp, "agent_models.json")
    profiles = [
        ModelProfile(id="local", harness="ollama", label="本地 AI (Ollama)",
                     model="qwen3:4b", base_url="http://127.0.0.1:11434",
                     num_ctx=8192, num_predict=512),
        ModelProfile(id="cloud", harness="openai", label="云端 AI (OpenAI 兼容)",
                     model="deepseek-chat", base_url="https://api.deepseek.com/v1",
                     api_key_env=cloud_key_env, num_ctx=32768, num_predict=1024),
    ]
    probe_fn = (lambda p: (True, f"mock ok ({p.id})")) if probe_ok else \
        (lambda p: (False, "mock 不可用"))
    return AgentModelManager(path, profiles, default_id="local",
                             probe_fn=probe_fn)


class FakeBlockConn:
    def __init__(self):
        self.closed = threading.Event()
        self.sock = None

    def connect(self):
        pass

    def request(self, *a, **k):
        pass

    def getresponse(self):
        self.closed.wait(timeout=10)
        raise OSError("connection closed by abort")

    def read(self):
        return b""

    def close(self):
        self.closed.set()


def test_routing_and_switch():
    print("\n== 按档案路由：本地 / 云端 / 切换下一轮生效 ==")
    tmp = tempfile.mkdtemp(prefix="agentrunner-")
    saved = (ar.OllamaRunner, ar.OpenAiRunner)
    created = []

    class FakeInner:
        def __init__(self, harness, **kw):
            self.harness = harness
            self.kw = kw
            self.kill_status = "idle"
            self._stopped = False

        def run(self, prompt, session_id, cwd, on_progress=None, extra_env=None):
            created.append({"harness": self.harness, "prompt": prompt,
                            "session_id": session_id, "kw": self.kw})
            return {"ok": True, "text": f"{self.harness}:{self.kw.get('model')}",
                    "session_id": session_id or "edge-test",
                    "is_error": False, "subtype": "success", "denials": [],
                    "usage_footer": "", "timed_out": False, "stopped": False,
                    "rc": 0, "duration": 0.0, "tools": 0, "events": 1,
                    "raw_path": None, "stream_failed": False}

        def kill_current(self):
            self.kill_status = "killed"
            return True

        def clear_stop(self):
            self._stopped = False

    try:
        ar.OllamaRunner = lambda **kw: FakeInner("ollama", **kw)
        ar.OpenAiRunner = lambda **kw: FakeInner("openai", **kw)
        mgr = make_manager(tmp)
        base = EdgeAgentRunner(manager=mgr, mqtt_host="127.0.0.1", mqtt_port=1883,
                               mqtt_ack_timeout=30, timeout=600,
                               mqtt_user="agent", mqtt_password="pw-test",
                               mqtt_ca="/certs/ca.crt",
                               mqtt_cert="/certs/client.crt",
                               mqtt_key="/certs/client.key",
                               env={"CC_CLOUD_API_KEY": "sk-env-key"})
        check("初始 name/label/live_model 跟本地档案",
              base.name == "ollama" and base.label == "本地 AI (Ollama)"
              and base.live_model() == "qwen3:4b")
        check("caps 跟活跃 harness（fail-closed）",
              base.caps(".").name == "ollama" and base.caps(".").contract_ok is False)

        r1 = base.clone()
        res = r1.run("你好", "sid-1", ".")
        check("本地档案路由到 OllamaRunner",
              res["text"] == "ollama:qwen3:4b", res["text"])
        k1 = created[-1]["kw"]
        check("本地参数来自档案",
              k1.get("base_url") == "http://127.0.0.1:11434"
              and k1.get("num_ctx") == 8192 and k1.get("num_predict") == 512)
        check("session_id 原样传给内层", created[-1]["session_id"] == "sid-1")
        check("MQTT 账号/TLS 配置透传到内层与 clone",
              k1.get("mqtt_user") == "agent"
              and k1.get("mqtt_password") == "pw-test"
              and k1.get("mqtt_ca") == "/certs/ca.crt"
              and k1.get("mqtt_cert") == "/certs/client.crt"
              and k1.get("mqtt_key") == "/certs/client.key"
              and base.clone().mqtt_user == "agent"
              and base.clone().mqtt_ca == "/certs/ca.crt")

        ok, _ = mgr.set("cloud", actor="u1")
        check("切到 cloud 档案", ok)
        check("name/label/live_model 跟着变",
              base.name == "openai" and base.label == "云端 AI (OpenAI 兼容)"
              and base.live_model() == "deepseek-chat")
        check("caps 也变成 openai", base.caps(".").name == "openai")

        r2 = base.clone()
        res2 = r2.run("继续聊", "sid-1", ".")
        check("云端档案路由到 OpenAiRunner（同一 clone 下一条就生效）",
              res2["text"] == "openai:deepseek-chat", res2["text"])
        k2 = created[-1]["kw"]
        check("云端参数来自档案 + 解析 api_key_env",
              k2.get("base_url") == "https://api.deepseek.com/v1"
              and k2.get("api_key") == "sk-env-key"
              and k2.get("api_key_env_name") == "CC_CLOUD_API_KEY"
              and k2.get("num_ctx") == 32768 and k2.get("num_predict") == 1024,
              str({k: k2.get(k) for k in ("api_key", "num_ctx", "num_predict")}))
        check("本地与云端共用同一份会话历史（shared 相同）",
              k1.get("shared") is k2.get("shared") and k2.get("shared") is not None)
        check("切换档案后同一会话 id 继续",
              created[-1]["session_id"] == "sid-1")

        mgr.reset(actor="u1")
        r3 = base.clone()
        res3 = r3.run("回来了", "sid-1", ".")
        check("reset 后回到本地", res3["text"] == "ollama:qwen3:4b", res3["text"])
    finally:
        ar.OllamaRunner, ar.OpenAiRunner = saved
        shutil.rmtree(tmp, ignore_errors=True)


def test_bridge_model_forwarding():
    print("\n== 控制面 /model 转发到 Agent 管理器 ==")
    tmp = tempfile.mkdtemp(prefix="agentrunner-cmd-")
    try:
        mgr = make_manager(tmp)
        base = EdgeAgentRunner(manager=mgr, env={})

        class Stub(CoreMixin):
            def __init__(self, runner):
                self.runner = runner

        st = Stub(base)
        txt = st._model_command("", "u1")
        check("列表来自 Agent 档案", "当前模型档案" in txt and "`local`" in txt)
        txt2 = st._model_command("cloud", "u1")
        check("切换走 Agent 管理器并生效",
              "已切换到 `cloud`" in txt2 and mgr.current_id() == "cloud",
              txt2.replace("\n", " / "))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_stop_forwarding():
    print("\n== /stop 转给在途内层 runner ==")
    tmp = tempfile.mkdtemp(prefix="agentrunner-stop-")
    saved = ar.OllamaRunner

    class BlockingOllama(OllamaRunner):
        def _new_conn(self):
            return FakeBlockConn(), "/api/chat"

    class NeverConnOllama(OllamaRunner):
        def _new_conn(self):
            raise AssertionError("排队期间已被 /stop，不应再发起连接")

    try:
        mgr = make_manager(tmp)
        ar.OllamaRunner = BlockingOllama
        base = EdgeAgentRunner(manager=mgr, timeout=30, env={})
        r = base.clone()
        box = {}

        def _go():
            box["res"] = r.run("长生成", None, ".")

        th = threading.Thread(target=_go)
        th.start()
        time.sleep(0.3)
        killed = r.kill_current()
        th.join(timeout=3)
        res = box.get("res") or {}
        check("kill_current 报告在跑", killed is True)
        check("在途调用被中止", res.get("stopped") is True
              and res.get("is_error") is False, str(res.get("text")))
        check("kill_status=killed", r.kill_status == "killed", r.kill_status)

        # 排队期间的 /stop：run 一开跑就收口，不发起连接
        ar.OllamaRunner = NeverConnOllama
        r2 = base.clone()
        r2.kill_current()                 # 还没 run 就收到 /stop
        res2 = r2.run("排队中的消息", None, ".")
        check("排队期间的 stop 生效（stopped，不连网）",
              res2.get("stopped") is True and res2.get("is_error") is False,
              str(res2.get("text")))
    finally:
        ar.OllamaRunner = saved
        shutil.rmtree(tmp, ignore_errors=True)


def test_missing_cloud_key():
    print("\n== 云端档案缺 API Key：错误可读、不抛穿 ==")
    tmp = tempfile.mkdtemp(prefix="agentrunner-key-")
    try:
        env_name = "CC_TEST_MISSING_KEY_AGENT_RUNNER"
        os.environ.pop(env_name, None)
        mgr = make_manager(tmp, cloud_key_env=env_name)
        mgr.set("cloud", actor="u1")
        base = EdgeAgentRunner(manager=mgr, env={})
        res = base.clone().run("你好", None, ".")
        check("is_error 且点出缺少 API Key",
              res["is_error"] is True and "缺少 API Key" in res["text"]
              and env_name in res["text"], res["text"])
        check("没有把内层异常抛穿", isinstance(res, dict) and res["ok"] is False)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    test_routing_and_switch()
    test_bridge_model_forwarding()
    test_stop_forwarding()
    test_missing_cloud_key()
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
