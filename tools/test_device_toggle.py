# -*- coding: utf-8 -*-
"""设备控制开关 / 动态提示词 离线测试（新用户默认关闭 + 旧配置自动迁移）。

覆盖：
  1. device_control_enabled：新配置默认关；显式 0/1；旧配置已填 MQTT 地址/端口/凭据自动开启
  2. build_edge_agent 装配：默认关闭时工具集/系统提示词/工具 schema 不含任何设备名；
     已启用时保留原有三台参考设备工具与提示词
  3. 关闭时设备护栏不触发、device_control 调用被代码拒绝、截断报错不出现「设备」
  4. Web 配置视图：CC_DEVICE_CONTROL 字段默认 0；旧配置迁移显示为 1

用法： python -X utf8 tools/test_device_toggle.py
"""

import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app"))

import web_config  # noqa: E402
from core.edge_app import build_edge_agent  # noqa: E402
from core.harness_edge import (  # noqa: E402
    REMEMBER_TOOL, build_hard_rules, device_control_enabled)
from core.harness_ollama import OllamaRunner  # noqa: E402

FAIL = []
FORBIDDEN_DEVICE_NAMES = ("P4", "曼波", "平衡小车", "ESP32", "device_control")


def check(name, cond, extra=""):
    print(f"  {'✅' if cond else '❌'} {name}" + (f"  {extra}" if extra else ""))
    if not cond:
        FAIL.append(name)


def getters(env):
    def get(key, default=""):
        v = os.environ.get(key)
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


def make_agent(tmp, env):
    get, gi, gb = getters(env)
    return build_edge_agent(get, gi, gb, env=env, root=tmp)


FRESH_ENV = {
    "CC_HARNESS": "openai",
    "CC_CLOUD_BASE_URL": "https://api.example.com/v1",
    "CC_CLOUD_MODEL": "mock-model",
    "CC_CLOUD_API_KEY": "sk-test-only",
    "CC_AGENT_MODELS_FILE": "",
    "CC_PERSONA_FILE": "",
    "CC_MEMORY_FILE": "",
}

LEGACY_ENV = dict(FRESH_ENV, **{
    "CC_MQTT_HOST": "10.0.0.9",
    "CC_MQTT_PORT": "1884",
    "CC_MQTT_USER": "agent",
    "CC_MQTT_PASSWORD": "pw-test",
})


def test_enabled_flag():
    print("\n== device_control_enabled：默认关闭 / 显式开关 / 旧配置迁移 ==")
    saved = {k: os.environ.pop(k, None) for k in (
        "CC_DEVICE_CONTROL", "CC_MQTT_HOST", "CC_MQTT_PORT", "CC_MQTT_USER",
        "CC_MQTT_PASSWORD", "CC_MQTT_CA", "CC_MQTT_CERT", "CC_MQTT_KEY")}
    try:
        check("空配置默认关闭", device_control_enabled({}) is False)
        check("只有 Web 默认值（127.0.0.1:1883 + 空账号）默认关闭",
              device_control_enabled({
                  "CC_MQTT_HOST": "127.0.0.1",
                  "CC_MQTT_PORT": "1883",
                  "CC_MQTT_USER": "",
                  "CC_MQTT_PASSWORD": "",
              }) is False)
        check("旧配置填了非默认 broker 地址 ⇒ 自动开启",
              device_control_enabled({"CC_MQTT_HOST": "10.0.0.9"}) is True)
        check("旧配置填了非默认端口 ⇒ 自动开启",
              device_control_enabled({"CC_MQTT_PORT": "8883"}) is True)
        check("旧配置填了账号/证书 ⇒ 自动开启",
              device_control_enabled({"CC_MQTT_USER": "agent"}) is True
              and device_control_enabled({"CC_MQTT_CA": "ca.crt"}) is True)
        check("显式 0 覆盖旧配置凭据 ⇒ 关闭",
              device_control_enabled(dict(LEGACY_ENV, CC_DEVICE_CONTROL="0"))
              is False)
        check("显式 1 无凭据也开启",
              device_control_enabled({"CC_DEVICE_CONTROL": "1"}) is True)
    finally:
        for k, v in saved.items():
            if v is not None:
                os.environ[k] = v


def test_fresh_agent_default_off():
    print("\n== build_edge_agent 新配置：设备控制默认关闭 ==")
    tmp = tempfile.mkdtemp(prefix="bt_dev_off_")
    try:
        edge = make_agent(tmp, dict(FRESH_ENV))
        check("runner.device_enabled False", edge.runner.device_enabled is False)
        names = edge.runner.enabled_tool_names()
        check("状态工具列表不含 device_control",
              "device_control" not in names and "remember" in names, str(names))
        inner = edge.runner._build_inner(edge.model_manager.current())
        tool_names = [t["function"]["name"] for t in inner.tools]
        check("真正发给模型的 tools 不含 device_control",
              "device_control" not in tool_names and "remember" in tool_names,
              str(tool_names))
        import json
        schema_text = json.dumps(inner.tools, ensure_ascii=False)
        check("工具 schema 不含三台设备名",
              not any(x in schema_text for x in FORBIDDEN_DEVICE_NAMES))
        sys_prompt = inner._system_prompt_for(False)
        check("系统提示词不含具体设备名/device_control",
              not any(x in sys_prompt for x in ("P4", "曼波", "平衡小车",
                                                "ESP32", "device_control")))
        check("未配置的联网搜索/外置记忆规则不出现",
              "【联网搜索】" not in sys_prompt and "【外置记忆】" not in sys_prompt)
        check("已启用的记忆/看图规则仍在",
              "【记住】" in sys_prompt and "【看图】" in sys_prompt)
        check("能力边界规则始终存在（不谎报；不主动列举做不到的具体功能）",
              "【能力边界】" in sys_prompt
              and "只陈述你当前真正具备的能力" in sys_prompt
              and "绝不编造结果" in sys_prompt
              and "不要主动列举自己做不到的具体功能" in sys_prompt
              and "手机闹钟" not in sys_prompt
              and "未来主动推送" not in sys_prompt)
        check("聊天规则保持轻松自然（普通聊天不套工程约束）",
              "【聊天】" in sys_prompt
              and "普通聊天时直接、自然地作答" in sys_prompt
              and "不用像执行任务那样拘谨" in sys_prompt)
        res = inner._exec_tool("device_control", {"device": "p4", "cmd": "spin"})
        check("关闭时即使模型硬调 device_control 也被代码拒绝",
              res.get("ok") is False and "设备控制未启用" in res.get("error", ""),
              str(res))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_disabled_guard_and_retry_text():
    print("\n== 关闭时设备护栏/截断报错不出现设备字样 ==")
    rules = build_hard_rules(device_enabled=False, remember_enabled=True,
                             web_enabled=False, ragbox_enabled=False)
    r = OllamaRunner(tools=[REMEMBER_TOOL], hard_rules=rules,
                     remember_fn=lambda t: {"ok": True})
    calls = []

    def fake_chat(messages):
        calls.append(messages)
        return ({"role": "assistant", "content": "好的，已帮你关闭小车。"},
                "", False, False, {})

    r._chat = fake_chat
    res = r.run("帮我把小车关掉", "s-dev-off", ".")
    check("说「小车」不再触发设备强制重试",
          res["ok"] is True and len(calls) == 1 and res["tools"] == 0,
          f"{res.get('ok')}/{len(calls)}/{res.get('tools')}")

    trunc_calls = []

    def trunc_chat(messages):
        trunc_calls.append(messages)
        return ({"role": "assistant", "content": "写到一半"},
                "", False, False, {"done_reason": "length"})

    r2 = OllamaRunner(tools=[REMEMBER_TOOL], hard_rules=rules,
                      num_predict=512)
    r2._chat = trunc_chat
    res2 = r2.run("你好", "s-trunc", ".")
    check("截断报错不出现「设备」字样",
          res2["is_error"] and "设备" not in res2["text"]
          and "没有执行任何操作" in res2["text"], res2["text"])
    check("截断重试提示也不出现 device_control/设备名",
          all("device_control" not in m[0]["content"]
              and "P4" not in m[0]["content"] for m in trunc_calls))


def test_legacy_agent_enabled():
    print("\n== build_edge_agent 旧配置（已填 MQTT 凭据）自动保持开启 ==")
    tmp = tempfile.mkdtemp(prefix="bt_dev_on_")
    try:
        edge = make_agent(tmp, dict(LEGACY_ENV))
        check("runner.device_enabled True（无需重填）",
              edge.runner.device_enabled is True)
        check("状态工具列表含 device_control",
              "device_control" in edge.runner.enabled_tool_names())
        inner = edge.runner._build_inner(edge.model_manager.current())
        tool_names = [t["function"]["name"] for t in inner.tools]
        check("模型 tools 含 device_control",
              tool_names[0] == "device_control", str(tool_names))
        prompt = inner._system_prompt_for(False)
        check("启用后提示词恢复旧口径（含三台参考设备）",
              "P4 面板" in prompt and "曼波小车" in prompt
              and "平衡小车" in prompt and "device_control" in prompt)

        edge_off = make_agent(tmp, dict(LEGACY_ENV, CC_DEVICE_CONTROL="0"))
        check("显式关闭优先于旧凭据",
              edge_off.runner.device_enabled is False
              and "device_control" not in edge_off.runner.enabled_tool_names())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_web_config_switch():
    print("\n== Web 配置视图：CC_DEVICE_CONTROL 字段 ==")
    tmp = tempfile.mkdtemp(prefix="bt_dev_cfg_")
    try:
        view = web_config.config_view(tmp, {})
        field = [f for s in view["sections"] for f in s["fields"]
                 if f["key"] == "CC_DEVICE_CONTROL"]
        check("新配置 Schema 含开关且默认 0",
              len(field) == 1 and field[0]["type"] == "bool"
              and str(field[0]["value"]) == "0" and str(field[0]["default"]) == "0",
              str(field))
        legacy_view = web_config.config_view(tmp, dict(LEGACY_ENV))
        lfield = [f for s in legacy_view["sections"] for f in s["fields"]
                  if f["key"] == "CC_DEVICE_CONTROL"][0]
        check("旧配置迁移显示为已勾选 1", str(lfield["value"]) == "1",
              str(lfield))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    test_enabled_flag()
    test_fresh_agent_default_off()
    test_disabled_guard_and_retry_text()
    test_legacy_agent_enabled()
    test_web_config_switch()
    print()
    if FAIL:
        print(f"❌ 失败 {len(FAIL)} 项：")
        for x in FAIL:
            print("  -", x)
        return 1
    print("✅ 设备控制开关离线单测全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
