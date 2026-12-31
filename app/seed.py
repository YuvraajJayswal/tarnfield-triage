"""Idempotent database seed for Tarnfield underwriting triage v1.

Seeds Appetite Guide v1.0 and 7 fictional Tarnfield users covering all 6 roles
(2 standard Underwriters so round-robin assignment is demonstrable).
Never stores passwords in tracked files.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.constants import DEFAULT_APPETITE_GUIDE_V1_RULES, UserRole
from app.models import AppUser, AppetiteGuide

SEED_USERS: list[dict[str, object]] = [
    {
        "email": "maya.assistant@tarnfield.example",
        "full_name": "Maya Patel (Underwriting Assistant)",
        "role": UserRole.ASSISTANT.value,
        "in_round_robin_pool": False,
    },
    {
        "email": "jordan.uw@tarnfield.example",
        "full_name": "Jordan Brooks (Underwriter)",
        "role": UserRole.UNDERWRITER.value,
        "in_round_robin_pool": True,
    },
    {
        "email": "priya.uw@tarnfield.example",
        "full_name": "Priya Nair (Underwriter)",
        "role": UserRole.UNDERWRITER.value,
        "in_round_robin_pool": True,
    },
    {
        "email": "alex.senior@tarnfield.example",
        "full_name": "Alex Morales (Senior Underwriter)",
        "role": UserRole.SENIOR_UNDERWRITER.value,
        "in_round_robin_pool": True,
    },
    {
        "email": "elena.cuo@tarnfield.example",
        "full_name": "Elena Vance (CUO)",
        "role": UserRole.CUO.value,
        "in_round_robin_pool": True,
    },
    {
        "email": "sam.compliance@tarnfield.example",
        "full_name": "Sam Chen (Compliance Lead)",
        "role": UserRole.COMPLIANCE.value,
        "in_round_robin_pool": False,
    },
    {
        "email": "dana.admin@tarnfield.example",
        "full_name": "Dana Whitfield (Admin / Ops)",
        "role": UserRole.ADMIN.value,
        "in_round_robin_pool": False,
    },
]


def seed_initial_data(db: Session) -> None:
    """Idempotently seed Appetite Guide v1.0 and fictional role accounts."""
    guide = db.execute(
        select(AppetiteGuide).where(AppetiteGuide.version == "v1.0")
    ).scalar_one_or_none()
    if guide is None:
        any_active = db.execute(
            select(AppetiteGuide).where(AppetiteGuide.is_active.is_(True))
        ).scalar_one_or_none()
        db.add(
            AppetiteGuide(
                version="v1.0",
                name="Tarnfield Property & GL Appetite Guide v1.0",
                is_active=(any_active is None),
                rules_json=DEFAULT_APPETITE_GUIDE_V1_RULES,
            )
        )

    for entry in SEED_USERS:
        existing = db.execute(
            select(AppUser).where(AppUser.email == str(entry["email"]))
        ).scalar_one_or_none()
        if existing is None:
            db.add(
                AppUser(
                    email=str(entry["email"]),
                    full_name=str(entry["full_name"]),
                    role=str(entry["role"]),
                    is_active=True,
                    in_round_robin_pool=bool(entry["in_round_robin_pool"]),
                )
            )
    db.commit()
