#!/bin/sh
# Respaldo diario de una instancia: copia -> cifra con age -> sube con rclone -> avisa al monitor.
# SIN PROBAR contra un destino real (age, rclone y el monitor dependen de decisiones de la empresa; ver PLAN.md).
# Uso (cron o systemd timer en el servidor):
#   AGE_RECIPIENT=age1... RCLONE_REMOTE=b2:respaldos/engram HC_URL=https://hc-ping.com/<uuid> deploy/backup.sh dev
set -eu
instancia="${1:?uso: backup.sh dev|corp}"
: "${AGE_RECIPIENT:?clave pública de age (la privada NO vive en este servidor)}"
: "${RCLONE_REMOTE:?destino de rclone, fuera del servidor}"
fecha="$(date +%F)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
archivo="engram-$instancia-$fecha.tar.gz"
docker compose exec -T "$instancia" python server.py backup --data /data "/tmp/$archivo"
docker compose cp "$instancia:/tmp/$archivo" "$tmp/$archivo"
docker compose exec -T "$instancia" rm -f "/tmp/$archivo"
age -r "$AGE_RECIPIENT" -o "$tmp/$archivo.age" "$tmp/$archivo"
rclone copyto "$tmp/$archivo.age" "$RCLONE_REMOTE/$instancia/$archivo.age"
# retención (propuesta: 7 diarias, 4 semanales, 6 mensuales): se configura en el destino (ciclo de vida del bucket)
[ -z "${HC_URL:-}" ] || curl -fsS --retry 3 "$HC_URL" >/dev/null
