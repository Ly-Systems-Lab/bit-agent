"""Slack 的「切换前预检」。理由与口径同 `platforms/wecom/preflight.py`。

三条 Slack 独有的：
  · **两个 token 来源不同**：`SLACK_BOT_TOKEN`（`xoxb-`）发消息，
    `SLACK_APP_TOKEN`（`xapp-`）建 Socket Mode。拿一个顶两个是最常见的错，
    而它只会在连不上时才暴露 ⇒ 在这里按前缀先挡一次；
  · 鉴权由 Slack 工作区成员与 App 访问权限控制（桥不做本地 member ID 白名单）；
  · 国内**不必**走代理（2026-11-08 实测推翻过这条），所以预检不管代理。
"""


def preflight(get, importable):
    lines, bad = [], []
    bot = get("SLACK_BOT_TOKEN", "")
    app = get("SLACK_APP_TOKEN", "")

    if not bot or not app:
        bad.append("缺 `SLACK_BOT_TOKEN` / `SLACK_APP_TOKEN`")
    else:
        if not bot.startswith("xoxb-"):
            bad.append("`SLACK_BOT_TOKEN` 不像 bot token（应以 `xoxb-` 开头）")
        if not app.startswith("xapp-"):
            bad.append("`SLACK_APP_TOKEN` 不像 app-level token（应以 `xapp-` 开头）")
        if not bad:
            lines.append("· 凭据：两个 token 都在，且类型对得上")

    lines.append("· 鉴权：由 Slack 工作区成员与 App 访问权限控制（桥不做本地 member ID 白名单）")

    return not bad, ([f"目标平台 `slack` 过不了启动检查，**没有做任何改动**："]
                     + [f"  · {b}" for b in bad] + lines if bad else
                     ["`slack` 预检通过（和真启动用的是同一套判据）："] + lines)