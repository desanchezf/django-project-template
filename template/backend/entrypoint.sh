#!/bin/sh
# Arranque del contenedor: migraciones, estáticos y superusuario local opcional; luego el proceso pedido.
set -eu
if [ "${1:-web}" = "web" ]; then
  python manage.py migrate --noinput
  python manage.py collectstatic --noinput >/dev/null
  python manage.py ensure_admin
  exec gunicorn config.wsgi:application -c gunicorn.conf.py
fi
exec "$@"
