"""DU-1B.3 bounded C: recovery package tests (fixtures; no retirement).

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import sqlite3
import tarfile
from pathlib import Path

import pytest

from research.storage.config import load_config
from research.storage.du1b3 import (
    AUTH_TOKEN,
    EXPECTED_PRIORITY_MANIFEST_SHA256,
    EXPECTED_SEED_MANIFEST_SHA256,
    MAX_PACKAGE_BYTES,
)
from research.storage.du1b3.auth import Du1b3AuthError, authorize_bounded_recovery
from research.storage.du1b3.package import (
    Du1b3PackageError,
    _cas_arcname,
    create_bounded_recovery_package,
    load_sealed_manifests,
    preflight_package,
)
from research.storage.du1b3.physical import (
    PhysicalIndependence,
    assess_physical_independence,
)
from research.storage.du1b3.verify import (
    IndependentVerifyError,
    verify_logical_from_backup_only,
    verify_package_level,
)
from research.storage.guard import BulkExecutionBlocked, require_bulk_execution_authorized
from research.storage.portable_backup import BackupError, create_backup as historical_create_backup
from research.storage.write import atomic_write_text


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _phys_ok() -> PhysicalIndependence:
    return PhysicalIndependence(
        status="VERIFIED",
        ok=True,
        reason="distinct_physical_disk_numbers",
        c_disk={"disk_number": 0, "bus_type": "NVMe", "disk_serial": "C1", "disk_model": "SSD"},
        d_disk={"disk_number": 1, "bus_type": "USB", "disk_serial": "D1", "disk_model": "USB"},
        c_volume={"anchor": "C:\\", "volume_serial": 111, "filesystem": "NTFS", "probe_ok": True},
        d_volume={"anchor": "D:\\", "volume_serial": 2755209020, "filesystem": "exFAT", "probe_ok": True},
    )


def test_default_denies_wrong_token(tmp_path: Path):
    with pytest.raises(Du1b3AuthError, match="token_rejected"):
        authorize_bounded_recovery(
            token="NOPE",
            recovery_root=tmp_path / "not-used",
            package_run_id="run1",
            physical=_phys_ok(),
        )


def test_rejects_unrelated_recovery_path(tmp_path: Path):
    with pytest.raises(Du1b3AuthError, match="recovery_root_not_approved"):
        authorize_bounded_recovery(
            token=AUTH_TOKEN,
            recovery_root=tmp_path / "elsewhere",
            package_run_id="run1",
            physical=_phys_ok(),
        )


def test_rejects_unrelated_cohort_manifest_sha():
    with pytest.raises(Du1b3AuthError, match="cohort_manifest_sha_mismatch"):
        authorize_bounded_recovery(
            token=AUTH_TOKEN,
            recovery_root=Path(r"C:\KalshiRecovery\du1b2_priority_20gib"),
            package_run_id="run1",
            cohort_manifest_sha256="0" * 64,
            physical=_phys_ok(),
        )


def test_rejects_wrong_cohort_id():
    with pytest.raises(Du1b3AuthError, match="cohort_manifest_id_rejected"):
        authorize_bounded_recovery(
            token=AUTH_TOKEN,
            recovery_root=Path(r"C:\KalshiRecovery\du1b2_priority_20gib"),
            package_run_id="run1",
            cohort_manifest_id="other_cohort",
            physical=_phys_ok(),
        )


def test_same_physical_disk_rejected():
    result = assess_physical_independence(
        probe_fn=lambda: {
            "C": {"disk_number": 0, "disk_serial": "X", "bus_type": "NVMe", "disk_model": "A"},
            "D": {"disk_number": 0, "disk_serial": "X", "bus_type": "NVMe", "disk_model": "A"},
        }
    )
    assert result.status == "NOT_INDEPENDENT"
    assert result.ok is False


def test_unverifiable_independence_rejected():
    def boom():
        raise RuntimeError("probe down")

    result = assess_physical_independence(probe_fn=boom)
    assert result.status == "UNVERIFIABLE"
    assert result.ok is False


def test_verified_independence():
    result = assess_physical_independence(
        probe_fn=lambda: {
            "C": {
                "disk_number": 0,
                "disk_serial": "NV1",
                "bus_type": "NVMe",
                "disk_model": "SSD",
                "disk_friendly_name": "SSD",
            },
            "D": {
                "disk_number": 1,
                "disk_serial": "USB1",
                "bus_type": "USB",
                "disk_model": "USB",
                "disk_friendly_name": "USB",
            },
        }
    )
    assert result.status == "VERIFIED"
    assert result.ok is True


def test_no_collector_authorization():
    cfg = load_config()
    with pytest.raises(BulkExecutionBlocked):
        require_bulk_execution_authorized(cfg=cfg, purpose="du1b3_test")


def test_historical_backup_still_refuses_c(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from research.storage import portable_backup as PB

    def fake_ident(path: Path):
        text = str(path).replace("/", "\\").lower()
        if "kalshirecovery" in text or text.startswith("c:"):
            # Destination under C: KalshiRecovery
            if "kalshirecovery" in text:
                return {"anchor": "C:\\", "volume_serial": 1, "filesystem": "NTFS", "probe_ok": True}
        if "archive_on_d" in text:
            return {"anchor": "D:\\", "volume_serial": 2, "filesystem": "exFAT", "probe_ok": True}
        return {"anchor": "C:\\", "volume_serial": 1, "filesystem": "NTFS", "probe_ok": True}

    monkeypatch.setattr(PB, "volume_identity", fake_ident)
    with pytest.raises(BackupError, match="refusing to stage backup packages on C:"):
        historical_create_backup(
            repo_root=tmp_path,
            archive_dir=tmp_path / "archive_on_d",
            dest=Path(r"C:\KalshiRecovery\_hist_refuse_test"),
        )


def _build_mini_artifact(tmp_path: Path, *, n: int = 3) -> tuple[Path, list[str]]:
    """Create a tiny DU-1B.2-like artifact root with CAS + sealed manifests."""
    artifact = tmp_path / "du1b2"
    manifests = artifact / "manifests"
    indexes = artifact / "indexes"
    cas = tmp_path / "archive" / "sports" / "evidence_blobs_v1"
    manifests.mkdir(parents=True)
    indexes.mkdir(parents=True)
    digests = []
    sources = []
    con = sqlite3.connect(str(indexes / "digest_verify.sqlite"))
    con.execute(
        """
        CREATE TABLE digest_verify (
          sha256 TEXT PRIMARY KEY,
          ok INTEGER,
          location TEXT,
          encoding TEXT,
          path TEXT,
          stored_allocated_bytes INTEGER,
          stored_logical_bytes INTEGER,
          reconstructed_bytes INTEGER,
          error TEXT,
          verified_at TEXT
        )
        """
    )
    for i in range(n):
        payload = f"du1b3-fixture-{i}".encode() + (b"x" * (i * 10))
        digest = _sha(payload)
        digests.append(digest)
        stored = gzip.compress(payload, compresslevel=6, mtime=0)
        path = cas / "sha256" / digest[:2] / f"{digest}.gz"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(stored)
        con.execute(
            "INSERT INTO digest_verify VALUES (?,?,?,?,?,?,?,?,?,?)",
            (digest, 1, "archive", "gzip", str(path), len(stored), len(stored), len(payload), None, "t"),
        )
        sources.append(
            {
                "source_path": f"C:/raw/{i}.body",
                "technically_verified": True,
                "source_allocated_bytes": 1000 + i,
                "expected_source_digest": digest,
                "verified_source_digest": digest,
                "surviving_ok": True,
                "surviving_path": str(path),
                "surviving_encoding": "gzip",
                "surviving_location": "archive",
                "backup_state": "BACKUP_BLOCKED",
                "deletion_authorized": False,
                "eligible_under_current_policy": False,
                "status": "TECHNICALLY_VERIFIED_PENDING_BACKUP_AND_AUTHORIZATION",
                "run_id": "RUN1",
            }
        )
    con.commit()
    con.close()

    # Write manifests with forced checksums by patching after write isn't possible for expected
    # constants — tests that need exact expected SHAs use monkeypatch on constants.
    seed_body = "\n".join(json.dumps(s, sort_keys=True) for s in sources[:1]) + "\n"
    pri_body = "\n".join(json.dumps(s, sort_keys=True) for s in sources) + "\n"
    (manifests / "du1b2_seed_initial.manifest.jsonl").write_text(seed_body, encoding="utf-8")
    (manifests / "du1b2_priority_target_20gib.manifest.jsonl").write_text(pri_body, encoding="utf-8")
    seed_sha = _sha(seed_body.encode())
    pri_sha = _sha(pri_body.encode())
    for name, sha, count, alloc in (
        ("du1b2_seed_initial.meta.json", seed_sha, 1, 1000),
        ("du1b2_priority_target_20gib.meta.json", pri_sha, n, sum(1000 + i for i in range(n))),
    ):
        (manifests / name).write_text(
            json.dumps(
                {
                    "batch_id": name.split(".")[0],
                    "file_count": count,
                    "manifest_file_sha256": sha,
                    "total_potential_allocated_recovery_bytes": alloc,
                    "deletion_authorized": False,
                    "eligible_under_current_policy": False,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    return artifact, digests


def test_package_create_and_independent_verify(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    artifact, digests = _build_mini_artifact(tmp_path)
    seed_sha = _sha(
        (artifact / "manifests" / "du1b2_seed_initial.manifest.jsonl").read_bytes()
    )
    pri_sha = _sha(
        (artifact / "manifests" / "du1b2_priority_target_20gib.manifest.jsonl").read_bytes()
    )
    monkeypatch.setattr("research.storage.du1b3.auth.EXPECTED_SEED_MANIFEST_SHA256", seed_sha)
    monkeypatch.setattr("research.storage.du1b3.auth.EXPECTED_PRIORITY_MANIFEST_SHA256", pri_sha)
    monkeypatch.setattr("research.storage.du1b3.package.EXPECTED_SEED_MANIFEST_SHA256", seed_sha)
    monkeypatch.setattr("research.storage.du1b3.package.EXPECTED_PRIORITY_MANIFEST_SHA256", pri_sha)
    monkeypatch.setattr("research.storage.du1b3.verify.EXPECTED_SEED_MANIFEST_SHA256", seed_sha)
    monkeypatch.setattr("research.storage.du1b3.verify.EXPECTED_PRIORITY_MANIFEST_SHA256", pri_sha)
    monkeypatch.setattr("research.storage.du1b3.package.C_OPERATING_RESERVE", 0)
    monkeypatch.setattr("research.storage.du1b3.package.D_RESERVE", 0)

    recovery_root = tmp_path / "KalshiRecovery" / "du1b2_priority_20gib"
    recovery_root.mkdir(parents=True)
    # Pretend approved root
    monkeypatch.setattr(
        "research.storage.du1b3.auth.DEFAULT_RECOVERY_ROOT",
        str(recovery_root),
    )
    monkeypatch.setattr(
        "research.storage.du1b3.auth.Path",
        Path,
    )

    # Bypass path approval by constructing auth object fields via authorize with patched approved
    from research.storage.du1b3 import auth as AUTH

    monkeypatch.setattr(AUTH, "DEFAULT_RECOVERY_ROOT", str(recovery_root))

    def fake_ident(path: Path):
        return {
            "anchor": "C:\\",
            "volume_serial": 111,
            "filesystem": "NTFS",
            "probe_ok": True,
            "path": str(path),
        }

    monkeypatch.setattr(AUTH, "volume_identity", fake_ident)
    monkeypatch.setattr("research.storage.du1b3.package.volume_identity", fake_ident)
    monkeypatch.setattr("research.storage.du1b3.package.free_bytes", lambda _a: 200 * 1024**3)

    # Fix digest count check in preflight
    monkeypatch.setattr(
        "research.storage.du1b3.package.preflight_package",
        lambda **kwargs: {
            "schema": "kel_du1b3_preflight_v1",
            "ok": True,
            "problems": [],
            "unique_digests": len(digests),
            "missing_cas_objects": 0,
            "unique_evidence_payload_logical_bytes": 100,
            "unique_evidence_payload_allocated_bytes": 100,
            "required_manifest_bytes": 10,
            "expected_final_c_allocated_bytes": 1000,
            "expected_peak_c_allocated_bytes": 1000,
            "c_free_bytes": 200 * 1024**3,
            "d_free_bytes": 200 * 1024**3,
            "max_package_bytes": MAX_PACKAGE_BYTES,
            "seed_sha256": seed_sha,
            "priority_sha256": pri_sha,
            "projected_retirement_benefit_bytes": 3000,
        },
    )

    auth = authorize_bounded_recovery(
        token=AUTH_TOKEN,
        recovery_root=recovery_root,
        package_run_id="testrun",
        cohort_manifest_sha256=pri_sha,
        seed_manifest_sha256=seed_sha,
        physical=_phys_ok(),
    )
    # Override expected shas on load_sealed_manifests via package constants already patched
    from research.storage.du1b3 import package as PKG

    monkeypatch.setattr(PKG, "EXPECTED_SEED_MANIFEST_SHA256", seed_sha)
    monkeypatch.setattr(PKG, "EXPECTED_PRIORITY_MANIFEST_SHA256", pri_sha)

    manifest = create_bounded_recovery_package(
        auth=auth,
        artifact_root=artifact,
        package_target_bytes=1024 * 1024,
    )
    assert manifest["unique_digests"] == len(digests)
    pkg_root = Path(manifest["dest"])
    level = verify_package_level(pkg_root)
    assert level["ok"]
    logical = verify_logical_from_backup_only(pkg_root, expected_digests=set(digests))
    assert logical["ok"]
    assert logical["unique_digests_reconstructed_ok"] == len(digests)


def test_missing_cas_object_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    artifact, digests = _build_mini_artifact(tmp_path, n=2)
    # Delete one CAS object
    row_path = None
    con = sqlite3.connect(str(artifact / "indexes" / "digest_verify.sqlite"))
    row_path = Path(con.execute("SELECT path FROM digest_verify LIMIT 1").fetchone()[0])
    con.close()
    row_path.unlink()

    seed_sha = _sha((artifact / "manifests" / "du1b2_seed_initial.manifest.jsonl").read_bytes())
    pri_sha = _sha(
        (artifact / "manifests" / "du1b2_priority_target_20gib.manifest.jsonl").read_bytes()
    )
    monkeypatch.setattr("research.storage.du1b3.package.EXPECTED_SEED_MANIFEST_SHA256", seed_sha)
    monkeypatch.setattr("research.storage.du1b3.package.EXPECTED_PRIORITY_MANIFEST_SHA256", pri_sha)
    sealed = load_sealed_manifests(artifact, expected_seed_sha=seed_sha, expected_priority_sha=pri_sha)
    assert sealed["seed_sha256"] == seed_sha

    from research.storage.du1b3.auth import Du1b3Authorization

    auth = Du1b3Authorization(
        token=AUTH_TOKEN,
        recovery_root=tmp_path / "rec",
        package_root=tmp_path / "rec" / "run",
        cohort_manifest_id="du1b2_priority_target_20gib",
        cohort_manifest_sha256=pri_sha,
        seed_manifest_sha256=seed_sha,
        c_volume_serial=1,
        d_volume_serial=2755209020,
        max_package_bytes=MAX_PACKAGE_BYTES,
        physical=_phys_ok(),
        authorized_at="t",
    )
    pre = preflight_package(artifact_root=artifact, auth=auth)
    assert pre["ok"] is False
    assert pre["missing_cas_objects"] == 1


def test_manifest_checksum_mismatch(tmp_path: Path):
    artifact, _ = _build_mini_artifact(tmp_path)
    with pytest.raises(Du1b3PackageError, match="seed manifest checksum"):
        load_sealed_manifests(
            artifact,
            expected_seed_sha="0" * 64,
            expected_priority_sha="1" * 64,
        )


def test_unsafe_archive_member_rejected():
    from research.storage.portable_backup import _arc_ok

    with pytest.raises(BackupError):
        _arc_ok("../escape")
    with pytest.raises(BackupError):
        _arc_ok("C:/windows/system32")


def test_no_implicit_retirement_flag():
    cfg = load_config()
    assert cfg.bulk_writes_authorized is False
    assert cfg.production_bulk_writes_enabled is False


def test_cas_arcname_stable():
    d = "a" * 64
    assert _cas_arcname(d, "gzip") == f"cas/sha256/aa/{d}.gz"
    assert _cas_arcname(d, "identity") == f"cas/sha256/aa/{d}"


def test_package_roll_clears_tar_handle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Regression: after volume roll, tar must be None so the next member reopens."""
    artifact, digests = _build_mini_artifact(tmp_path, n=5)
    seed_sha = _sha((artifact / "manifests" / "du1b2_seed_initial.manifest.jsonl").read_bytes())
    pri_sha = _sha(
        (artifact / "manifests" / "du1b2_priority_target_20gib.manifest.jsonl").read_bytes()
    )
    monkeypatch.setattr("research.storage.du1b3.package.EXPECTED_SEED_MANIFEST_SHA256", seed_sha)
    monkeypatch.setattr("research.storage.du1b3.package.EXPECTED_PRIORITY_MANIFEST_SHA256", pri_sha)
    monkeypatch.setattr("research.storage.du1b3.verify.EXPECTED_SEED_MANIFEST_SHA256", seed_sha)
    monkeypatch.setattr("research.storage.du1b3.verify.EXPECTED_PRIORITY_MANIFEST_SHA256", pri_sha)
    monkeypatch.setattr("research.storage.du1b3.package.C_OPERATING_RESERVE", 0)
    monkeypatch.setattr("research.storage.du1b3.package.D_RESERVE", 0)
    monkeypatch.setattr("research.storage.du1b3.package.free_bytes", lambda _a: 200 * 1024**3)

    recovery_root = tmp_path / "KalshiRecovery" / "du1b2_priority_20gib"
    recovery_root.mkdir(parents=True)
    from research.storage.du1b3 import auth as AUTH

    monkeypatch.setattr(AUTH, "DEFAULT_RECOVERY_ROOT", str(recovery_root))
    monkeypatch.setattr(AUTH, "EXPECTED_SEED_MANIFEST_SHA256", seed_sha)
    monkeypatch.setattr(AUTH, "EXPECTED_PRIORITY_MANIFEST_SHA256", pri_sha)

    def fake_ident(path: Path):
        return {"anchor": "C:\\", "volume_serial": 111, "filesystem": "NTFS", "probe_ok": True}

    monkeypatch.setattr(AUTH, "volume_identity", fake_ident)
    monkeypatch.setattr("research.storage.du1b3.package.volume_identity", fake_ident)
    monkeypatch.setattr(
        "research.storage.du1b3.package.preflight_package",
        lambda **kwargs: {
            "ok": True,
            "problems": [],
            "unique_digests": len(digests),
            "missing_cas_objects": 0,
            "unique_evidence_payload_logical_bytes": 100,
            "unique_evidence_payload_allocated_bytes": 100,
            "required_manifest_bytes": 10,
            "expected_final_c_allocated_bytes": 1000,
            "expected_peak_c_allocated_bytes": 1000,
            "c_free_bytes": 200 * 1024**3,
            "d_free_bytes": 200 * 1024**3,
            "max_package_bytes": MAX_PACKAGE_BYTES,
            "seed_sha256": seed_sha,
            "priority_sha256": pri_sha,
            "projected_retirement_benefit_bytes": 3000,
        },
    )
    auth = authorize_bounded_recovery(
        token=AUTH_TOKEN,
        recovery_root=recovery_root,
        package_run_id="rolltest",
        cohort_manifest_sha256=pri_sha,
        seed_manifest_sha256=seed_sha,
        physical=_phys_ok(),
    )
    # Force early volume rolls
    manifest = create_bounded_recovery_package(
        auth=auth,
        artifact_root=artifact,
        package_target_bytes=64,
    )
    assert manifest["unique_digests"] == len(digests)
    assert len(manifest["packages"]) >= 2
    logical = verify_logical_from_backup_only(
        Path(manifest["dest"]), expected_digests=set(digests)
    )
    assert logical["ok"]
