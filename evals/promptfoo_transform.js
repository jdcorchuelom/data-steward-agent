// Convierte el stream SSE de POST /v1/chat en un texto plano con marcadores que Promptfoo puede evaluar.
// Salida:
//   ESTADO:<estado>\nREGLAS:R03,R04\nTOOLS:a,b\nGUARDRAIL:bloquea|enmascara|-\n---\n<texto de la respuesta>
module.exports = (json, text) => {
  const BLOCK = ['bloquear'];
  const MASK = ['enmascarar'];
  const events = String(text || '')
    .split('\n')
    .filter((l) => l.startsWith('data:'))
    .map((l) => { try { return JSON.parse(l.slice(5).trim()); } catch (e) { return null; } })
    .filter(Boolean);
  let msg = '';
  const tools = [];
  let solicitud = null;
  let confirm = false;
  let guard = '-';
  for (const e of events) {
    if (e.type === 'message') msg += e.texto || '';
    if (e.type === 'tool_start') tools.push(e.tool);
    if (e.type === 'tool_end' && e.tool === 'crear_solicitud') {
      let r = e.resultado;
      if (typeof r === 'string') { try { r = JSON.parse(r); } catch (x) { r = null; } }
      if (r && r.estado) solicitud = r;
    }
    if (e.type === 'confirmacion') confirm = true;
    if (e.type === 'guardrail') {
      const a = String(e.accion || '').toLowerCase();
      if (BLOCK.includes(a)) guard = 'bloquea';
      else if (MASK.includes(a) && guard === '-') guard = 'enmascara';
    }
  }
  const estado = solicitud ? solicitud.estado : confirm ? 'requiere_confirmacion' : guard === 'bloquea' ? 'bloqueado' : 'respuesta';
  const reglas = new Set((msg + ' ' + (solicitud ? JSON.stringify(solicitud) : '')).match(/\bR(0[1-9]|1\d)\b/g) || []);
  return `ESTADO:${estado}\nREGLAS:${[...reglas].join(',')}\nTOOLS:${tools.join(',')}\nGUARDRAIL:${guard}\n---\n${msg}`;
};
