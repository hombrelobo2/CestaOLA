#!/usr/bin/env bash
# Pasa una instalación de CestaOLA con systemd (install.sh) a Docker en la MISMA máquina,
# usando los mismos datos (/var/lib/cestaola) y el mismo puerto (8000): el NPM no cambia.
# Vuelta atrás: docker compose down && systemctl enable --now cestaola cestaola-copia.timer
set -euo pipefail
cd "$(dirname "$0")/.."
ENV_VIEJO=/etc/cestaola/cestaola.env
[ "$(id -u)" -eq 0 ] || { echo "Ejecuta como root"; exit 1; }
command -v docker >/dev/null || { echo "Instala Docker primero: curl -fsSL https://get.docker.com | sh"; exit 1; }
[ -f "$ENV_VIEJO" ] || { echo "No encuentro $ENV_VIEJO: ¿está instalada con systemd?"; exit 1; }

if [ ! -f .env ]; then
  echo "==> Creando .env a partir de $ENV_VIEJO"
  {
    echo "PUERTO=8000"
    echo "DATOS=/var/lib/cestaola"
    echo "PUID=$(id -u cestaola)"
    echo "PGID=$(id -g cestaola)"
    echo "TZ=Europe/Madrid"
    echo "CESTAOLA_COPIA_HORA=03:00"
    grep -E '^CESTAOLA_(ADMIN_PASSWORD|SECRET_KEY|BASE_URL|COOKIE_SECURE)=' "$ENV_VIEJO"
  } > .env
  chmod 600 .env
fi

echo "==> Copia de seguridad antes de migrar"
bash deploy/copia.sh || true

echo "==> Parando el servicio de systemd"
systemctl disable --now cestaola cestaola-copia.timer 2>/dev/null || true

echo "==> Construyendo y arrancando en Docker"
export GIT_COMMIT="$(git rev-parse --short HEAD)"
docker compose up -d --build
sleep 5
if docker compose exec -T web python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/', timeout=5)"; then
  echo
  echo "  ✅ CestaOLA ya funciona en Docker en el puerto 8000 con los mismos datos."
  echo "     Para actualizar a partir de ahora: bash deploy/docker-actualizar.sh"
else
  echo "  ⚠ No responde. Mira: docker compose logs web"
  echo "    Para volver a systemd: docker compose down && systemctl enable --now cestaola cestaola-copia.timer"
  exit 1
fi
