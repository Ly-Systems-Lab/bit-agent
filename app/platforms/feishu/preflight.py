"""飞书的「切换前预检」。理由与口径同 `platforms/wecom/preflight.py`。

两条飞书独有的：
  · 鉴权由飞书开发者后台的「可用范围」控制（桥不做本地 open_id 白名单）；
  · 依赖 `lark-oapi` **必须**装，缺了 `main()` 直接 return 2。
"""


def preflight(get, importable):
    lines, bad = [], []

    if not get("FEISHU_APP_ID") or not get("FEISHU_APP_SECRET"):
        bad.append("缺 `FEISHU_APP_ID` / `FEISHU_APP_SECRET`")
    else:
        lines.append("· 凭据：`FEISHU_APP_ID` / `FEISHU_APP_SECRET` 已配置")

    if not importable("lark_oapi"):
        bad.append("没装依赖 `lark-oapi`（飞书适配器要用它）")
    else:
        lines.append("· 依赖：`lark-oapi` 已装")

    lines.append("· 鉴权：由飞书后台的「可用范围」控制（桥不做本地 open_id 白名单）")

    return not bad, ([f"目标平台 `feishu` 过不了启动检查，**没有做任何改动**："]
                     + [f"  · {b}" for b in bad] + lines if bad else
                     ["`feishu` 预检通过（和真启动用的是同一套判据）："] + lines)