#!/bin/sh
# Ayudante de actualización de Sparrow, fuera del contenedor.
# Uso: actualizar.sh vigilar   (bucle que recoge data/actualizar.solicitud)
#      actualizar.sh aplicar <sha>
# Sin credenciales: descarga el tarball público del repo, construye la imagen
# con REVISION=<sha>, respalda la BD, guarda la imagen actual como vuelta
# atrás, recrea con compose y restaura si la salud no responde.
set -eu
BASE="${SPARROW_BASE:-/volume1/docker/sparrow}"
DOCKER="${DOCKER:-/usr/local/bin/docker}"
COMPOSE="$DOCKER compose"
cd "$BASE"

aplicar() {
  # Un solo aplicar a la vez, venga del botón o de un despliegue manual:
  # dos a la vez se pisan compose.yaml y la vuelta atrás.
  exec 8>"$BASE/.actualizar-aplicar.lock"
  flock 8
  sha="$1"
  corto=$(echo "$sha" | cut -c1-7)
  imagen_nueva="sparrow:$corto"
  imagen_actual=$($DOCKER inspect sparrow --format '{{.Config.Image}}')
  echo "[actualizar] $imagen_actual -> $imagen_nueva ($sha)"
  # Respaldo BD antes de tocar nada.
  $DOCKER exec -u postgres sparrow pg_dump -h /run/postgresql sparrow > "data/backup-antes-actualizar-$(date +%Y%m%d-%H%M%S).sql"
  # Vuelta atrás etiquetada.
  $DOCKER tag "$imagen_actual" sparrow:vuelta-atras
  # Código público de ese commit exacto.
  tmp=$(mktemp -d)
  curl -fsSL "https://codeload.github.com/kr0n7/sparrow/tar.gz/$sha" | tar -xz -C "$tmp" --strip-components=1
  $DOCKER build --build-arg REVISION="$sha" --build-arg VERSION="$sha" -t "$imagen_nueva" "$tmp"
  rm -rf "$tmp"
  cp compose.yaml "compose.yaml.bak-actualizar-$(date +%Y%m%d-%H%M%S)"
  sed -i "s|image: .*|image: $imagen_nueva|" compose.yaml
  $COMPOSE up -d sparrow
  # Salud: hasta 3 minutos.
  i=0
  while [ $i -lt 36 ]; do
    if $DOCKER exec sparrow python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/v1/sistema/salud', timeout=4)" 2>/dev/null; then
      echo "[actualizar] ok, salud responde con $imagen_nueva"
      return 0
    fi
    i=$((i+1)); sleep 5
  done
  echo "[actualizar] salud no responde; restaurando $imagen_actual" >&2
  sed -i "s|image: .*|image: $imagen_actual|" compose.yaml
  $COMPOSE up -d sparrow
  return 1
}

case "${1:-}" in
  aplicar) aplicar "$2" ;;
  vigilar)
    # Instancia única con flock: el lanzador periódico puede llamarlo cada
    # pocos minutos y los duplicados salen en el acto. Sin esto se
    # acumulan vigilantes que compiten por la misma solicitud.
    exec 9>"$BASE/.actualizar-vigilar.lock"
    flock -n 9 || exit 0
    while true; do
      if [ -f data/actualizar.solicitud ]; then
        sha=$(tr -d ' \n' < data/actualizar.solicitud)
        rm -f data/actualizar.solicitud
        case "$sha" in
          *[!0-9a-f]*|'') echo "[actualizar] solicitud incoherente, ignorada" >> data/actualizar.log ;;
          *) aplicar "$sha" >> data/actualizar.log 2>&1 || echo "[actualizar] fallo, vuelta atrás aplicada" >> data/actualizar.log ;;
        esac
      fi
      sleep 10
    done ;;
  *) echo "uso: $0 vigilar|aplicar <sha>" >&2; exit 2 ;;
esac
