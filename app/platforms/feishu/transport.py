"""飞书长连接：建连 / 事件分发 / 重连 / 收尾。

**与企微那套最大的不同**：企微是我们自己跑 WebSocket、自己认 `aibot_*` 帧；
飞书用官方 SDK 的 `lark.ws.Client`，建连、心跳、重连都是它的事，我们只管事件。

⚠️ 三条由实测（3a / 3c）定下来的硬事实，写在这里是因为**它们决定代码形状**：

① **事件派发是"在 asyncio 事件循环里同步调用回调"**
   （`lark_oapi/ws/client.py::_handle_data_frame` → `_event_handler._do_without_validation(pl)`）。
   ⇒ 回调里做任何阻塞（等回执 / 跑命令 / 睡）都会**把整条长连接卡住**：
      下一条事件收不到，连 PING/PONG 也停。
   ⇒ 所以消息入口只做「解析 + 入队」，真正的处理在 `feishu-inbound` 线程上。

② **卡片回调是唯一必须同步返回的例外**：它的响应（新卡片 + toast）**只能**通过
   `P2CardActionTriggerResponse` 在这次调用的返回值里交出去，晚一步就没有通道了。
   ⇒ 审批的「就地改卡」由 `plat_approval_update_card` 记到本次回调上下文里，
      由 codec 在回调返回时一起交出去（见 `_card_ctx`）。

③ **同一应用的多条长连接是"分摊事件"，不是广播**（3c 实测：两个进程同时连，
   消息和回调会随机落到其中一条，表现为"点了好几次才有反应"）。
   ⇒ 单实例锁是硬要求，不是可选优化。见 `app/bridge.py` 的互斥量名。
"""

import asyncio
import json
import threading
import time

from common import BACKOFF_MAX, BACKOFF_START, knob, log


def _wrap_attr(v):
    if isinstance(v, dict):
        return _AttrDict(v)
    if isinstance(v, list):
        return [_AttrDict(x) if isinstance(x, dict) else x for x in v]
    return v


class _AttrDict(object):
    """JSON dict → 支持属性访问的对象树（只读，够 codec/卡片回调使用）。"""

    __slots__ = ("_d",)

    def __init__(self, d):
        object.__setattr__(self, "_d", d)

    def get(self, key, default=None):
        d = object.__getattribute__(self, "_d")
        if key not in d:
            return default
        return _wrap_attr(d[key])

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        d = object.__getattribute__(self, "_d")
        if name not in d:
            return None
        return _wrap_attr(d[name])


class _FeishuEventDispatcher(object):
    """飞书长连接事件分发的最小实现（替代 lark_oapi.EventDispatcherHandler）。

    为什么不直接用 lark 的：它的 `event/dispatcher_handler.py` 会 eager import
    20 多个业务域的 processor/model；在手机上会再多拉几百个模块。我们只订阅
    两种事件，直接按 `header.event_type` 分发即可，回调收到的对象仍是属性树
    （codec/outbound 访问方式不变）。
    """

    def __init__(self):
        self._handlers = {}

    def register_p2_im_message_receive_v1(self, f):
        self._handlers["im.message.receive_v1"] = f
        return self

    def register_p2_card_action_trigger(self, f):
        self._handlers["card.action.trigger"] = f
        self._handlers["p2.card.action.trigger"] = f
        return self

    def build(self):
        return self

    def _do_without_validation(self, payload):
        try:
            obj = json.loads(payload.decode("utf-8"))
        except Exception as e:                 # noqa: BLE001
            log.warning("[feishu] 事件解析失败：%s: %s", type(e).__name__, e)
            return None
        header = obj.get("header") if isinstance(obj, dict) else None
        etype = (header or {}).get("event_type") or ""
        fn = self._handlers.get(etype)
        if fn is None:
            log.info("[feishu] 忽略未订阅事件：%s", etype or "?")
            return None
        return fn(_AttrDict(obj))


class FeishuTransportMixin:
    """连接生命周期。核心层不知道这些存在。"""

    # -- HTTP 客户端 --

    def feishu_new_client(self):
        """统一的 HTTP 客户端：所有主动推送 / 建卡 / 改卡都走它。"""
        import lark_oapi as lark
        return (lark.Client.builder()
                .app_id(self.app_id)
                .app_secret(self.app_secret)
                .log_level(lark.LogLevel.INFO)
                .build())

    def _feishu_build_ws(self):
        """建一个带事件订阅的长连接客户端。

        `auto_reconnect=True` 是 SDK 自带的：同一条连接断了它自己重连。
        我们外层的重连循环兜的是**建连阶段**的异常（凭据错、网络起不来）。
        """
        import lark_oapi as lark
        handler = (_FeishuEventDispatcher()
                   .register_p2_im_message_receive_v1(self._feishu_on_message)
                   .register_p2_card_action_trigger(self._feishu_on_card_action)
                   .build())
        return lark.ws.Client(self.app_id, self.app_secret,
                              event_handler=handler,
                              log_level=lark.LogLevel.INFO,
                              auto_reconnect=True)

    # -- 生命周期 --

    def _feishu_thread_specs(self):
        """要常驻的旁路线程清单 —— **唯一一份**，启动器和看门狗都读它。

        ⚠️ `cc-worker` 是内核的队列消费者（`CoreMixin._worker`），**必须在清单里**。
        漏了它不会报错：任务照样入队，但没有线程取 ⇒ `_q.qsize() > 0` 永远为真 ⇒
        之后每条消息都被判成「忙碌中」并丢掉 —— 表现为"机器人装死"。
        （2026-11-05 首次真机启动就踩到；离线单测抓不到，因为测试不走这个循环。
          所以清单收成一处：启动器和看门狗**不可能各自漏一项**。）
        """
        specs = [("cc-worker", self._worker),
                 ("feishu-inbound", self._inbound_worker),
                 ("reply-worker", self._reply_worker)]
        if self.approval_dir:
            specs.append(("approval-loop", self._approval_loop))
        # 内核自己的常驻线程（控制目录那条路）。**必须并进这份清单** ——
        # 直接起的话它死了看门狗不知道，表现就是"投进去的命令永远没人接"。
        specs += self._aux_thread_specs()
        return specs

    def feishu_run_forever(self):
        # 旁路线程先起来：入站分发 / 任务消费 / 被动回复 / 审批扫描
        for name, target in self._feishu_thread_specs():
            t = threading.Thread(target=target, daemon=True, name=name)
            self._threads[name] = t
            t.start()
        threading.Thread(target=self._feishu_watchdog_loop, daemon=True,
                         name="watchdog").start()

        log.info("[feishu] 队列上限 %d，切分粒度 %dB，超时 %ds，看门狗 %ds",
                 self._qmax, self.feishu_chunk_bytes, self.runner.timeout,
                 knob("WATCHDOG_SEC"))

        while not self.stop:
            try:
                log.info("[feishu] 建立长连接 …")
                self.feishu_ws = self._feishu_build_ws()
                self._feishu_prepare_loop()
                if self.stop:
                    break
                # ⚠️ 阻塞调用：成功连上之后它就一直在等事件（SDK 内部自己重连）。
                # Web 控制台同进程停桥时会由 `feishu_stop()` 主动断连并取消任务，
                # 让 `start()` 抛 CancelledError 返回（SDK 没有公开的 stop()）。
                self.feishu_ws.start()
            except BaseException as e:             # noqa: BLE001
                if isinstance(e, (KeyboardInterrupt, SystemExit)):
                    raise
                if self.stop:
                    log.info("[feishu] 长连接已停止（%s）", type(e).__name__)
                else:
                    log.warning("[feishu] 长连接异常：%s: %s", type(e).__name__, e)
            finally:
                self._feishu_finish_loop()
            if self.stop:
                break
            log.info("[feishu] %ss 后重连", self._backoff)
            time.sleep(self._backoff)
            self._backoff = min(self._backoff * 2, BACKOFF_MAX)

    # -- 同进程可重启支持（Web 控制台停桥 / 切平台） --

    def _feishu_prepare_loop(self):
        """给本次长连接建一个独立 asyncio loop，替换 lark SDK 的模块级全局 loop。

        为什么必须换：`lark_oapi.ws.client` 在 import 时建了一个模块级 `loop`，
        `Client.start()` 一直 `run_until_complete(_select())` 阻塞在它上面；不换掉，
        同进程里第二次建连 / 停桥后重启就会踩到上一条连接残留的任务。
        """
        import lark_oapi.ws.client as lw
        lp = asyncio.new_event_loop()
        asyncio.set_event_loop(lp)
        lw.loop = lp
        self._feishu_loop = lp
        self._feishu_loop_thread = threading.current_thread()
        log.info("[feishu] 长连接事件循环已就绪")

    def _feishu_finish_loop(self):
        """`start()` 返回/退出后清理本次事件循环。"""
        lp = getattr(self, "_feishu_loop", None)
        self._feishu_loop = None
        self._feishu_loop_thread = None
        if lp is None:
            return
        try:
            if not lp.is_closed():
                pending = [t for t in asyncio.all_tasks(lp) if not t.done()]
                for t in pending:
                    t.cancel()
                if pending:
                    lp.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                lp.close()
        except Exception as e:                     # noqa: BLE001
            log.warning("[feishu] 清理事件循环异常：%s: %s", type(e).__name__, e)

    def _feishu_request_close(self):
        """从另一个线程主动断开长连接并取消事件循环里的任务。"""
        ws = getattr(self, "feishu_ws", None)
        lp = getattr(self, "_feishu_loop", None)
        if ws is None or lp is None:
            return
        try:
            if lp.is_closed() or not lp.is_running():
                return

            async def _close():
                # 私有属性：SDK 没有公开的 close/stop；版本升级时若改名，
                # 下方 try/except 会记日志，最坏退回“随进程退出”。
                try:
                    ws._auto_reconnect = False
                except Exception:                  # noqa: BLE001
                    pass
                try:
                    await ws._disconnect()
                except Exception as e:             # noqa: BLE001
                    log.warning("[feishu] 断开长连接异常：%s: %s",
                                type(e).__name__, e)
                cur = asyncio.current_task()
                for t in asyncio.all_tasks():
                    if t is not cur and not t.done():
                        t.cancel()

            if getattr(self, "_feishu_loop_thread", None) is threading.current_thread():
                lp.create_task(_close())
                return
            asyncio.run_coroutine_threadsafe(_close(), lp).result(timeout=3.0)
        except Exception as e:                     # noqa: BLE001
            log.warning("[feishu] 主动断开长连接异常：%s: %s", type(e).__name__, e)

    def feishu_stop(self):
        """请求停止：旁路线程靠 `self.stop` 退出；长连接主动断开（同进程可重启）。

        · 我们的旁路线程（入站 / 回复 / 审批 / 看门狗）靠 `self.stop` 退出；
        · 长连接本身 SDK 没有公开的 `stop()`，这里在 Web 同进程场景下
          主动 `_disconnect()` + 取消事件循环任务，让 `start()` 返回；
          独立桥进程退出时同样适用。
        """
        self.stop = True
        self._feishu_request_close()
        try:
            # 所有会话的任务都要停（2026-11-05 起不同会话可并行）
            self._kill_all()
        except Exception as e:
            log.warning("[feishu] 停止时杀进程失败：%s", e)
        log.info("[feishu] 已请求停止（长连接已主动断开）")

    def _feishu_watchdog_loop(self):
        """旁路线程死了就重启 —— 与企微那条同一个理由：

        主线程看起来"连着、也在跑"，但消息再也不会被处理，这种**静默失效**最难发现。
        """
        targets = self._feishu_thread_specs()
        while not self.stop:
            time.sleep(knob("WATCHDOG_SEC"))
            if self.stop:
                break
            for name, target in targets:
                t = self._threads.get(name)
                if t is None or t.is_alive():
                    continue
                log.error("[watchdog] 线程 %s 已退出，重启", name)
                nt = threading.Thread(target=target, daemon=True, name=name)
                self._threads[name] = nt
                nt.start()
                try:                     # 自愈要出声，别静默
                    cid, ctype = self.store.last_chat()
                    if cid:
                        self.send_text(cid, ctype,
                                       f"⚠️ 桥自愈：`{name}` 线程已重启。"
                                       f"上一轮任务若有回答缺失，请重发。")
                except Exception:
                    pass