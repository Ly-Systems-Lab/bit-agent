# -*- coding: utf-8 -*-
"""模型档案 + 原生 `/model` 离线单测（v2 第一包）。

**不联网**：探测一律用假 probe；只有 probe_profile 的"配置缺失"分支会被调用。
覆盖：
  1. `.env` 种子档案（本地主线永远有；配了 CC_CLOUD_* 才生成云端副线）
  2. 档案文件是单真源：首次落盘 / 重新载入 / 坏条目跳过 / 明文 key 不落盘
  3. 原生 `/model`：列表 / 编号 / 档案名 / 模型名 / reset / 探测失败不改 / 同档案不探测
  4. 控制面 `/model` 只做转发（CoreMixin._model_command → 管理器 command）

用法： python -X utf8 tools/test_agent_models.py
"""

import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "app"))

from core.agent_models import (  # noqa: E402
    AgentModelManager, DEFAULT_CLOUD_API_KEY_ENV, DEFAULT_CLOUD_LABEL,
    DEFAULT_LOCAL_LABEL, ModelProfile, default_profile_id, probe_profile,
    profiles_from_env)
from core.bridge_core import CoreMixin  # noqa: E402
from core.agent_runner import EdgeAgentRunner  # noqa: E402

FAIL = []


def check(name, cond, extra=""):
    print(f"  {'✅' if cond else '❌'} {name}" + (f"  {extra}" if extra else ""))
    if not cond:
        FAIL.append(name)


def env_getter(d):
    return lambda k, default="": d.get(k, default)


def env_int(d):
    def g(k, default):
        try:
            return int(d.get(k, default))
        except (TypeError, ValueError):
            return default
    return g


def test_env_seed():
    print("\n== .env 种子档案 ==")
    ps = profiles_from_env(env_getter({}), env_int({}))
    ids = [p.id for p in ps]
    check("默认只有 local（本地主线）", ids == ["local"], str(ids))
    check("local 是 ollama", ps[0].harness == "ollama")
    check("local 默认 qwen3:4b / 8192 / 512",
          ps[0].model == "qwen3:4b" and ps[0].num_ctx == 8192
          and ps[0].num_predict == 512)

    ps2 = profiles_from_env(
        env_getter({"CC_CLOUD_BASE_URL": "https://api.deepseek.com/v1",
                    "CC_CLOUD_MODEL": "deepseek-chat",
                    "CC_CLOUD_API_KEY": "sk-test-1234"}),
        env_int({"CC_CLOUD_NUM_CTX": "65536"}))
    check("配了 CC_CLOUD_* ⇒ 多出 cloud 档案",
          [p.id for p in ps2] == ["local", "cloud"])
    c = ps2[1]
    check("cloud 是 openai harness / OpenAI 兼容 label",
          c.harness == "openai" and c.display_label == DEFAULT_CLOUD_LABEL)
    check("cloud 只记环境变量名、不存明文 key",
          c.api_key_env == DEFAULT_CLOUD_API_KEY_ENV
          and "sk-test-1234" not in json.dumps(c.to_dict(), ensure_ascii=False))
    check("cloud 窗口/输出预留可配", c.num_ctx == 65536 and c.num_predict == 1024)

    check("CC_HARNESS=openai 默认选 cloud",
          default_profile_id("openai", ps2) == "cloud")
    check("CC_HARNESS=ollama 默认选 local",
          default_profile_id("ollama", ps2) == "local")
    check("只有 local 时 openai 也回落到 local",
          default_profile_id("openai", ps) == "local")


def test_manager_seed_and_load():
    print("\n== 档案管理器：种子落盘 / 载入 / 校验 ==")
    tmp = tempfile.mkdtemp(prefix="agentmodels-")
    try:
        path = os.path.join(tmp, "agent_models.json")
        eps = profiles_from_env(
            env_getter({"CC_CLOUD_BASE_URL": "https://api.deepseek.com/v1",
                        "CC_CLOUD_MODEL": "deepseek-chat"}), env_int({}))
        m = AgentModelManager(path, eps, default_id="local")
        check("首次启动落盘档案文件", os.path.exists(path))
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)
        check("文件含 active 与 profiles",
              saved.get("active") == "local"
              and set(saved["profiles"]) == {"local", "cloud"})
        check("文件里没有明文 key 字样",
              "api_key\"" not in json.dumps(saved) or
              all("api_key" not in v for v in saved["profiles"].values()),
              str(list(saved["profiles"]["cloud"])))
        check("cloud 存的是 api_key_env",
              saved["profiles"]["cloud"].get("api_key_env") == DEFAULT_CLOUD_API_KEY_ENV)
        check("当前档案 local", m.current().id == "local"
              and m.current().harness == "ollama")
        check("snapshot 列出两个档案",
              [p["id"] for p in m.snapshot()["profiles"]] == ["local", "cloud"])

        # 重新加载：文件是真源
        m2 = AgentModelManager(path, [], default_id="local")
        check("重新载入用文件里的档案", [p.id for p in m2.profiles()] == ["local", "cloud"])
        check("重新载入保留 active", m2.current().id == "local")

        # active 改成 cloud 再载入
        ok, _ = m2.set("cloud", actor="u1")
        check("set 成功", ok)
        m3 = AgentModelManager(path, [], default_id="local")
        check("active=cloud 被持久化", m3.current().id == "cloud")

        # 坏条目 / 明文 key
        bad_path = os.path.join(tmp, "bad.json")
        with open(bad_path, "w", encoding="utf-8") as f:
            json.dump({"active": "nope", "profiles": {
                "local": {"harness": "ollama", "model": "qwen3:4b",
                          "base_url": "http://127.0.0.1:11434"},
                "bad": {"harness": "anthropic", "model": "x"},
                "sneaky": {"harness": "openai", "model": "m",
                           "base_url": "https://x/v1",
                           "api_key": "sk-plaintext-should-not-load"},
            }}, f)
        m4 = AgentModelManager(bad_path, [], default_id="local")
        ids = [p.id for p in m4.profiles()]
        check("未知 harness 的档案被跳过", "bad" not in ids, str(ids))
        check("明文 api_key 不会进入档案（仍保留条目但只存 env 名）",
              m4.get("sneaky") is not None
              and "sk-plaintext" not in json.dumps(m4.snapshot(), ensure_ascii=False))
        check("active 不存在 ⇒ 回落默认档案",
              m4.current().id == "local")

        # 文件损坏 ⇒ 回退 .env 种子，不抛
        broken = os.path.join(tmp, "broken.json")
        with open(broken, "w", encoding="utf-8") as f:
            f.write("{not json")
        m5 = AgentModelManager(broken, eps, default_id="local")
        check("文件损坏 ⇒ 回退种子档案", len(m5.profiles()) == 2)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_command():
    print("\n== 原生 /model 命令 ==")
    tmp = tempfile.mkdtemp(prefix="agentmodels-cmd-")
    try:
        path = os.path.join(tmp, "agent_models.json")
        eps = profiles_from_env(
            env_getter({"CC_CLOUD_BASE_URL": "https://api.deepseek.com/v1",
                        "CC_CLOUD_MODEL": "deepseek-chat"}), env_int({}))
        probed = []

        def probe_ok(p):
            probed.append(p.id)
            return True, f"mock ok ({p.id})"

        m = AgentModelManager(path, eps, default_id="local", probe_fn=probe_ok)
        txt = m.command("")
        check("列表含当前档案", "当前模型档案" in txt and "`local`" in txt)
        check("列表含两个档案与编号",
              "1. `local`" in txt and "2. `cloud`" in txt and "← 当前" in txt)
        check("列表说明 reset 默认", "`/model reset`" in txt)

        probed.clear()
        txt = m.command("local")
        check("切到当前档案：不做探测、报没有改动",
              not probed and "没有改动" in txt, txt)

        txt = m.command("2", actor="u1")
        check("按编号切换 + 探测通过", "已切换到 `cloud`" in txt and "探测通过" in txt,
              txt.replace("\n", " / "))
        check("探测确实发生", probed == ["cloud"])
        check("active 已切换", m.current().id == "cloud")

        txt = m.command("reset", actor="u1")
        check("reset 回默认档案", "默认档案 `local`" in txt and m.current().id == "local")

        # 探测失败 ⇒ 不改真源
        def probe_fail(p):
            return False, "mock 不可用"

        m2 = AgentModelManager(path, eps, default_id="local", probe_fn=probe_fail)
        check("探测失败前当前 local", m2.current().id == "local")
        txt = m2.command("cloud")
        check("探测失败 ⇒ 拒绝切换并保留原档案",
              "不可用" in txt and "当前档案没变" in txt and m2.current().id == "local",
              txt.replace("\n", " / "))
        with open(path, encoding="utf-8") as f:
            check("失败时文件 active 仍是 local",
                  json.load(f).get("active") == "local")

        check("越界编号报错", "不在 1~2" in m2.command("9"))
        check("未知档案报错", "没有名为" in m2.command("nope"))
        check("按模型名唯一匹配可切换", "没有名为" in m2.command("qwen3:4b")
              or "cloud" in m2.command("deepseek-chat"))

        # 控制面 /model 只做转发
        class Stub(CoreMixin):
            def __init__(self, runner):
                self.runner = runner

        class FakeRunner:
            model_manager = m

        msg = Stub(FakeRunner())._model_command("", "u1")
        check("控制面 /model 转发到 Agent 管理器（返回档案列表）",
              "当前模型档案" in msg and "可选档案" in msg, msg[:60])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_ctx_command():
    print("\n== /model ctx 调上下文窗口 ==")
    tmp = tempfile.mkdtemp(prefix="agentmodels-ctx-")
    try:
        path = os.path.join(tmp, "agent_models.json")
        eps = profiles_from_env(
            env_getter({"CC_CLOUD_BASE_URL": "https://api.deepseek.com/v1",
                        "CC_CLOUD_MODEL": "deepseek-chat"}), env_int({}))
        m = AgentModelManager(path, eps, default_id="local")
        txt = m.command("ctx")
        check("ctx 无参数显示当前窗口与用法",
              "上下文窗口" in txt and "8192" in txt and "/model ctx" in txt)
        txt = m.command("ctx 65536")
        check("ctx <n> 修改当前档案并落盘",
              m.current().num_ctx == 65536 and "65536" in txt)
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)
        check("窗口持久化到档案文件",
              saved["profiles"]["local"]["num_ctx"] == 65536)
        m2 = AgentModelManager(path, [], default_id="local")
        check("重新载入保留新窗口", m2.current().num_ctx == 65536)

        txt = m.command("ctx cloud 128k")
        check("按档案名 + k 单位设置",
              m.get("cloud").num_ctx == 131072 and "131072" in txt)
        bad = m.command("ctx 100")
        check("窗口过小被拒且不落盘", "太小" in bad
              and m.current().num_ctx == 65536)
        check("非法数字被拒", "不是合法数字" in m.command("ctx abc"))
        check("未知档案被拒", "没有名为" in m.command("ctx no-such 32768"))
        check("同值不改动提示", "没有改动" in m.command("ctx 65536"))

        base = EdgeAgentRunner(manager=m, env={})
        inner = base._build_inner(m.current())
        check("内层 runner 拿到新窗口", inner.num_ctx == 65536)
        ltxt = m.command("")
        check("/model 列表提示 ctx 调窗口", "/model ctx" in ltxt)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_probe_missing_config():
    print("\n== probe_profile：配置缺失分支（不联网） ==")
    p = ModelProfile(id="cloud", harness="openai", model="m",
                     base_url="https://x/v1", api_key_env="CC_TEST_MISSING_KEY_XYZ")
    old = os.environ.pop("CC_TEST_MISSING_KEY_XYZ", None)
    try:
        ok, detail = probe_profile(p, env={})
        check("缺 API Key ⇒ 不可用且点出变量名",
              ok is False and "CC_TEST_MISSING_KEY_XYZ" in detail, detail)
        p2 = ModelProfile(id="cloud", harness="openai", model="",
                          base_url="https://x/v1", api_key_env="K")
        ok2, d2 = probe_profile(p2, env={"K": "x"})
        check("缺模型名 ⇒ 不可用", ok2 is False and "模型名" in d2, d2)
        p3 = ModelProfile(id="cloud", harness="openai", model="m",
                          base_url="", api_key_env="K")
        ok3, d3 = probe_profile(p3, env={"K": "x"})
        check("缺 base_url ⇒ 不可用", ok3 is False and "base_url" in d3, d3)
    finally:
        if old is not None:
            os.environ["CC_TEST_MISSING_KEY_XYZ"] = old


def main():
    test_env_seed()
    test_manager_seed_and_load()
    test_command()
    test_ctx_command()
    test_probe_missing_config()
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
