"""检查更新（固定版本清单）的离线单测：解析 / 主备回退 / 比较 / 缓存。

用法： .venv/Scripts/python.exe -X utf8 tools/test_update_check.py
不发真实网络请求。
"""

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "app"))

import update_check as uc  # noqa: E402

FAIL = []


def check(name, cond, extra=""):
    print(f"  {'✅' if cond else '❌'} {name}" + (f"  {extra}" if extra else ""))
    if not cond:
        FAIL.append(name)


GOOD = {
    "versionCode": 15,
    "versionName": "0.2.3",
    "downloadUrl": "https://github.com/Ly-Systems-Lab/bit-agent/releases/download/mobile-0.2.3/bit-agent-0.2.3.apk",
    "mirrorUrl": "https://gitee.com/LY115LY/bit-agent/releases/download/mobile-0.2.3/bit-agent-0.2.3.apk",
    "notes": "修复飞书流式回复与配置分组",
}


def test_manifest_fallback():
    print("\n== 清单读取：GitHub 主 + Gitee 镜像回退 ==")
    calls = []

    def opener(url, timeout):
        calls.append(url)
        if "github" in url:
            raise OSError("github unreachable")
        return json.dumps(GOOD, ensure_ascii=False).encode("utf-8")

    m = uc.fetch_latest(timeout=0.1, opener=opener)
    check("GitHub 失败后读 Gitee", m["source"] == "gitee"
          and m["manifestUrl"] == uc.GITEE_MANIFEST_URL and len(calls) == 2,
          f"{m.get('source')} {calls}")
    check("字段规范化", m["versionCode"] == 15 and m["versionName"] == "0.2.3"
          and m["downloadUrl"].endswith(".apk") and m["mirrorUrl"].endswith(".apk"))
    check("notes 原样保留", m["notes"] == GOOD["notes"])

    # GitHub 正常时不访问 Gitee
    calls.clear()
    m2 = uc.fetch_latest(opener=lambda url, timeout: json.dumps(GOOD).encode())
    check("GitHub 正常时只请求一次", m2["source"] == "github" and len(calls) == 0)

    # 兼容 apkUrl 旧字段
    alt = dict(GOOD)
    alt.pop("downloadUrl")
    alt["apkUrl"] = GOOD["downloadUrl"]
    m3 = uc.fetch_latest(opener=lambda url, timeout: json.dumps(alt).encode())
    check("兼容 apkUrl 字段", m3["downloadUrl"] == GOOD["downloadUrl"])


def test_manifest_invalid():
    print("\n== 清单校验：坏清单不报假更新 ==")
    bad_cases = [
        ("非对象", []),
        ("versionCode 非整数", dict(GOOD, versionCode="abc")),
        ("versionCode=0", dict(GOOD, versionCode=0)),
        ("缺 versionName", dict(GOOD, versionName="")),
        ("downloadUrl 非 http", dict(GOOD, downloadUrl="ftp://x/a.apk")),
    ]
    for name, obj in bad_cases:
        try:
            uc.fetch_latest(opener=lambda url, timeout, o=obj: json.dumps(o).encode())
            check(name + " ⇒ 被拒", False)
        except Exception:
            check(name + " ⇒ 被拒", True)

    # 主地址清单坏了 ⇒ 试镜像
    calls = []

    def opener(url, timeout):
        calls.append(url)
        if "github" in url:
            return b'{"versionCode": "bad"}'
        return json.dumps(GOOD).encode()

    m = uc.fetch_latest(opener=opener)
    check("主清单格式坏 ⇒ 自动用镜像", m["source"] == "gitee" and len(calls) == 2)

    try:
        uc.fetch_latest(opener=lambda url, timeout: b"not json")
        check("全部失败抛异常", False)
    except Exception:
        check("全部失败抛异常", True)


def test_check_compare():
    print("\n== 版本比较 / 静默失败 ==")
    opener = lambda url, timeout: json.dumps(GOOD, ensure_ascii=False).encode()
    r = uc.check_for_update(14, opener=opener, use_cache=False)
    check("14 < 15 ⇒ 有更新", r["ok"] and r["has_update"] is True
          and r["current_version_code"] == 14 and r["latest"]["versionCode"] == 15)
    r2 = uc.check_for_update(15, opener=opener, use_cache=False)
    check("15 == 15 ⇒ 无更新", r2["ok"] and r2["has_update"] is False)
    r3 = uc.check_for_update(16, opener=opener, use_cache=False)
    check("16 > 15 ⇒ 无更新", r3["ok"] and r3["has_update"] is False)
    r4 = uc.check_for_update("14", opener=opener, use_cache=False)
    check("字符串版本号也接受", r4["ok"] and r4["has_update"] is True)
    r5 = uc.check_for_update("bad", opener=opener, use_cache=False)
    check("非法当前版本 ⇒ ok=False", not r5["ok"] and not r5["has_update"])
    r6 = uc.check_for_update(
        14, opener=lambda url, timeout: (_ for _ in ()).throw(OSError("down")),
        use_cache=False)
    check("网络失败 ⇒ ok=False 且不抛异常", not r6["ok"] and not r6["has_update"]
          and r6.get("error"))


def test_cache():
    print("\n== 缓存：10 分钟内不反复请求 ==")
    uc.clear_cache()
    n = [0]

    def opener(url, timeout):
        n[0] += 1
        return json.dumps(GOOD).encode()

    a = uc.fetch_latest_cached(opener=opener, use_cache=True)
    b = uc.fetch_latest_cached(opener=opener, use_cache=True)
    check("第二次命中缓存", n[0] == 1 and a["versionCode"] == b["versionCode"])
    uc.clear_cache()
    c = uc.fetch_latest_cached(opener=opener, use_cache=True)
    check("清缓存后重新请求", n[0] == 2 and c["versionCode"] == 15)


def test_repo_manifest():
    print("\n== 仓库内 mobile/update.json ==")
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(root, "mobile", "update.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            obj = json.load(f)
    except Exception as e:                         # noqa: BLE001
        check("仓库清单可读取", False, str(e))
        return
    m = uc._normalize_manifest(obj)
    check("仓库清单字段合法",
          m["versionCode"] > 0 and bool(m["versionName"])
          and bool(m["downloadUrl"]) and bool(m["mirrorUrl"]),
          f"vc={m['versionCode']} name={m['versionName']}")
    check("主下载 GitHub / 镜像 Gitee / 同一安装包",
          m["downloadUrl"].startswith("https://github.com/Ly-Systems-Lab/bit-agent/releases/download/")
          and m["mirrorUrl"].startswith("https://gitee.com/LY115LY/bit-agent/releases/download/")
          and m["downloadUrl"].rsplit("/", 1)[-1] == m["mirrorUrl"].rsplit("/", 1)[-1],
          m["downloadUrl"])


def main():
    test_manifest_fallback()
    test_manifest_invalid()
    test_check_compare()
    test_cache()
    test_repo_manifest()
    print()
    if FAIL:
        print(f"❌ {len(FAIL)} 项未通过：" + ", ".join(FAIL))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
