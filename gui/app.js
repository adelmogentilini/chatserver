/* Global GUI — plain JS, polling based. */
"use strict";

const SERVER_URL = "http://localhost:8100";   // Topic Server
const MANAGER_URL = "http://localhost:8200";  // BOT Manager (serves this GUI)
const POLL_MS = 1500;

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

async function api(url, options = {}) {
  const resp = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  if (resp.status === 204) return null;
  if (!resp.ok) {
    let detail = resp.statusText;
    try { detail = (await resp.json()).detail || detail; } catch {}
    throw new Error(`${resp.status}: ${detail}`);
  }
  return resp.json();
}

/* ---------------- state ---------------- */

let groups = [];
let selectedTopic = null;
let bots = [];

/* ---------------- tabs ---------------- */

$$(".tab").forEach((btn) => btn.addEventListener("click", () => {
  $$(".tab").forEach((b) => b.classList.toggle("active", b === btn));
  $$(".view").forEach((v) => (v.hidden = v.id !== `view-${btn.dataset.tab}`));
  refresh();
}));

/* ---------------- groups / topics view ---------------- */

function statusBadge(g) {
  const cls = g.status === "running" ? "ok" : g.status === "paused" ? "warn" : "bad";
  const label = g.status === "idle" ? `idle (${g.idle_reason || "?"})` : g.status;
  return `<span class="badge ${cls}">${escapeHtml(label)}</span>`;
}

function renderGroups() {
  const list = $("#group-list");
  list.innerHTML = "";
  groups.forEach((g) => {
    const div = document.createElement("div");
    div.className = "group-item" + (g.topic_id === selectedTopic ? " selected" : "");
    div.innerHTML = `
      <div class="g-desc">${escapeHtml(short(g.description))}</div>
      <div class="g-meta">${statusBadge(g)} · ${g.bots.length} bots · ${g.message_count ?? "?"} msg</div>`;
    div.addEventListener("click", () => { selectedTopic = g.topic_id; renderGroups(); renderTopicDetail(); });
    list.appendChild(div);
  });
}

function renderTopicDetail() {
  const g = groups.find((x) => x.topic_id === selectedTopic);
  $("#topic-empty").hidden = !!g;
  $("#topic-detail").hidden = !g;
  if (!g) return;
  $("#td-description").textContent = g.description;
  $("#td-status").outerHTML = statusBadge(g).replace('class="badge', 'id="td-status" class="badge');
  $("#td-next").textContent = g.next_bot ? `next: ${g.next_bot}` : "no available bot";
  $("#td-interval").textContent = `${g.turn_interval_seconds}s / turn`;
  $("#btn-pause").textContent = g.paused ? "Unpause" : "Pause";
  loadTranscript();
}

async function loadTranscript() {
  if (!selectedTopic) return;
  let messages;
  try {
    messages = await api(`${SERVER_URL}/topics/${selectedTopic}/messages`);
    $("#conn").textContent = "connected"; $("#conn").className = "badge ok";
  } catch (e) {
    $("#conn").textContent = "server unreachable"; $("#conn").className = "badge bad";
    return;
  }
  const t = $("#transcript");
  const atBottom = t.scrollHeight - t.scrollTop - t.clientHeight < 40;
  t.innerHTML = messages.map((m) => `
    <div class="msg"><span class="m-from">${escapeHtml(m.from)}</span>
      <span class="m-time">${escapeHtml(m.timestamp.slice(0, 19).replace("T", " "))}</span>
      <p>${escapeHtml(m.text)}</p></div>`).join("");
  if (atBottom) t.scrollTop = t.scrollHeight;
}

/* topic actions */

$("#btn-new-topic").addEventListener("click", () => {
  askForm("New topic", [
    { name: "description", label: "Description", type: "textarea", required: true },
    { name: "turn_interval_seconds", label: "Turn interval override (s)", type: "number" },
  ], async (v) => {
    await api(`${MANAGER_URL}/topics`, { method: "POST", body: JSON.stringify(clean(v)) });
    await refresh();
  });
});

$("#btn-pause").addEventListener("click", async () => {
  const g = groups.find((x) => x.topic_id === selectedTopic);
  if (!g) return;
  await api(`${MANAGER_URL}/groups/${selectedTopic}/${g.paused ? "resume" : "pause"}`, { method: "POST" });
  await refresh();
});

$("#btn-resume").addEventListener("click", async () => {
  await api(`${MANAGER_URL}/groups/${selectedTopic}/resume`, { method: "POST" });
  await refresh();
});

$("#btn-clone").addEventListener("click", () => {
  confirmDialog("Clone this group? Creates a new empty topic with a clone of every bot.",
    async () => {
      const out = await api(`${MANAGER_URL}/groups/${selectedTopic}/clone`, { method: "POST" });
      selectedTopic = out.topic_id;
      await refresh();
    });
});

$("#btn-delete-topic").addEventListener("click", () => {
  confirmDialog("Delete this topic and its transcript?",
    async () => {
      await api(`${MANAGER_URL}/topics/${selectedTopic}`, { method: "DELETE" });
      selectedTopic = null;
      await refresh();
    });
});

$("#human-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  if (!selectedTopic) return;
  const name = $("#human-name").value.trim() || "human";
  const text = $("#human-text").value.trim();
  if (!text) return;
  await api(`${SERVER_URL}/topics/${selectedTopic}/messages`, {
    method: "POST",
    body: JSON.stringify({ from: name, text }),
  });
  $("#human-text").value = "";
  loadTranscript();
});

/* ---------------- bot room view ---------------- */

function renderBotRooms() {
  const rooms = $("#bot-rooms");
  rooms.innerHTML = "";
  groups.forEach((g) => {
    const div = document.createElement("div");
    div.className = "panel room";
    div.innerHTML = `
      <h3>${escapeHtml(short(g.description))} <span class="muted">${g.topic_id}</span></h3>
      ${g.bots.map((b) => `
        <div class="bot-row" data-id="${b.id}">
          <b class="b-name">${escapeHtml(b.name)}</b>
          <span class="muted">${b.response_count} resp · ${escapeHtml(b.model || "default model")}</span>
          <span class="b-personality muted">${escapeHtml(b.personality || "")}</span>
          <button class="link edit">edit</button>
          <button class="link danger del">remove</button>
        </div>`).join("") || '<p class="muted">No bots in this room yet.</p>'}
      <button class="link clone-here">clone group</button>`;
    $$(".bot-row", div).forEach((row) => {
      const bot = g.bots.find((b) => b.id === row.dataset.id);
      $(".del", row).addEventListener("click", () =>
        confirmDialog(`Remove bot "${bot.name}"?`, async () => {
          await api(`${MANAGER_URL}/bots/${bot.id}`, { method: "DELETE" });
          await refresh();
        }));
      $(".edit", row).addEventListener("click", () =>
        askForm(`Edit bot ${bot.name}`, [
          { name: "name", label: "Name", value: bot.name },
          { name: "personality", label: "Personality", value: bot.personality },
          { name: "prompt", label: "Prompt", type: "textarea", value: bot.prompt },
          { name: "model", label: "Model override", value: bot.model || "" },
          { name: "server", label: "Server override", value: bot.server || "" },
        ], async (v) => {
          await api(`${MANAGER_URL}/bots/${bot.id}`, { method: "PATCH", body: JSON.stringify(clean(v)) });
          await refresh();
        }));
    });
    $(".clone-here", div).addEventListener("click", () =>
      confirmDialog("Clone this group onto a new topic?", async () => {
        await api(`${MANAGER_URL}/groups/${g.topic_id}/clone`, { method: "POST" });
        await refresh();
      }));
    rooms.appendChild(div);
  });
  // topic selector for add-bot form
  const sel = $("#bot-topic-select");
  sel.innerHTML = groups.map((g) =>
    `<option value="${g.topic_id}">${escapeHtml(short(g.description))}</option>`).join("");
}

$("#bot-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const f = ev.target;
  const body = {
    name: f.name.value.trim(),
    personality: f.personality.value.trim(),
    prompt: f.prompt.value.trim(),
    topic_id: f.topic_id.value,
    model: f.model.value.trim() || null,
    server: f.server.value.trim() || null,
  };
  if (!body.name || !body.topic_id) return;
  try {
    await api(`${MANAGER_URL}/bots`, { method: "POST", body: JSON.stringify(body) });
    f.reset();
    await refresh();
  } catch (e) { alert(e.message); }
});

/* ---------------- config view ---------------- */

async function loadConfigs() {
  const m = await api(`${MANAGER_URL}/config`);
  const cm = $("#config-manager");
  cm.llm_base_url.value = m.llm?.base_url || "";
  cm.llm_api_key.value = m.llm?.api_key || "";
  cm.default_model.value = m.default_model || "";
  cm.ts_base_url.value = m.topic_server?.base_url || "";
  cm.turn_interval_seconds.value = m.turn_interval_seconds;
  cm.max_responses_per_bot.value = m.max_responses_per_bot ?? "";
  cm.consecutive_failures_pause.value = m.consecutive_failures_pause;

  const s = await api(`${SERVER_URL}/config`);
  const cs = $("#config-server");
  cs.llm_base_url.value = s.llm?.base_url || "";
  cs.llm_api_key.value = s.llm?.api_key || "";
  cs.trigger_messages.value = s.compaction?.trigger_messages;
  cs.context_messages.value = s.compaction?.context_messages;
}

$("#config-manager").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const f = ev.target;
  try {
    await api(`${MANAGER_URL}/config`, {
      method: "PUT",
      body: JSON.stringify({
        llm: { base_url: f.llm_base_url.value.trim(), api_key: f.llm_api_key.value || null },
        default_model: f.default_model.value.trim(),
        topic_server: { base_url: f.ts_base_url.value.trim() },
        turn_interval_seconds: Number(f.turn_interval_seconds.value),
        max_responses_per_bot: f.max_responses_per_bot.value ? Number(f.max_responses_per_bot.value) : null,
        consecutive_failures_pause: Number(f.consecutive_failures_pause.value),
        turn_strategy: "round_robin",
      }),
    });
    alert("Manager settings saved.");
  } catch (e) { alert(e.message); }
});

$("#config-server").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const f = ev.target;
  try {
    await api(`${SERVER_URL}/config`, {
      method: "PUT",
      body: JSON.stringify({
        llm: { base_url: f.llm_base_url.value.trim(), api_key: f.llm_api_key.value || null },
        compaction: {
          trigger_messages: Number(f.trigger_messages.value),
          context_messages: Number(f.context_messages.value),
        },
      }),
    });
    alert("Server settings saved.");
  } catch (e) { alert(e.message); }
});

/* ---------------- dialogs ---------------- */

function confirmDialog(text, onOk) {
  const dlg = $("#dlg");
  $("#dlg-title").textContent = "Confirm";
  $("#dlg-body").innerHTML = `<p>${escapeHtml(text)}</p>`;
  openDialog(dlg, {}, onOk);
}

function askForm(title, fields, onOk) {
  const dlg = $("#dlg");
  $("#dlg-title").textContent = title;
  $("#dlg-body").innerHTML = fields.map((f) => `
    <label>${escapeHtml(f.label)}
      ${f.type === "textarea"
        ? `<textarea name="${f.name}" ${f.required ? "required" : ""}>${escapeHtml(f.value || "")}</textarea>`
        : `<input name="${f.name}" type="${f.type || "text"}" value="${escapeHtml(f.value || "")}" ${f.required ? "required" : ""}>`}
    </label>`).join("");
  openDialog(dlg, {}, onOk);
}

function openDialog(dlg, _, onOk) {
  // The form has method="dialog": clicking a submit button closes the dialog
  // natively and sets returnValue to the button's value. React on `close`,
  // not on `submit` — preventDefault() there would cancel the returnValue
  // assignment and every confirm would silently do nothing.
  const form = $("#dlg-form");
  const handler = () => {
    dlg.removeEventListener("close", handler);
    if (dlg.returnValue !== "ok") return;
    const values = Object.fromEntries(new FormData(form).entries());
    Promise.resolve(onOk(values)).catch((e) => alert(e.message));
  };
  dlg.addEventListener("close", handler);
  dlg.returnValue = "";
  dlg.showModal();
}

/* ---------------- helpers ---------------- */

function clean(obj) {
  return Object.fromEntries(Object.entries(obj).filter(([, v]) => v !== "" && v != null));
}

function short(s, n = 60) { return s.length > n ? s.slice(0, n) + "…" : s; }

function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

/* ---------------- refresh loop ---------------- */

async function refresh() {
  try {
    [groups, bots] = await Promise.all([
      api(`${MANAGER_URL}/groups`),
      api(`${MANAGER_URL}/bots`),
    ]);
    $("#conn").textContent = "connected"; $("#conn").className = "badge ok";
  } catch {
    $("#conn").textContent = "manager unreachable"; $("#conn").className = "badge bad";
    return;
  }
  renderGroups();
  renderBotRooms();
  const active = $(".tab.active").dataset.tab;
  if (active === "topics" && selectedTopic) renderTopicDetail();
  if (active === "config") loadConfigs().catch(() => {});
}

setInterval(refresh, POLL_MS);
refresh();
