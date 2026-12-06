"""Login del admin (Jazzmin) con OIDC: un usuario de Django por `sub`, staff si pertenece a OIDC_ADMIN_GROUP."""

from django.conf import settings
from mozilla_django_oidc.auth import OIDCAuthenticationBackend


class AdminOIDCBackend(OIDCAuthenticationBackend):
    def _is_admin(self, claims) -> bool:
        return settings.OIDC_ADMIN_GROUP in (claims.get("groups") or [])

    def filter_users_by_claims(self, claims):
        sub = claims.get("sub")
        return self.UserModel.objects.filter(username=sub) if sub else self.UserModel.objects.none()

    def verify_claims(self, claims):
        return super().verify_claims(claims) and self._is_admin(claims)

    def create_user(self, claims):
        user = self.UserModel.objects.create_user(username=claims["sub"], email=claims.get("email", ""))
        return self.update_user(user, claims)

    def update_user(self, user, claims):
        user.email = claims.get("email", "")
        user.first_name = claims.get("name", "")[:150]
        user.is_staff = user.is_superuser = self._is_admin(claims)
        user.save()
        return user
