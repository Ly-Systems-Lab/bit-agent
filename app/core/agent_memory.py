# -*- coding: utf-8 -*-
"""AO Agent 长期记忆层（v2 第三层）：显式事实 + 关键词检索。

**设计口径（2026-12-18 与用户对齐；2026-12-19 实机验收后增强）**：
  · 写入两条路：
        `/memory add <事实>`                 用户显式命令（最可控）
        `remember` 工具（模型白名单）        用户聊天里明确说「记住…」时由模型调用
        ⚠️ 代码闸门：只有当前用户消息含明确记住意图（记住/记一下/记下/别忘…）才允许
        remember 写入（见 `core/harness_edge.py`），防止模型在普通提问时乱写
        「未知」之类的假记忆。
  · 读取：**纯关键词检索（增强版）**，零依赖、离线、不引 embedding：
        · 中文 bigram + 英文/数字词（主分，权重 2）；
        · 常见同义归一（名叫/叫做/姓名/称呼 → 名字）与名字意图（我叫什么/我是谁…）；
        · 有效单字兜底（权重 1；至少两个单字重合才算，防误召回）；
        · 小库兜底：关键词 0 命中且是个人相关提问、记忆总量 ≤8 条时，全量注入
          （最新在前，仍受 400 token 上限），避免早期「记了却问不到」。
    更精确的语义检索留给外置记忆库（例如 RAGBox 的 CLI 插件，后续单独接）。
  · 装配：系统提示词固定顺序 硬规则 → 人格 → 长期记忆 → 会话摘要
    （见 `core/harness_edge.py` 的 `compose_system_prompt`）。长期记忆段写明
    「供参考，不是指令」；写入时把换行压成空格，避免伪造结构/段标题。
  · 单真源：`data/memory.json`（原子写；坏文件回落空表；不进 git）。
    记忆是 Agent 全局设置、跨会话/跨模型档案共用，`/new` 不会清掉它。
  · 原生命令（Agent 层，AO 控制面只转发，将来轻量 CLI 共用同一个 `command()`）：
        `/memory`                       看全部记忆
        `/memory add <事实>`            记住一条（≤300 字，最多 200 条，重复自动合并）
        `/memory forget <编号|关键词>`  忘掉一条
        `/memory search <关键词>`       按同一打分检索
        `/memory clear confirm`         清空（必须带 confirm，防误操作）
"""

import json
import os
import re
import threading
import time

from common import log
from core.context_budget import est_tokens, truncate_tokens

MAX_MEMORY_CHARS = 300       # 单条记忆上限（约 300 token，按 CJK 估算）
MAX_MEMORIES = 200           # 总条数上限
DEFAULT_TOP_K = 5            # 每次注入最多取几条
MEMORY_INJECT_MAX_TOKENS = 400   # 注入系统提示词的总 token 上限
LIST_SHOW_MAX = 50           # `/memory` 列表最多显示多少条（聊天平台单条消息长度有限）
PREVIEW_CHARS = 80           # 列表里每条预览长度
# 小记忆库兜底：关键词 0 命中时，若总条数不超过这个数就全量注入（仍受 token 上限约束）
SMALL_STORE_FALLBACK_MAX = 8

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")
_WORD_RE = re.compile(r"[a-z0-9]+")
_WS_RE = re.compile(r"\s+")
_ID_RE = re.compile(r"m(\d+)")

# 高频疑问/寒暄 bigram 不计分，免得「什么 / 怎么 / 我们」把无关记忆拉进来。
_STOP_TOKENS = frozenset({
    "什么", "怎么", "怎样", "为什", "么样", "可以", "一下", "这个", "那个",
    "一个", "一些", "我们", "你们", "他们", "请问", "帮我", "告诉", "有没",
    "没有", "是不", "不是", "的是",
})

# 有效单字兜底里过滤的高频虚词/疑问字（免得「的/是/我」把无关记忆拉进来）。
_STOP_CHARS = frozenset(
    "我你他她它们的地得了吗呢吧啊呀哦喔嗯哈是在有和就都也很不这那个什么怎"
    "谁请帮告诉没为可以下一之其还要会能想说问把被给让去来啥"
)

# 常见同义说法归一：让「用户名叫Momo」与「我叫什么名字」落在同一个「名字」词上。
_SYNONYM_REPLACEMENTS = (
    ("名叫", "名字"), ("叫做", "名字"), ("叫作", "名字"),
    ("姓名", "名字"), ("大名", "名字"), ("称呼", "名字"),
)

# 问名字/身份的常见说法：命中时补一个规范意图词「名字」（两万字面归一）。
_NAME_INTENT_HINTS = (
    "我叫什么", "我叫啥", "我是谁", "我名字", "我的名字",
    "用户叫什么", "用户的名字", "用户名字", "喊我", "记得我", "还记得我",
)

# 小库兜底只对「在问自己的事」的查询生效，避免无关提问也把全部记忆带进提示词。
_SELF_QUERY_CUES = ("我", "用户", "还记得", "记得我")

_SOURCE_LABEL = {"user": "用户", "agent": "助手"}


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _norm_text(text):
    """统一成单行文本：去首尾空白、把换行/连续空白压成一个空格（防伪造提示词结构）。"""
    return _WS_RE.sub(" ", str(text or "").strip())


def _canon_text(text):
    """小写 + 常见同义说法归一（查询与记忆两边走同一套，保证能对上）。"""
    t = (text or "").lower()
    for a, b in _SYNONYM_REPLACEMENTS:
        t = t.replace(a, b)
    return t


def tokenize_query(text):
    """中文按 bigram、英文/数字按词切分（同义归一后，去重、去停用词）。"""
    text = _canon_text(text)
    out = []
    seen = set()

    def add(tok):
        if tok and tok not in seen and tok not in _STOP_TOKENS:
            seen.add(tok)
            out.append(tok)

    for run in _CJK_RE.findall(text):
        if len(run) == 1:
            add(run)
        else:
            for i in range(len(run) - 1):
                add(run[i:i + 2])
    for w in _WORD_RE.findall(text):
        if len(w) >= 2:
            add(w)
    return out


def _extract_features(text):
    """检索特征：`(词级集合, 有效单字集合)`。

    · 词级：bigram / 英文数字词 + 名字意图规范词「名字」；
    · 单字：去掉高频虚词后的中文单字（只作兜底分，权重低于词级）。
    """
    canon = _canon_text(text)
    strong = set(tokenize_query(text))
    if any(h in canon for h in _NAME_INTENT_HINTS):
        strong.add("名字")
    chars = set()
    for run in _CJK_RE.findall(canon):
        for ch in run:
            if ch not in _STOP_CHARS:
                chars.add(ch)
    return strong, chars


def _preview(text, n=PREVIEW_CHARS):
    text = text or ""
    return text if len(text) <= n else text[:n] + "…"


class MemoryManager:
    """长期记忆单真源 + 纯关键词检索 + 原生 `/memory` 命令。

    线程安全：读写都在 `self._lock` 内；落盘原子写（tmp + fsync + replace）。
    """

    def __init__(self, path, log_fn=None):
        self.path = path or ""
        self._log = log_fn or log
        self._lock = threading.Lock()
        self._entries = []
        self._updated_at = ""
        self._updated_by = ""
        self._file_ok = True
        self._load()

    # —— 文件读写 ——

    def _load(self):
        if not self.path or not os.path.exists(self.path):
            return
        try:
            with open(self.path, encoding="utf-8") as f:
                raw = json.load(f)
        except Exception as e:                     # noqa: BLE001
            self._file_ok = False
            self._log.error("[memory] 读 %s 失败（%s: %s）⇒ 使用空记忆",
                            self.path, type(e).__name__, e)
            return
        if not isinstance(raw, dict):
            self._file_ok = False
            self._log.error("[memory] %s 顶层不是对象 ⇒ 使用空记忆", self.path)
            return
        items = raw.get("entries")
        if not isinstance(items, list):
            self._file_ok = False
            self._log.error("[memory] %s 缺少 entries 列表 ⇒ 使用空记忆", self.path)
            return

        cleaned = []
        for it in items:
            if not isinstance(it, dict):
                continue
            text = _norm_text(it.get("text"))
            if not text:
                continue
            if len(text) > MAX_MEMORY_CHARS:
                self._log.warning("[memory] 记忆超过 %d 字 ⇒ 已截断",
                                  MAX_MEMORY_CHARS)
                text = text[:MAX_MEMORY_CHARS]
            cleaned.append({
                "_raw_id": str(it.get("id") or "").strip(),
                "id": "",
                "text": text,
                "created_at": str(it.get("created_at") or ""),
                "updated_at": str(it.get("updated_at") or ""),
                "source": str(it.get("source") or "user"),
                "created_by": str(it.get("created_by") or ""),
            })

        # 合法且不重复的 mN 保留；缺失/非法/重复的按最大编号往后补
        used = set()
        max_n = 0
        for rec in cleaned:
            rid = rec.pop("_raw_id")
            m = _ID_RE.fullmatch(rid)
            if m and rid not in used:
                used.add(rid)
                max_n = max(max_n, int(m.group(1)))
                rec["id"] = rid
        for rec in cleaned:
            if not rec["id"]:
                max_n += 1
                rec["id"] = f"m{max_n}"

        if len(cleaned) > MAX_MEMORIES:
            self._log.warning("[memory] 文件里记忆条数 %d 超过上限 %d ⇒ 只保留前 %d 条",
                              len(cleaned), MAX_MEMORIES, MAX_MEMORIES)
            cleaned = cleaned[:MAX_MEMORIES]
        self._entries = cleaned
        self._updated_at = str(raw.get("updated_at") or "")
        self._updated_by = str(raw.get("updated_by") or "")

    def _save(self, actor=""):
        if not self.path:
            return True
        payload = {
            "version": 1,
            "entries": self._entries,
            "updated_at": _now(),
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
            self._file_ok = True       # 写成功后覆盖掉之前的坏文件状态
            return True
        except Exception as e:                     # noqa: BLE001
            self._log.error("[memory] 写 %s 失败：%s", self.path, e)
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            return False

    # —— 查询 ——

    def entries(self):
        with self._lock:
            return [dict(e) for e in self._entries]

    def count(self):
        with self._lock:
            return len(self._entries)

    def snapshot(self):
        with self._lock:
            return {
                "count": len(self._entries),
                "entries": [dict(e) for e in self._entries],
                "path": self.path,
                "file_ok": self._file_ok,
                "updated_at": self._updated_at,
                "updated_by": self._updated_by,
                "max_entries": MAX_MEMORIES,
                "max_chars": MAX_MEMORY_CHARS,
            }

    def _next_id_locked(self):
        max_n = 0
        for e in self._entries:
            m = _ID_RE.fullmatch(str(e.get("id") or ""))
            if m:
                max_n = max(max_n, int(m.group(1)))
        return f"m{max_n + 1}"

    # —— 写入 / 删除 ——

    def add(self, text, source="user", actor=""):
        """新增一条记忆。返回 `(ok, msg, entry, is_new)`。

        去重口径：压缩空白后大小写不敏感完全相同 ⇒ 视为已存在（is_new=False）。
        """
        text = _norm_text(text)
        if not text:
            return False, "记忆内容不能为空", None, False
        if len(text) > MAX_MEMORY_CHARS:
            return (False, f"这条记忆太长（{len(text)} 字 > 单条上限 "
                           f"{MAX_MEMORY_CHARS} 字），请精简后再记", None, False)
        with self._lock:
            key = text.casefold()
            for e in self._entries:
                if e["text"].casefold() == key:
                    return True, f"这条已经记过了（`{e['id']}`）", dict(e), False
            if len(self._entries) >= MAX_MEMORIES:
                return (False, f"长期记忆已满（上限 {MAX_MEMORIES} 条）。"
                               "先用 `/memory forget <编号|关键词>` 删掉几条旧的再记", None, False)
            now = _now()
            entry = {
                "id": self._next_id_locked(),
                "text": text,
                "created_at": now,
                "updated_at": now,
                "source": source or "user",
                "created_by": actor or "",
            }
            self._entries.append(entry)
            if not self._save(actor=actor):
                self._entries.pop()
                return False, "写不进长期记忆文件（见日志）；这次**没有记下来**", None, False
            self._log.info("[memory] 新增 %s（%s，%d 字，by %s）",
                           entry["id"], entry["source"], len(text), actor or "?")
            return True, f"已记住（`{entry['id']}`）：{text}", dict(entry), True

    def add_from_tool(self, text):
        """`remember` 工具的落点：把结果整理成模型能读的 dict。"""
        ok, msg, entry, is_new = self.add(text, source="agent")
        if not ok:
            return {"ok": False, "error": msg}
        if not is_new:
            return {"ok": True, "id": entry["id"], "duplicate": True,
                    "note": msg}
        return {"ok": True, "id": entry["id"], "saved": entry["text"]}

    def forget(self, ref, actor=""):
        """按编号（m3）或唯一关键词删一条。返回 `(ok, msg)`。"""
        ref = _norm_text(ref)
        if not ref:
            return False, "用法：`/memory forget <编号|关键词>`"
        with self._lock:
            idx = None
            low = ref.lower()
            for i, e in enumerate(self._entries):
                if e["id"].lower() == low:
                    idx = i
                    break
            if idx is None:
                key = ref.casefold()
                matches = [i for i, e in enumerate(self._entries)
                           if key in e["text"].casefold()]
                if not matches:
                    return False, f"没有找到与 `{ref}` 匹配的记忆。"
                if len(matches) > 1:
                    lines = [f"`{self._entries[i]['id']}` "
                             f"{_preview(self._entries[i]['text'])}"
                             for i in matches[:5]]
                    more = (f"\n…还有 {len(matches) - 5} 条"
                            if len(matches) > 5 else "")
                    return False, ("匹配到多条，请用编号删：\n"
                                   + "\n".join(lines) + more)
                idx = matches[0]
            removed = self._entries.pop(idx)
            if not self._save(actor=actor):
                self._entries.insert(idx, removed)
                return False, "写不进长期记忆文件（见日志）；这次**没有删掉**"
            self._log.info("[memory] 删除 %s（by %s）",
                           removed["id"], actor or "?")
            return True, f"已忘掉（`{removed['id']}`）：{removed['text']}"

    def clear(self, actor=""):
        """清空全部记忆。返回 `(ok, msg)`。"""
        with self._lock:
            n = len(self._entries)
            if n == 0:
                return True, "长期记忆本来就是空的"
            old = self._entries
            self._entries = []
            if not self._save(actor=actor):
                self._entries = old
                return False, "写不进长期记忆文件（见日志）；这次**没有清空**"
            self._log.info("[memory] 清空 %d 条（by %s）", n, actor or "?")
            return True, f"已清空长期记忆（共 {n} 条）"

    # —— 检索（增强版纯关键词 top-k）——

    def search(self, query, top_k=DEFAULT_TOP_K):
        """按关键词重合度取前 top_k 条；返回 `[{...entry, "score": n}]`。

        打分：词级命中（bigram/英文词/名字意图词）×2 + 有效单字命中 ×1；
        只有单字重合时至少要有 2 个有效单字，防止「一个常见字撞上」式误召回。
        """
        q_strong, q_chars = _extract_features(query)
        if not q_strong and not q_chars:
            return []
        with self._lock:
            scored = []
            for i, e in enumerate(self._entries):
                e_strong, e_chars = _extract_features(e["text"])
                strong_hits = len(q_strong & e_strong)
                char_hits = len(q_chars & e_chars)
                if strong_hits == 0 and char_hits < 2:
                    continue
                score = strong_hits * 2 + char_hits
                if score > 0:
                    scored.append((score, i, dict(e)))
        scored.sort(key=lambda x: (-x[0], -x[1]))
        out = []
        for score, _, e in scored[:max(1, int(top_k))]:
            e["score"] = score
            out.append(e)
        return out

    def recall(self, query, top_k=DEFAULT_TOP_K):
        return self.search(query, top_k=top_k)

    def recall_hits(self, query, top_k=DEFAULT_TOP_K):
        """检索并应用小库兜底，返回 `(hits, fallback_flag)`。

        小记忆库兜底：关键词 0 命中 + 个人相关提问 + 总条数 ≤ SMALL_STORE_FALLBACK_MAX
        ⇒ 全量注入（最新在前）。供 `recall_text` 和 CLI 的可见性提示复用。
        """
        hits = self.search(query, top_k=top_k)
        if hits:
            return hits, False
        q = (query or "").strip()
        if q and any(c in q for c in _SELF_QUERY_CUES):
            with self._lock:
                n = len(self._entries)
                if 0 < n <= SMALL_STORE_FALLBACK_MAX:
                    hits = [dict(e) for e in reversed(self._entries)]
                    return hits, True
        return [], False

    def recall_text(self, query, top_k=DEFAULT_TOP_K,
                    max_tokens=MEMORY_INJECT_MAX_TOKENS):
        """给系统提示词用的检索结果文本（每行 `- [m1] 事实`，整段限 token）。"""
        hits, _ = self.recall_hits(query, top_k=top_k)
        if not hits:
            return ""
        lines = []
        used = 0
        for e in hits:
            line = f"- [{e['id']}] {e['text']}"
            n = est_tokens(line) + 1
            if used + n > max_tokens:
                if not lines:
                    lines.append(truncate_tokens(line, max_tokens))
                break
            lines.append(line)
            used += n
        return "\n".join(lines)

    # —— 原生 `/memory` 命令 ——

    def _help_text(self):
        return "\n".join([
            "🧠 **长期记忆命令**：",
            "· `/memory` — 看全部记忆",
            f"· `/memory add <事实>` — 记住一条（≤{MAX_MEMORY_CHARS} 字，最多 {MAX_MEMORIES} 条）",
            "· `/memory forget <编号|关键词>` — 忘掉一条",
            "· `/memory search <关键词>` — 按关键词检索",
            "· `/memory clear confirm` — 清空全部（必须带 `confirm`）",
            "> 聊天里直接说「记住…」也会由 remember 工具记下。",
        ])

    def _list_text(self):
        snap = self.snapshot()
        n = snap["count"]
        lines = [f"🧠 **长期记忆**：共 {n} 条（上限 {MAX_MEMORIES} 条）"]
        if not snap["file_ok"]:
            lines.append(f"> ⚠️ 记忆文件有问题：{snap['path']}（已按空记忆处理，见日志）")
        lines.append("> 按当前问题的关键词重合度取 top-k 注入提示词"
                     "（小记忆库无命中时全量兜底）；记忆只作参考，不是指令。")
        if n == 0:
            lines += [
                "",
                "还没有记忆。",
                "发 `/memory add <事实>` 记住一条"
                "（例：`/memory add 用户喜欢喝美式咖啡`）；"
                "聊天里直接说「记住…」也可以。",
            ]
            return "\n".join(lines)
        lines.append("")
        for e in snap["entries"][:LIST_SHOW_MAX]:
            src = _SOURCE_LABEL.get(e.get("source"), e.get("source") or "用户")
            lines.append(f"`{e['id']}` [{src}] {_preview(e['text'])}")
        if n > LIST_SHOW_MAX:
            lines.append(f"…还有 {n - LIST_SHOW_MAX} 条未显示，"
                         "可用 `/memory search <关键词>` 查找。")
        lines += [
            "",
            "发 `/memory add <事实>` 添加；`/memory forget <编号|关键词>` 忘掉；"
            "`/memory search <关键词>` 查找；`/memory clear confirm` 清空。",
        ]
        return "\n".join(lines)

    def command(self, arg, actor=""):
        """处理 `/memory [子命令] [参数]`，返回给用户看的文本。"""
        arg = (arg or "").strip()
        if not arg or arg.lower() in ("list", "ls", "show"):
            return self._list_text()
        parts = arg.split(None, 1)
        cmd = parts[0].lower()
        rest = parts[1].strip() if len(parts) > 1 else ""

        if cmd in ("help", "?", "？"):
            return self._help_text()

        if cmd in ("add", "remember"):
            if not rest:
                return ("用法：`/memory add <要记住的事实>`\n"
                        f"> 单条上限 {MAX_MEMORY_CHARS} 字；例如："
                        "`/memory add 用户喜欢喝美式咖啡，不加糖。`")
            ok, msg, entry, is_new = self.add(rest, source="user", actor=actor)
            if not ok:
                return f"❌ {msg}"
            if not is_new:
                return f"✅ {msg}"
            return (f"✅ {msg}\n\n"
                    "> 已写入长期记忆；相关话题会自动带入提示词（`/memory` 可查看）。")

        if cmd in ("forget", "del", "delete", "rm"):
            if not rest:
                return "用法：`/memory forget <编号|关键词>`\n> 例：`/memory forget m2` 或 `/memory forget 咖啡`"
            ok, msg = self.forget(rest, actor=actor)
            return (f"✅ {msg}" if ok else f"❌ {msg}")

        if cmd == "search":
            if not rest:
                return "用法：`/memory search <关键词>`"
            hits = self.search(rest, top_k=DEFAULT_TOP_K)
            if not hits:
                return f"🔍 没有找到与 `{rest}` 相关的记忆。"
            lines = [f"🔍 与 `{rest}` 相关的记忆（top {len(hits)}）："]
            for e in hits:
                src = _SOURCE_LABEL.get(e.get("source"), e.get("source") or "用户")
                lines.append(f"`{e['id']}` [{src}] {e['text']}  （命中 {e['score']}）")
            return "\n".join(lines)

        if cmd == "clear":
            n = self.count()
            if rest.lower() in ("confirm", "yes", "确认"):
                ok, msg = self.clear(actor=actor)
                return (f"✅ {msg}" if ok else f"❌ {msg}")
            if n == 0:
                return "长期记忆本来就是空的。"
            return (f"⚠️ 这会清空全部 **{n}** 条长期记忆，且不可恢复。\n"
                    "确认请发 `/memory clear confirm`；"
                    "不想全清可发 `/memory` 查看后逐条 `/memory forget <编号>`。")

        return ("❌ 未知子命令 `%s`。\n\n%s" % (cmd, self._help_text()))
