"use strict";
// Companion web de Couch Code. Muestra avisos, cambia el estado de visualizacion
// (visto / despues) y, si un hook esta esperando, permite aprobar UNA vez o denegar un
// permiso. "Permitir siempre" no existe. Todo texto se inserta con textContent.

const TOKEN_KEY = "couchcode.token";
const LAST_KEY = "couchcode.lastEventId";
const PRIO = { bloqueante: "Bloqueante", requiere_atencion: "Requiere atencion", informativa: "Informativa" };
const STATUS = { pending: "pendiente", seen: "vista", postponed: "pospuesta", resolved: "atendida en el PC" };
const CONFIRM_MS = 5000;
const DECISION_ERRORS = {
  no_esperando: "Ya no espera respuesta: se atendio en otro lado o caduco. Mira la terminal del PC.",
  demasiadas_peticiones: "Demasiados intentos. Espera unos segundos.",
  no_encontrada: "La solicitud ya no existe.",
};

let token = null;
let ws = null;
let backoff = 1000;
const items = new Map();
const thumbs = new Map();
let armed = null; // { id, until }: confirmacion pendiente de "Aprobar"
const notes = new Map(); // id -> texto de resultado/error de la decision
const fullDetail = new Map(); // id -> resumen completo (el WebSocket lo trae recortado a 500)

function store(k, v) { try { v === null ? localStorage.removeItem(k) : localStorage.setItem(k, v); } catch (_) {} }
function load(k) { try { return localStorage.getItem(k); } catch (_) { return null; } }
const $ = (id) => document.getElementById(id);

function show(view) {
  $("pair-view").hidden = view !== "pair";
  $("list-view").hidden = view !== "list";
}

function setConn(on) {
  const el = $("conn");
  el.textContent = on ? "conectado" : "sin conexion";
  el.className = "conn " + (on ? "on" : "off");
}

async function api(path, opts = {}) {
  const headers = Object.assign({ "Content-Type": "application/json" }, opts.headers || {});
  if (token) headers.Authorization = "Bearer " + token;
  const res = await fetch(path, Object.assign({}, opts, { headers }));
  if (res.status === 401) { forget(); throw new Error("no_autorizado"); }
  return res;
}

function forget() {
  token = null;
  store(TOKEN_KEY, null);
  store(LAST_KEY, null);
  if (ws) { try { ws.close(); } catch (_) {} ws = null; }
  items.clear();
  render();
  show("pair");
}

async function pair(ev) {
  ev.preventDefault();
  const err = $("pair-error");
  err.hidden = true;
  const body = { code: $("pair-code").value.trim(), device_name: $("pair-name").value.trim(), kind: "phone" };
  try {
    const res = await fetch("/v1/pair", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body) });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const msg = { codigo_invalid: "Codigo incorrecto.", codigo_expired: "El codigo caduco. Pide uno nuevo en el PC.",
        codigo_locked: "Demasiados intentos. Pide un codigo nuevo en el PC.", codigo_no_code: "No hay codigo activo. Pide uno nuevo en el PC.",
        demasiados_intentos: "Demasiados intentos. Espera un minuto." }[data.error] || "No se pudo emparejar.";
      err.textContent = msg; err.hidden = false; return;
    }
    token = data.token;
    store(TOKEN_KEY, token);
    start();
  } catch (_) {
    err.textContent = "No se pudo contactar con el hub."; err.hidden = false;
  }
}

async function refresh() {
  try {
    const res = await api("/v1/requests?status=open&limit=50");
    if (!res.ok) return;
    const data = await res.json();
    items.clear();
    for (const r of data.requests) items.set(r.id, r);
    store(LAST_KEY, String(data.last_event_id || 0));
    render();
  } catch (_) {}
}

function fmtTime(sec) {
  const d = new Date(sec * 1000);
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function render() {
  const list = $("requests");
  list.replaceChildren();
  const arr = [...items.values()].filter((r) => r.status !== "resolved")
    .sort((a, b) => (b.created_at - a.created_at));
  $("empty").hidden = arr.length > 0;
  const tpl = $("req-tpl");
  for (const r of arr) {
    const li = tpl.content.firstElementChild.cloneNode(true);
    li.classList.add(r.priority, r.status);
    li.querySelector(".prio").textContent = PRIO[r.priority] || r.priority;
    li.querySelector(".project").textContent = r.project;
    li.querySelector(".when").textContent = fmtTime(r.created_at);
    li.querySelector(".status").textContent = STATUS[r.status] || r.status;
    li.querySelector(".title").textContent = r.title;
    li.querySelector(".message").textContent = r.message || "";
    const hint = li.querySelector(".hint");
    hint.hidden = r.type !== "permission";
    if (r.type === "permission" && r.awaiting_decision) {
      renderDecision(li, r);
      hint.textContent = "Aprobar vale solo para esta vez. \"Permitir siempre\" no es posible desde aqui.";
    } else if (r.type === "permission") {
      hint.textContent = "Respondelo en la terminal del PC.";
    }
    const note = notes.get(r.id);
    if (note) { const n = li.querySelector(".decision-note"); n.textContent = note; n.hidden = false; }
    li.querySelector(".seen").addEventListener("click", () => act(r.id, "seen"));
    li.querySelector(".later").addEventListener("click", () => act(r.id, "postpone"));
    if (r.media_id) loadMedia(li, r.media_id);
    list.appendChild(li);
  }
}

function renderDecision(li, r) {
  const box = li.querySelector(".decision");
  box.hidden = false;
  const d = r.detail || {};
  li.querySelector(".detail-tool").textContent = d.tool ? "Herramienta: " + d.tool : "";
  li.querySelector(".detail-desc").textContent = d.description || "";
  li.querySelector(".detail-desc").hidden = !d.description;
  const full = fullDetail.get(r.id);
  li.querySelector(".detail-summary").textContent = (full || d.summary) || "(sin detalle)";
  if (!full && d.summary && d.summary.endsWith(String.fromCharCode(8230))) loadFullDetail(r.id);
  const approve = li.querySelector(".approve");
  const isArmed = armed && armed.id === r.id && Date.now() < armed.until;
  approve.textContent = isArmed ? "Toca otra vez para aprobar" : "Aprobar (una vez)";
  approve.classList.toggle("armed", Boolean(isArmed));
  approve.addEventListener("click", () => onApprove(r.id));
  li.querySelector(".deny").addEventListener("click", () => decide(r.id, "deny"));
}

async function loadFullDetail(id) {
  if (fullDetail.has(id)) return;
  fullDetail.set(id, null);
  try {
    const res = await api("/v1/requests/" + encodeURIComponent(id));
    if (!res.ok) return;
    const rec = await res.json();
    if (rec.detail && rec.detail.summary) { fullDetail.set(id, rec.detail.summary); render(); }
  } catch (_) {}
}

function onApprove(id) {
  if (armed && armed.id === id && Date.now() < armed.until) {
    armed = null;
    decide(id, "allow");
    return;
  }
  armed = { id, until: Date.now() + CONFIRM_MS };
  render();
  setTimeout(() => { if (armed && armed.id === id && Date.now() >= armed.until) { armed = null; render(); } },
    CONFIRM_MS + 50);
}

async function decide(id, behavior) {
  try {
    const res = await api(`/v1/requests/${encodeURIComponent(id)}/decision`,
      { method: "POST", body: JSON.stringify({ behavior }) });
    const data = await res.json().catch(() => ({}));
    if (res.ok) {
      notes.set(id, behavior === "allow" ? "Aprobado (solo esta vez)." : "Denegado.");
      const r = items.get(id);
      if (r) { r.awaiting_decision = false; }
    } else {
      notes.set(id, DECISION_ERRORS[data.error] || "No se pudo enviar la decision.");
    }
  } catch (_) {
    notes.set(id, "No se pudo contactar con el hub.");
  }
  render();
  refresh();
}

async function loadMedia(li, mid) {
  const box = li.querySelector(".media");
  box.hidden = false;
  try {
    const meta = await (await api("/v1/media/" + encodeURIComponent(mid) + "/meta")).json();
    const m = meta.meta || {};
    const v = (m.streams || []).find((s) => s.type === "video");
    const parts = [meta.name];
    if (m.duration) parts.push(Math.round(m.duration) + " s");
    if (v) parts.push(`${v.codec} ${v.width}x${v.height}`);
    li.querySelector(".media-info").textContent = parts.join(" · ");
    let url = thumbs.get(mid);
    if (!url) {
      const t = meta.start_s || 0;
      const res = await api(`/v1/media/${encodeURIComponent(mid)}/frame?t=${t}&w=640`);
      if (res.ok) { url = URL.createObjectURL(await res.blob()); thumbs.set(mid, url); }
    }
    if (url) li.querySelector(".thumb").src = url; else li.querySelector(".thumb").hidden = true;
  } catch (_) { li.querySelector(".thumb").hidden = true; }
}

async function act(id, what) {
  try {
    const opts = { method: "POST", body: what === "postpone" ? JSON.stringify({ minutes: 10 }) : "{}" };
    const res = await api(`/v1/requests/${encodeURIComponent(id)}/${what}`, opts);
    if (res.ok) { const r = await res.json(); items.set(r.id, r); render(); }
  } catch (_) {}
}

function connect() {
  if (!token) return;
  const proto = location.protocol === "https:" ? "wss://" : "ws://";
  ws = new WebSocket(proto + location.host + "/v1/ws");
  ws.onopen = () => {
    ws.send(JSON.stringify({ type: "auth", token, last_event_id: Number(load(LAST_KEY) || 0) }));
  };
  ws.onmessage = (e) => {
    let m; try { m = JSON.parse(e.data); } catch (_) { return; }
    if (m.type === "hello") { setConn(true); backoff = 1000; }
    else if (m.type === "event" && m.request) {
      const prev = Number(load(LAST_KEY) || 0);
      if (m.id > prev) store(LAST_KEY, String(m.id));
      items.set(m.request.id, Object.assign(items.get(m.request.id) || {}, m.request));
      render();
    } else if (m.type === "resync") { refresh(); }
    else if (m.type === "error" && m.code === "no_autorizado") { forget(); }
  };
  ws.onclose = (e) => {
    setConn(false);
    ws = null;
    if (e.code === 4401) { forget(); return; }
    if (token) { setTimeout(connect, backoff); backoff = Math.min(backoff * 2, 30000); }
  };
}

function start() {
  show("list");
  refresh().then(connect);
}

document.addEventListener("DOMContentLoaded", () => {
  $("pair-form").addEventListener("submit", pair);
  $("refresh").addEventListener("click", refresh);
  $("forget").addEventListener("click", forget);
  token = load(TOKEN_KEY);
  if (token) start(); else show("pair");
});
