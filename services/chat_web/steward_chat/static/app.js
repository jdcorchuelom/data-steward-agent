"use strict";
// Cliente sin build. Todo texto de usuario/agente se inserta con textContent (nunca innerHTML).
const $ = (id) => document.getElementById(id);
const state = { persona: null, personas: null, sessionId: null, busy: false };

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}

async function api(path, opts = {}) {
  const r = await fetch(path, {
    method: opts.method || "GET",
    headers: opts.body ? { "Content-Type": "application/json" } : {},
    body: opts.body ? JSON.stringify(opts.body) : undefined,
    credentials: "same-origin",
  });
  if (r.status === 401) { showLogin(); throw new Error("401"); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || ("Error " + r.status));
  return data;
}

function showLogin() { $("login").hidden = false; $("app").hidden = true; }

function newSession(persona) {
  state.sessionId = "web-" + persona + "-" + Math.random().toString(36).slice(2, 10);
}

// ---------- login ----------
$("login-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  $("login-error").textContent = "";
  try {
    await api("/api/login", { method: "POST", body: { usuario: $("l-user").value, password: $("l-pass").value } });
    $("l-pass").value = "";
    await boot();
  } catch (e) { $("login-error").textContent = e.message === "401" ? "Usuario o contraseña incorrectos" : e.message; }
});
$("logout").addEventListener("click", async () => { await fetch("/api/logout", { method: "POST" }); showLogin(); });

// ---------- arranque ----------
async function boot() {
  let me;
  try { me = await api("/api/me"); } catch { return; }
  $("login").hidden = true; $("app").hidden = false;
  state.personas = await api("/api/personas");
  const sel = $("persona-select");
  sel.replaceChildren();
  const groups = [["Usuarios", state.personas.usuarios], ["Owners", state.personas.owners], ["Steward", state.personas.steward]];
  for (const [label, list] of groups) {
    const g = document.createElement("optgroup"); g.label = label;
    for (const p of list) { const o = el("option", "", p.nombre); o.value = p.id; g.appendChild(o); }
    sel.appendChild(g);
  }
  const initial = (me.persona && me.persona.id) || state.personas.usuarios[0].id;
  sel.value = initial;
  await choosePersona(initial);
}

$("persona-select").addEventListener("change", (e) => choosePersona(e.target.value));

async function choosePersona(id) {
  const r = await api("/api/persona", { method: "POST", body: { persona: id } });
  state.persona = r.persona;
  newSession(id);
  $("messages").replaceChildren();
  $("persona-info").textContent = "Actuando como " + r.persona.nombre + " (" + r.persona.detalle + ")";
  const t = r.persona.tipo;
  $("tab-owner").hidden = t !== "owner";
  $("tab-steward").hidden = t !== "steward";
  $("chat-form").hidden = t !== "usuario";
  switchTab(t === "owner" ? "owner" : t === "steward" ? "steward" : "chat");
}

function switchTab(name) {
  for (const b of document.querySelectorAll(".tab")) b.classList.toggle("active", b.dataset.tab === name);
  for (const n of ["chat", "owner", "steward", "lakehouse"]) $("view-" + n).hidden = n !== name;
  if (name === "owner") loadOwner();
  if (name === "steward") { loadSteward(); loadTickets(); }
  if (name === "lakehouse") loadLakehouse();
}
for (const b of document.querySelectorAll(".tab")) b.addEventListener("click", () => switchTab(b.dataset.tab));

// ---------- chat con SSE ----------
function addUser(text) {
  const m = el("div", "msg user", text);
  $("messages").appendChild(m); scrollDown();
}
function scrollDown() { const m = $("messages"); m.scrollTop = m.scrollHeight; }

function badge(box, cls, text, title) {
  const b = el("span", "badge " + cls, text);
  if (title) b.title = title;
  box.appendChild(b); return b;
}

function pick(ev, ...keys) { for (const k of keys) if (ev[k] !== undefined && ev[k] !== null) return ev[k]; return ""; }
function short(v) { const s = typeof v === "string" ? v : JSON.stringify(v); return s.length > 300 ? s.slice(0, 300) + "…" : s; }

function startAgentBubble() {
  const wrap = el("div", "msg agent");
  const badges = el("div", "badges"); const text = el("div", "text"); const extra = el("div", "extra"); const meta = el("div", "meta");
  wrap.append(badges, text, extra, meta);
  $("messages").appendChild(wrap);
  return { wrap, badges, text, extra, meta, tools: {} };
}

function handleEvent(b, ev) {
  switch (ev.type) {
    case "skill": badge(b.badges, "skill", "skill: " + ev.nombre); break;
    case "tool_start": {
      const name = ev.tool;
      b.tools[name] = badge(b.badges, "tool", "⚙ " + name + "…", short(ev.args));
      break;
    }
    case "tool_end": {
      const name = ev.tool;
      const bd = b.tools[name] || badge(b.badges, "tool", "", "");
      bd.textContent = "✓ " + name;
      const res = ev.resultado;
      if (res) bd.title = short(res);
      break;
    }
    case "guardrail": {
      const layer = ev.capa;
      const accion = ev.accion;
      badge(b.badges, "guardrail", "🛡 " + [layer, accion].filter(Boolean).join(": ") || "guardrail", "");
      break;
    }
    case "confirmacion": {
      const resumen = ev.resumen;
      b.extra.appendChild(el("div", "", typeof resumen === "string" ? resumen : JSON.stringify(resumen, null, 2)));
      const row = el("div", "confirm");
      const ok = el("button", "ok", "Confirmar"), no = el("button", "bad", "Cancelar");
      const lock = () => { ok.disabled = true; no.disabled = true; };
      ok.onclick = () => { lock(); send("Confirmo la solicitud."); };
      no.onclick = () => { lock(); send("Cancela la solicitud."); };
      row.append(ok, no); b.extra.appendChild(row);
      break;
    }
    case "message": {
      const t = ev.texto || "";
      b.text.textContent += (b.text.textContent ? "" : "") + t;
      break;
    }
    case "done": finishBubble(b, ev); break;
    case "error": badge(b.badges, "error", "error", short(ev.mensaje)); b.text.textContent ||= "No pude completar la solicitud: " + ev.mensaje; break;
    default: break;
  }
  scrollDown();
}

function finishBubble(b, ev) {
  const trace = pick(ev, "trace_id"); const cost = pick(ev, "costo_usd");
  if (trace) b.meta.appendChild(el("span", "", "traza: " + trace));
  if (cost !== "") b.meta.appendChild(el("span", "", "costo: US$ " + Number(cost).toFixed(4)));
  if (trace) {
    for (const [icon, ok, label] of [["👍", true, "Útil"], ["👎", false, "No útil"]]) {
      const btn = el("button", "", icon); btn.title = label;
      btn.onclick = async () => {
        let comentario = null;
        if (!ok) comentario = window.prompt("¿Qué estuvo mal? (opcional)") || null;
        try {
          await api("/api/feedback", { method: "POST", body: { trace_id: trace, ok, comentario } });
          for (const x of b.meta.querySelectorAll("button")) x.disabled = true;
          b.meta.appendChild(el("span", "", "gracias por el feedback"));
        } catch (e) { b.meta.appendChild(el("span", "", "feedback falló: " + e.message)); }
      };
      b.meta.appendChild(btn);
    }
  }
}

async function send(text) {
  if (state.busy || !text.trim()) return;
  state.busy = true; $("send").disabled = true;
  addUser(text);
  const bubble = startAgentBubble();
  try {
    const r = await fetch("/api/chat", {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: state.sessionId, mensaje: text }),
    });
    if (r.status === 401) { showLogin(); return; }
    if (!r.ok) { const d = await r.json().catch(() => ({})); handleEvent(bubble, { type: "error", mensaje: d.detail || r.status }); return; }
    const reader = r.body.getReader(); const dec = new TextDecoder(); let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf("\n\n")) >= 0) {
        const block = buf.slice(0, i); buf = buf.slice(i + 2);
        const data = block.split("\n").filter((l) => l.startsWith("data:")).map((l) => l.slice(5).trim()).join("");
        if (!data) continue;
        try { handleEvent(bubble, JSON.parse(data)); } catch { /* línea no JSON: se ignora */ }
      }
    }
  } catch (e) {
    handleEvent(bubble, { type: "error", mensaje: e.message });
  } finally {
    state.busy = false; $("send").disabled = false;
  }
}

$("chat-form").addEventListener("submit", (ev) => {
  ev.preventDefault();
  const t = $("chat-input").value; $("chat-input").value = "";
  send(t);
});
$("chat-input").addEventListener("keydown", (ev) => {
  if (ev.key === "Enter" && !ev.shiftKey) { ev.preventDefault(); $("chat-form").requestSubmit(); }
});

// ---------- bandejas ----------
function kv(obj) {
  const pre = el("pre"); pre.textContent = JSON.stringify(obj, null, 2); return pre;
}

async function loadOwner() {
  const box = $("owner-list"); box.replaceChildren(el("p", "muted", "Cargando…"));
  try {
    const d = await api("/api/bandeja/owner");
    box.replaceChildren();
    const items = d.solicitudes || [];
    if (!items.length) box.appendChild(el("p", "muted", "No hay solicitudes pendientes."));
    for (const s of items) {
      const it = el("div", "item");
      it.appendChild(el("strong", "", "Solicitud " + (s.id || s.id_solicitud) + " · " + (s.usuario || "")));
      it.appendChild(kv(s));
      const com = el("input"); com.placeholder = "Comentario (opcional)";
      const ok = el("button", "ok", "Aprobar"), no = el("button", "bad", "Rechazar");
      const decide = async (aprobar) => {
        ok.disabled = no.disabled = true;
        try {
          const r = await api("/api/bandeja/owner/decidir", { method: "POST", body: { id_solicitud: s.id || s.id_solicitud, aprobar, comentario: com.value } });
          it.replaceChildren(el("p", "", "Estado: " + (r.estado || "ok")));
        } catch (e) { ok.disabled = no.disabled = false; alert(e.message); }
      };
      ok.onclick = () => decide(true); no.onclick = () => decide(false);
      const act = el("div", "actions"); act.append(com, ok, no); it.appendChild(act);
      box.appendChild(it);
    }
  } catch (e) { box.replaceChildren(el("p", "error", e.message)); }
}
$("owner-refresh").addEventListener("click", loadOwner);

async function loadSteward() {
  const box = $("steward-list"); box.replaceChildren(el("p", "muted", "Cargando…"));
  try {
    const d = await api("/api/bandeja/steward");
    box.replaceChildren();
    const items = d.propuestas || [];
    if (!items.length) box.appendChild(el("p", "muted", "No hay propuestas pendientes."));
    for (const p of items) {
      const it = el("div", "item");
      it.appendChild(el("strong", "", (p.tabla || "") + "." + (p.columna || "")));
      it.appendChild(kv(p));
      const pii = el("select"), fin = el("select");
      for (const v of ["no", "indirecta", "directa"]) { const o = el("option", "", "pii: " + v); o.value = v; pii.appendChild(o); }
      for (const v of ["no", "confidencial", "restringido"]) { const o = el("option", "", "fin: " + v); o.value = v; fin.appendChild(o); }
      pii.value = p.pii || "no"; fin.value = p.fin_sensible || "no";
      const ok = el("button", "ok", "Aprobar / ajustar"), no = el("button", "bad", "Rechazar");
      const decide = async (aprobar) => {
        ok.disabled = no.disabled = true;
        try {
          const r = await api("/api/bandeja/steward/decidir", { method: "POST", body: { id_propuesta: p.id || p.id_propuesta, aprobar, pii: pii.value, fin_sensible: fin.value } });
          it.replaceChildren(el("p", "", "Estado: " + (r.estado || "ok")));
        } catch (e) { ok.disabled = no.disabled = false; alert(e.message); }
      };
      ok.onclick = () => decide(true); no.onclick = () => decide(false);
      const act = el("div", "actions"); act.append(pii, fin, ok, no); it.appendChild(act);
      box.appendChild(it);
    }
  } catch (e) { box.replaceChildren(el("p", "error", e.message)); }
}
$("steward-refresh").addEventListener("click", loadSteward);

async function loadTickets() {
  const box = $("tickets-list"); box.replaceChildren(el("p", "muted", "Cargando…"));
  try {
    const estado = $("tickets-estado").value;
    const d = await api("/api/bandeja/steward/tickets?estado=" + encodeURIComponent(estado));
    box.replaceChildren();
    const items = d.tickets || [];
    if (!items.length) box.appendChild(el("p", "muted", estado === "abierto" ? "No hay tickets abiertos." : "No hay tickets."));
    for (const t of items) {
      const it = el("div", "item");
      const when = t.ts ? new Date(t.ts).toLocaleString() : "";
      it.appendChild(el("strong", "", t.id + " · " + (t.usuario || "") + " · " + (t.estado || "abierto")));
      it.appendChild(el("p", "", t.resumen || ""));
      it.appendChild(el("p", "muted small", when + (t.trace_id ? " · traza " + t.trace_id : "") + " · equipo " + (t.equipo || "")));
      if ((t.estado || "abierto") === "abierto") {
        const nota = el("input"); nota.placeholder = "Nota de cierre (opcional)";
        const ok = el("button", "ok", "Cerrar ticket");
        ok.onclick = async () => {
          ok.disabled = true;
          try {
            const r = await api("/api/bandeja/steward/tickets/cerrar", { method: "POST", body: { id_ticket: t.id, nota: nota.value } });
            it.replaceChildren(el("p", "", t.id + ": " + (r.estado || "cerrado")));
          } catch (e) { ok.disabled = false; alert(e.message); }
        };
        const act = el("div", "actions"); act.append(nota, ok); it.appendChild(act);
      }
      box.appendChild(it);
    }
  } catch (e) { box.replaceChildren(el("p", "error", e.message)); }
}
$("tickets-refresh").addEventListener("click", loadTickets);

// ---------- Lakehouse (AWS real, solo lectura) ----------
const esUsuario = () => state.persona && state.persona.tipo === "usuario";

function tagCell(key, value) {
  const v = value || "no";
  const cls = v === "no" ? "" : (v === "restringido" || v === "directa") ? "bad" : "warn";
  return el("span", "tag " + cls, key + "=" + v);
}

function tabla(headers, rows) {
  const wrap = el("div", "lk-scroll"), t = el("table", "lk"), thead = el("tr");
  for (const h of headers) thead.appendChild(el("th", "", h));
  t.appendChild(thead);
  for (const r of rows) {
    const tr = el("tr");
    for (const c of r) { const td = el("td"); if (c instanceof Node) td.appendChild(c); else td.textContent = c == null ? "" : String(c); tr.appendChild(td); }
    t.appendChild(tr);
  }
  wrap.appendChild(t);
  return wrap;
}

async function loadLakehouse() {
  $("lk-probar").hidden = !esUsuario();
  $("lk-solicitar").hidden = !esUsuario();
  $("lk-permisos-box").hidden = !esUsuario();
  $("lk-probar").textContent = esUsuario() ? "Probar consulta como " + state.persona.id : "Probar consulta";
  const sel = $("lk-tabla");
  if (!sel.options.length) {
    try {
      const d = await api("/api/lakehouse/tablas");
      for (const t of d.tablas || []) {
        const o = el("option", "", t.tabla + "  ·  " + t.capa + " · " + t.pais + " · " + t.owner); o.value = t.tabla; sel.appendChild(o);
      }
      if ([...sel.options].some((o) => o.value === "silver_credito.cuentas_tarjeta")) sel.value = "silver_credito.cuentas_tarjeta";
    } catch (e) { $("lk-detalle").replaceChildren(el("p", "error", e.message)); return; }
  }
  verTabla();
  if (esUsuario()) loadPermisos();
}

function kpi(valor, titulo, cls) {
  const k = el("div", "kpi " + (cls || ""));
  k.append(el("strong", "", String(valor)), el("span", "muted small", titulo));
  return k;
}

function propuestaCell(p) {
  if (!p) return "";
  const pct = Math.round((p.confianza || 0) * 100);
  return el("span", "tag warn", "pii=" + p.pii + " · fin=" + p.fin_sensible + " (" + pct + " %)");
}

function chipTabla(x) {
  const b = el("button", "ghost chip", x); b.type = "button";
  b.onclick = () => { $("lk-tabla").value = x; verTabla(); };
  return b;
}

function linajeCard(d) {
  const l = d.linaje || {}, desde = l.desde || [], hacia = l.hacia || [];
  if (!desde.length && !hacia.length) return null;
  const it = el("div", "item"), g = el("div", "linaje");
  it.appendChild(el("strong", "", "Linaje"));
  const lado = (titulo, xs, vacio) => {
    const c = el("div", "lin-col"); c.appendChild(el("span", "muted small", titulo));
    for (const x of xs) c.appendChild(chipTabla(x.tabla));
    if (!xs.length) c.appendChild(el("span", "muted small", vacio));
    return c;
  };
  const centro = el("div", "lin-col"); centro.append(el("span", "muted small", "esta tabla"), el("span", "lin-actual", d.tabla));
  g.append(lado("viene de", desde, "sin origen declarado"), el("span", "lin-flecha", "→"), centro,
    el("span", "lin-flecha", "→"), lado("alimenta a", hacia, "ninguna tabla"));
  it.append(g, el("p", "muted small", "Declarado por el equipo de datos (config/linaje.yaml), no detectado de pipelines."));
  return it;
}

const usd = (x) => "US$ " + (x || 0).toLocaleString("es", { minimumFractionDigits: 5, maximumFractionDigits: 5 });
function tamano(b) {
  if (b >= 1048576) return (b / 1048576).toFixed(1) + " MB";
  return b >= 1024 ? (b / 1024).toFixed(1) + " KB" : (b || 0) + " B";
}

function consumoCard(c) {
  if (!c) return null;
  const it = el("div", "item"); it.appendChild(el("strong", "", "Consumo y costo en Athena"));
  if (!c.consultas) { it.appendChild(el("p", "muted", "Todavía no hay consultas medidas. Usa «Ver muestra» o «Probar consulta».")); return it; }
  const ks = el("div", "kpis");
  ks.append(kpi(c.consultas, "consultas desde el " + new Date(c.desde).toLocaleDateString()), kpi(tamano(c.bytes), "escaneados"),
    kpi(usd(c.costo_usd), "costo estimado"));
  it.append(ks, tabla(["Cuándo", "Quién", "Para qué", "Resultado", "Duración", "Escaneado", "Costo"], (c.ultimas || []).map((q) => [
    new Date(q.ts).toLocaleString(), q.usuario || "agente", q.operacion,
    el("span", "tag " + (q.estado === "SUCCEEDED" ? "ok" : "bad"), q.estado === "SUCCEEDED" ? "correcta" : "fallida"),
    (q.ms / 1000).toFixed(1) + " s", tamano(q.bytes), usd(q.costo_usd)])),
    el("p", "muted small", "Consultas hechas desde esta app. Estimado a US$ 5 por TB, con el mínimo de 10 MB que cobra Athena por consulta."));
  return it;
}

function historialCard(h) {
  if (!h || !h.length) return null;
  const it = el("div", "item"); it.appendChild(el("strong", "", "Historial de gobierno"));
  it.appendChild(tabla(["Cuándo", "Quién", "Qué pasó"], h.map((e) => [new Date(e.ts).toLocaleString(), e.quien, e.texto])));
  return it;
}

async function verMuestra() {
  const box = $("lk-resultado"), t = $("lk-tabla").value, btn = $("lk-perfil");
  if (!t) return;
  btn.disabled = true;
  box.replaceChildren(el("p", "muted", "Leyendo la tabla en Athena…"));
  try {
    const p = await api("/api/lakehouse/perfil", { method: "POST", body: { tabla: t } });
    if ($("lk-tabla").value !== t) return;
    await verTabla();  // refresca el consumo con las consultas recien hechas
    if ($("lk-tabla").value !== t) return;
    const it = el("div", "item"); it.appendChild(el("strong", "", "Muestra enmascarada de " + t));
    const ks = el("div", "kpis");
    ks.append(kpi((p.filas || 0).toLocaleString("es"), "filas"));
    if (p.archivos) ks.append(kpi(p.archivos, "archivos Parquet"));
    if (p.datos_en) ks.append(kpi(new Date(p.datos_en).toLocaleDateString(), "última carga de datos"));
    const cs = p.columnas || [];
    it.append(ks, tabla(cs, (p.muestra || []).map((f) => cs.map((c) => f[c]))),
      el("p", "muted small", "Solo se ve la forma del dato: 9 es un dígito, A o a es una letra. Las columnas sensibles van como ***."));
    box.replaceChildren(it);
  } catch (e) { if ($("lk-tabla").value === t) box.replaceChildren(el("p", "error", e.message)); }
  finally { btn.disabled = false; }
}

let fichaSeq = 0;  // si el usuario cambia de tabla mientras carga, solo se pinta la ultima pedida
async function verTabla() {
  const box = $("lk-detalle"), t = $("lk-tabla").value, seq = ++fichaSeq;
  $("lk-resultado").replaceChildren();
  if (!t) return;
  box.replaceChildren(el("p", "muted", "Leyendo Glue y Lake Formation…"));
  try {
    const d = await api("/api/lakehouse/ficha/" + encodeURIComponent(t));
    if (seq !== fichaSeq) return;
    const g = d.gobierno || {}, accesos = d.accesos || [], uso = d.uso || {}, rel = d.relacionadas || {};

    const ficha = el("div", "item");
    ficha.appendChild(el("strong", "", d.tabla));
    if (d.descripcion) ficha.appendChild(el("p", "", d.descripcion));
    ficha.appendChild(el("p", "muted small", "capa=" + d.capa + " · dominio=" + d.dominio + " · pais=" + d.pais + " · owner=" + d.owner +
      (d.actualizada_en ? " · definición actualizada en Glue: " + new Date(d.actualizada_en).toLocaleString() : "")));
    const ks = el("div", "kpis");
    ks.append(
      kpi(g.columnas || 0, "columnas"),
      kpi(g.sensibles || 0, "sensibles (PII o financieras)"),
      kpi(g.al_dia ? "Sí" : g.propuestas_abiertas || 0, g.al_dia ? "etiquetas al día" : "propuestas por revisar", g.al_dia ? "ok" : "warn"),
      kpi(accesos.length, "accesos vigentes"),
      kpi(uso.solicitudes || 0, "solicitudes recibidas"));
    ficha.appendChild(ks);
    for (const a of d.alertas || []) ficha.appendChild(el("p", "alerta " + (a.nivel === "bad" ? "bad" : "warn"), a.texto));

    const cols = el("div", "item");
    cols.appendChild(el("strong", "", "Columnas y LF-Tags"));
    cols.appendChild(tabla(["Columna", "Tipo", "PII", "Financiero", "Propuesta del agente", "Descripción"],
      (d.columnas || []).map((c) => [c.name, c.type, tagCell("pii", c.pii), tagCell("fin_sensible", c.fin_sensible),
        propuestaCell(c.propuesta), c.descripcion || ""])));

    const acc = el("div", "item");
    acc.appendChild(el("strong", "", "Quién tiene acceso"));
    acc.appendChild(accesos.length
      ? tabla(["Usuario", "País", "Columnas excluidas", "Vence"], accesos.map((a) => [a.usuario, a.filtro_pais || "todos",
          (a.columnas_excluidas || []).join(", ") || "ninguna", a.expira_en ? new Date(a.expira_en).toLocaleDateString() : ""]))
      : el("p", "muted", "Nadie tiene un acceso vigente otorgado por el agente."));
    const estados = Object.entries(uso.por_estado || {});
    if (estados.length) acc.appendChild(el("p", "muted small", "Solicitudes: " + estados.map(([k, n]) => k + " " + n).join(" · ")));

    const partes = [ficha, linajeCard(d), cols, acc, consumoCard(d.consumo), historialCard(d.historial)].filter(Boolean);
    if (Object.keys(rel).length) {
      const r = el("div", "item");
      r.appendChild(el("strong", "", "Otras tablas del dominio " + d.dominio));
      for (const capa of ["bronze", "silver", "gold"]) {
        if (!rel[capa]) continue;
        const fila = el("div", "rel"); fila.appendChild(el("span", "muted small", capa));
        for (const x of rel[capa]) {
          fila.appendChild(chipTabla(x));
        }
        r.appendChild(fila);
      }
      partes.push(r);
    }
    box.replaceChildren(...partes);
  } catch (e) { if (seq === fichaSeq) box.replaceChildren(el("p", "error", e.message)); }
}

// Lleva al chat con la tabla escrita; no envia: el proposito lo pone la persona.
function solicitarAcceso() {
  const t = $("lk-tabla").value, inp = $("chat-input");
  if (!t) return;
  switchTab("chat");
  inp.value = "Necesito acceso a " + t + " para ";
  inp.focus();
  inp.setSelectionRange(inp.value.length, inp.value.length);
}

async function probarConsulta() {
  const box = $("lk-resultado"), t = $("lk-tabla").value, btn = $("lk-probar");
  btn.disabled = true;
  box.replaceChildren(el("p", "muted", "Ejecutando en Athena con el rol persona-" + state.persona.id + "…"));
  try {
    const r = await api("/api/lakehouse/probar", { method: "POST", body: { tabla: t } });
    const it = el("div", "item lk-result " + (r.permitido ? "allowed" : "denied"));
    it.appendChild(el("strong", "", r.permitido ? "Permitido por Lake Formation" : "Denegado por Lake Formation"));
    const sql = el("code", "sql"); sql.textContent = r.consulta + "\n-- rol IAM: " + r.rol + "  ·  workgroup: wg_governance"; it.appendChild(sql);
    if (!r.permitido) {
      it.appendChild(el("p", "", r.error || "Sin permisos"));
      it.appendChild(el("p", "muted small", "Pide el acceso en el Chat; cuando el owner apruebe, vuelve a probar: la misma consulta devolverá solo las filas y columnas del grant."));
    } else {
      it.appendChild(el("p", "muted small", "Países visibles: " + (r.paises_visibles || []).join(", ") +
        " · columnas visibles: " + (r.columnas_visibles || []).length + " · filas: " + (r.filas_muestra || 0) +
        " · valores PII/financieros enmascarados (***)"));
      const cols = r.columnas_visibles || [];
      it.appendChild(tabla(cols, (r.muestra || []).map((row) => cols.map((c) => row[c]))));
    }
    box.replaceChildren(it);
  } catch (e) { box.replaceChildren(el("p", "error", e.message)); }
  finally { btn.disabled = false; }
}

async function loadPermisos() {
  const box = $("lk-permisos"); box.replaceChildren(el("p", "muted", "Leyendo data cell filters…"));
  try {
    const d = await api("/api/lakehouse/mis-permisos");
    const ps = d.permisos || [];
    if (!ps.length) { box.replaceChildren(el("p", "muted", "Sin accesos vigentes en Lake Formation.")); return; }
    box.replaceChildren(tabla(["Tabla", "Filtro de filas", "Columnas excluidas", "Vence", "Solicitud"],
      ps.map((p) => [p.tabla, p.filtro || "todas las filas", (p.columnas_excluidas || []).join(", ") || "ninguna",
        p.expira_en ? new Date(p.expira_en).toLocaleDateString() : "", p.id_solicitud || ""])));
  } catch (e) { box.replaceChildren(el("p", "error", e.message)); }
}

$("lk-ver").addEventListener("click", verTabla);
$("lk-tabla").addEventListener("change", verTabla);
$("lk-probar").addEventListener("click", probarConsulta);
$("lk-perfil").addEventListener("click", verMuestra);
$("lk-solicitar").addEventListener("click", solicitarAcceso);
$("lk-permisos-refresh").addEventListener("click", loadPermisos);
$("tickets-estado").addEventListener("change", loadTickets);

boot().catch(() => showLogin());
