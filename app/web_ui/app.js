/* 比特 Agent Web 控制台 · 前端逻辑（无构建、无外部依赖；移动端 WebView 也可用） */
(function () {
  "use strict";

  var TOKEN = (document.querySelector('meta[name="bit-token"]') || {}).content || "";
  var state = {
    chatRunning: false,
    uploading: false,
    config: null,
    status: null,
    statusTimer: null,
    toastTimer: null,
    currentSessionId: "",
    currentSessionTitle: "",
    sessions: [],
    pendingImage: null,
    pendingSwitchSession: ""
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
    document.body.dataset.tab = name;
    $all(".tab").forEach(function (t) {
      var on = t.dataset.tab === name;
      t.classList.toggle("active", on);
      t.setAttribute("aria-selected", on ? "true" : "false");
    });
    $all(".panel").forEach(function (p) {
      p.classList.toggle("active", p.id === "panel-" + name);
    });
    if (name === "status") loadStatus();
    // 不自动 focus 输入框：手机 WebView 里 focus 会立刻弹出输入法，影响体验。
  }

  // ---------------- 对话 ----------------

  var welcomeTemplate = null;
  var attachmentCache = {};
  var mdRenderer = null;
  var mdRendererInit = false;
  var katexLoading = null;

  function getMdRenderer() {
    if (mdRendererInit) return mdRenderer;
    mdRendererInit = true;
    try {
      if (window.BitMarkdown && window.markdownit) {
        mdRenderer = window.BitMarkdown.create({
          markdownit: window.markdownit,
          getKatex: function () { return window.katex || null; },
          onMath: function () { ensureKatex().catch(function () {}); }
        });
      }
    } catch (e) {
      mdRenderer = null;
    }
    return mdRenderer;
  }

  function ensureKatex() {
    if (window.katex && typeof window.katex.renderToString === "function") {
      return Promise.resolve();
    }
    if (katexLoading) return katexLoading;
    katexLoading = new Promise(function (resolve, reject) {
      var css = document.createElement("link");
      css.rel = "stylesheet";
      css.href = "/vendor/katex/katex.min.css";
      document.head.appendChild(css);
      var script = document.createElement("script");
      script.src = "/vendor/katex/katex.min.js";
      script.async = true;
      script.onload = function () {
        if (!window.katex || typeof window.katex.renderToString !== "function") {
          katexLoading = null;
          reject(new Error("KaTeX 加载失败"));
          return;
        }
        resolve();
        rerenderMathMessages();
      };
      script.onerror = function () {
        katexLoading = null;
        reject(new Error("KaTeX 加载失败"));
      };
      document.head.appendChild(script);
    });
    return katexLoading;
  }

  function rerenderMathMessages() {
    $all(".msg .text.md").forEach(function (node) {
      if (typeof node._rawText === "string") renderMarkdownInto(node, node._rawText);
    });
  }

  function renderMarkdownInto(node, text) {
    var raw = text == null ? "" : String(text);
    var renderer = getMdRenderer();
    if (!renderer) {
      node.classList.remove("md");
      node._rawText = undefined;
      node.textContent = raw;
      return;
    }
    node._rawText = raw;
    try {
      var res = renderer.render(raw);
      node.innerHTML = res.html;
      node.classList.add("md");
      if (res.mathPending) ensureKatex().catch(function () {});
    } catch (e) {
      node.classList.remove("md");
      node.textContent = raw;
    }
  }

  function messagesEl() { return $("#chat-messages"); }

  function attachmentUrl(id) {
    if (!id) return Promise.resolve("");
    if (attachmentCache[id]) return attachmentCache[id];
    var p = fetch("/api/attachment/" + encodeURIComponent(id), {
      headers: { "X-Bit-Token": TOKEN }
    }).then(function (res) {
      if (!res.ok) throw new Error("图片加载失败");
      return res.blob();
    }).then(function (blob) {
      return URL.createObjectURL(blob);
    }).catch(function () {
      delete attachmentCache[id];
      return "";
    });
    attachmentCache[id] = p;
    return p;
  }

  function addBubble(role, text, opts) {
    opts = opts || {};
    var msg = el("div", { class: "msg " + role });
    var progress = el("span", { class: "progress", hidden: true });
    var body = el("span", { class: "body" });
    if (opts.image) {
      var img = el("img", { class: "msg-image", alt: "图片" });
      if (opts.imageUrl) {
        img.src = opts.imageUrl;
      } else if (opts.image.id) {
        attachmentUrl(opts.image.id).then(function (url) {
          if (url) img.src = url;
          else img.alt = "图片已失效";
        });
      }
      body.appendChild(img);
    }
    var textNode = el("div", { class: "text" });
    body.appendChild(textNode);
    msg.appendChild(progress);
    msg.appendChild(body);
    messagesEl().appendChild(msg);
    var bubble = { root: msg, progress: progress, body: body, text: textNode };
    if (text) setBubbleText(bubble, text, { markdown: !!opts.markdown });
    scrollToBottom();
    return bubble;
  }

  function setBubbleText(bubble, text, opts) {
    if (!bubble || !bubble.text) return;
    opts = opts || {};
    var raw = text == null ? "" : String(text);
    if (opts.markdown) {
      renderMarkdownInto(bubble.text, raw);
    } else {
      bubble.text.classList.remove("md");
      bubble.text._rawText = undefined;
      bubble.text.textContent = raw;
    }
  }

  function scrollToBottom() {
    var box = messagesEl();
    if (box) box.scrollTop = box.scrollHeight;
  }

  function setChatRunning(on) {
    state.chatRunning = on;
    var send = $("#btn-send");
    var stop = $("#btn-stop");
    var attach = $("#btn-attach-image");
    if (send) send.disabled = on || state.uploading;
    if (attach) attach.disabled = on || state.uploading;
    if (stop) {
      stop.hidden = !on;
      stop.disabled = false;
      stop.textContent = "停止";
    }
  }

  function setUploading(on) {
    state.uploading = on;
    var send = $("#btn-send");
    var attach = $("#btn-attach-image");
    var remove = $("#btn-remove-image");
    if (send) send.disabled = on || state.chatRunning;
    if (attach) attach.disabled = on || state.chatRunning;
    if (remove) remove.disabled = on;
  }

  function handleChatEvent(bubble, ev) {
    if (!ev || !ev.type) return;
    if (ev.type === "start") {
      if (ev.session) {
        state.currentSessionId = ev.session;
        updateSessionLabel(ev.session, state.currentSessionTitle);
      }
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
      setBubbleText(bubble, ev.text || "", { markdown: false });
      scrollToBottom();
      return;
    }
    if (ev.type === "done") {
      bubble.root.classList.remove("thinking");
      bubble.progress.hidden = true;
      if (ev.kind !== "command") {
        var useMd = ev.ok !== false && !ev.stopped;
        setBubbleText(bubble, ev.text || "（没有返回内容）", { markdown: useMd });
      }
      if (ev.ok === false) bubble.root.classList.add("error");
      if (ev.session_switched && ev.session_id) {
        state.pendingSwitchSession = ev.session_id;
      }
      scrollToBottom();
    }
  }

  function clearPendingImage(keepUrl) {
    if (state.pendingImage && state.pendingImage.previewUrl && !keepUrl) {
      try { URL.revokeObjectURL(state.pendingImage.previewUrl); } catch (e) {}
    }
    state.pendingImage = null;
    updateImagePreview();
    var inp = $("#chat-image-input");
    if (inp) inp.value = "";
  }

  function updateImagePreview() {
    var box = $("#chat-image-preview");
    var thumb = $("#chat-image-thumb");
    var nameEl = $("#chat-image-name");
    if (!box) return;
    var p = state.pendingImage;
    if (!p) {
      box.hidden = true;
      if (thumb) thumb.removeAttribute("src");
      if (nameEl) nameEl.textContent = "";
      return;
    }
    box.hidden = false;
    if (thumb) thumb.src = p.previewUrl;
    if (nameEl) nameEl.textContent = p.name || "图片";
  }

  function pickImageFile() {
    if (state.chatRunning || state.uploading) return;
    var input = $("#chat-image-input");
    if (input) {
      input.value = "";
      input.click();
    }
  }

  function onImageSelected(file) {
    if (!file) return;
    if (file.size > 20 * 1024 * 1024) {
      toast("图片超过 20 MB 上限", true);
      return;
    }
    var allowed = ["image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp"];
    if (file.type && allowed.indexOf(file.type) < 0) {
      toast("只支持 PNG / JPEG / GIF / WebP / BMP 图片", true);
      return;
    }
    clearPendingImage();
    state.pendingImage = {
      file: file,
      name: file.name || "图片",
      previewUrl: URL.createObjectURL(file)
    };
    updateImagePreview();
  }

  function uploadImageFile(file) {
    var headers = { "X-Bit-Token": TOKEN };
    headers["Content-Type"] = file.type || "application/octet-stream";
    headers["X-File-Name"] = encodeURIComponent(file.name || "image");
    return fetch("/api/upload", {
      method: "POST",
      headers: headers,
      body: file
    }).then(function (res) {
      return res.text().then(function (txt) {
        var data = {};
        try { data = txt ? JSON.parse(txt) : {}; } catch (e) { data = { error: txt }; }
        if (!res.ok) throw new Error(data.error || ("上传失败（" + res.status + "）"));
        return data.image || data;
      });
    });
  }

  function sendMessage(rawText) {
    var text = (rawText || "").trim();
    if (state.chatRunning || state.uploading) return;
    if (!text && !state.pendingImage) return;
    var input = $("#chat-input");
    var pending = state.pendingImage;

    function startChat(imageMeta, previewUrl) {
      if (input) {
        input.value = "";
        autoGrow(input);
      }
      if (pending) {
        // 预览 URL 交给用户气泡继续使用，不在发送时回收
        state.pendingImage = null;
        updateImagePreview();
        var imgInput = $("#chat-image-input");
        if (imgInput) imgInput.value = "";
      }
      addBubble("user", text, pending
        ? { image: imageMeta, imageUrl: previewUrl }
        : null);
      var bubble = addBubble("assistant", "");
      bubble.root.classList.add("thinking");
      setChatRunning(true);
      var body = { text: text };
      if (imageMeta) body.image_id = imageMeta.id;

      fetch("/api/chat", {
        method: "POST",
        headers: { "X-Bit-Token": TOKEN, "Content-Type": "application/json" },
        body: JSON.stringify(body)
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
        setBubbleText(bubble, "⚠️ " + ((err && err.message) || "网络错误"));
        scrollToBottom();
      }).then(function () {
        setChatRunning(false);
        if (state.pendingSwitchSession) {
          var next = state.pendingSwitchSession;
          state.pendingSwitchSession = "";
          resetChatMessages();
          loadSessionDetail(next).then(loadSessionList);
        } else {
          loadSessionList();
        }
        // 同理：回复结束后不再自动 focus，避免手机端输入法反复弹出。
      });
    }

    if (pending) {
      setUploading(true);
      uploadImageFile(pending.file).then(function (meta) {
        setUploading(false);
        startChat(meta, pending.previewUrl);
      }).catch(function (err) {
        setUploading(false);
        toast("图片上传失败：" + ((err && err.message) || "网络错误"), true);
      });
      return;
    }
    startChat(null, "");
  }

  function stopChat() {
    if (!state.chatRunning) return;
    var btn = $("#btn-stop");
    if (btn) { btn.disabled = true; btn.textContent = "停止中…"; }
    api("/api/stop", {}).catch(function () {}).then(function () {
      // 等服务端返回 done 事件后由 sendMessage 的 then 恢复按钮
    });
  }

  function fmtTime(ts) {
    if (!ts) return "";
    var d = new Date(ts * 1000);
    if (isNaN(d.getTime())) return "";
    function pad(n) { return n < 10 ? "0" + n : "" + n; }
    var now = new Date();
    var hm = pad(d.getHours()) + ":" + pad(d.getMinutes());
    if (d.toDateString() === now.toDateString()) return "今天 " + hm;
    var date = (d.getMonth() + 1) + "-" + d.getDate();
    if (d.getFullYear() !== now.getFullYear()) date = d.getFullYear() + "-" + date;
    return date + " " + hm;
  }

  function updateSessionLabel(sid, title) {
    var e = $("#chat-session-label");
    if (!e) return;
    if (sid) state.currentSessionId = sid;
    if (!state.currentSessionId) { e.textContent = "会话准备中…"; return; }
    if (title) state.currentSessionTitle = title;
    if (!state.currentSessionTitle) {
      var found = (state.sessions || []).filter(function (s) {
        return s.id === state.currentSessionId;
      })[0];
      if (found) state.currentSessionTitle = found.title || "新会话";
    }
    e.textContent = state.currentSessionTitle || "新会话";
  }

  function resetChatMessages() {
    var box = messagesEl();
    if (!box) return;
    box.innerHTML = "";
    if (welcomeTemplate) box.appendChild(welcomeTemplate.cloneNode(true));
  }

  function renderSessionMessages(messages) {
    var box = messagesEl();
    if (!box) return;
    box.innerHTML = "";
    if (!messages || !messages.length) {
      if (welcomeTemplate) box.appendChild(welcomeTemplate.cloneNode(true));
      return;
    }
    messages.forEach(function (m) {
      if (!m || !m.role) return;
      var role = m.role === "user" ? "user" : "assistant";
      var useMd = role === "assistant" && m.kind !== "error"
        && m.kind !== "command" && !m.stopped;
      var bubble = addBubble(role, m.text || "", {
        image: m.image || null,
        markdown: useMd
      });
      if (m.kind === "error") bubble.root.classList.add("error");
    });
    scrollToBottom();
  }

  function applySessionDetail(session, opts) {
    opts = opts || {};
    if (!session) return;
    state.currentSessionId = session.id;
    state.currentSessionTitle = session.title || "新会话";
    state.pendingSwitchSession = "";
    updateSessionLabel(session.id, state.currentSessionTitle);
    if (!opts.keepMessages) renderSessionMessages(session.messages || []);
  }

  function loadSessionDetail(sid) {
    var path = "/api/session/detail";
    if (sid) path += "?session_id=" + encodeURIComponent(sid);
    return api(path).then(function (data) {
      applySessionDetail(data.session || data);
      return data;
    }).catch(function (err) {
      toast("加载会话失败：" + errList(err), true);
      throw err;
    });
  }

  function loadSessionList() {
    return api("/api/sessions").then(function (data) {
      state.sessions = data.sessions || [];
      if (data.current_id) state.currentSessionId = data.current_id;
      var found = state.sessions.filter(function (s) {
        return s.id === state.currentSessionId;
      })[0];
      if (found) state.currentSessionTitle = found.title || "新会话";
      updateSessionLabel(state.currentSessionId, state.currentSessionTitle);
      renderSessionList();
      return data;
    });
  }

  function renderSessionList() {
    var ul = $("#session-list");
    if (!ul) return;
    ul.innerHTML = "";
    var list = state.sessions || [];
    if (!list.length) {
      ul.appendChild(el("li", { class: "session-empty", text: "还没有历史会话" }));
      return;
    }
    list.forEach(function (s) {
      var active = s.id === state.currentSessionId;
      var item = el("li", { class: "session-item" + (active ? " active" : "") });
      var main = el("button", { class: "session-main", type: "button" }, [
        el("span", { class: "session-title", text: s.title || "新会话" }),
        el("span", { class: "session-meta", text: fmtTime(s.updated_at) + " · " + (s.count || 0) + " 条" })
      ]);
      main.addEventListener("click", function () { switchSession(s.id); });
      var del = el("button", {
        class: "session-del", type: "button", title: "删除会话",
        "aria-label": "删除会话", text: "删除"
      });
      del.addEventListener("click", function (ev) {
        ev.stopPropagation();
        deleteSession(s.id);
      });
      item.appendChild(main);
      item.appendChild(del);
      ul.appendChild(item);
    });
  }

  function openSessionDrawer() {
    var d = $("#session-drawer");
    if (!d) return;
    renderSessionList();
    d.hidden = false;
    loadSessionList().catch(function () {});
  }

  function closeSessionDrawer() {
    var d = $("#session-drawer");
    if (d) d.hidden = true;
  }

  function switchSession(id) {
    if (state.chatRunning || state.uploading) {
      toast("请先等待当前对话结束", true);
      return;
    }
    if (!id || id === state.currentSessionId) {
      closeSessionDrawer();
      return;
    }
    api("/api/session/switch", { session_id: id }).then(function (data) {
      applySessionDetail(data.session);
      closeSessionDrawer();
      return loadSessionList();
    }).catch(function (err) { toast(errList(err), true); });
  }

  function deleteSession(id) {
    if (state.chatRunning || state.uploading) {
      toast("请先等待当前对话结束", true);
      return;
    }
    var item = (state.sessions || []).filter(function (s) { return s.id === id; })[0];
    var title = item ? item.title : "该会话";
    if (!window.confirm("确定删除「" + title + "」吗？聊天记录和图片会一起删除。")) return;
    api("/api/session/delete", { session_id: id }).then(function (data) {
      applySessionDetail(data.session);
      return loadSessionList();
    }).then(function () {
      toast("会话已删除");
    }).catch(function (err) { toast(errList(err), true); });
  }

  function newSession() {
    if (state.chatRunning || state.uploading) {
      toast("请先停止当前对话", true);
      return;
    }
    clearPendingImage();
    api("/api/session/new", {}).then(function (data) {
      return loadSessionDetail(data.session_id).then(loadSessionList);
    }).then(function () {
      closeSessionDrawer();
      toast("已开启新会话");
    }).catch(function (err) { toast(errList(err), true); });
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
    var listBtn = $("#btn-session-list");
    if (listBtn) listBtn.addEventListener("click", openSessionDrawer);
    var closeBtn = $("#btn-close-sessions");
    if (closeBtn) closeBtn.addEventListener("click", closeSessionDrawer);
    var drawer = $("#session-drawer");
    if (drawer) {
      drawer.addEventListener("click", function (e) {
        if (e.target && e.target.getAttribute("data-close-drawer") !== null) {
          closeSessionDrawer();
        }
      });
    }
    var attach = $("#btn-attach-image");
    var imgInput = $("#chat-image-input");
    var removeImg = $("#btn-remove-image");
    if (attach) attach.addEventListener("click", pickImageFile);
    if (imgInput) {
      imgInput.addEventListener("change", function () {
        var f = imgInput.files && imgInput.files[0];
        onImageSelected(f);
        imgInput.value = "";
      });
    }
    if (removeImg) removeImg.addEventListener("click", function () { clearPendingImage(); });
    if (input) {
      input.addEventListener("input", function () { autoGrow(input); });
      input.addEventListener("keydown", function (e) {
        if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
          e.preventDefault();
          if (!state.chatRunning && !state.uploading) sendMessage(input.value);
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
        form.appendChild(el("div", { class: "advanced-title", text: "高级设置（视觉 / 搜索 / 企业微信 / 飞书 / Slack / MQTT / 运行参数）" }));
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
      // 保存配置会重建比特核心，但当前会话 / 历史 / 气泡保留，不重置界面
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
    updateSessionLabel(data.session_id, data.session_title);

    // 概览
    cards.appendChild(el("div", { class: "card" }, [
      el("h3", { text: "概览" }),
      kvList([
        ["版本", "v" + (data.version || "?")],
        ["运行时长", fmtUptime(data.uptime_sec)],
        ["对话", data.chat_busy ? "进行中" : "空闲"],
        ["会话", (data.session_title || "新会话") + " · " +
                 (data.session_id || "").slice(0, 18) + "…"]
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

    // 平台机器人（企业微信 / 飞书，同一时间只托管一个）
    var b = data.bridge || {};
    var bridgeLabel = b.platform_label || "机器人";
    var stateText = BRIDGE_STATE_TEXT[b.state] || b.state || "未知";
    var bridgeBadge = el("span", {
      class: "badge " + (b.state === "running" ? "ok" : (b.state === "error" ? "warn" : "")),
      text: stateText
    });
    var bridgeCard = el("div", { class: "card" });
    bridgeCard.appendChild(el("h3", { text: bridgeLabel + "（同进程托管）" }));
    bridgeCard.appendChild(kvList([
      ["平台", bridgeLabel],
      ["状态", bridgeBadge],
      ["连接", b.connected === null || b.connected === undefined ? "—" : (b.connected ? "已订阅" : "未订阅")],
      ["详情", b.detail || "—"],
      ["最近错误", b.error ? el("span", { class: "result err", text: b.error }) : "—"],
      ["启动时间", b.started_at || "—"]
    ]));
    var actions = el("div", { class: "bridge-actions" });
    var startBtn = el("button", {
      class: "btn primary small", type: "button", text: "启动" + bridgeLabel,
      disabled: b.state === "running" || b.state === "starting"
    });
    var stopBtn = el("button", {
      class: "btn danger small", type: "button", text: "停止",
      disabled: !(b.state === "running" || b.state === "starting" || b.state === "stopping")
    });
    startBtn.addEventListener("click", function () {
      startBtn.disabled = true;
      api("/api/bridge/start", {}).then(function () {
        toast(bridgeLabel + "已启动"); return loadStatus();
      }).catch(function (err) {
        toast(errList(err), true); return loadStatus();
      });
    });
    stopBtn.addEventListener("click", function () {
      stopBtn.disabled = true;
      api("/api/bridge/stop", {}).then(function () {
        toast(bridgeLabel + "已停止"); return loadStatus();
      }).catch(function (err) {
        toast(errList(err), true); return loadStatus();
      });
    });
    actions.appendChild(startBtn);
    actions.appendChild(stopBtn);
    bridgeCard.appendChild(actions);
    bridgeCard.appendChild(el("p", {
      class: "hint",
      text: "同一时间只托管一个平台（企业微信 / 飞书），可在「配置」页切换；同一个机器人只允许一个实例在线。"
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

  // ---------------- 检查更新（Android 壳注入 app_ver） ----------------

  function queryParam(name) {
    var q = window.location.search || "";
    var m = new RegExp("[?&]" + name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "=([^&]*)").exec(q);
    if (!m) return "";
    try { return decodeURIComponent(m[1].replace(/\+/g, " ")); } catch (e) { return m[1]; }
  }

  function appRuntimeInfo() {
    var vc = parseInt(queryParam("app_ver"), 10);
    return {
      versionCode: (isFinite(vc) && vc > 0) ? vc : 0,
      versionName: queryParam("app_ver_name")
    };
  }

  function openExternalUrl(url) {
    if (!url) return;
    if (window.BitAndroid && typeof window.BitAndroid.openExternal === "function") {
      try { window.BitAndroid.openExternal(url); return; } catch (e) {}
    }
    var a = document.createElement("a");
    a.href = url;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
  }

  function initUpdateCheck() {
    var info = appRuntimeInfo();
    // 仅在 Android 壳里检查移动端更新；PC 浏览器没有 app_ver，不弹安装包提示。
    if (!info.versionCode) return;
    api("/api/update?version_code=" + encodeURIComponent(String(info.versionCode)))
      .then(function (data) {
        if (!data || !data.ok || !data.has_update || !data.latest) return;
        var latest = data.latest;
        try {
          if (window.sessionStorage.getItem("bit-update-dismissed")
              === String(latest.versionCode)) return;
        } catch (e) {}
        var banner = $("#update-banner");
        var titleEl = $("#update-title");
        var notesEl = $("#update-notes");
        var dlBtn = $("#btn-update-download");
        var mirrorBtn = $("#btn-update-mirror");
        var closeBtn = $("#btn-update-dismiss");
        if (!banner || !dlBtn) return;
        var title = "发现新版本 " + (latest.versionName || "");
        if (info.versionName) title += "（当前 " + info.versionName + "）";
        if (titleEl) titleEl.textContent = title;
        if (notesEl) notesEl.textContent = latest.notes || "点击下载最新安装包，安装后数据会保留。";
        var primary = latest.downloadUrl || latest.mirrorUrl || "";
        var mirror = latest.mirrorUrl || "";
        dlBtn.hidden = !primary;
        dlBtn.onclick = function () { openExternalUrl(primary); };
        if (mirrorBtn) {
          mirrorBtn.hidden = !mirror || mirror === primary;
          mirrorBtn.onclick = function () { openExternalUrl(mirror); };
        }
        if (closeBtn) {
          closeBtn.onclick = function () {
            banner.hidden = true;
            try {
              window.sessionStorage.setItem("bit-update-dismissed", String(latest.versionCode));
            } catch (e) {}
          };
        }
        banner.hidden = false;
      })
      .catch(function () {});
  }

  // ---------------- 启动 ----------------

  function initMarkdownLinks() {
    document.addEventListener("click", function (ev) {
      var node = ev.target;
      var a = null;
      while (node && node !== document) {
        if (node.nodeType === 1 && node.tagName === "A") { a = node; break; }
        if (node.nodeType === 1 && node.classList && node.classList.contains("md")) return;
        node = node.parentNode;
      }
      if (!a) return;
      var md = null;
      var p = a.parentNode;
      while (p && p !== document) {
        if (p.nodeType === 1 && p.classList && p.classList.contains("md")) { md = p; break; }
        p = p.parentNode;
      }
      if (!md) return;
      var href = a.getAttribute("href") || "";
      if (!/^https?:\/\//i.test(href)) { ev.preventDefault(); return; }
      ev.preventDefault();
      openExternalUrl(href);
    });
  }

  function init() {
    $all(".tab").forEach(function (t) {
      t.addEventListener("click", function () { switchTab(t.dataset.tab); });
    });
    initMarkdownLinks();
    initChat();
    initConfig();
    initStatus();
    initUpdateCheck();
    loadConfig();
    loadStatus();
    loadSessionList().then(function () {
      return loadSessionDetail(state.currentSessionId);
    }).catch(function () {});
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
