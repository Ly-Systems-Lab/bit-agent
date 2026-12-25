# -*- coding: utf-8 -*-
"""移动端更新检查：读取固定版本清单，比较 versionCode。

设计口径（用户 2026-12-25 认可）：
  · 正式下载渠道 GitHub 为主、Gitee 为镜像；清单是仓库里的固定 JSON：
    `mobile/update.json`，字段 `versionCode` / `versionName` /
    `downloadUrl` / 可选 `mirrorUrl` / 可选 `notes`。
  · 启动时由 Web 前端后台请求 `/api/update?version_code=…`，本模块依次尝试
    GitHub → Gitee 拉清单；拿不到 / 格式不对就静默失败（不影响正常使用）。
  · 只负责"有没有新版 + 下载地址"，不自动下载、不自动安装；点击由
    WebView/系统浏览器打开下载链接。
  · 成功后内存缓存 10 分钟，避免前端刷新或状态轮询反复打外网。

⚠️ 本模块不依赖平台层、不读 `.env`；测试可注入 `opener` / `urls`。
"""

import json
import logging
import threading
import time
import urllib.request

log = logging.getLogger("update")

GITHUB_MANIFEST_URL = (
    "https://raw.githubusercontent.com/Ly-Systems-Lab/bit-agent/"
    "main/mobile/update.json"
)
GITEE_MANIFEST_URL = (
    "https://gitee.com/LY115LY/bit-agent/raw/main/mobile/update.json"
)
MANIFEST_URLS = (("github", GITHUB_MANIFEST_URL), ("gitee", GITEE_MANIFEST_URL))

REQUEST_TIMEOUT_SEC = 3.5
CACHE_TTL_SEC = 600.0
MAX_MANIFEST_BYTES = 64 * 1024
_HTTP_SCHEMES = ("http", "https")

_cache_lock = threading.Lock()
_cache = {"ts": 0.0, "manifest": None}


def _valid_url(url):
    try:
        from urllib.parse import urlparse
        p = urlparse(str(url or "").strip())
    except Exception:                              # noqa: BLE001
        return False
    return p.scheme in _HTTP_SCHEMES and bool(p.netloc)


def _http_get(url, timeout):
    req = urllib.request.Request(
        url, headers={"User-Agent": "bit-agent-update-check",
                      "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(MAX_MANIFEST_BYTES + 1)


def _normalize_manifest(obj):
    """校验并收敛清单；不合法抛 ValueError（错误信息只描述字段，不含密钥）。"""
    if not isinstance(obj, dict):
        raise ValueError("清单必须是 JSON 对象")
    vc = obj.get("versionCode")
    if isinstance(vc, bool):
        raise ValueError("versionCode 不合法")
    try:
        vc = int(vc)
    except (TypeError, ValueError):
        raise ValueError("versionCode 必须是整数")
    if vc <= 0:
        raise ValueError("versionCode 必须大于 0")

    name = str(obj.get("versionName") or "").strip()
    if not name:
        raise ValueError("缺少 versionName")

    # 主字段 downloadUrl；兼容旧写法 apkUrl
    download = str(obj.get("downloadUrl") or obj.get("apkUrl") or "").strip()
    if not _valid_url(download):
        raise ValueError("downloadUrl 必须是 http:// 或 https:// 地址")
    mirror = str(obj.get("mirrorUrl") or "").strip()
    if mirror and not _valid_url(mirror):
        mirror = ""
    notes = str(obj.get("notes") or "").strip()[:300]
    return {
        "versionCode": vc,
        "versionName": name,
        "downloadUrl": download,
        "mirrorUrl": mirror,
        "notes": notes,
    }


def fetch_latest(urls=None, timeout=REQUEST_TIMEOUT_SEC, opener=None):
    """按顺序尝试清单地址，返回规范化后的清单 dict（含 source/manifestUrl）。

    全部失败抛 RuntimeError；调用方据此静默忽略。
    """
    targets = tuple(urls) if urls is not None else MANIFEST_URLS
    getter = opener or _http_get
    errors = []
    for source, url in targets:
        try:
            raw = getter(url, timeout)
            if isinstance(raw, bytes):
                if len(raw) > MAX_MANIFEST_BYTES:
                    raise ValueError("清单过大")
                raw = raw.decode("utf-8-sig")
            obj = json.loads(raw)
            manifest = _normalize_manifest(obj)
            manifest["source"] = source
            manifest["manifestUrl"] = url
            return manifest
        except Exception as e:                     # noqa: BLE001
            errors.append(f"{source}: {type(e).__name__}: {e}")
    raise RuntimeError("；".join(errors))


def fetch_latest_cached(urls=None, timeout=REQUEST_TIMEOUT_SEC, opener=None,
                        use_cache=True):
    if not use_cache:
        return fetch_latest(urls=urls, timeout=timeout, opener=opener)
    now = time.time()
    with _cache_lock:
        if _cache["manifest"] is not None and now - _cache["ts"] < CACHE_TTL_SEC:
            return dict(_cache["manifest"])
    manifest = fetch_latest(urls=urls, timeout=timeout, opener=opener)
    with _cache_lock:
        _cache["ts"] = time.time()
        _cache["manifest"] = dict(manifest)
    return manifest


def clear_cache():
    with _cache_lock:
        _cache["ts"] = 0.0
        _cache["manifest"] = None


def check_for_update(current_version_code, urls=None,
                     timeout=REQUEST_TIMEOUT_SEC, opener=None, use_cache=True):
    """比较当前 versionCode 与最新清单。

    返回 `{ok, has_update, current_version_code?, latest?, error?}`；
    网络/清单失败永远返回 ok=False，不抛异常（前端据此安静忽略）。
    """
    try:
        cur = int(current_version_code)
    except (TypeError, ValueError):
        return {"ok": False, "has_update": False, "error": "当前版本号不合法"}
    if cur <= 0:
        return {"ok": False, "has_update": False, "error": "当前版本号不合法"}
    try:
        latest = fetch_latest_cached(urls=urls, timeout=timeout, opener=opener,
                                     use_cache=use_cache)
    except Exception as e:                         # noqa: BLE001
        log.warning("[update] 获取版本清单失败：%s", e)
        return {"ok": False, "has_update": False,
                "error": "检查更新失败（网络不可用或版本清单缺失）"}
    return {
        "ok": True,
        "has_update": latest["versionCode"] > cur,
        "current_version_code": cur,
        "latest": latest,
    }
