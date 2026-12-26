# -*- coding: utf-8 -*-
"""AO Agent 的共享装配层（v2）：桥入口与轻量 CLI 共用同一套构造。

**为什么单独抽出来**：`app/bridge.py`（IM 通道入口）与 `app/cli.py`（本地终端入口）
必须装配出**同一套**AO Agent 核心 —— 模型档案 / 人格 / 长期记忆 / 联网搜索 /
`EdgeAgentRunner`。两处各写一份的话，CLI 验收过的和企微验收的可能是两种装配，
出现"CLI 好了、IM 没好"的隐性差异。这里只做装配，不做任何平台 / 传输的事。

输入是**任意**配置读取函数 `get(key, default)` / `get_int` / `get_bool` 与环境表
`env`（默认 `common.ENV`）—— 入口传 `cfg / cfg_int / cfg_bool`，测试传假映射。
路径可用 `.env` 覆盖，默认落在 `data/` 下（与桥共用同一份单真源）：
  · `CC_AGENT_MODELS_FILE` → data/agent_models.json
  · `CC_PERSONA_FILE`      → data/persona.json
  · `CC_MEMORY_FILE`       → data/memory.json
"""

import os
from dataclasses import dataclass

from common import ENV, ROOT
from core.agent_memory import MemoryManager
from core.agent_models import (
    AgentModelManager, default_profile_id, profiles_from_env)
from core.agent_persona import PersonaManager
from core.agent_runner import EdgeAgentRunner
from core.agent_vision import vision_manager_from_env, web_uploads_dir
from core.ragbox_memory import ragbox_service_from_env
from core.harness_edge import device_control_enabled
from core.web_search import search_service_from_env


@dataclass
class EdgeApp:
    """一套装配好的 AO Agent 核心（入口按需取用）。"""

    model_manager: AgentModelManager
    persona_manager: PersonaManager
    memory_manager: MemoryManager
    web_service: object
    ragbox_service: object
    vision_service: object
    runner: EdgeAgentRunner


def build_edge_agent(get, get_int, get_bool=None, env=None, root=None,
                     log_fn=None):
    """按配置装配一套 AO Agent 核心，返回 `EdgeApp`。

    · 模型档案：`data/agent_models.json`（缺省由 `.env` 的 CC_OLLAMA_* /
      CC_CLOUD_* 生成种子）；本地 ollama 为主线、云端 openai 兼容为副线。
    · 当前档案的默认值：`CC_HARNESS=openai` ⇒ `cloud`，否则 `local`
      （控制面常见的 `CC_HARNESS=claude` 落到本地主线，不拒绝启动）。
    · 人格 / 长期记忆：各自单真源 JSON；联网搜索：配置了 `CC_SEARCH_PROVIDER`
      才构造，否则 `None`（不暴露 web_search/web_fetch）；外置记忆：配置了
      `CC_RAGBOX_BIN` 才构造，否则 `None`（不暴露 ragbox_locate/ragbox_chunk）；
      视觉识图：默认构造（本地/云端视觉后端，`CC_VISION=0` 可关闭），
      不启用时不暴露 look_at_image。
    """
    root = root or ROOT
    env = ENV if env is None else env
    harness = (get("CC_HARNESS", "ollama") or "ollama").strip().lower()
    seed_harness = harness if harness in ("ollama", "openai") else "ollama"
    log_kw = {"log_fn": log_fn} if log_fn is not None else {}

    env_profiles = profiles_from_env(get, get_int, get_bool)
    model_manager = AgentModelManager(
        path=(get("CC_AGENT_MODELS_FILE")
              or os.path.join(root, "data", "agent_models.json")),
        env_profiles=env_profiles,
        default_id=default_profile_id(seed_harness, env_profiles),
        env=env, **log_kw)
    persona_manager = PersonaManager(
        path=(get("CC_PERSONA_FILE")
              or os.path.join(root, "data", "persona.json")),
        **log_kw)
    memory_manager = MemoryManager(
        path=(get("CC_MEMORY_FILE")
              or os.path.join(root, "data", "memory.json")),
        **log_kw)
    web_service = search_service_from_env(get, get_int, get_bool, env=env)
    ragbox_service = ragbox_service_from_env(
        get, get_int, get_bool, root=root)
    # 视觉识图：默认启用（CC_VISION=0 关闭）；云端视觉的 base_url / Key 环境变量
    # 缺省时沿用主云端模型档案（`/model` 那边同一个云端配置）。
    vision_service = vision_manager_from_env(
        get, get_int, get_bool, env=env, root=root,
        fallback_cloud=model_manager.get("cloud"),
        extra_allowed_dirs=[web_uploads_dir(root)])

    def _mqtt_path(key):
        v = (get(key, "") or "").strip()
        if v and not os.path.isabs(v):
            v = os.path.join(root, v)
        return os.path.normpath(v) if v else ""

    # 设备控制默认关闭（新用户 / 手机端没有填 MQTT 凭据）；显式开关或旧配置迁移。
    # 同时从 get 回读（兼容测试/调用方只通过 get 表传配置、env 只是环境变量的情况）。
    device_env = dict(env or {})
    for _k in ("CC_DEVICE_CONTROL", "CC_MQTT_HOST", "CC_MQTT_PORT",
               "CC_MQTT_USER", "CC_MQTT_PASSWORD", "CC_MQTT_CA",
               "CC_MQTT_CERT", "CC_MQTT_KEY"):
        try:
            _v = get(_k, "")
        except Exception:                          # noqa: BLE001
            _v = ""
        if _v is not None and str(_v).strip() != "":
            device_env[_k] = str(_v).strip()
    device_enabled = device_control_enabled(device_env)
    runner = EdgeAgentRunner(
        manager=model_manager,
        persona_manager=persona_manager,
        memory_manager=memory_manager,
        web_service=web_service,
        ragbox_service=ragbox_service,
        vision_service=vision_service,
        device_enabled=device_enabled,
        mqtt_host=get("CC_MQTT_HOST", "127.0.0.1"),
        mqtt_port=get_int("CC_MQTT_PORT", 1883),
        timeout=get_int("CC_TIMEOUT_SEC", 600),
        mqtt_ack_timeout=get_int("CC_MQTT_ACK_TIMEOUT", 30),
        mqtt_user=get("CC_MQTT_USER", ""),
        mqtt_password=get("CC_MQTT_PASSWORD", ""),
        mqtt_ca=_mqtt_path("CC_MQTT_CA"),
        mqtt_cert=_mqtt_path("CC_MQTT_CERT"),
        mqtt_key=_mqtt_path("CC_MQTT_KEY"),
        env=env)
    return EdgeApp(model_manager=model_manager,
                   persona_manager=persona_manager,
                   memory_manager=memory_manager,
                   web_service=web_service,
                   ragbox_service=ragbox_service,
                   vision_service=vision_service, runner=runner)
