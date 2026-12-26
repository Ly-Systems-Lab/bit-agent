# -*- coding: utf-8 -*-
"""视觉默认后端 / 手机端迁移 / 人格措辞 离线单测。

覆盖：
  1. default_vision_provider：显式值优先；本地主线默认 local；云端主模型 / 手机端默认 cloud
  2. 全新档案：手机端 / 云端主模型初始为 cloud
  3. 手机端旧档案（active=local）：未显式指定 provider 时迁到 cloud 并落盘；
     显式 CC_VISION_PROVIDER=local 时不迁移
  4. Web 配置保存同步：未显式 provider 时按主模型 / 手机端落在 cloud
  5. 默认 / 温柔人格：比特星球身份，不再写「本地优先」或工程化自我描述

用法： python -X utf8 tools/test_vision_defaults.py
"""

import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "app"))

from core.agent_persona import PRESETS  # noqa: E402
from core.agent_vision import (  # noqa: E402
    VisionManager, VisionProfile, default_vision_provider,
    vision_manager_from_env)
from web_config import (  # noqa: E402
    config_view, normalize_values, sync_vision_store)

FAIL = []


def check(name, cond, extra=""):
    print(f"  {'✅' if cond else '❌'} {name}" + (f"  {extra}" if extra else ""))
    if not cond:
        FAIL.append(name)


def cfg_fns(env_map):
    get = lambda k, d="": env_map.get(k, d)  # noqa: E731
    gi = lambda k, d=0: int(env_map.get(k, d) or d)  # noqa: E731
    gb = lambda k, d=True: (  # noqa: E731
        str(env_map.get(k, d)).strip().lower()
        not in ("0", "false", "no", "off", "") if k in env_map else d)
    return get, gi, gb


def main():
    print("\n== 1. 默认视觉后端选择 ==")
    check("空配置（本地主线兼容）默认 local",
          default_vision_provider(env={}) == "local")
    check("云端主模型默认 cloud",
          default_vision_provider(env={"CC_HARNESS": "openai"}) == "cloud")
    check("手机端标记默认 cloud",
          default_vision_provider(env={"BIT_ANDROID": "1"}) == "cloud")
    check("显式 CC_VISION_PROVIDER 优先于手机端默认",
          default_vision_provider(env={"BIT_ANDROID": "1",
                                       "CC_VISION_PROVIDER": "local"}) == "local")

    tmp = tempfile.mkdtemp(prefix="vision-default-")
    old_android = os.environ.pop("BIT_ANDROID", None)
    old_harness = os.environ.pop("CC_HARNESS", None)
    old_provider = os.environ.pop("CC_VISION_PROVIDER", None)
    try:
        print("\n== 2. 全新档案默认 ==")
        root1 = os.path.join(tmp, "fresh-phone")
        env1 = {"CC_HARNESS": "openai", "BIT_ANDROID": "1",
                "CC_CLOUD_BASE_URL": "https://cloud.example/v1"}
        vm1 = vision_manager_from_env(*cfg_fns(env1), env=env1, root=root1)
        check("手机端 + 云端主模型：初始后端 cloud",
              vm1 is not None and vm1.current_id() == "cloud")
        data = json.load(open(os.path.join(root1, "data", "agent_vision.json"),
                              encoding="utf-8"))
        check("新档案文件 active=cloud", data.get("active") == "cloud")

        root2 = os.path.join(tmp, "fresh-local")
        env2 = {"CC_HARNESS": "ollama"}
        vm2 = vision_manager_from_env(*cfg_fns(env2), env=env2, root=root2)
        check("本地主模型：初始后端仍为 local",
              vm2 is not None and vm2.current_id() == "local")

        print("\n== 3. 手机端旧档案迁移 ==")
        root3 = os.path.join(tmp, "legacy-phone")
        os.makedirs(os.path.join(root3, "data"), exist_ok=True)
        vfile = os.path.join(root3, "data", "agent_vision.json")
        legacy = {
            "active": "local",
            "profiles": {
                "local": {"provider": "ollama", "model": "qwen2.5vl:7b",
                          "base_url": "http://127.0.0.1:11434"},
                "cloud": {"provider": "openai", "model": "glm-4v-flash",
                          "base_url": "https://cloud.example/v1",
                          "api_key_env": "CC_CLOUD_API_KEY"},
            },
        }
        json.dump(legacy, open(vfile, "w", encoding="utf-8"))
        env3 = {"BIT_ANDROID": "1", "CC_HARNESS": "openai"}
        vm3 = vision_manager_from_env(*cfg_fns(env3), env=env3, root=root3)
        check("手机端旧档案 active=local ⇒ 迁到 cloud",
              vm3 is not None and vm3.current_id() == "cloud")
        data3 = json.load(open(vfile, encoding="utf-8"))
        check("迁移结果落盘 active=cloud", data3.get("active") == "cloud")

        root4 = os.path.join(tmp, "legacy-explicit-local-loopback")
        os.makedirs(os.path.join(root4, "data"), exist_ok=True)
        vfile4 = os.path.join(root4, "data", "agent_vision.json")
        json.dump(legacy, open(vfile4, "w", encoding="utf-8"))
        env4 = {"BIT_ANDROID": "1", "CC_HARNESS": "openai",
                "CC_VISION_PROVIDER": "local"}
        vm4 = vision_manager_from_env(*cfg_fns(env4), env=env4, root=root4)
        check("手机端显式 local 但指向本机回环 ⇒ 强制 cloud",
              vm4 is not None and vm4.current_id() == "cloud")

        root4b = os.path.join(tmp, "legacy-explicit-local-remote")
        os.makedirs(os.path.join(root4b, "data"), exist_ok=True)
        vfile4b = os.path.join(root4b, "data", "agent_vision.json")
        json.dump(legacy, open(vfile4b, "w", encoding="utf-8"))
        env4b = {"BIT_ANDROID": "1", "CC_HARNESS": "openai",
                 "CC_VISION_PROVIDER": "local",
                 "CC_VISION_LOCAL_BASE_URL": "http://192.168.1.50:11434"}
        vm4b = vision_manager_from_env(*cfg_fns(env4b), env=env4b, root=root4b)
        check("手机端 local 指向远端 Ollama ⇒ 保留 local",
              vm4b is not None and vm4b.current_id() == "local")

        print("\n== 4. Web 配置同步默认 ==")
        root5 = os.path.join(tmp, "web-sync")
        os.makedirs(os.path.join(root5, "data"), exist_ok=True)
        vfile5 = os.path.join(root5, "data", "agent_vision.json")
        json.dump(legacy, open(vfile5, "w", encoding="utf-8"))
        ok = sync_vision_store(root5, {"CC_HARNESS": "openai"})
        data5 = json.load(open(vfile5, encoding="utf-8"))
        check("Web 保存（云端主模型、未显式 provider）⇒ active=cloud",
              ok and data5.get("active") == "cloud")

        os.makedirs(os.path.join(root5, "data"), exist_ok=True)
        json.dump(legacy, open(vfile5, "w", encoding="utf-8"))
        ok = sync_vision_store(root5, {"BIT_ANDROID": "1",
                                       "CC_VISION_PROVIDER": "local"})
        data5 = json.load(open(vfile5, encoding="utf-8"))
        check("Web 保存（手机端 + 旧 local 回环）⇒ active=cloud",
              ok and data5.get("active") == "cloud")

        print("\n== 5. 云端视觉独立 API Key ==")
        root6 = os.path.join(tmp, "vision-key")
        os.makedirs(os.path.join(root6, "data"), exist_ok=True)
        vfile6 = os.path.join(root6, "data", "agent_vision.json")
        # 旧档案：云端 api_key_env 曾指向主云端 Key
        json.dump(legacy, open(vfile6, "w", encoding="utf-8"))
        env6 = {"CC_HARNESS": "openai", "CC_CLOUD_API_KEY": "main-key-only"}
        vm6 = vision_manager_from_env(*cfg_fns(env6), env=env6, root=root6)
        cp6 = vm6.get("cloud")
        check("旧档案云端 Key 指针迁移为 CC_VISION_API_KEY",
              cp6.api_key_env == "CC_VISION_API_KEY", cp6.api_key_env)
        check("只填主 Key 时云端视觉解析不到 Key（不再自动回落）",
              vm6._resolve_key(cp6) == "")
        env6b = dict(env6, CC_VISION_API_KEY="same-key-as-main")
        vm6b = vision_manager_from_env(*cfg_fns(env6b), env=env6b, root=root6)
        check("填了独立视觉 Key 后解析到该 Key",
              vm6b._resolve_key(vm6b.get("cloud")) == "same-key-as-main")
        env6c = dict(env6, CC_VISION_API_KEY="vk", CC_VISION_API_KEY_ENV="MY_VK")
        root6c = os.path.join(tmp, "vision-key-custom")
        vm6c = vision_manager_from_env(*cfg_fns(env6c), env=env6c, root=root6c)
        check("高级项 CC_VISION_API_KEY_ENV 仍优先",
              vm6c.get("cloud").api_key_env == "MY_VK")

        view6 = config_view(root6, {"CC_VISION_API_KEY": "vk-secret"})
        vfields = [f for s in view6["sections"]
                   if "视觉" in s["title"] for f in s["fields"]]
        vkey = [f for f in vfields if f["key"] == "CC_VISION_API_KEY"]
        check("配置 Schema 含云端视觉 API Key 字段且不回传明文",
              len(vkey) == 1 and vkey[0]["type"] == "secret"
              and vkey[0]["value"] == "" and vkey[0]["is_set"] is True)
        view6b = config_view(root6, {})
        vkey6b = [f for s in view6b["sections"] if "视觉" in s["title"]
                  for f in s["fields"] if f["key"] == "CC_VISION_API_KEY"]
        check("未填视觉 Key 时 is_set=False",
              vkey6b and vkey6b[0]["is_set"] is False)

        updates6, errors6 = normalize_values(
            {"CC_VISION_BASE_URL": "sk-not-a-url"}, {})
        check("云端视觉 API 地址拒绝非 http(s) 内容",
              any("云端视觉 API 地址" in e for e in errors6), str(errors6))
        updates6b, errors6b = normalize_values(
            {"CC_VISION_BASE_URL": "https://vlm.example/v1"}, {})
        check("云端视觉 API 地址接受合法 URL",
              not any("云端视觉 API 地址" in e for e in errors6b)
              and updates6b.get("CC_VISION_BASE_URL") == "https://vlm.example/v1")
        updates6c, errors6c = normalize_values({"CC_VISION_BASE_URL": ""}, {})
        check("云端视觉 API 地址留空允许（沿用主云端地址）",
              not any("云端视觉 API 地址" in e for e in errors6c)
              and updates6c.get("CC_VISION_BASE_URL") == "")

        root6d = os.path.join(tmp, "vision-sync-key")
        os.makedirs(os.path.join(root6d, "data"), exist_ok=True)
        vfile6d = os.path.join(root6d, "data", "agent_vision.json")
        json.dump(legacy, open(vfile6d, "w", encoding="utf-8"))
        ok6 = sync_vision_store(root6d, {"CC_HARNESS": "openai",
                                         "CC_CLOUD_API_KEY": "main-only"})
        data6d = json.load(open(vfile6d, encoding="utf-8"))
        check("Web 同步不再把主 Key 变量名写进云端视觉档案",
              ok6 and data6d["profiles"]["cloud"]["api_key_env"]
              == "CC_VISION_API_KEY"
              and data6d["profiles"]["cloud"]["api_key_env"] != "CC_CLOUD_API_KEY")

        print("\n== 6. 人格措辞 ==")
        for pid in ("default", "warm"):
            prompt = PRESETS[pid]["prompt"]
            check(f"人格 {pid} 不再写「本地优先」或工程化自我描述",
                  "本地优先" not in prompt
                  and "本地运行的轻量" not in prompt
                  and "模型可切换本地或云端" not in prompt)
            check(f"人格 {pid} 使用比特星球身份",
                  "比特（BiTe）" in prompt and "比特星球" in prompt)
    finally:
        if old_android is not None:
            os.environ["BIT_ANDROID"] = old_android
        if old_harness is not None:
            os.environ["CC_HARNESS"] = old_harness
        if old_provider is not None:
            os.environ["CC_VISION_PROVIDER"] = old_provider
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + ("全部通过 ✅" if not FAIL else f"失败 {len(FAIL)} 项：{FAIL}"))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
