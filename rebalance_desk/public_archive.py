"""Public execution-cost archive with trustee access and per-item invalidation.

Chosen delivery route (the task allowed a frozen package *or* an invalidating
container): **route B — a container that can invalidate items one by one and
re-checks real authorization when material arrives.**

Governance facts modelled here:

* a specimen is publishable only when its contribution consent is active and
  its risk line is marked public; otherwise it stays ``PENDING`` with an
  explicit reason instead of being silently dropped;
* trustee reviewers access specimens through scoped grants bound to resource
  windows; a single grant scope can be revoked without touching the others;
* de-identified synthetic samples can be donated only from specimens that are
  actually contributable;
* every formally delivered version freezes a SHA-256 manifest over the exact
  specimen contents, the effective grants and the predecessor hash.  Later
  fee corrections, withdrawals or scope revocations create a new version; an
  already delivered version is never rewritten, so its retained totals stay
  auditable forever.

Capital inflows (``EXTERNAL_CASH`` / ``EXTERNAL_POSITION``) are not execution
cost and are rejected as specimens; the rejection is recorded in the chained
audit log.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from typing import Any, Mapping

from .artifacts import dumps
from .cost_breakdown import BatchCost
from .model import D, dt


class ConsentStatus(str, Enum):
    CONTRIBUTED = "CONTRIBUTED"
    CONDITIONAL = "CONDITIONAL"
    WITHDRAWN = "WITHDRAWN"


class SpecimenState(str, Enum):
    ELIGIBLE = "ELIGIBLE"
    PENDING = "PENDING"
    INVALIDATED = "INVALIDATED"


class GrantState(str, Enum):
    ACTIVE = "ACTIVE"
    SCOPE_REVOKED = "SCOPE_REVOKED"
    WINDOW_CLOSED = "WINDOW_CLOSED"


class VersionState(str, Enum):
    CURRENT = "CURRENT"
    SUPERSEDED = "SUPERSEDED"
    RETRACTED = "RETRACTED"


def canonical_json(value: Any) -> str:
    """Stable serialization used for content hashing."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class CostSpecimen:
    specimen_id: str
    portfolio_id: str
    revision_of: str | None
    consent: ConsentStatus
    line_public: bool
    synthetic_allowed: bool
    state: SpecimenState
    pending_reason: str
    content_sha256: str
    batch: dict[str, Any]
    registered_at: str
    revalidated_at: str | None = None

    def is_publishable(self) -> bool:
        return (
            self.state == SpecimenState.ELIGIBLE
            and self.consent == ConsentStatus.CONTRIBUTED
            and self.line_public
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "specimen_id": self.specimen_id,
            "portfolio_id": self.portfolio_id,
            "revision_of": self.revision_of,
            "consent": self.consent.value,
            "line_public": self.line_public,
            "synthetic_allowed": self.synthetic_allowed,
            "state": self.state.value,
            "pending_reason": self.pending_reason,
            "content_sha256": self.content_sha256,
            "registered_at": self.registered_at,
            "revalidated_at": self.revalidated_at,
            "batch": self.batch,
        }


@dataclass(frozen=True)
class TrusteeGrant:
    grant_id: str
    trustee_id: str
    resource_window_id: str
    scopes: frozenset[str]
    state: GrantState
    history: tuple[dict[str, Any], ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "grant_id": self.grant_id,
            "trustee_id": self.trustee_id,
            "resource_window_id": self.resource_window_id,
            "scopes": sorted(self.scopes),
            "state": self.state.value,
            "history": list(self.history),
        }


@dataclass(frozen=True)
class SyntheticSample:
    sample_id: str
    derived_from_specimen: str
    portfolio_pseudonym: str
    line_public: bool
    content_sha256: str
    cost_payload: dict[str, Any]
    donated_at: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "sample_id": self.sample_id,
            "derived_from_specimen": self.derived_from_specimen,
            "portfolio_pseudonym": self.portfolio_pseudonym,
            "line_public": self.line_public,
            "content_sha256": self.content_sha256,
            "donated_at": self.donated_at,
            "cost_payload": self.cost_payload,
        }


@dataclass(frozen=True)
class ArchiveManifest:
    version: str
    created_at: str
    state: VersionState
    included_specimen_ids: tuple[str, ...]
    excluded: tuple[dict[str, Any], ...]
    retained_totals: dict[str, Any]
    change_scope: dict[str, Any]
    grants_effective: tuple[dict[str, Any], ...]
    synthetic_sample_ids: tuple[str, ...]
    predecessor_manifest_sha256: str | None
    manifest_sha256: str
    delivery_guarantee: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "created_at": self.created_at,
            "state": self.state.value,
            "included_specimen_ids": list(self.included_specimen_ids),
            "excluded": list(self.excluded),
            "retained_totals": self.retained_totals,
            "change_scope": self.change_scope,
            "grants_effective": list(self.grants_effective),
            "synthetic_sample_ids": list(self.synthetic_sample_ids),
            "predecessor_manifest_sha256": self.predecessor_manifest_sha256,
            "manifest_sha256": self.manifest_sha256,
            "delivery_guarantee": self.delivery_guarantee,
        }


DELIVERY_GUARANTEE = (
    "本版本正式交付读者后，清单 SHA-256 即刻固化；费用更正、贡献撤出或授权撤权"
    "只会产生新版本，已发版本的标本内容、授权快照与保留总计不回写、不删除。"
)


class PublicArchiveError(ValueError):
    pass


class CostArchive:
    """Append-only public cost archive with per-item invalidation."""

    def __init__(self, archive_id: str) -> None:
        self.archive_id = archive_id
        self._specimens: dict[str, CostSpecimen] = {}
        self._grants: dict[str, TrusteeGrant] = {}
        self._windows: dict[str, bool] = {}
        self._synthetic: dict[str, SyntheticSample] = {}
        self._versions: list[ArchiveManifest] = []
        self._audit: list[dict[str, Any]] = []
        self._audit_chain_tip: str | None = None

    # ------------------------------------------------------------------ audit
    def _log(self, at: str, event: str, **details: Any) -> dict[str, Any]:
        entry = {
            "seq": len(self._audit) + 1,
            "at": dt(at).isoformat() if isinstance(at, str) else at.isoformat(),
            "archive_id": self.archive_id,
            "event": event,
            "details": details,
            "prev_hash": self._audit_chain_tip,
        }
        entry["entry_hash"] = sha256_text(canonical_json({k: v for k, v in entry.items() if k != "entry_hash"}))
        self._audit_chain_tip = entry["entry_hash"]
        self._audit.append(entry)
        return entry

    @property
    def audit_log(self) -> tuple[dict[str, Any], ...]:
        return tuple(self._audit)

    def verify_audit_chain(self) -> bool:
        prev = None
        for entry in self._audit:
            if entry["prev_hash"] != prev:
                return False
            payload = {k: v for k, v in entry.items() if k != "entry_hash"}
            if sha256_text(canonical_json(payload)) != entry["entry_hash"]:
                return False
            prev = entry["entry_hash"]
        return True

    # --------------------------------------------------------------- specimens
    @staticmethod
    def content_hash(batch: Mapping[str, Any]) -> str:
        # Fee-sensitive: any corrected fee changes the hash and therefore the
        # frozen manifest of every version that includes the revision.
        return sha256_text(canonical_json(batch))

    def register_specimen(
        self,
        specimen_id: str,
        batch: BatchCost,
        *,
        at: str,
        consent: ConsentStatus,
        line_public: bool,
        revision_of: str | None = None,
        synthetic_allowed: bool = True,
    ) -> CostSpecimen:
        if specimen_id in self._specimens:
            raise PublicArchiveError(f"specimen {specimen_id} already registered")
        if batch.external_cash_excluded != D("0") or batch.external_position_value_excluded != D("0"):
            raise PublicArchiveError(
                "capital inflows must be excluded before a batch enters the public archive"
            )
        batch_dict = batch.as_dict()
        reason = self._pending_reason(consent, line_public)
        state = SpecimenState.ELIGIBLE if not reason else SpecimenState.PENDING
        specimen = CostSpecimen(
            specimen_id=specimen_id,
            portfolio_id=batch.portfolio_id,
            revision_of=revision_of,
            consent=consent,
            line_public=line_public,
            synthetic_allowed=synthetic_allowed,
            state=state,
            pending_reason=reason,
            content_sha256=self.content_hash(batch_dict),
            batch=batch_dict,
            registered_at=dt(at).isoformat(),
        )
        self._specimens[specimen_id] = specimen
        self._log(
            at,
            "SPECIMEN_REGISTERED",
            specimen_id=specimen_id,
            state=state.value,
            consent=consent.value,
            line_public=line_public,
            revision_of=revision_of,
            content_sha256=specimen.content_sha256,
        )
        return specimen

    def note_excluded_capital_flow(self, at: str, amount: Decimal | str, kind: str, note: str) -> None:
        """Record that a capital inflow was refused as a cost specimen."""
        self._log(
            at,
            "CAPITAL_FLOW_REJECTED_AS_COST",
            amount=str(D(amount)),
            kind=kind,
            note=note,
        )

    @staticmethod
    def _pending_reason(consent: ConsentStatus, line_public: bool) -> str:
        reasons = []
        if consent != ConsentStatus.CONTRIBUTED:
            reasons.append(f"consent={consent.value}")
        if not line_public:
            reasons.append("risk line is not public")
        return "; ".join(reasons)

    def withdraw_contribution(self, specimen_id: str, at: str, reason: str) -> CostSpecimen:
        specimen = self._specimens[specimen_id]
        updated = CostSpecimen(
            specimen_id=specimen.specimen_id,
            portfolio_id=specimen.portfolio_id,
            revision_of=specimen.revision_of,
            consent=ConsentStatus.WITHDRAWN,
            line_public=specimen.line_public,
            synthetic_allowed=specimen.synthetic_allowed,
            state=SpecimenState.INVALIDATED,
            pending_reason=f"contribution withdrawn: {reason}",
            content_sha256=specimen.content_sha256,
            batch=specimen.batch,
            registered_at=specimen.registered_at,
            revalidated_at=dt(at).isoformat(),
        )
        self._specimens[specimen_id] = updated
        self._log(at, "CONTRIBUTION_WITHDRAWN", specimen_id=specimen_id, reason=reason)
        return updated

    def restore_specimen(
        self,
        new_specimen_id: str,
        batch: BatchCost,
        *,
        at: str,
        replaced_specimen_id: str,
        consent: ConsentStatus,
        line_public: bool,
    ) -> CostSpecimen:
        """Re-admit an arriving sample after revalidation (route B).

        A corrected batch hashes differently, so a fee correction becomes a
        visible new revision rather than an overwrite of the retained sample.
        """
        old = self._specimens[replaced_specimen_id]
        new_hash = self.content_hash(batch.as_dict())
        fee_changed = new_hash != old.content_sha256
        reason = self._pending_reason(consent, line_public)
        state = SpecimenState.ELIGIBLE if not reason else SpecimenState.PENDING
        restored = CostSpecimen(
            specimen_id=new_specimen_id,
            portfolio_id=batch.portfolio_id,
            revision_of=replaced_specimen_id,
            consent=consent,
            line_public=line_public,
            synthetic_allowed=old.synthetic_allowed,
            state=state,
            pending_reason=reason,
            content_sha256=new_hash,
            batch=batch.as_dict(),
            registered_at=dt(at).isoformat(),
            revalidated_at=dt(at).isoformat(),
        )
        self._specimens[new_specimen_id] = restored
        self._log(
            at,
            "SPECIMEN_REVALIDATED_ON_ARRIVAL",
            new_specimen_id=new_specimen_id,
            replaced_specimen_id=replaced_specimen_id,
            fee_content_changed=fee_changed,
            new_content_sha256=new_hash,
            state=state.value,
            consent=consent.value,
            line_public=line_public,
        )
        return restored

    def revalidate_on_arrival(self, at: str) -> dict[str, list[str]]:
        """Per-item authorization re-check; no batch-level silent rejection."""
        eligible, pending = [], []
        for specimen_id, specimen in self._specimens.items():
            if specimen.state == SpecimenState.INVALIDATED:
                pending.append(specimen_id)
                continue
            reason = self._pending_reason(specimen.consent, specimen.line_public)
            if reason:
                updated = CostSpecimen(
                    specimen_id=specimen.specimen_id,
                    portfolio_id=specimen.portfolio_id,
                    revision_of=specimen.revision_of,
                    consent=specimen.consent,
                    line_public=specimen.line_public,
                    synthetic_allowed=specimen.synthetic_allowed,
                    state=SpecimenState.PENDING,
                    pending_reason=reason,
                    content_sha256=specimen.content_sha256,
                    batch=specimen.batch,
                    registered_at=specimen.registered_at,
                    revalidated_at=dt(at).isoformat(),
                )
                self._specimens[specimen_id] = updated
                pending.append(specimen_id)
            else:
                eligible.append(specimen_id)
        self._log(at, "REVALIDATION_SWEEP", eligible=eligible, pending_or_invalid=pending)
        return {"eligible": eligible, "pending_or_invalid": pending}

    # ----------------------------------------------------------------- grants
    def open_window(self, window_id: str, at: str) -> None:
        self._windows[window_id] = True
        self._log(at, "RESOURCE_WINDOW_OPENED", window_id=window_id)

    def add_grant(
        self,
        grant_id: str,
        trustee_id: str,
        resource_window_id: str,
        scopes: list[str] | tuple[str, ...],
        at: str,
    ) -> TrusteeGrant:
        if resource_window_id not in self._windows:
            raise PublicArchiveError(f"unknown resource window {resource_window_id}")
        unknown = set(scopes) - set(self._specimens)
        if unknown:
            raise PublicArchiveError(f"grant references unknown specimens {sorted(unknown)}")
        grant = TrusteeGrant(
            grant_id=grant_id,
            trustee_id=trustee_id,
            resource_window_id=resource_window_id,
            scopes=frozenset(scopes),
            state=GrantState.ACTIVE,
            history=({"at": dt(at).isoformat(), "event": "GRANT_ISSUED", "scopes": sorted(scopes)},),
        )
        self._grants[grant_id] = grant
        self._log(at, "TRUSTEE_GRANT_ISSUED", grant_id=grant_id, trustee_id=trustee_id,
                  window=resource_window_id, scopes=sorted(scopes))
        return grant

    def transfer_grant_scope(
        self, grant_id: str, old_specimen_id: str, new_specimen_id: str, at: str, reason: str
    ) -> TrusteeGrant:
        """Carry a trustee's comparison access from an invalidated item to its revision."""
        grant = self._grants[grant_id]
        if old_specimen_id not in grant.scopes:
            raise PublicArchiveError(
                f"grant {grant_id} has no scope on {old_specimen_id} to transfer"
            )
        if new_specimen_id not in self._specimens:
            raise PublicArchiveError(f"unknown revision specimen {new_specimen_id}")
        scopes = (grant.scopes - {old_specimen_id}) | {new_specimen_id}
        history = grant.history + (
            {
                "at": dt(at).isoformat(),
                "event": "SCOPE_TRANSFERRED_TO_REVISION",
                "from_specimen": old_specimen_id,
                "to_specimen": new_specimen_id,
                "reason": reason,
            },
        )
        updated = TrusteeGrant(
            grant_id=grant.grant_id,
            trustee_id=grant.trustee_id,
            resource_window_id=grant.resource_window_id,
            scopes=scopes,
            state=grant.state,
            history=history,
        )
        self._grants[grant_id] = updated
        self._log(
            at, "GRANT_SCOPE_TRANSFERRED", grant_id=grant_id,
            from_specimen=old_specimen_id, to_specimen=new_specimen_id, reason=reason,
        )
        return updated

    def revoke_grant_scope(self, grant_id: str, specimen_id: str, at: str, reason: str) -> TrusteeGrant:
        """Revoke exactly one authorization usage scope; other scopes survive."""
        grant = self._grants[grant_id]
        if specimen_id not in grant.scopes:
            raise PublicArchiveError(f"grant {grant_id} has no scope on {specimen_id}")
        remaining = grant.scopes - {specimen_id}
        history = grant.history + (
            {"at": dt(at).isoformat(), "event": "SCOPE_REVOKED", "specimen_id": specimen_id, "reason": reason},
        )
        updated = TrusteeGrant(
            grant_id=grant.grant_id,
            trustee_id=grant.trustee_id,
            resource_window_id=grant.resource_window_id,
            scopes=remaining,
            state=GrantState.SCOPE_REVOKED if remaining else GrantState.WINDOW_CLOSED,
            history=history,
        )
        self._grants[grant_id] = updated
        self._log(at, "GRANT_SCOPE_REVOKED", grant_id=grant_id, specimen_id=specimen_id,
                  remaining_scopes=sorted(remaining), reason=reason)
        return updated

    def close_window(self, window_id: str, at: str, reason: str) -> None:
        self._windows[window_id] = False
        for grant_id, grant in self._grants.items():
            if grant.resource_window_id == window_id and grant.state == GrantState.ACTIVE:
                self._grants[grant_id] = TrusteeGrant(
                    grant_id=grant.grant_id,
                    trustee_id=grant.trustee_id,
                    resource_window_id=window_id,
                    scopes=grant.scopes,
                    state=GrantState.WINDOW_CLOSED,
                    history=grant.history + (
                        {"at": dt(at).isoformat(), "event": "WINDOW_CLOSED", "reason": reason},
                    ),
                )
        self._log(at, "RESOURCE_WINDOW_CLOSED", window_id=window_id, reason=reason)

    def effective_grants(self, eligible_ids: frozenset[str]) -> list[dict[str, Any]]:
        """Distribution snapshot: only active windows, scopes intersect eligibility."""
        result = []
        for grant in self._grants.values():
            window_open = self._windows.get(grant.resource_window_id, False)
            effective = sorted(grant.scopes & eligible_ids) if window_open else []
            result.append({
                "grant_id": grant.grant_id,
                "trustee_id": grant.trustee_id,
                "resource_window_id": grant.resource_window_id,
                "window_open": window_open,
                "grant_state": grant.state.value,
                "issued_scopes": sorted(grant.scopes),
                "effective_scopes": effective,
            })
        return result

    # -------------------------------------------------------- synthetic bucket
    def donate_synthetic(self, specimen_id: str, at: str) -> SyntheticSample:
        specimen = self._specimens[specimen_id]
        if not (specimen.is_publishable() and specimen.synthetic_allowed):
            raise PublicArchiveError(
                f"only contributable, public specimens may donate synthetic samples: {specimen_id}"
            )
        batch = specimen.batch
        pseudonym = "SYN-" + sha256_text(
            canonical_json({"orig": specimen.portfolio_id, "hash": specimen.content_sha256})
        )[:12].upper()
        payload = {
            "leg_count": batch["leg_count"],
            "gross_notional": batch["gross_notional"],
            "fees_total": batch["fees_total"],
            "shortfall_total": batch["shortfall_total"],
            "total_execution_cost": batch["total_execution_cost"],
            "legs": [
                {
                    "instrument_pseudonym": "INST-" + sha256_text(leg["instrument_id"] + specimen.content_sha256)[:10].upper(),
                    "side": leg["side"],
                    "lots": leg["lots"],
                    "units": leg["units"],
                    "fee": leg["fee"],
                    "shortfall_total": leg["shortfall_total"],
                    "total_cost": leg["total_cost"],
                    "data_as_of": leg["data_as_of"],
                }
                for leg in batch["legs"]
            ],
        }
        sample = SyntheticSample(
            sample_id=f"SYNTH-{len(self._synthetic) + 1:03d}",
            derived_from_specimen=specimen_id,
            portfolio_pseudonym=pseudonym,
            line_public=specimen.line_public,
            content_sha256=sha256_text(canonical_json(payload)),
            cost_payload=payload,
            donated_at=dt(at).isoformat(),
        )
        self._synthetic[sample.sample_id] = sample
        self._log(at, "SYNTHETIC_SAMPLE_DONATED", sample_id=sample.sample_id,
                  derived_from=specimen_id, pseudonym=pseudonym)
        return sample

    # ---------------------------------------------------------------- versions
    def _totals(self, specimens: list[CostSpecimen]) -> dict[str, str]:
        keys = ("gross_notional", "fees_total", "shortfall_total", "total_execution_cost")
        totals = {key: D("0") for key in keys}
        for specimen in specimens:
            batch = specimen.batch
            for key in keys:
                totals[key] += D(batch[key])
        return {key: str(value) for key, value in totals.items()}

    def publish_version(
        self,
        version: str,
        at: str,
        *,
        change_scope: dict[str, Any],
        retained_totals_note: str,
    ) -> ArchiveManifest:
        sweep = self.revalidate_on_arrival(at)
        eligible_ids = frozenset(sweep["eligible"])
        eligible = [self._specimens[sid] for sid in sweep["eligible"]]
        excluded = tuple(
            {
                "specimen_id": sid,
                "state": self._specimens[sid].state.value,
                "reason": self._specimens[sid].pending_reason,
            }
            for sid in sweep["pending_or_invalid"]
        )

        prior = self._versions[-1] if self._versions else None
        prior_totals = None if prior is None else {
            "version": prior.version,
            "totals": prior.retained_totals["published_version_totals"],
        }
        retained_totals = {
            "retained_from_prior_versions": prior_totals,
            "note": retained_totals_note,
            "published_version_totals": self._totals(eligible),
        }

        synthetic_ids = tuple(
            sample.sample_id
            for sample in self._synthetic.values()
            if sample.derived_from_specimen in eligible_ids
        )
        grants_effective = tuple(self.effective_grants(eligible_ids))
        manifest_body = {
            "version": version,
            "created_at": dt(at).isoformat(),
            "included": sorted(
                (sid, self._specimens[sid].content_sha256) for sid in sweep["eligible"]
            ),
            "excluded": [dict(item) for item in excluded],
            "retained_totals": retained_totals,
            "change_scope": change_scope,
            "grants_effective": [dict(item) for item in grants_effective],
            "synthetic_sample_ids": list(synthetic_ids),
            "predecessor_manifest_sha256": None if prior is None else prior.manifest_sha256,
        }
        manifest_hash = sha256_text(canonical_json(manifest_body))
        manifest = ArchiveManifest(
            version=version,
            created_at=dt(at).isoformat(),
            state=VersionState.CURRENT,
            included_specimen_ids=tuple(sorted(eligible_ids)),
            excluded=excluded,
            retained_totals=retained_totals,
            change_scope=change_scope,
            grants_effective=grants_effective,
            synthetic_sample_ids=synthetic_ids,
            predecessor_manifest_sha256=None if prior is None else prior.manifest_sha256,
            manifest_sha256=manifest_hash,
            delivery_guarantee=DELIVERY_GUARANTEE,
        )
        if prior is not None:
            self._versions[-1] = ArchiveManifest(
                version=prior.version,
                created_at=prior.created_at,
                state=VersionState.SUPERSEDED,
                included_specimen_ids=prior.included_specimen_ids,
                excluded=prior.excluded,
                retained_totals=prior.retained_totals,
                change_scope=prior.change_scope,
                grants_effective=prior.grants_effective,
                synthetic_sample_ids=prior.synthetic_sample_ids,
                predecessor_manifest_sha256=prior.predecessor_manifest_sha256,
                manifest_sha256=prior.manifest_sha256,
                delivery_guarantee=prior.delivery_guarantee,
            )
        self._versions.append(manifest)
        self._log(
            at,
            "VERSION_PUBLISHED",
            version=version,
            manifest_sha256=manifest_hash,
            included=list(manifest.included_specimen_ids),
            predecessor=manifest.predecessor_manifest_sha256,
        )
        return manifest

    @property
    def versions(self) -> tuple[ArchiveManifest, ...]:
        return tuple(self._versions)

    @property
    def specimens(self) -> dict[str, CostSpecimen]:
        return dict(self._specimens)

    @property
    def grants(self) -> dict[str, TrusteeGrant]:
        return dict(self._grants)

    @property
    def synthetic_samples(self) -> dict[str, SyntheticSample]:
        return dict(self._synthetic)

    def export(self) -> dict[str, Any]:
        return {
            "archive_id": self.archive_id,
            "delivery_route": "PER_ITEM_INVALIDATION_WITH_ARRIVAL_REVALIDATION",
            "specimens": {sid: s.as_dict() for sid, s in self._specimens.items()},
            "grants": {gid: g.as_dict() for gid, g in self._grants.items()},
            "resource_windows": dict(self._windows),
            "synthetic_bucket": {sid: s.as_dict() for sid, s in self._synthetic.items()},
            "versions": [v.as_dict() for v in self._versions],
            "audit_log": list(self._audit),
            "audit_chain_intact": self.verify_audit_chain(),
        }
