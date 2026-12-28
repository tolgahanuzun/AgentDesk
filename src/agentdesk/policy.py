"""Project authority is evaluated from the database on each request."""
from .models import CredentialAccess, Membership, Project

Role = Membership.Role
OPERATORS = (Role.OPERATOR, Role.ADMIN)


def projects(user, minimum=Role.VIEWER):
    if not user.is_active:
        return Project.objects.none()
    if user.is_superuser:
        return Project.objects.all()
    roles = Role.values[Role.values.index(minimum):]
    return Project.objects.filter(memberships__user=user, memberships__role__in=roles)


def can(user, project, minimum):
    return projects(user, minimum).filter(pk=project).exists()


def credentials(user):
    return user.is_active and (user.is_superuser or (
        CredentialAccess.objects.filter(user=user).exists() and projects(user, Role.OPERATOR).exists()))


def capabilities(role):
    return dict(role=role, can_review=role != Role.VIEWER, can_operate=role in OPERATORS,
                can_admin=role == Role.ADMIN)
