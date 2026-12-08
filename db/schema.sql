-- Esquema del LLM Gateway (issue #7). Contrato: docs/modelo-datos.md.
--
-- Idempotente: se puede aplicar las veces que haga falta. Desde la raíz del repo:
--   clúster:     docker exec yb-node-1 bin/ysqlsh -h yb-node-1 -v ON_ERROR_STOP=1 -f db/schema.sql
--   desarrollo:  docker exec yb-dev bin/ysqlsh -h yb-dev -v ON_ERROR_STOP=1 -f db/schema.sql
--
-- Fragmentación horizontal: toda PK declara HASH, y cada tabla fija su número de tablets. Sin
-- SPLIT, el clúster crea 1 tablet por tabla (ysql_num_tablets=1) y solo lo divide al crecer.
--   - Tablas chicas: 3 tablets, uno por nodo (en team_usage reparte las filas calientes de
--     equipos distintos entre los nodos).
--   - request_logs y request_payloads: 6 tablets, dos por nodo. Si cae un nodo, sus dos
--     líderes se reparten uno a cada sobreviviente y la carga queda pareja.
-- Fragmentación vertical: request_payloads (textos) separada de request_logs (metadatos),
-- con el mismo request_id como clave.

CREATE TABLE IF NOT EXISTS teams (
    team_id        UUID           NOT NULL DEFAULT gen_random_uuid(),
    name           TEXT           NOT NULL,
    monthly_budget NUMERIC(20,12) NOT NULL,
    created_at     TIMESTAMPTZ    NOT NULL DEFAULT now(),
    CONSTRAINT teams_pkey      PRIMARY KEY (team_id HASH),
    CONSTRAINT teams_name_key  UNIQUE (name),
    CONSTRAINT teams_budget_ck CHECK (monthly_budget >= 0)
) SPLIT INTO 3 TABLETS;

CREATE TABLE IF NOT EXISTS api_keys (
    key_hash   TEXT        NOT NULL,
    team_id    UUID        NOT NULL,
    key_prefix TEXT        NOT NULL,
    status     TEXT        NOT NULL DEFAULT 'active',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at TIMESTAMPTZ,
    CONSTRAINT api_keys_pkey       PRIMARY KEY (key_hash HASH),
    CONSTRAINT api_keys_team_fk    FOREIGN KEY (team_id) REFERENCES teams (team_id),
    CONSTRAINT api_keys_hash_ck    CHECK (key_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT api_keys_status_ck  CHECK (status IN ('active', 'revoked')),
    CONSTRAINT api_keys_revoked_ck CHECK ((status = 'revoked') = (revoked_at IS NOT NULL))
) SPLIT INTO 3 TABLETS;

CREATE TABLE IF NOT EXISTS team_usage (
    team_id UUID           NOT NULL,
    period  DATE           NOT NULL,
    budget  NUMERIC(20,12) NOT NULL,
    spent   NUMERIC(20,12) NOT NULL DEFAULT 0,
    CONSTRAINT team_usage_pkey      PRIMARY KEY (team_id HASH, period ASC),
    CONSTRAINT team_usage_team_fk   FOREIGN KEY (team_id) REFERENCES teams (team_id),
    CONSTRAINT team_usage_period_ck CHECK (EXTRACT(DAY FROM period) = 1),
    CONSTRAINT team_usage_budget_ck CHECK (budget >= 0),
    CONSTRAINT team_usage_spent_ck  CHECK (spent >= 0)
) SPLIT INTO 3 TABLETS;

CREATE TABLE IF NOT EXISTS model_prices (
    provider            TEXT          NOT NULL,
    model               TEXT          NOT NULL,
    input_usd_per_mtok  NUMERIC(12,6) NOT NULL,
    output_usd_per_mtok NUMERIC(12,6) NOT NULL,
    updated_at          TIMESTAMPTZ   NOT NULL DEFAULT now(),
    CONSTRAINT model_prices_pkey      PRIMARY KEY ((provider, model) HASH),
    CONSTRAINT model_prices_input_ck  CHECK (input_usd_per_mtok >= 0),
    CONSTRAINT model_prices_output_ck CHECK (output_usd_per_mtok >= 0)
) SPLIT INTO 3 TABLETS;

-- Sin claves foráneas en request_logs ni request_payloads: cada INSERT bloquearía (FOR KEY SHARE)
-- la fila del equipo y sumaría un tablet a la transacción. Ver «Decisiones» en el contrato.
CREATE TABLE IF NOT EXISTS request_logs (
    request_id        UUID           NOT NULL,
    team_id           UUID           NOT NULL,
    period            DATE           NOT NULL,
    model_alias       TEXT           NOT NULL,
    status            TEXT           NOT NULL,
    provider          TEXT,
    model             TEXT,
    prompt_tokens     INTEGER        NOT NULL DEFAULT 0,
    completion_tokens INTEGER        NOT NULL DEFAULT 0,
    estimated_cost    NUMERIC(20,12) NOT NULL,
    cost              NUMERIC(20,12) NOT NULL DEFAULT 0,
    attempts          SMALLINT       NOT NULL DEFAULT 0,
    latency_ms        INTEGER,
    error             TEXT,
    created_at        TIMESTAMPTZ    NOT NULL DEFAULT now(),
    CONSTRAINT request_logs_pkey       PRIMARY KEY (request_id HASH),
    CONSTRAINT request_logs_status_ck  CHECK (status IN ('reserved', 'success', 'provider_error', 'rejected_budget')),
    CONSTRAINT request_logs_success_ck CHECK (status <> 'success' OR (provider IS NOT NULL AND model IS NOT NULL)),
    CONSTRAINT request_logs_cost_ck    CHECK (status = 'success' OR cost = 0),
    CONSTRAINT request_logs_amounts_ck CHECK (estimated_cost >= 0 AND cost >= 0
                                              AND prompt_tokens >= 0 AND completion_tokens >= 0
                                              AND attempts >= 0 AND (latency_ms IS NULL OR latency_ms >= 0))
) SPLIT INTO 6 TABLETS;

-- Series de tiempo del dashboard (#15): peticiones por minuto, latencia y errores de la última
-- hora, de todos los equipos o de uno. Rango ordenado por fecha (no HASH, que no sirve para
-- rangos), y con las columnas que leen esas consultas, para resolverlas solo con el índice.
CREATE INDEX IF NOT EXISTS request_logs_created_at_idx
    ON request_logs (created_at DESC)
    INCLUDE (team_id, status, provider, latency_ms, cost);

CREATE TABLE IF NOT EXISTS request_payloads (
    request_id UUID  NOT NULL,
    messages   JSONB NOT NULL,
    response   TEXT  NOT NULL,
    CONSTRAINT request_payloads_pkey PRIMARY KEY (request_id HASH)
) SPLIT INTO 6 TABLETS;

-- Caché de respuestas (#24, opcional; apagada salvo CACHE_TTL_S > 0, ADR 0005). La clave es el
-- SHA-256 de la petición normalizada (alias, mensajes y parámetros): lectura puntual por PK. El
-- gateway sigue sin estado: la caché vive aquí, compartida por todas las instancias.
CREATE TABLE IF NOT EXISTS response_cache (
    cache_key         TEXT        NOT NULL,
    model_alias       TEXT        NOT NULL,
    provider          TEXT        NOT NULL,
    model             TEXT        NOT NULL,
    response          TEXT        NOT NULL,
    finish_reason     TEXT        NOT NULL,
    prompt_tokens     INTEGER     NOT NULL,
    completion_tokens INTEGER     NOT NULL,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at        TIMESTAMPTZ NOT NULL,
    CONSTRAINT response_cache_pkey      PRIMARY KEY (cache_key HASH),
    CONSTRAINT response_cache_key_ck    CHECK (cache_key ~ '^[0-9a-f]{64}$'),
    CONSTRAINT response_cache_finish_ck CHECK (finish_reason IN ('stop', 'length')),
    CONSTRAINT response_cache_tokens_ck CHECK (prompt_tokens >= 0 AND completion_tokens >= 0)
) SPLIT INTO 3 TABLETS;
