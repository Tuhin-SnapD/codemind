"""Authentication, organization/repository RBAC, and audit logging."""

import base64
import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy import Select, or_, select
from sqlalchemy.orm import Session

from codemind.config import get_settings
from codemind.db import get_db
from codemind.models import (
    AuditEvent,
    Organization,
    OrganizationMembership,
    Repository,
    RepositoryPermission,
    User,
)

Role = Literal["viewer", "contributor", "admin"]
ROLE_LEVEL: dict[str, int] = {"viewer": 1, "contributor": 2, "admin": 3}


@dataclass(frozen=True)
class AuthContext:
    user: User
    org_roles: dict[str, str]
    is_dev_bypass: bool
    request_id: str | None = None


def _b64url_decode(segment: str) -> bytes:
    padding = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + padding)


def verify_hs256_jwt(token: str, secret: str, *, issuer: str = "", audience: str = "") -> dict:
    """Verify an HS256 JWT using constant-time HMAC comparison."""
    parts = token.split(".")
    if len(parts) != 3:
        raise HTTPException(status_code=401, detail="Invalid bearer token format")
    header_b64, payload_b64, sig_b64 = parts
    try:
        header = json.loads(_b64url_decode(header_b64))
        payload = json.loads(_b64url_decode(payload_b64))
        provided_sig = _b64url_decode(sig_b64)
    except Exception as exc:
        raise HTTPException(status_code=401, detail="Malformed bearer token") from exc
    if header.get("alg") != "HS256":
        raise HTTPException(status_code=401, detail="Unsupported token algorithm")
    expected_sig = hmac.new(
        secret.encode("utf-8"),
        f"{header_b64}.{payload_b64}".encode("ascii"),
        hashlib.sha256,
    ).digest()
    if not hmac.compare_digest(provided_sig, expected_sig):
        raise HTTPException(status_code=401, detail="Invalid token signature")
    now_ts = int(datetime.now(UTC).timestamp())
    exp = payload.get("exp")
    if exp is not None and int(exp) < now_ts:
        raise HTTPException(status_code=401, detail="Token has expired")
    if issuer and payload.get("iss") != issuer:
        raise HTTPException(status_code=401, detail="Invalid token issuer")
    if audience:
        aud = payload.get("aud")
        valid_aud = aud == audience or (isinstance(aud, list) and audience in aud)
        if not valid_aud:
            raise HTTPException(status_code=401, detail="Invalid token audience")
    if not payload.get("sub"):
        raise HTTPException(status_code=401, detail="Token subject is missing")
    return payload


def _ensure_local_dev_identity(db: Session) -> tuple[User, Organization]:
    dirty = False
    user = db.scalar(select(User).where(User.issuer_subject == "local-dev"))
    if user is None:
        user = User(
            issuer_subject="local-dev",
            email="dev@codemind.local",
            display_name="Local Developer",
            status="active",
        )
        db.add(user)
        db.flush()
        dirty = True
    org = db.scalar(select(Organization).where(Organization.slug == "local-default"))
    if org is None:
        org = Organization(slug="local-default", name="Local Workspace")
        db.add(org)
        db.flush()
        dirty = True
    membership = db.scalar(
        select(OrganizationMembership).where(
            OrganizationMembership.organization_id == org.id,
            OrganizationMembership.user_id == user.id,
        )
    )
    if membership is None:
        db.add(
            OrganizationMembership(
                organization_id=org.id,
                user_id=user.id,
                role="admin",
            )
        )
        dirty = True
    if dirty:
        db.commit()
    return user, org


def get_auth_context(
    request: Request,
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> AuthContext:
    settings = get_settings()
    request_id = request.headers.get("X-Request-ID")

    if authorization:
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise HTTPException(status_code=401, detail="Authorization must use Bearer token")
        if not settings.jwt_hs256_secret:
            raise HTTPException(status_code=401, detail="JWT verification secret is not configured")
        claims = verify_hs256_jwt(
            token,
            settings.jwt_hs256_secret,
            issuer=settings.jwt_issuer,
            audience=settings.jwt_audience,
        )
        subject = str(claims["sub"])
        user = db.scalar(select(User).where(User.issuer_subject == subject))
        if user is None:
            user = User(
                issuer_subject=subject,
                email=claims.get("email"),
                display_name=claims.get("name") or subject,
                status="active",
            )
            db.add(user)
            db.commit()
            db.refresh(user)
        if user.status != "active":
            raise HTTPException(status_code=403, detail="User account is disabled")
        memberships = db.scalars(
            select(OrganizationMembership).where(OrganizationMembership.user_id == user.id)
        ).all()
        return AuthContext(
            user=user,
            org_roles={m.organization_id: m.role for m in memberships},
            is_dev_bypass=False,
            request_id=request_id,
        )

    if settings.auth_mode == "oidc":
        raise HTTPException(status_code=401, detail="Authentication required")

    user, org = _ensure_local_dev_identity(db)
    memberships = db.scalars(
        select(OrganizationMembership).where(OrganizationMembership.user_id == user.id)
    ).all()
    return AuthContext(
        user=user,
        org_roles={m.organization_id: m.role for m in memberships} or {org.id: "admin"},
        is_dev_bypass=True,
        request_id=request_id,
    )


def record_audit_event(
    db: Session,
    *,
    action: str,
    resource_type: str,
    resource_id: str | None = None,
    outcome: str = "succeeded",
    auth: AuthContext | None = None,
    organization_id: str | None = None,
    repository_id: str | None = None,
    commit_hash: str | None = None,
    metadata: dict | None = None,
) -> AuditEvent:
    event = AuditEvent(
        organization_id=organization_id,
        repository_id=repository_id,
        actor_id=auth.user.issuer_subject if auth else "system",
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        commit_hash=commit_hash,
        request_id=auth.request_id if auth else None,
        outcome=outcome,
        metadata_json=json.dumps(metadata or {}, sort_keys=True),
    )
    db.add(event)
    return event


def effective_repository_role(db: Session, auth: AuthContext, repo: Repository) -> str | None:
    if auth.is_dev_bypass and repo.organization_id is None:
        return "admin"

    best_role: str | None = None
    best_level = 0

    if repo.organization_id and repo.organization_id in auth.org_roles:
        role = auth.org_roles[repo.organization_id]
        if ROLE_LEVEL.get(role, 0) > best_level:
            best_role = role
            best_level = ROLE_LEVEL[role]

    perms = db.scalars(
        select(RepositoryPermission).where(RepositoryPermission.repository_id == repo.id)
    ).all()
    for perm in perms:
        applies = (perm.principal_type == "user" and perm.principal_id == auth.user.id) or (
            perm.principal_type == "organization" and perm.principal_id in auth.org_roles
        )
        if applies and ROLE_LEVEL.get(perm.role, 0) > best_level:
            best_role = perm.role
            best_level = ROLE_LEVEL[perm.role]

    return best_role


def require_repository_role(
    db: Session, auth: AuthContext, repository_id: str, min_role: Role = "viewer"
) -> Repository:
    repo = db.get(Repository, repository_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found")
    role = effective_repository_role(db, auth, repo)
    if role is None or ROLE_LEVEL.get(role, 0) < ROLE_LEVEL[min_role]:
        record_audit_event(
            db,
            action="authorization.denied",
            resource_type="repository",
            resource_id=repository_id,
            outcome="denied",
            auth=auth,
            organization_id=repo.organization_id,
            repository_id=repository_id,
            metadata={"required_role": min_role, "actual_role": role},
        )
        db.commit()
        raise HTTPException(status_code=403, detail="Insufficient repository permissions")
    return repo


def require_org_role(
    db: Session, auth: AuthContext, organization_id: str, min_role: Role = "viewer"
) -> Organization:
    org = db.get(Organization, organization_id)
    if org is None:
        raise HTTPException(status_code=404, detail="Organization not found")
    role = auth.org_roles.get(organization_id)
    if role is None or ROLE_LEVEL.get(role, 0) < ROLE_LEVEL[min_role]:
        record_audit_event(
            db,
            action="authorization.denied",
            resource_type="organization",
            resource_id=organization_id,
            outcome="denied",
            auth=auth,
            organization_id=organization_id,
            metadata={"required_role": min_role, "actual_role": role},
        )
        db.commit()
        raise HTTPException(status_code=403, detail="Insufficient organization permissions")
    return org


def visible_repositories_statement(auth: AuthContext) -> Select[tuple[Repository]]:
    user_perm_repo_ids = select(RepositoryPermission.repository_id).where(
        RepositoryPermission.principal_type == "user",
        RepositoryPermission.principal_id == auth.user.id,
    )
    org_ids = list(auth.org_roles.keys())
    org_perm_repo_ids = select(RepositoryPermission.repository_id).where(
        RepositoryPermission.principal_type == "organization",
        RepositoryPermission.principal_id.in_(org_ids) if org_ids else False,
    )
    filters = [
        Repository.id.in_(user_perm_repo_ids),
        Repository.id.in_(org_perm_repo_ids),
    ]
    if org_ids:
        filters.append(Repository.organization_id.in_(org_ids))
    if auth.is_dev_bypass:
        filters.append(Repository.organization_id.is_(None))
    return select(Repository).where(or_(*filters)).order_by(Repository.created_at.desc())
