#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Prepara la carpeta de datos y arranca la app con el usuario PUID:PGID (no como root).
set -e
DATA="${CESTAOLA_DATA:-/data}"
PUID="${PUID:-1000}"
PGID="${PGID:-1000}"
mkdir -p "$DATA/fotos" "$DATA/tickets" "$DATA/copias"

# Clave de sesiones: si no viene en .env, se crea una y se guarda con los datos
# (si cada arranque inventara otra, se cerrarían las sesiones al reiniciar)
if [ -z "$CESTAOLA_SECRET_KEY" ]; then
  if [ ! -s "$DATA/.secret_key" ]; then
    (umask 077; python -c "import secrets; print(secrets.token_hex(32))" > "$DATA/.secret_key")
  fi
  CESTAOLA_SECRET_KEY="$(cat "$DATA/.secret_key")"
  export CESTAOLA_SECRET_KEY
fi

# Contraseña de admin: si no viene en .env, se crea una y se enseña en el registro
if [ -z "$CESTAOLA_ADMIN_PASSWORD" ]; then
  if [ ! -s "$DATA/.admin_password" ]; then
    (umask 077; python -c "import secrets; print(secrets.token_urlsafe(9))" > "$DATA/.admin_password")
  fi
  CESTAOLA_ADMIN_PASSWORD="$(cat "$DATA/.admin_password")"
  export CESTAOLA_ADMIN_PASSWORD
  echo "CestaOLA: contraseña de admin generada: $CESTAOLA_ADMIN_PASSWORD (ponla en .env como CESTAOLA_ADMIN_PASSWORD para cambiarla)"
fi

if [ "$(id -u)" = "0" ]; then
  # Que los datos sean del usuario que ejecuta la app (solo se recorre todo si el dueño no cuadra)
  if [ "$(stat -c %u "$DATA")" != "$PUID" ]; then
    chown -R "$PUID:$PGID" "$DATA"
  else
    chown "$PUID:$PGID" "$DATA/fotos" "$DATA/tickets" "$DATA/copias" "$DATA"/.secret_key "$DATA"/.admin_password 2>/dev/null || true
  fi
  export HOME=/tmp   # gunicorn guarda su socket de control en $HOME
  exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups "$@"
fi
exec "$@"
