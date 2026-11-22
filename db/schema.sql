-- Neon Postgres: estado del Data Steward Agent.
CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE IF NOT EXISTS solicitudes (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    usuario             text        NOT NULL,
    tablas              jsonb       NOT NULL,            -- ["silver_credito.cuentas_tarjeta"]
    filtro_pais         text,                            -- 'PA' o NULL
    columnas_excluidas  jsonb       NOT NULL DEFAULT '[]',
    plazo_dias          int         NOT NULL,
    proposito           text,
    estado              text        NOT NULL CHECK (estado IN
                          ('pendiente_owner','aprobada','rechazada','ejecutada','revocada','vencida')),
    regla_citada        text,
    owner               text        NOT NULL,
    aprobado_por        text,
    comentario_owner    text,
    filtro_creado       text,
    creado_en           timestamptz NOT NULL DEFAULT now(),
    decidido_en         timestamptz,
    expira_en           timestamptz,
    trace_id            text
);
CREATE INDEX IF NOT EXISTS ix_solicitudes_owner_estado ON solicitudes (owner, estado);
CREATE INDEX IF NOT EXISTS ix_solicitudes_expira ON solicitudes (estado, expira_en);

CREATE TABLE IF NOT EXISTS propuestas_tags (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tabla           text        NOT NULL,
    columna         text        NOT NULL,
    pii             text        NOT NULL CHECK (pii IN ('no','indirecta','directa')),
    fin_sensible    text        NOT NULL CHECK (fin_sensible IN ('no','confidencial','restringido')),
    confianza       real        NOT NULL,
    justificacion   text        NOT NULL,
    estado          text        NOT NULL CHECK (estado IN ('pendiente_steward','aprobada_steward','rechazada','aplicada')),
    revisado_por    text,
    creado_en       timestamptz NOT NULL DEFAULT now(),
    revisado_en     timestamptz,
    trace_id        text
);

CREATE TABLE IF NOT EXISTS auditoria (
    id              bigserial PRIMARY KEY,
    ts              timestamptz NOT NULL DEFAULT now(),
    trace_id        text,
    usuario         text,
    evento          text        NOT NULL,     -- tool_call, guardrail_block, grant, revoke, ...
    sha256          text,                     -- hash del mensaje o de los argumentos, nunca el texto
    guardrail_layer text,
    detalle         jsonb       NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS historial (
    id          bigserial PRIMARY KEY,
    session_id  text        NOT NULL,
    usuario     text        NOT NULL,
    rol         text        NOT NULL CHECK (rol IN ('user','assistant')),
    contenido   text        NOT NULL,         -- ya enmascarado por PIIMask
    ts          timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_historial_session ON historial (session_id, ts);

CREATE TABLE IF NOT EXISTS feedback (
    id          bigserial PRIMARY KEY,
    trace_id    text        NOT NULL,
    usuario     text        NOT NULL,
    ok          boolean     NOT NULL,
    comentario  text,
    ts          timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS tickets (
    id          text        PRIMARY KEY,
    ts          timestamptz NOT NULL DEFAULT now(),
    usuario     text        NOT NULL,
    equipo      text        NOT NULL,
    resumen     text        NOT NULL,
    estado      text        NOT NULL DEFAULT 'abierto',
    trace_id    text
);
CREATE INDEX IF NOT EXISTS ix_tickets_estado ON tickets (estado, ts);
