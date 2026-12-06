"""Piezas de la API comunes a todas las apps.

Misma interfaz que `core.api` de apps-hub (para portar vistas sin reescribirlas), pero el propietario es el `sub`
de OIDC (`owner_sub`) en vez de una FK al usuario compartido.
"""

from rest_framework import mixins, serializers, viewsets
from rest_framework.exceptions import PermissionDenied

from .pagination import StandardPagination  # noqa: F401 — se reexporta


def _resolve(obj, dotted_path):
    for part in dotted_path.split("__"):
        if obj is None:
            return None
        obj = getattr(obj, part)
    return obj


class UserScopedViewSet(viewsets.ModelViewSet):
    """ModelViewSet filtrado y escrito siempre para el usuario de la petición.

    owner_lookup: ruta desde el modelo hasta el `sub` del propietario (p. ej. "owner_sub", "vehicle__owner_sub").
    owner_field: campo que se fija al crear; `None` cuando el propietario llega a través de un padre que ya manda
        el cliente (ver `OwnedParentSerializer`).
    owner_resolver: callable(request) -> valor de `owner_field` (por defecto, `request.user.sub`).
    """

    owner_lookup = "owner_sub"
    owner_field = "owner_sub"
    owner_resolver = None

    def get_queryset(self):
        return super().get_queryset().filter(**{self.owner_lookup: self.request.user.sub})

    def _owner_value(self):
        if self.owner_resolver:
            return self.owner_resolver(self.request)
        return self.request.user.sub

    def perform_create(self, serializer):
        if self.owner_field is None:
            serializer.save()
        else:
            serializer.save(**{self.owner_field: self._owner_value()})


OwnerScopedViewSet = UserScopedViewSet


class ReadOnlyCatalogViewSet(viewsets.ReadOnlyModelViewSet):
    """Catálogos compartidos de solo lectura (sin propietario)."""


class SharedCatalogViewSet(viewsets.ModelViewSet):
    """Catálogo compartido y editable por cualquier usuario autenticado (sin propietario)."""


class SingletonProfileViewSet(mixins.RetrieveModelMixin, mixins.UpdateModelMixin, viewsets.GenericViewSet):
    """El perfil local del usuario como recurso único (sin pk en la URL), creado la primera vez."""

    def get_object(self):
        obj = self.request.user.profile
        self.check_object_permissions(self.request, obj)
        return obj


class OwnedParentSerializer(serializers.ModelSerializer):
    """Para modelos anidados sin propietario propio: el padre del payload (p. ej. `vehicle`) tiene que ser del
    usuario, para que nadie cuelgue registros de un recurso ajeno.

    owner_parent_field: campo FK al padre en este serializer.
    owner_parent_lookup: ruta desde el padre hasta el `sub` (por defecto "owner_sub").
    """

    owner_parent_field = None
    owner_parent_lookup = "owner_sub"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        field_name = self.owner_parent_field
        request = self.context.get("request")
        if field_name and request is not None and field_name in self.fields:
            related_model = self.Meta.model._meta.get_field(field_name).related_model
            self.fields[field_name].queryset = related_model.objects.filter(
                **{self.owner_parent_lookup: request.user.sub}
            )

    def validate(self, attrs):
        attrs = super().validate(attrs)
        field = self.owner_parent_field
        if field:
            parent = attrs.get(field) or getattr(self.instance, field, None)
            if parent is not None and _resolve(parent, self.owner_parent_lookup) != self.context["request"].user.sub:
                raise PermissionDenied("No puedes usar un recurso que no es tuyo.")
        return attrs
