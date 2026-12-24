"""企业微信的「切换前预检」。

**为什么在这里而不在 core**：预检要说的全都是**平台专属**的东西（凭据键名、
依赖）。放到 core 里就等于"内核认识企业微信"——`tools/check_layers.py`
会把这种越界当场抓出来，这条边界是刻意的。

判据必须是 `main()` 里**会拒绝启动**的那几条：预检过了、一启动就退，是最坏的一种
失败（旧平台的连接已经断了）。改 `main()` 的启动闸门时，**这里要同步改**。
"""


def preflight(get, importable):
    """返回 `(ok, lines)`。`get(key, default)` / `importable(模块名) -> bool` 都是注入的。"""
    lines, bad = [], []

    if not get("WECOM_BOT_ID") or not get("WECOM_BOT_SECRET"):
        bad.append("缺 `WECOM_BOT_ID` / `WECOM_BOT_SECRET`")
    else:
        lines.append("· 凭据：`WECOM_BOT_ID` / `WECOM_BOT_SECRET` 已配置")

    lines.append("· 鉴权：由企微后台的「可使用成员 / 可见范围」控制（桥不做本地 userid 白名单）")

    return not bad, ([f"目标平台 `wecom` 过不了启动检查，**没有做任何改动**："]
                     + [f"  · {b}" for b in bad] + lines if bad else
                     ["`wecom` 预检通过（和真启动用的是同一套判据）："] + lines)