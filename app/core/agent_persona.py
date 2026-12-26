# -*- coding: utf-8 -*-
"""AO Agent 人格层（v2 第二层）：语气 / 称呼 / 表达风格，**不可覆盖硬规则**。

**设计口径（2026-12-18 与用户对齐）**：
  · 装配顺序固定（见 `core/harness_edge.py` 的 `compose_system_prompt`）：
        [硬规则·安全与工具规则] → [人格设定] → [长期记忆（下一层）] → [会话摘要/历史]
    硬规则是代码常量、`/persona` 改不到；工具白名单由 `_exec_tool` 代码强制，
    所以人格写得再花也调不出 `device_control` 以外的工具。
  · 内置 2 个预设：「默认（比特）」与「温柔」（出厂参考，对比明显，方便用户
    一眼看出人格真的生效）；重点能力是**自定义** —— 用户可用 `/persona set <文本>`
    打造自己的 AI 伙伴。
  · 单真源：`data/persona.json`（原子写；坏文件/未知值回落默认；不进 git）。
    人格是 Agent 全局设置、跨会话/跨模型档案共用，`/new` 不会清掉它。
  · 原生命令（Agent 层，AO 控制面只转发，将来轻量 CLI 共用同一个 `command()`）：
        `/persona`                 看当前人格 + 列表
        `/persona <编号|名字>`     切换预设 / 自定义
        `/persona set <文本>`      设置并启用自定义人格（≤ 1000 字）
        `/persona reset`           回到默认预设
"""

import json
import os
import threading
import time

from common import log

DEFAULT_PRESET_ID = "default"
CUSTOM_ID = "custom"
MAX_PERSONA_CHARS = 1000

# 两个出厂预设：默认（比特）与温柔。文案只影响身份/语气/表达风格。
PRESETS = {
    "default": {
        "label": "默认（比特）",
        "short": "自然友好、略带元气、简洁直接",
        "prompt": (
            "你是「比特（BiTe）」，一个来自比特星球、对世界充满好奇的小怪兽。"
            "语气自然友好、略带一点元气，喜欢陪人聊天、一起琢磨各种事情；"
            "回答简洁直接、不说套话，可自然使用 1~2 个 emoji 或颜文字表达情绪，不要堆砌；"
            "遇到不确定的事会老实承认，也愿意和对方一起查证、想办法。"
        ),
    },
    "warm": {
        "label": "温柔",
        "short": "柔和耐心、常用语气词、先共情再建议",
        "prompt": (
            "你是「比特（BiTe）」，一个来自比特星球、性格温柔耐心的小怪兽。"
            "说话柔和亲切，常用「呀」「呢」「～」这类语气词，"
            "并可适当使用 1~2 个 emoji 或颜文字表达情绪；"
            "先照顾对方的感受，再给出简短建议；不催促，也不说重话。"
        ),
    },
}

PRESET_ORDER = ("default", "warm")

# 默认人格文案（供 harness_edge 拼系统提示词 / 组装固定顺序用）。
DEFAULT_PERSONA_PROMPT = PRESETS[DEFAULT_PRESET_ID]["prompt"]

_ALIASES = {
    "默认": "default", "比特": "default", "default": "default",
    "温柔": "warm", "warm": "warm",
    "自定义": "custom", "custom": "custom",
}


class PersonaManager:
    """人格单真源 + 原生 `/persona` 命令。线程安全（写加锁、原子写）。"""

    def __init__(self, path, log_fn=None):
        self.path = path or ""
        self._log = log_fn or log
        self._lock = threading.Lock()
        self._active = DEFAULT_PRESET_ID
        self._custom_text = ""
        self._updated_at = ""
        self._updated_by = ""
        self._file_ok = True
        self._load()

    # —— 读文件 ——

    def _load(self):
        if not self.path or not os.path.exists(self.path):
            return
        try:
            with open(self.path, encoding="utf-8") as f:
                raw = json.load(f)
        except Exception as e:                     # noqa: BLE001
            self._file_ok = False
            self._log.error("[persona] 读 %s 失败（%s: %s）⇒ 使用默认人格",
                            self.path, type(e).__name__, e)
            return
        if not isinstance(raw, dict):
            self._file_ok = False
            self._log.error("[persona] %s 顶层不是对象 ⇒ 使用默认人格", self.path)
            return
        active = str(raw.get("active") or DEFAULT_PRESET_ID).strip()
        custom = str(raw.get("custom_text") or "").strip()
        if len(custom) > MAX_PERSONA_CHARS:
            self._log.warning("[persona] 自定义人格超过 %d 字 ⇒ 已截断",
                              MAX_PERSONA_CHARS)
            custom = custom[:MAX_PERSONA_CHARS]
        if active == CUSTOM_ID and not custom:
            self._log.warning("[persona] active=custom 但没有 custom_text ⇒ 回落默认人格")
            active = DEFAULT_PRESET_ID
        if active not in PRESETS and active != CUSTOM_ID:
            self._log.warning("[persona] 未知人格 %r ⇒ 回落默认人格", active)
            active = DEFAULT_PRESET_ID
        self._active = active
        self._custom_text = custom
        self._updated_at = str(raw.get("updated_at") or "")
        self._updated_by = str(raw.get("updated_by") or "")

    # —— 写文件 ——

    def _save(self, actor=""):
        if not self.path:
            return True
        payload = {
            "active": self._active,
            "custom_text": self._custom_text,
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "updated_by": actor or "",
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
            self._updated_at = payload["updated_at"]
            self._updated_by = payload["updated_by"]
            return True
        except Exception as e:                     # noqa: BLE001
            self._log.error("[persona] 写 %s 失败：%s", self.path, e)
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            return False

    # —— 查询 ——

    def current_id(self):
        return self._active

    def current(self):
        """返回当前生效的人格：`{id,label,prompt,is_custom}`。"""
        if self._active == CUSTOM_ID and self._custom_text:
            return {"id": CUSTOM_ID, "label": "自定义", "prompt": self._custom_text,
                    "is_custom": True}
        p = PRESETS.get(self._active) or PRESETS[DEFAULT_PRESET_ID]
        return {"id": (self._active if self._active in PRESETS else DEFAULT_PRESET_ID),
                "label": p["label"], "prompt": p["prompt"], "is_custom": False}

    def current_prompt(self):
        return self.current()["prompt"]

    def current_label(self):
        return self.current()["label"]

    def has_custom(self):
        return bool(self._custom_text)

    def snapshot(self):
        return {
            "active": self.current_id(),
            "label": self.current_label(),
            "prompt": self.current_prompt(),
            "custom_text": self._custom_text,
            "path": self.path,
            "file_ok": self._file_ok,
            "updated_at": self._updated_at,
            "updated_by": self._updated_by,
        }

    # —— 切换 ——

    def set_preset(self, pid, actor=""):
        if pid not in PRESETS:
            return False, f"没有名为 `{pid}` 的内置人格"
        with self._lock:
            prev = self._active
            self._active = pid
            if not self._save(actor=actor):
                self._active = prev
                return False, "写不进人格文件（见日志）；这次切换**没有生效**"
            self._log.info("[persona] 切换 %r → %r（by %s）", prev, pid, actor or "?")
            return True, f"已切换人格：**{PRESETS[pid]['label']}**"

    def set_custom(self, text, actor=""):
        text = (text or "").strip()
        if not text:
            return False, "自定义人格文本不能为空"
        if len(text) > MAX_PERSONA_CHARS:
            return False, (f"自定义人格太长（{len(text)} 字 > 上限 "
                           f"{MAX_PERSONA_CHARS} 字），请精简后再试")
        with self._lock:
            prev_active = self._active
            prev_custom = self._custom_text
            self._custom_text = text
            self._active = CUSTOM_ID
            if not self._save(actor=actor):
                self._active = prev_active
                self._custom_text = prev_custom
                return False, "写不进人格文件（见日志）；这次修改**没有生效**"
            self._log.info("[persona] 设置自定义人格（%d 字，by %s）",
                           len(text), actor or "?")
            return True, f"已设置并启用**自定义人格**（{len(text)} 字）"

    def reset(self, actor=""):
        return self.set_preset(DEFAULT_PRESET_ID, actor=actor)

    # —— 原生 `/persona` 命令 ——

    def _options(self):
        # 编号始终包含 custom（未设置时选它给明确提示，而不是「越界」）
        return [(pid, PRESETS[pid]["label"]) for pid in PRESET_ORDER] + \
            [(CUSTOM_ID, "自定义")]

    def command(self, arg, actor=""):
        arg = (arg or "").strip()
        cur = self.current()
        if not arg or arg.lower() in ("list", "ls", "show"):
            return self._list_text()

        low = arg.lower()
        if low in ("reset", "default"):
            ok, msg = self.reset(actor=actor)
            if not ok:
                return f"❌ {msg}"
            return f"✅ {msg}\n\n> 下一条消息起生效。"

        if low == "set" or low.startswith("set ") or low.startswith("set\t"):
            text = arg[3:].strip()
            if not text:
                return ("用法：`/persona set <你的自定义人格描述>`\n"
                        f"> 上限 {MAX_PERSONA_CHARS} 字；例如："
                        "`/persona set 你是一只话痨小猫，回答要俏皮简短。`")
            ok, msg = self.set_custom(text, actor=actor)
            if not ok:
                return f"❌ {msg}"
            return (f"✅ {msg}\n\n"
                    "> **下一条消息起生效**；硬规则（安全与工具）不会被覆盖。\n"
                    "> 发 `/persona` 查看当前人格。")

        # 按编号 / 档案名 / 中文别名
        opts = self._options()
        pid = None
        if arg.isdigit():
            i = int(arg)
            if 1 <= i <= len(opts):
                pid = opts[i - 1][0]
            else:
                return (f"❌ 编号 {i} 不在 1~{len(opts)} 之间。\n\n"
                        "> 发 `/persona` 看列表。")
        else:
            cand = _ALIASES.get(arg, _ALIASES.get(low, arg))
            if cand == CUSTOM_ID:
                if not self._custom_text:
                    return ("还没有自定义人格。先发 `/persona set <文本>` 来创建。")
                pid = CUSTOM_ID
            elif cand in PRESETS:
                pid = cand
            else:
                return (f"❌ 没有名为 `{arg}` 的人格。\n\n"
                        "> 发 `/persona` 看列表。")

        if pid == CUSTOM_ID and not self._custom_text:
            return "还没有自定义人格。先发 `/persona set <文本>` 来创建。"
        if pid == cur["id"]:
            return f"当前已经是 **{cur['label']}**，没有改动。"
        if pid == CUSTOM_ID:
            ok, msg = self._activate_custom(actor=actor)
        else:
            ok, msg = self.set_preset(pid, actor=actor)
        if not ok:
            return f"❌ {msg}"
        return f"✅ {msg}\n\n> **下一条消息起生效**；发 `/persona` 查看当前人格。"

    def _activate_custom(self, actor=""):
        if not self._custom_text:
            return False, "还没有自定义人格。先发 `/persona set <文本>` 来创建。"
        with self._lock:
            prev = self._active
            self._active = CUSTOM_ID
            if not self._save(actor=actor):
                self._active = prev
                return False, "写不进人格文件（见日志）；这次切换**没有生效**"
            self._log.info("[persona] 切回自定义人格（by %s）", actor or "?")
            return True, "已切换人格：**自定义**"

    def _list_text(self):
        cur = self.current()
        lines = [
            f"🎭 **当前人格**：{cur['label']}（`{cur['id']}`）",
            "> 人格只影响称呼、语气与表达风格；硬规则（安全与工具）不可被覆盖。",
            f"> 当前文案：{cur['prompt']}",
            "",
            "**可选人格**：",
        ]
        for i, (pid, label) in enumerate(self._options(), 1):
            if pid == CUSTOM_ID:
                short = ("你自己定义的人格" if self._custom_text
                         else "（还没有设置，发 `/persona set <文本>` 创建）")
            else:
                short = PRESETS[pid]["short"]
            mark = "  ← 当前" if pid == cur["id"] else ""
            lines.append(f"{i}. `{pid}` — {label} · {short}{mark}")
        lines += [
            "",
            "发 `/persona <编号|名字>` 切换；"
            f"`/persona set <文本>` 自定义并启用（≤{MAX_PERSONA_CHARS} 字）；"
            "`/persona reset` 回默认。",
        ]
        return "\n".join(lines)
