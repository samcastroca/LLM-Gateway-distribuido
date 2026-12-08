# infra/nginx

Responsable: @samcastroca. `nginx.conf`: única entrada del host al gateway (`localhost:8080`,
`GATEWAY_PORT`), con round robin entre `gateway-1` y `gateway-2` (issue #14). Imagen fijada en
`nginx:1.29.8-alpine`.

Las instancias no guardan estado: el presupuesto, las reservas y los registros viven en YugabyteDB,
así que cualquier petición puede ir a cualquiera y la reserva atómica impide el sobregasto aunque
dos instancias atiendan al mismo equipo a la vez.

## Comportamiento

| Situación | Qué hace Nginx |
|---|---|
| Ambas instancias sanas | alterna: `gateway-1`, `gateway-2`, `gateway-1`... |
| No puede conectar con una (apagada) | pasa la petición a la otra (`proxy_next_upstream error timeout`) y deja fuera a la caída 5 s (`max_fails=1 fail_timeout=5s`) |
| La instancia vuelve, quizá con otra IP | `resolve` + `resolver 127.0.0.11` (DNS de Docker) siguen la IP sin reiniciar Nginx |
| Un POST ya enviado a una instancia falla a medias | **no** se repite en la otra (no se activa `non_idempotent`): repetirlo podría cobrar dos veces. El cliente recibe el error y decide |
| Petición lenta (reintentos de la base, #13, y cadena de proveedores, #16) | espera hasta `proxy_read_timeout 240s`: el peor caso es reserva (60 s) + Gemini (30 s) + Ollama (60 s) + cierre (60 s) = 210 s |

`/nginx-health` responde 200 solo con Nginx vivo; es el healthcheck de Compose y no depende de la
base. `/health` en cambio llega a una instancia y dice si ella y la base están bien.

## Ver el reparto

```bash
for i in 1 2 3 4; do curl -s -D - -o /dev/null localhost:8080/health | grep -i x-gateway-instance; done
docker stop gateway-1   # todo pasa a gateway-2 sin errores
docker start gateway-1  # vuelve el reparto
```

Tras cambiar `nginx.conf`: `docker compose restart nginx` (o `docker exec nginx nginx -s reload`).
`docker exec nginx nginx -t` valida la sintaxis.
