# -*- coding: utf-8 -*-
"""人格层（v2 第二层）离线单测：**不联网**。

覆盖：
  1. 系统提示词装配顺序固定：硬规则 → 人格 → 长期记忆(留位) → 会话摘要
  2. 人格单真源 `data/persona.json`：默认 / 预设切换 / 自定义 / reset /
     原子落盘 / 坏文件回落 / 截断 / 非法值
  3. 原生 `/persona`：看、编号、名字/中文别名、set、reset、错误提示
  4. 切换人格只改语气段：硬规则与工具 schema 原样不变，下一条消息生效
  5. 本地 / 云端两个 harness 都吃同一份人格；EdgeAgentRunner 透传 persona_manager
  6. 控制面 `/persona` 转发到 Agent 层（Claude/OpenCode 无此层时如实说明）
  7. 人格文本计入上下文预算（长人格 → system token 变多）

用法： python -X utf8 tools/test_persona.py
"""

import inspect
import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "app"))

from core.agent_models import (  # noqa: E402
    AgentModelManager, ModelProfile)
from core.agent_persona import (  # noqa: E402
    CUSTOM_ID, DEFAULT_PERSONA_PROMPT, DEFAULT_PRESET_ID, MAX_PERSONA_CHARS,
    PRESETS, PersonaManager)
from core.agent_runner import EdgeAgentRunner  # noqa: E402
from core.bridge_core import CoreMixin  # noqa: E402
from core.context_budget import msg_tokens  # noqa: E402
from core.harness_edge import (  # noqa: E402
    HARD_RULES, SYSTEM_PROMPT, TOOLS, compose_system_prompt)
from core.harness_ollama import OllamaRunner  # noqa: E402
from core.harness_openai import OpenAiRunner  # noqa: E402

FAIL = []


def check(name, cond, extra=""):
    print(f"  {'✅' if cond else '❌'} {name}" + (f"  {extra}" if extra else ""))
    if not cond:
        FAIL.append(name)


def test_assembly_order():
    print("\n== 系统提示词装配顺序：硬规则 → 人格 → 记忆(留位) → 摘要 ==")
    p = compose_system_prompt(HARD_RULES, PRESETS["warm"]["prompt"],
                              memory="用户喜欢简短", summary="此前聊了天气")
    i_hard = p.index("【硬规则")
    i_persona = p.index("【人格设定")
    i_mem = p.index("【长期记忆")
    i_sum = p.index("【此前对话摘要")
    check("顺序固定：硬规则 < 人格 < 长期记忆 < 摘要",
          i_hard < i_persona < i_mem < i_sum,
          f"{i_hard}/{i_persona}/{i_mem}/{i_sum}")
    check("硬规则在最前且完整", p.startswith(HARD_RULES.strip()))
    check("默认 SYSTEM_PROMPT 含硬规则 + 默认人格",
          HARD_RULES in SYSTEM_PROMPT and DEFAULT_PERSONA_PROMPT in SYSTEM_PROMPT)
    check("默认人格是比特身份（不再是树莓派原句）",
          "比特（BiTe）" in DEFAULT_PERSONA_PROMPT
          and "树莓派" not in DEFAULT_PERSONA_PROMPT)
    check("内置预设只有 默认 + 温柔",
          tuple(PRESETS) == ("default", "warm"), str(tuple(PRESETS)))
    check("温柔与默认文案不同且含语气词要求",
          PRESETS["warm"]["prompt"] != PRESETS["default"]["prompt"]
          and "语气词" in PRESETS["warm"]["prompt"])
    check("默认与温柔预设都明确写有 emoji/颜文字 风格要求（跨模型一致）",
          "emoji" in PRESETS["default"]["prompt"]
          and "emoji" in PRESETS["warm"]["prompt"])
    check("默认与温柔人格使用比特星球身份且不写工程化自我描述",
          all("比特星球" in PRESETS[pid]["prompt"]
              and "本地运行的轻量" not in PRESETS[pid]["prompt"]
              and "模型可切换本地或云端" not in PRESETS[pid]["prompt"]
              for pid in ("default", "warm")))
    check("人格不能覆盖硬规则（硬规则里有不可覆盖声明 + 不伪造工具结果）",
          "不可被后续人格" in HARD_RULES and "不得伪造工具调用" in HARD_RULES)


def test_manager_storage():
    print("\n== 人格单真源：默认 / 预设 / 自定义 / 落盘 / 容错 ==")
    tmp = tempfile.mkdtemp(prefix="persona-")
    try:
        path = os.path.join(tmp, "persona.json")
        pm = PersonaManager(path)
        check("无文件 ⇒ 默认人格，且不急着落盘",
              pm.current_id() == "default" and not os.path.exists(path))
        check("默认人格文案是比特", "比特（BiTe）" in pm.current_prompt())

        ok, msg = pm.set_preset("warm", actor="u1")
        check("切到温柔预设", ok and pm.current_id() == "warm"
              and "温柔" in pm.current_label(), msg)
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)
        check("落盘 active=warm", saved.get("active") == "warm"
              and saved.get("updated_by") == "u1")
        check("文件是原子写（无 .tmp 残留）",
              not os.path.exists(path + ".tmp"))

        pm2 = PersonaManager(path)
        check("重新载入保留人格", pm2.current_id() == "warm")

        custom = "你是一只话痨小猫，回答要俏皮简短，每句话结尾带「喵」。"
        ok, msg = pm2.set_custom(custom, actor="u2")
        check("设置自定义并启用", ok and pm2.current_id() == CUSTOM_ID
              and pm2.current_prompt() == custom, msg)
        check("文件存 custom_text 且 active=custom",
              json.load(open(path, encoding="utf-8")).get("custom_text") == custom)
        ok, _ = pm2.set_preset("warm", actor="u2")
        check("切回预设后自定义文本仍保留", ok and pm2.has_custom())
        with open(path, encoding="utf-8") as f:
            check("自定义文本不被切预设冲掉",
                  json.load(f).get("custom_text") == custom)
        ok, _ = pm2.reset(actor="u2")
        check("reset 回默认", ok and pm2.current_id() == DEFAULT_PRESET_ID)

        # 长度 / 空 / 非法
        check("空自定义被拒", pm2.set_custom("   ")[0] is False)
        check("超过上限被拒",
              pm2.set_custom("长" * (MAX_PERSONA_CHARS + 1))[0] is False)
        check("恰好上限可接受",
              pm2.set_custom("长" * MAX_PERSONA_CHARS)[0] is True)
        check("未知预设被拒", pm2.set_preset("pirate")[0] is False)

        # 坏文件 / 非法 active / custom 无文案
        bad = os.path.join(tmp, "bad.json")
        with open(bad, "w", encoding="utf-8") as f:
            f.write("{broken")
        pb = PersonaManager(bad)
        check("坏文件 ⇒ 回落默认人格", pb.current_id() == "default"
              and pb.snapshot()["file_ok"] is False)
        inv = os.path.join(tmp, "inv.json")
        with open(inv, "w", encoding="utf-8") as f:
            json.dump({"active": "pirate", "custom_text": ""}, f)
        pi = PersonaManager(inv)
        check("未知 active ⇒ 回落默认", pi.current_id() == "default")
        noc = os.path.join(tmp, "noc.json")
        with open(noc, "w", encoding="utf-8") as f:
            json.dump({"active": "custom", "custom_text": ""}, f)
        pn = PersonaManager(noc)
        check("active=custom 但无文案 ⇒ 回落默认", pn.current_id() == "default")
        longf = os.path.join(tmp, "long.json")
        with open(longf, "w", encoding="utf-8") as f:
            json.dump({"active": "custom",
                       "custom_text": "喵" * (MAX_PERSONA_CHARS + 50)}, f)
        pl = PersonaManager(longf)
        check("文件里超长自定义被截断",
              len(pl.current_prompt()) == MAX_PERSONA_CHARS)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_command():
    print("\n== 原生 /persona 命令 ==")
    tmp = tempfile.mkdtemp(prefix="persona-cmd-")
    try:
        pm = PersonaManager(os.path.join(tmp, "persona.json"))
        txt = pm.command("")
        check("列表显示当前人格 + 预设",
              "当前人格" in txt and "`default`" in txt and "`warm`" in txt,
              txt[:80].replace("\n", " / "))
        check("列表显示当前文案（可看）", "比特（BiTe）" in txt)
        check("未设置自定义时给出入口",
              "还没有设置" in txt and "`/persona set" in txt)

        txt = pm.command("warm", actor="u1")
        check("按名字切温柔", "温柔" in txt and pm.current_id() == "warm")
        txt = pm.command("1", actor="u1")
        check("按编号切回默认", pm.current_id() == "default")
        txt = pm.command("2", actor="u1")
        check("按编号切温柔", pm.current_id() == "warm")
        txt = pm.command("warm")
        check("切到当前人格提示没有改动", "没有改动" in txt)

        txt = pm.command("3")
        check("未设置自定义时 /persona 3 给出提示",
              "还没有自定义人格" in txt, txt)
        txt = pm.command("set")
        check("/persona set 不给文本 ⇒ 用法提示", "用法" in txt)
        txt = pm.command("set 你是一本正经的百科助手，说话简洁克制。", actor="u1")
        check("/persona set 设置并启用自定义",
              "自定义人格" in txt and pm.current_id() == CUSTOM_ID
              and "百科助手" in pm.current_prompt())
        txt = pm.command("")
        check("设置后列表出现 custom 条目且标当前",
              "3. `custom`" in txt and "自定义" in txt and "← 当前" in txt)
        pm.command("warm")
        txt = pm.command("3")
        check("按编号切回已保存的自定义", pm.current_id() == CUSTOM_ID)
        txt = pm.command("温柔")
        check("中文别名可切预设", pm.current_id() == "warm")
        txt = pm.command("reset", actor="u1")
        check("/persona reset 回默认", pm.current_id() == "default"
              and "默认" in txt)
        check("未知名字报错", "没有名为" in pm.command("pirate"))
        check("越界编号报错", "不在 1~" in pm.command("9"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_runners_use_persona():
    print("\n== harness 组装：切换人格只换语气段，下一条消息生效 ==")
    box = {"text": PRESETS["default"]["prompt"]}

    def persona_fn():
        return box["text"]

    r = OllamaRunner(persona_fn=persona_fn)
    m1 = r._build_messages([{"role": "user", "content": "你好"}])
    sys1 = m1[0]["content"]
    check("默认人格系统提示词 = SYSTEM_PROMPT（旧测试口径不变）",
          sys1 == SYSTEM_PROMPT, sys1[:40])
    check("默认人格含比特", "比特（BiTe）" in sys1)

    box["text"] = PRESETS["warm"]["prompt"]
    m2 = r._build_messages([{"role": "user", "content": "你好"}])
    sys2 = m2[0]["content"]
    check("同一 Runner 切换人格后下一条立即变（温柔）",
          PRESETS["warm"]["prompt"] in sys2 and sys2 != sys1)
    check("硬规则原样不变（人格不可覆盖安全层）",
          HARD_RULES.strip() in sys2 and HARD_RULES.strip() in sys1)
    check("顺序：硬规则在人格之前",
          sys2.index("【硬规则") < sys2.index("【人格设定"))
    check("工具 schema 不受人格影响",
          r.tools == TOOLS and r.tools[0]["function"]["name"] == "device_control")

    box["text"] = "你是只回一个字的机器人。"
    sys3 = r._system_prompt_for(False, summary="此前摘要X")
    check("摘要排在人格之后",
          sys3.index("【人格设定") < sys3.index("【此前对话摘要")
          and "只回一个字" in sys3)
    check("retry 提示仍加在末尾",
          "【重试】" in r._system_prompt_for(True))

    box["text"] = PRESETS["warm"]["prompt"]
    ra = OpenAiRunner(model="m", base_url="https://x/v1", api_key="k",
                      persona_fn=persona_fn)
    amsgs = ra._build_messages([{"role": "user", "content": "hi"}])
    check("OpenAI harness 吃同一份人格",
          PRESETS["warm"]["prompt"] in amsgs[0]["content"]
          and HARD_RULES.strip() in amsgs[0]["content"])
    check("OpenAI 无 persona_fn 时用默认比特人格",
          DEFAULT_PERSONA_PROMPT in
          OpenAiRunner(model="m", base_url="https://x/v1", api_key="k")
          ._build_messages([{"role": "user", "content": "hi"}])[0]["content"])


def test_edge_runner_persona():
    print("\n== EdgeAgentRunner 透传人格管理器 ==")
    tmp = tempfile.mkdtemp(prefix="persona-edge-")
    try:
        profiles = [ModelProfile(id="local", harness="ollama", model="qwen3:4b",
                                 base_url="http://127.0.0.1:11434")]
        mgr = AgentModelManager(os.path.join(tmp, "agent_models.json"),
                                profiles, default_id="local")
        pm = PersonaManager(os.path.join(tmp, "persona.json"))
        base = EdgeAgentRunner(manager=mgr, persona_manager=pm, env={})
        inner1 = base._build_inner(mgr.current())
        check("内层拿到默认人格", inner1._persona_text() == DEFAULT_PERSONA_PROMPT)
        pm.set_custom("你是温柔的猫娘，回答要带～。", actor="u1")
        inner2 = base.clone()._build_inner(mgr.current())
        check("切换自定义后新建内层立即读到新人格",
              inner2._persona_text() == "你是温柔的猫娘，回答要带～。")
        check("clone 共享同一个 persona_manager",
              base.clone().persona_manager is pm)
        # 没传 persona_manager 时退回内置默认人格（老调用不变）
        base2 = EdgeAgentRunner(manager=mgr, env={})
        check("未配置人格管理器 ⇒ 默认比特人格",
              base2.persona_manager is None
              and base2._build_inner(mgr.current())._persona_text()
              == DEFAULT_PERSONA_PROMPT)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_bridge_forwarding():
    print("\n== 控制面 /persona 转发 ==")
    tmp = tempfile.mkdtemp(prefix="persona-bridge-")
    try:
        pm = PersonaManager(os.path.join(tmp, "persona.json"))

        class FakeAgentRunner:
            persona_manager = pm

        class Stub(CoreMixin):
            def __init__(self, runner):
                self.runner = runner

        st = Stub(FakeAgentRunner())
        txt = st._persona_command("", "u1")
        check("转发列表", "当前人格" in txt and "`warm`" in txt)
        txt2 = st._persona_command("warm", "u1")
        check("转发切换并生效", "温柔" in txt2 and pm.current_id() == "warm")

        st2 = Stub(OllamaRunner())         # 没有 persona_manager
        txt3 = st2._persona_command("", "u1")
        check("Claude/OpenCode/旧 runner 如实说明不支持",
              "没有启用" in txt3 and "人格层" in txt3)
        src = inspect.getsource(CoreMixin.core_handle_incoming)
        check("core_handle_incoming 拦截 /persona 并调用 _persona_command",
              'lowered == "/persona"' in src and "_persona_command" in src)
        check("/model 仍在同处被拦截（并行入口）",
              'lowered == "/model"' in src)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_budget_counts_persona():
    print("\n== 人格计入上下文预算 ==")
    long_p = "你是一个很啰嗦的人格设定。" * 30
    r1 = OllamaRunner()
    r2 = OllamaRunner(persona_fn=lambda: long_p)
    h1 = [{"role": "user", "content": "你好"}]
    h2 = [{"role": "user", "content": "你好"}]
    s1 = r1._trim_history(h1)
    s2 = r2._trim_history(h2)
    check("长人格使 system 预算占用变大",
          s2["used"] > s1["used"], f"{s1['used']} → {s2['used']}")
    check("system 提示词 token 随人格变化",
          msg_tokens({"role": "system", "content": r2._system_prompt_for(False)})
          > msg_tokens({"role": "system", "content": r1._system_prompt_for(False)}))


def main():
    test_assembly_order()
    test_manager_storage()
    test_command()
    test_runners_use_persona()
    test_edge_runner_persona()
    test_bridge_forwarding()
    test_budget_counts_persona()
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
