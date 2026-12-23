/* 比特 Agent Web 控制台 · 前端逻辑（无构建、无外部依赖；移动端 WebView 也可用） */
(function () {
  "use strict";

  var TOKEN = (document.querySelector('meta[name="bit-token"]') || {}).content || "";
  var state = {
    chatRunning: false,
    config: null,
    status: null,
    statusTimer: null,
    toastTimer: null
  };

  function $(sel, root) { return (root || document).querySelector(sel); }
  function $all(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }

  function el(tag, attrs, children) {
    var node = document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (k) {
        var v = attrs[k];
        if (v === null || v === undefined || v === false) return;
        if (k === "class") node.className = v;
        else if (k === "text") node.textContent = v;
        else if (k === "hidden") node.hidden = true;
        else if (k.indexOf("on") === 0 && typeof v === "function") node.addEventListener(k.slice(2), v);
        else node.setAttribute(k, v === true ? "" : String(v));
      });
    }
    (children || []).forEach(function (c) {
      if (c === null || c === undefined) return;
      node.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
    });
    return node;
  }

  function toast(text, isErr) {
    var t = $("#toast");
    if (!t) return;
    t.textContent = text;
    t.className = "toast" + (isErr ? " err" : "");
    t.hidden = false;
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(function () { t.hidden = true; }, 3600);
  }

  function api(path, body) {
    var opts = {
      method: body === undefined ? "GET" : "POST",
      headers: { "X-Bit-Token": TOKEN }
    };
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    return fetch(path, opts).then(function (res) {
      return res.text().then(function (txt) {
        var data = {};
        try { data = txt ? JSON.parse(txt) : {}; } catch (e) { data = { error: txt }; }
        if (!res.ok) {
          var err = new Error(data.error || ("请求失败（" + res.status + "）"));
          err.data = data;
          err.status = res.status;
          throw err;
        }
        return data;
      });
    });
  }

  function fmtUptime(sec) {
    sec = Number(sec || 0);
    if (sec < 60) return sec + " 秒";
    var m = Math.floor(sec / 60);
    if (m < 60) return m + " 分钟";
    var h = Math.floor(m / 60);
    if (h < 24) return h + " 小时 " + (m % 60) + " 分";
    return Math.floor(h / 24) + " 天 " + (h % 24) + " 小时";
  }

  function errList(err) {
    if (err && err.data && Array.isArray(err.data.errors) && err.data.errors.length) {
      return err.data.errors.join("；");
    }
    return (err && err.message) || "操作失败";
  }

  // ---------------- 标签切换 ----------------

  function switchTab(name) {
    $all(".tab").forEach(function (t) {
      var on = t.dataset.tab === name;
      t.classList.toggle("active", on);
      t.setAttribute("aria-selected", on ? "true" : "false");
    });
    $all(".panel").forEach(function (p) {
      p.classList.toggle("active", p.id === "panel-" + name);
    });
    if (name === "status") loadStatus();
    if (name === "chat") {
      var input = $("#chat-input");
      if (input) input.focus();
    }
  }

  // ---------------- 对话 ----------------

  var welcomeTemplate = null;

  function messagesEl() { return $("#chat-messages"); }

  function addBubble(role, text) {
    var msg = el("div", { class: "msg " + role });
    var progress = el("span", { class: "progress", hidden: true });
    var body = el("span", { class: "body" });
    if (text) body.textContent = text;
    msg.appendChild(progress);
    msg.appendChild(body);
    messagesEl().appendChild(msg);
    scrollToBottom();
    return { root: msg, progress: progress, body: body };
  }

  function scrollToBottom() {
    var box = messagesEl();
    if (box) box.scrollTop = box.scrollHeight;
  }

  function setChatRunning(on) {
    state.chatRunning = on;
    var send = $("#btn-send");
    var stop = $("#btn-stop");
    if (send) send.disabled = on;
    if (stop) {
      stop.hidden = !on;
      stop.disabled = false;
      stop.textContent = "停止";
    }
  }

  function handleChatEvent(bubble, ev) {
    if (!ev || !ev.type) return;
    if (ev.type === "start") {
      if (ev.session) updateSessionLabel(ev.session);
      return;
    }
    if (ev.type === "progress") {
      bubble.progress.hidden = false;
      bubble.progress.textContent = ev.text + (ev.n ? "  #" + ev.n : "");
      bubble.root.classList.add("thinking");
      scrollToBottom();
      return;
    }
    if (ev.type === "command") {
      bubble.root.classList.remove("thinking");
      bubble.progress.hidden = true;
      bubble.body.textContent = ev.text || "";
      scrollToBottom();
      return;
    }
    if (ev.type === "done") {
      bubble.root.classList.remove("thinking");
      bubble.progress.hidden = true;
      if (ev.kind !== "command") {
        bubble.body.textContent = ev.text || "（没有返回内容）";
      }
      if (ev.ok === false) bubble.root.classList.add("error");
      scrollToBottom();
    }
  }

  function sendMessage(rawText) {
    var text = (rawText || "").trim();
    if (!text || state.chatRunning) return;
    var input = $("#chat-input");
    if (input) {
      input.value = "";
      autoGrow(input);
    }
    addBubble("user", text);
    var bubble = addBubble("assistant", "");
    bubble.root.classList.add("thinking");
    setChatRunning(true);

    fetch("/api/chat", {
      method: "POST",
      headers: { "X-Bit-Token": TOKEN, "Content-Type": "application/json" },
      body: JSON.stringify({ text: text })
    }).then(function (res) {
      if (!res.ok) {
        return res.text().then(function (txt) {
          var data = {};
          try { data = JSON.parse(txt); } catch (e) { data = { error: txt }; }
          throw new Error(data.error || ("发送失败（" + res.status + "）"));
        });
      }
      if (!res.body || !res.body.getReader) {
        return res.json().then(function (data) {
          if (data && data.text) handleChatEvent(bubble, { type: "done", ok: true, text: data.text });
        });
      }
      var reader = res.body.getReader();
      var decoder = new TextDecoder("utf-8");
      var buf = "";
      function drain() {
        return reader.read().then(function (r) {
          if (r.done) {
            if (buf.trim()) {
              try { handleChatEvent(bubble, JSON.parse(buf)); } catch (e) {}
              buf = "";
            }
            return;
          }
          buf += decoder.decode(r.value, { stream: true });
          var idx;
          while ((idx = buf.indexOf("\n")) >= 0) {
            var line = buf.slice(0, idx).trim();
            buf = buf.slice(idx + 1);
            if (!line) continue;
            try { handleChatEvent(bubble, JSON.parse(line)); } catch (e) { /* 忽略脏行 */ }
          }
          return drain();
        });
      }
      return drain();
    }).catch(function (err) {
      bubble.root.classList.remove("thinking");
      bubble.root.classList.add("error");
      bubble.progress.hidden = true;
      bubble.body.textContent = "⚠️ " + ((err && err.message) || "网络错误");
      scrollToBottom();
    }).then(function () {
      setChatRunning(false);
      var inp = $("#chat-input");
      if (inp) inp.focus();
    });
  }

  function stopChat() {
    if (!state.chatRunning) return;
    var btn = $("#btn-stop");
    if (btn) { btn.disabled = true; btn.textContent = "停止中…"; }
    api("/api/stop", {}).catch(function () {}).then(function () {
      // 等服务端返回 done 事件后由 sendMessage 的 then 恢复按钮
    });
  }

  function newSession() {
    if (state.chatRunning) { toast("请先停止当前对话", true); return; }
    api("/api/session/new", {}).then(function (data) {
      resetChatMessages();
      updateSessionLabel(data.session_id);
      toast("已开启新会话");
    }).catch(function (err) { toast(errList(err), true); });
  }

  function resetChatMessages() {
    var box = messagesEl();
    box.innerHTML = "";
    if (welcomeTemplate) box.appendChild(welcomeTemplate.cloneNode(true));
  }

  function updateSessionLabel(sid) {
    var e = $("#chat-session-label");
    if (!e) return;
    if (!sid) { e.textContent = "会话准备中…"; return; }
    e.textContent = "当前会话：" + sid.slice(0, 18) + "…";
  }

  function autoGrow(ta) {
    if (!ta) return;
    ta.style.height = "auto";
    ta.style.height = Math.min(ta.scrollHeight, 140) + "px";
  }

  function initChat() {
    var box = messagesEl();
    var w = box && box.querySelector(".welcome");
    if (w) welcomeTemplate = w.cloneNode(true);

    box.addEventListener("click", function (e) {
      var chip = e.target.closest(".chip[data-send]");
      if (chip) sendMessage(chip.dataset.send);
    });
    var input = $("#chat-input");
    var send = $("#btn-send");
    var stop = $("#btn-stop");
    var newBtn = $("#btn-new-session");
    if (send) send.addEventListener("click", function () { sendMessage(input.value); });
    if (stop) stop.addEventListener("click", stopChat);
    if (newBtn) newBtn.addEventListener("click", newSession);
    if (input) {
      input.addEventListener("input", function () { autoGrow(input); });
      input.addEventListener("keydown", function (e) {
        if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
          e.preventDefault();
          if (!state.chatRunning) sendMessage(input.value);
        }
      });
    }
  }

  // ---------------- 配置页 ----------------

  var PRESETS = [
    { name: "智谱 GLM-4-Flash", base: "https://open.bigmodel.cn/api/paas/v4", model: "glm-4-flash" },
    { name: "DeepSeek", base: "https://api.deepseek.com/v1", model: "deepseek-chat" },
    { name: "通义百炼", base: "https://dashscope.aliyuncs.com/compatible-mode/v1", model: "qwen-plus" }
  ];

  function fieldInputId(key) { return "cfg-" + key; }

  function renderField(field) {
    var key = field.key;
    var id = fieldInputId(key);
    var wrap = el("div", { class: "field" });
    var label = el("label", { for: id, text: field.label || key });
    wrap.appendChild(label);

    if (field.type === "bool") {
      var checked = String(field.value) === "1" || field.value === true;
      var row = el("div", { class: "switch-row" });
      var cb = el("input", { type: "checkbox", id: id });
      cb.checked = checked;
      row.appendChild(cb);
      row.appendChild(el("span", { class: "muted", text: checked ? "已开启" : "未开启" }));
      cb.addEventListener("change", function () {
        row.lastChild.textContent = cb.checked ? "已开启" : "未开启";
      });
      wrap.appendChild(row);
    } else if (field.type === "select") {
      var sel = el("select", { id: id });
      (field.options || []).forEach(function (opt) {
        var o = el("option", { value: opt[0], text: opt[1] });
        if (String(opt[0]) === String(field.value)) o.selected = true;
        sel.appendChild(o);
      });
      wrap.appendChild(sel);
    } else {
      var input = el("input", {
        id: id,
        type: field.type === "secret" ? "password" : (field.type === "number" ? "number" : "text"),
        placeholder: field.placeholder || (field.type === "secret" && field.is_set ? "已保存，留空保持不变" : ""),
        autocomplete: "off"
      });
      if (field.type === "number") input.min = "0";
      input.value = field.type === "secret" ? "" : (field.value === undefined ? "" : field.value);
      wrap.appendChild(input);
      if (field.type === "secret") {
        var badge = el("span", {
          class: "badge " + (field.is_set ? "ok" : "warn"),
          text: field.is_set ? "已保存 · 留空保持不变" : "未填写"
        });
        wrap.insertBefore(badge, input);
      }
    }
    if (field.help) wrap.appendChild(el("p", { class: "field-help", text: field.help }));
    return wrap;
  }

  function renderConfig(data) {
    state.config = data;
    var form = $("#config-form");
    form.innerHTML = "";
    var advancedShown = false;
    (data.sections || []).forEach(function (sec) {
      if (sec.collapsed && !advancedShown) {
        advancedShown = true;
        form.appendChild(el("div", { class: "advanced-title", text: "高级设置（视觉 / 搜索 / 飞书 / Slack / MQTT / 运行参数）" }));
      }
      var details = el("details", { class: "config-section", "data-section": sec.id });
      if (!sec.collapsed) details.open = true;
      details.appendChild(el("summary", { text: sec.title }));
      var body = el("div", { class: "section-body" });
      if (sec.desc) body.appendChild(el("p", { class: "section-desc", text: sec.desc }));
      if (sec.id === "llm") {
        var presetRow = el("div", { class: "preset-row" });
        PRESETS.forEach(function (p) {
          var btn = el("button", { class: "chip", type: "button", text: "填入：" + p.name });
          btn.addEventListener("click", function () {
            var base = document.getElementById(fieldInputId("CC_CLOUD_BASE_URL"));
            var model = document.getElementById(fieldInputId("CC_CLOUD_MODEL"));
            var harness = document.getElementById(fieldInputId("CC_HARNESS"));
            if (base) base.value = p.base;
            if (model) model.value = p.model;
            if (harness) harness.value = "openai";
            toast("已填入 " + p.name + " 的地址和模型；请再填写你的 API Key");
          });
          presetRow.appendChild(btn);
        });
        body.appendChild(presetRow);
      }
      (sec.fields || []).forEach(function (f) {
        body.appendChild(renderField(f));
      });
      details.appendChild(body);
      form.appendChild(details);
    });
  }

  function collectConfigValues() {
    var values = {};
    if (!state.config) return values;
    (state.config.sections || []).forEach(function (sec) {
      (sec.fields || []).forEach(function (f) {
        var node = document.getElementById(fieldInputId(f.key));
        if (!node) return;
        if (f.type === "bool") values[f.key] = node.checked ? "1" : "0";
        else values[f.key] = node.value;
      });
    });
    return values;
  }

  function loadConfig() {
    return api("/api/config").then(function (data) {
      renderConfig(data);
    }).catch(function (err) {
      setConfigResult("加载配置失败：" + errList(err), "err");
    });
  }

  function setConfigResult(text, cls) {
    var e = $("#config-result");
    if (!e) return;
    e.textContent = text || "";
    e.className = "result" + (cls ? " " + cls : "");
  }

  function saveConfig() {
    var btn = $("#btn-save-config");
    var testBtn = $("#btn-test-llm");
    if (btn) btn.disabled = true;
    if (testBtn) testBtn.disabled = true;
    setConfigResult("正在保存…", "");
    api("/api/config", { values: collectConfigValues() }).then(function (data) {
      setConfigResult(data.message || "配置已保存", "ok");
      toast(data.message || "配置已保存");
      resetChatMessages();
      updateSessionLabel((data.status || {}).session_id);
      return loadConfig().then(loadStatus);
    }).catch(function (err) {
      setConfigResult("保存失败：" + errList(err), "err");
      toast("保存失败", true);
    }).then(function () {
      if (btn) btn.disabled = false;
      if (testBtn) testBtn.disabled = false;
    });
  }

  function testLLM() {
    var btn = $("#btn-test-llm");
    if (btn) btn.disabled = true;
    setConfigResult("正在测试云端大模型连接…", "");
    api("/api/config/test", { values: collectConfigValues() }).then(function (data) {
      if (data.ok) setConfigResult("✅ 连接成功：" + (data.detail || "模型可用"), "ok");
      else setConfigResult("⚠️ 连接未通过：" + (data.detail || "未知错误"), "warn");
    }).catch(function (err) {
      setConfigResult("测试失败：" + errList(err), "err");
    }).then(function () {
      if (btn) btn.disabled = false;
    });
  }

  function initConfig() {
    var save = $("#btn-save-config");
    var test = $("#btn-test-llm");
    if (save) save.addEventListener("click", saveConfig);
    if (test) test.addEventListener("click", testLLM);
  }

  // ---------------- 状态页 ----------------

  function kvList(rows) {
    var dl = el("dl", { class: "kv" });
    rows.forEach(function (r) {
      dl.appendChild(el("dt", { text: r[0] }));
      var dd = el("dd");
      if (r[1] instanceof Node) dd.appendChild(r[1]);
      else dd.textContent = (r[1] === null || r[1] === undefined || r[1] === "") ? "—" : String(r[1]);
      dl.appendChild(dd);
    });
    return dl;
  }

  function tagList(items, clsFn) {
    var box = el("div", { class: "tool-tags" });
    (items || []).forEach(function (t) {
      box.appendChild(el("span", { class: "tag " + (clsFn ? clsFn(t) : ""), text: t }));
    });
    return box;
  }

  var BRIDGE_STATE_TEXT = {
    stopped: "未启动", starting: "启动中", running: "运行中",
    stopping: "停止中", error: "出错"
  };

  function renderStatus(data) {
    state.status = data;
    var cards = $("#status-cards");
    cards.innerHTML = "";
    updateSessionLabel(data.session_id);

    // 概览
    cards.appendChild(el("div", { class: "card" }, [
      el("h3", { text: "概览" }),
      kvList([
        ["版本", "v" + (data.version || "?")],
        ["运行时长", fmtUptime(data.uptime_sec)],
        ["对话", data.chat_busy ? "进行中" : "空闲"],
        ["会话", (data.session_id || "").slice(0, 22) + "…"]
      ])
    ]));

    // 模型
    var m = data.model || {};
    if (m.error) {
      cards.appendChild(el("div", { class: "card" }, [
        el("h3", { text: "模型" }), el("p", { class: "result err", text: m.error })
      ]));
    } else {
      cards.appendChild(el("div", { class: "card" }, [
        el("h3", { text: "模型" }),
        kvList([
          ["档案", (m.id || "") + " · " + (m.harness || "")],
          ["名称", m.label || ""],
          ["模型", m.model || "（未配置）"],
          ["接口", m.base_url || "—"],
          ["窗口", m.num_ctx + " / 输出预留 " + m.num_predict],
          ["API Key", el("span", {
            class: "badge " + (m.api_key_set ? "ok" : "warn"),
            text: m.api_key_set ? "已配置" : "未配置"
          })]
        ])
      ]));
    }

    // 人格 / 记忆 / 工具
    var persona = data.persona || {};
    cards.appendChild(el("div", { class: "card" }, [
      el("h3", { text: "人格与工具" }),
      kvList([
        ["人格", persona.error ? persona.error : ((persona.id || "") + "（" + (persona.label || "") + "）")],
        ["长期记忆", data.memory_count === null ? "—" : (data.memory_count + " 条")],
        ["工具", tagList(data.tools || [])]
      ])
    ]));

    // 视觉 / 搜索 / 外置记忆
    var v = data.vision;
    var visionText = "未启用";
    if (v) visionText = (v.provider || "") + " · " + (v.model || "（未配置）");
    var ws = data.web_search || {};
    var rag = data.ragbox || {};
    cards.appendChild(el("div", { class: "card" }, [
      el("h3", { text: "扩展能力" }),
      kvList([
        ["视觉识图", visionText],
        ["联网搜索", ws.enabled ? ("已启用 · " + ws.provider) : "未启用"],
        ["外置记忆", rag.enabled ? "已启用" : "未启用"]
      ])
    ]));

    // 企业微信机器人
    var b = data.bridge || {};
    var stateText = BRIDGE_STATE_TEXT[b.state] || b.state || "未知";
    var bridgeBadge = el("span", {
      class: "badge " + (b.state === "running" ? "ok" : (b.state === "error" ? "warn" : "")),
      text: stateText
    });
    var bridgeCard = el("div", { class: "card" });
    bridgeCard.appendChild(el("h3", { text: "企业微信机器人（同进程托管）" }));
    bridgeCard.appendChild(kvList([
      ["状态", bridgeBadge],
      ["连接", b.connected === null || b.connected === undefined ? "—" : (b.connected ? "已订阅" : "未订阅")],
      ["详情", b.detail || "—"],
      ["最近错误", b.error ? el("span", { class: "result err", text: b.error }) : "—"],
      ["启动时间", b.started_at || "—"]
    ]));
    var actions = el("div", { class: "bridge-actions" });
    var startBtn = el("button", {
      class: "btn primary small", type: "button", text: "启动企微机器人",
      disabled: b.state === "running" || b.state === "starting"
    });
    var stopBtn = el("button", {
      class: "btn danger small", type: "button", text: "停止",
      disabled: !(b.state === "running" || b.state === "starting" || b.state === "stopping")
    });
    startBtn.addEventListener("click", function () {
      startBtn.disabled = true;
      api("/api/bridge/start", {}).then(function () {
        toast("企业微信机器人已启动"); return loadStatus();
      }).catch(function (err) {
        toast(errList(err), true); return loadStatus();
      });
    });
    stopBtn.addEventListener("click", function () {
      stopBtn.disabled = true;
      api("/api/bridge/stop", {}).then(function () {
        toast("企业微信机器人已停止"); return loadStatus();
      }).catch(function (err) {
        toast(errList(err), true); return loadStatus();
      });
    });
    actions.appendChild(startBtn);
    actions.appendChild(stopBtn);
    bridgeCard.appendChild(actions);
    bridgeCard.appendChild(el("p", {
      class: "hint",
      text: "同一个机器人只允许一个实例在线；若本机已有多套桥共用端口/机器人，请先停掉另一套。"
    }));
    cards.appendChild(bridgeCard);

    // 最近事件
    var notices = data.notices || [];
    var ul = $("#status-notices");
    ul.innerHTML = "";
    if (!notices.length) {
      ul.appendChild(el("li", { class: "empty", text: "暂无事件" }));
    } else {
      notices.slice().reverse().forEach(function (n) {
        ul.appendChild(el("li", null, [
          el("span", { class: "time", text: n.time || "" }),
          el("span", { text: n.text || "" })
        ]));
      });
    }
  }

  function loadStatus() {
    return api("/api/status").then(renderStatus).catch(function (err) {
      var cards = $("#status-cards");
      if (cards) {
        cards.innerHTML = "";
        cards.appendChild(el("div", { class: "card" }, [
          el("h3", { text: "状态读取失败" }),
          el("p", { class: "result err", text: errList(err) })
        ]));
      }
    });
  }

  function initStatus() {
    var btn = $("#btn-refresh-status");
    if (btn) btn.addEventListener("click", function () { loadStatus(); });
    state.statusTimer = setInterval(function () {
      var panel = $("#panel-status");
      if (panel && panel.classList.contains("active") && !document.hidden) loadStatus();
    }, 8000);
  }

  // ---------------- 启动 ----------------

  function init() {
    $all(".tab").forEach(function (t) {
      t.addEventListener("click", function () { switchTab(t.dataset.tab); });
    });
    initChat();
    initConfig();
    initStatus();
    loadConfig();
    loadStatus();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
