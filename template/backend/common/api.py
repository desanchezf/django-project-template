"""Piezas de la API comunes a todas las apps (tomadas de core.api de apps-hub, con `owner_sub` en vez de `user`)."""

from rest_framework import mixins, serializers, viewsets

from .pagination import StandardPagination  # noqa: F401 — se reexporta


class OwnerScopedViewSet(viewsets.ModelViewSet):
    """CRUD de los objetos del usuario: filtra por `owner_sub` y lo fija al crear.

    `owner_field` permite filtrar por el propietario de un padre (p. ej. "vehicle__owner_sub")."""

    owner_field = "owner_sub"

    def get_queryset(self):
        return super().get_queryset().filter(**{self.owner_field: self.request.user.sub})

    def perform_create(self, serializer):
        if self.owner_field == "owner_sub":
            serializer.save(owner_sub=self.request.user.sub)
        else:
            serializer.save()


class SharedCatalogViewSet(viewsets.ModelViewSet):
    """Catálogo compartido entre usuarios (sin propietario)."""


class ReadOnlyCatalogViewSet(viewsets.ReadOnlyModelViewSet):
    """Catálogo de solo lectura."""


class SingletonProfileViewSet(mixins.RetrieveModelMixin, mixins.UpdateModelMixin, viewsets.GenericViewSet):
    """El perfil del usuario como recurso único (/profile/me/)."""

    def get_object(self):
        return self.request.user.profile


class OwnedParentSerializer(serializers.ModelSerializer):
    """Serializer cuyo padre (`parent_field`) tiene que ser del usuario de la petición."""

    parent_field: str = ""
    parent_owner_path: str = "owner_sub"

    def validate(self, attrs):
        attrs = super().validate(attrs)
        parent = attrs.get(self.parent_field) if self.parent_field else None
        if parent is not None:
            owner = parent
            for part in self.parent_owner_path.split("__"):
                owner = getattr(owner, part)
            if owner != self.context["request"].user.sub:
                raise serializers.ValidationError({self.parent_field: "No existe."})
        return attrs
