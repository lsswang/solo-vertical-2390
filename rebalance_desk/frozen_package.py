"""Alternative route A: freeze the committed aggregation into a sealed package.

The delivery chooses route B (per-item invalidation container, see
:mod:`rebalance_desk.public_archive`).  This module shows the other permitted
route is also implementable: once a version is delivered to readers, its
aggregation scope and totals are frozen into a self-describing package whose
hash covers every included specimen; later changes can only be issued as a new
frozen package plus a change note, never by mutating the sealed one.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from .artifacts import write_json
from .public_archive import (
    ArchiveManifest,
    canonical_json,
    sha256_text,
)


@dataclass(frozen=True)
class FrozenPackage:
    package_id: str
    frozen_from_version: str
    aggregation_scope: tuple[str, ...]
    specimen_hashes: dict[str, str]
    totals: dict[str, str]
    change_note: str
    package_sha256: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "package_id": self.package_id,
            "frozen_from_version": self.frozen_from_version,
            "aggregation_scope": list(self.aggregation_scope),
            "specimen_hashes": dict(self.specimen_hashes),
            "totals": dict(self.totals),
            "change_note": self.change_note,
            "package_sha256": self.package_sha256,
        }


def freeze_manifest(
    manifest: ArchiveManifest,
    specimens: Mapping[str, Any],
    *,
    package_id: str,
    change_note: str,
) -> FrozenPackage:
    """Seal exactly the scope committed in one delivered manifest."""
    specimen_hashes = {
        specimen_id: specimens[specimen_id].content_sha256
        for specimen_id in manifest.included_specimen_ids
    }
    body = {
        "package_id": package_id,
        "frozen_from_version": manifest.version,
        "aggregation_scope": sorted(manifest.included_specimen_ids),
        "specimen_hashes": specimen_hashes,
        "totals": manifest.retained_totals["published_version_totals"],
        "change_note": change_note,
        "manifest_sha256": manifest.manifest_sha256,
    }
    return FrozenPackage(
        package_id=package_id,
        frozen_from_version=manifest.version,
        aggregation_scope=tuple(sorted(manifest.included_specimen_ids)),
        specimen_hashes=specimen_hashes,
        totals=dict(manifest.retained_totals["published_version_totals"]),
        change_note=change_note,
        package_sha256=sha256_text(canonical_json(body)),
    )


def verify_frozen_package(package: FrozenPackage, specimens: Mapping[str, Any]) -> bool:
    """A sealed package is valid only while every specimen hash still matches."""
    for specimen_id, expected_hash in package.specimen_hashes.items():
        if specimens[specimen_id].content_sha256 != expected_hash:
            return False
    return True


def write_frozen_package(path: str, package: FrozenPackage) -> str:
    write_json(path, package.as_dict())
    return package.package_sha256
