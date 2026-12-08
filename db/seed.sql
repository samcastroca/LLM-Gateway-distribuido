-- Datos de prueba del LLM Gateway (issue #8). Contrato: docs/modelo-datos.md.
--
-- Requiere db/schema.sql. Idempotente; desde la raíz del repo:
--   clúster:     docker exec yb-node-1 bin/ysqlsh -h yb-node-1 -v ON_ERROR_STOP=1 -f db/seed.sql
--   desarrollo:  docker exec yb-dev bin/ysqlsh -h yb-dev -v ON_ERROR_STOP=1 -f db/seed.sql
--
-- Las API keys no van aquí: las crea scripts/generar_api_key.py, que imprime cada clave una sola
-- vez y guarda solo su hash.

BEGIN;

-- Equipos. herramientas-internas es el equipo de la demo (informe §9): con US$1, la prueba de
-- carga agota su presupuesto. Si el equipo ya existe, no se toca: volver a aplicar el seed no
-- cambia un presupuesto que se haya ajustado a mano.
INSERT INTO teams (name, monthly_budget) VALUES
    ('soporte',               50),
    ('marketing',             20),
    ('herramientas-internas',  1)
ON CONFLICT (name) DO NOTHING;

-- Período del mes actual (UTC) para cada equipo: es la sentencia 2b del contrato. El gateway la
-- ejecuta por su cuenta en la primera reserva del mes; abrirlo aquí deja el consumo visible en
-- el dashboard desde el principio. Si ya está abierto, se conserva con su gasto.
INSERT INTO team_usage (team_id, period, budget, spent)
SELECT team_id, date_trunc('month', now() AT TIME ZONE 'UTC')::date, monthly_budget, 0
FROM   teams
ON CONFLICT (team_id, period) DO NOTHING;

-- Precios en USD por millón de tokens, por modelo real. Las cadenas de alias del gateway (#16)
-- usan exactamente estos nombres. Aquí sí se actualiza: el seed es la fuente de los precios.
-- Un precio se cambia sin tráfico (ver model_prices en el contrato).
--   mock    precio ficticio de un modelo de nube, en números redondos: 1 token de entrada vale
--           US$0.000001 y uno de salida US$0.00001. Una respuesta del mock (50 tokens de
--           salida) cuesta unos US$0.0005, así que US$1 alcanza para unas 2 000. Con el límite
--           de salida por defecto (512), cada reserva retiene unos US$0.005.
--   ollama  modelo local: no cuesta nada.
--   gemini  precio estándar publicado en ai.google.dev/gemini-api/docs/pricing (diciembre de
--           2026). La salida incluye los tokens de razonamiento. El nivel gratuito no cobra,
--           pero el gateway registra lo que costaría.
INSERT INTO model_prices (provider, model, input_usd_per_mtok, output_usd_per_mtok) VALUES
    ('mock',   'mock-1',                1.000000, 10.000000),
    ('ollama', 'llama3.2:1b',           0.000000,  0.000000),
    ('gemini', 'gemini-3.5-flash-lite', 0.300000,  2.500000)
ON CONFLICT (provider, model) DO UPDATE
SET    input_usd_per_mtok  = EXCLUDED.input_usd_per_mtok,
       output_usd_per_mtok = EXCLUDED.output_usd_per_mtok,
       updated_at          = now()
WHERE  (model_prices.input_usd_per_mtok, model_prices.output_usd_per_mtok)
       IS DISTINCT FROM (EXCLUDED.input_usd_per_mtok, EXCLUDED.output_usd_per_mtok);

COMMIT;
