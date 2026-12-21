/* Global GUI — plain JS, polling based.
   Topics view = main view (sidebar + topic detail with bots and transcript). */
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
let bots = [];
let selectedTopic = null;
let lastBotsHtml = "";

/* ---------------- tabs ---------------- */

$$(".tab").forEach((btn) => btn.addEventListener("click", () => {
  $$(".tab").forEach((b) => b.classList.toggle("active", b === btn));
  $$(".view").forEach((v) => (v.hidden = v.id !== `view-${btn.dataset.tab}`));
  refresh();
}));

/* ---------------- connection badge ---------------- */

function setConn(text, cls) {
  const el = $("#conn");
  el.textContent = text;
  el.className = `badge ${cls}`;
}

/* ---------------- groups / topics sidebar ---------------- */

function humanizeIdle(g) {
  const r = g.idle_reason || "?";
  if (r.includes("caps")) return "caps exhausted";
  if (r.includes("fail")) return `llm failures (${g.consecutive_failures ?? 0} consecutive)`;
  return r.replace(/_/g, " ");
}

function statusBadge(g) {
  const cls = g.status === "running" ? "ok" : g.status === "paused" ? "warn" : "bad";
  const label = g.status === "idle" ? `idle · ${humanizeIdle(g)}` : g.status;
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
      <div class="g-meta">${statusBadge(g)}
        <span>${g.bots.length} bot${g.bots.length === 1 ? "" : "s"} · ${g.message_count ?? "?"} msg</span>
      </div>`;
    div.addEventListener("click", () => {
      selectedTopic = g.topic_id;
      lastBotsHtml = "";
      renderGroups();
      renderTopicDetail();
    });
    list.appendChild(div);
  });
}

/* ---------------- sub-tabs inside the topic detail ---------------- */

let selectedSub = "discussion";   // persists across topic switches

function selectSub(name) {
  selectedSub = name;
  $$(".subtab").forEach((b) => {
    const active = b.dataset.sub === name;
    b.classList.toggle("active", active);
    b.setAttribute("aria-selected", active);
  });
  $("#sub-discussion").hidden = name !== "discussion";
  $("#sub-bots").hidden = name !== "bots";
  if (name === "discussion") {
    // arriving in the transcript means you want to read the latest
    const t = $("#transcript");
    t.scrollTop = t.scrollHeight;
  }
}

$$(".subtab").forEach((b) =>
  b.addEventListener("click", () => selectSub(b.dataset.sub)));

/* ---------------- topic detail ---------------- */

function renderTopicDetail() {
  const g = groups.find((x) => x.topic_id === selectedTopic);
  $("#topic-detail").hidden = !g;
  if (!g) return;
  $("#td-description").textContent = g.description;
  $("#td-status").innerHTML = statusBadge(g);

  // Failures / last error must be loud, not buried.
  const warn = $("#td-warning");
  if ((g.consecutive_failures ?? 0) > 0 || g.last_error) {
    const n = (g.consecutive_failures ?? 0) > 0
      ? `<strong>${g.consecutive_failures} consecutive LLM failures</strong>` : "";
    warn.innerHTML = `<span class="warn-icon">⚠</span>${n}${n && g.last_error ? " — " : ""}${escapeHtml(String(g.last_error ?? ""))}`;
    warn.hidden = false;
  } else {
    warn.hidden = true;
  }

  $("#td-next").textContent = g.next_bot
    ? `Next up: ${g.next_bot}`
    : "No bots available to speak";
  $("#td-interval").textContent = `every ${g.turn_interval_seconds}s`;
  $("#td-topicid").textContent = `topic ${g.topic_id}`;
  $("#btn-pause").textContent = g.paused ? "Unpause" : "Pause";
  const chip = $("#sub-msg-count");
  if (chip) chip.textContent = g.message_count ?? "0";
  loadTranscript();
}

async function loadTranscript() {
  if (!selectedTopic) return;
  let messages;
  try {
    messages = await api(`${SERVER_URL}/topics/${selectedTopic}/messages`);
    setConn("connected", "ok");
  } catch (e) {
    setConn("server unreachable", "bad");
    return;
  }
  $("#td-transcript-meta").textContent =
    `${messages.length} message${messages.length === 1 ? "" : "s"} · topic ${selectedTopic}`;
  const t = $("#transcript");
  const atBottom = t.scrollHeight - t.scrollTop - t.clientHeight < 40;
  t.innerHTML = messages.map((m) => `
    <div class="msg"><span class="m-from">${escapeHtml(m.from)}</span>
      <span class="m-time">${escapeHtml(String(m.timestamp ?? "").slice(0, 19).replace("T", " "))}</span>
      <p>${escapeHtml(m.text)}</p></div>`).join("");
  if (atBottom) t.scrollTop = t.scrollHeight;
}

/* ---------------- bots of the selected topic ---------------- */

function botCard(b) {
  return `
    <div class="bot-card" data-id="${b.id}">
      <div class="bc-head">
        <b class="bc-name">${escapeHtml(b.name)}</b>
        <span class="chip">${escapeHtml(b.model || "default model")}</span>
        <span class="muted small">${b.response_count} response${b.response_count === 1 ? "" : "s"}</span>
        <span class="spacer"></span>
        <button class="link" data-act="edit">Edit</button>
        <button class="link danger" data-act="remove">Remove</button>
      </div>
      ${b.personality ? `<p class="bc-personality">${escapeHtml(b.personality)}</p>` : ""}
      ${b.prompt ? `<p class="bc-prompt muted">${escapeHtml(short(b.prompt, 160))}</p>` : ""}
    </div>`;
}

function renderBots() {
  const g = groups.find((x) => x.topic_id === selectedTopic);
  const list = $("#bots-list");
  if (!g) { list.innerHTML = ""; lastBotsHtml = ""; return; }
  const html = g.bots.length
    ? g.bots.map(botCard).join("")
    : `<div class="bots-empty">
         <p class="be-title">This topic has no bots yet — no one will speak until you add one.</p>
         <p class="muted small">Use the form below: give the bot a name, a one-line personality,
         and say what it should try to do in the discussion.</p>
       </div>`;
  // Re-render only on change so hover/selection and scroll position don't churn
  // on every poll tick.
  if (html !== lastBotsHtml) {
    list.innerHTML = html;
    lastBotsHtml = html;
  }
}

// One delegated listener for edit/remove — the list re-renders on every poll.
$("#bots-list").addEventListener("click", (ev) => {
  const btn = ev.target.closest("button[data-act]");
  if (!btn) return;
  const g = groups.find((x) => x.topic_id === selectedTopic);
  const bot = g?.bots.find((b) => b.id === btn.closest(".bot-card")?.dataset.id);
  if (!bot) return;
  if (btn.dataset.act === "edit") {
    askForm(`Edit bot — ${bot.name}`, [
      { name: "name", label: "Name", hint: "how the bot signs its messages", value: bot.name, required: true },
      { name: "personality", label: "Personality", hint: "one line: character, tone", value: bot.personality },
      { name: "prompt", label: "Prompt", type: "textarea", hint: "what this bot should try to do in the discussion", value: bot.prompt },
      { name: "model", label: "Model override", hint: "leave empty to use the global config", value: bot.model || "" },
      { name: "server", label: "Server override", hint: "leave empty to use the global config", value: bot.server || "" },
    ], async (v) => {
      await api(`${MANAGER_URL}/bots/${bot.id}`, { method: "PATCH", body: JSON.stringify(clean(v)) });
      toast("Bot updated");
      await refresh();
    });
  } else {
    confirmDialog(`Remove bot "${bot.name}" from this topic?`, async () => {
      await api(`${MANAGER_URL}/bots/${bot.id}`, { method: "DELETE" });
      toast("Bot removed");
      await refresh();
    });
  }
});

/* ---------------- add-bot form (topic is the one being viewed) ---------------- */

$("#bot-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  if (!selectedTopic) return;
  const f = ev.target;
  // NB: form.<name> would hit the form's own `name` attribute, so go through
  // f.elements (named control access that can't be shadowed).
  const el = f.elements;
  const body = {
    name: el.name.value.trim(),
    personality: el.personality.value.trim(),
    prompt: el.prompt.value.trim(),
    topic_id: selectedTopic,
    model: el.model.value.trim() || null,
    server: el.server.value.trim() || null,
  };
  if (!body.name) return;
  try {
    await api(`${MANAGER_URL}/bots`, { method: "POST", body: JSON.stringify(body) });
    f.reset();
    toast("Bot added — it will speak on the topic's next turn");
    await refresh();
  } catch (e) { toast(e.message, "bad"); }
});

/* ---------------- topic actions ---------------- */

function newTopicDialog() {
  askForm("New topic", [
    { name: "description", label: "Description", type: "textarea", required: true,
      hint: "what this discussion is about",
      placeholder: "e.g. Debate: should we rewrite the scheduler?" },
    { name: "turn_interval_seconds", label: "Turn interval (s)", type: "number",
      hint: "seconds between bot turns — leave empty to use the global default",
      placeholder: "e.g. 20" },
  ], async (v) => {
    const out = await api(`${MANAGER_URL}/topics`, { method: "POST", body: JSON.stringify(clean(v)) });
    selectedTopic = out.topic_id;   // auto-select the fresh topic
    lastBotsHtml = "";
    toast("Topic created — now add some bots");
    await refresh();
  });
}

$("#btn-new-topic").addEventListener("click", newTopicDialog);
$("#btn-welcome-create").addEventListener("click", newTopicDialog);

$("#btn-pause").addEventListener("click", async () => {
  const g = groups.find((x) => x.topic_id === selectedTopic);
  if (!g) return;
  try {
    await api(`${MANAGER_URL}/groups/${selectedTopic}/${g.paused ? "resume" : "pause"}`, { method: "POST" });
    await refresh();
  } catch (e) { toast(e.message, "bad"); }
});

$("#btn-resume").addEventListener("click", async () => {
  try {
    await api(`${MANAGER_URL}/groups/${selectedTopic}/resume`, { method: "POST" });
    toast("Resumed — response caps and failures cleared");
    await refresh();
  } catch (e) { toast(e.message, "bad"); }
});

$("#btn-clone").addEventListener("click", () => {
  confirmDialog("Clone this group? Creates a new empty topic with a clone of every bot.",
    async () => {
      const out = await api(`${MANAGER_URL}/groups/${selectedTopic}/clone`, { method: "POST" });
      selectedTopic = out.topic_id;
      lastBotsHtml = "";
      toast("Group cloned onto a new topic");
      await refresh();
    });
});

$("#btn-delete-topic").addEventListener("click", () => {
  const g = groups.find((x) => x.topic_id === selectedTopic);
  const nBots = g ? g.bots.length : 0;
  confirmDialog(
    "Delete this topic and its transcript?"
    + (nBots ? ` It still has ${nBots} bot${nBots === 1 ? "" : "s"} attached — remove them first, or the delete will be refused.` : ""),
    async () => {
      try {
        await api(`${MANAGER_URL}/topics/${selectedTopic}`, { method: "DELETE" });
        selectedTopic = null;
        lastBotsHtml = "";
        toast("Topic deleted");
        await refresh();
      } catch (e) {
        toast(String(e.message).startsWith("409")
          ? "Topic still has bots attached — remove them first"
          : e.message, "bad");
      }
    });
});

/* ---------------- human speech ---------------- */

$("#human-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  if (!selectedTopic) return;
  const name = $("#human-name").value.trim() || "human";
  const text = $("#human-text").value.trim();
  if (!text) return;
  try {
    await api(`${SERVER_URL}/topics/${selectedTopic}/messages`, {
      method: "POST",
      body: JSON.stringify({ from: name, text }),
    });
    $("#human-text").value = "";
    loadTranscript();
  } catch (e) { toast(e.message, "bad"); }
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
    toast("Manager settings saved.");
  } catch (e) { toast(e.message, "bad"); }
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
    toast("Server settings saved.");
  } catch (e) { toast(e.message, "bad"); }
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
    <div class="field">
      <label for="dlg-${f.name}">${escapeHtml(f.label)}</label>
      ${f.type === "textarea"
        ? `<textarea id="dlg-${f.name}" name="${f.name}" ${f.required ? "required" : ""} placeholder="${escapeHtml(f.placeholder || "")}">${escapeHtml(f.value ?? "")}</textarea>`
        : `<input id="dlg-${f.name}" name="${f.name}" type="${f.type || "text"}" value="${escapeHtml(f.value ?? "")}" ${f.required ? "required" : ""} placeholder="${escapeHtml(f.placeholder || "")}">`}
      ${f.hint ? `<p class="hint">${escapeHtml(f.hint)}</p>` : ""}
    </div>`).join("");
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
    Promise.resolve(onOk(values)).catch((e) => toast(e.message, "bad"));
  };
  dlg.addEventListener("close", handler);
  dlg.returnValue = "";
  dlg.showModal();
}

/* ---------------- helpers ---------------- */

function clean(obj) {
  return Object.fromEntries(Object.entries(obj).filter(([, v]) => v !== "" && v != null));
}

function short(s, n = 60) { s = String(s ?? ""); return s.length > n ? s.slice(0, n) + "…" : s; }

function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function toast(msg, kind = "ok") {
  const box = $("#toast");
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = msg;
  box.appendChild(el);
  setTimeout(() => {
    el.classList.add("out");
    setTimeout(() => el.remove(), 350);
  }, 4000);
}

/* ---------------- refresh loop ---------------- */

async function refresh() {
  try {
    [groups, bots] = await Promise.all([
      api(`${MANAGER_URL}/groups`),
      api(`${MANAGER_URL}/bots`),
    ]);
    setConn("connected", "ok");
  } catch {
    setConn("manager unreachable", "bad");
    return;
  }

  // Selection recovery + first-run auto-select.
  if (selectedTopic && !groups.some((g) => g.topic_id === selectedTopic)) {
    selectedTopic = null;
    lastBotsHtml = "";
  }
  if (!selectedTopic && groups.length) {
    selectedTopic = groups[0].topic_id;
  }

  const hasTopics = groups.length > 0;
  $("#topic-welcome").hidden = hasTopics;
  $("#sidebar-empty").hidden = hasTopics;
  $("#topic-empty").hidden = !hasTopics || !!selectedTopic;

  renderGroups();
  renderBots();
  renderTopicDetail();
  if ($(".tab.active").dataset.tab === "config") loadConfigs().catch(() => {});
}

setInterval(refresh, POLL_MS);
refresh();
