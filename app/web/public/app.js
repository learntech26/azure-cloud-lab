let circleId = localStorage.getItem("circle");
let names = {};
const $ = id => document.getElementById(id);
const who = uid => App.esc(names[uid] || uid || "unassigned");
const fmt = d => (d ? new Date(d).toLocaleString() : "");

async function loadCircles() {
  const circles = await App.api("/circles");
  if (!circles.length) { $("onboarding").hidden = false; $("dashboard").hidden = true; $("circlePicker").hidden = true; return; }
  if (!circles.find(c => c.id === circleId)) circleId = circles[0].id;
  $("circlePicker").hidden = false;
  $("circlePicker").innerHTML = circles.map(c => `<option value="${c.id}" ${c.id === circleId ? "selected" : ""}>${App.esc(c.name)}</option>`).join("")
    + `<option value="__new">+ New / join circle</option>`;
  $("onboarding").hidden = true; $("dashboard").hidden = false;
  await loadDashboard();
}

async function loadDashboard() {
  localStorage.setItem("circle", circleId);
  const c = await App.api(`/circles/${circleId}`);
  names = Object.fromEntries(c.members.map(m => [m.userId, m.displayName]));
  $("circleTitle").textContent = `${c.name} · caring for ${c.careRecipient}`;
  $("invite").textContent = c.inviteCode ? `Invite family with code: ${c.inviteCode}` : "";
  $("assigneePicker").innerHTML = `<option value="auto">Fair rotation</option>` +
    c.members.map(m => `<option value="${App.esc(m.userId)}">${App.esc(m.displayName)}</option>`).join("");

  const [tasks, meds, bal, notes, load, act] = await Promise.all([
    App.api(`/circles/${circleId}/tasks`), App.api(`/circles/${circleId}/medications`),
    App.api(`/circles/${circleId}/balances`), App.api(`/circles/${circleId}/voice-notes`),
    App.api(`/circles/${circleId}/load`), App.api(`/circles/${circleId}/activity`),
  ]);

  $("members").innerHTML = load.members.map(m =>
    `<div><div class="stat">${m.tasksDone30d}</div><div class="muted">${App.esc(m.displayName)} · tasks done (30d)</div></div>`).join("");

  $("tasks").innerHTML = tasks.map(t => `<tr><td>${fmt(t.dueAt)}</td>
    <td>${App.esc(t.title)} <span class="pill">${App.esc(t.kind)}</span>${t.source === "voice_note" ? ' <span class="pill ok">from voice note</span>' : ""}</td>
    <td>${who(t.assignee)}</td><td><button class="ghost" data-done="${t.id}">Done</button></td></tr>`).join("")
    || `<tr><td colspan="4" class="muted">No open tasks.</td></tr>`;

  $("meds").innerHTML = meds.map(m => `<tr><td><b>${App.esc(m.name)}</b> ${App.esc(m.dose || "")}<br>
    <span class="muted">${App.esc(m.schedule || "")}</span></td>
    <td>${m.refillDue ? `<span class="pill warn">refill ${App.esc(m.refillDue)}</span>` : ""}</td></tr>`).join("")
    || `<tr><td class="muted">None yet.</td></tr>`;

  $("balances").innerHTML = `<p class="muted">Total ${bal.total.toFixed(2)} · each share ${bal.sharePerMember.toFixed(2)}</p>` +
    bal.members.map(m => `<div>${App.esc(m.displayName)}: paid ${m.paid.toFixed(2)},
      <b class="${m.balance < 0 ? "" : "muted"}">${m.balance >= 0 ? "is owed " + m.balance.toFixed(2) : "owes " + (-m.balance).toFixed(2)}</b></div>`).join("");

  $("notes").innerHTML = notes.map(n => `<div style="margin-bottom:10px"><span class="pill ${n.status === "done" ? "ok" : "warn"}">${App.esc(n.status)}</span>
    <b>${App.esc(n.filename)}</b> <span class="muted">${fmt(n.createdAt)}</span>
    <div>${App.esc(n.summary || n.error || "")}</div></div>`).join("") || `<p class="muted">Record a note after an appointment. It gets transcribed, summarised and turned into tasks.</p>`;

  $("activity").innerHTML = act.map(a => `<tr><td class="muted">${fmt(a.ts)}</td><td>${who(a.userId)}</td>
    <td>${App.esc(a.event.replaceAll("_", " "))}</td></tr>`).join("");

  if (notes.some(n => n.status === "uploaded" || n.status === "processing")) setTimeout(loadDashboard, 3000);
}

const formJson = f => Object.fromEntries([...new FormData(f)].filter(([, v]) => v !== ""));
const guard = fn => async e => { e.preventDefault(); try { await fn(e); } catch (err) { App.toast(err.message, true); } };

$("createCircle").addEventListener("submit", guard(async e => {
  const c = await App.api("/circles", { method: "POST", body: formJson(e.target) }); circleId = c.id; e.target.reset(); loadCircles();
}));
$("joinCircle").addEventListener("submit", guard(async e => {
  const c = await App.api("/circles/join", { method: "POST", body: formJson(e.target) }); circleId = c.id; e.target.reset(); loadCircles();
}));
$("newTask").addEventListener("submit", guard(async e => {
  const body = formJson(e.target);
  if (body.due_at) body.due_at = new Date(body.due_at).toISOString();
  await App.api(`/circles/${circleId}/tasks`, { method: "POST", body }); e.target.reset(); loadDashboard();
}));
$("newMed").addEventListener("submit", guard(async e => {
  await App.api(`/circles/${circleId}/medications`, { method: "POST", body: formJson(e.target) }); e.target.reset(); loadDashboard();
}));
$("newExpense").addEventListener("submit", guard(async e => {
  const body = formJson(e.target); body.amount = Number(body.amount);
  await App.api(`/circles/${circleId}/expenses`, { method: "POST", body }); e.target.reset(); loadDashboard();
}));
$("voice").addEventListener("submit", guard(async e => {
  await App.api(`/circles/${circleId}/voice-notes`, { method: "POST", form: new FormData(e.target) });
  e.target.reset(); App.toast("Uploaded. Transcribing..."); loadDashboard();
}));
$("checkin").addEventListener("submit", guard(async e => {
  const ok = e.submitter ? e.submitter.value === "true" : true;
  await App.api(`/circles/${circleId}/checkins`, { method: "POST", body: { ok, note: e.target.note.value || null } });
  e.target.reset(); App.toast("Check-in saved"); loadDashboard();
}));
$("circlePicker").addEventListener("change", e => {
  if (e.target.value === "__new") { $("onboarding").hidden = false; $("dashboard").hidden = true; return; }
  circleId = e.target.value; $("onboarding").hidden = true; $("dashboard").hidden = false; loadDashboard();
});
document.body.addEventListener("click", async e => {
  if (!e.target.dataset.done) return;
  try { await App.api(`/tasks/${e.target.dataset.done}/complete`, { method: "POST" }); loadDashboard(); }
  catch (err) { App.toast(err.message, true); }
});
$("user") && $("user").addEventListener("change", () => loadCircles().catch(err => App.toast(err.message, true)));

(async () => {
  await App.init();
  try { const i = await App.api("/info"); $("env").textContent = `${i.env} · ${i.provider}`; } catch (_) {}
  loadCircles().catch(err => App.toast(err.message, true));
})();
