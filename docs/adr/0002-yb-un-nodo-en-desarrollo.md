# 0002 · Un nodo de YugabyteDB en desarrollo en lugar de PostgreSQL

**Estado:** aceptada

## Contexto
El informe (§12, etapa 1) propone que el gateway arranque contra un PostgreSQL local mientras el
clúster se monta. Pero el esquema usa sintaxis propia de YSQL (`PRIMARY KEY (id HASH)`,
`SPLIT INTO n TABLETS`) que PostgreSQL rechaza, lo que obligaría a mantener dos dialectos.

## Decisión
En desarrollo, el gateway usa un único nodo de YugabyteDB (servicio `yb-dev` en el perfil `dev`
de Compose). Mismo dialecto y mismo `db/schema.sql` que el clúster.

## Consecuencias
- Un solo esquema; lo que pasa en desarrollo pasa en el clúster.
- Un contenedor algo más pesado que PostgreSQL en la máquina de desarrollo.
- Las pruebas de tolerancia a fallos siguen requiriendo el clúster de 3 nodos.
