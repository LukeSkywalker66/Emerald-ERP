"""Resolución de perfiles OMCI (matriz OLT × ONT) data-driven."""
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from src.models.cpe import OltProvisioningProfile


def resolve_profile(
    db: Session,
    olt_vendor: str,
    olt_model: Optional[str],
    ont_vendor: str,
    ont_model: Optional[str],
) -> Optional[OltProvisioningProfile]:
    """Resuelve el perfil más específico con estado `tested`.

    Orden de precedencia:
    1. match exacto vendor+modelo de OLT y ONT.
    2. match por vendor de OLT + vendor de ONT (modelo NULL).
    3. wildcard por vendor de ONT.
    """
    if not olt_vendor or not ont_vendor:
        return None

    olt_vendor = olt_vendor.strip().lower()
    ont_vendor = ont_vendor.strip().lower()

    candidates = [
        dict(olt_vendor=olt_vendor, olt_model=olt_model, ont_vendor=ont_vendor, ont_model=ont_model),
        dict(olt_vendor=olt_vendor, olt_model=None, ont_vendor=ont_vendor, ont_model=ont_model),
        dict(olt_vendor=olt_vendor, olt_model=None, ont_vendor=ont_vendor, ont_model=None),
        dict(olt_vendor=None, olt_model=None, ont_vendor=ont_vendor, ont_model=ont_model),
    ]

    for cand in candidates:
        query = db.query(OltProvisioningProfile).filter(
            OltProvisioningProfile.status == "tested",
            OltProvisioningProfile.tr069_supported.is_(True),
        )
        if cand["olt_vendor"] is not None:
            query = query.filter(func.lower(OltProvisioningProfile.olt_vendor) == cand["olt_vendor"])
        else:
            query = query.filter(OltProvisioningProfile.olt_vendor.is_(None))
        if cand["olt_model"] is not None:
            query = query.filter(OltProvisioningProfile.olt_model == cand["olt_model"])
        else:
            query = query.filter(OltProvisioningProfile.olt_model.is_(None))
        query = query.filter(func.lower(OltProvisioningProfile.ont_vendor) == ont_vendor)
        if cand["ont_model"] is not None:
            query = query.filter(OltProvisioningProfile.ont_model == cand["ont_model"])
        else:
            query = query.filter(OltProvisioningProfile.ont_model.is_(None))

        profile = query.first()
        if profile:
            return profile

    return None


def unsupported_profile_exists(
    db: Session,
    olt_vendor: str,
    ont_vendor: str,
) -> bool:
    """True si existe un perfil que marca la combinación como no soportada (tr069_supported=false)."""
    profile = (
        db.query(OltProvisioningProfile)
        .filter(
            func.lower(OltProvisioningProfile.olt_vendor) == (olt_vendor or "").strip().lower(),
            func.lower(OltProvisioningProfile.ont_vendor) == (ont_vendor or "").strip().lower(),
            OltProvisioningProfile.tr069_supported.is_(False),
        )
        .first()
    )
    return profile is not None
