"""Idempotent database seed for Tarnfield underwriting triage v1.

Seeds Appetite Guide v1.0 and 27 Tarnfield team members matching the brief:
- 9 Underwriting Assistants (ASSISTANT)
- 14 Underwriters (UNDERWRITER, in rotation pool)
- 1 Senior Underwriter (SENIOR_UNDERWRITER, in rotation pool)
- 1 Chief Underwriting Officer (CUO, in rotation pool)
- 1 Compliance Lead (COMPLIANCE, read-only)
- 1 Operations Admin (ADMIN)

Names and titles are kept strictly separate (`full_name` holds only the person's name),
and emails use the clean `@tarnfield.com` domain (`firstname.lastname@tarnfield.com`).
Never stores passwords in tracked files.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.constants import DEFAULT_APPETITE_GUIDE_V1_RULES, UserRole
from app.models import AppUser, AppetiteGuide

# Legacy email -> new email mapping so existing rows migrate in-place without duplicates.
LEGACY_EMAIL_MAP: dict[str, str] = {
    "maya.assistant@tarnfield.example": "maya.patel@tarnfield.com",
    "jordan.uw@tarnfield.example": "jordan.brooks@tarnfield.com",
    "priya.uw@tarnfield.example": "priya.nair@tarnfield.com",
    "alex.senior@tarnfield.example": "alex.morales@tarnfield.com",
    "elena.cuo@tarnfield.example": "elena.vance@tarnfield.com",
    "sam.compliance@tarnfield.example": "sam.chen@tarnfield.com",
    "dana.admin@tarnfield.example": "dana.whitfield@tarnfield.com",
}

LEGACY_FULL_NAMES: dict[str, str] = {
    "Maya Patel (Underwriting Assistant)": "Maya Patel",
    "Jordan Brooks (Underwriter)": "Jordan Brooks",
    "Priya Nair (Underwriter)": "Priya Nair",
    "Alex Morales (Senior Underwriter)": "Alex Morales",
    "Elena Vance (CUO)": "Elena Vance",
    "Sam Chen (Compliance Lead)": "Sam Chen",
    "Dana Whitfield (Admin / Ops)": "Dana Whitfield",
}

SEED_USERS: list[dict[str, object]] = [
    # --- 9 Underwriting Assistants ---
    {"email": "maya.patel@tarnfield.com", "full_name": "Maya Patel", "role": UserRole.ASSISTANT.value, "in_round_robin_pool": False},
    {"email": "noah.bennett@tarnfield.com", "full_name": "Noah Bennett", "role": UserRole.ASSISTANT.value, "in_round_robin_pool": False},
    {"email": "chloe.martinez@tarnfield.com", "full_name": "Chloe Martinez", "role": UserRole.ASSISTANT.value, "in_round_robin_pool": False},
    {"email": "liam.foster@tarnfield.com", "full_name": "Liam Foster", "role": UserRole.ASSISTANT.value, "in_round_robin_pool": False},
    {"email": "ananya.rao@tarnfield.com", "full_name": "Ananya Rao", "role": UserRole.ASSISTANT.value, "in_round_robin_pool": False},
    {"email": "ethan.parker@tarnfield.com", "full_name": "Ethan Parker", "role": UserRole.ASSISTANT.value, "in_round_robin_pool": False},
    {"email": "grace.kim@tarnfield.com", "full_name": "Grace Kim", "role": UserRole.ASSISTANT.value, "in_round_robin_pool": False},
    {"email": "lucas.park@tarnfield.com", "full_name": "Lucas Park", "role": UserRole.ASSISTANT.value, "in_round_robin_pool": False},
    {"email": "zoe.carter@tarnfield.com", "full_name": "Zoe Carter", "role": UserRole.ASSISTANT.value, "in_round_robin_pool": False},
    # --- 14 Underwriters (in rotation pool) ---
    {"email": "jordan.brooks@tarnfield.com", "full_name": "Jordan Brooks", "role": UserRole.UNDERWRITER.value, "in_round_robin_pool": True},
    {"email": "priya.nair@tarnfield.com", "full_name": "Priya Nair", "role": UserRole.UNDERWRITER.value, "in_round_robin_pool": True},
    {"email": "david.morgan@tarnfield.com", "full_name": "David Morgan", "role": UserRole.UNDERWRITER.value, "in_round_robin_pool": True},
    {"email": "rachel.reed@tarnfield.com", "full_name": "Rachel Reed", "role": UserRole.UNDERWRITER.value, "in_round_robin_pool": True},
    {"email": "omar.hassan@tarnfield.com", "full_name": "Omar Hassan", "role": UserRole.UNDERWRITER.value, "in_round_robin_pool": True},
    {"email": "claire.hughes@tarnfield.com", "full_name": "Claire Hughes", "role": UserRole.UNDERWRITER.value, "in_round_robin_pool": True},
    {"email": "ryan.cooper@tarnfield.com", "full_name": "Ryan Cooper", "role": UserRole.UNDERWRITER.value, "in_round_robin_pool": True},
    {"email": "meera.iyer@tarnfield.com", "full_name": "Meera Iyer", "role": UserRole.UNDERWRITER.value, "in_round_robin_pool": True},
    {"email": "daniel.ortiz@tarnfield.com", "full_name": "Daniel Ortiz", "role": UserRole.UNDERWRITER.value, "in_round_robin_pool": True},
    {"email": "sophia.ward@tarnfield.com", "full_name": "Sophia Ward", "role": UserRole.UNDERWRITER.value, "in_round_robin_pool": True},
    {"email": "kevin.nguyen@tarnfield.com", "full_name": "Kevin Nguyen", "role": UserRole.UNDERWRITER.value, "in_round_robin_pool": True},
    {"email": "natalie.price@tarnfield.com", "full_name": "Natalie Price", "role": UserRole.UNDERWRITER.value, "in_round_robin_pool": True},
    {"email": "arjun.mehta@tarnfield.com", "full_name": "Arjun Mehta", "role": UserRole.UNDERWRITER.value, "in_round_robin_pool": True},
    {"email": "hannah.bell@tarnfield.com", "full_name": "Hannah Bell", "role": UserRole.UNDERWRITER.value, "in_round_robin_pool": True},
    # --- Senior Underwriter, CUO, Compliance, Operations Admin ---
    {"email": "alex.morales@tarnfield.com", "full_name": "Alex Morales", "role": UserRole.SENIOR_UNDERWRITER.value, "in_round_robin_pool": True},
    {"email": "elena.vance@tarnfield.com", "full_name": "Elena Vance", "role": UserRole.CUO.value, "in_round_robin_pool": True},
    {"email": "sam.chen@tarnfield.com", "full_name": "Sam Chen", "role": UserRole.COMPLIANCE.value, "in_round_robin_pool": False},
    {"email": "dana.whitfield@tarnfield.com", "full_name": "Dana Whitfield", "role": UserRole.ADMIN.value, "in_round_robin_pool": False},
]


def seed_initial_data(db: Session) -> None:
    """Idempotently seed Appetite Guide v1.0 and Tarnfield team roster."""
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

    # Upgrade any legacy @tarnfield.example emails in-place without creating duplicates.
    reverse_legacy = {new: old for old, new in LEGACY_EMAIL_MAP.items()}
    for entry in SEED_USERS:
        new_email = str(entry["email"])
        existing = db.execute(
            select(AppUser).where(AppUser.email == new_email)
        ).scalar_one_or_none()
        if existing is None:
            legacy_candidates = [new_email.replace("@tarnfield.com", "@tarnfield.example")]
            if new_email in reverse_legacy:
                legacy_candidates.insert(0, reverse_legacy[new_email])
            for old_email in legacy_candidates:
                old_row = db.execute(
                    select(AppUser).where(AppUser.email == old_email)
                ).scalar_one_or_none()
                if old_row is not None:
                    old_row.email = new_email
                    existing = old_row
                    break

        if existing is None:
            db.add(
                AppUser(
                    email=new_email,
                    full_name=str(entry["full_name"]),
                    role=str(entry["role"]),
                    is_active=True,
                    in_round_robin_pool=bool(entry["in_round_robin_pool"]),
                )
            )
        elif existing.full_name in LEGACY_FULL_NAMES:
            existing.full_name = LEGACY_FULL_NAMES[existing.full_name]
    db.commit()
