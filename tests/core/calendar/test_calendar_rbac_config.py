"""Real RBAC defaults: the shipped permissions config must grant calendar access.

No RBAC manager is mocked here; this exercises config_assets/permissions.json
through the canonical manager that the service uses in production.
"""

from uuid import uuid4

from ai_karen_engine.auth.models import UserData
from ai_karen_engine.auth.rbac_middleware import Permission, get_rbac_manager


def _user(*roles: str) -> UserData:
    return UserData(
        user_id=str(uuid4()), tenant_id=str(uuid4()),
        roles=list(roles), is_active=True,
    )


def test_standard_user_receives_calendar_permissions_from_shipped_config():
    manager = get_rbac_manager()
    user = _user("user")
    assert manager.has_permission(user, Permission.CALENDAR_READ)
    assert manager.has_permission(user, Permission.CALENDAR_WRITE)


def test_role_without_calendar_grant_is_denied():
    manager = get_rbac_manager()
    assert not manager.has_permission(_user(), Permission.CALENDAR_READ)
    assert not manager.has_permission(_user(), Permission.CALENDAR_WRITE)
