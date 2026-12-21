# django-project-template

Plantilla [copier](https://copier.readthedocs.io) del backend de las apps del hub (Django 5.2, DRF, Jazzmin).
Junto con [frontend-template](https://github.com/desanchezf/frontend-template) genera una app que cumple el contrato
del hub.

```sh
# En la raíz del repo de la app (genera backend/, docker-compose.yml, hub.yaml, .env.example y el CI del backend)
copier copy --trust gh:desanchezf/django-project-template .
copier copy --trust gh:desanchezf/frontend-template .
# Más adelante, para traer cambios de las plantillas:
copier update -a .copier-answers.backend.yml
copier update -a .copier-answers.frontend.yml
```

Se aplica en la raíz del repo (no en `backend/`) porque GitHub solo lee los workflows de `.github/` en la raíz.

## Variables

| Variable | Para qué |
|---|---|
| `app_name` | nombre kebab-case (repo, imagen, base de datos) |
| `app_title`, `app_description`, `icon` | admin y `hub.yaml` |
| `app_module` | paquete Python del dominio (por defecto `app_name` con `_`) |
| `theme`, `theme_mode` | paleta del design system y modo (admin y `hub.yaml`) |
| `use_celery` | añade worker y beat de Celery |
| `with_apps_hub_import` | añade `manage.py import_from_apps_hub` e `import_data` (migración de datos de apps-hub; `DUMPS`, `MEDIA_DIRS` y `SPEC` en `<app>/apps_hub_import.py`) |
| `backend_port`, `frontend_port` | puertos en el host en modo standalone |

## Contrato del hub que cumple lo generado

- Configuración 100 % por entorno, con `.env.example` documentado.
- `GET /health`: base de datos y Redis (si hay `REDIS_URL`), 503 si alguna falla; y Ollama, que sale `error` si no
  responde pero no tumba la app.
  `GET /health/live` para el healthcheck del contenedor.
- `GET /metrics` en formato Prometheus (django-prometheus y métricas de LLM).
- Logs JSON a stdout (Django, Gunicorn y Celery), con `request_id` y `user_sub`.
- Login OIDC (Authentik): la API valida el JWT con el JWKS del emisor; el usuario es el `sub` y cada app guarda su
  `Profile` local. El admin entra con un cliente OIDC confidencial (grupo `hub-admins`) o con usuario local.
- Login local (`AUTH_MODE=local`, el de por defecto en standalone): usuario y contraseña de Django en
  `POST /api/auth/login/`, que devuelve un token con los mismos claims que el de OIDC (`common/local_auth.py`). Los
  usuarios se crean con `manage.py ensure_user <usuario> --password … [--superuser] [--sub <sub>]` (orq: `./orq
  users`); `--sub` los enlaza con el perfil que ya tiene sus datos.
- LLM: puerto `LLMPort` y adaptador `OllamaAdapter` (Ollama nativo del host). La app `assistant` gestiona modelos,
  prompts y el registro de uso (métricas y conversación cifrada con `ASSISTANT_LOG_SECRET_KEY`); pestaña «Uso» en el
  Asistente del frontend.
- `hub.yaml` con nombre, descripción, icono y tema.
- `docker-compose.yml` con el perfil `standalone` (Postgres y Redis propios); sin él, la app usa la red `hub` de platform.
- Copia de seguridad propia en la carpeta data-backup (`common/backup.py`, montada en `/data-backup`): `pg_dump` y
  ficheros, cifrados con age y en partes de 20 MB; se conservan las 2 últimas. Diaria a las 4:00 (`DATA_BACKUP_CRON`),
  desde `/admin/backup/` o con `manage.py backup_to_data_backup`. Variables `DATA_BACKUP_*`, documentadas en el módulo.

## Desarrollo de la plantilla

```sh
copier copy --trust --defaults -d app_name=prueba -d use_celery=true -d with_apps_hub_import=true . /tmp/prueba
cd /tmp/prueba/backend && uv sync && DATABASE_URL=postgres://... uv run pytest
```

Las dependencias tienen un lockfile (`template/backend/uv.lock.jinja`): al cambiar `pyproject.toml.jinja`, genera
una app, ejecuta `uv lock` y copia el `uv.lock` resultante (con `name = "{{ app_name }}"`).
