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
 *  - The header env/mode badge reflects GET/POST /api/mode. POST installs a real
 *    RTMP endpoint in-process; it never writes env/provider_mode.
 *  - The safe-state panel plays REAL local mp4 from the ACTIVE bundle via
 *    /api/preview/* (HTTP Range 206). It is a local preview, NOT a live stream.
 *  - LCP / INP / CLS / 0-black-frame / WCAG remain PENDING real-device metrics.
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
    unconfigured: { color: "#8a6100", bg: "#fff5d6", icon: "\u25CB", label: "RTMP 未配置" },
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

  // Header env/mode dropdown (both profiles). A passive GET must not break the
  // page when upstream B is unreachable; a user-initiated config reports errors.
  // POST /api/mode only installs a real RTMP endpoint in-process. env and
  // provider_mode remain server-written and are never submitted by the client.
  var LAST_MODE = null;

  function envEls() {
    return {
      root: document.getElementById("env-switch"),
      trigger: document.getElementById("env-badge"),
      menu: document.getElementById("env-menu"),
      rtmp: document.getElementById("env-rtmp"),
      note: document.getElementById("env-note"),
      live: document.getElementById("env-opt-live")
    };
  }

  function setEnvNote(text) {
    var e = envEls();
    if (e.note) e.note.textContent = text;
  }

  function modeSummary() {
    return "\u5F53\u524D\uFF1A" + (LAST_MODE && LAST_MODE.streaming ? "\u63A8\u6D41\u4E2D" : "\u672A\u63A8\u6D41") +
      " \u00B7 RTMP " + (LAST_MODE && LAST_MODE.rtmp_configured ? "\u5DF2\u914D\u7F6E" : "\u672A\u914D\u7F6E") +
      " \u00B7 \u4EC5\u5728\u8FDB\u7A0B\u5185\u5B89\u88C5\u771F\u5B9E RTMP \u7AEF\u70B9\uFF0C\u4E0D\u4FEE\u6539 env / provider_mode \u914D\u7F6E\u3002";
  }

  function toggleEnvMenu(open) {
    var e = envEls();
    if (!e.menu || !e.trigger) return;
    var next = typeof open === "boolean" ? open : e.menu.hidden;
    e.menu.hidden = !next;
    e.trigger.setAttribute("aria-expanded", next ? "true" : "false");
  }

  function renderEnvBadge(data, noteOverride) {
    var e = envEls();
    if (!e.trigger) return;
    if (data && data.mode) LAST_MODE = data;
    var isLive = !!(LAST_MODE && LAST_MODE.mode === "live");
    e.trigger.innerHTML = badge(isLive ? "live" : "unconfigured") +
      '<span class="env-caret" aria-hidden="true">\u25BE</span>';
    e.trigger.setAttribute("aria-expanded", e.menu && !e.menu.hidden ? "true" : "false");
    if (e.live) e.live.setAttribute("aria-checked", isLive ? "true" : "false");
    if (e.rtmp && LAST_MODE && LAST_MODE.rtmp_endpoint_redacted) {
      e.rtmp.placeholder = LAST_MODE.rtmp_endpoint_redacted;
    }
    if (e.note) e.note.textContent = noteOverride !== undefined ? noteOverride : modeSummary();
  }

  async function switchEnvMode(newMode) {
    if (newMode !== "live") return;
    var e = envEls();
    setEnvNote("\u914D\u7F6E\u4E2D\u2026");
    var err = await setMode(newMode, e.rtmp ? e.rtmp.value : "");
    if (err) {
      setEnvNote("\u914D\u7F6E\u5931\u8D25\uFF1A" + err +
        "\n\uFF08LIVE \u9700\u8981 RTMP \u5730\u5740\u6216 DOUYIN_RTMP_URL\uFF09");
      return;
    }
    await loadMode();
    setEnvNote("\u5DF2\u914D\u7F6E LIVE\u3002\n" + modeSummary());
    if (e.rtmp) e.rtmp.value = ""; // never keep the plaintext URL in the DOM
    toggleEnvMenu(false);
  }

  function bindEnvSwitcher() {
    var e = envEls();
    if (!e.trigger || !e.menu) return;
    e.trigger.addEventListener("click", function (ev) {
      ev.stopPropagation();
      toggleEnvMenu();
    });
    [e.live].forEach(function (btn) {
      if (!btn) return;
      btn.addEventListener("click", function (ev) {
        ev.stopPropagation();
        switchEnvMode(btn.getAttribute("data-mode"));
      });
    });
    document.addEventListener("click", function (ev) {
      if (e.root && !e.root.contains(ev.target)) toggleEnvMenu(false);
    });
    document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape") toggleEnvMenu(false);
    });
    renderEnvBadge(null, "\u8BFB\u53D6\u8FD0\u884C\u6A21\u5F0F\u4E2D\u2026");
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
      setState(stateEl, "ok", "profile=A \u00B7 \u771F\u5B9E\u8FD0\u884C\u6001");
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

  // ---------------------------------------------------------------------------
  // V2 six-scene plugins (docs §7.2 / docs/dh_lab/scenario.py). The whitelist
  // is the client-side guard: only these keys ever reach POST /api/generate,
  // so an illegal scene value can never trigger the backend's 422.
  // ---------------------------------------------------------------------------
  var SCENE_KEYS = ["ecommerce", "talent", "chitchat", "knowledge",
                    "local", "matrix"];

  function sceneBoxes() {
    return document.querySelectorAll(
      "#gen-scenes input[type=checkbox][data-scene]");
  }

  function selectedScenes() {
    var out = [];
    Array.prototype.forEach.call(sceneBoxes(), function (b) {
      if (b.checked && SCENE_KEYS.indexOf(b.value) !== -1) out.push(b.value);
    });
    return out;
  }

  function perSceneCount() {
    var n = parseInt((document.getElementById("gen-count") || {}).value || "1", 10);
    return isFinite(n) && n >= 1 ? n : 1;
  }

  // Live, text-only feedback (role=status + aria-live in the markup): the
  // empty state is visible AND announced, never colour-only.
  function renderSceneSummary() {
    var el = document.getElementById("gen-scenes-summary");
    if (!el) return;
    var picked = selectedScenes();
    var per = perSceneCount();
    if (!picked.length) {
      el.textContent = "未选择任何场景 · 请至少勾选 1 个（或点「全选六场景」）；清空后不会提交";
      return;
    }
    el.textContent = "已选 " + picked.length + "/" + SCENE_KEYS.length +
      " 个场景 · 每场景 " + per + " 条 · 预计总条数 = " + picked.length +
      " × " + per + " = " + (picked.length * per) + " 条";
  }

  function setAllScenes(on) {
    Array.prototype.forEach.call(sceneBoxes(), function (b) { b.checked = !!on; });
    renderSceneSummary();
  }

  // Grouped, human-readable summary on top of the existing raw JSON <pre>.
  // Falls back to the requested scenes when an older backend omits the new
  // response fields, so the operator always sees how many clips each scene got.
  function renderGenerateResult(data, requestedScenes) {
    var d = data || {};
    var per = d.per_scene_count;
    var perNum = (typeof per === "number" && isFinite(per) && per >= 0) ? per : null;
    var raw = d.scenes;
    var pairs = [];
    var source;
    if (Array.isArray(raw)) {
      source = "响应 scenes（场景清单）";
      pairs = raw.map(function (s) {
        if (s && typeof s === "object") {
          var k = s.key || s.scene || s.name || "";
          var c = s.clips !== undefined ? s.clips
                : (s.count !== undefined ? s.count : perNum);
          return [String(k), c];
        }
        return [String(s), perNum];
      });
    } else if (raw && typeof raw === "object") {
      source = "响应 scenes（按场景分组）";
      pairs = Object.keys(raw).map(function (k) { return [k, raw[k]]; });
    } else {
      source = "本次请求场景（响应未提供 scenes，按请求展示）";
      pairs = (requestedScenes || []).map(function (s) { return [s, perNum]; });
    }
    var lines = [
      "【本次生成 · 分组摘要】",
      "· 场景来源：" + source,
      "· 场景数：" + pairs.length
    ];
    if (!pairs.length) {
      lines.push("· 无场景信息（旧行为：单主题生成）");
    } else {
      pairs.forEach(function (p) {
        lines.push("  - " + p[0] + "：" +
          (p[1] === null || p[1] === undefined ? "条数未提供" : p[1] + " 条"));
      });
    }
    lines.push("· 每场景条数 per_scene_count = " +
      (perNum === null ? "响应未提供" : perNum));
    lines.push("· 实际总条数 clips_requested = " +
      (d.clips_requested === undefined ? "响应未提供" : d.clips_requested));
    lines.push("", "【完整响应 data（JSON）】", JSON.stringify(d, null, 2));
    return lines.join("\n");
  }

  async function generateClip() {
    var label = document.getElementById("gen-state");
    var resultEl = document.getElementById("gen-result");
    var scenes = selectedScenes();
    // Front-end guard: never silently POST an empty scenes array (the backend
    // would read that as the legacy single-theme behaviour). Block + explain.
    if (!scenes.length) {
      clearError();
      setState(label, "error", "未选择任何直播场景，请至少勾选 1 个（或点「全选六场景」）");
      resultEl.textContent =
        "未提交：一次生成需要至少选择 1 个直播场景。\n" +
        "请勾选场景后重试；「全选六场景」可一次选满 V2 六场景，「清空选择」不会提交空数组。";
      return;
    }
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
        count: perSceneCount(), // scenes non-empty: "per-scene clip count"
        clip_duration_s: parseInt((document.getElementById("gen-duration") || {}).value || "8", 10),
        scenes: scenes,
        prompt: (document.getElementById("gen-prompt") || {}).value || "",
        request_id: intent("generate")
      };
      if (person) payload.person_image = person;
      if (product) payload.product_image = product;
      if (bg) payload.background_image = bg;
      if (props.length) payload.prop_images = props;
      var out = await api("/api/generate", { method: "POST", body: payload });
      setState(label, "ok", "已提交生成 · " + scenes.length + " 个场景 × " + perSceneCount() + " 条");
      resultEl.textContent = renderGenerateResult(out.data, scenes);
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
      setState(stateEl, keys.length ? "ok" : "empty", "profile=B \u00B7 \u771F\u5B9E\u8FD0\u884C\u6001");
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
        : '<tr><td colspan="6">' + badge("empty") + " \u65E0\u544A\u8B66\uFF08\u5BA1\u8BA1\u4F18\u5148 + \u771F\u5B9E\u6295\u9012\uFF09</td></tr>";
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
    var planned = data.current_clip || "-";
    var actual = data.obs_media_file ? data.obs_media_file.split("/").pop().replace(".mp4", "") : "-";
    var drift = (planned !== "-" && actual !== "-" && planned !== actual) ? " ⚠️ 漂移" : "";
    var txt = "模式=" + mode + " · " + (data.streaming ? "推流中" : "未推流") +
      " · 导演台计划=" + planned +
      " · OBS实际=" + actual + drift +
      " · RTMP=" + (data.rtmp_configured ? (data.rtmp_endpoint_redacted || "已配置") : "未配置");
    box.innerHTML = badge(live ? "live" : "unconfigured") + " <span class='hint'>" + esc(txt) + "</span>";
    var urlInput = document.getElementById("stream-rtmp");
    if (urlInput && data.rtmp_endpoint_redacted) {
      urlInput.placeholder = data.rtmp_endpoint_redacted;
    }
  }

  // Shared by both profiles: keeps the header badge in sync with the runtime
  // mode and (on B) the stream panel. A passive GET failure must NOT raise a
  // global error -- otherwise console-A breaks whenever upstream B is down.
  async function loadMode() {
    try {
      clearError();
      var out = await api("/api/mode");
      LAST_MODE = out.data;
      renderMode(out.data);
      renderEnvBadge(out.data);
    } catch (err) {
      renderEnvBadge(null, "\u6A21\u5F0F\u8BFB\u53D6\u5931\u8D25\uFF08\u4E0A\u6E38 B \u4E0D\u53EF\u8FBE\uFF09\uFF1B\u663E\u793A" +
        (LAST_MODE ? "\u4E0A\u4E00\u6B21\u5DF2\u77E5\u72B6\u6001" : "RTMP \u672A\u914D\u7F6E") +
        "\uFF0C\u8BF7\u68C0\u67E5 B \u670D\u52A1\u540E\u518D\u914D\u7F6E\u3002");
    }
  }

  // Returns "" on success, or the error message on failure (so the header
  // dropdown can show inline feedback as well as the global error banner).
  async function setMode(newMode, rtmpOverride) {
    try {
      clearError();
      var body = { mode: newMode, request_id: intent("mode") };
      var raw = rtmpOverride !== undefined ? rtmpOverride
              : ((document.getElementById("stream-rtmp") || {}).value || "");
      var url = String(raw || "").trim();
      if (newMode === "live" && url) body.rtmp_url = url;
      var out = await api("/api/mode", { method: "POST", body: body });
      LAST_MODE = out.data;
      renderMode(out.data);
      renderEnvBadge(out.data);
      return "";
    } catch (err) {
      showError(err);
      return err && err.message ? err.message : "unknown error";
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

  async function streamSync() {
    var stateEl = document.getElementById("stream-action-state");
    var clipEl = document.getElementById("stream-clip");
    var clipId = (clipEl && clipEl.value || "").trim();
    if (!clipId) {
      // 无手动指定时，用导演台当前计划的切片
      clipId = LAST_MODE && LAST_MODE.current_clip ? LAST_MODE.current_clip : "";
    }
    if (!clipId) {
      setState(stateEl, "error", "无可同步切片：未指定 clip_id 且导演台无当前切片");
      return;
    }
    setState(stateEl, "load", "强制同步 OBS → " + clipId + "…");
    try {
      clearError();
      var out = await api("/api/stream/play", {
        method: "POST", body: { clip_id: clipId, request_id: intent("stream_sync") }
      });
      setState(stateEl, "ok", "已强制同步 OBS → " + clipId);
      document.getElementById("stream-result").textContent = JSON.stringify(out.data, null, 2);
      loadMode();
    } catch (err) {
      setState(stateEl, "error", err.message);
      showError(err);
    }
  }

  // -------------------------------------------------------------------------
  // Profile B: dyhub webhook integration (opt-in). The browser talks to dyhub
  // 8757 directly (CORS is enabled there); scheduling results stay on B side.
  // -------------------------------------------------------------------------
  var DYHUB_FEED = [];
  var dyhubWs = null;

  function dyhubBase() {
    var el = document.getElementById("dyhub-base");
    return (el && el.value.trim().replace(/\/$/, "")) || "http://127.0.0.1:8757";
  }

  function dyhubRoomId() {
    var el = document.getElementById("dyhub-room-url");
    var raw = (el && el.value.trim()) || "";
    var fromUrl = raw.match(/live\.douyin\.com\/(\d+)/);
    return fromUrl ? fromUrl[1] : raw.replace(/\D/g, "");
  }

  async function dyhubFetch(path, options) {
    var opts = Object.assign({}, options || {});
    opts.headers = Object.assign({ Accept: "application/json" }, opts.headers || {});
    if (opts.body && typeof opts.body === "object") {
      opts.body = JSON.stringify(opts.body);
      opts.headers["Content-Type"] = "application/json";
    }
    var res = await fetch(dyhubBase() + path, opts);
    var body = null;
    try { body = await res.json(); } catch (_) { body = null; }
    if (!res.ok || !body || body.error || body.ok === false) {
      throw new Error((body && body.error) || res.statusText || "dyhub request failed");
    }
    return body;
  }

  function dyhubState(state, note) {
    setState(document.getElementById("dyhub-state"), state, note);
  }

  function dyhubResult(value) {
    var el = document.getElementById("dyhub-result");
    if (el) el.textContent = typeof value === "string" ? value : JSON.stringify(value, null, 2);
  }

  function renderDyhubLog() {
    var tbody = document.getElementById("dyhub-log");
    if (!tbody) return;
    tbody.innerHTML = DYHUB_FEED.length
      ? DYHUB_FEED.map(function (r) {
          return "<tr><td>" + esc(r.time) + "</td><td>" + esc(r.source) +
            "</td><td class='idem'>" + esc(r.id) + "</td><td>" +
            badge(r.ok ? "ok" : "error") + " " + esc(r.status) +
            "</td><td>" + esc(r.clips) + "</td></tr>";
        }).join("")
      : '<tr><td colspan="5">' + badge("empty") + " 暂无 dyhub 事件记录</td></tr>";
  }

  function appendDyhubLog(source, id, status, clips, ok) {
    DYHUB_FEED.unshift({
      time: new Date().toLocaleTimeString("zh-CN", { hour12: false }),
      source: source, id: id, status: status, clips: clips, ok: ok
    });
    DYHUB_FEED = DYHUB_FEED.slice(0, 8);
    renderDyhubLog();
  }

  async function connectDyhubRoom() {
    var rid = dyhubRoomId();
    var urlEl = document.getElementById("dyhub-room-url");
    if (!rid) {
      dyhubState("error", "直播间链接未解析出房间号");
      return;
    }
    try {
      clearError();
      dyhubState("load", "连接 dyhub 房间 " + rid);
      var out = await dyhubFetch("/api/rooms/connect", {
        method: "POST", body: { roomId: (urlEl && urlEl.value.trim()) || rid }
      });
      dyhubState("ok", "房间已连接（需 dyhub 已配置登录账号）");
      dyhubResult(out);
    } catch (err) {
      dyhubState("error", err.message);
      dyhubResult("");
      showError(err);
    }
  }

  async function injectDyhubEvent() {
    var rid = dyhubRoomId();
    var tokenEl = document.getElementById("dyhub-inbound-token");
    var token = (tokenEl && tokenEl.value.trim()) || "";
    if (!rid || !token) {
      dyhubState("error", "房间号 / 入站令牌必填");
      return;
    }
    var cryptoObj = window.crypto || {};
    var eid = "livehub-" + (cryptoObj.randomUUID
      ? cryptoObj.randomUUID() : String(Date.now()));
    var body = {
      id: eid, roomId: rid, platform: "livehub", type: "chat",
      ts: Date.now(), receivedAt: Date.now(),
      rawMethod: "livehub.mirror",
      user: { id: "console", nickname: "console" },
      data: { content: "来自控制台的镜像事件" }
    };
    try {
      clearError();
      dyhubState("load", "镜像事件到 dyhub");
      var out = await dyhubFetch("/api/events", {
        method: "POST",
        headers: { Authorization: "Bearer " + token },
        body: body
      });
      dyhubState("ok", "已送入 dyhub；防环标记使 B 侧不调度");
      dyhubResult({
        ok: out.ok, published: out.published, duplicate: out.duplicate,
        id: eid, room_id: rid
      });
      appendDyhubLog("livehub", eid, "mirrored", "-", true);
    } catch (err) {
      dyhubState("error", err.message);
      dyhubResult("");
      showError(err);
    }
  }

  async function registerDyhubWebhook() {
    var rid = dyhubRoomId();
    var secretEl = document.getElementById("dyhub-secret");
    var cbEl = document.getElementById("dyhub-callback");
    var secret = (secretEl && secretEl.value.trim()) || "";
    var callback = (cbEl && cbEl.value.trim()) || "";
    if (!rid || !callback || !secret) {
      dyhubState("error", "房间号 / 回调地址 / 签名密钥必填");
      return;
    }
    var types = "chat,gift,member,like,follow";
    try {
      clearError();
      dyhubState("load", "注册 dyhub Webhook");
      var out = await dyhubFetch("/api/webhooks", {
        method: "POST",
        body: { roomId: rid, url: callback, secret: secret, types: types.split(",") }
      });
      dyhubState("ok", "Webhook 已注册；密钥不回显、不入库");
      dyhubResult({
        ok: out.ok,
        webhook_id: out.webhook && out.webhook.id,
        connecting: out.connecting,
        room_id: rid,
        types: types
      });
      secretEl.value = "";
    } catch (err) {
      dyhubState("error", err.message);
      dyhubResult("");
      showError(err);
    }
  }

  async function listDyhubWebhooks() {
    try {
      clearError();
      var out = await dyhubFetch("/api/webhooks");
      dyhubState("ok", "已加载 Webhook 列表");
      dyhubResult(out.webhooks || []);
    } catch (err) {
      dyhubState("error", err.message);
      dyhubResult("");
      showError(err);
    }
  }

  function toggleDyhubFeed() {
    var btn = document.getElementById("btn-dyhub-feed");
    if (dyhubWs) {
      dyhubWs.close();
      dyhubWs = null;
      if (btn) btn.textContent = "订阅调度结果";
      dyhubState("empty", "已停止订阅");
      return;
    }
    var proto = location.protocol === "https:" ? "wss" : "ws";
    var url = proto + "://" + location.hostname + ":8766/ws";
    try {
      dyhubWs = new WebSocket(url);
      if (btn) btn.textContent = "停止订阅";
      dyhubState("load", "订阅 B 侧调度结果");
      dyhubWs.onopen = function () { dyhubState("ok", "已连接 B 侧 WS"); };
      dyhubWs.onmessage = function (e) {
        var msg;
        try { msg = JSON.parse(e.data); } catch (_) { return; }
        if (!msg || msg.kind !== "play") return;
        var d = msg.data || {};
        appendDyhubLog("dyhub", d.event_id || "-", "play", d.clip_id || "-", true);
      };
      dyhubWs.onerror = function () { dyhubState("error", "WS 连接失败"); };
      dyhubWs.onclose = function () {
        dyhubWs = null;
        if (btn) btn.textContent = "订阅调度结果";
      };
    } catch (err) {
      dyhubState("error", err.message);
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
    bindEnvSwitcher();
    bind("btn-audit", loadAudit);
    var envSel = document.getElementById("audit-env");
    if (envSel) envSel.addEventListener("change", loadAudit);

    var profile = document.body.dataset.profile;
    if (profile === "A") {
      bind("btn-refresh-a", loadStatusA);
      bind("btn-generate", generateClip);
      bind("btn-scenes-all", function () { setAllScenes(true); });
      bind("btn-scenes-clear", function () { setAllScenes(false); });
      var sceneField = document.getElementById("gen-scenes");
      if (sceneField) sceneField.addEventListener("change", renderSceneSummary);
      var countField = document.getElementById("gen-count");
      if (countField) countField.addEventListener("input", renderSceneSummary);
      renderSceneSummary(); // initial "6/6 selected" summary on first paint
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
      bind("btn-mode-live", function () { setMode("live"); });
      bind("btn-stream-play", streamPlay);
      bind("btn-stream-stop", streamStop);
      bind("btn-stream-sync", streamSync);
      bind("btn-dyhub-connect", connectDyhubRoom);
      bind("btn-dyhub-inject", injectDyhubEvent);
      bind("btn-dyhub-webhook", registerDyhubWebhook);
      bind("btn-dyhub-webhooks", listDyhubWebhooks);
      bind("btn-dyhub-feed", toggleDyhubFeed);
      if (location.hostname !== "127.0.0.1" && location.hostname !== "localhost") {
        var dyhubBaseEl = document.getElementById("dyhub-base");
        if (dyhubBaseEl) {
          dyhubBaseEl.value = location.protocol + "//" + location.hostname + ":8757";
        }
        var dyhubCbEl = document.getElementById("dyhub-callback");
        if (dyhubCbEl) {
          dyhubCbEl.value = location.protocol + "//" + location.hostname + ":8766/api/dyhub/callback";
        }
      }
      loadStatusB();
      loadAlerts();
      loadPreviewClips();
      renderEventLog();
      renderDyhubLog();
    }
    loadMode();   // shared: A and B header both reflect the real runtime mode
    loadAudit();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
