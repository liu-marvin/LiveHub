/*
 * Shared console shell logic. Pure vanilla JS: no build chain, no framework CDN.
 *
 * Contract points implemented here:
 *  - Error DOUBLE judgement: HTTP 2xx AND code === 0 is the ONLY success.
 *  - State triple-encoding: colour + icon + text (never colour alone).
 *  - Idempotent intent id: crypto.randomUUID() minted ONCE at intent-creation
 *    time, stored in component state, REUSED on failure retry.
 *  - env / provider_mode are server-written; the client never submits them
 *    (the only exception is /api/audit?env=, a read-only FILTER).
 *  - The header env/mode badge is a dropdown bound to GET/POST /api/mode. It
 *    switches the in-process runtime mode only; it never writes env/provider_mode.
 */
(function () {
  "use strict";

  // ---------------------------------------------------------------------------
  // State tokens: colour + icon + text (triple encoding).
  // ---------------------------------------------------------------------------
  var STATE_TOKENS = {
    ok:      { color: "#16794a", bg: "#e6f4ec", icon: "\u25CF", label: "\u6B63\u5E38" },
    empty:   { color: "#4a5568", bg: "#eef1f5", icon: "\u25CB", label: "\u7A7A" },
    load:    { color: "#8a6100", bg: "#fff5d6", icon: "\u25CC", label: "\u52A0\u8F7D\u4E2D" },
    error:   { color: "#a12626", bg: "#fdeaea", icon: "\u25B2", label: "\u9519\u8BEF" },
    denied:  { color: "#6b3fa0", bg: "#f1eafa", icon: "\u2298", label: "\u65E0\u6743\u9650" },
    dry_run: { color: "#1558a6", bg: "#e5effa", icon: "\u25C8", label: "DRY_RUN" },
    gray:    { color: "#8a6100", bg: "#fff5d6", icon: "\u25C8", label: "GRAY" },
    live:    { color: "#a12626", bg: "#fdeaea", icon: "\u25C6", label: "LIVE" }
  };

  function esc(v) {
    return String(v === null || v === undefined ? "" : v)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function badge(state) {
    var t = STATE_TOKENS[state] || STATE_TOKENS.empty;
    return '<span class="badge" style="color:' + t.color + ';background:' + t.bg +
      '" role="status"><span class="badge-icon" aria-hidden="true">' + t.icon +
      '</span><span>' + esc(t.label) + "</span></span>";
  }

  function envBadge(env) {
    return badge(String(env || "").toLowerCase());
  }

  function setState(el, state, note) {
    if (!el) return;
    el.innerHTML = badge(state) + (note ? ' <span class="hint">' + esc(note) + "</span>" : "");
  }

  // ---------------------------------------------------------------------------
  // API layer with error double judgement (baseline 9.2).
  // ---------------------------------------------------------------------------
  function ApiError(httpStatus, code, message) {
    Error.call(this, message);
    this.name = "ApiError";
    this.httpStatus = httpStatus;
    this.code = code;
    this.message = message;
  }
  ApiError.prototype = Object.create(Error.prototype);
  ApiError.prototype.constructor = ApiError;

  async function api(path, options) {
    var opts = Object.assign({}, options || {});
    opts.headers = Object.assign({ Accept: "application/json" }, opts.headers || {});
    if (opts.body && typeof opts.body === "object") {
      opts.body = JSON.stringify(opts.body);
      opts.headers["Content-Type"] = "application/json";
    }
    var res = await fetch(path, opts);
    var envelope = null;
    try { envelope = await res.json(); } catch (_) { envelope = null; }
    var code = envelope && typeof envelope.code === "number" ? envelope.code : null;
    // HTTP 200 can still carry a business failure code; a missing envelope is
    // also a failure. Only (2xx AND code===0) is success.
    if (!res.ok || code === null || code !== 0) {
      var msg = (envelope && envelope.message) || res.statusText || "unknown error";
      throw new ApiError(res.status, code, msg);
    }
    return envelope;
  }

  function showError(err) {
    var box = document.getElementById("global-error");
    if (!box) return;
    var http = err && err.httpStatus !== undefined ? err.httpStatus : "-";
    var code = err && err.code !== null && err.code !== undefined ? err.code : "\u65E0\u5305\u7EDC";
    box.textContent = "\u8BF7\u6C42\u5931\u8D25 \u00B7 HTTP " + http + " \u00B7 code " + code +
      " \u00B7 " + (err && err.message ? err.message : "unknown error");
    box.style.display = "block";
  }

  function clearError() {
    var box = document.getElementById("global-error");
    if (box) { box.textContent = ""; box.style.display = "none"; }
  }

  // ---------------------------------------------------------------------------
  // Idempotent intent ids: minted once per intent, reused on retry.
  // ---------------------------------------------------------------------------
  var INTENTS = Object.create(null);
  function intent(scope) {
    if (!INTENTS[scope]) {
      INTENTS[scope] = (window.crypto && crypto.randomUUID)
        ? crypto.randomUUID()
        : "req-" + Date.now() + "-" + Math.random().toString(16).slice(2);
    }
    return INTENTS[scope];
  }
  function resetIntent(scope, labelEl) {
    delete INTENTS[scope];
    if (labelEl) labelEl.textContent = "\uFF08\u5C1A\u672A\u751F\u6210\uFF09";
  }

  // ---------------------------------------------------------------------------
  // Shared blocks: audit (env colouring) + header env/mode dropdown.
  // ---------------------------------------------------------------------------
  var AUDIT_EMPTY_ROW = '<tr><td colspan="6">' + badge("empty") + " \u65E0\u5BA1\u8BA1\u8BB0\u5F55</td></tr>";

  async function loadAudit() {
    var envEl = document.getElementById("audit-env");
    var limitEl = document.getElementById("audit-limit");
    var stateEl = document.getElementById("audit-state");
    var tbody = document.getElementById("audit-rows");
    if (!tbody) return;
    var qs = new URLSearchParams();
    var env = envEl && envEl.value ? envEl.value : "";
    if (env) qs.set("env", env); // read-only FILTER, the one documented exemption
    qs.set("limit", String(limitEl && limitEl.value ? limitEl.value : "20"));
    setState(stateEl, "load", "\u8BFB\u53D6\u5BA1\u8BA1\u4E2D\u2026");
    try {
      clearError();
      var out = await api("/api/audit?" + qs.toString());
      var data = out.data || {};
      var items = data.items || [];
      tbody.innerHTML = items.length
        ? items.map(function (r) {
            return "<tr><td>" + esc(r.audit_id) + "</td><td>" + envBadge(r.env) +
              "</td><td>" + esc(r.event_type) + "</td><td>" + esc(r.action) + " / " +
              esc(r.result) + "</td><td>" + esc(r.occurred_at) + "</td><td>" +
              esc(r.trace_id) + "</td></tr>";
          }).join("")
        : AUDIT_EMPTY_ROW;
      setState(stateEl, items.length ? "ok" : "empty",
        "total=" + esc(data.total) + " \u00B7 order_by=" + esc(data.order_by));
    } catch (err) {
      tbody.innerHTML = '<tr><td colspan="6">' + badge("error") + " \u8BFB\u53D6\u5931\u8D25</td></tr>";
      setState(stateEl, "error", err.message);
      showError(err);
    }
  }

  function renderSettings() {
    var tbody = document.getElementById("settings-rows");
    if (!tbody) return;
    var rows = [
      ["\u8FD0\u884C\u73AF\u5883 env", "DRY_RUN", "server_snapshot() \u6052 DRY_RUN\uFF1B\u5BA2\u6237\u7AEF\u63D0\u4EA4\u5373 422"],
      ["provider_mode", "\u914D\u7F6E\u6001\uFF1A\u672A\u8BFB\u53D6\u660E\u6587", "\u670D\u52A1\u7AEF\u5199\uFF0C\u4E0D\u4E0B\u53D1\u503C"],
      ["\u5E73\u53F0\u5BC6\u94A5", "\u914D\u7F6E\u6001\uFF1A\u672A\u8BFB\u53D6\uFF08DRY_RUN\uFF09", "\u65E0\u660E\u6587\u3001\u65E0\u5230\u671F\u65F6\u95F4\u5916\u6CC4"],
      ["\u4E0A\u6E38 A/B \u5730\u5740", "\u914D\u7F6E\u6001\uFF1A\u672A\u4E0B\u53D1", "debug \u7AEF\u70B9\u5DF2\u8131\u654F"]
    ];
    tbody.innerHTML = rows.map(function (r) {
      return "<tr><td>" + esc(r[0]) + "</td><td>" + badge("empty") + " " +
        esc(r[1]) + "</td><td>" + esc(r[2]) + "</td></tr>";
    }).join("");
  }

  function renderVerifyList() {
    var el = document.getElementById("verify-list");
    if (!el) return;
    var pending = ["LCP \u2264 2.5s", "INP \u2264 200ms", "CLS \u2264 0.1",
      "\u89C6\u9891\u5207\u6362 0 \u9ED1\u5E27\uFF08Range 206 \u5DF2\u672C\u5730\u5B9E\u73B0\uFF09", "WCAG AA 4.5:1",
      "\u5B8C\u6574\u4E94\u6001\u4E0E\u771F\u5B9E\u76F4\u64AD\u6D41"];
    // Every item is explicitly PENDING, never a claimed pass (D-B6).
    el.innerHTML = pending.map(function (p) {
      return badge("load") + " <span class='hint'>" + esc(p) + " \u3010\u5F85\u771F\u673A\u9A8C\u8BC1\u3011</span>";
    }).join(" ");
  }

  // ---------------------------------------------------------------------------
  // Profile A: eight-stage job board + bundle + auto-publish status.
  // ---------------------------------------------------------------------------
  var STAGES = ["DRAFT", "SCRIPTED", "TTS_DONE", "RENDERED",
    "NORMALIZED", "COMPOSED", "QC_PASSED", "PUBLISHED"];

  async function loadStatusA() {
    var grid = document.getElementById("job-stages");
    var stateEl = document.getElementById("job-state");
    var facts = document.getElementById("scheduler-facts");
    var activeEl = document.getElementById("active-bundle");
    setState(stateEl, "load", "\u8BFB\u53D6 A \u72B6\u6001\u4E2D\u2026");
    try {
      clearError();
      var out = await api("/api/status?profile=A");
      var d = out.data || {};
      var dist = d.stage_distribution || {};
      grid.innerHTML = STAGES.map(function (s) {
        return '<div class="tile"><div class="k">' + esc(s) + '</div><div class="v">' +
          esc(dist[s] === undefined ? 0 : dist[s]) + "</div></div>";
      }).join("");
      setState(stateEl, "ok", "profile=A \u00B7 DRY_RUN");
      activeEl.innerHTML = d.active_bundle
        ? badge("ok") + " " + esc(d.active_bundle)
        : badge("empty") + " \u65E0 ACTIVE bundle";
      var pairs = [
        ["queued", d.queued], ["batches", d.batches],
        ["auto_publish_paused", d.auto_publish_paused],
        ["daily_target", d.daily_target], ["blocked", d.blocked],
        ["schema_version", d.schema_version]
      ];
      facts.innerHTML = pairs.map(function (p) {
        return '<div class="tile"><div class="k">' + esc(p[0]) + '</div><div class="v">' +
          esc(p[1]) + "</div></div>";
      }).join("");
    } catch (err) {
      setState(stateEl, "error", err.message);
      grid.innerHTML = badge("error") + " <span class='hint'>A \u4E0A\u6E38\u4E0D\u53EF\u8FBE\uFF08\u58F3\u8FD4\u56DE 503\uFF09</span>";
      showError(err);
    }
  }

  // ---------------------------------------------------------------------------
  // Profile A: model-driven generation (images + theme -> clip).
  // ---------------------------------------------------------------------------
  function fileToDataUri(input) {
    return new Promise(function (resolve) {
      var f = input && input.files && input.files[0];
      if (!f) return resolve("");
      var reader = new FileReader();
      reader.onload = function () { resolve(String(reader.result || "")); };
      reader.onerror = function () { resolve(""); };
      reader.readAsDataURL(f);
    });
  }

  async function filesToDataUris(input) {
    if (!input || !input.files) return [];
    var out = [];
    for (var i = 0; i < input.files.length; i++) {
      var single = { files: [input.files[i]] };
      out.push(await fileToDataUri(single));
    }
    return out;
  }

  async function generateClip() {
    var label = document.getElementById("gen-state");
    var resultEl = document.getElementById("gen-result");
    setState(label, "load", "生成中…");
    try {
      clearError();
      var person = await fileToDataUri(document.getElementById("gen-person"));
      var product = await fileToDataUri(document.getElementById("gen-product-img"));
      var bg = await fileToDataUri(document.getElementById("gen-bg"));
      var props = await filesToDataUris(document.getElementById("gen-props"));
      var payload = {
        theme: (document.getElementById("gen-theme") || {}).value || "",
        product_id: (document.getElementById("gen-product") || {}).value || "",
        count: parseInt((document.getElementById("gen-count") || {}).value || "1", 10),
        clip_duration_s: parseInt((document.getElementById("gen-duration") || {}).value || "8", 10),
        prompt: (document.getElementById("gen-prompt") || {}).value || "",
        request_id: intent("generate")
      };
      if (person) payload.person_image = person;
      if (product) payload.product_image = product;
      if (bg) payload.background_image = bg;
      if (props.length) payload.prop_images = props;
      var out = await api("/api/generate", { method: "POST", body: payload });
      setState(label, "ok", "已提交生成");
      resultEl.textContent = JSON.stringify(out.data, null, 2);
      loadStatusA(); // refresh board after generation
    } catch (err) {
      setState(label, "error", err.message);
      resultEl.textContent = "";
      showError(err);
    }
  }

  // ---------------------------------------------------------------------------
  // Profile B: state machine, event bench, emergency stop, recover, alerts.
  // ---------------------------------------------------------------------------
  async function loadStatusB() {
    var facts = document.getElementById("state-facts");
    var stateEl = document.getElementById("state-badges");
    setState(stateEl, "load", "\u8BFB\u53D6 B \u72B6\u6001\u4E2D\u2026");
    try {
      clearError();
      var out = await api("/api/status?profile=B");
      var d = out.data || {};
      var keys = Object.keys(d).slice(0, 8);
      facts.innerHTML = keys.length
        ? keys.map(function (k) {
            return '<div class="tile"><div class="k">' + esc(k) + '</div><div class="v">' +
              esc(typeof d[k] === "object" ? JSON.stringify(d[k]) : d[k]) + "</div></div>";
          }).join("")
        : badge("empty") + " <span class='hint'>\u65E0\u72B6\u6001\u5B57\u6BB5</span>";
      setState(stateEl, keys.length ? "ok" : "empty", "profile=B \u00B7 DRY_RUN");
    } catch (err) {
      setState(stateEl, "error", err.message);
      facts.innerHTML = badge("error") + " <span class='hint'>B \u4E0A\u6E38\u4E0D\u53EF\u8FBE\uFF08\u58F3\u8FD4\u56DE 503\uFF09</span>";
      showError(err);
    }
  }

  // -------------------------------------------------------------------------
  // Profile B: five one-click event presets + local real-mp4 playback preview.
  // -------------------------------------------------------------------------
  var EVENT_PRESETS = {
    enter: { label: "新用户进场", kind: "enter",
             text: "欢迎新朋友刚进直播间", user: "viewer-enter", intent: "greeting" },
    chat: { label: "用户交流", kind: "chat",
            text: "大家好，主播讲得挺清楚的", user: "viewer-chat", intent: "general" },
    gift: { label: "用户刷礼物", kind: "gift",
            text: "送出 小心心 x10，谢谢主播", user: "viewer-gift", intent: "thanks" },
    question: { label: "用户提问", kind: "chat",
                text: "这个多少钱？有优惠吗？", user: "viewer-ask", intent: "price" },
    idle: { label: "冷场", kind: "timer",
            text: "（冷场：无观众发言，定时填充）", user: "", intent: "general" }
  };

  var EVENT_LOG = [];

  function renderEventLog() {
    var tbody = document.getElementById("event-log");
    if (!tbody) return;
    tbody.innerHTML = EVENT_LOG.length
      ? EVENT_LOG.map(function (r) {
          return "<tr><td>" + esc(r.time) + "</td><td>" + esc(r.label) +
            " <span class='hint'>" + esc(r.kind) + "</span></td><td class='idem'>" +
            esc(r.id) + "</td><td>" + badge(r.ok ? "ok" : "error") + " " +
            esc(r.status) + "</td><td>" + esc(r.clips) + "</td></tr>";
        }).join("")
      : '<tr><td colspan="5">' + badge("empty") + " 暂无事件测试记录</td></tr>";
  }

  function appendEventLog(label, kind, id, out, err) {
    var d = (out && out.data) || {};
    var dec = d.decision || {};
    EVENT_LOG.unshift({
      time: new Date().toLocaleTimeString("zh-CN", { hour12: false }),
      label: label, kind: kind, id: id, ok: !err,
      status: err ? err.message : (d.replay ? "重放 replay（幂等命中）" : (dec.status || "已受理")),
      clips: (dec.clips || []).join(", ") || "-"
    });
    EVENT_LOG = EVENT_LOG.slice(0, 8);
    renderEventLog();
  }

  function applyPreset(key) {
    var p = EVENT_PRESETS[key];
    if (!p) return;
    var fields = { "ev-kind": p.kind, "ev-text": p.text,
                   "ev-user": p.user, "ev-intent": p.intent };
    Object.keys(fields).forEach(function (id) {
      var el = document.getElementById(id);
      if (el) el.value = fields[id];
    });
    var src = document.getElementById("ev-source");
    if (src && !src.value.trim()) src.value = "console";
    Array.prototype.forEach.call(
      document.querySelectorAll("#event-presets button.preset"),
      function (b) { b.setAttribute("aria-pressed", b.dataset.preset === key ? "true" : "false"); }
    );
    // Every preset click is a DISTINCT event: a reused id would be deduped by B.
    resetIntent("event", document.getElementById("event-intent"));
    submitEvent(p.label);
  }

  function setPreviewMeta(id, value) {
    var el = document.getElementById(id);
    if (el) el.textContent = String(value === undefined || value === null ? "-" : value);
  }

  async function loadPreviewClips() {
    var sel = document.getElementById("preview-clip");
    var stateEl = document.getElementById("preview-state");
    if (!sel) return;
    setState(stateEl, "load", "读取 ACTIVE bundle 切片列表…");
    try {
      var out = await api("/api/preview/clips");
      var d = out.data || {};
      var items = (d.clips || []).filter(function (c) { return c.available && c.url; });
      var previous = sel.value;
      sel.innerHTML = items.length
        ? items.map(function (c) {
            return '<option value="' + esc(c.clip_id) + '">' + esc(c.clip_id) +
              " · " + Math.round((c.bytes || 0) / 1024) + " KB</option>";
          }).join("")
        : '<option value="">（无可预览切片）</option>';
      if (previous && items.some(function (c) { return c.clip_id === previous; })) {
        sel.value = previous;
      }
      setPreviewMeta("preview-bundle", d.bundle_version);
      setPreviewMeta("preview-count", items.length);
      setState(stateEl, items.length ? "ok" : "empty",
        "ACTIVE bundle=" + String(d.bundle_version || "-") + " · 可用切片=" + items.length);
      if (items.length) playPreview(sel.value || items[0].clip_id);
    } catch (err) {
      setState(stateEl, "error", err.message);
      sel.innerHTML = '<option value="">（列表不可用）</option>';
      showError(err);
    }
  }

  function playPreview(clipId) {
    var video = document.getElementById("preview-video");
    var sel = document.getElementById("preview-clip");
    var stateEl = document.getElementById("preview-state");
    if (!video || !clipId) return;
    if (sel) sel.value = clipId;
    video.muted = true; // muted autoplay is permitted by browsers
    video.src = "/api/preview/" + encodeURIComponent(clipId);
    video.load();
    setState(stateEl, "load", "加载本地 mp4 · " + clipId);
    video.addEventListener("loadedmetadata", function () {
      setPreviewMeta("preview-duration", isFinite(video.duration)
        ? video.duration.toFixed(1) + " s" : "-");
    }, { once: true });
    var attempt = video.play();
    if (attempt && typeof attempt.then === "function") {
      attempt.then(function () {
        setState(stateEl, "ok", "本地预览播放中 · " + clipId + "（静音，可拖动进度）");
      }).catch(function () {
        setState(stateEl, "empty", "已加载 " + clipId + "；浏览器拦截自动播放，点播放器播放键即可");
      });
    }
  }

  function previewClip(clipId) {
    var sel = document.getElementById("preview-clip");
    var stateEl = document.getElementById("preview-state");
    if (!sel || !clipId) return;
    var exists = Array.prototype.some.call(sel.options, function (o) {
      return o.value === clipId;
    });
    if (!exists) {
      setState(stateEl, "empty", "命中切片 " + clipId + " 不在当前 ACTIVE bundle 预览列表");
      return;
    }
    playPreview(clipId);
  }

  async function submitEvent(presetLabel) {
    var label = document.getElementById("event-intent");
    var stateEl = document.getElementById("event-state");
    var resultEl = document.getElementById("event-result");
    var id = intent("event"); // minted ONCE here, reused on retry
    label.textContent = id;
    setState(stateEl, "load", "\u63D0\u4EA4\u610F\u56FE\u4E2D\u2026");
    // D-B15 payload stays byte-for-byte {kind, source, text, event_id} when the
    // optional user / intent inputs are empty; presets add them explicitly.
    var payload = {
      kind: (document.getElementById("ev-kind") || {}).value || "comment",
      source: (document.getElementById("ev-source") || {}).value || "console",
      text: (document.getElementById("ev-text") || {}).value || "",
      event_id: id
    };
    var user = ((document.getElementById("ev-user") || {}).value || "").trim();
    var intentValue = ((document.getElementById("ev-intent") || {}).value || "").trim();
    if (user) payload.user = user;
    if (intentValue) payload.intent = intentValue;
    try {
      clearError();
      var out = await api("/api/event", { method: "POST", body: payload });
      setState(stateEl, "ok", "\u610F\u56FE\u5DF2\u63D0\u4EA4\uFF0CID \u590D\u7528");
      resultEl.textContent = JSON.stringify(out.data, null, 2);
      appendEventLog(presetLabel || "手动事件", payload.kind, id, out, null);
      // Show the clip B actually selected, so event testing is visible.
      var clips = ((out.data || {}).decision || {}).clips || [];
      if (clips.length) previewClip(String(clips[0]));
    } catch (err) {
      setState(stateEl, "error", "\u91CD\u8BD5\u5C06\u590D\u7528\u540C\u4E00 ID: " + id);
      resultEl.textContent = "";
      appendEventLog(presetLabel || "手动事件", payload.kind, id, null, err);
      showError(err);
    }
  }

  async function emergencyStop() {
    var live = document.getElementById("estop-live");
    var id = intent("estop");
    live.innerHTML = badge("load") + " \u5236\u52A8\u63D0\u4EA4\u4E2D\u2026";
    // First-class action: no disabled state, no confirm dialog, no extra gate.
    try {
      clearError();
      await api("/api/emergency_stop", {
        method: "POST",
        body: { reason: "console top-bar emergency stop", source: "console",
                operator: "operator", request_id: id }
      });
      live.innerHTML = badge("ok") + " \u5DF2\u5207\u5B89\u5168\u6001 (SAFE) \u00B7 request_id=" + esc(id);
      var video = document.getElementById("preview-video");
      if (video && !video.paused) video.pause();
      setState(document.getElementById("preview-state"), "empty",
        "安全态：本地预览已暂停（mp4 预览，非直播流）");
    } catch (err) {
      live.innerHTML = badge("error") + " \u5236\u52A8\u8BF7\u6C42\u5931\u8D25\uFF08\u91CD\u8BD5\u590D\u7528\u540C\u4E00 ID\uFF09";
      showError(err);
    }
  }

  async function recover() {
    var label = document.getElementById("recover-intent");
    var stateEl = document.getElementById("recover-state");
    var id = intent("recover");
    label.textContent = id;
    setState(stateEl, "load", "\u6062\u590D\u4E2D\u2026");
    try {
      clearError();
      await api("/api/recover", { method: "POST", body: { request_id: id } });
      setState(stateEl, "ok", "\u5DF2\u6062\u590D AI_LIVE");
      setState(document.getElementById("preview-state"), "ok",
        "已恢复 AI_LIVE · 本地预览可继续播放");
    } catch (err) {
      setState(stateEl, "error", err.message);
      showError(err);
    }
  }

  async function loadAlerts() {
    var stateEl = document.getElementById("alerts-state");
    var tbody = document.getElementById("alerts-rows");
    if (!tbody) return;
    setState(stateEl, "load", "\u8BFB\u53D6\u544A\u8B66\u4E2D\u2026");
    try {
      clearError();
      var out = await api("/api/alerts?limit=20");
      var items = (out.data && out.data.items) || [];
      tbody.innerHTML = items.length
        ? items.map(function (r) {
            return "<tr><td>" + esc(r.alert_id) + "</td><td>" + esc(r.severity) +
              "</td><td>" + esc(r.event_type) + "</td><td>" + esc(r.channel) +
              "</td><td>" + esc(r.delivered) + "</td><td>" + esc(r.occurred_at) + "</td></tr>";
          }).join("")
        : '<tr><td colspan="6">' + badge("empty") + " \u65E0\u544A\u8B66\uFF08DRY-RUN \u9759\u9ED8\uFF09</td></tr>";
      setState(stateEl, items.length ? "ok" : "empty", "total=" + esc(out.data.total));
    } catch (err) {
      tbody.innerHTML = '<tr><td colspan="6">' + badge("error") + " \u8BFB\u53D6\u5931\u8D25</td></tr>";
      setState(stateEl, "error", err.message);
      showError(err);
    }
  }

  // ---------------------------------------------------------------------------
  // Profile B: runtime mode + RTMP stream control.
  // ---------------------------------------------------------------------------
  function renderMode(data) {
    var box = document.getElementById("stream-state");
    if (!box) return;
    var mode = data && data.mode ? data.mode : "?";
    var live = mode === "live";
    var txt = "模式=" + mode + " · " + (data.streaming ? "推流中" : "未推流") +
      " · 当前切片=" + (data.current_clip || "-") +
      " · RTMP=" + (data.rtmp_configured ? (data.rtmp_endpoint_redacted || "已配置") : "未配置");
    box.innerHTML = badge(live ? "live" : "dry_run") + " <span class='hint'>" + esc(txt) + "</span>";
    var urlInput = document.getElementById("stream-rtmp");
    if (urlInput && data.rtmp_endpoint_redacted) {
      urlInput.placeholder = data.rtmp_endpoint_redacted;
    }
  }

  async function loadMode() {
    try {
      clearError();
      var out = await api("/api/mode");
      renderMode(out.data);
    } catch (err) {
      showError(err);
    }
  }

  async function setMode(newMode) {
    try {
      clearError();
      var body = { mode: newMode, request_id: intent("mode") };
      var url = (document.getElementById("stream-rtmp") || {}).value || "";
      if (newMode === "live" && url.trim()) body.rtmp_url = url.trim();
      var out = await api("/api/mode", { method: "POST", body: body });
      renderMode(out.data);
    } catch (err) {
      showError(err);
    }
  }

  async function streamPlay() {
    var stateEl = document.getElementById("stream-action-state");
    setState(stateEl, "load", "推流启动中…");
    try {
      clearError();
      var clip = (document.getElementById("stream-clip") || {}).value || "";
      var body = { request_id: intent("stream_play") };
      if (clip.trim()) body.clip_id = clip.trim();
      var out = await api("/api/stream/play", { method: "POST", body: body });
      setState(stateEl, "ok", "已下发播放");
      document.getElementById("stream-result").textContent = JSON.stringify(out.data, null, 2);
      loadMode();
    } catch (err) {
      setState(stateEl, "error", err.message);
      showError(err);
    }
  }

  async function streamStop() {
    try {
      clearError();
      var out = await api("/api/stream/stop", { method: "POST", body: {} });
      document.getElementById("stream-result").textContent = JSON.stringify(out.data, null, 2);
      loadMode();
    } catch (err) {
      showError(err);
    }
  }

  // ---------------------------------------------------------------------------
  // Bootstrap.
  // ---------------------------------------------------------------------------
  function bind(id, handler) {
    var el = document.getElementById(id);
    if (el) el.addEventListener("click", handler);
  }

  function init() {
    var envBadgeEl = document.getElementById("env-badge");
    if (envBadgeEl) envBadgeEl.innerHTML = badge("dry_run");
    renderSettings();
    renderVerifyList();
    bind("btn-audit", loadAudit);
    var envSel = document.getElementById("audit-env");
    if (envSel) envSel.addEventListener("change", loadAudit);

    var profile = document.body.dataset.profile;
    if (profile === "A") {
      bind("btn-refresh-a", loadStatusA);
      bind("btn-generate", generateClip);
      loadStatusA();
    } else if (profile === "B") {
      bind("btn-estop", emergencyStop);
      bind("btn-event", function () { submitEvent("手动事件"); });
      bind("btn-new-intent", function () {
        resetIntent("event", document.getElementById("event-intent"));
      });
      Array.prototype.forEach.call(
        document.querySelectorAll("#event-presets button.preset"),
        function (b) {
          b.addEventListener("click", function () { applyPreset(b.dataset.preset); });
        }
      );
      bind("btn-preview-play", function () {
        var sel = document.getElementById("preview-clip");
        if (sel && sel.value) playPreview(sel.value);
      });
      bind("btn-preview-refresh", loadPreviewClips);
      bind("btn-recover", recover);
      bind("btn-new-recover-intent", function () {
        resetIntent("recover", document.getElementById("recover-intent"));
      });
      bind("btn-alerts", loadAlerts);
      bind("btn-mode-dry", function () { setMode("dry_run"); });
      bind("btn-mode-live", function () { setMode("live"); });
      bind("btn-stream-play", streamPlay);
      bind("btn-stream-stop", streamStop);
      loadStatusB();
      loadAlerts();
      loadMode();
      loadPreviewClips();
      renderEventLog();
    }
    loadAudit();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
