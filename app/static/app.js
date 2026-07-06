/* Daleel UI — vanilla JS, no build step.
   State machine: boot -> wizard | login | app(view) */

"use strict";

const $ = (sel, el = document) => el.querySelector(sel);
const app = $("#app");
const state = { providers: [], instances: [], targets: [], services: [], view: "dashboard", health: {} };

/* ---------- tiny helpers ---------- */

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

async function api(path, opts = {}) {
  const res = await fetch("/api" + path, {
    headers: { "Content-Type": "application/json" },
    credentials: "same-origin",
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  if (res.status === 401) { renderLogin(); throw new Error("auth"); }
  if (res.status === 409 && (await res.clone().json()).detail === "Setup required") { renderWizard(); throw new Error("setup"); }
  const data = res.status === 204 ? null : await res.json();
  if (!res.ok) throw new Error(data?.detail || `HTTP ${res.status}`);
  return data;
}

function busy(btn, on = true) {
  btn.disabled = on;
  btn.classList.toggle("loading", on);
}

async function streamOp(path, body, onLine) {
  const res = await fetch("/api" + path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    credentials: "same-origin",
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`);
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let i;
    while ((i = buf.indexOf("\n")) >= 0) {
      const line = buf.slice(0, i).trim();
      buf = buf.slice(i + 1);
      if (line) onLine(JSON.parse(line));
    }
  }
}

function taskRow(list, ev) {
  const key = `${ev.instance}|${ev.kind}`;
  let row = list.querySelector(`[data-task="${CSS.escape(key)}"]`);
  if (!row) {
    row = document.createElement("div");
    row.dataset.task = key;
    list.appendChild(row);
  }
  row.className = "st-" + (ev.status === "running" ? "run" : ev.status === "ok" ? "ok" : "fail");
  const verb = { proxy_host: "proxy host", cname: "CNAME" }[ev.kind] || ev.kind;
  row.textContent = `${ev.instance} \u2014 ${verb}${ev.detail ? " \u2014 " + ev.detail : ""}`;
}

function fmtLogMsg(raw) {
  let s = esc(raw).replace(/\*\*/g, "");
  return s.replace(/`([^`]+)`/g, '<span class="hl">$1</span>');
}

function toast(msg) {
  const el = document.createElement("div");
  el.className = "toast"; el.textContent = msg;
  document.body.appendChild(el);
  setTimeout(() => el.remove(), 2600);
}

function setTheme(name) {
  document.documentElement.dataset.theme = name;
  localStorage.setItem("daleel-theme", name);
}
setTheme(localStorage.getItem("daleel-theme") || "layl");

const icons = {
  dash: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor"><rect x="3" y="3" width="7" height="9" rx="1"/><rect x="14" y="3" width="7" height="5" rx="1"/><rect x="14" y="12" width="7" height="9" rx="1"/><rect x="3" y="16" width="7" height="5" rx="1"/></svg>',
  globe: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor"><circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c2.5 2.6 4 5.7 4 9s-1.5 6.4-4 9c-2.5-2.6-4-5.7-4-9s1.5-6.4 4-9z"/></svg>',
  server: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor"><rect x="3" y="4" width="18" height="7" rx="1.5"/><rect x="3" y="13" width="18" height="7" rx="1.5"/><path d="M7 7.5h.01M7 16.5h.01"/></svg>',
  target: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor"><circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1"/></svg>',
  drift: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor"><path d="M7 3v13a2 2 0 0 0 2 2h2M17 21V8a2 2 0 0 0-2-2h-2"/><path d="M4 6l3-3 3 3M20 18l-3 3-3-3"/></svg>',
  logs: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor"><path d="M4 17l6-6-6-6M12 19h8"/></svg>',
  gear: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor"><circle cx="12" cy="12" r="3"/><path d="M19 12a7 7 0 0 0-.1-1.2l2-1.5-2-3.5-2.4 1a7 7 0 0 0-2-1.2L14 3h-4l-.5 2.6a7 7 0 0 0-2 1.2l-2.4-1-2 3.5 2 1.5a7 7 0 0 0 0 2.4l-2 1.5 2 3.5 2.4-1a7 7 0 0 0 2 1.2L10 21h4l.5-2.6a7 7 0 0 0 2-1.2l2.4 1 2-3.5-2-1.5c.06-.4.1-.8.1-1.2z"/></svg>',
};

/* ---------- boot ---------- */

async function boot() {
  try {
    const s = await fetch("/api/setup/status").then((r) => r.json());
    if (s.needs_setup) return renderWizard();
    await api("/instances"); // probes auth
    renderApp();
  } catch (e) {
    if (e.message !== "auth" && e.message !== "setup") renderLogin();
  }
}

/* ---------- login ---------- */

function renderLogin() {
  app.innerHTML = `
    <div class="center-wrap"><div class="card auth-card">
      <div class="brand"><b>Daleel</b></div>
      <p class="muted" style="font-size:13px">Publish a service once, correctly, everywhere.</p>
      <form id="login-form">
        <label>Admin password</label>
        <input type="password" id="login-pw" autofocus />
        <div class="form-actions"><button class="btn primary" type="submit">Sign in</button></div>
        <div class="form-msg bad" id="login-msg"></div>
      </form>
    </div></div>`;
  $("#login-form").onsubmit = async (e) => {
    e.preventDefault();
    try {
      await api("/auth/login", { method: "POST", body: { password: $("#login-pw").value } });
      renderApp();
    } catch (err) { $("#login-msg").textContent = err.message; }
  };
}

/* ---------- setup wizard ---------- */

function instanceFormFields(provider, prefix) {
  return provider.config_fields.map((f) => `
    <label>${esc(f.label)}${f.required ? "" : " (optional)"}</label>
    <input id="${prefix}-${esc(f.key)}" type="${f.kind === "password" ? "password" : "text"}"
      placeholder="${esc(f.placeholder)}" ${f.kind === "password" ? 'autocomplete="new-password"' : ""} />`).join("");
}

function readInstanceForm(provider, prefix) {
  const config = {};
  for (const f of provider.config_fields) {
    const v = $(`#${prefix}-${f.key}`).value.trim();
    if (v) config[f.key] = v;
  }
  return config;
}

function renderWizard() {
  const w = { step: 0, proxy: null, dns: null }; // created instance rows
  const steps = ["Admin password", "Reverse proxy", "DNS", "Default target"];

  const shell = (inner) => {
    app.innerHTML = `
      <div class="center-wrap"><div class="card auth-card">
        <div class="brand"><b>Daleel</b></div>
        <div class="steps">${steps.map((_, i) => `<div class="step ${i <= w.step ? "done" : ""}"></div>`).join("")}</div>
        <p class="muted" style="font-size:12.5px;margin-bottom:6px">Step ${w.step + 1} of ${steps.length} — ${steps[w.step]}</p>
        ${inner}
      </div></div>`;
  };

  const stepPassword = () => {
    shell(`
      <form id="f">
        <label>Choose an admin password (8+ characters)</label>
        <input type="password" id="pw" autofocus />
        <label>Repeat it</label>
        <input type="password" id="pw2" />
        <div class="form-actions"><button class="btn primary">Continue</button></div>
        <div class="form-msg bad" id="msg"></div>
      </form>`);
    $("#f").onsubmit = async (e) => {
      e.preventDefault();
      const pw = $("#pw").value;
      if (pw.length < 8) return ($("#msg").textContent = "8 characters minimum.");
      if (pw !== $("#pw2").value) return ($("#msg").textContent = "Passwords don't match.");
      try {
        await api("/setup/init", { method: "POST", body: { admin_password: pw } });
        state.providers = await api("/providers");
        w.step = 1; stepInstance("proxy");
      } catch (err) {
        if (String(err.message).includes("already")) { toast("Setup was already done — sign in instead"); renderLogin(); }
        else $("#msg").textContent = err.message;
      }
    };
  };

  const stepInstance = (role) => {
    const providers = state.providers.filter((p) => p.role === role);
    let provider = providers[0];
    const draw = () => {
      shell(`
        <form id="f">
          <label>Type</label>
          <select id="ptype">${providers.map((p) => `<option value="${p.type_id}" ${p === provider ? "selected" : ""}>${esc(p.display_name)}</option>`).join("")}</select>
          <label>Name this instance</label>
          <input id="iname" value="${role === "proxy" ? "npm-main" : "pihole-main"}" />
          ${instanceFormFields(provider, "cfg")}
          <div class="form-actions">
            <button class="btn" type="button" id="test">Test connection</button>
            <button class="btn primary" id="save" disabled>Save and continue</button>
          </div>
          <div class="form-msg" id="msg"></div>
        </form>`);
      $("#ptype").onchange = (e) => { provider = providers.find((p) => p.type_id === e.target.value); draw(); };
      $("#test").onclick = async () => {
        $("#msg").className = "form-msg"; $("#msg").textContent = "Testing…";
        try {
          const h = await api("/instances/test", { method: "POST", body: { provider_type: provider.type_id, config: readInstanceForm(provider, "cfg") } });
          $("#msg").className = "form-msg " + (h.ok ? "ok" : "bad");
          $("#msg").textContent = h.ok ? `Connected. ${h.detail || ""}` : h.detail;
          $("#save").disabled = !h.ok;
        } catch (err) { $("#msg").className = "form-msg bad"; $("#msg").textContent = err.message; }
      };
      $("#f").onsubmit = async (e) => {
        e.preventDefault();
        try {
          const inst = await api("/instances", { method: "POST", body: { name: $("#iname").value.trim(), provider_type: provider.type_id, config: readInstanceForm(provider, "cfg") } });
          if (role === "proxy") { w.proxy = inst; w.step = 2; stepInstance("dns"); }
          else { w.dns = inst; w.step = 3; stepTarget(); }
        } catch (err) { $("#msg").className = "form-msg bad"; $("#msg").textContent = err.message; }
      };
    };
    draw();
  };

  const stepTarget = () => {
    shell(`
      <form id="f">
        <p class="muted" style="font-size:12.5px">A target bundles your proxy and DNS. New CNAME records will point at the host below — usually the domain that resolves to your proxy.</p>
        <label>CNAME target</label>
        <input id="cname" placeholder="npm.example.com" autofocus />
        <div class="form-actions"><button class="btn primary">Finish setup</button></div>
        <div class="form-msg bad" id="msg"></div>
      </form>`);
    $("#f").onsubmit = async (e) => {
      e.preventDefault();
      try {
        await api("/targets", { method: "POST", body: {
          name: "default", proxy_instance_id: w.proxy.id,
          dns_instance_ids: [w.dns.id], default_cname_target: $("#cname").value.trim(),
        }});
        toast("Daleel is ready");
        renderApp();
      } catch (err) { $("#msg").textContent = err.message; }
    };
  };

  stepPassword();
}

/* ---------- app shell ---------- */

async function loadAll() {
  [state.providers, state.instances, state.targets, state.services] = await Promise.all([
    api("/providers"), api("/instances"), api("/targets"), api("/services"),
  ]);
}

function renderApp() {
  loadAll().then(() => { drawShell(); refreshHealth(); }).catch(() => {});
}

function drawShell() {
  const nav = [
    ["dashboard", "Dashboard", icons.dash],
    ["services", "Services", icons.globe],
    ["instances", "Instances", icons.server],
    ["targets", "Targets", icons.target],
    ["drift", "Drift", icons.drift],
    ["logs", "Logs", icons.logs],
    ["settings", "Settings", icons.gear],
  ];
  app.innerHTML = `
    <div class="sidebar">
      <div class="brand"><b>Daleel</b></div>
      ${nav.map(([id, label, ic]) => `<button class="nav-item ${state.view === id ? "active" : ""}" data-view="${id}">${ic}${label}</button>`).join("")}
      <div class="spacer"></div>
      <a class="gh-star" href="https://github.com/abdulalsadoun/daleel" target="_blank" rel="noopener">
        <span class="shine"></span>
        <svg viewBox="0 0 24 24"><path d="M12 2.5l2.9 5.9 6.5.95-4.7 4.6 1.1 6.5L12 17.4l-5.8 3.05 1.1-6.5-4.7-4.6 6.5-.95z"/></svg>
        Star on GitHub<span class="count" id="gh-count"></span>
      </a>
      <button class="nav-item" id="logout">Sign out</button>
    </div>
    <div class="main" id="main"></div>`;
  app.querySelectorAll("[data-view]").forEach((b) => (b.onclick = () => { state.view = b.dataset.view; drawShell(); }));
  $("#logout").onclick = async () => { await api("/auth/logout", { method: "POST" }); renderLogin(); };
  fetch("https://api.github.com/repos/abdulalsadoun/daleel")
    .then((r) => (r.ok ? r.json() : null))
    .then((d) => { if (d && $("#gh-count")) $("#gh-count").textContent = "\u2605 " + d.stargazers_count; })
    .catch(() => {});
  views[state.view]();
}

async function refreshHealth() {
  for (const inst of state.instances) {
    try { state.health[inst.id] = await api(`/instances/${inst.id}/test`, { method: "POST" }); }
    catch { state.health[inst.id] = { ok: false, detail: "unreachable" }; }
    const dot = $(`[data-health="${inst.id}"]`);
    if (dot) dot.className = "dot " + (state.health[inst.id].ok ? "ok" : "bad");
  }
}

const healthPills = () => state.instances.map((i) => {
  const h = state.health[i.id];
  const cls = h ? (h.ok ? "ok" : "bad") : "";
  return `<span class="pill"><span class="dot ${cls}" data-health="${i.id}"></span>${esc(i.name)}</span>`;
}).join("");

const statusBadge = (s) => ({
  synced: '<span class="status ok">● In sync</span>',
  degraded: '<span class="status warn">● Degraded</span>',
  failed: '<span class="status bad">● Failed</span>',
}[s] || esc(s));

/* ---------- views ---------- */

const views = {

  dashboard() {
    const total = state.services.length;
    const synced = state.services.filter((s) => s.sync_status === "synced").length;
    const degraded = total - synced;
    $("#main").innerHTML = `
      <div class="page-head"><h1>Dashboard</h1>${healthPills()}</div>
      <div class="stat-grid">
        <div class="card stat"><div class="label">Services</div><div class="value">${total}</div></div>
        <div class="card stat"><div class="label">In sync</div><div class="value ok">${synced}</div></div>
        <div class="card stat"><div class="label">Needs attention</div><div class="value ${degraded ? "warn" : ""}">${degraded}</div></div>
        <div class="card stat"><div class="label">Instances</div><div class="value">${state.instances.length}</div></div>
      </div>
      ${servicesPanel()}`;
    bindServicesPanel();
  },

  services() {
    $("#main").innerHTML = `<div class="page-head"><h1>Services</h1>${healthPills()}</div>${servicesPanel()}`;
    bindServicesPanel();
  },

  instances() {
    $("#main").innerHTML = `
      <div class="page-head"><h1>Instances</h1><button class="btn primary" id="add">Add instance</button></div>
      <div class="panel"><table>
        <tr><th>Name</th><th>Type</th><th>Role</th><th>Status</th><th></th></tr>
        ${state.instances.map((i) => `
          <tr>
            <td>${esc(i.name)}</td>
            <td class="muted">${esc(i.provider_type)}</td>
            <td class="muted">${esc(i.role)}</td>
            <td><span class="status ${state.health[i.id]?.ok ? "ok" : state.health[i.id] ? "bad" : ""}">${state.health[i.id] ? (state.health[i.id].ok ? "● Connected" : "● " + esc(state.health[i.id].detail)) : "…"}</span></td>
            <td style="text-align:right">
              <button class="btn small" data-test="${i.id}">Test</button>
              <button class="btn small danger" data-del="${i.id}">Delete</button>
            </td>
          </tr>`).join("")}
        ${state.instances.length ? "" : '<tr><td colspan="5" class="empty">No instances yet</td></tr>'}
      </table></div>`;
    $("#add").onclick = () => drawerInstanceForm();
    $("#main").querySelectorAll("[data-test]").forEach((b) => (b.onclick = async () => {
      b.textContent = "…";
      state.health[b.dataset.test] = await api(`/instances/${b.dataset.test}/test`, { method: "POST" }).catch(() => ({ ok: false, detail: "error" }));
      views.instances();
    }));
    $("#main").querySelectorAll("[data-del]").forEach((b) => (b.onclick = async () => {
      if (!confirm("Delete this instance?")) return;
      try { await api(`/instances/${b.dataset.del}`, { method: "DELETE" }); await loadAll(); views.instances(); }
      catch (err) { toast(err.message); }
    }));
  },

  targets() {
    const iname = (id) => state.instances.find((i) => i.id === id)?.name || `#${id}`;
    $("#main").innerHTML = `
      <div class="page-head"><h1>Targets</h1><button class="btn primary" id="add">Add target</button></div>
      <div class="panel"><table>
        <tr><th>Name</th><th>Proxy</th><th>DNS instances</th><th>CNAME target</th><th></th></tr>
        ${state.targets.map((t) => `
          <tr>
            <td>${esc(t.name)}</td>
            <td class="muted">${esc(iname(t.proxy_instance_id))}</td>
            <td class="muted">${t.dns_instance_ids.map(iname).map(esc).join(", ") || "—"}</td>
            <td class="mono">${esc(t.default_cname_target)}</td>
            <td style="text-align:right"><button class="btn small danger" data-del="${t.id}">Delete</button></td>
          </tr>`).join("")}
        ${state.targets.length ? "" : '<tr><td colspan="5" class="empty">No targets yet</td></tr>'}
      </table></div>`;
    $("#add").onclick = () => drawerTargetForm();
    $("#main").querySelectorAll("[data-del]").forEach((b) => (b.onclick = async () => {
      if (!confirm("Delete this target?")) return;
      try { await api(`/targets/${b.dataset.del}`, { method: "DELETE" }); await loadAll(); views.targets(); }
      catch (err) { toast(err.message); }
    }));
  },

  async drift() {
    $("#main").innerHTML = `<div class="page-head"><h1>Drift</h1><button class="btn primary" id="rescan">Scan now</button></div><div id="drift-body"><div class="empty">Scanning remote systems…</div></div>`;
    $("#rescan").onclick = () => views.drift();
    let scan;
    try { scan = await api("/drift"); } catch (err) { $("#drift-body").innerHTML = `<div class="empty">${esc(err.message)}</div>`; return; }
    await loadAll();
    const errs = Object.entries(scan.instance_errors || {});
    $("#drift-body").innerHTML = `
      ${errs.length ? `<div class="card" style="margin-bottom:14px"><div style="font-weight:600;font-size:13px;color:var(--bad);margin-bottom:6px">Unreachable instances</div>${errs.map(([n, d]) => `<div class="muted" style="font-size:12.5px">${esc(n)} — ${esc(d)}</div>`).join("")}</div>` : ""}

      <div class="panel" style="margin-bottom:14px">
        <div class="panel-head"><span class="title">Drifted — Daleel created these, but they're gone remotely</span></div>
        <table>
          ${scan.drifted.map((d) => `<tr><td>${esc(d.domain)}</td><td class="muted">${esc(d.instance_name)}</td><td class="muted">${esc(d.kind)}</td><td style="text-align:right">${d.kind === "cname" ? `<button class="btn small" data-retry="${d.record_id}">Recreate</button>` : '<span class="muted" style="font-size:12px">re-publish to fix</span>'}</td></tr>`).join("")}
          ${scan.drifted.length ? "" : '<tr><td class="empty">No drift — everything Daleel manages still exists.</td></tr>'}
        </table>
      </div>

      <div class="panel" style="margin-bottom:14px">
        <div class="panel-head"><span class="title">Unmanaged — exists in your proxy, unknown to Daleel</span></div>
        <table>
          <tr><th>Domain</th><th>Forward</th><th>CNAME present on</th><th></th></tr>
          ${scan.unmanaged.map((u) => `
            <tr>
              <td>${esc(u.domain)}</td>
              <td class="mono muted">${esc(u.forward_host)}:${u.forward_port}</td>
              <td class="muted" style="font-size:12.5px">${u.cname_on.map(esc).join(", ") || "—"}</td>
              <td style="text-align:right">
                ${state.targets.length > 1 ? `<select class="adopt-target" data-domain="${esc(u.domain)}" style="width:auto;display:inline-block;font-size:12px;padding:4px 8px;margin-right:6px">${state.targets.map((t) => `<option value="${t.id}">${esc(t.name)}</option>`).join("")}</select>` : ""}
                <button class="btn small" data-adopt="${esc(u.domain)}">Adopt</button>
              </td>
            </tr>`).join("")}
          ${scan.unmanaged.length ? "" : '<tr><td colspan="4" class="empty">Nothing unmanaged — Daleel knows about every proxy host.</td></tr>'}
        </table>
      </div>

      <div class="panel">
        <div class="panel-head"><span class="title">DNS-only — records with no proxy host behind them</span></div>
        <table>
          ${scan.dns_only.map((d) => `<tr><td class="mono">${esc(d)}</td></tr>`).join("")}
          ${scan.dns_only.length ? "" : '<tr><td class="empty">None.</td></tr>'}
        </table>
      </div>`;

    $("#drift-body").querySelectorAll("[data-retry]").forEach((b) => (b.onclick = async () => {
      b.textContent = "…";
      const r = await api(`/records/${b.dataset.retry}/retry`, { method: "POST" }).catch(() => ({ ok: false }));
      toast(r.ok ? "Recreated" : "Retry failed");
      if (r.ok) {
        const row = b.closest("tr");
        const table = row.closest("table");
        row.remove();
        if (!table.querySelector("[data-retry]")) table.insertAdjacentHTML("beforeend", '<tr><td class="empty">No drift — everything Daleel manages still exists.</td></tr>');
        loadAll();
      } else { b.textContent = "Recreate"; }
    }));
    $("#drift-body").querySelectorAll("[data-adopt]").forEach((b) => (b.onclick = async () => {
      const sel = $("#drift-body").querySelector(`.adopt-target[data-domain="${b.dataset.adopt}"]`);
      const targetId = sel ? Number(sel.value) : state.targets[0]?.id;
      if (!targetId) return toast("Create a target first");
      b.textContent = "…";
      try {
        await api("/services/adopt", { method: "POST", body: { domain: b.dataset.adopt, target_id: targetId } });
        toast(`${b.dataset.adopt} is now managed by Daleel`);
        const row = b.closest("tr");
        const table = row.closest("table");
        row.remove();
        if (!table.querySelector("[data-adopt]")) table.insertAdjacentHTML("beforeend", '<tr><td colspan="4" class="empty">Nothing unmanaged — Daleel knows about every proxy host.</td></tr>');
        loadAll();
      } catch (err) { toast(err.message); b.textContent = "Adopt"; }
    }));
  },

  async logs() {
    $("#main").innerHTML = `<div class="page-head"><h1>Logs</h1></div>
      <div class="terminal">
        <div class="term-head"><span class="tl r"></span><span class="tl y"></span><span class="tl g"></span><span class="term-title">daleel \u2014 activity</span></div>
        <div class="term-body" id="logbody"><div class="empty">Loading\u2026</div></div>
      </div>`;
    let events;
    try { events = await api("/events"); } catch (err) { $("#logbody").innerHTML = `<div class="empty">${esc(err.message)}</div>`; return; }
    const tagCls = { ok: "tag-ok", warn: "tag-warn", bad: "tag-bad", info: "tag-info" };
    $("#logbody").innerHTML = (events.length ? events.map((e) => `
      <details class="log-entry">
        <summary>
          <span class="chev">\u25b6</span>
          <span class="ts">${esc(new Date(e.created_at).toLocaleTimeString([], { hour12: false }))}</span>
          <span class="tag ${tagCls[e.level] || "tag-info"}">${esc(e.kind.toUpperCase())}</span>
          <span class="msg">${fmtLogMsg(e.message)}</span>
        </summary>
        ${e.details && e.details.length ? `<div class="log-sub">${e.details.map((d) => `<div class="st-${d.status === "ok" ? "ok" : "fail"}">${esc(d.instance)} \u2014 ${esc(d.kind)}${d.detail ? " \u2014 " + esc(d.detail) : ""}</div>`).join("")}</div>` : ""}
      </details>`).join("") : '<div class="empty">Nothing yet \u2014 publish something.</div>') + '<span class="term-cursor"></span>';
  },

  settings() {
    const current = document.documentElement.dataset.theme;
    $("#main").innerHTML = `
      <div class="page-head"><h1>Settings</h1></div>
      <div class="card" style="max-width:460px;margin-bottom:14px">
        <div style="font-weight:600;font-size:13.5px;margin-bottom:10px">Theme</div>
        <div class="theme-row">
          ${["noor", "layl", "terminal"].map((t) => `<div class="theme-chip ${t === current ? "active" : ""}" data-theme-pick="${t}">${t[0].toUpperCase() + t.slice(1)}</div>`).join("")}
        </div>
      </div>
      <div class="card" style="max-width:460px">
        <div style="font-weight:600;font-size:13.5px;margin-bottom:4px">Security</div>
        <form id="pw-form">
          <label>Current password</label><input type="password" id="pw-cur" autocomplete="current-password" />
          <label>New password (8+ characters)</label><input type="password" id="pw-new" autocomplete="new-password" />
          <div class="form-actions">
            <button class="btn primary" id="pw-go">Change password</button>
            <button class="btn danger" type="button" id="logout-all">Sign out everywhere</button>
          </div>
          <div class="form-msg" id="pw-msg"></div>
          <p class="hint" style="margin-top:10px">Changing the password signs out every other session. \u201cSign out everywhere\u201d revokes all sessions including other devices.</p>
        </form>
      </div>`;
    $("#main").querySelectorAll("[data-theme-pick]").forEach((c) => (c.onclick = () => { setTheme(c.dataset.themePick); views.settings(); }));
    $("#pw-form").onsubmit = async (e) => {
      e.preventDefault();
      const btn = $("#pw-go"); busy(btn);
      const msg = $("#pw-msg");
      try {
        await api("/auth/change-password", { method: "POST", body: {
          current_password: $("#pw-cur").value, new_password: $("#pw-new").value,
        }});
        msg.className = "form-msg ok"; msg.textContent = "Password changed \u2014 other sessions signed out.";
        $("#pw-cur").value = ""; $("#pw-new").value = "";
      } catch (err) { msg.className = "form-msg bad"; msg.textContent = err.message; }
      busy(btn, false);
    };
    $("#logout-all").onclick = async () => {
      if (!confirm("Sign out every session, including this one?")) return;
      await api("/auth/logout-all", { method: "POST" }).catch(() => {});
      renderLogin();
    };
  },
};

/* ---------- services panel (shared) ---------- */

function servicesPanel() {
  return `
    <div class="panel">
      <div class="panel-head"><span class="title">Services</span><button class="btn primary" id="publish">Publish service</button></div>
      <table>
        <tr><th>Domain</th><th>Forward</th><th>Status</th><th></th></tr>
        ${state.services.map((s) => `
          <tr class="rowbtn" data-expand="${s.id}">
            <td><span class="row-chev">\u25b6</span><a class="domain-link" href="https://${esc(s.domain)}" target="_blank" rel="noopener">${esc(s.domain)}</a></td>
            <td class="mono muted">${esc(s.forward_ip)}:${s.forward_port}</td>
            <td>${statusBadge(s.sync_status)}</td>
            <td style="text-align:right"><button class="btn small danger" data-unpub="${s.id}">Unpublish</button></td>
          </tr>
          <tr class="records" data-records="${s.id}" style="display:none"><td colspan="4">
            ${s.records.map((r) => `
              <div style="display:flex;gap:10px;align-items:center;padding:3px 0">
                <span class="dot ${r.status === "active" ? "ok" : r.status === "failed" ? "bad" : "warn"}"></span>
                <span style="min-width:120px">${esc(r.instance_name)}</span>
                <span class="muted" style="min-width:80px">${esc(r.kind)}</span>
                <span class="muted">${esc(r.status)}${r.detail ? " — " + esc(r.detail) : ""}</span>
                ${r.status === "failed" ? `<button class="btn small" data-retry="${r.id}" style="margin-left:auto">Retry</button>` : ""}
              </div>`).join("")}
          </td></tr>`).join("")}
        ${state.services.length ? "" : '<tr><td colspan="4" class="empty">Nothing published yet — hit "Publish service" to create your first proxy host + DNS record pair.</td></tr>'}
      </table>
    </div>`;
}

function bindServicesPanel() {
  $("#publish").onclick = () => drawerPublishForm();
  $("#main").querySelectorAll("[data-expand]").forEach((row) => (row.onclick = (e) => {
    if (e.target.closest("button") || e.target.closest("a")) return;
    const rec = $(`[data-records="${row.dataset.expand}"]`);
    const open = rec.style.display === "none";
    rec.style.display = open ? "" : "none";
    row.classList.toggle("open", open);
  }));
  $("#main").querySelectorAll("[data-unpub]").forEach((b) => (b.onclick = async () => {
    if (!confirm("Unpublish this service? The proxy host and DNS records will be deleted.")) return;
    try {
      const r = await api(`/services/${b.dataset.unpub}`, { method: "DELETE" });
      toast(r.ok ? "Service unpublished" : "Partially removed — check records");
      await loadAll(); views[state.view]();
    } catch (err) { toast(err.message); }
  }));
  $("#main").querySelectorAll("[data-retry]").forEach((b) => (b.onclick = async () => {
    b.textContent = "…";
    const r = await api(`/records/${b.dataset.retry}/retry`, { method: "POST" }).catch(() => ({ ok: false }));
    toast(r.ok ? "Record created" : "Retry failed — see detail");
    await loadAll(); views[state.view]();
  }));
}

/* ---------- drawers ---------- */

function drawer(html) {
  const ov = document.createElement("div");
  ov.className = "overlay";
  ov.innerHTML = `<div class="drawer">${html}</div>`;
  ov.onclick = (e) => { if (e.target === ov) ov.remove(); };
  document.body.appendChild(ov);
  return ov;
}

function drawerPublishForm() {
  if (!state.targets.length) return toast("Create a target first (Targets page)");
  const ov = drawer(`
    <h2>Publish a service</h2>
    <p class="muted" style="font-size:12.5px">One action: proxy host + DNS record on every instance in the target.</p>
    <form id="f">
      <label>Name</label><input id="p-name" placeholder="jellyfin" autofocus />
      <label>Domain</label><input id="p-domain" placeholder="jellyfin.example.com" />
      <div class="row2">
        <div><label>Forward IP</label><input id="p-ip" placeholder="10.0.0.10" /></div>
        <div><label>Forward port</label><input id="p-port" type="number" min="1" max="65535" placeholder="8096" /></div>
      </div>
      <div class="row2">
        <div><label>Scheme <span class="muted">(how NPM reaches the backend \u2014 usually http)</span></label><select id="p-scheme"><option selected>http</option><option>https</option></select></div>
        <div><label>Target</label><select id="p-target">${state.targets.map((t) => `<option value="${t.id}">${esc(t.name)}</option>`).join("")}</select></div>
      </div>
      <div class="form-actions"><button class="btn primary">Publish</button></div>
      <div class="form-msg bad" id="msg"></div>
    </form>`);
  $("#f", ov).onsubmit = async (e) => {
    e.preventDefault();
    try {
      const r = await api("/services", { method: "POST", body: {
        name: $("#p-name", ov).value.trim(), domain: $("#p-domain", ov).value.trim(),
        forward_ip: $("#p-ip", ov).value.trim(), forward_port: Number($("#p-port", ov).value),
        forward_scheme: $("#p-scheme", ov).value, target_id: Number($("#p-target", ov).value),
      }});
      ov.remove();
      toast(r.fully_synced ? "Published — fully in sync" : "Published — some DNS records failed, see details");
      await loadAll(); views[state.view]();
    } catch (err) { $("#msg", ov).textContent = err.message; }
  };
}

function drawerInstanceForm() {
  let provider = state.providers[0];
  const ov = drawer("<div id='inner'></div>");
  const draw = () => {
    $("#inner", ov).innerHTML = `
      <h2>Add instance</h2>
      <form id="f">
        <label>Type</label>
        <select id="ptype">${state.providers.map((p) => `<option value="${p.type_id}" ${p === provider ? "selected" : ""}>${esc(p.display_name)} (${p.role})</option>`).join("")}</select>
        <label>Name</label><input id="iname" placeholder="pihole-nuc" />
        ${instanceFormFields(provider, "d-cfg")}
        <div class="form-actions">
          <button class="btn" type="button" id="test">Test connection</button>
          <button class="btn primary">Save</button>
        </div>
        <div class="form-msg" id="msg"></div>
      </form>`;
    $("#ptype", ov).onchange = (e) => { provider = state.providers.find((p) => p.type_id === e.target.value); draw(); };
    $("#test", ov).onclick = async () => {
      $("#msg", ov).className = "form-msg"; $("#msg", ov).textContent = "Testing…";
      try {
        const h = await api("/instances/test", { method: "POST", body: { provider_type: provider.type_id, config: readInstanceForm(provider, "d-cfg") } });
        $("#msg", ov).className = "form-msg " + (h.ok ? "ok" : "bad");
        $("#msg", ov).textContent = h.ok ? `Connected. ${h.detail || ""}` : h.detail;
      } catch (err) { $("#msg", ov).className = "form-msg bad"; $("#msg", ov).textContent = err.message; }
    };
    $("#f", ov).onsubmit = async (e) => {
      e.preventDefault();
      try {
        await api("/instances", { method: "POST", body: { name: $("#iname", ov).value.trim(), provider_type: provider.type_id, config: readInstanceForm(provider, "d-cfg") } });
        ov.remove(); toast("Instance added");
        await loadAll(); views[state.view](); refreshHealth();
      } catch (err) { $("#msg", ov).className = "form-msg bad"; $("#msg", ov).textContent = err.message; }
    };
  };
  draw();
}

function drawerTargetForm() {
  const proxies = state.instances.filter((i) => i.role === "proxy");
  const dns = state.instances.filter((i) => i.role === "dns");
  if (!proxies.length || !dns.length) return toast("Add at least one proxy and one DNS instance first");
  const ov = drawer(`
    <h2>Add target</h2>
    <form id="f">
      <label>Name</label><input id="t-name" placeholder="homelab-default" autofocus />
      <label>Proxy instance</label>
      <select id="t-proxy">${proxies.map((i) => `<option value="${i.id}">${esc(i.name)}</option>`).join("")}</select>
      <label>DNS instances (records go to every checked one)</label>
      ${dns.map((i) => `<div style="margin:4px 0"><label style="display:flex;gap:8px;align-items:center;margin:0;color:var(--text)"><input type="checkbox" style="width:auto" value="${i.id}" class="t-dns" checked> ${esc(i.name)}</label></div>`).join("")}
      <label>CNAME target</label><input id="t-cname" placeholder="npm.example.com" />
      <div class="form-actions"><button class="btn primary">Create</button></div>
      <div class="form-msg bad" id="msg"></div>
    </form>`);
  $("#f", ov).onsubmit = async (e) => {
    e.preventDefault();
    try {
      await api("/targets", { method: "POST", body: {
        name: $("#t-name", ov).value.trim(),
        proxy_instance_id: Number($("#t-proxy", ov).value),
        dns_instance_ids: [...ov.querySelectorAll(".t-dns:checked")].map((c) => Number(c.value)),
        default_cname_target: $("#t-cname", ov).value.trim(),
      }});
      ov.remove(); toast("Target created");
      await loadAll(); views[state.view]();
    } catch (err) { $("#msg", ov).textContent = err.message; }
  };
}

boot();
