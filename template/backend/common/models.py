from django.db import models


class AbstractProfile(models.Model):
    """Perfil local de un usuario del hub. El usuario es el `sub` del token OIDC; no hay usuario compartido."""

    sub = models.CharField("sub (OIDC)", max_length=255, unique=True)
    email = models.EmailField("email", blank=True)
    name = models.CharField("nombre", max_length=255, blank=True)
    username = models.CharField("usuario", max_length=150, blank=True)
    created_at = models.DateTimeField("alta", auto_now_add=True)
    last_seen_at = models.DateTimeField("última visita", null=True, blank=True)

    class Meta:
        abstract = True

    def __str__(self):
        return self.name or self.username or self.email or self.sub


class OwnedModel(models.Model):
    """Fila que pertenece a un usuario: en lugar de una FK a un usuario compartido, el `sub` de OIDC."""

    owner_sub = models.CharField("propietario (sub)", max_length=255, db_index=True)

    class Meta:
        abstract = True
