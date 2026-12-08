# Cómo contribuir

## Orden de trabajo

El trabajo avanza por los milestones `Etapa 0` a `Etapa 6`. Dentro de una etapa, los dos frentes
trabajan en paralelo; un issue con `Depende de #n` no se empieza hasta que `#n` esté fusionado.
La Etapa 0 (contratos) bloquea todo lo demás: los dos frentes se integran contra
[`docs/modelo-datos.md`](docs/modelo-datos.md) y [`docs/contrato-api.md`](docs/contrato-api.md).

## Flujo de Git

1. Asignarse el issue y moverlo a progreso (comentar «empiezo» basta).
2. Rama desde `main` actualizado: `tipo/<n-issue>-slug`, con `tipo` ∈ `feat`, `fix`, `docs`,
   `test`, `chore`, `refactor`. Ejemplo: `feat/7-esquema`.
3. Commits con [Conventional Commits](https://www.conventionalcommits.org/es/) en español:
   `feat(gateway): reserva atómica del presupuesto`. Ámbitos: `db`, `infra`, `gateway`,
   `dashboard`, `loadtest`, `scripts`, `docs`. Sin `Co-Authored-By`.
4. PR a `main` con la plantilla completa y `Closes #n`, pidiendo revisión al otro integrante.
   Se fusiona con **squash** con el CI en verde. GitHub no exige aprobación: si el PR se
   fusiona antes de que el otro lo revise, la revisión se hace después en el mismo PR.
5. Borrar la rama al fusionar.

## Revisión

Revisar es parte del entregable: la sustentación evalúa que ambos dominen el sistema completo.
El revisor:

- ejecuta los comandos de evidencia del PR o, si no puede, lee su salida;
- comprueba cada criterio de aceptación del issue, uno por uno;
- pregunta en el PR lo que no podría explicar en la sustentación, y aprueba cuando puede.

## Definición de Hecho

Un issue está hecho cuando:

- [ ] Cada criterio de aceptación está marcado y su evidencia (comando + salida, captura o test)
      está en el PR.
- [ ] Hay tests para la lógica nueva del gateway (`uv run pytest` en verde) y `ruff` pasa.
- [ ] `docker compose up` sigue levantando el sistema completo.
- [ ] La documentación afectada está actualizada en el mismo PR (ver «Documentación viva» en
      [`CLAUDE.md`](CLAUDE.md)).
- [ ] No hay secretos en el diff: las claves van en `.env`, que no se versiona.
- [ ] El otro integrante revisó el PR (antes de fusionar o, si no fue posible, después).

## Secretos

`.env` nunca se sube. Toda variable nueva se agrega a `.env.example` con un valor de ejemplo y un
comentario. Las API keys de los equipos se generan con el script del issue #8 y solo su hash
llega a la base.
