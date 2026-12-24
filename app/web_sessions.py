# -*- coding: utf-8 -*-
"""比特 Web 控制台会话持久化（只服务 Web 入口，不动平台桥）。

存储放在 `data/` 下（手机端由 Android 壳绑定到持久目录），本机卸载 App 之前
会一直保留：
  · `data/web_sessions.db`  会话列表 / 规范化模型历史 / 摘要 / 界面展示记录
  · `data/web_uploads/`     Web 上传的图片原图（不混进平台的临时收件清理）

设计要点：
  · 每个会话保存**两套**内容：
      1. `history_json` / `summary`：模型上下文（切回旧会话后能接着聊）；
      2. `messages_json`：界面气泡（用户消息 / 最终回复 / 命令输出 / 图片元数据），
         用于刷新页面或切换会话时还原界面，不把工具内部中间过程直接摊给用户。
  · 只保留最近 `MAX_SESSIONS` 个会话（默认 50）；超出时删最旧的会话及其图片。
  · 每次操作单独开关 SQLite 连接，避免 Windows 上长连接占住文件句柄。
"""

import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager

MAX_SESSIONS = 50
ATTACHMENT_ID_RE = re.compile(r"^[0-9a-f]{24}$")


def new_session_id():
    return "web-" + uuid.uuid4().hex[:16]


def _load_json(raw, default):
    try:
        val = json.loads(raw) if raw else default
        return val if isinstance(val, type(default)) else default
    except Exception:                              # noqa: BLE001
        return default


def _derive_title(entries, hint=None):
    cand = str(hint or "").strip()
    if not cand:
        for ent in entries or ():
            if not isinstance(ent, dict) or ent.get("role") != "user":
                continue
            cand = str(ent.get("text") or "").strip()
            if not cand and ent.get("image"):
                cand = "图片消息"
            if cand:
                break
    cand = " ".join(cand.split())
    return cand[:30] if cand else "新会话"


def _sanitize_name(name, ext):
    raw = str(name or "").replace("\\", "/").rsplit("/", 1)[-1]
    raw = "".join(ch for ch in raw if ord(ch) >= 32 and ord(ch) != 127).strip()
    if not raw:
        return "image" + (ext or "")
    if ext and not raw.lower().endswith(ext.lower()):
        raw += ext
    return raw[:80]


class WebSessionStore:
    """Web 会话与上传图片的本地 SQLite 存储。"""

    def __init__(self, root, max_sessions=MAX_SESSIONS, log_fn=None):
        self.root = os.path.abspath(root)
        self.data_dir = os.path.join(self.root, "data")
        self.db_path = os.path.join(self.data_dir, "web_sessions.db")
        self.upload_dir = os.path.join(self.data_dir, "web_uploads")
        try:
            self.max_sessions = max(1, int(max_sessions))
        except (TypeError, ValueError):
            self.max_sessions = MAX_SESSIONS
        self._lock = threading.Lock()
        self._log = log_fn or logging.getLogger("web")
        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(self.upload_dir, exist_ok=True)
        self._init_db()

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self):
        with self._lock, self._conn() as conn:
            conn.executescript("""
            CREATE TABLE IF NOT EXISTS web_sessions(
                session_id TEXT PRIMARY KEY,
                title TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                history_json TEXT NOT NULL DEFAULT '[]',
                summary TEXT NOT NULL DEFAULT '',
                messages_json TEXT NOT NULL DEFAULT '[]'
            );
            CREATE TABLE IF NOT EXISTS web_attachments(
                id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                filename TEXT NOT NULL,
                mime TEXT NOT NULL,
                original_name TEXT NOT NULL DEFAULT '',
                size INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS web_meta(
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL DEFAULT ''
            );
            """)
        self.prune_orphan_uploads()

    # ---------------- 当前会话指针 ----------------

    def get_current(self):
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT value FROM web_meta WHERE key='current_session_id'"
            ).fetchone()
        return (row["value"] if row else "") or ""

    def set_current(self, session_id):
        if not session_id:
            return
        with self._lock, self._conn() as conn:
            conn.execute(
                "INSERT INTO web_meta(key, value) VALUES('current_session_id', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(session_id),))

    # ---------------- 会话 ----------------

    def has_session(self, session_id):
        if not session_id:
            return False
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT 1 FROM web_sessions WHERE session_id=?",
                (str(session_id),)).fetchone()
        return row is not None

    def get_session(self, session_id):
        if not session_id:
            return None
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT session_id, title, created_at, updated_at, history_json, "
                "summary, messages_json FROM web_sessions WHERE session_id=?",
                (str(session_id),)).fetchone()
        if row is None:
            return None
        return {
            "id": row["session_id"],
            "title": row["title"] or "新会话",
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "history": _load_json(row["history_json"], []),
            "summary": row["summary"] or "",
            "messages": _load_json(row["messages_json"], []),
        }

    def get_messages(self, session_id):
        rec = self.get_session(session_id)
        return list(rec.get("messages") or []) if rec else []

    def title_of(self, session_id):
        rec = self.get_session(session_id)
        return rec["title"] if rec else ""

    def list_sessions(self, limit=None):
        try:
            n = max(1, int(limit or self.max_sessions))
        except (TypeError, ValueError):
            n = self.max_sessions
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                "SELECT session_id, title, created_at, updated_at, messages_json "
                "FROM web_sessions ORDER BY updated_at DESC, created_at DESC LIMIT ?",
                (n,)).fetchall()
        out = []
        for row in rows:
            msgs = _load_json(row["messages_json"], [])
            out.append({
                "id": row["session_id"],
                "title": row["title"] or "新会话",
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "count": len(msgs),
            })
        return out

    def add_messages(self, session_id, entries, title_hint=None,
                     history=None, summary=None):
        """追加界面消息；可同时更新模型上下文。返回是否写入了记录。"""
        sid = str(session_id or "").strip()
        if not sid:
            return False
        entries = [e for e in (entries or []) if isinstance(e, dict)]
        now = time.time()
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT title, history_json, summary, messages_json "
                "FROM web_sessions WHERE session_id=?", (sid,)).fetchone()
            if row is not None:
                messages = _load_json(row["messages_json"], []) + entries
                title = row["title"] or _derive_title(entries, title_hint)
                hist_json = (json.dumps(history, ensure_ascii=False)
                             if history is not None else row["history_json"])
                summ = summary if summary is not None else (row["summary"] or "")
                conn.execute(
                    "UPDATE web_sessions SET title=?, updated_at=?, history_json=?, "
                    "summary=?, messages_json=? WHERE session_id=?",
                    (title, now, hist_json, summ,
                     json.dumps(messages, ensure_ascii=False), sid))
            else:
                if not entries and not history:
                    return False
                title = _derive_title(entries, title_hint)
                conn.execute(
                    "INSERT INTO web_sessions(session_id, title, created_at, "
                    "updated_at, history_json, summary, messages_json) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (sid, title, now, now,
                     json.dumps(history or [], ensure_ascii=False),
                     summary or "",
                     json.dumps(entries, ensure_ascii=False)))
            self._prune_locked(conn, protect_sid=sid)
        return True

    def delete_session(self, session_id):
        sid = str(session_id or "").strip()
        if not sid:
            return False
        with self._lock, self._conn() as conn:
            exists = conn.execute(
                "SELECT 1 FROM web_sessions WHERE session_id=?", (sid,)).fetchone()
            if not exists:
                # 清一下可能存在的未发送上传图片
                self._delete_session_attachments_locked(conn, sid)
                return False
            self._delete_locked(conn, sid)
        return True

    def _prune_locked(self, conn, protect_sid=None):
        rows = conn.execute(
            "SELECT session_id FROM web_sessions "
            "ORDER BY updated_at DESC, created_at DESC").fetchall()
        ids = [r["session_id"] for r in rows]
        keep = set(ids[:self.max_sessions])
        if protect_sid and protect_sid not in keep:
            keep.add(protect_sid)
            if len(keep) > self.max_sessions and ids:
                for sid in reversed(ids):
                    if sid != protect_sid and sid in keep:
                        keep.discard(sid)
                        break
        for sid in ids:
            if sid not in keep:
                self._delete_locked(conn, sid)

    def _delete_locked(self, conn, sid):
        conn.execute("DELETE FROM web_sessions WHERE session_id=?", (sid,))
        self._delete_session_attachments_locked(conn, sid)

    def _delete_session_attachments_locked(self, conn, sid):
        rows = conn.execute(
            "SELECT id, filename FROM web_attachments WHERE session_id=?",
            (str(sid),)).fetchall()
        if rows:
            conn.execute("DELETE FROM web_attachments WHERE session_id=?",
                         (str(sid),))
        for row in rows:
            fn = row["filename"] or ""
            if not fn or os.path.basename(fn) != fn:
                continue
            path = os.path.join(self.upload_dir, fn)
            try:
                if os.path.isfile(path):
                    os.remove(path)
            except OSError as e:
                self._log.warning("[web] 删除会话图片失败 %s: %s", path, e)

    # ---------------- 上传图片 ----------------

    def save_upload(self, session_id, data, mime, ext, original_name=""):
        if not isinstance(data, (bytes, bytearray)) or not data:
            raise ValueError("图片内容为空")
        if not ext or not ext.startswith(".") or len(ext) > 8:
            raise ValueError("图片扩展名不合法")
        aid = secrets.token_hex(12)
        filename = aid + ext
        path = os.path.join(self.upload_dir, filename)
        tmp = path + ".part"
        with open(tmp, "wb") as f:
            f.write(bytes(data))
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
        now = time.time()
        name = _sanitize_name(original_name, ext)
        try:
            with self._lock, self._conn() as conn:
                conn.execute(
                    "INSERT INTO web_attachments(id, session_id, filename, mime, "
                    "original_name, size, created_at) VALUES(?,?,?,?,?,?,?)",
                    (aid, str(session_id or ""), filename, str(mime or ""),
                     name, len(data), now))
        except Exception:
            try:
                os.remove(path)
            except OSError:
                pass
            raise
        return {"id": aid, "mime": str(mime or ""), "name": name,
                "size": len(data), "created_at": now}

    def get_attachment(self, attachment_id):
        aid = str(attachment_id or "").strip()
        if not ATTACHMENT_ID_RE.match(aid):
            return None
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT id, session_id, filename, mime, original_name, size, "
                "created_at FROM web_attachments WHERE id=?", (aid,)).fetchone()
        if row is None:
            return None
        fn = row["filename"] or ""
        if not fn or os.path.basename(fn) != fn:
            return None
        path = os.path.join(self.upload_dir, fn)
        if not os.path.isfile(path):
            return None
        meta = {
            "id": row["id"],
            "session_id": row["session_id"],
            "mime": row["mime"] or "application/octet-stream",
            "name": row["original_name"] or fn,
            "size": int(row["size"] or 0),
            "created_at": row["created_at"],
        }
        return meta, path

    def prune_orphan_uploads(self, max_age=86400):
        """清掉没有关联到任何已保存会话、且放置超过 max_age 的上传图片。"""
        cutoff = time.time() - max_age
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                "SELECT a.id, a.filename FROM web_attachments a "
                "WHERE a.created_at < ? AND NOT EXISTS ("
                "  SELECT 1 FROM web_sessions s WHERE s.session_id=a.session_id)",
                (cutoff,)).fetchall()
            if not rows:
                return 0
            conn.executemany("DELETE FROM web_attachments WHERE id=?",
                             [(r["id"],) for r in rows])
        for row in rows:
            fn = row["filename"] or ""
            if not fn or os.path.basename(fn) != fn:
                continue
            try:
                path = os.path.join(self.upload_dir, fn)
                if os.path.isfile(path):
                    os.remove(path)
            except OSError:
                pass
        return len(rows)
