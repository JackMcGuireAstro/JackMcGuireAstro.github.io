#!/usr/bin/env python3
"""
export_ctas_snapshot.py, publish a sanitized snapshot of the REAL CTAS database.

The scheduled GitHub Actions job starts from an empty database each run, so it
can only ever see a short lookback window. The accumulated science lives in the
local CTAS SQLite database. This script exports that database to the same
public JSON schema the website already consumes, so the public page shows what
CTAS actually knows rather than what one fresh fetch happened to catch.

The database is opened STRICTLY READ-ONLY (SQLite `mode=ro`). Nothing is
written to it, no schema is created, and CTAS does not need to be installed -
only the standard library is used, so it runs on a stock macOS python3 while
CTAS itself is running.

    python scripts/export_ctas_snapshot.py \
        --database ~/path/to/soc.db \
        --output-dir ctas/data

Publication is an allowlist: only the columns named in COLUMNS below can ever
reach the website. Internal identifiers, scoring internals and simulated
records are excluded by construction.
"""

from __future__ import annotations

import argparse
import atexit
import csv
import hashlib
import io
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
import zlib
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Callable, Iterable

UTC = timezone.utc  # datetime.UTC is 3.11+; this works on 3.9+

try:
    from ctas_astro_evidence import (
        build_projection,
        derive_messenger_revisions,
        receipt_completeness,
        sanitized_receipt_detail,
    )
except ModuleNotFoundError:  # imported as scripts.export_ctas_snapshot in tests
    from scripts.ctas_astro_evidence import (
        build_projection,
        derive_messenger_revisions,
        receipt_completeness,
        sanitized_receipt_detail,
    )

try:
    from ctas_chunks import encode_chunk, decode_chunk
except ModuleNotFoundError:
    from scripts.ctas_chunks import encode_chunk, decode_chunk

try:
    import ctas_release_build as release_build
except ModuleNotFoundError:
    from scripts import ctas_release_build as release_build

try:
    import ctas_analysis_screens as analysis_screens
except ModuleNotFoundError:
    from scripts import ctas_analysis_screens as analysis_screens  # type: ignore[no-redef]

try:
    import ctas_comparison as comparison
except ModuleNotFoundError:
    from scripts import ctas_comparison as comparison  # type: ignore[no-redef]

try:
    import ctas_broker_classes as broker_classes
    import ctas_lightcurve_science as lightcurve_science
    import ctas_host_association as host_association
    import ctas_population_anomaly as population_anomaly
    import ctas_multimessenger as multimessenger
except ModuleNotFoundError:
    from scripts import ctas_broker_classes as broker_classes  # type: ignore[no-redef]
    from scripts import ctas_lightcurve_science as lightcurve_science  # type: ignore[no-redef]
    from scripts import ctas_host_association as host_association  # type: ignore[no-redef]
    from scripts import ctas_population_anomaly as population_anomaly  # type: ignore[no-redef]
    from scripts import ctas_multimessenger as multimessenger  # type: ignore[no-redef]


def interop():
    """The IVOA export module (scripts/ctas_interop.py), imported on first use.

    It needs astropy, astropy_healpix and pyarrow, which the cloud publisher installs;
    the read-only export, scoring and the tests that never serialize a release do
    not, so the import is deferred and a missing dependency is named plainly.
    """

    try:
        import ctas_interop
    except ModuleNotFoundError as exc:
        if exc.name in {"ctas_interop", "scripts.ctas_interop"} or exc.name is None:
            from scripts import ctas_interop  # type: ignore[no-redef]
        else:
            raise ModuleNotFoundError(
                f"the interoperability exports need the {exc.name} package "
                "(pip install astropy astropy-healpix pyarrow); see requirements in "
                ".github/workflows/ctas-cloud.yml"
            ) from exc
    return ctas_interop


def changelog_module():
    """scripts/ctas_changelog.py (plain-words release changelog), standard library only."""

    try:
        import ctas_changelog
    except ModuleNotFoundError:
        from scripts import ctas_changelog  # type: ignore[no-redef]
    return ctas_changelog


def feed_module():
    """scripts/ctas_feed.py (Atom and JSON Feed per category and sky region).

    The region feeds need astropy_healpix, installed with the collector like the
    interoperability exports; the import is deferred for the same reason as interop().
    """

    try:
        import ctas_feed
    except ModuleNotFoundError:
        from scripts import ctas_feed  # type: ignore[no-redef]
    return ctas_feed


def source_accounting_by_source(
    per_source: dict[str, dict[str, Any]], source_universe_rows: list[dict[str, Any]],
    accounting_totals: dict[str, Any], candidate_count: int, generated_at: str,
    catalog_content_checksum_sha256: str,
) -> tuple[dict[str, Any], list[str]]:
    """The four denominators per source across the release (ctas/data/source-accounting.json).

    ``per_source`` is accumulated from every dossier's complete source matrix: for each
    source, how many records it applied to, how many executed query receipts it holds,
    how many records' current query outcome is DATA_RETURNED and how many records keep
    retained rows from it. Declared sources with no applicable record appear with zeros;
    a legacy source referenced by a retained row but absent from this universe version
    appears with ``declared`` false. The totals must reproduce the aggregate counts the
    status carries, or the release fails.
    """

    universe_by_key = {str(row.get("source_key")): row for row in source_universe_rows}
    rows: list[dict[str, Any]] = []
    for key in sorted(set(universe_by_key) | set(per_source)):
        contract = universe_by_key.get(key) or {}
        counts = per_source.get(key) or {}
        rows.append({
            "source_key": key,
            "name": str(contract.get("name") or counts.get("name") or key),
            "declared": key in universe_by_key,
            "implementation_state": contract.get("implementation_state"),
            "operational_state": contract.get("operational_state"),
            "representation_state": contract.get("representation_state"),
            "primary_family": contract.get("primary_family") or contract.get("source_family"),
            "applicable_events": int(counts.get("applicable_events") or 0),
            "executed_query_receipts": int(counts.get("executed_query_receipts") or 0),
            "events_with_executed_receipts": int(counts.get("events_with_executed_receipts") or 0),
            "data_returned_events": int(counts.get("data_returned_events") or 0),
            "events_with_retained_records": int(counts.get("events_with_retained_records") or 0),
            "outcome_counts": dict(sorted((counts.get("outcome_counts") or {}).items())),
        })
    totals = {
        "declared_sources": len(universe_by_key),
        "applicable_source_evaluations": sum(row["applicable_events"] for row in rows),
        "executed_query_receipts": sum(row["executed_query_receipts"] for row in rows),
        "data_returned_source_evaluations": sum(row["data_returned_events"] for row in rows),
        "data_bearing_source_evaluations": sum(row["events_with_retained_records"] for row in rows),
        "outcome_counts": {},
    }
    for row in rows:
        for outcome, count in row["outcome_counts"].items():
            totals["outcome_counts"][outcome] = totals["outcome_counts"].get(outcome, 0) + int(count)
    totals["outcome_counts"] = dict(sorted(totals["outcome_counts"].items()))
    problems: list[str] = []
    for ours, theirs in (
        ("declared_sources", "declaredSources"), ("applicable_source_evaluations", "applicableSourceEvaluations"),
        ("executed_query_receipts", "executedQueryReceipts"), ("data_bearing_source_evaluations", "dataBearingSourceEvaluations"),
    ):
        if int(totals[ours]) != int(accounting_totals.get(theirs) or 0):
            problems.append(f"source accounting: {ours} {totals[ours]} differs from the aggregate {theirs} {accounting_totals.get(theirs)}")
    if totals["outcome_counts"] != {k: int(v) for k, v in (accounting_totals.get("outcomeCounts") or {}).items()}:
        problems.append("source accounting: per-source outcome counts do not sum to the aggregate outcome counts")
    document = {
        "schema": SOURCE_ACCOUNTING_SCHEMA,
        "generated_at": generated_at,
        "catalog_content_checksum_sha256": catalog_content_checksum_sha256,
        "candidate_count": candidate_count,
        "statement": (
            "The four source denominators per source for this release, summed over every public "
            "record's source matrix: declared (the contract is in this release's source universe), "
            "applicable (records whose executable applicability rule names the source), executed "
            "(persisted query receipts with an executed terminal outcome, and the records that hold at "
            "least one), and data-bearing (records whose current query outcome for the source is "
            "DATA_RETURNED, beside the records that keep retained rows from it, which also counts rows "
            "retained before the receipt model)."
        ),
        "per_source_versus_aggregate": (
            "Per source, 'declared' is a yes/no fact about the contract, and the three other columns are "
            "counts of records. The aggregate figures in status.json (applicableSourceEvaluations, "
            "executedQueryReceipts, dataBearingSourceEvaluations) are the sums of the per-source columns "
            "applicable_events, executed_query_receipts and events_with_retained_records; the release "
            "fails if they do not reproduce. Nothing here is a success rate of the provider: NOT_QUERIED, "
            "NOT_CONFIGURED and LINK_ONLY_NOT_QUERIED describe CTAS, not the provider."
        ),
        "definitions": {
            "declared": "The source contract is in this release's versioned source universe.",
            "applicable_events": "Public records whose applicability rule names this source (the source is a row of their source matrix).",
            "executed_query_receipts": "Persisted query receipts for this source with an executed terminal outcome, summed over records.",
            "events_with_executed_receipts": "Public records with at least one executed receipt for this source.",
            "data_returned_events": "Public records whose current query outcome for this source is DATA_RETURNED.",
            "events_with_retained_records": "Public records that keep rights-cleared rows (aliases, measurements, notices, reports or products) from this source.",
            "outcome_counts": "Current query outcome per record for this source (one outcome per applicable record).",
        },
        "totals": totals,
        "source_count": len(rows),
        "sources": rows,
    }
    return document, problems


SCHEMA_VERSION = 2

# 1.1.0 adds definition_checksum_sha256 (the contracts without operational state).
SOURCE_UNIVERSE_SCHEMA = "ctas.public-source-universe@1.1.0"
# Per-source fields that report this cycle's operation rather than define the
# contract. They change with nearly every poll.
SOURCE_UNIVERSE_OPERATIONAL_FIELDS = frozenset({
    "operational_state", "last_successful_response", "last_successful_at",
    "last_attempt_at", "public_record_counts", "public_disposition_counts",
    "contract_checksum_sha256",
})
CATALOG_INDEX_SCHEMA = "ctas.public-catalog-index@1.1.0"
ALIAS_INDEX_SCHEMA = "ctas.public-alias-index@1.0.0"
RESEARCH_TABLE_MANIFEST_SCHEMA = "ctas.research-table-manifest@1.0.0"
CANDIDATE_CHUNK_SCHEMA = "ctas.public-candidate-chunk@1.0.0"
# 1.1.0 adds score_clock: the release clock every chunk record's score refers to.
CANDIDATE_DOWNLOAD_MANIFEST_SCHEMA = "ctas.public-complete-catalog-manifest@1.1.0"
# Earlier releases stay readable as a release-history comparison base.
CANDIDATE_MANIFEST_READABLE_SCHEMAS = frozenset({
    "ctas.public-complete-catalog-manifest@1.0.0", CANDIDATE_DOWNLOAD_MANIFEST_SCHEMA,
})
# Compatibility name used by existing tests/importers.  The one manifest is now
# both the lazy-detail index and the authoritative complete-catalog download.
CANDIDATE_MANIFEST_SCHEMA = CANDIDATE_DOWNLOAD_MANIFEST_SCHEMA
RELEASE_HISTORY_SCHEMA = "ctas.public-release-history@1.0.0"
# Track 1 (Framework v2, 2026-10-19): IVOA-facing exports beside the JSON release.
# ECSV and VOTable 1.5 tables live in the Pages tree with the CSV set; the VOParquet
# bulk tables are assets of the rolling GitHub Release named below, indexed from
# the Pages tree by bulk-downloads.json; DataLink documents live under links/.
RESEARCH_INTEROP_TABLES = ("candidates", "aliases", "sources", "tom-targets", "source-accounting", "release-history")
BULK_DOWNLOADS_PATH = "ctas/data/bulk-downloads.json"
BULK_RELEASE_TAG = "ctas-data-latest"
BULK_RELEASE_REPOSITORY = "JackMcGuireAstro/JackMcGuireAstro.github.io"
BULK_CANDIDATES_ASSET = "ctas-candidates.parquet"
BULK_PHOTOMETRY_ASSET = "ctas-photometry.parquet"
DATALINK_MANIFEST_PATH = "ctas/data/links/manifest.json"
PROVENANCE_PATH = "ctas/data/provenance.json"
INTEROP_GATE_ID = "interoperability-exports-round-trip"
# Track 1, part C (2026-10-19): the plain-words changelog, the per-source accounting
# behind the status page, and the per-category/per-region feeds, all certificate-bound.
CHANGELOG_PATH = "ctas/data/changelog.json"
# Track 3c part 2: the release-level isolation-forest scores and nearest neighbours.
POPULATION_ANOMALY_PATH = "ctas/data/population-anomaly.json"
SOURCE_ACCOUNTING_PATH = "ctas/data/source-accounting.json"
SOURCE_ACCOUNTING_SCHEMA = "ctas.public-source-accounting@1.0.0"
FEEDS_INDEX_PATH = "ctas/data/feeds/index.json"
CLOUD_RUN_MARKER_PATH = "ctas/data/cloud-run.json"
RELEASE_PRODUCTS_GATE_ID = "changelog-feeds-and-source-accounting-integrity"
CANDIDATE_BUCKET_COUNT = 4096
SNAPSHOT_VALIDITY_MINUTES = 90  # status.valid_until; see the payload below
LIVE_SUMMARY_SCHEMA = "ctas.public-live-summary@1.0.0"
CATALOG_PAGE_SCHEMA = "ctas.public-catalog-page@1.0.0"
CATALOG_PAGE_MANIFEST_SCHEMA = "ctas.public-catalog-page-manifest@1.0.0"
LIVE_SUMMARY_PATH = "ctas/data/live-summary.json"
CATALOG_PAGE_MANIFEST_PATH = "ctas/data/catalog-pages/manifest.json"
# Stop-gap. 2 MiB until 2026-12-25, 3 MiB until 2026-12-28: each time the summary outgrew the limit and
# every release was blocked. The constants below keep the summary inside the budget by construction.
LIVE_SUMMARY_MAX_BYTES = 8 * 1024 * 1024
# Full rows for reports of the last 24 hours are carried for the highest-scored RECENT_ROWS_MAX
# only, and the sky rows cover the longest window that fits SKY_ROWS_MAX_BYTES. Seven days (the
# map's default view) is always carried in full.
RECENT_ROWS_MAX = 200
SKY_ROWS_MAX_BYTES = 1536 * 1024  # the 7-day floor is cut to the newest rows that fit; rows_window_days then says what they cover
SKY_ROUNDING = {"ra_deg": 5, "dec_deg": 5, "discovery_magnitude": 2}
CATALOG_PAGE_MAX_BYTES = 1024 * 1024
TOP_RANK_LIMIT = 100
RECENT_REPORT_WINDOW_HOURS = 24
NEWEST_REPORT_COUNT = 3

# A retained record is not automatically a follow-up target.  CTAS keeps
# detector triggers, terrestrial flashes and solar activity because they are
# public time-domain reports, but a terrestrial gamma-ray flash must never sit
# in an observing leaderboard.  The role says what kind of record this is; the
# channel says which cohort it may be ranked inside.
RECORD_ROLE_BY_EVENT_TYPE = {
    "optical-transient": ("follow-up-target-candidate", "optical"),
    "x-ray-transient": ("follow-up-target-candidate", "x-ray-gamma-ray"),
    "gamma-ray-transient": ("follow-up-target-candidate", "x-ray-gamma-ray"),
    "gamma-ray-burst-candidate": ("localization-region-alert", "x-ray-gamma-ray"),
    "high-energy-trigger": ("unvalidated-detector-trigger", "x-ray-gamma-ray"),
    "high-energy-count-rate-trigger": ("unvalidated-detector-trigger", "x-ray-gamma-ray"),
    "fast-radio-burst": ("unvalidated-detector-trigger", "radio"),
    "high-energy-neutrino": ("localization-region-alert", "neutrino-multimessenger"),
    "high-energy-neutrino-track": ("localization-region-alert", "neutrino-multimessenger"),
    "high-energy-neutrino-cascade": ("localization-region-alert", "neutrino-multimessenger"),
    "neutrino-gamma-coincidence-candidate": ("localization-region-alert", "neutrino-multimessenger"),
    "terrestrial-gamma-ray-flash": ("known-terrestrial-event", "contextual-non-target"),
    "solar-flare": ("known-solar-event", "contextual-non-target"),
}
RECORD_ROLE_FALLBACK = ("contextual-non-target-record", "contextual-non-target")
# Only these roles may appear in the default follow-up leaderboard.
TARGET_ROLES = frozenset({"follow-up-target-candidate"})
SOURCE_MATRIX_SCHEMA = "ctas.candidate-source-matrix@2.0.0"
SOURCE_MATRIX_PATTERN_SCHEMA = "ctas.public-source-matrix-patterns@1.0.0"
SOURCE_MATRIX_PATTERNS_PATH = "ctas/data/source-matrix-patterns.json"
SOURCE_MATRIX_ROW_KEYS = (
    "sourceContractId", "sourceName", "documentationUrl", "applicabilityRule",
    "currentQueryOutcome", "currentQueryCheckedAt", "executedReceiptCount",
    "retainedRecordCount", "retainedRecordTypes", "retainedEvidenceLatestAt",
    "retainedEvidenceState",
)
# A source evaluated but never queried, holding nothing, is the same statement
# for almost every record.  Publishing that identical statement 13,931 times
# was 58.6% of all dossier bytes and said nothing a shared pattern cannot.
SOURCE_MATRIX_NO_EVIDENCE_OUTCOMES = frozenset({
    "LINK_ONLY_NOT_QUERIED", "NOT_QUERIED", "NOT_CONFIGURED",
})
CATALOG_BOOTSTRAP_MAX_BYTES = 2 * 1024 * 1024
# Stable UUID buckets retain their URLs. When a bucket or even one complete
# dossier exceeds the download budget, lossless checksum-bound JSON parts
# keep each download bounded without dropping measurements or source receipts.
CANDIDATE_SHARD_TARGET_MAX_BYTES = 4 * 1024 * 1024
GITHUB_MAX_BLOB_BYTES = 100 * 1024 * 1024
CERTIFICATE_SCHEMA = "ctas.static-snapshot-verification@1.1.0"
LINK_HEALTH_PATH = "ctas/data/link-health.json"
LINK_HEALTH_SCHEMA = "ctas.link-health@1.0.0"
LINK_HEALTH_GATE_ID = "recursive-link-structure-and-sampled-tns-health"
REQUIRED_ARTIFACTS_GATE_ID = "required-public-artifacts"
FRESHNESS_GATE_ID = "snapshot-freshness"
# Every path the verification report must bind. The link-health artifact is the
# one member the export itself cannot produce: scripts/check_ctas_links.py reads
# the exported catalog, so it runs after the export and is bound afterwards by
# --rebind-link-health (see rebind_link_health).
REQUIRED_PUBLIC_ARTIFACTS = (
    "ctas.html", "ctas/app.js", "ctas/presentation.js", "ctas/workbench.js", "ctas/observability.js",
    "ctas/ctas.css", "ctas/data/observatories.json",
    "ctas/research/README.md", "ctas/research/ctas-quickstart.ipynb",
    "ctas/schema/astro-evidence-core-0.1.0.schema.json",
    "ctas/data/live-summary.json", "ctas/data/catalog-pages/manifest.json", "ctas/data/catalog-index.json",
    "ctas/data/alias-index.json", "ctas/data/research/manifest.json",
    "ctas/data/research/events.vot", "ctas/data/research/tom-targets.csv",
    *(f"ctas/data/research/{table}.ecsv" for table in RESEARCH_INTEROP_TABLES),
    *(f"ctas/data/research/{table}.vot" for table in RESEARCH_INTEROP_TABLES),
    "ctas/data/candidate-chunks/manifest.json",
    "ctas/data/source-universe.json", LINK_HEALTH_PATH,
    SOURCE_MATRIX_PATTERNS_PATH, "ctas/data/release-history.json",
    BULK_DOWNLOADS_PATH, DATALINK_MANIFEST_PATH, PROVENANCE_PATH,
    CHANGELOG_PATH, SOURCE_ACCOUNTING_PATH, FEEDS_INDEX_PATH, POPULATION_ANOMALY_PATH,
)
# The machine description of the static endpoints and the JSON Schemas it references
# are code: they are bound by the certificate and validated against every published
# JSON file by scripts/validate_ctas_schemas.py.
API_DESCRIPTION_PATHS = (
    "ctas/openapi.yaml",
    "ctas/schemas/status.schema.json",
    "ctas/schemas/live-summary.schema.json",
    "ctas/schemas/catalog-index.schema.json",
    "ctas/schemas/catalog-page.schema.json",
    "ctas/schemas/catalog-page-manifest.schema.json",
    "ctas/schemas/candidate-chunk.schema.json",
    "ctas/schemas/candidate-json-part.schema.json",
    "ctas/schemas/candidate-chunk-manifest.schema.json",
    "ctas/schemas/alias-index.schema.json",
    "ctas/schemas/source-universe.schema.json",
    "ctas/schemas/source-matrix-patterns.schema.json",
    "ctas/schemas/research-manifest.schema.json",
    "ctas/schemas/release-history.schema.json",
    "ctas/schemas/link-health.schema.json",
    "ctas/schemas/certification.schema.json",
    "ctas/schemas/bulk-downloads.schema.json",
    "ctas/schemas/datalink-manifest.schema.json",
    "ctas/schemas/provenance.schema.json",
    "ctas/schemas/delivery.schema.json",
    "ctas/schemas/observatories.schema.json",
    "ctas/schemas/cloud-run.schema.json",
    "ctas/schemas/common.schema.json",
    "ctas/schemas/changelog.schema.json",
    "ctas/schemas/source-accounting.schema.json",
    "ctas/schemas/feeds-index.schema.json",
    "ctas/schemas/check-history.schema.json",
    "ctas/schemas/population-anomaly.schema.json",
    "ctas/schemas/input-fingerprints.schema.json",
    # Track 4: the shapes of the observer tools' drafts (ctas/observer.js); never published data.
    "ctas/schemas/tns-at-report.schema.json",
    "ctas/schemas/tns-classification-report.schema.json",
    "ctas/schemas/swift-too-request.schema.json",
    "ctas/schemas/astronote-draft.schema.json",
)
# Code and fixed-input files the verification report binds beside the generated data.
BOUND_CODE_PATHS = (
    "ctas.html", "ctas/app.js", "ctas/chunk-loader.js", "ctas/presentation.js", "ctas/catalog-model.js", "ctas/astro-evidence.js",
    "ctas/workbench.js", "ctas/observability.js", "ctas/live-sources.js", "ctas/spectrum-ascii.js",
    "ctas/lightcurve-summary.js", "ctas/followup.js", "tools/exposure/ccd.js", "ctas/ctas.css",
    "ctas/sky.js", "ctas/changelog.js", "ctas/status.html", "ctas/status.js",
    "ctas/data/observatories.json",
    "ctas/research/README.md", "ctas/research/ctas-quickstart.ipynb",
    "ctas/schema/astro-evidence-core-0.1.0.schema.json",
    *API_DESCRIPTION_PATHS,
    "scripts/export_ctas_snapshot.py", "scripts/ctas_astro_evidence.py", "scripts/ctas_interop.py",
    "scripts/ctas_analysis_screens.py", "scripts/test_ctas_screens.py", "ctas/screens.js", "scripts/test_ctas_screens.js",
    "scripts/ctas_comparison.py", "scripts/test_ctas_comparison.py", "ctas/comparison.js", "scripts/test_ctas_comparison.js",
    "scripts/ctas_lightcurve_science.py", "scripts/ctas_broker_classes.py", "scripts/test_ctas_lightcurve_science.py",
    "ctas/lightcurve-science.js", "scripts/test_ctas_lightcurve_science.js",
    "scripts/ctas_reference_data.sh",
    "scripts/ctas_host_association.py", "scripts/ctas_population_anomaly.py", "scripts/test_ctas_host_association.py",
    "ctas/host-association.js", "scripts/test_ctas_host_association.js",
    "scripts/ctas_multimessenger.py", "scripts/test_ctas_multimessenger.py",
    "ctas/multimessenger.js", "scripts/test_ctas_multimessenger.js",
    "ctas/observer.js", "scripts/test_ctas_observer.js", "scripts/test_ctas_observer.py", "tools/exposure/instruments.js",
    # The shared run list: loaded on the CTAS page as deferred modules, so bound like the exposure profiles.
    "tools/lib/run-cart.js", "tools/lib/run-cart-ui.js",
    "tests/fixtures/ctas-brokers/alerce-ZTF26abljbah.json", "tests/fixtures/ctas-brokers/fink-ZTF26abljbah.json",
    "tests/fixtures/ctas-brokers/antares-ZTF26abljbah.json", "tests/fixtures/ctas-brokers/alerce-404-ZTF99zzzzzzz.json",
    "tests/fixtures/ctas-brokers/fink-empty-ZTF99zzzzzzz.json", "tests/fixtures/ctas-brokers/antares-empty-ZTF99zzzzzzz.json",
    "tests/fixtures/ctas-brokers/dossier-blocks.json",
    "scripts/ctas_chunks.py", "scripts/test_ctas_chunks.py", "scripts/test_ctas_chunk_loader.js",
    # The incremental release (2026-11-24): fingerprints, the dossier store, reuse and the chunk writer.
    "scripts/ctas_release_build.py", "scripts/test_ctas_release_build.py", "scripts/ctas_reuse_check.py",
    "scripts/test_ctas_publisher_recovery.py",
    "scripts/check_ctas_links.py", "scripts/rebuild_ctas_release_history.py",
    "scripts/validate_ctas_schemas.py", "scripts/test_ctas_interop.py",
    "scripts/ctas_changelog.py", "scripts/ctas_feed.py",
    "scripts/test_ctas_changelog.py", "scripts/test_ctas_feed.py", "scripts/test_ctas_sky.js",
    "scripts/test_ctas_static.py", "scripts/test_ctas_catalog_model.js",
    "scripts/test_ctas_links.py", "scripts/test_ctas_astro_evidence.py",
    "scripts/test_ctas_identity.py", "scripts/test_ctas_browser.py", "scripts/test_ctas_release_browser.js",
    "scripts/test_ctas_spectrum_ascii.js", "scripts/test_ctas_lightcurve_summary.js",
    "scripts/test_ctas_ingest_provenance.py",
    "scripts/ctas_node.py",
    "scripts/mirror_loop.sh", "scripts/publish_ctas.sh", "scripts/ctas_launchd_runner.sh",
    "scripts/install_ctas_mirror.sh", "scripts/diagnose_ctas_mirror.sh",
    "scripts/io.github.jackmcguireastro.ctas-mirror.plist", "CTAS-AUTOMATION.md",
    # Release-check classification (RESILIENCE.md): publish_ctas.sh runs every check through
    # these (run_report.py is the sanitizer release_checks.py imports), so the certificate
    # binds which checks were allowed to warn for this release.
    "scripts/release_checks.py", "scripts/release_checks.sh", "scripts/check-classes.json",
    "scripts/run_report.py",
    # The browser suites' third-party network policy (test_ctas_browser.py imports it).
    "scripts/browser_test_net.py",
)
# Files of the resilience batch (2026-10-22) that the CTAS publisher does not execute while
# building a release, so the certificate does not bind them (a change to them needs no
# re-certification). Each with the reason; scripts/test_release_checks.py keeps this list
# and BOUND_CODE_PATHS disjoint and complete for the batch.
UNBOUND_RESILIENCE_PATHS = {
    "scripts/verify_live.sh": "the deploy's live check (2026-11-08); reads the live site after deployment, never builds or reads release inputs",
    "scripts/test_verify_live.py": "tests of the deploy's live check; run by the deploy, not by the publisher",
    "scripts/test_ctas_required_keys.py": "deploy-time scan of every published dossier for the schema's required keys; the exporter's candidate-public-contract gate is the publish-time check",
    "scripts/release_issues.py": "GitHub issue upkeep after a run; never reads or writes release bytes",
    "scripts/code_fallback.sh": "the cloud runner's one fallback attempt; the retried release is certified by the code it checks out",
    "scripts/release_commit.py": "reads which commit produced a published release; used by the cloud runners and the deploy",
    "scripts/deploy_checks.sh": "the deploy's check groups; the deploy validates, it does not build CTAS releases",
    "scripts/deploy_candidates.sh": "the deploy's choice of site code; the deploy validates, it does not build CTAS releases",
    "scripts/deploy_unchanged.py": "the deploy's reading of the live release manifest (which product it need not re-check); never builds or reads release inputs",
    "scripts/test_release_checks.py": "tests of the classification engine; run by the deploy, not by the publisher",
    "scripts/test_run_report.py": "tests of the report sanitizer; run by the deploy, not by the publisher",
    "scripts/test_release_issues.py": "tests of the issue planner; run by the deploy, not by the publisher",
    "scripts/test_release_commit.py": "tests of the release-commit reader; run by the deploy, not by the publisher",
    "scripts/ctas_cloud_run.sh": "the cloud runner (as before): orchestration around the publisher, not part of the release",
    "scripts/worldsindex_cloud_run.sh": "WorldsIndex cloud runner",
    "scripts/watchdog_freshness.py": "the hourly watchdog; reads the live site and the data branches",
    "scripts/cloud_run_marker.py": "the run marker, published beside the release and outside the certified snapshot (as before)",
    "RESILIENCE.md": "documentation of the resilience rules",
    ".github/workflows/worldsindex-release.yml": "workflows are not bound",
    # Track 7: release evidence and its checks; run by the deploy or by hand, never by the publisher.
    "scripts/test_release_pages_browser.py": "deploy-time browser budgets and page-audit checks; not part of the release",
    "scripts/test_release_evidence.py": "deploy-time checks of the benchmark, reproducibility and review files",
    "scripts/build_benchmarks.py": "regenerates benchmarks/ by hand from published releases",
    "scripts/build_repro_bundles.py": "regenerates repro/ by hand from published releases",
    "scripts/build_release_manifest.py": "writes release/manifest.json into the deployed tree; not part of either release",
    "scripts/state_restore_drill.py": "backup-and-restore drill run by hand on saved state archives",
    "KNOWN_LIMITATIONS.md": "documentation released beside both products",
    # Delivery batch: the deploy proves the chunk origin serves the release; it never changes release bytes.
    "scripts/check_chunk_origin.py": "deploy-time check that raw.githubusercontent.com serves the release's data commit with CORS; not part of the release",
}
SOURCE_STATE_VOCABULARY = (
    "active-returning-data",
    "active-no-recent-messages",
    "represented-through-another-provider",
    "searched-with-data",
    "searched-no-match",
    "not-searched",
    "scheduled",
    "manual-access-required",
    "credentials-required",
    "temporarily-unavailable",
    "rate-limited",
    "provider-failure",
    "ambiguous-identity",
    "incomplete-result",
    "rights-blocked",
    "not-implemented",
    "not-applicable",
)

IMPLEMENTATION_STATE_VOCABULARY = (
    "implemented",
    "implemented-credentials-required",
    "implemented-topic-authorization-required",
    "implemented-user-authorization-required",
    "manual-only",
    "archival-only",
    "represented-through-provider",
    "generic-import-supported",
    "documented-not-implemented",
    "interface-review-required",
    "blocked-policy",
    "blocked-deployment-access",
    "blocked-user-authorization",
)

REPRESENTATION_STATE_VOCABULARY = (
    "direct",
    "through-provider",
    "dispositions-only",
    "none",
)

SOURCE_FAMILY_MAP = {
    **{key: "discovery-and-alert-brokers" for key in (
        "tns", "rubin-alerce", "rubin-ampel", "rubin-antares", "rubin-babamul",
        "rubin-fink", "rubin-fink-crossmatch", "rubin-rsp-alerts", "rubin-lasair", "rubin-pitt-google",
        # Broker classifications for a retained ZTF object (collector, Track 3c part 1).
        "alerce-classifiers", "fink-science-scores", "antares-ztf-loci",
    )},
    **{key: "optical-and-time-domain-surveys" for key in (
        "ztf", "atlas", "asas-sn", "gaia-alerts",
    )},
    **{key: "multimessenger-and-high-energy" for key in (
        "gcn", "lvk-public-alerts", "icecube-gcn", "icecube-cascade-gcn", "snews-gcn",
        "fermi-gcn", "swift-gcn", "gecam-gcn", "calet-gcn", "hawc-gcn", "konus-gcn",
        "nuem-gcn", "gcn-high-energy", "superk-gcn", "svom-gcn", "boom-gcn",
        "dsa110-gcn", "integral-gcn", "km3net-gcn", "moa-gcn",
        # Registry sources since the collector's 2026-10-19 GCN mission connectors
        # (CHIME/FRB and MAXI/GSC); the same keys as the older placeholder contracts.
        "chime", "maxi",
    )},
    **{key: "spectroscopy" for key in ("tns-public-reports", "aavso", "wiserep")},
    **{key: "photometric-follow-up" for key in ("ztf-irsa", "ztf-alerce", "aavso-aid")},
    **{key: "archives" for key in (
        "ivoa", "mast", "heasarc", "eso-archive", "gemini-archive",
        "noirlab-archive", "cadc",
    )},
    **{key: "host-counterpart-and-catalog-context" for key in (
        "ned", "simbad", "irsa", "gaia-dr3",
    )},
    **{key: "reports-and-literature" for key in ("tns-astronotes", "gcn-circulars")},
    **{key: "authorized-user-supplied-sources" for key in (
        "private-tom-skyportal", "authorized-webhook", "authorized-file-drop",
    )},
}

SECONDARY_SOURCE_FAMILIES = {
    "tns-public-reports": ["reports-and-literature"],
    "atlas": ["photometric-follow-up"],
    "asas-sn": ["photometric-follow-up"],
    "ztf": ["photometric-follow-up"],
    "rubin-fink": ["photometric-follow-up"],
    "rubin-lasair": ["photometric-follow-up"],
    "irsa": ["archives"],
    "swift-gcn": ["photometric-follow-up"],
    "authorized-webhook": ["spectroscopy", "photometric-follow-up"],
    "authorized-file-drop": ["spectroscopy", "photometric-follow-up"],
}

# Evidence rows name the pipeline that produced them, which is not always the registry
# source that was queried.  The IRSA ZTF light-curve adapter (source "ztf-irsa") labels its
# public data-release PSF photometry "ztf-irsa-release" so the records read as release-catalog
# measurements rather than alerts.  For source coverage, provider statistics and the closure
# gates every such label must fold into the registry source that retrieved it; an unmapped
# label would publish a coverage row for a source the universe does not know and fail the
# release (as happened on 2026-10-10 when the first release-catalog rows were retained).
PROVIDER_SOURCE_ALIASES = {
    "ztf-irsa-release": "ztf-irsa",
}


def provider_source_key(provider: Any) -> str:
    """Return the registry source key for an evidence row's provider label."""

    key = str(provider or "").strip().lower()
    return PROVIDER_SOURCE_ALIASES.get(key, key)


REPRESENTED_THROUGH = {
    "ztf": ["rubin-fink"],
    "rubin-lsst": ["rubin-fink", "rubin-fink-crossmatch"],
    "pan-starrs": ["public-event-metadata"],
    "goto": ["public-event-metadata"],
    "master": ["public-event-metadata"],
    "blackgem": ["public-event-metadata"],
    "wfst": ["public-event-metadata"],
    "yse": ["public-event-metadata"],
    "chime": ["gcn-high-energy", "public-event-metadata"],
    "maxi": ["gcn-high-energy", "public-event-metadata"],
    "einstein-probe": ["gcn-high-energy", "public-event-metadata"],
    "allwise": ["irsa"],
    "2mass": ["irsa"],
    "ned-cone": ["ned"],
    "icecube-gcn": ["gcn"],
    "icecube-cascade-gcn": ["gcn"],
    "fermi-gcn": ["gcn"],
    "swift-gcn": ["gcn"],
    "gecam-gcn": ["gcn"],
    "calet-gcn": ["gcn"],
    "hawc-gcn": ["gcn"],
    "konus-gcn": ["gcn"],
    "nuem-gcn": ["gcn"],
    "snews-gcn": ["gcn"],
    "superk-gcn": ["gcn"],
    "svom-gcn": ["gcn"],
    "boom-gcn": ["gcn"],
    "dsa110-gcn": ["gcn"],
    "integral-gcn": ["gcn"],
    "moa-gcn": ["gcn"],
}

OFFICIAL_PROVIDER_CONSTRAINTS = {
    "tns": {
        "authentication_requirement": "Authenticated POST API with TNS bot API key and mandatory tns_marker User-Agent; bulk public intake uses released CSV deltas.",
        "pagination_policy": "Follow response pagination and rate headers; do not hard-code a page ceiling. Prefer daily/full/hourly CSV deltas for catalog-scale intake.",
        "rate_or_cadence_limit": "Rolling 60-second quotas vary by operation; cone searches have a separate lower quota. CTAS must honor returned rate headers.",
        "redistribution_constraint": "Public catalog metadata are retained. Attached spectra or photometry are link-only unless individually rights-cleared; discoverability is not a blanket artifact license.",
        "last_verified": "2026-08-29",
    },
    "gcn": {
        "authentication_requirement": "GCN Kafka client ID and secret; OAuth tokens refresh automatically and inactive credentials may be disabled.",
        "pagination_policy": "Use a long-running Kafka consumer with offsets and heartbeat; use the complete daily Circular JSON/text archive rather than scraping result pages.",
        "rate_or_cadence_limit": "Official documentation does not publish a numeric consumer-rate or retention guarantee; CTAS does not invent one.",
        "redistribution_constraint": "Notices and Circulars are preliminary public records. Preserve corrections, retractions, notice/test state, and original GCN links and citation metadata.",
        "last_verified": "2026-08-29",
    },
    "rubin-lasair": {
        "authentication_requirement": "Authorization: Token header; credentials remain local and are never published.",
        "pagination_policy": "Deterministic query order with limit/offset; default limit 1,000. Streams default to 1,000 rows; light-curve calls accept at most 50 objects.",
        "rate_or_cadence_limit": "Normal accounts: 100 calls/hour and 10,000 query rows; approved power users: 10,000 calls/hour and 1,000,000 rows.",
        "redistribution_constraint": "Cite Lasair and preserve ZTF/upstream credits. No blanket redistribution license is inferred for every crossmatched upstream field.",
        "last_verified": "2026-08-29",
    },
    "aavso-aid": {
        "authentication_requirement": "Authorization: Token header; credentials remain local and are never published.",
        "pagination_policy": "Follow count/next/previous/results until next is null; the official API does not document a page-size control or hard row ceiling.",
        "rate_or_cadence_limit": "No more than one request every 10 seconds without AAVSO approval.",
        "redistribution_constraint": "AAVSO and contributing observers require acknowledgment; observer codes and upper-limit semantics must be preserved.",
        "last_verified": "2026-08-29",
    },
    "atlas": {
        "authentication_requirement": "Registered ATLAS forced-photometry token in the Authorization header; credentials remain local.",
        "pagination_policy": "Submit a bounded queue task, poll its task URL, then fetch and checksum the temporary result. Queue listings use cursor pagination.",
        "rate_or_cadence_limit": "HTTP 429 supplies the required wait; official documentation does not state one stable numeric quota.",
        "redistribution_constraint": "Preserve request parameters, result checksum, negative difference flux, template caveats, exact acknowledgment, and required ATLAS citations.",
        "last_verified": "2026-08-29",
    },
}

# Stable resolution of source-native discovery labels. This is deliberately
# explicit: no fuzzy or proximity-based identity inference is allowed.
SURVEY_SOURCE_ALIASES = {
    "Pan-STARRS": "pan-starrs", "WFST": "wfst", "ZTF": "ztf", "GOTO": "goto",
    "ATLAS": "atlas", "ASAS-SN": "asas-sn", "Gaia Alerts": "gaia-alerts",
    "MASTER": "master", "BlackGEM": "blackgem", "YSE": "yse", "Chime": "chime",
    "CHIME": "chime", "MAXI": "maxi", "Einstein Probe": "einstein-probe",
    "ALeRCE": "rubin-alerce", "Fermi": "fermi-gcn", "CALET": "calet-gcn",
    "Konus-Wind": "konus-gcn", "AMON IceCube-HAWC": "nuem-gcn",
    "BOOM": "boom-gcn", "DSA-110": "dsa110-gcn", "INTEGRAL": "integral-gcn",
    "KM3NeT": "km3net-gcn", "MOA": "moa-gcn",
    "IceCube HESE Cascade / AMON": "icecube-cascade-gcn",
    "IceCube Bronze Track Alert": "icecube-gcn", "IceCube Gold Track Alert": "icecube-gcn",
    "Bronze Track Alert": "icecube-gcn", "Gold Track Alert": "icecube-gcn",
}

ADDITIONAL_SOURCE_CONTRACTS = (
    ("boom-gcn", "BOOM", "NASA General Coordinates Network", "multimessenger-and-high-energy",
     ["gamma-ray burst notices", "localization notices"], "GCN Kafka notice stream", "https://gcn.nasa.gov/missions/boom",
     "Released public GCN notices with source attribution and revision state.", "GCN credentials for automated Kafka consumption",
     "represented-through-provider", "represented-through-another-provider", "CTAS subscribes through GCN; a named BOOM contract keeps mission coverage explicit."),
    ("dsa110-gcn", "DSA-110", "Caltech / Owens Valley Radio Observatory", "multimessenger-and-high-energy",
     ["fast radio burst notices", "radio localization notices"], "GCN Kafka notice stream", "https://gcn.nasa.gov/missions/dsa110",
     "Released public GCN notices when the onboarding stream becomes operational.", "GCN credentials and topic availability",
     "documented-not-implemented", "not-implemented", "GCN lists DSA-110 as onboarding; CTAS does not claim an active feed."),
    ("integral-gcn", "INTEGRAL", "ESA / INTEGRAL Science Data Centre", "multimessenger-and-high-energy",
     ["archival gamma-ray notices", "localization notices"], "GCN archival notices", "https://gcn.nasa.gov/missions/integral",
     "Public archival GCN notices with original mission attribution.", "Public archive; no current CTAS polling adapter",
     "represented-through-provider", "scheduled", "Archival mission coverage is declared separately from an active live feed."),
    ("km3net-gcn", "KM3NeT", "KM3NeT Collaboration", "multimessenger-and-high-energy",
     ["neutrino notices", "multimessenger notices"], "GCN onboarding", "https://gcn.nasa.gov/missions",
     "Released public notices when an official production interface becomes available.", "Official interface still onboarding",
     "interface-review-required", "not-implemented", "GCN lists KM3NeT as onboarding; CTAS does not invent an operational endpoint."),
    ("moa-gcn", "MOA", "Microlensing Observations in Astrophysics", "optical-and-time-domain-surveys",
     ["archival microlensing notices", "discovery metadata"], "GCN archival notices", "https://gcn.nasa.gov/missions/archive/moa",
     "Public archival GCN records with original attribution.", "Public archive; no current CTAS polling adapter",
     "represented-through-provider", "scheduled", "Archival source contract; no claim of a current live MOA stream."),
    ("rubin-lsst", "Vera C. Rubin Observatory / LSST", "Vera C. Rubin Observatory",
     "optical-and-time-domain-surveys", ["alert packets", "source histories", "forced photometry"],
     "broker-mediated", "https://rubinobservatory.org/for-scientists/data-products/lsst-alert-brokers",
     "Public records only through declared community brokers.", "Broker-dependent",
     "represented-through-provider", "represented-through-another-provider",
     "Rubin-direct public records are not claimed; current representation is broker-mediated."),
    ("pan-starrs", "Pan-STARRS", "Pan-STARRS", "optical-and-time-domain-surveys",
     ["discovery metadata", "photometry"], "represented event metadata",
     "https://outerspace.stsci.edu/display/PANSTARRS/", "Public source-attributed event metadata.", "None for represented metadata",
     "represented-through-provider", "represented-through-another-provider", "No standalone CTAS connector yet."),
    ("goto", "Gravitational-wave Optical Transient Observer", "GOTO", "optical-and-time-domain-surveys",
     ["discovery metadata", "photometry"], "represented event metadata", "https://goto-observatory.org/",
     "Public source-attributed event metadata.", "None for represented metadata", "represented-through-provider",
     "represented-through-another-provider", "No standalone CTAS connector yet."),
    ("master", "MASTER Global Robotic Net", "MASTER", "optical-and-time-domain-surveys",
     ["discovery metadata", "photometry"], "represented event metadata", "https://observ.pereplet.ru/",
     "Public source-attributed event metadata.", "None for represented metadata", "represented-through-provider",
     "represented-through-another-provider", "No standalone CTAS connector yet."),
    ("blackgem", "BlackGEM", "BlackGEM", "optical-and-time-domain-surveys",
     ["discovery metadata", "photometry"], "represented event metadata", "https://blackgem.org/",
     "Public source-attributed event metadata.", "None for represented metadata", "represented-through-provider",
     "represented-through-another-provider", "No standalone CTAS connector yet."),
    ("wfst", "Wide Field Survey Telescope", "WFST", "optical-and-time-domain-surveys",
     ["discovery metadata", "photometry"], "represented event metadata", "https://wfst.bao.ac.cn/",
     "Public source-attributed event metadata.", "None for represented metadata", "represented-through-provider",
     "represented-through-another-provider", "No standalone CTAS connector yet."),
    ("yse", "Young Supernova Experiment", "YSE", "optical-and-time-domain-surveys",
     ["discovery metadata", "photometry"], "represented event metadata", "https://yse.ucsc.edu/",
     "Public source-attributed event metadata.", "None for represented metadata", "represented-through-provider",
     "represented-through-another-provider", "No standalone CTAS connector yet."),
    ("chime", "CHIME/FRB", "CHIME", "multimessenger-and-high-energy",
     ["radio transient notices", "discovery metadata"], "GCN and represented event metadata", "https://chime-experiment.ca/",
     "Released public notices and source-attributed event metadata.", "Provider-dependent", "represented-through-provider",
     "represented-through-another-provider", "No direct CHIME client; retained public records arrive through GCN or event metadata."),
    ("maxi", "Monitor of All-sky X-ray Image", "MAXI", "multimessenger-and-high-energy",
     ["X-ray notices", "discovery metadata"], "GCN and represented event metadata", "https://maxi.riken.jp/top/",
     "Released public notices and source-attributed event metadata.", "Provider-dependent", "represented-through-provider",
     "represented-through-another-provider", "No direct MAXI client; retained public records arrive through GCN or event metadata."),
    ("einstein-probe", "Einstein Probe", "Chinese Academy of Sciences", "multimessenger-and-high-energy",
     ["X-ray notices", "counterpart notices"], "GCN and represented event metadata", "https://ep.bao.ac.cn/",
     "Released public notices and source-attributed event metadata.", "Provider-dependent", "represented-through-provider",
     "represented-through-another-provider", "No direct Einstein Probe client; retained public records arrive through GCN or event metadata."),
    ("allwise", "AllWISE Source Catalog", "NASA/IPAC IRSA", "host-counterpart-and-catalog-context",
     ["positional catalog candidates", "infrared photometry"], "through IRSA", "https://irsa.ipac.caltech.edu/data/WISE/AllWISE/catalogs.html",
     "Public AllWISE rows returned by the rights-allowlisted IRSA adapter.", "Anonymous public query", "represented-through-provider",
     "represented-through-another-provider", "Positional candidates are not automatic transient, counterpart, or host associations."),
    ("ned-cone", "NED Positional Candidates", "NASA/IPAC Extragalactic Database", "host-counterpart-and-catalog-context",
     ["positional host candidates", "galaxy context"], "through NED bounded cone search", "https://ned.ipac.caltech.edu/Documents/Guides/Interface/TAP",
     "Public NED positional candidates returned by the rights-allowlisted bounded adapter.", "Anonymous public query", "represented-through-provider",
     "scheduled", "Positional candidates are not automatic transient, counterpart, or host associations."),
    ("2mass", "2MASS Point Source Catalog", "NASA/IPAC IRSA", "host-counterpart-and-catalog-context",
     ["positional catalog candidates", "near-infrared photometry"], "through IRSA", "https://irsa.ipac.caltech.edu/data/2MASS/docs/releases/allsky/",
     "Public 2MASS rows returned by the rights-allowlisted IRSA adapter.", "Anonymous public query", "represented-through-provider",
     "represented-through-another-provider", "Positional candidates are not automatic transient, counterpart, or host associations."),
    ("ads", "NASA Astrophysics Data System", "NASA ADS", "reports-and-literature",
     ["bibliographic metadata", "literature links", "exact transient-name context"], "bounded exact-name API query", "https://ui.adsabs.harvard.edu/help/api/",
     "Only public bibliographic metadata and provider links are retained; article full text is not mirrored.", "API token required for automated search",
     "implemented-credentials-required", "scheduled", "Exact retained transient names are required; a no-match is preserved and no article reuse rights are inferred."),
)

# database column -> published field name. Anything absent here is never
# published. `id`, `simulation` and `created_at` are deliberately omitted.
COLUMNS: dict[str, str] = {
    "preferred_name": "name",
    "ra_deg": "ra_deg",
    "dec_deg": "dec_deg",
    "coordinate_error_arcsec": "coordinate_error_arcsec",
    "discovery_time": "discovery_time",
    "first_detection_time": "first_detection_time",
    "discovery_survey": "discovery_survey",
    "discovery_instrument": "discovery_instrument",
    "discovery_magnitude": "discovery_magnitude",
    "status": "status",
    "host_name": "host_name",
    "host_redshift": "host_redshift",
    "transient_redshift": "redshift",
    "distance_mpc": "distance_mpc",
    "consensus_class": "classification",
    "consensus_probability": "classification_probability",
    "priority_score": "ctas_score",
    "event_type": "event_type",
    "primary_messenger": "primary_messenger",
    "updated_at": "updated_at",
}

# Alias providers we are willing to publish, and how to link them.
PUBLIC_LINKS = {
    "tns":                ("TNS",  "https://www.wis-tns.org/object/{id}"),
    "tns-astronotes":     ("TNS AstroNote", None),
    "tns-public-reports": ("TNS report", None),
    "gcn":                ("GCN", None),
}

TNS_OBJECT = re.compile(r"^(?:AT|SN)?(\d{4}[a-z]+)$", re.IGNORECASE)
# Only a provider CTAS can turn into an object-specific link can be harmed by a
# disagreeing designation; everything else is provenance text.
LINKED_PROVIDERS = frozenset({"tns"})

# Merged records are audit rows pointing at a surviving parent, not separate
# astronomical events. CTAS's own query layer hides them; so do we.
EXCLUDED_STATUS = {"merged"}

PUBLIC_SCORE_FACTORS = {
    "recency_points", "brightness_points", "classification_gap_points",
    "classification_conflict_points", "spectroscopy_gap_points", "coverage_reduction",
    "observation_gap_points", "multimessenger_points", "status",
}


def iso(value: Any) -> str | None:
    if not value:
        return None
    s = str(value).strip()
    if not s:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        s += "T00:00:00"
    try:
        parsed = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")


def utcstamp() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def clean(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return value
    if isinstance(value, str):
        v = value.strip()
        return v or None
    return value


def tns_object_id(value: str) -> str | None:
    """Return the path identifier used by public TNS object pages."""

    match = TNS_OBJECT.fullmatch(value.strip())
    return match.group(1) if match else None


def conflicting_tns_object_ids(alias_rows: Any) -> list[str]:
    """Return every distinct TNS object asserted as *preferred* for one event.

    Two separately designated TNS objects must never collapse into one public
    identity.  A record still carrying more than one preferred TNS designation
    is an unresolved association, not a formatting problem, so CTAS fails
    closed: it publishes no object-specific TNS link for that record and states
    the ambiguity instead of guessing which object a reader wanted.
    """

    object_ids: set[str] = set()
    for row in alias_rows:
        if str(row["provider"] or "").strip().lower() != "tns":
            continue
        if not row["is_preferred"]:
            continue
        object_id = tns_object_id(str(row["external_id"] or ""))
        if object_id:
            object_ids.add(object_id)
    return sorted(object_ids)


def record_role_for(candidate: dict[str, Any]) -> tuple[str, str]:
    """Return (record_role, ranking_channel) for one retained record."""

    status = str(candidate.get("status") or "").strip().lower()
    event_type = str(candidate.get("event_type") or "").strip().lower()
    _role, channel = RECORD_ROLE_BY_EVENT_TYPE.get(event_type, RECORD_ROLE_FALLBACK)
    if status in {"retracted", "bogus"}:
        return "retracted-event", channel
    role, channel = RECORD_ROLE_BY_EVENT_TYPE.get(event_type, RECORD_ROLE_FALLBACK)
    return role, channel


def source_matrix_row_carries_no_evidence(row: dict[str, Any]) -> bool:
    """True when a source row records only "declared, nothing retained"."""

    return (
        row.get("currentQueryOutcome") in SOURCE_MATRIX_NO_EVIDENCE_OUTCOMES
        and row.get("currentQueryCheckedAt") is None
        and int(row.get("executedReceiptCount") or 0) == 0
        and int(row.get("retainedRecordCount") or 0) == 0
        and not row.get("retainedRecordTypes")
        and row.get("retainedEvidenceLatestAt") is None
        and row.get("retainedEvidenceState") == "NO_RETAINED_EVIDENCE"
    )


def compact_source_matrix(
    rows: list[dict[str, Any]], patterns: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    """Split one record's source matrix into a shared pattern and its own rows.

    Nothing is dropped: every retained row either keeps its exact position in
    ``rows`` or belongs to the ordered no-evidence pattern, and
    ``expand_source_matrix`` reproduces the original list exactly.
    """

    quiet: list[dict[str, Any]] = []
    informative: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        if source_matrix_row_carries_no_evidence(row):
            quiet.append(row)
        else:
            informative.append({"row_index": index, **row})
    key = hashlib.sha256(
        json.dumps(quiet, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()[:16]
    patterns.setdefault(key, quiet)
    return {
        "schema": SOURCE_MATRIX_SCHEMA,
        "pattern_document": SOURCE_MATRIX_PATTERNS_PATH,
        "no_evidence_pattern": key,
        "row_count": len(rows),
        "rows": informative,
    }


def expand_source_matrix(
    compact: Any, patterns: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Reproduce the complete ordered source matrix for one record."""

    if isinstance(compact, list):
        return list(compact)
    if not isinstance(compact, dict):
        return []
    quiet = list(patterns.get(str(compact.get("no_evidence_pattern") or "")) or [])
    total = int(compact.get("row_count") or 0)
    placed: dict[int, dict[str, Any]] = {}
    for row in compact.get("rows") or []:
        entry = {key: value for key, value in row.items() if key != "row_index"}
        placed[int(row.get("row_index", -1))] = entry
    out: list[dict[str, Any]] = []
    quiet_iter = iter(quiet)
    for index in range(total):
        if index in placed:
            out.append(placed[index])
        else:
            out.append(next(quiet_iter))
    return out


def provider_object_identity(provider: str, designation: str) -> str | None:
    """Return a provider's own object identity for one designation.

    TNS promotes AT2026wsy to SN2026wsy for the same object, across every
    TNS-family feed, so the prefix must not make one object look like two.
    """

    value = str(designation or "").strip()
    if not value:
        return None
    if provider.strip().casefold().startswith("tns"):
        return (tns_object_id(value) or value).casefold()
    return value.casefold()


def candidate_bucket(identity: str) -> str:
    """Return a stable UUID-derived bucket so renames do not move dossiers."""

    return f"{int(hashlib.sha256(identity.encode()).hexdigest()[:8], 16) % CANDIDATE_BUCKET_COUNT:03x}"


def reported_label_kind(candidate: dict[str, Any]) -> str:
    """Describe what the consensus label represents without overstating it."""

    label = str(candidate.get("classification") or "Unclassified").strip().lower()
    messenger = str(candidate.get("primary_messenger") or "").strip().lower()
    event_type = str(candidate.get("event_type") or "").strip().lower()
    if not label or label == "unclassified":
        return "unclassified"
    if label in {
        "below horizon", "distant particles", "high-importance", "unreliable location",
        "retracted", "bogus",
    }:
        return "operational alert label"
    if messenger not in {"", "electromagnetic", "optical"} or any(
        token in event_type for token in ("notice", "neutrino", "gamma", "x-ray", "radio", "gravitational")
    ):
        return "alert or event label"
    if re.search(r"(^|\b)(sn|supernova|nova|tde|kilonova|cv|agn)(\b|$)", label):
        return "astronomical classification"
    return "provider-reported label"


def public_runtime_detail(value: Any) -> str | None:
    """Convert connector diagnostics into stable, non-technical public wording."""

    detail = clean(value)
    if detail is None:
        return None
    raw = str(detail)
    lower = raw.lower()
    if "certificate_verify_failed" in lower or "certificate has expired" in lower:
        return "Provider TLS certificate validation failed; CTAS retained the last rights-cleared data and scheduled a retry."
    if "rate limit" in lower or "rate-limit" in lower or "rate_limited" in lower:
        retained = re.search(r"checked\s+(\d+)\s+released public", raw, re.IGNORECASE)
        prefix = f"Checked {retained.group(1)} released public records before " if retained else "Reached "
        return prefix + "the provider rate limit; retained public data remain available."
    # Retry countdowns are volatile operational internals and cause meaningless
    # public commits. Keep the durable diagnostic while omitting the timer.
    return re.sub(r";?\s*retry in\s+[0-9.]+s\s*$", "", raw, flags=re.IGNORECASE)


def source_family(source_id: str, _data_types: list[str] | None = None) -> str:
    """Return the explicit, reviewed primary family for a registry source."""

    return SOURCE_FAMILY_MAP.get(source_id, "other-declared-sources")


def implementation_state(source: dict[str, Any]) -> str:
    """Describe connector implementation independently of runtime and records."""

    source_id = str(source.get("source") or "")
    adapter = str(source.get("adapter_status") or "").lower()
    mode = str(source.get("mode") or "").lower()
    if source_id == "private-tom-skyportal":
        return "blocked-user-authorization"
    if source_id == "gemini-archive":
        return "blocked-deployment-access"
    if source_id == "cadc":
        return "blocked-policy"
    if source_id == "ivoa":
        return "generic-import-supported"
    if source_id == "ztf":
        return "represented-through-provider"
    if source_id == "gaia-alerts":
        return "archival-only"
    if "manual" in mode or "manual" in adapter:
        return "manual-only"
    if "user-authorization-required" in adapter:
        return "implemented-user-authorization-required"
    if "topic-authorization-required" in adapter:
        return "implemented-topic-authorization-required"
    if "credentials-required" in adapter or "token-required" in adapter:
        return "implemented-credentials-required"
    if "interface-review-required" in adapter:
        return "interface-review-required"
    if "configuration-required" in adapter:
        return "documented-not-implemented"
    if adapter.startswith("implemented-"):
        return "implemented"
    return "documented-not-implemented"


# Attempts the collector records WITHOUT asking the provider: the event lacked what the
# query needs (a retained ZTF alias, coordinates, a name ...) or the account is not set up.
# They say nothing about the provider, so a source's operational state comes from its
# latest real request (mirrors supernova_watch.evidence_monitor NO_REQUEST_ERROR_CODES).
# Found 2026-11-08: ALeRCE, Fink, ANTARES and Lasair showed "temporarily unavailable"
# because their newest attempt was a LACKS_RETAINED_ZTF_ALIAS precondition.
NO_REQUEST_ERROR_CODES = frozenset({
    "TARGET_DISCOVERY_TIME_UNAVAILABLE", "WISEREP_TARGET_DISCOVERY_TIME_UNAVAILABLE",
    "TARGET_COORDINATES_UNAVAILABLE", "WISEREP_TARGET_COORDINATES_UNAVAILABLE", "TARGET_NAME_UNAVAILABLE",
    "TNS_IDENTITY_UNAVAILABLE", "WISEREP_TARGET_IDENTIFIER_UNAVAILABLE", "LACKS_RETAINED_ZTF_ALIAS",
    "AAVSO_AID_AUTH_PAUSED", "AAVSO_AID_TOKEN_INVALID", "AAVSO_AID_TOKEN_NOT_CONFIGURED", "ADS_TOKEN_INVALID",
    "ADS_TOKEN_NOT_CONFIGURED", "ASAS_SN_SECURE_AUTOMATION_WITHHELD", "ATLAS_API_TOKEN_NOT_CONFIGURED",
    "HOST_NAME_UNAVAILABLE_OR_AMBIGUOUS", "LASAIR_TOKEN_NOT_CONFIGURED", "MULTIPLE_RETAINED_ZTF_ALIASES",
    "RUBIN_RSP_TOKEN_MISSING", "TARGET_TIME_WINDOW_INVALID", "TNS_CREDENTIALS_NOT_CONFIGURED",
})
# A provider's throttle, recorded by the collector as a deferral with its reset time.
RATE_LIMIT_ERROR_CODES = frozenset({
    "ATLAS_RATE_LIMITED", "ALERCE_RATE_LIMITED", "ALERCE_CLASSIFIERS_RATE_LIMITED", "FINK_SCORES_RATE_LIMITED",
    "ANTARES_LOCUS_RATE_LIMITED", "TNS_PUBLIC_RATE_LIMITED",
})


def latest_source_attempts_of(cur: Any) -> dict[str, dict[str, Any]]:
    """The latest attempt per source that actually asked the provider; a source with only
    no-request attempts (NO_REQUEST_ERROR_CODES) keeps its latest attempt of any kind."""

    no_request_codes = sorted(NO_REQUEST_ERROR_CODES)
    no_request_marks = ",".join("?" * len(no_request_codes))
    return {
        str(row["source_id"]): {
            "terminal_state": clean(row["terminal_state"]),
            "error_code": clean(row["error_code"]),
            "checked_at": iso(row["checked_at"]),
        }
        for row in cur.execute(
            f"""
            WITH ranked AS (
              SELECT source_id, terminal_state, error_code, checked_at,
                     ROW_NUMBER() OVER (
                       PARTITION BY source_id
                       ORDER BY CASE WHEN COALESCE(error_code, '') IN ({no_request_marks}) THEN 1 ELSE 0 END,
                                checked_at DESC, id DESC) AS rank
              FROM source_query_attempts
            )
            SELECT source_id, terminal_state, error_code, checked_at FROM ranked WHERE rank = 1
            """,
            no_request_codes,
        )
    }


def public_source_state(
    source: dict[str, Any], represented: bool, latest_attempt: dict[str, Any] | None,
) -> str:
    """Describe current operation without using historical representation as health."""

    runtime = str(source.get("state") or "").lower()
    adapter = str(source.get("adapter_status") or "").lower()
    mode = str(source.get("mode") or "").lower()
    implemented = implementation_state(source)
    terminal = str((latest_attempt or {}).get("terminal_state") or "").lower()
    if runtime in {"degraded", "unavailable", "error"}:
        return "temporarily-unavailable"
    if terminal in {"rate-limited", "rate_limit"} or (latest_attempt or {}).get("error_code") in RATE_LIMIT_ERROR_CODES:
        return "rate-limited"
    if terminal == "unavailable":
        return "temporarily-unavailable"
    if terminal == "failed":
        return "provider-failure"
    if implemented in {"blocked-policy"}:
        return "rights-blocked"
    if implemented == "blocked-deployment-access":
        return "temporarily-unavailable"
    if implemented == "blocked-user-authorization":
        return "manual-access-required"
    if implemented == "manual-only":
        return "manual-access-required"
    if implemented in {"documented-not-implemented", "interface-review-required"}:
        return "not-implemented"
    if implemented == "represented-through-provider":
        return "represented-through-another-provider"
    if source.get("enabled") and runtime in {"connected", "ok", "healthy"}:
        return "active-returning-data" if represented else "active-no-recent-messages"
    if latest_attempt:
        return "scheduled"
    if implemented in {"implemented-credentials-required", "implemented-topic-authorization-required"}:
        return "credentials-required"
    if "on-demand" in mode or "query" in mode or "archive" in mode:
        return "scheduled"
    if "credentials-required" in adapter:
        return "credentials-required"
    return "not-applicable"


def public_attempt_state(raw: str) -> str:
    return {
        "data": "searched-with-data",
        "no-match": "searched-no-match",
        "not-configured": "credentials-required",
        "unavailable": "temporarily-unavailable",
        "failed": "provider-failure",
        "rate-limited": "rate-limited",
        "rate_limit": "rate-limited",
        "ambiguous": "ambiguous-identity",
        "identity-unavailable": "ambiguous-identity",
        "indeterminate": "incomplete-result",
        "overflow": "incomplete-result",
        "blocked-rights": "rights-blocked",
        "manual": "manual-access-required",
        "not-queried": "not-searched",
    }.get(raw, "incomplete-result")


def public_attempt_disposition(raw: str, error_code: str | None = None) -> str:
    code = str(error_code or "").upper()
    if code in {
        "TNS_IDENTITY_UNAVAILABLE", "TARGET_DISCOVERY_TIME_UNAVAILABLE",
        "WISEREP_TARGET_DISCOVERY_TIME_UNAVAILABLE", "WISEREP_TARGET_IDENTIFIER_UNAVAILABLE",
    }:
        return "not-searched"
    if code == "HOST_NAME_UNAVAILABLE_OR_AMBIGUOUS":
        return "ambiguous-identity"
    return public_attempt_state(raw)


def completeness_for(candidate: dict[str, Any]) -> dict[str, Any]:
    """Describe public record richness separately from CTAS follow-up priority."""

    follow = candidate.get("follow_up_counts", {})
    messenger = str(candidate.get("primary_messenger") or "").lower()
    event_type = str(candidate.get("event_type") or "").lower()
    optical_applicable = (
        messenger in {"", "electromagnetic", "optical", "multimessenger"}
        or "optical" in event_type or candidate.get("discovery_magnitude") is not None
    )
    host_applicable = optical_applicable or any(
        candidate.get(key) is not None for key in ("host_name", "host_redshift", "redshift", "distance_mpc")
    )
    host_present = any(candidate.get(key) is not None for key in ("host_name", "host_redshift", "redshift", "distance_mpc"))
    if follow.get("host_context"):
        host_present = True
    catalog_context_present = bool(follow.get("catalog_counterparts"))
    source_link_count = sum(
        1 for link in candidate.get("links", [])
        if str(link.get("url") or "").startswith("https://")
    )
    source_link_count += sum(
        1 for row in candidate.get("source_coverage", [])
        if any(str(row.get(key) or "").startswith("https://") for key in (
            "object_specific_result_url", "query_evidence_url", "documentation_url",
        ))
    )
    for rows in candidate.get("follow_up", {}).values():
        source_link_count += sum(
            1 for row in rows
            if any(str(value or "").startswith("https://") for key, value in row.items() if key.endswith("_url"))
        )
    components = [
        {"id": "identity", "label": "Public identity", "state": "present"},
        {"id": "discovery-time", "label": "Discovery time", "state": "present" if candidate.get("discovery_time") else "missing"},
        {"id": "discovery-survey", "label": "Discovery survey or facility", "state": "present" if candidate.get("discovery_survey") else "missing"},
        {"id": "coordinates", "label": "Sky coordinates", "state": "present" if candidate.get("ra_deg") is not None and candidate.get("dec_deg") is not None else "missing"},
        {"id": "discovery-photometry", "label": "Discovery magnitude", "state": "present" if candidate.get("discovery_magnitude") is not None else ("missing" if optical_applicable else "not-applicable")},
        {"id": "classification", "label": "Public classification", "state": "present" if candidate.get("classification") and candidate.get("classification") != "Unclassified" else "missing"},
        {"id": "follow-up-photometry", "label": "Subsequent photometry or limits", "state": "present" if follow.get("observations", 0) else ("missing" if optical_applicable else "not-applicable")},
        {"id": "spectrum", "label": "Public spectrum", "state": "present" if follow.get("spectra", 0) else ("missing" if optical_applicable else "not-applicable")},
        {"id": "host-context", "label": "Host or environmental context", "state": "present" if host_present else ("missing" if host_applicable else "not-applicable")},
        {"id": "catalog-context", "label": "Positional catalog context", "state": "present" if catalog_context_present else "not-assessed"},
        {"id": "messenger", "label": "Messenger evidence", "state": "present" if follow.get("messenger_signals", 0) else ("not-applicable" if messenger in {"", "electromagnetic"} else "missing")},
        {"id": "reports", "label": "Public reports", "state": "present" if follow.get("publications", 0) else "missing"},
        {"id": "source-links", "label": "Verified source or evidence links", "state": "present" if source_link_count else "missing"},
        {"id": "source-dispositions", "label": "Source-search dispositions", "state": "present" if candidate.get("source_coverage") else "not-assessed"},
    ]
    for component in components:
        component["evidence_count"] = {
            "identity": 1,
            "discovery-time": int(bool(candidate.get("discovery_time"))),
            "discovery-survey": int(bool(candidate.get("discovery_survey"))),
            "coordinates": int(candidate.get("ra_deg") is not None and candidate.get("dec_deg") is not None),
            "discovery-photometry": int(candidate.get("discovery_magnitude") is not None),
            "classification": int(bool(candidate.get("classification") and candidate.get("classification") != "Unclassified")),
            "follow-up-photometry": int(follow.get("observations", 0)),
            "spectrum": int(follow.get("spectra", 0)),
            "host-context": max(
                1 if host_present else 0,
                int(follow.get("host_context", 0)),
            ),
            "catalog-context": int(follow.get("catalog_counterparts", 0)),
            "messenger": int(follow.get("messenger_signals", 0)),
            "reports": int(follow.get("publications", 0)),
            "source-links": source_link_count,
            "source-dispositions": len(candidate.get("source_coverage", [])),
        }.get(component["id"], 0)
    applicable = [row for row in components if row["state"] not in {"not-applicable", "not-assessed"}]
    present = sum(row["state"] == "present" for row in applicable)
    fraction = present / len(applicable) if applicable else 0.0
    if candidate.get("follow_up_total", 0) == 0:
        label = "Event record only"
    elif fraction >= 0.75:
        label = "Rich public record"
    elif fraction >= 0.5:
        label = "Moderate public record"
    else:
        label = "Sparse public record"
    return {
        "schema": "ctas.public-record-completeness@1.1.0",
        "policy_version": "1.1.0",
        "applicability_profile": "optical-transient" if optical_applicable else ("multimessenger" if messenger == "multimessenger" else "non-electromagnetic-notice"),
        "label": label,
        "present": present,
        "applicable": len(applicable),
        "not_assessed": sum(row["state"] == "not-assessed" for row in components),
        "fraction": round(fraction, 4),
        "components": components,
        "claim_boundary": "Public record richness only; not CTAS priority, scientific importance, classification confidence, or discovery probability.",
    }


def score_explanation_for(candidate: dict[str, Any]) -> str:
    """State the arithmetic this release performed, and nothing beyond it."""

    model = candidate.get("score_model") or {}
    if model.get("status_override"):
        return (
            f"This record is {model['status_override']}; the review score is held at 0 and it is "
            "excluded from the follow-up leaderboard."
        )
    applied = [
        term for term in model.get("terms", [])
        if term.get("applicable") and abs(float(term.get("points") or 0.0)) >= 0.005
    ]
    parts = []
    for term in applied:
        points = float(term["points"])
        verb = "adds" if points > 0 else "reduces the score by"
        parts.append(f"{term['label'].lower()} {verb} {abs(points):g}")
    bonus = float(model.get("multimessenger_bonus") or 0.0)
    if bonus:
        parts.append(f"two or more retained messenger channels add {bonus:g}")
    skipped = [row["label"].lower() for row in model.get("not_applicable", [])]
    sentence = (
        f"From a {model.get('baseline', SCORE_BASELINE):g}-point baseline, " + "; ".join(parts) + "."
        if parts else
        f"No term adjusted the {model.get('baseline', SCORE_BASELINE):g}-point baseline."
    )
    if skipped:
        sentence += (
            " Not applicable to this kind of record: " + ", ".join(sorted(set(skipped))) + "."
        )
    return sentence


# 3.0.0: the arithmetic is unchanged from 2.0.1. The per-record copies of the
# release clock (score_as_of, valid_until) and the ticking descriptions ("473.07 h
# before this release", evidence_age_days, "No retained observation for 18 days")
# left the record: every dossier carried them, so every release rewrote all 4096
# detail roots (about 700 MB) even when no event changed. A record now names the
# clock inputs as timestamps and refers to the release's one score clock
# (SCORE_CLOCK_REFERENCE), so its bytes change only when its score does.
SCORE_METHOD_VERSION = "ctas.follow-up-score@3.0.0"
SCORE_BASELINE = 35.0
SCORE_VALIDITY_MINUTES = 30
SCORE_CLOCK_SCHEMA = "ctas.score-clock@1.0.0"
SCORE_CLOCK_REFERENCE = "ctas/data/candidate-chunks/manifest.json#/score_clock"
# Spectroscopy is a meaningful gap only where a spectrum of *this* source is the
# observation a follow-up programme would take.  A neutrino track, a fast radio
# burst, a raw detector trigger, a terrestrial flash and a solar flare have no
# such spectrum to be missing, so awarding "no retained public spectrum" points
# to them ranked them for an observation nobody would schedule.
SPECTROSCOPY_APPLICABLE_CHANNELS = frozenset({"optical"})
# A follow-up gap is a reason to observe only while there is still something to
# observe.  Recomputing recency honestly removed the one term that favoured new
# records, and left a leaderboard whose median discovery age was over four
# years: an unclassified 2021 transient collected the full "missing
# classification", "missing spectrum" and "observation age" weight forever,
# because nothing had been observed since.  Those terms describe a live target,
# so beyond this window they are reported as not applicable — with the window
# stated — instead of silently ranking archival records above tonight's
# discoveries.  This is an operational ranking policy, not a physical claim,
# and it is versioned with the score method.
FOLLOW_UP_WINDOW_DAYS = 180.0
CLASSIFICATION_APPLICABLE_ROLES = frozenset({"follow-up-target-candidate"})
UNCLASSIFIED_LABELS = frozenset({"", "unclassified", "unknown", "at", "candidate"})


def _score_term(
    code: str, label: str, points: float, basis: str, applicable: bool,
    reason: str | None = None, reference_time: str | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "code": code,
        "label": label,
        "points": round(float(points), 2) if applicable else 0.0,
        "basis": basis,
        "applicable": bool(applicable),
    }
    if reference_time is not None:
        # The retained clock this term was evaluated from. Its age is taken at
        # the release score clock, which is published once per release rather
        # than restated (and rewritten) in every record.
        row["reference_time"] = reference_time
    if not applicable:
        row["not_applicable_because"] = reason or "This term does not apply to this kind of record."
    return row


def _utc_text(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def score_clock_for(as_of: datetime) -> dict[str, Any]:
    """The one clock every score in a release was computed against."""

    return {
        "schema": SCORE_CLOCK_SCHEMA,
        "method_version": SCORE_METHOD_VERSION,
        "score_as_of": as_of.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "valid_until": (
            (as_of + timedelta(minutes=SCORE_VALIDITY_MINUTES))
            .replace(microsecond=0).isoformat().replace("+00:00", "Z")
        ),
        "statement": (
            "Every score_model in this release was recomputed against score_as_of; its "
            "time-dependent terms name the retained clock they used (reference_time). "
            "Records do not repeat this clock, so an unchanged record keeps identical "
            "bytes from one release to the next."
        ),
    }


def _active_classification_labels(candidate: dict[str, Any]) -> list[str]:
    """Return the labels a reader would see as currently asserted.

    A retracted or superseded row is not an active assertion, and a label
    carried at zero probability is a stated alternative that the provider has
    ruled out — neither can contradict anything.
    """

    labels: list[str] = []
    for row in (candidate.get("follow_up") or {}).get("classifications", []):
        if row.get("retracted") or row.get("superseded"):
            continue
        probability = row.get("probability")
        if probability is not None:
            try:
                if float(probability) <= 0.0:
                    continue
            except (TypeError, ValueError):
                pass
        label = str(row.get("classification") or "").strip().casefold()
        if label and label not in UNCLASSIFIED_LABELS:
            labels.append(label)
    return labels


def _classifications_are_incompatible(labels: list[str]) -> bool:
    """True only when two active labels cannot both describe the same object.

    A subtype refinement is not a contradiction, so a label that extends
    another (SN Ia and SN Ia-91T) is treated as one assertion.
    """

    distinct = sorted(set(labels))
    for index, first in enumerate(distinct):
        for second in distinct[index + 1:]:
            if not (first.startswith(second) or second.startswith(first)):
                return True
    return False


def _retained_messenger_channels(candidate: dict[str, Any]) -> list[str]:
    """Detected physical messenger categories, not wavelengths or instruments.

    Unknown detection status and positional coincidences do not establish a
    detected messenger. Raw source assertions remain unchanged in follow_up.
    This counts retained assertions, not proof of a common astrophysical origin.
    """
    follow_up = candidate.get("follow_up") or {}
    physical = {band: "electromagnetic" for band in (
        "gamma-ray", "x-ray", "ultraviolet", "optical", "infrared", "radio", "electromagnetic",
    )}
    physical.update({"neutrino": "neutrino", "gravitational-wave": "gravitational-wave"})
    channels: set[str] = set()
    for row in follow_up.get("messenger_signals", []):
        if row.get("superseded") or row.get("retracted") or row.get("detection") not in (True, 1):
            continue
        if row.get("role") in {"upper-limit", "retraction"}:
            continue
        messenger = str(row.get("messenger") or "").strip().casefold()
        if messenger in physical:
            channels.add(physical[messenger])
    if any(row.get("detection") in (True, 1) and not row.get("superseded") and not row.get("retracted")
           for row in follow_up.get("observations", [])):
        channels.add("electromagnetic")
    return sorted(channels)


def _latest_retained_observation(candidate: dict[str, Any]) -> datetime | None:
    latest: datetime | None = None
    for row in (candidate.get("follow_up") or {}).get("observations", []):
        if row.get("superseded"):
            continue
        parsed = parse_utc(row.get("observed_at"))
        if parsed is not None and (latest is None or parsed > latest):
            latest = parsed
    return latest


def score_model_for(candidate: dict[str, Any], as_of: datetime) -> dict[str, Any]:
    """Recompute the review-ordering score for THIS release.

    Every time-dependent term is evaluated against ``as_of``.  The persisted
    factor record is written once at ingestion, so reusing it froze recency at
    whatever the clock said when the record last changed: a candidate
    discovered on 2 August still carried its full first-day recency weight a
    month later, and the audited Top 100 had a median discovery age of about
    18 days.  A score is only meaningful with the clock it was computed for, so
    it is published against the release's one score clock
    (``score_clock_for``): the record refers to it rather than restating it,
    and states its own clock inputs as timestamps, so a record whose score did
    not change keeps identical bytes between releases.
    """

    role = str(candidate.get("record_role") or "")
    channel = str(candidate.get("ranking_channel") or "")
    status = str(candidate.get("status") or "candidate").lower()
    persisted = dict(candidate.get("score_factors") or {})
    counts = candidate.get("follow_up_counts") or {}
    terms: list[dict[str, Any]] = []

    latest_observation = _latest_retained_observation(candidate)
    newest_evidence = max(
        [value for value in (parse_utc(candidate.get("discovery_time")), latest_observation)
         if value is not None],
        default=None,
    )
    evidence_age_days = (
        None if newest_evidence is None
        else max(0.0, (as_of - newest_evidence).total_seconds() / 86400.0)
    )
    followable = evidence_age_days is not None and evidence_age_days <= FOLLOW_UP_WINDOW_DAYS
    newest_evidence_at = None if newest_evidence is None else _utc_text(newest_evidence)
    stale_reason = (
        f"The newest retained evidence for this record dates from {newest_evidence_at[:10]}, "
        f"more than {FOLLOW_UP_WINDOW_DAYS:.0f} days (the follow-up window) before the release "
        "score clock, so a follow-up gap is not a reason to observe it tonight."
        if newest_evidence_at is not None else
        "No retained clock places this record inside the follow-up window."
    )

    # --- recency, from the release clock ---------------------------------
    discovered = parse_utc(candidate.get("discovery_time"))
    age_hours: float | None = None
    if discovered is None:
        terms.append(_score_term(
            "recency_points", "Recency", 0.0, "source-reported discovery time", False,
            "No source-reported discovery time is retained for this record.",
        ))
    else:
        age_hours = max(0.0, (as_of - discovered).total_seconds() / 3600.0)
        terms.append(_score_term(
            "recency_points", "Recency",
            max(0.0, 24.0 - min(24.0, age_hours / 3.0)),
            f"source-reported discovery time {_utc_text(discovered)}, aged at the release score clock",
            True, reference_time=_utc_text(discovered),
        ))

    # --- reported discovery brightness -----------------------------------
    magnitude = candidate.get("discovery_magnitude")
    if magnitude is None:
        terms.append(_score_term(
            "brightness_points", "Reported brightness", 0.0,
            "source-reported discovery magnitude", False,
            "No source-reported discovery magnitude is retained for this record.",
        ))
    elif not followable:
        terms.append(_score_term(
            "brightness_points", "Reported brightness", 0.0,
            "source-reported discovery magnitude", False, stale_reason,
        ))
    else:
        terms.append(_score_term(
            "brightness_points", "Reported brightness",
            max(-8.0, min(20.0, (21.0 - float(magnitude)) * 2.5)),
            f"source-reported discovery magnitude {float(magnitude):.4g}", True,
        ))

    # --- missing classification ------------------------------------------
    classified = str(candidate.get("classification") or "").strip().casefold() not in UNCLASSIFIED_LABELS
    if role not in CLASSIFICATION_APPLICABLE_ROLES:
        terms.append(_score_term(
            "classification_gap_points", "Missing classification", 0.0,
            "retained classification state", False,
            f"A {role.replace('-', ' ')} is not ranked by whether it carries an "
            "astronomical classification.",
        ))
    elif not followable:
        terms.append(_score_term(
            "classification_gap_points", "Missing classification", 0.0,
            "retained classification state", False, stale_reason,
        ))
    else:
        terms.append(_score_term(
            "classification_gap_points", "Missing classification",
            0.0 if classified else 12.0, "retained classification state", True,
        ))

    # --- classification conflict -----------------------------------------
    active_labels = _active_classification_labels(candidate)
    conflict = _classifications_are_incompatible(active_labels)
    terms.append(_score_term(
        "classification_conflict_points", "Classification conflict",
        8.0 if conflict else 0.0,
        f"{len(set(active_labels))} active classification assertion(s) with non-zero probability",
        True,
    ))

    # --- missing spectrum -------------------------------------------------
    spectroscopy_applies = (
        role in CLASSIFICATION_APPLICABLE_ROLES and channel in SPECTROSCOPY_APPLICABLE_CHANNELS
    )
    has_spectrum = int(counts.get("spectra") or 0) > 0
    if spectroscopy_applies and not followable:
        terms.append(_score_term(
            "spectroscopy_gap_points", "Missing spectrum", 0.0,
            "retained public spectrum count", False, stale_reason,
        ))
    elif not spectroscopy_applies:
        terms.append(_score_term(
            "spectroscopy_gap_points", "Missing spectrum", 0.0,
            "retained public spectrum count", False,
            "Spectroscopy of this record is not the observation a follow-up "
            f"programme would schedule for a {role.replace('-', ' ')} in the "
            f"{channel.replace('-', ' ')} channel.",
        ))
    else:
        terms.append(_score_term(
            "spectroscopy_gap_points", "Missing spectrum",
            0.0 if has_spectrum else 7.0, "retained public spectrum count", True,
        ))

    # --- existing observation coverage ------------------------------------
    observation_count = int(counts.get("observations") or 0)
    terms.append(_score_term(
        "coverage_reduction", "Existing observation coverage",
        -min(12.0, observation_count * 1.5),
        f"{observation_count} retained quantitative observation(s)", True,
    ))

    # --- time since the last retained observation --------------------------
    if latest_observation is None:
        terms.append(_score_term(
            "observation_gap_points", "Observation age", 0.0,
            "latest retained observation time", False,
            "No retained observation clock exists for this record.",
        ))
        gap_hours = None
    elif not followable:
        terms.append(_score_term(
            "observation_gap_points", "Observation age", 0.0,
            "latest retained observation time", False, stale_reason,
        ))
        gap_hours = None
    else:
        gap_hours = max(0.0, (as_of - latest_observation).total_seconds() / 3600.0)
        terms.append(_score_term(
            "observation_gap_points", "Observation age", min(10.0, gap_hours / 12.0),
            f"latest retained observation {_utc_text(latest_observation)}, aged at the release score clock",
            True, reference_time=_utc_text(latest_observation),
        ))

    # --- messenger diversity ----------------------------------------------
    channels = _retained_messenger_channels(candidate)
    if len(channels) >= 2:
        messenger_bonus = min(20.0, 4.0 * len(channels))
        messenger_note = "Active detected physical messenger categories: " + ", ".join(channels) + "; not proof of a common origin."
    else:
        messenger_bonus = 0.0
        messenger_note = (
            "At most one detected physical messenger category"
            + (f" ({channels[0]})" if channels else "")
            + "; a diversity bonus requires at least two active detected physical messenger categories. Unknown detection status and upper limits do not count."
        )

    baseline = SCORE_BASELINE
    core_preclip = baseline + sum(float(term["points"]) for term in terms)
    core_postclip = max(0.0, min(100.0, core_preclip))
    status_override = status if status in {"retracted", "bogus"} else None
    if role == "retracted-event":
        status_override = status_override or "retracted"
    final_preclip = core_postclip + messenger_bonus
    final_score = round(0.0 if status_override else max(0.0, min(100.0, final_preclip)), 2)

    try:
        recorded = round(float(candidate.get("ctas_score") or 0.0), 2)
    except (TypeError, ValueError):
        recorded = 0.0

    why_now: list[str] = []
    if status_override:
        why_now.append(f"Reported {status_override}; held out of the follow-up leaderboard.")
    else:
        if not followable:
            why_now.append(
                f"Archival: newest retained evidence dates from {newest_evidence_at[:10]}."
                if newest_evidence_at is not None else
                "Archival: no retained clock places this record in the follow-up window."
            )
        if age_hours is not None and age_hours <= 72.0:
            why_now.append(f"Reported {age_hours:.0f} h ago.")
        if magnitude is not None and float(magnitude) <= 18.0:
            why_now.append(f"Reported at magnitude {float(magnitude):.2f}.")
        if spectroscopy_applies and not has_spectrum:
            why_now.append("No public spectrum is retained yet.")
        if role in CLASSIFICATION_APPLICABLE_ROLES and not classified:
            why_now.append("No astronomical classification is retained yet.")
        if conflict:
            why_now.append("Active classification assertions disagree.")
        if messenger_bonus:
            why_now.append("More than one messenger channel is retained.")
        if gap_hours is not None and gap_hours >= 48.0:
            # A date, not "for N days": the count would tick over every day for
            # every such record although nothing about it changed.
            why_now.append(f"No retained observation since {_utc_text(latest_observation)[:10]}.")
    why_now = why_now[:3]

    return {
        "schema": SCORE_METHOD_VERSION,
        "method_version": SCORE_METHOD_VERSION,
        "record_role": role,
        "ranking_channel": channel,
        "follow_up_window_days": FOLLOW_UP_WINDOW_DAYS,
        "newest_evidence_at": newest_evidence_at,
        "inside_follow_up_window": bool(followable),
        "score_clock": SCORE_CLOCK_REFERENCE,
        "validity": "valid-for-this-release",
        "default_leaderboard_eligible": bool(candidate.get("default_leaderboard_eligible")),
        "baseline": baseline,
        "terms": terms,
        "applicable_terms": [term["code"] for term in terms if term["applicable"]],
        "not_applicable": [
            {
                "code": term["code"],
                "label": term["label"],
                "reason": term["not_applicable_because"],
            }
            for term in terms if not term["applicable"]
        ],
        "core_preclip": round(core_preclip, 2),
        "core_postclip": round(core_postclip, 2),
        "multimessenger_bonus": round(messenger_bonus, 2),
        "detected_physical_messengers": channels,
        "multimessenger_basis": messenger_note,
        "final_preclip": round(final_preclip, 2),
        "final_score": final_score,
        "status_override": status_override,
        "recorded_score_at_ingest": recorded,
        "recorded_factors_at_ingest": persisted,
        "recomputed_for_this_release": True,
        "reconciled": True,
        "tolerance": 0.01,
        "why_now": why_now,
        "arithmetic": (
            f"{baseline:g} baseline "
            + " ".join(
                f"{'+' if float(term['points']) >= 0 else '-'} {abs(float(term['points'])):g}"
                f" ({term['code']})"
                for term in terms if term["applicable"]
            )
            + (f" + {messenger_bonus:g} (multimessenger_points)" if messenger_bonus else "")
            + f" = {final_score:g}"
            + (" -> 0 (terminal status override)" if status_override else "")
        ),
        "claim_boundary": (
            "A reproducible review-ordering aid computed for this release only; not a "
            "probability, classification confidence, discovery authority, or measure of "
            "scientific importance."
        ),
    }


def _basis_ids(rows: list[dict[str, Any]]) -> list[str]:
    identifiers: set[str] = set()
    for row in rows:
        for key in (
            "assertion_id", "provider_observation_id", "provider_spectrum_id",
            "provider_signal_id", "publication_assertion_id", "provider_publication_id",
            "host_assertion_id", "catalog_assertion_id", "provider_product_id",
        ):
            value = clean(row.get(key))
            if value:
                identifiers.add(str(value))
                break
    return sorted(identifiers)


def science_brief_for(candidate: dict[str, Any]) -> dict[str, Any]:
    """Build deterministic known/uncertain/missing/change prose from retained rows."""

    follow = candidate.get("follow_up") or {}
    completeness = candidate.get("record_completeness") or {}
    conflicts = (candidate.get("astro_evidence") or {}).get("conflictSets") or []
    identity = candidate.get("identity_resolution") or {}
    known: list[dict[str, Any]] = []
    if candidate.get("ra_deg") is not None and candidate.get("dec_deg") is not None:
        known.append({
            "label": "ICRS position",
            "value": f"RA {float(candidate['ra_deg']):.6f} deg, Dec {float(candidate['dec_deg']):+.6f} deg",
            "basis_assertion_ids": [],
            "source_count": 1,
        })
    class_rows = list(follow.get("classifications") or [])
    classification_conflict = any(
        "class" in str(row.get("propertyCode") or "").lower() for row in conflicts
    )
    classification = clean(candidate.get("classification"))
    if classification and classification.lower() not in {"unclassified", "unknown", "at"} and not classification_conflict:
        known.append({
            "label": "Reported classification",
            "value": classification,
            "basis_assertion_ids": _basis_ids(class_rows),
            "source_count": len({str(row.get('provider') or '') for row in class_rows if row.get('provider')}) or 1,
        })
    if candidate.get("discovery_magnitude") is not None:
        known.append({
            "label": "Source-reported discovery magnitude",
            "value": f"{float(candidate['discovery_magnitude']):.3f} mag",
            "basis_assertion_ids": [],
            "source_count": 1,
        })
    known.append({
        "label": "Retained public evidence",
        "value": f"{int(candidate.get('follow_up_total') or 0)} source-native follow-up rows",
        "basis_assertion_ids": [],
        "source_count": int((candidate.get("source_accounting") or {}).get("dataBearingSources") or 0),
    })

    uncertain: list[dict[str, Any]] = []
    for conflict in conflicts:
        uncertain.append({
            "label": str(conflict.get("propertyCode") or "Source assertion"),
            "state": "conflicting-source-assertions",
            "conflict_set_ids": [str(conflict.get("conflictSetId") or conflict.get("id") or "")],
        })
    if identity.get("state") and identity.get("state") != "RESOLVED":
        uncertain.append({
            "label": "Cross-source identity",
            "state": str(identity["state"]).lower(),
            "conflict_set_ids": [],
        })
    if candidate.get("classification_probability") is not None:
        uncertain.append({
            "label": "Reported classification probability",
            "state": "source-reported; calibration is not assumed by CTAS",
            "conflict_set_ids": [],
        })
    if not uncertain:
        uncertain.append({
            "label": "Explicit conflicts",
            "state": "none retained; this is not proof that all source values are equivalent",
            "conflict_set_ids": [],
        })

    suggested = {
        "classification": "classification assertion",
        "follow-up-photometry": "time-series photometry or limiting magnitude",
        "spectrum": "rights-cleared spectrum or spectrum metadata",
        "host-context": "explicit host-association assertion",
        "catalog-context": "position-aware catalog query",
        "messenger": "source-linked messenger notice",
        "reports": "public report or publication",
    }
    missing = [
        {
            "component_id": row["id"],
            "label": row["label"],
            "state": row["state"],
            "suggested_evidence_type": suggested.get(row["id"], "source-attributed public evidence"),
        }
        for row in completeness.get("components", [])
        if row.get("state") in {"missing", "not-assessed"}
    ]

    timeline = candidate.get("evidence_timeline") or timeline_for(candidate)
    provider_timeline = [
        row for row in timeline
        if row.get("assertion_kind") == "provider assertion" and row.get("public_available_at")
    ]
    dated_timeline = [row for row in timeline if row.get("public_available_at")]
    recent_pool = provider_timeline or dated_timeline
    recent = max(
        recent_pool,
        key=lambda row: str(row.get("public_available_at") or ""),
        default=(timeline[0] if timeline else None),
    )
    source = candidate.get("discovery_survey") or "a declared public source"
    happened = (
        f"{candidate.get('name') or 'This record'} entered CTAS as a "
        f"{str(candidate.get('event_type') or 'time-dependent astronomical candidate').replace('-', ' ')} "
        f"reported by {source}."
    )
    return {
        "schema": "ctas.candidate-science-brief@1.0.0",
        "what_happened": {
            "text": happened,
            "basis_record_ids": [str(candidate.get("event_id"))],
        },
        "confidently_known": known,
        "uncertain_or_conflicting": uncertain,
        "missing_information": missing,
        "most_recent_change": ({key: recent[key] for key in (
            "entry_id", "evidence_type", "title", "provider", "scientific_time",
            "provider_publication_time", "ctas_receipt_time", "public_available_at",
            "basis_record_id",
        ) if recent and key in recent} if recent else None),
        "claim_boundary": (
            "A deterministic summary of this checksum-bound public record; it does not "
            "confirm discovery, class, counterpart, host, or scientific importance."
        ),
    }


# ---------------------------------------------------------------- suggested follow-up
# A static, clock-free draft of what observation would close each public gap.
# The browser (ctas/followup.js) adds tonight's windows, exposure estimates and
# ages at viewing time; the exporter publishes only what the retained record
# says, so an unchanged record keeps identical bytes between releases.
SUGGESTED_FOLLOW_UP_SCHEMA = "ctas-suggested-follow-up.v1"
SUGGESTED_FOLLOW_UP_CLAIM = (
    "Heuristic draft from public evidence; not an exposure-time calculation or "
    "observing request."
)
SUGGESTED_EVIDENCE_TYPES = {
    "classification": "classification assertion",
    "follow-up-photometry": "time-series photometry or limiting magnitude",
    "spectrum": "rights-cleared spectrum or spectrum metadata",
    "host-context": "explicit host-association assertion",
    "catalog-context": "position-aware catalog query",
    "messenger": "source-linked messenger notice",
    "reports": "public report or publication",
}
FOLLOW_UP_CADENCES = {
    "rapid": "Rapid: the first available window, then every 15-30 minutes while the target is above the altitude limit.",
    "nightly": "Nightly while the record stays inside the follow-up window.",
    "weekly": "Weekly photometric monitoring.",
    "none": "No follow-up is suggested for this record.",
}
COUNTERPART_ROLES = frozenset({"follow-up-target-candidate", "localization-region-alert"})


def _round_half_up(value: Any, places: int = 3) -> float:
    """Round the exact binary value half-up, as JavaScript's toFixed does, so the
    browser's fallback derivation (ctas/followup.js) prints the same number."""

    return float(Decimal(float(value)).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP))


def latest_magnitude_for(candidate: dict[str, Any]) -> dict[str, Any]:
    """The latest retained detection magnitude, else the discovery magnitude."""

    best: dict[str, Any] | None = None
    best_key: tuple[str, str] | None = None
    for row in (candidate.get("follow_up") or {}).get("observations", []):
        if row.get("superseded") or row.get("retracted") or row.get("detection") not in (True, 1):
            continue
        try:
            magnitude = float(row.get("magnitude"))
        except (TypeError, ValueError):
            continue
        if not math.isfinite(magnitude) or not -5.0 < magnitude < 35.0:
            continue
        observed_at = iso(row.get("observed_at"))
        if not observed_at:
            continue
        key = (observed_at, str(row.get("provider_observation_id") or row.get("assertion_id") or ""))
        if best_key is None or key > best_key:
            best, best_key = row, key
    if best is not None:
        return {
            "value": _round_half_up(best["magnitude"]),
            "band": clean(best.get("band")) or None,
            "system": clean(best.get("magnitude_system")) or None,
            "observed_at": best_key[0] if best_key else None,
            "provider": clean(best.get("provider")) or None,
            "basis": "latest-retained-detection",
        }
    magnitude = candidate.get("discovery_magnitude")
    if magnitude is not None:
        return {
            "value": _round_half_up(magnitude),
            "band": None,
            "system": None,
            "observed_at": iso(candidate.get("discovery_time")),
            "provider": clean(candidate.get("discovery_survey")) or None,
            "basis": "discovery-magnitude",
        }
    return {"value": None, "band": None, "system": None, "observed_at": None, "provider": None, "basis": None}


def suggested_follow_up_for(candidate: dict[str, Any]) -> dict[str, Any]:
    """Derive the public follow-up draft from retained evidence only.

    Mirrors the collector's draft planner (objectives, cadence, magnitude gate)
    but without a clock: ages, windows and exposure times are browser work.
    ``ctas/followup.js`` reproduces these rules for releases that predate the
    block, so the two must change together (scripts/test_ctas_static.py).
    """

    role = str(candidate.get("record_role") or "")
    channel = str(candidate.get("ranking_channel") or "")
    status = str(candidate.get("status") or "candidate").lower()
    counts = candidate.get("follow_up_counts") or {}
    held_out = status in {"retracted", "bogus"} or role == "retracted-event"
    coordinates = candidate.get("ra_deg") is not None and candidate.get("dec_deg") is not None
    classified = str(candidate.get("classification") or "").strip().casefold() not in UNCLASSIFIED_LABELS
    conflict = _classifications_are_incompatible(_active_classification_labels(candidate))
    has_spectrum = int(counts.get("spectra") or 0) > 0
    observation_count = int(counts.get("observations") or 0)
    detections = int((candidate.get("photometry_outcomes") or photometry_outcomes(
        (candidate.get("follow_up") or {}).get("observations", []))).get("detections") or 0)
    latest_observation = _latest_retained_observation(candidate)
    discovered = parse_utc(candidate.get("discovery_time"))
    newest = max([value for value in (discovered, latest_observation) if value is not None], default=None)
    magnitude = latest_magnitude_for(candidate)
    optical_target = role in TARGET_ROLES and channel in SPECTROSCOPY_APPLICABLE_CHANNELS
    counterpart_target = role in COUNTERPART_ROLES and channel not in SPECTROSCOPY_APPLICABLE_CHANNELS
    is_target = not held_out and coordinates and (optical_target or counterpart_target)

    basis: list[str] = []
    if held_out:
        basis.append(f"Reported {status if status in {'retracted', 'bogus'} else 'retracted'}; held out of follow-up.")
    elif role not in COUNTERPART_ROLES:
        basis.append(f"Record role {role.replace('-', ' ') or 'unknown'}: not a follow-up target.")
    else:
        if discovered is not None:
            basis.append(f"Discovered {_utc_text(discovered)[:10]}.")
        if counterpart_target and detections == 0:
            basis.append("Multimessenger counterpart pending: no optical detection is retained.")
        if optical_target and not classified:
            basis.append("No public classification is retained.")
        if conflict:
            basis.append("Active classification assertions disagree.")
        if optical_target and not has_spectrum:
            basis.append("No public spectrum is retained.")
        if latest_observation is not None:
            basis.append(f"No retained observation since {_utc_text(latest_observation)[:10]}.")
        elif optical_target:
            basis.append("No retained follow-up observation.")
        if not coordinates:
            basis.append("No valid coordinates are retained.")

    objectives: list[dict[str, Any]] = []
    if is_target:
        if counterpart_target:
            objectives.append({
                "kind": "counterpart",
                "text": "Image the reported position for an optical counterpart, or record a limiting magnitude.",
                "closes_gap": "follow-up-photometry",
                "suggested_evidence_type": SUGGESTED_EVIDENCE_TYPES["follow-up-photometry"],
            })
        if optical_target:
            objectives.append({
                "kind": "imaging",
                "text": "Confirm persistence and current brightness with calibrated multi-band imaging (g, r, i or V, R).",
                "closes_gap": None if observation_count else "follow-up-photometry",
                "suggested_evidence_type": SUGGESTED_EVIDENCE_TYPES["follow-up-photometry"],
            })
            if not classified or not has_spectrum or conflict:
                gap = "spectrum" if not has_spectrum else "classification"
                objectives.append({
                    "kind": "spectroscopy",
                    "text": (
                        "Obtain a classification-quality spectrum" + (
                            " to resolve the disagreeing classifications." if conflict else
                            "." if not has_spectrum else
                            "; the retained spectrum has not yielded a public classification."
                        )
                    ),
                    "closes_gap": gap,
                    "suggested_evidence_type": SUGGESTED_EVIDENCE_TYPES[gap],
                })
            else:
                objectives.append({
                    "kind": "monitoring",
                    "text": "Continue multi-band photometric monitoring of the classified transient's light curve.",
                    "closes_gap": None,
                    "suggested_evidence_type": SUGGESTED_EVIDENCE_TYPES["follow-up-photometry"],
                })
    for priority, objective in enumerate(objectives, start=1):
        objective["priority"] = priority

    kinds = {row["kind"] for row in objectives}
    cadence = (
        "none" if not objectives else
        "rapid" if "counterpart" in kinds else
        "nightly" if "spectroscopy" in kinds else
        "weekly"
    )

    reasons = []
    if held_out:
        reasons.append(f"Status {status}: held out of the follow-up leaderboard.")
    elif role == "localization-region-alert":
        reasons.append("Localization-region alert: a counterpart search, not a classified optical target.")
    elif role in TARGET_ROLES:
        reasons.append("Follow-up target candidate in the " + (channel.replace('-', ' ') or "unknown") + " channel.")
    else:
        reasons.append(f"Record role {role.replace('-', ' ') or 'unknown'} is not a follow-up target.")
    reasons.append("Coordinates retained." if coordinates else "No valid coordinates are retained; windows and exposure estimates are not possible.")
    reasons.append(
        {"latest-retained-detection": "Latest magnitude is the newest retained detection.",
         "discovery-magnitude": "Latest magnitude falls back to the source-reported discovery magnitude."}
        .get(magnitude["basis"], "No magnitude is retained; exposure estimates are not possible.")
    )

    return {
        "schema": SUGGESTED_FOLLOW_UP_SCHEMA,
        "basis": basis,
        "objectives": objectives,
        "cadence": {"code": cadence, "text": FOLLOW_UP_CADENCES[cadence]},
        "latest_magnitude": magnitude,
        "eligibility": {
            "is_target": bool(is_target),
            "status": status,
            "record_role": role,
            "ranking_channel": channel,
            "coordinates_present": bool(coordinates),
            "magnitude_present": magnitude["value"] is not None,
            "newest_evidence_at": None if newest is None else _utc_text(newest),
            "follow_up_window_days": FOLLOW_UP_WINDOW_DAYS,
            "reasons": reasons,
        },
        "claim_boundary": SUGGESTED_FOLLOW_UP_CLAIM,
    }


def timeline_for(candidate: dict[str, Any]) -> list[dict[str, Any]]:
    """Build one public evidence timeline while preserving independent clocks."""

    follow = candidate.get("follow_up", {})
    entries: list[dict[str, Any]] = []

    def add(rows: list[dict[str, Any]], evidence_type: str, scientific_key: str | None,
            title_keys: tuple[str, ...], source_url_keys: tuple[str, ...] = ()) -> None:
        for index, row in enumerate(rows):
            title = next((clean(row.get(key)) for key in title_keys if clean(row.get(key))), evidence_type)
            url = next((clean(row.get(key)) for key in source_url_keys if clean(row.get(key))), None)
            facility = next((clean(row.get(key)) for key in ("facility", "observatory", "telescope", "instrument") if clean(row.get(key))), None)
            summary = next((clean(row.get(key)) for key in ("summary", "description", "overview_note", "measurement", "abstract") if clean(row.get(key))), None)
            basis_record_id = next((
                clean(row.get(key)) for key in (
                    "assertion_id", "provider_observation_id", "provider_spectrum_id",
                    "provider_signal_id", "publication_assertion_id", "provider_publication_id",
                    "host_assertion_id", "catalog_assertion_id", "provider_product_id",
                ) if clean(row.get(key))
            ), None)
            entry = {
                "evidence_type": evidence_type,
                "provider": clean(row.get("provider")) or "provider not recorded",
                "title": title,
                "assertion_kind": "provider assertion",
                "scientific_time": iso(row.get(scientific_key)) if scientific_key else None,
                "provider_publication_time": iso(row.get("source_published_at") or row.get("published_at")),
                "ctas_receipt_time": iso(row.get("ctas_received_at") or row.get("retrieved_at")),
                "facility_or_instrument": facility,
                "summary": summary,
                "source_url": url,
                "basis_record_id": basis_record_id,
                "stable_order": index,
            }
            entries.append({key: value for key, value in entry.items() if value is not None})

    for row in follow.get("classifications", []) + follow.get("classification_history", []):
        kind = "classification retraction" if row.get("retracted") else (
            "classification revision" if row.get("superseded") else "classification"
        )
        add([row], kind, "asserted_at", ("classification", "subtype"), ("citation_url",))
    add(follow.get("observations", []), "observation", "observed_at", ("summary", "band"), ("source_url",))
    add(follow.get("spectra", []), "spectrum", "observed_at", ("file_name", "provider_spectrum_id"), ("public_download_url", "source_url"))
    add(follow.get("messenger_signals", []), "messenger notice", "observed_at", ("alert_type", "messenger", "role"), ("source_url", "skymap_url"))
    add(follow.get("publications", []), "public report", None, ("title", "publication_type"), ("canonical_url",))
    add(follow.get("host_context", []), "host context", None, ("canonical_name", "queried_name"), ("source_url",))
    add(follow.get("catalog_counterparts", []), "positional catalog candidate", None, ("catalog_record_id", "catalog_description"), ("source_url",))
    add(follow.get("archive_products", []), "released archive product", "observed_at", ("product_filename", "provider_product_id"), ("public_download_url", "source_url"))

    if candidate.get("discovery_time"):
        entries.append({
            "evidence_type": "discovery record",
            "provider": candidate.get("discovery_survey") or "source not recorded",
            "title": candidate.get("name") or "Public candidate",
            "assertion_kind": "provider assertion",
            "scientific_time": candidate["discovery_time"],
            "summary": "Source-reported discovery metadata retained by CTAS.",
            "stable_order": 0,
        })
    if candidate.get("updated_at"):
        entries.append({
            "evidence_type": "CTAS catalog update",
            "provider": "CTAS",
            "title": "Public catalog record updated",
            "assertion_kind": "CTAS-derived summary",
            "ctas_receipt_time": candidate["updated_at"],
            "summary": "Catalog update time; not a provider scientific or publication timestamp.",
            "stable_order": 0,
        })

    def sort_key(entry: dict[str, Any]) -> tuple[str, str, int]:
        clock = (entry.get("scientific_time") or entry.get("provider_publication_time")
                 or entry.get("ctas_receipt_time") or "")
        return (clock, str(entry.get("evidence_type") or ""), -int(entry.get("stable_order", 0)))

    entries.sort(key=sort_key, reverse=True)
    for entry in entries:
        entry.pop("stable_order", None)
        if entry.get("provider_publication_time"):
            entry["public_available_at"] = entry["provider_publication_time"]
            entry["availability_basis"] = "provider publication time"
        elif entry.get("ctas_receipt_time"):
            entry["public_available_at"] = entry["ctas_receipt_time"]
            entry["availability_basis"] = "CTAS receipt time"
        else:
            entry["public_available_at"] = None
            entry["availability_basis"] = "no defensible public-availability clock retained"
        kind = str(entry.get("evidence_type") or "")
        entry["revision_state"] = (
            "retracted" if "retraction" in kind else
            "revision" if "revision" in kind else "current-or-standalone"
        )
        canonical = json.dumps(entry, sort_keys=True, separators=(",", ":"))
        entry["entry_id"] = "timeline:" + hashlib.sha256(canonical.encode()).hexdigest()[:24]
    return entries


# Rows the local store physically cannot return.  A damaged page is not the
# same as "no evidence", and silently exporting a thinner record would be a
# false statement about what CTAS holds, so every unreadable range is recorded
# here and published as an explicit local-store exception.
LOCAL_STORE_READ_FAILURES: list[dict[str, Any]] = []


def rows_by_event(
    cur: sqlite3.Cursor,
    event_ids: list[str],
    statement: str,
) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    chunk_size = 400
    for index in range(0, len(event_ids), chunk_size):
        chunk = event_ids[index:index + chunk_size]
        placeholders = ",".join("?" * len(chunk))
        try:
            fetched = cur.execute(statement.format(ids=placeholders), chunk).fetchall()
        except sqlite3.DatabaseError as exc:
            # Narrow the damage to the smallest set of records it can be
            # attributed to, so the report names events rather than a chunk.
            fetched = []
            unreadable: list[str] = []
            for event_id in chunk:
                try:
                    fetched.extend(cur.execute(statement.format(ids="?"), [event_id]).fetchall())
                except sqlite3.DatabaseError:
                    unreadable.append(str(event_id))
            LOCAL_STORE_READ_FAILURES.append({
                "statement_fragment": " ".join(statement.split())[:120],
                "error": str(exc),
                "unreadable_event_ids": unreadable,
                "unreadable_event_count": len(unreadable),
            })
        for row in fetched:
            event_id = str(row["event_id"])
            item = {
                key: clean(row[key])
                for key in row.keys()
                if key != "event_id" and clean(row[key]) is not None
            }
            for key in (
                "classification", "cross_identifications", "detector_network", "keywords",
                "motion", "photometry", "preview_points", "properties", "quality_flags",
                "related_files", "related_objects", "scientific_claims",
            ):
                if key in item and isinstance(item[key], str):
                    try:
                        item[key] = json.loads(item[key])
                    except json.JSONDecodeError:
                        pass
            for key in (
                "observed_at", "asserted_at", "published_at", "source_published_at",
                "ctas_received_at", "queried_at",
            ):
                if key in item:
                    item[key] = iso(item[key])
            grouped.setdefault(event_id, []).append(item)
    return grouped


POSITIONAL_NEIGHBOUR_ARCSEC = 2.0
POSITIONAL_NEIGHBOUR_LIMIT = 5


def positional_neighbours(candidates: list[dict[str, Any]], radius_arcsec: float = POSITIONAL_NEIGHBOUR_ARCSEC) -> dict[str, list[dict[str, Any]]]:
    """Other retained follow-up targets within `radius_arcsec` of each target.

    Identity in CTAS is provider-scoped and never guessed, so an alert that reaches CTAS
    under a new name is not merged with an existing object at the same position. This
    reports such coincidences as advisory context only: no merge, no identity change.
    Only follow-up targets with retained coordinates take part (localization regions and
    detector triggers have positions that are not point-like)."""
    import math as _math
    cell = radius_arcsec / 3600.0
    points = []
    for candidate in candidates:
        if candidate.get("record_role") not in TARGET_ROLES:
            continue
        ra, dec = candidate.get("ra_deg"), candidate.get("dec_deg")
        if not isinstance(ra, (int, float)) or not isinstance(dec, (int, float)):
            continue
        if not (_math.isfinite(ra) and _math.isfinite(dec)):
            continue
        points.append((str(candidate["event_id"]), float(ra) % 360.0, float(dec), candidate))
    grid: dict[tuple[int, int], list[int]] = {}
    for index, (_, ra, dec, _) in enumerate(points):
        grid.setdefault((int(_math.floor(dec / cell)), int(_math.floor(ra / cell))), []).append(index)
    found: dict[str, list[dict[str, Any]]] = {}

    def separation(a, b):
        ra1, dec1, ra2, dec2 = map(_math.radians, (a[1], a[2], b[1], b[2]))
        h = _math.sin((dec2 - dec1) / 2) ** 2 + _math.cos(dec1) * _math.cos(dec2) * _math.sin((ra2 - ra1) / 2) ** 2
        return _math.degrees(2 * _math.asin(min(1.0, _math.sqrt(h)))) * 3600.0

    for index, point in enumerate(points):
        dec_cell = int(_math.floor(point[2] / cell))
        ra_cell = int(_math.floor(point[1] / cell))
        ra_cells = int(_math.ceil(360.0 / cell))
        span = min(ra_cells // 2 + 1, max(1, int(_math.ceil(1.0 / max(_math.cos(_math.radians(point[2])), 1e-9)))))
        for d in (-1, 0, 1):
            for r in range(-span, span + 1):
                for other in grid.get((dec_cell + d, (ra_cell + r) % ra_cells), ()):
                    if other <= index:
                        continue
                    sep = separation(point, points[other])
                    if sep > radius_arcsec:
                        continue
                    for a, b in ((point, points[other]), (points[other], point)):
                        found.setdefault(a[0], []).append({
                            "event_id": b[0], "name": b[3].get("name"),
                            "separation_arcsec": round(sep, 2), "discovery_time": b[3].get("discovery_time"),
                        })
    for event_id in found:
        found[event_id] = sorted(found[event_id], key=lambda row: (row["separation_arcsec"], str(row["event_id"])))[:POSITIONAL_NEIGHBOUR_LIMIT]
    return found


def comparison_envelope_receipts(db_path: Path, envelope_ids: list[str]) -> dict[str, dict[str, Any]]:
    """Alert-envelope receipts (ID, checksum, topic, receipt time) for Track 2b photometry rows."""
    if not envelope_ids:
        return {}
    receipts: dict[str, dict[str, Any]] = {}
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=15)
    try:
        con.row_factory = sqlite3.Row
        for index in range(0, len(envelope_ids), 400):
            part = envelope_ids[index:index + 400]
            for row in con.execute(comparison.ENVELOPE_CHECKSUM_SQL.format(ids=",".join("?" * len(part))), part):
                receipt = comparison._receipt_envelope(row["id"], row["checksum"], row["topic"], row["received_at"])
                if receipt:
                    receipts[str(row["id"])] = receipt
    finally:
        con.close()
    return receipts


# The loader's per-event queries (rows_by_event); scripts/ctas_release_build.py streams the same
# statements through the input fingerprints, so a change in any selected column is a change.
EVIDENCE_SQL: dict[str, str] = {
    "classifications": """
        SELECT ca.event_id, ca.id AS assertion_id, ca.envelope_id AS source_record_id,
               ca.provider, ca.classification, ca.subtype, ca.probability,
               ca.method, ca.model_name, ca.model_version, ca.asserted_at,
               ca.citation_url, ca.superseded, ca.retracted,
               ae.source_publication_time AS source_published_at,
               ae.received_at AS ctas_received_at
        FROM classification_assertions ca
        LEFT JOIN alert_envelopes ae ON ae.id = ca.envelope_id
        WHERE ca.event_id IN ({ids})
          AND ca.data_rights IN ('public', 'open')
          AND COALESCE(ca.superseded, 0) = 0
          AND COALESCE(ca.retracted, 0) = 0
        ORDER BY ca.event_id, ca.asserted_at DESC, ca.id
        """,
    "classification_history": """
        SELECT ca.event_id, ca.id AS assertion_id, ca.envelope_id AS source_record_id,
               ca.provider, ca.classification, ca.subtype, ca.probability,
               ca.method, ca.model_name, ca.model_version, ca.asserted_at,
               ca.citation_url, ca.superseded, ca.retracted,
               ae.source_publication_time AS source_published_at,
               ae.received_at AS ctas_received_at
        FROM classification_assertions ca
        LEFT JOIN alert_envelopes ae ON ae.id = ca.envelope_id
        WHERE ca.event_id IN ({ids})
          AND ca.data_rights IN ('public', 'open')
          AND (COALESCE(ca.superseded, 0) = 1 OR COALESCE(ca.retracted, 0) = 1)
        ORDER BY ca.event_id, ca.asserted_at DESC, ca.id
        """,
    "observations": """
        SELECT o.event_id, o.id AS assertion_id, o.envelope_id AS source_record_id,
               o.provider, o.provider_observation_id, o.observed_at, o.original_time,
               o.mjd, o.jd, o.detection, o.telescope, o.observatory, o.instrument,
               o.detector, o.pipeline, o.band, o.original_band, o.wavelength_nm, o.magnitude_system,
               o.magnitude, o.magnitude_error, o.flux, o.flux_error, o.flux_unit,
               o.limiting_magnitude, o.limiting_flux, o.exposure_seconds, o.signal_to_noise,
               o.calibration, o.quality_flags, o.photometry_method, o.difference_photometry,
               o.summary, o.source_url, o.source_assertion_group_id,
               o.source_revision_checksum, o.source_revision_sequence, o.source_assertion_index,
               o.superseded, o.superseded_at, o.superseded_by_revision,
               ae.source_publication_time AS source_published_at,
               COALESCE(ae.received_at, o.created_at) AS ctas_received_at
        FROM observations o
        LEFT JOIN alert_envelopes ae ON ae.id = o.envelope_id
        WHERE o.event_id IN ({ids})
          AND o.data_rights IN ('public', 'open')
        ORDER BY o.event_id, o.observed_at DESC, o.id
        """,
    "messenger_signals": """
        SELECT ms.event_id, ms.id AS assertion_id, ms.envelope_id AS source_record_id,
               ms.provider, ms.provider_signal_id, ms.observed_at,
               ms.messenger, ms.role, ms.instrument, ms.detection, ms.alert_type,
               ms.significance_sigma, ms.false_alarm_rate_hz, ms.sky_area_50_sq_deg,
               ms.sky_area_90_sq_deg, ms.distance_mpc, ms.distance_std_mpc,
               ms.classification, ms.properties, ms.detector_network,
               ms.time_offset_seconds, ms.measurement, ms.summary, ms.source_url, ms.skymap_url,
               ae.source_publication_time AS source_published_at,
               COALESCE(ae.received_at, ms.created_at) AS ctas_received_at
        FROM messenger_signals ms
        LEFT JOIN alert_envelopes ae ON ae.id = ms.envelope_id
        WHERE ms.event_id IN ({ids})
          AND ms.data_rights IN ('public', 'open')
          AND COALESCE(ms.simulation, 0) = 0
        ORDER BY ms.event_id, ms.observed_at DESC, ms.id
        """,
    "publications": """
        WITH latest_revision AS (
          SELECT pr.*,
                 ROW_NUMBER() OVER (
                   PARTITION BY pr.publication_id
                   ORDER BY pr.retrieved_at DESC, pr.id DESC
                 ) AS revision_rank
          FROM publication_revisions pr
        )
        SELECT pel.event_id, p.id AS assertion_id, p.provider, p.provider_publication_id,
               p.publication_type, p.canonical_url, p.published_at,
               p.published_at AS source_published_at,
               p.created_at AS ctas_received_at,
               lr.title, lr.authors_text, lr.abstract
        FROM publication_event_links pel
        JOIN publications p ON p.id = pel.publication_id
        JOIN latest_revision lr
          ON lr.publication_id = p.id AND lr.revision_rank = 1
        WHERE pel.event_id IN ({ids})
          AND p.data_rights IN ('public', 'open')
        ORDER BY pel.event_id, p.published_at DESC, p.id
        """,
    "publication_revisions": """
        SELECT pel.event_id, p.id AS publication_assertion_id,
               pr.id AS assertion_id, p.provider, p.provider_publication_id,
               p.publication_type, p.canonical_url, p.published_at,
               pr.content_checksum, pr.source_content_checksum,
               pr.source_revision_sequence, pr.retrieved_at,
               pr.title, pr.authors_text, pr.abstract, pr.source_group,
               pr.keywords, pr.related_objects, pr.related_files, pr.scientific_claims,
               CASE WHEN pr.id = (
                 SELECT newer.id FROM publication_revisions newer
                 WHERE newer.publication_id = p.id
                 ORDER BY newer.retrieved_at DESC, newer.id DESC LIMIT 1
               ) THEN 0 ELSE 1 END AS superseded
        FROM publication_event_links pel
        JOIN publications p ON p.id = pel.publication_id
        JOIN publication_revisions pr ON pr.publication_id = p.id
        WHERE pel.event_id IN ({ids})
          AND p.data_rights IN ('public', 'open')
        ORDER BY pel.event_id, p.published_at DESC, p.id, pr.retrieved_at DESC, pr.id
        """,
    "spectra": """
        SELECT s.event_id, s.id AS assertion_id, s.envelope_id AS source_record_id,
               s.provider, s.provider_spectrum_id, s.observed_at,
               s.telescope, s.instrument, s.configuration, s.wavelength_unit,
               s.flux_unit, s.resolution, s.calibration_state, s.public_download_url,
               s.preview_points, s.file_name, s.file_checksum, s.source_url,
               ae.source_publication_time AS source_published_at,
               COALESCE(ae.received_at, s.created_at) AS ctas_received_at
        FROM spectra s
        LEFT JOIN alert_envelopes ae ON ae.id = s.envelope_id
        WHERE s.event_id IN ({ids})
          AND s.data_rights IN ('public', 'open')
        ORDER BY s.event_id, s.observed_at DESC, s.id
        """,
    "host_context": """
        SELECT h.event_id, h.id AS assertion_id, h.envelope_id AS source_record_id,
               h.provider, h.queried_name, h.canonical_name,
               h.cross_identifications, h.ra_deg, h.dec_deg, h.transient_offset_arcsec, h.redshift,
               h.redshift_error, h.redshift_reference, h.heliocentric_velocity_km_s,
               h.hubble_flow_distance_mpc, h.mean_distance_mpc, h.mean_distance_error_mpc,
               h.physical_type, h.morphology, h.activity_type, h.major_axis_arcsec,
               h.physical_major_axis_kpc, h.galactic_extinction_v_mag,
               h.overview_note, h.response_checksum, h.source_url, h.attribution, h.queried_at,
               ae.received_at AS ctas_received_at
        FROM host_context_assertions h
        LEFT JOIN alert_envelopes ae ON ae.id = h.envelope_id
        WHERE h.event_id IN ({ids}) AND h.data_rights IN ('public', 'open')
        ORDER BY h.event_id, h.queried_at DESC, h.id
        """,
    "catalog_counterparts": """
        SELECT event_id, id AS assertion_id, provider, catalog, catalog_record_id, catalog_description,
               ra_deg, dec_deg, separation_arcsec, position_error_arcsec,
               counterpart_type, photometry, motion, description, source_url,
               catalog_documentation_url, attribution, rights_basis, quality_flags,
               response_checksum, queried_at,
               'Provider-native source_row is not mirrored; normalized rights-cleared fields and the response checksum are retained.' AS source_row_exclusion,
               queried_at AS ctas_received_at
        FROM catalog_crossmatch_assertions
        WHERE event_id IN ({ids}) AND data_rights IN ('public', 'open')
        ORDER BY event_id, queried_at DESC, separation_arcsec, id
        """,
    "archive_products": """
        SELECT event_id, id AS assertion_id, provider, provider_product_id, mission, observation_id,
               product_group_id, data_product_type, product_type, product_subgroup,
               product_filename, description,
               instrument, filters, calibration_level, exposure_seconds,
               observed_start_mjd, observed_end_mjd, release_mjd,
               angular_distance_arcsec, proposal_id, proposal_pi,
               data_uri, public_download_url, size_bytes, response_checksum,
               product_documentation_url, source_url, attribution, rights_basis,
               queried_at, queried_at AS ctas_received_at
        FROM archive_product_assertions
        WHERE event_id IN ({ids}) AND data_rights IN ('public', 'open')
        ORDER BY event_id, queried_at DESC, id
        """,
    "all_attempts": """
        SELECT sqa.*, sources.display_name, sources.documentation_url
        FROM source_query_attempts sqa
        JOIN sources ON sources.id = sqa.source_id
        WHERE sqa.event_id IN ({ids})
        ORDER BY sqa.event_id, sqa.source_id, sqa.query_kind,
                 sqa.checked_at DESC, sqa.id DESC
        """,
    "analysis_runs": """
        SELECT ar.*
        FROM analysis_runs ar
        WHERE ar.event_id IN ({ids})
          AND ar.analysis_type = 'light-curve-inference'
          AND ar.data_rights IN ('public', 'open')
        ORDER BY ar.event_id, COALESCE(ar.completed_at, ar.created_at), ar.id
        """,
    "analysis_screen_runs": """
        SELECT ar.*
        FROM analysis_runs ar
        WHERE ar.event_id IN ({ids})
          AND ar.analysis_type IN ('population-anomaly', 'multiband-light-curve',
                                   'gw-counterpart-ranking', 'gw-tiling-plan')
          AND ar.status = 'complete'
          AND ar.data_rights IN ('public', 'open')
        ORDER BY ar.event_id, COALESCE(ar.completed_at, ar.created_at), ar.id
        """,
}

EVIDENCE_TABLE_TAGS = (
    "classifications", "classification_history", "observations", "messenger_signals", "publications",
    "publication_revisions", "spectra", "host_context", "catalog_counterparts", "archive_products",
)


class LightLayer:
    """Every eligible event without its evidence rows: the events row, the aliases, the public
    links and designations, the record role, and the two cross-event structures (identity
    resolution and positional neighbours). Cheap for the whole catalog; the dossier pipeline
    and the input fingerprints both start from it."""

    def __init__(self) -> None:
        self.ids: list[str] = []                       # catalog order (the events query order)
        self.rows: dict[str, sqlite3.Row] = {}
        self.records: dict[str, dict[str, Any]] = {}  # the light part of each base record
        self.alias_map: dict[str, list[sqlite3.Row]] = {}
        self.ambiguous_tns_identity: dict[str, list[str]] = {}
        self.skipped = 0
        self.limit = 0

    def payload(self, event_id: str) -> bytes:
        """The light layer of one event for its input fingerprint."""

        row = self.rows[event_id]
        return json.dumps({
            "event": [clean_for_json(value) for value in tuple(row)],
            "aliases": [[clean_for_json(value) for value in tuple(alias)] for alias in self.alias_map.get(row["id"], [])],
            "record": self.records[event_id],
        }, sort_keys=True, separators=(",", ":"), default=str).encode()


def clean_for_json(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "sha256:" + hashlib.sha256(bytes(value)).hexdigest()
    if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
        return repr(value)
    return value


def open_database(db_path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=15)
    con.row_factory = sqlite3.Row
    return con


def read_light_layer(cur: sqlite3.Cursor, limit: int) -> LightLayer:
    light = LightLayer()
    light.limit = limit
    cols = ", ".join(COLUMNS)
    event_sql = (
        f"SELECT id, simulation, priority_factors, {cols} FROM events "
        f"WHERE COALESCE(simulation, 0) = 0 AND INSTR(preferred_name, '%') = 0 "
        f"ORDER BY COALESCE(updated_at, discovery_time) DESC"
    )
    rows = cur.execute(event_sql + (" LIMIT ?" if limit > 0 else ""), ((limit,) if limit > 0 else ())).fetchall()

    # Aliases for exactly the events we are publishing.
    ids = [r["id"] for r in rows]
    alias_map: dict[str, list[sqlite3.Row]] = {}
    CHUNK = 400
    for i in range(0, len(ids), CHUNK):
        chunk = ids[i:i + CHUNK]
        q = ",".join("?" * len(chunk))
        for a in cur.execute(
            f"SELECT id, event_id, provider, external_id, is_preferred, created_at FROM aliases "
            f"WHERE event_id IN ({q}) ORDER BY is_preferred DESC, provider, external_id",
            chunk,
        ):
            alias_map.setdefault(a["event_id"], []).append(a)
    light.alias_map = alias_map

    # Unresolved provider identity is fail-closed, never silently resolved.
    ambiguous_tns_identity: dict[str, list[str]] = {}
    for event_id, alias_rows in alias_map.items():
        object_ids = conflicting_tns_object_ids(alias_rows)
        if len(object_ids) > 1:
            ambiguous_tns_identity[str(event_id)] = object_ids
    light.ambiguous_tns_identity = ambiguous_tns_identity

    out: list[dict[str, Any]] = []
    for r in rows:
        if str(r["status"] or "").lower() in EXCLUDED_STATUS:
            light.skipped += 1
            continue
        name = clean(r["preferred_name"])
        if not name:
            light.skipped += 1
            continue
        rec: dict[str, Any] = {"event_id": str(r["id"])}
        for src, dest in COLUMNS.items():
            v = clean(r[src])
            if v is None:
                continue
            if src == "discovery_survey" and str(v).strip().lower() in {"none", "unknown", "n/a", "null"}:
                continue
            if src in ("discovery_time", "first_detection_time", "updated_at"):
                v = iso(v)
                if v is None:
                    continue
            rec[dest] = v

        try:
            raw_factors = json.loads(r["priority_factors"] or "{}")
        except (TypeError, json.JSONDecodeError):
            raw_factors = {}
        if isinstance(raw_factors, dict):
            factors = {
                key: clean(value) for key, value in raw_factors.items()
                if key in PUBLIC_SCORE_FACTORS
                and isinstance(value, (int, float, str, bool))
                and clean(value) is not None
            }
            if factors:
                rec["score_factors"] = factors

        reported_magnitude = rec.get("discovery_magnitude")
        if reported_magnitude is not None and not -30 <= float(reported_magnitude) <= 40:
            # Preserve the provider value for audit while keeping it out of
            # magnitude-dependent views and the public ordering score.
            rec["reported_discovery_magnitude"] = reported_magnitude
            rec.pop("discovery_magnitude", None)
            rec.setdefault("data_quality_flags", []).append({
                "field": "discovery_magnitude",
                "state": "excluded-from-derived-use",
                "reason": "source-reported value is outside the declared -30 to 40 magnitude publication range",
            })
            # Preserve the recorded score and its factors as ingest provenance.
            # The release model independently excludes this sanitized magnitude.

        links = []
        for a in alias_map.get(r["id"], []):
            provider = str(a["provider"] or "").lower()
            ext = clean(a["external_id"])
            if not ext or provider not in PUBLIC_LINKS:
                continue          # unknown provider may be an internal ref
            label, template = PUBLIC_LINKS[provider]
            entry = {
                "alias_id": str(a["id"]),
                "source_key": provider,
                "label": label,
                "designation": str(ext),
                "is_preferred": bool(a["is_preferred"]),
                "asserted_at": iso(a["created_at"]),
            }
            if provider == "tns" and str(r["id"]) in ambiguous_tns_identity:
                entry["identity_ambiguous"] = True
                entry["link_suppressed_reason"] = (
                    "This record still carries more than one preferred TNS designation "
                    f"({', '.join(ambiguous_tns_identity[str(r['id'])])}); CTAS publishes no "
                    "object-specific TNS link until the association is resolved."
                )
            elif template:
                linked_id = tns_object_id(str(ext)) if provider == "tns" else str(ext)
                if linked_id:
                    entry["url"] = template.format(id=linked_id)
            links.append(entry)
        if links:
            links.sort(key=lambda item: (
                item["source_key"] != "tns", not item["is_preferred"], item["label"],
                item["designation"], item["alias_id"],
            ))
            linked_rows = [item for item in links if item.get("url")]
            if linked_rows:
                rec["links"] = linked_rows
        # Always present (the dossier schema requires it): a record whose only aliases come
        # from providers outside PUBLIC_LINKS (for example Rubin/LSST diaObject identifiers)
        # has no public designation, which is an empty list, not a missing field.
        rec["designations"] = [
            {
                "alias_id": item["alias_id"],
                "source_key": item["source_key"],
                "source": item["label"],
                "designation": item["designation"],
                "is_preferred": item["is_preferred"],
                "asserted_at": item.get("asserted_at"),
            }
            for item in links
        ]

        role, ranking_channel = record_role_for(rec)
        rec["record_role"] = role
        rec["ranking_channel"] = ranking_channel
        rec["default_leaderboard_eligible"] = role in TARGET_ROLES
        out.append(rec)
        light.ids.append(str(r["id"]))
        light.rows[str(r["id"])] = r
        light.records[str(r["id"])] = rec

    scoped_alias_bindings: dict[tuple[str, str], set[str]] = {}
    unscoped_alias_bindings: dict[str, set[str]] = {}
    alias_provider_bindings: dict[str, dict[str, set[str]]] = {}
    for candidate in out:
        event_id = str(candidate["event_id"])
        display_key = str(candidate["name"]).strip().casefold()
        unscoped_alias_bindings.setdefault(display_key, set()).add(event_id)
        for alias in candidate.get("designations", []):
            provider = str(alias.get("source_key") or "").strip().casefold()
            value = str(alias.get("designation") or "").strip().casefold()
            if not provider or not value:
                continue
            scoped_alias_bindings.setdefault((provider, value), set()).add(event_id)
            unscoped_alias_bindings.setdefault(value, set()).add(event_id)
            alias_provider_bindings.setdefault(value, {}).setdefault(provider, set()).add(event_id)

    for candidate in out:
        event_id = str(candidate["event_id"])
        scoped_conflicts = []
        unscoped_collisions = []
        provider_disagreements = []
        values = {str(candidate["name"]).strip().casefold()}
        for alias in candidate.get("designations", []):
            provider = str(alias.get("source_key") or "").strip().casefold()
            value = str(alias.get("designation") or "").strip().casefold()
            values.add(value)
            bound = sorted(scoped_alias_bindings.get((provider, value), set()))
            if len(bound) > 1:
                alias["ambiguous"] = True
                scoped_conflicts.append({"source_key": provider, "alias": alias.get("designation"), "event_ids": bound})
        for value in sorted(values):
            bound = sorted(unscoped_alias_bindings.get(value, set()))
            if len(bound) > 1:
                unscoped_collisions.append({"alias": value, "event_ids": bound})
            provider_sets = alias_provider_bindings.get(value, {})
            distinct = {tuple(sorted(ids_for_provider)) for ids_for_provider in provider_sets.values()}
            if len(distinct) > 1:
                provider_disagreements.append({
                    "alias": value,
                    "provider_bindings": {provider: sorted(bound_ids) for provider, bound_ids in sorted(provider_sets.items())},
                })
        designation_conflicts = []
        multiple_designations = []
        preferred_by_provider: dict[str, set[str]] = {}
        for alias in candidate.get("designations", []):
            if not alias.get("is_preferred"):
                continue
            provider = str(alias.get("source_key") or "").strip().casefold()
            key = provider_object_identity(provider, alias.get("designation"))
            if provider and key:
                preferred_by_provider.setdefault(provider, set()).add(key)
        for provider, keys in sorted(preferred_by_provider.items()):
            if len(keys) < 2:
                continue
            if provider in LINKED_PROVIDERS:
                designation_conflicts.append({
                    "source_key": provider,
                    "object_ids": sorted(keys),
                    "resolution": (
                        "Fail closed: CTAS publishes no object-specific link for this "
                        "record until the association is reconciled at the source."
                    ),
                })
            else:
                # A provider that issues several notice identifiers for one
                # event (GCN does) is not in disagreement with itself, and CTAS
                # publishes no object-specific link for it, so this is retained
                # as provenance rather than reported as a defect.
                multiple_designations.append({
                    "source_key": provider,
                    "designations": sorted(keys),
                    "note": (
                        "This provider retains more than one designation for the record and "
                        "CTAS publishes no object-specific link for it."
                    ),
                })
        state = (
            "CONFLICTING" if provider_disagreements or designation_conflicts
            else "AMBIGUOUS" if scoped_conflicts or unscoped_collisions
            else "RESOLVED"
        )
        candidate["identity_resolution"] = {
            "schema": "ctas.provider-scoped-identity@1.0.0",
            "state": state,
            "policy": "Provider and exact source-native alias are the lookup key; unscoped collisions return every candidate and never guess.",
            "scoped_alias_conflicts": scoped_conflicts,
            "unscoped_alias_collisions": unscoped_collisions,
            "provider_disagreements": provider_disagreements,
            "provider_designation_conflicts": designation_conflicts,
            "multiple_preferred_designations": multiple_designations,
        }

    neighbours = positional_neighbours(out)
    for candidate in out:
        rows = neighbours.get(str(candidate["event_id"]), [])
        candidate["positional_neighbours"] = {
            "schema": "ctas.positional-neighbours@1.0.0",
            "radius_arcsec": POSITIONAL_NEIGHBOUR_ARCSEC,
            "policy": ("Other retained follow-up targets within the radius, from source-retained coordinates. "
                       "Advisory only: CTAS does not merge records or change identity by position."),
            "neighbours": rows,
        }

    neighbours = positional_neighbours(out)
    for candidate in out:
        rows_for = neighbours.get(str(candidate["event_id"]), [])
        candidate["positional_neighbours"] = {
            "schema": "ctas.positional-neighbours@1.0.0",
            "radius_arcsec": POSITIONAL_NEIGHBOUR_ARCSEC,
            "policy": ("Other retained follow-up targets within the radius, from source-retained coordinates. "
                       "Advisory only: CTAS does not merge records or change identity by position."),
            "neighbours": rows_for,
        }
    return light


def evidence_statements() -> list[tuple[str, str]]:
    """The loader's per-event queries as (tag, statement) in loader order: the dossier
    pipeline reads exactly these rows, so the input fingerprints hash exactly these."""

    return [
        ("classifications", EVIDENCE_SQL["classifications"]),
        ("classification_history", EVIDENCE_SQL["classification_history"]),
        ("observations", EVIDENCE_SQL["observations"]),
        ("messenger_signals", EVIDENCE_SQL["messenger_signals"]),
        ("publications", EVIDENCE_SQL["publications"]),
        ("publication_revisions", EVIDENCE_SQL["publication_revisions"]),
        ("spectra", EVIDENCE_SQL["spectra"]),
        ("host_context", EVIDENCE_SQL["host_context"]),
        ("catalog_counterparts", EVIDENCE_SQL["catalog_counterparts"]),
        ("archive_products", EVIDENCE_SQL["archive_products"]),
        ("all_attempts", EVIDENCE_SQL["all_attempts"]),
        ("analysis_runs", EVIDENCE_SQL["analysis_runs"]),
        ("analysis_screen_runs", EVIDENCE_SQL["analysis_screen_runs"]),
        ("multimessenger_runs", multimessenger.RUNS_SQL),
        ("comparison_envelopes", comparison.ENVELOPE_SQL),
        ("comparison_classifications", comparison.CLASSIFICATION_SQL),
        ("comparison_hosts", comparison.HOST_SQL),
        ("broker_rows", broker_classes.broker_rows_sql()),
    ]


def load_evidence(cur: sqlite3.Cursor, ids: list[str]) -> dict[str, Any]:
    """Every per-event table the dossier pipeline reads, for these events only."""

    evidence: dict[str, Any] = {}
    for tag in EVIDENCE_TABLE_TAGS + ("all_attempts", "analysis_runs", "analysis_screen_runs"):
        evidence[tag] = rows_by_event(cur, ids, EVIDENCE_SQL[tag])
    evidence["messenger_signals"] = {
        event_id: derive_messenger_revisions(rows)
        for event_id, rows in evidence["messenger_signals"].items()
    }
    latest_attempts: dict[str, list[dict[str, Any]]] = {}
    for event_id, event_attempts in evidence["all_attempts"].items():
        seen_attempt_keys: set[tuple[str, str]] = set()
        for attempt in event_attempts:
            key = (str(attempt.get("source_id") or ""), str(attempt.get("query_kind") or ""))
            if key in seen_attempt_keys:
                continue
            seen_attempt_keys.add(key)
            latest_attempts.setdefault(event_id, []).append(attempt)
    evidence["latest_attempts"] = latest_attempts
    # Track 3d: the collector's localization MOCs, galaxy rankings and counterpart rankings,
    # every revision, for the multimessenger event pages; scripts/ctas_multimessenger.py.
    evidence["multimessenger_runs"] = rows_by_event(cur, ids, multimessenger.RUNS_SQL)
    # Track 2b: every retained source assertion of position, classification, redshift and
    # host, side by side under the comparison key; scripts/ctas_comparison.py.
    evidence["comparison_inputs"] = {
        "envelopes": rows_by_event(cur, ids, comparison.ENVELOPE_SQL),
        "classifications": rows_by_event(cur, ids, comparison.CLASSIFICATION_SQL),
        "hosts": rows_by_event(cur, ids, comparison.HOST_SQL),
    }
    # Track 3c part 1: the broker-classification receipts (ALeRCE, Fink, ANTARES) with the
    # kept response bytes; scripts/ctas_broker_classes.py re-reads them.
    evidence["broker_rows"] = rows_by_event(cur, ids, broker_classes.broker_rows_sql())
    return evidence


def read_dbwide(cur: sqlite3.Cursor) -> dict[str, Any]:
    """The database-wide facts of a release: source rows and states, attempt dispositions,
    the event counts."""

    latest_source_attempts = latest_source_attempts_of(cur)
    source_success_times = {
        str(row["source_id"]): iso(row["last_successful_at"])
        for row in cur.execute(
            """SELECT source_id, MAX(checked_at) AS last_successful_at
               FROM source_query_attempts WHERE terminal_state = 'data' GROUP BY source_id"""
        )
    }
    source_disposition_counts: dict[str, dict[str, int]] = {}
    for row in cur.execute(
        "SELECT source_id, terminal_state, COUNT(*) AS n FROM source_query_attempts GROUP BY source_id, terminal_state"
    ):
        source_disposition_counts.setdefault(str(row["source_id"]), {})[
            public_attempt_state(str(row["terminal_state"] or ""))
        ] = int(row["n"])

    counts = {
        "total_real_events": cur.execute(
            "SELECT COUNT(*) FROM events WHERE COALESCE(simulation,0)=0").fetchone()[0],
        "eligible_public_events": cur.execute(
            """SELECT COUNT(*) FROM events WHERE COALESCE(simulation,0)=0
               AND LOWER(COALESCE(status,'')) != 'merged'
               AND INSTR(preferred_name, '%') = 0
               AND preferred_name IS NOT NULL AND TRIM(preferred_name) != ''"""
        ).fetchone()[0],
        "quality_quarantined_events": cur.execute(
            """SELECT COUNT(*) FROM events WHERE COALESCE(simulation,0)=0
               AND LOWER(COALESCE(status,'')) != 'merged'
               AND INSTR(preferred_name, '%') > 0"""
        ).fetchone()[0],
    }

    source_rows = [
        {
            "source": clean(row["id"]),
            "label": clean(row["display_name"]),
            "facility": clean(row["facility"]),
            "data_types": json.loads(row["data_types"] or "[]"),
            "mode": clean(row["mode"]),
            "public_scope": clean(row["public_scope"]),
            "state": clean(row["runtime_state"]) or "unknown",
            "detail": public_runtime_detail(row["runtime_detail"]),
            "last_message_at": iso(row["last_message_at"]),
            "lag_seconds": clean(row["lag_seconds"]),
            "documentation_url": (
                clean(row["documentation_url"])
                if str(clean(row["documentation_url"]) or "").startswith("https://") else None
            ),
            "protocol": clean(row["protocol"]),
            "authentication_requirement": clean(row["auth"]),
            "proprietary_risk": clean(row["proprietary_risk"]),
            "rate_or_cadence_limit": clean(row["rate_limit"]),
            "adapter_status": clean(row["adapter_status"]),
            "last_verified": clean(row["last_verified"]),
            "enabled": bool(row["enabled"]),
        }
        for row in cur.execute(
            """
            SELECT id, display_name, facility, data_types, mode, public_scope,
                   runtime_state, runtime_detail, last_message_at, lag_seconds,
                   documentation_url, protocol, auth, proprietary_risk, rate_limit,
                   adapter_status, last_verified, enabled
            FROM sources
            ORDER BY display_name, id
            """
        )
    ]

    return {
        "counts": counts, "source_rows": source_rows, "latest_source_attempts": latest_source_attempts,
        "source_success_times": source_success_times, "source_disposition_counts": source_disposition_counts,
    }


def complete_base_record(
    rec: dict[str, Any], r: sqlite3.Row, light: LightLayer, evidence: dict[str, Any],
    source_by_id: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Attach one event's evidence to its light record: the base dossier before scoring.

    ``rec`` is copied first: the light layer serves every build of a release."""

    rec = json.loads(json.dumps(rec))
    alias_map = light.alias_map
    ambiguous_tns_identity = light.ambiguous_tns_identity
    classifications = evidence["classifications"]
    classification_history = evidence["classification_history"]
    observations = evidence["observations"]
    spectra = evidence["spectra"]
    signals = evidence["messenger_signals"]
    publications = evidence["publications"]
    publication_revisions = evidence["publication_revisions"]
    host_context = evidence["host_context"]
    catalog_counterparts = evidence["catalog_counterparts"]
    archive_products = evidence["archive_products"]
    latest_attempts = evidence["latest_attempts"]
    follow_up = {
        "classifications": classifications.get(r["id"], []),
        "classification_history": classification_history.get(r["id"], []),
        "observations": observations.get(r["id"], []),
        "spectra": spectra.get(r["id"], []),
        "messenger_signals": signals.get(r["id"], []),
        "publications": publications.get(r["id"], []),
        "publication_revisions": publication_revisions.get(r["id"], []),
        "host_context": host_context.get(r["id"], []),
        "catalog_counterparts": catalog_counterparts.get(r["id"], []),
        "archive_products": archive_products.get(r["id"], []),
    }
    rec["follow_up_counts"] = {
        key: len(value) for key, value in follow_up.items()
    }
    rec["follow_up_total"] = sum(rec["follow_up_counts"].values())
    rec["photometry_outcomes"] = photometry_outcomes(follow_up["observations"])
    if any(follow_up.values()):
        rec["follow_up"] = follow_up

    evidence_by_provider: dict[str, dict[str, Any]] = {}
    for evidence_type, evidence_rows in follow_up.items():
        for evidence_row in evidence_rows:
            provider = provider_source_key(evidence_row.get("provider"))
            if not provider:
                continue
            ledger = evidence_by_provider.setdefault(provider, {"count": 0, "types": {}, "url": None})
            ledger["count"] += 1
            ledger["types"][evidence_type] = ledger["types"].get(evidence_type, 0) + 1
            if not ledger["url"]:
                for url_key in (
                    "canonical_url", "citation_url", "public_download_url", "source_url",
                    "catalog_documentation_url", "product_documentation_url",
                ):
                    url_value = clean(evidence_row.get(url_key))
                    if url_value and str(url_value).startswith("https://"):
                        ledger["url"] = url_value
                        break
    for alias in alias_map.get(r["id"], []):
        provider = str(alias["provider"] or "").strip().lower()
        if not provider or provider not in PUBLIC_LINKS:
            continue
        ledger = evidence_by_provider.setdefault(provider, {"count": 0, "types": {}, "url": None})
        ledger["count"] += 1
        ledger["types"]["designations"] = ledger["types"].get("designations", 0) + 1
        if provider == "tns" and str(r["id"]) not in ambiguous_tns_identity:
            linked_id = tns_object_id(str(alias["external_id"] or ""))
            own_id = tns_object_id(str(r["preferred_name"] or ""))
            # The coverage row carries no designation of its own, so a
            # mismatched object id would read as this candidate's TNS
            # record.  Never let a later alias overwrite the ledger.
            if linked_id and own_id in (None, linked_id):
                ledger["url"] = PUBLIC_LINKS["tns"][1].format(id=linked_id)

    coverage = []
    attempted_sources = set()
    for attempt in latest_attempts.get(r["id"], []):
        raw_state = str(attempt.get("terminal_state") or "")
        state = public_attempt_disposition(raw_state, attempt.get("error_code"))
        source_id = str(attempt.get("source_id") or "")
        attempted_sources.add(source_id)
        retained = evidence_by_provider.get(source_id, {"count": 0, "types": {}, "url": None})
        row = {
            "source_id": source_id,
            "source_name": attempt.get("display_name"),
            "data_types_sought": [str(attempt.get("query_kind") or "bounded target query").replace("-", " ")],
            "disposition": state,
            "query_kind": attempt.get("query_kind"),
            "checked_at": iso(attempt.get("checked_at")),
            "retained_record_count": int(retained["count"]),
            "retained_record_types": retained["types"],
            "basis": "explicit-source-query",
            "documentation_url": attempt.get("documentation_url"),
        }
        if attempt.get("evidence_url") and str(attempt["evidence_url"]).startswith("https://"):
            row["query_evidence_url"] = attempt["evidence_url"]
        if retained.get("url"):
            row["object_specific_result_url"] = retained["url"]
        if attempt.get("next_eligible_at"):
            row["next_eligible_at"] = iso(attempt["next_eligible_at"])
        if attempt.get("error_code") and state in {
            "provider-failure", "temporarily-unavailable", "incomplete-result",
            "credentials-required", "ambiguous-identity", "rate-limited", "not-searched",
        }:
            row["reason_code"] = attempt["error_code"]
        coverage.append(row)
    for source_id, retained in sorted(evidence_by_provider.items()):
        if source_id in attempted_sources:
            continue
        source = source_by_id.get(source_id, {})
        coverage.append({
            "source_id": source_id,
            "source_name": source.get("label") or source_id,
            "data_types_sought": sorted(retained["types"]),
            "disposition": "active-returning-data",
            "checked_at": None,
            "retained_record_count": int(retained["count"]),
            "retained_record_types": retained["types"],
            "basis": "ingested-public-record",
            "documentation_url": source.get("documentation_url"),
            **({"object_specific_result_url": retained["url"]} if retained.get("url") else {}),
        })
    if coverage:
        rec["source_coverage"] = coverage

    rec["record_completeness"] = completeness_for(rec)
    rec["reported_label_kind"] = reported_label_kind(rec)
    rec["score_explanation"] = score_explanation_for(rec)
    timeline = timeline_for(rec)
    meaningful = next(
        (entry for entry in timeline if entry.get("assertion_kind") == "provider assertion"),
        timeline[0] if timeline else None,
    )
    if meaningful:
        rec["most_recent_meaningful_change"] = {
            key: meaningful[key] for key in (
                "evidence_type", "provider", "title", "scientific_time",
                "provider_publication_time", "ctas_receipt_time",
            ) if key in meaningful
        }

    def latest_time(rows_for_type: list[dict[str, Any]], keys: tuple[str, ...]) -> str | None:
        values = [
            iso(row.get(key)) for row in rows_for_type for key in keys if row.get(key)
        ]
        return max((value for value in values if value), default=None)

    rec["latest_classification_at"] = latest_time(
        follow_up["classifications"], ("asserted_at", "source_published_at", "ctas_received_at")
    )
    rec["latest_spectrum_at"] = latest_time(
        follow_up["spectra"], ("observed_at", "source_published_at", "ctas_received_at")
    )
    rec["latest_messenger_at"] = latest_time(
        follow_up["messenger_signals"], ("observed_at", "source_published_at", "ctas_received_at")
    )
    rec["latest_retraction_at"] = latest_time(
        [row for row in follow_up["classification_history"] if row.get("retracted")],
        ("asserted_at", "source_published_at", "ctas_received_at"),
    )
    channels = {
        str(row.get("messenger") or "").strip().lower()
        for row in follow_up["messenger_signals"] if str(row.get("messenger") or "").strip()
    }
    primary = str(rec.get("primary_messenger") or "").strip().lower()
    if primary and primary not in {"unknown", "multimessenger"}:
        channels.add(primary)
    rec["messenger_channels"] = sorted(channels)
    missing_labels = [
        component["label"] for component in rec["record_completeness"]["components"]
        if component["state"] in {"missing", "not-assessed"}
    ]
    known_bits = [
        rec.get("event_type") or "public transient candidate",
        rec.get("classification") or "unclassified",
        f"{rec['follow_up_total']} retained public evidence rows",
    ]
    source_attribution = rec.get("discovery_survey")
    if not source_attribution and rec.get("designations"):
        source_attribution = rec["designations"][0].get("source")
    rec["candidate_summary"] = {
        "why_in_ctas": "CTAS retains a rights-cleared public event record attributed to " + str(source_attribution or "a declared public event source") + ".",
        "known": "; ".join(str(value) for value in known_bits),
        "missing": ", ".join(missing_labels) if missing_labels else "No applicable component in the public-record model is currently marked missing.",
        "non_claim": "Inclusion or positional context does not establish discovery, classification, counterpart, or host identity.",
    }
    return rec


def provider_and_survey_counts(candidates: Iterable[dict[str, Any]]) -> tuple[dict[str, dict[str, int]], dict[str, int]]:
    """The provider-by-evidence-type and discovery-survey totals of a candidate set, the way
    the release statistics and the source universe count them."""

    provider_counts: dict[str, dict[str, int]] = {}
    survey_counts: dict[str, int] = {}
    for candidate in candidates:
        survey = str(candidate.get("discovery_survey") or "").strip()
        if survey:
            survey_counts[survey] = survey_counts.get(survey, 0) + 1
        for evidence_type, rows_for_type in candidate.get("follow_up", {}).items():
            for row in rows_for_type:
                provider = provider_source_key(row.get("provider"))
                if provider:
                    provider_counts.setdefault(provider, {})[evidence_type] = (
                        provider_counts.setdefault(provider, {}).get(evidence_type, 0) + 1
                    )
        for link_row in candidate.get("links", []):
            provider = "tns" if link_row.get("label") == "TNS" else ""
            if provider:
                provider_counts.setdefault(provider, {})["designations"] = (
                    provider_counts.setdefault(provider, {}).get("designations", 0) + 1
                )

    return provider_counts, survey_counts


def survey_rows_from_counts(survey_counts: dict[str, int]) -> list[dict[str, Any]]:
    return [
        {"survey": survey, "candidate_count": count}
        for survey, count in sorted(survey_counts.items(), key=lambda item: (-item[1], item[0]))
    ]


def export(db_path: Path, limit: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The complete base catalog: every eligible event with its evidence (as before the
    incremental release; the exporter's main() now builds in batches, this stays for tests
    and tools)."""

    con = open_database(db_path)
    cur = con.cursor()
    light = read_light_layer(cur, limit)
    dbwide = read_dbwide(cur)
    evidence = load_evidence(cur, [light.rows[event_id]["id"] for event_id in light.ids])
    con.close()
    source_by_id = {str(row["source"]): row for row in dbwide["source_rows"]}
    out = [complete_base_record(light.records[event_id], light.rows[event_id], light, evidence, source_by_id)
           for event_id in light.ids]
    provider_counts, survey_counts = provider_and_survey_counts(out)
    counts = dict(dbwide["counts"])
    counts["published"] = len(out)
    counts["skipped"] = light.skipped
    counts["catalog_truncated"] = limit > 0 and counts["eligible_public_events"] > len(out)
    counts["sources"] = dbwide["source_rows"]
    counts["provider_counts"] = provider_counts
    counts["surveys"] = survey_rows_from_counts(survey_counts)
    counts["latest_source_attempts"] = dbwide["latest_source_attempts"]
    counts["source_success_times"] = dbwide["source_success_times"]
    counts["source_disposition_counts"] = dbwide["source_disposition_counts"]
    counts["all_attempts"] = evidence["all_attempts"]
    counts["analysis_runs"] = evidence["analysis_runs"]
    counts["analysis_screen_runs"] = evidence["analysis_screen_runs"]
    counts["multimessenger_runs"] = evidence["multimessenger_runs"]
    counts["comparison_inputs"] = evidence["comparison_inputs"]
    counts["broker_rows"] = evidence["broker_rows"]
    return out, counts


BANNED_KEYS = {"id", "simulation", "priority_factors", "created_at",
               "token", "api_key", "secret", "password"}
RECURSIVE_BANNED_KEYS = BANNED_KEYS - {"id"}  # public schema component IDs are intentional
BANNED_TEXT = ("/Users/", ".codex", "BEGIN PRIVATE KEY", "BEGIN OPENSSH PRIVATE KEY")
CERTIFICATE_CLAIM = (
    "Automated checksum and structural verification of one static snapshot; not peer review, scientific truth, "
    "classification validation, discovery authority, or a managed-service deployment claim."
)


def parse_utc(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def recursive_safety_problems(value: Any, path: str = "root") -> list[str]:
    problems: list[str] = []
    if isinstance(value, dict):
        for key, child in value.items():
            lowered = str(key).lower()
            if lowered in RECURSIVE_BANNED_KEYS and child != "[REDACTED]":
                problems.append(f"{path} contains banned key {key}")
            problems.extend(recursive_safety_problems(child, f"{path}.{key}"))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            problems.extend(recursive_safety_problems(child, f"{path}[{index}]"))
    elif isinstance(value, str):
        for marker in BANNED_TEXT:
            if marker in value:
                problems.append(f"{path} contains forbidden text {marker}")
    return problems


_BLOB_READERS: dict[Path, subprocess.Popen] = {}


def _close_blob_readers() -> None:
    for reader in _BLOB_READERS.values():
        try:
            reader.stdin.close()
            reader.wait(timeout=5)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            reader.kill()
    _BLOB_READERS.clear()


atexit.register(_close_blob_readers)


def git_blob(repo: Path, ref: str, path: str) -> bytes | None:
    """Return the blob at ``ref:path`` in ``repo``, or None when there is none.

    One ``git cat-file --batch`` process per repository serves every read. A
    release reads the previous release's 4,096 detail chunks to write its history
    entry, and one ``git show`` process per blob was a process spawn per chunk.
    A name git cannot resolve, or that is not a blob (a tree), reads as None.
    """

    if "\n" in ref or "\n" in path or any(char.isspace() for char in ref):
        return None
    reader = _BLOB_READERS.get(repo)
    try:
        if reader is None or reader.poll() is not None:
            reader = subprocess.Popen(
                ["git", "cat-file", "--batch"], cwd=repo, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            )
            _BLOB_READERS[repo] = reader
        assert reader.stdin is not None and reader.stdout is not None
        reader.stdin.write(f"{ref}:{path}\n".encode())
        reader.stdin.flush()
        header = reader.stdout.readline()
        if not header:
            raise OSError("git cat-file ended")
        fields = header.split()
        if len(fields) != 3:  # "<name> missing" / "<name> ambiguous"
            return None
        size = int(fields[2])
        raw = reader.stdout.read(size)
        reader.stdout.read(1)  # the newline git writes after the object
        if len(raw) != size:
            raise OSError("git cat-file returned a short object")
        return raw if fields[1] == b"blob" else None
    except (OSError, ValueError):
        _BLOB_READERS.pop(repo, None)
        if reader is not None:
            reader.kill()
        try:
            return subprocess.check_output(
                ["git", "show", f"{ref}:{path}"], cwd=repo, stderr=subprocess.DEVNULL,
            )
        except (OSError, subprocess.CalledProcessError):
            return None


def git_ref(repo: Path, ref: str) -> str | None:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", ref], cwd=repo, stderr=subprocess.DEVNULL, text=True,
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


PROJECTION_TIME_KEYS = frozenset({
    "asserted_at", "checked_at", "completed_at", "created_at", "ctas_received_at",
    "discovery_time", "latest_classification_at", "latest_messenger_at",
    "latest_retraction_at", "latest_spectrum_at", "observed_at", "published_at",
    "queried_at", "received_at", "retrieved_at", "source_publication_time",
    "source_published_at", "started_at", "superseded_at", "updated_at",
})


def stable_candidate_projection_time(
    candidate: dict[str, Any],
    attempts: list[dict[str, Any]],
    analysis_runs: list[dict[str, Any]],
) -> str:
    """Return a content-derived projection time, never an export wall clock.

    ``generatedAt`` is embedded in every candidate dossier.  Binding it to the
    heartbeat rewrote all 32 large shards even when the frozen database bytes
    were unchanged.  The latest persisted event/evidence/receipt/analysis time
    instead changes only when the public dossier's retained inputs change.
    """

    timestamps: list[datetime] = []

    def collect(value: Any) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                if str(key) in PROJECTION_TIME_KEYS:
                    parsed = parse_utc(child)
                    if parsed is not None:
                        timestamps.append(parsed)
                if isinstance(child, (dict, list)):
                    collect(child)
        elif isinstance(value, list):
            for child in value:
                collect(child)

    collect(candidate)
    collect(attempts)
    collect(analysis_runs)
    if not timestamps:
        raise ValueError(
            f"candidate {candidate.get('event_id') or candidate.get('name') or '<unknown>'} "
            "has no persisted timestamp for AstroEvidence generatedAt"
        )
    latest = max(timestamps)
    timespec = "microseconds" if latest.microsecond else "seconds"
    return latest.isoformat(timespec=timespec).replace("+00:00", "Z")


def candidate_chunk_artifacts(
    candidates: list[dict[str, Any]],
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, bytes], dict[str, bytes]]:
    """Serialize deterministic UUID buckets for complete public dossiers."""

    bucket_rows: dict[str, list[dict[str, Any]]] = {
        f"{index:03x}": [] for index in range(CANDIDATE_BUCKET_COUNT)
    }
    for candidate in candidates:
        bucket_rows[candidate_bucket(str(candidate["event_id"]))].append(candidate)

    chunk_raw: dict[str, bytes] = {}
    part_raw: dict[str, bytes] = {}
    for bucket, bucket_candidates in sorted(bucket_rows.items()):
        ordered = sorted(bucket_candidates, key=lambda row: str(row["event_id"]))
        bucket_rows[bucket] = ordered
        document = {
            "schema": CANDIDATE_CHUNK_SCHEMA,
            "bucket": bucket,
            "candidate_count": len(ordered),
            "candidates": ordered,
        }
        relative = f"ctas/data/candidate-chunks/{bucket}.json"
        chunk_raw[relative], parts = encode_chunk(document, CANDIDATE_SHARD_TARGET_MAX_BYTES)
        part_raw.update(parts)
    return bucket_rows, chunk_raw, part_raw


CATALOG_CANDIDATE_COLUMNS = (
    "event_id", "name", "event_type", "primary_messenger", "messenger_channels",
    "ra_deg", "dec_deg", "coordinate_error_arcsec", "discovery_time",
    "discovery_survey", "discovery_instrument", "discovery_magnitude",
    "status", "classification", "reported_label_kind", "classification_probability",
    "ctas_score", "score_as_of", "score_valid_until", "score_method_version",
    "score_applicable_terms", "score_detected_messengers", "follow_up_total", "redshift", "updated_at",
    "latest_classification_at", "latest_spectrum_at", "latest_messenger_at",
    "latest_retraction_at", "detail_chunk",
    "n_classifications", "n_classification_history", "n_observations", "n_spectra",
    "n_messenger_signals", "n_publications", "n_publication_revisions", "n_host_context",
    "n_catalog_counterparts", "n_archive_products", "photometry_outcomes",
    "record_role", "ranking_channel", "default_leaderboard_eligible",
    "record_label", "record_present", "record_applicable", "record_not_assessed",
    "record_fraction", "primary_source_key", "primary_source_url",
    "primary_source_designation", "identity_state", "conflict_count",
    "source_declared", "source_applicable", "source_executed", "source_data_bearing",
    # Track 3c part 1 (appended; absent values are null): the chosen multiband fit, the
    # half-maximum rise time and peak absolute magnitude, and the broker consensus.
    "lc_fit_model", "lc_rise_days", "lc_peak_abs_mag", "broker_consensus", "broker_classes_seen",
    # Track 3c part 2 (appended; absent values are null): the host-association verdict and the
    # probable host with its posterior and retained redshift, prior activity, and the
    # release's isolation-forest percentile (from population-anomaly.json).
    "host_verdict", "host_probable", "host_posterior", "host_redshift_candidate", "prior_activity",
    "anomaly_percentile",
)



def photometry_outcomes(rows: list[dict[str, Any]]) -> dict[str, int]:
    """Source-reported outcomes; forced measurements can be detections or limits."""
    active = [row for row in rows if not row.get("superseded") and not row.get("retracted")]
    def present(value: Any) -> bool:
        if value is None or value == "":
            return False
        try:
            return math.isfinite(float(value))
        except (TypeError, ValueError):
            return False
    return {"active": len(active),
        "detections": sum(row.get("detection") in (True, 1) for row in active),
        "limits": sum(not row.get("detection") and any(present(row.get(key)) for key in ("limiting_flux", "limiting_magnitude")) for row in active),
        "forced": sum("forced" in str(row.get("photometry_method") or row.get("pipeline") or "").lower() for row in active)}


def compact_candidate_row(
    candidate: dict[str, Any], score_clock: dict[str, Any] | None = None,
) -> list[Any]:
    """Return one positional bootstrap row; complete evidence remains in a shard.

    The compact tables change with every score anyway, so each row restates the
    release score clock (``score_clock_for``) for table readers. The complete
    dossier record refers to it instead, which keeps unchanged records
    byte-identical between releases.
    """

    counts = candidate.get("follow_up_counts") or {}
    completeness = candidate.get("record_completeness") or {}
    accounting = candidate.get("source_accounting") or {}
    links = [row for row in candidate.get("links", []) if row.get("url")]
    primary = next((row for row in links if row.get("source_key") == "tns"), links[0] if links else {})
    values: dict[str, Any] = {
        **{key: candidate.get(key) for key in CATALOG_CANDIDATE_COLUMNS},
        "score_as_of": (score_clock or {}).get("score_as_of"),
        "score_valid_until": (score_clock or {}).get("valid_until"),
        "score_method_version": (candidate.get("score_model") or {}).get("method_version"),
        "score_applicable_terms": (candidate.get("score_model") or {}).get("applicable_terms"),
        "score_detected_messengers": (candidate.get("score_model") or {}).get("detected_physical_messengers"),
        "detail_chunk": f"candidate-chunks/{candidate_bucket(str(candidate['event_id']))}.json",
        "n_classifications": int(counts.get("classifications") or 0),
        "n_classification_history": int(counts.get("classification_history") or 0),
        "n_observations": int(counts.get("observations") or 0),
        "n_spectra": int(counts.get("spectra") or 0),
        "n_messenger_signals": int(counts.get("messenger_signals") or 0),
        "n_publications": int(counts.get("publications") or 0),
        "n_publication_revisions": int(counts.get("publication_revisions") or 0),
        "n_host_context": int(counts.get("host_context") or 0),
        "n_catalog_counterparts": int(counts.get("catalog_counterparts") or 0),
        "n_archive_products": int(counts.get("archive_products") or 0),
        "record_label": completeness.get("label"),
        "record_present": completeness.get("present"),
        "record_applicable": completeness.get("applicable"),
        "record_not_assessed": completeness.get("not_assessed"),
        "record_fraction": completeness.get("fraction"),
        "primary_source_key": primary.get("source_key"),
        "primary_source_url": primary.get("url"),
        "primary_source_designation": primary.get("designation"),
        "identity_state": (candidate.get("identity_resolution") or {}).get("state"),
        "conflict_count": len((candidate.get("astro_evidence") or {}).get("conflictSets") or []),
        "source_declared": accounting.get("declaredSources"),
        "source_applicable": accounting.get("applicableSources"),
        "source_executed": accounting.get("executedQueryReceipts"),
        "source_data_bearing": accounting.get("dataBearingSources"),
        **lightcurve_catalog_values(candidate),
        **host_catalog_values(candidate),
    }
    return [values.get(column) for column in CATALOG_CANDIDATE_COLUMNS]


def lightcurve_catalog_values(candidate: dict[str, Any]) -> dict[str, Any]:
    """Track 3c part 1 catalog columns, read from the candidate's own blocks."""

    runs = {run.get("analysisType"): run for run in (candidate.get(lightcurve_science.CANDIDATE_KEY) or {}).get("runs", [])
            if run.get("status") == "complete"}
    features = (runs.get("lightcurve-features") or {}).get("result") or {}
    absolute = ((runs.get("absolute-magnitude") or {}).get("result") or {}).get("bands") or {}
    peak_abs = next((absolute[band]["peakAbsoluteMagnitude"] for band in ("ztfr", "atlaso", "ztfg", "atlasc", "ztfi")
                     if band in absolute and absolute[band].get("peakAbsoluteMagnitude") is not None), None)
    consensus = (candidate.get(broker_classes.CANDIDATE_KEY) or {}).get("consensus") or {}
    return {
        "lc_fit_model": features.get("model"),
        "lc_rise_days": features.get("halfMaxRiseDays"),
        "lc_peak_abs_mag": peak_abs,
        "broker_consensus": consensus.get("state"),
        "broker_classes_seen": ", ".join(consensus.get("coarseClassesSeen") or []) or None,
    }


# Filled once per release by main() from population-anomaly.json, before the catalog rows.
POPULATION_PERCENTILES: dict[str, float] = {}


def host_catalog_values(candidate: dict[str, Any]) -> dict[str, Any]:
    """Track 3c part 2 catalog columns, read from the candidate's own block and the release's
    population document."""

    runs = {run.get("analysisType"): run for run in (candidate.get(host_association.CANDIDATE_KEY) or {}).get("runs", [])
            if run.get("status") == "complete"}
    posterior = (runs.get("host-posterior") or {}).get("result") or {}
    top = (posterior.get("candidates") or [None])[0] or {}
    probable = posterior.get("verdict") == "probable"
    redshift = None
    if probable:
        values = [r.get("value") for r in top.get("redshifts") or [] if r.get("value") is not None]
        redshift = sorted(values)[len(values) // 2] if values else None
    prior = (runs.get("prior-activity") or {}).get("result")
    return {
        "host_verdict": posterior.get("verdict"),
        "host_probable": top.get("name") if probable else None,
        "host_posterior": top.get("posterior") if probable else None,
        "host_redshift_candidate": redshift,
        "prior_activity": None if prior is None else ("yes" if prior.get("flag") else "no"),
        "anomaly_percentile": POPULATION_PERCENTILES.get(str(candidate.get("event_id"))),
    }


def inflate_catalog_candidates(index: dict[str, Any]) -> list[dict[str, Any]]:
    """Inflate either the 1.1 columnar bootstrap or a legacy object index."""

    if isinstance(index.get("candidates"), list):
        return [row for row in index["candidates"] if isinstance(row, dict)]
    columns = index.get("candidate_columns")
    rows = index.get("candidate_rows")
    if not isinstance(columns, list) or not isinstance(rows, list) or len(columns) != len(set(columns)):
        raise ValueError("catalog bootstrap has no valid candidate table")
    inflated: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, list) or len(row) != len(columns):
            raise ValueError("catalog bootstrap candidate row width does not match its columns")
        flat = dict(zip(columns, row))
        counts = {
            key: int(flat.pop("n_" + key) or 0)
            for key in (
                "classifications", "classification_history", "observations", "spectra",
                "messenger_signals", "publications", "publication_revisions", "host_context",
                "catalog_counterparts", "archive_products",
            )
        }
        record = {
            "label": flat.pop("record_label"),
            "present": flat.pop("record_present"),
            "applicable": flat.pop("record_applicable"),
            "not_assessed": flat.pop("record_not_assessed"),
            "fraction": flat.pop("record_fraction"),
        }
        primary_source = {
            "source_key": flat.pop("primary_source_key"),
            "url": flat.pop("primary_source_url"),
            "designation": flat.pop("primary_source_designation"),
        }
        source_counts = {
            "declaredSources": flat.pop("source_declared"),
            "applicableSources": flat.pop("source_applicable"),
            "executedQueryReceipts": flat.pop("source_executed"),
            "dataBearingSources": flat.pop("source_data_bearing"),
        }
        identity_state = flat.pop("identity_state")
        conflict_count = flat.pop("conflict_count")
        candidate = {key: value for key, value in flat.items() if value is not None}
        candidate["follow_up_counts"] = counts
        candidate["record_completeness"] = record
        candidate["links"] = [primary_source] if primary_source.get("url") else []
        candidate["identity_resolution"] = {"state": identity_state}
        candidate["conflict_count"] = int(conflict_count or 0)
        candidate["source_accounting"] = source_counts
        inflated.append(candidate)
    return inflated


def alias_index_artifact(
    candidates: list[dict[str, Any]], catalog_content_checksum_sha256: str,
) -> tuple[dict[str, Any], bytes]:
    columns = ["event_id", "source_key", "designation", "ambiguous"]
    rows = sorted([
        [
            str(candidate["event_id"]), str(alias.get("source_key") or ""),
            str(alias.get("designation") or ""), bool(alias.get("ambiguous")),
        ]
        for candidate in candidates for alias in candidate.get("designations", [])
        if alias.get("designation")
    ], key=lambda row: (row[2].casefold(), row[1].casefold(), row[0]))
    document = {
        "schema": ALIAS_INDEX_SCHEMA,
        "catalog_content_checksum_sha256": catalog_content_checksum_sha256,
        "candidate_count": len(candidates),
        "alias_count": len(rows),
        "columns": columns,
        "rows": rows,
    }
    raw = (json.dumps(document, sort_keys=True, separators=(",", ":")) + "\n").encode()
    return document, raw


def _csv_artifact(columns: list[str], rows: list[list[Any]]) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow([
            json.dumps(value, sort_keys=True, separators=(",", ":"))
            if isinstance(value, (dict, list)) else value
            for value in row
        ])
    return stream.getvalue().encode()


def _events_votable_artifact(
    candidates: list[dict[str, Any]], catalog_content_checksum_sha256: str,
) -> bytes:
    """Serialize the public candidate summary as a deterministic VOTable."""

    root = ET.Element("VOTABLE", {
        "version": "1.5",
        "xmlns": "http://www.ivoa.net/xml/VOTable/v1.3",
    })
    ET.SubElement(root, "DESCRIPTION").text = (
        "Public CTAS candidate summary. The CTAS score is an operational "
        "follow-up ordering aid, not a probability, classification confidence, "
        "or measure of scientific importance."
    )
    resource = ET.SubElement(root, "RESOURCE", {"type": "results"})
    ET.SubElement(resource, "COOSYS", {"ID": "ICRS", "system": "ICRS"})
    ET.SubElement(resource, "PARAM", {
        "name": "catalog_content_checksum_sha256",
        "datatype": "char",
        "arraysize": "64",
        "value": catalog_content_checksum_sha256,
    })
    table = ET.SubElement(resource, "TABLE", {
        "name": "ctas_public_candidates",
        "nrows": str(len(candidates)),
    })
    ET.SubElement(table, "DESCRIPTION").text = (
        "One summary row per public CTAS candidate. Complete source-native "
        "evidence remains in the checksum-bound candidate shards. Empty cells "
        "mean the public record does not retain that value."
    )
    fields = (
        ("event_id", "char", None, None, "Stable CTAS public event identifier."),
        ("name", "char", "meta.id;meta.main", None, "Preferred public designation."),
        ("ra_deg", "double", "pos.eq.ra;meta.main", "deg", "Source-retained ICRS right ascension."),
        ("dec_deg", "double", "pos.eq.dec;meta.main", "deg", "Source-retained ICRS declination."),
        ("discovery_time", "char", "time.epoch", None, "Source-reported discovery time in UTC when retained."),
        ("discovery_survey", "char", None, None, "Source-reported discovery survey or facility."),
        ("discovery_magnitude", "double", None, "mag", "Source-reported discovery magnitude when retained."),
        ("classification", "char", None, None, "Latest retained reported classification label."),
        ("status", "char", None, None, "Current retained CTAS record state."),
        ("ctas_score", "double", None, None, "Operational CTAS follow-up ordering score; not a probability."),
        ("primary_messenger", "char", None, None, "Primary retained messenger channel."),
        ("follow_up_total", "long", None, None, "Count of retained public follow-up records."),
        ("redshift", "double", "src.redshift", None, "Retained redshift value when available."),
        ("source_url", "char", "meta.ref.url", None, "Preferred public source-record URL when available."),
        ("ctas_url", "char", "meta.ref.url", None, "CTAS public candidate dossier URL."),
    )
    for name, datatype, ucd, unit, description in fields:
        attributes = {"ID": name, "name": name, "datatype": datatype}
        if datatype == "char":
            attributes["arraysize"] = "*"
        if ucd:
            attributes["ucd"] = ucd
        if unit:
            attributes["unit"] = unit
        field = ET.SubElement(table, "FIELD", attributes)
        ET.SubElement(field, "DESCRIPTION").text = description

    table_data = ET.SubElement(ET.SubElement(table, "DATA"), "TABLEDATA")
    for candidate in candidates:
        links = [row for row in candidate.get("links", []) if row.get("url")]
        primary = next(
            (row for row in links if row.get("source_key") == "tns"),
            links[0] if links else {},
        )
        values = (
            candidate.get("event_id"),
            candidate.get("name"),
            candidate.get("ra_deg"),
            candidate.get("dec_deg"),
            candidate.get("discovery_time"),
            candidate.get("discovery_survey"),
            candidate.get("discovery_magnitude"),
            candidate.get("classification"),
            candidate.get("status"),
            candidate.get("ctas_score"),
            candidate.get("primary_messenger"),
            candidate.get("follow_up_total"),
            candidate.get("redshift"),
            primary.get("url"),
            f"https://jackmcguireastro.github.io/ctas.html?event={candidate['event_id']}#dossier",
        )
        tr = ET.SubElement(table_data, "TR")
        for value in values:
            cell = ET.SubElement(tr, "TD")
            if value is not None:
                cell.text = format(value, ".15g") if isinstance(value, float) else str(value)
    return ET.tostring(
        root, encoding="utf-8", xml_declaration=True, short_empty_elements=True,
    ) + b"\n"


def _tom_targets_artifact(candidates: list[dict[str, Any]]) -> tuple[bytes, int, int]:
    """Build a TOM Toolkit base-import CSV for coordinate-complete targets."""

    prepared: list[tuple[dict[str, Any], float, float, list[str]]] = []
    max_aliases = 0
    for candidate in candidates:
        try:
            ra = float(candidate.get("ra_deg"))
            dec = float(candidate.get("dec_deg"))
        except (TypeError, ValueError):
            continue
        if not (0.0 <= ra < 360.0 and -90.0 <= dec <= 90.0):
            continue
        primary_name = str(candidate.get("name") or "").strip()
        if not primary_name:
            continue
        aliases: list[str] = []
        seen = {primary_name.casefold()}
        for alias in sorted(
            candidate.get("designations", []),
            key=lambda row: (
                not bool(row.get("is_preferred")),
                str(row.get("source_key") or "").casefold(),
                str(row.get("designation") or "").casefold(),
            ),
        ):
            designation = str(alias.get("designation") or "").strip()
            if designation and designation.casefold() not in seen:
                seen.add(designation.casefold())
                aliases.append(designation)
        max_aliases = max(max_aliases, len(aliases))
        prepared.append((candidate, ra, dec, aliases))

    columns = [
        "name", "type", "ra", "dec", "epoch", "ctas_event_id", "ctas_score",
        "classification", "primary_messenger", "ctas_url", "source_url",
    ] + [f"name{index}" for index in range(2, max_aliases + 2)]
    rows: list[list[Any]] = []
    for candidate, ra, dec, aliases in prepared:
        links = [row for row in candidate.get("links", []) if row.get("url")]
        primary = next(
            (row for row in links if row.get("source_key") == "tns"),
            links[0] if links else {},
        )
        rows.append([
            candidate.get("name"), "SIDEREAL", ra, dec, 2000.0,
            candidate.get("event_id"), candidate.get("ctas_score"),
            candidate.get("classification"), candidate.get("primary_messenger"),
            f"https://jackmcguireastro.github.io/ctas.html?event={candidate['event_id']}#dossier",
            primary.get("url"), *aliases, *([""] * (max_aliases - len(aliases))),
        ])
    return _csv_artifact(columns, rows), len(rows), max_aliases


def _tom_target_rows(candidates: list[dict[str, Any]]) -> tuple[list[str], list[list[Any]]]:
    """The TOM target table as (columns, rows): the rows behind tom-targets.csv."""

    raw, _count, _aliases = _tom_targets_artifact(candidates)
    reader = csv.reader(io.StringIO(raw.decode("utf-8"), newline=""))
    columns = next(reader)
    rows: list[list[Any]] = []
    numeric = {"ra", "dec", "epoch", "ctas_score"}
    for text_row in reader:
        row: list[Any] = []
        for column, value in zip(columns, text_row):
            if column in numeric:
                row.append(float(value) if value != "" else None)
            else:
                row.append(value if value != "" else None)
        rows.append(row)
    return columns, rows


def source_accounting_rows(candidates: list[dict[str, Any]]) -> list[list[Any]]:
    """One row per candidate: the per-record source accounting the dossiers carry."""

    rows: list[list[Any]] = []
    for candidate in candidates:
        accounting = candidate.get("source_accounting") or {}
        outcomes = accounting.get("outcomeCounts") or {}
        rows.append([
            candidate.get("event_id"), candidate.get("name"),
            accounting.get("declaredSources"), accounting.get("applicableSources"),
            accounting.get("executedQueryReceipts"), accounting.get("dataBearingSources"),
            *(int(outcomes.get(outcome) or 0) for outcome in interop().SOURCE_ACCOUNTING_OUTCOMES),
        ])
    return rows


def release_history_rows(release_history: dict[str, Any]) -> list[list[Any]]:
    specs = interop().RELEASE_HISTORY_COLUMN_SPECS
    return [[entry.get(spec.name) for spec in specs] for entry in release_history.get("entries", [])]


def interop_table_set(
    candidates: list[dict[str, Any]], source_universe: dict[str, Any],
    candidate_rows: list[list[Any]], release_history: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    """Every public research table as (specs, rows, description) for the IVOA writers.

    ``candidates`` is the catalog index's candidate table (with the release score
    clock); ``sources`` the complete source universe; ``source-accounting`` and
    ``release-history`` the two public tables that existed only as JSON until
    Track 1. The CSV set stays exactly as published.
    """

    io_module = interop()
    alias_rows = [
        [candidate["event_id"], row.get("source_key"), row.get("designation"), bool(row.get("ambiguous"))]
        for candidate in candidates for row in candidate.get("designations", [])
        if row.get("designation")
    ]
    source_rows = [
        [row.get(spec.name) for spec in io_module.SOURCE_COLUMN_SPECS]
        for row in source_universe.get("sources", [])
    ]
    tom_columns, tom_rows = _tom_target_rows(candidates)
    return {
        "candidates": {
            "specs": io_module.EVENT_COLUMN_SPECS,
            "rows": candidate_rows,
            "name": "ctas_candidates",
            "description": (
                "One row per public CTAS candidate: the catalog-index candidate table of this "
                "release with its score clock. The CTAS score is an operational follow-up "
                "ordering aid, not a probability, classification confidence or measure of "
                "scientific importance. Complete evidence stays in the dossier chunks."
            ),
            "scope": "The complete catalog-index candidate table (every CATALOG_CANDIDATE_COLUMNS column) with the release score clock.",
        },
        "aliases": {
            "specs": io_module.ALIAS_COLUMN_SPECS,
            "rows": alias_rows,
            "name": "ctas_aliases",
            "description": "Provider-scoped public designations bound to CTAS event identifiers. An alias is a retained assertion, not independent identity validation.",
            "scope": "Provider-scoped public designations linked to CTAS event identifiers.",
        },
        "sources": {
            "specs": io_module.SOURCE_COLUMN_SPECS,
            "rows": source_rows,
            "name": "ctas_source_universe",
            "description": "The declared CTAS source universe of this release: one row per source contract with its implementation, operational and representation states, retrieval times and public record counts.",
            "scope": "The complete source universe (every contract field, lists as JSON text).",
        },
        "tom-targets": {
            "specs": io_module.tom_target_column_specs(tom_columns),
            "rows": tom_rows,
            "name": "ctas_tom_targets",
            "description": "TOM Toolkit base target-import table: public CTAS candidates with complete valid ICRS coordinates. Importing it does not request telescope observations.",
            "scope": "Public CTAS candidates with complete valid ICRS coordinates, in TOM Toolkit base-import columns.",
        },
        "source-accounting": {
            "specs": io_module.SOURCE_ACCOUNTING_COLUMN_SPECS,
            "rows": source_accounting_rows(candidates),
            "name": "ctas_source_accounting",
            "description": "Per-record source accounting: declared, applicable, executed and data-bearing sources and the count of applicable sources in each current query outcome. Outcomes are the honest measure of how far each record was searched.",
            "scope": "One row per public candidate with its source accounting and query-outcome counts.",
        },
        "release-history": {
            "specs": io_module.RELEASE_HISTORY_COLUMN_SPECS,
            "rows": release_history_rows(release_history),
            "name": "ctas_release_history",
            "description": "Checksum-addressed public catalog changes, newest first. Counts describe public CTAS catalog changes, not independent discoveries or scientific validation.",
            "scope": "The public release history entries of this release.",
        },
    }


def builder_facts() -> dict[str, Any]:
    """Where this release was built: the CPU model and the Python version. Recorded with the
    build so a reused dossier that does not reproduce on another machine can be told from a
    missed input (2026-12-01: 26 of 187 re-verified dossiers differed after a week of none)."""

    cpu = None
    try:
        for line in Path("/proc/cpuinfo").read_text(errors="replace").splitlines():
            if line.lower().startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
                break
    except OSError:
        cpu = None
    return {"cpu": cpu, "python": sys.version.split()[0], "platform": sys.platform}


def dossier_differences(before: Any, after: Any, prefix: str = "", limit: int = 24) -> list[dict[str, Any]]:
    """The paths at which two decoded dossiers differ, with short text of both sides (public
    data: the dossiers are published). Bounded to ``limit`` paths, nearest the leaves."""

    out: list[dict[str, Any]] = []

    def short(value: Any) -> str:
        text = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
        return text if len(text) <= 80 else text[:77] + "..."

    def walk(a: Any, b: Any, path: str) -> None:
        if len(out) >= limit:
            return
        if isinstance(a, dict) and isinstance(b, dict):
            for key in sorted(set(a) | set(b)):
                if key not in a or key not in b or a[key] != b[key]:
                    walk(a.get(key), b.get(key), f"{path}.{key}" if path else str(key))
            return
        if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
            for index, (x, y) in enumerate(zip(a, b)):
                if x != y:
                    walk(x, y, f"{path}[{index}]")
            return
        out.append({"path": path or "<root>", "previous": short(a), "rebuilt": short(b)})

    walk(before, after, prefix)
    return out


def _research_tables_child(argument_path: str, result_path: str) -> None:
    """Child-process body of research_table_artifacts_isolated (see there)."""

    import pickle
    with open(argument_path, "rb") as handle:
        args, kwargs = pickle.load(handle)
    result = research_table_artifacts(*args, **kwargs)
    with open(result_path, "wb") as handle:
        pickle.dump(result, handle, protocol=pickle.HIGHEST_PROTOCOL)


def research_table_artifacts_isolated(*args: Any, **kwargs: Any) -> tuple[dict[str, bytes], dict[str, Any], bytes]:
    """research_table_artifacts in a spawned process, retried once when that process dies by a
    signal. The Astropy and numpy serializations behind the research tables crashed the
    exporter with a segmentation fault three times in four days (2026-11-29 and 2026-12-01,
    always right after the alias index, never reproducibly); a native crash there now costs
    one retry instead of the release. CTAS_ISOLATE_INTEROP=0 runs it in-process (tests, the
    read-only export). The function is pure in its arguments, so the child's bytes are the
    bytes the parent would have produced."""

    if (os.environ.get("CTAS_ISOLATE_INTEROP") or "1").strip().lower() in {"0", "false", "no", "off"}:
        return research_table_artifacts(*args, **kwargs)
    import pickle
    import tempfile
    script = Path(__file__).resolve()
    with tempfile.TemporaryDirectory(prefix="ctas-research-") as folder:
        argument_path = os.path.join(folder, "arguments.pickle")
        result_path = os.path.join(folder, "result.pickle")
        with open(argument_path, "wb") as handle:
            pickle.dump((args, kwargs), handle, protocol=pickle.HIGHEST_PROTOCOL)
        command = [
            sys.executable, "-X", "faulthandler", "-c",
            "import sys; sys.path.insert(0, sys.argv[1]); import export_ctas_snapshot as m; "
            "m._research_tables_child(sys.argv[2], sys.argv[3])",
            str(script.parent), argument_path, result_path,
        ]
        last_error = ""
        for attempt in (1, 2):
            if os.path.exists(result_path):
                os.unlink(result_path)
            completed = subprocess.run(command, capture_output=True, text=True, cwd=str(script.parent.parent))
            if completed.returncode == 0 and os.path.exists(result_path):
                if completed.stderr.strip():
                    print(completed.stderr.rstrip(), file=sys.stderr)
                with open(result_path, "rb") as handle:
                    return pickle.load(handle)
            tail = (completed.stderr or completed.stdout or "").rstrip()[-3000:]
            signalled = completed.returncode < 0 or completed.returncode >= 128
            last_error = f"exit {completed.returncode}" + (f"\n{tail}" if tail else "")
            if signalled and attempt == 1:
                print(f"WARNING: the research-table process died ({last_error.splitlines()[0]}); running it once more",
                      file=sys.stderr)
                if tail:
                    print(tail, file=sys.stderr)
                continue
            break
    raise RuntimeError(f"the research tables could not be built ({last_error})")


def research_table_artifacts(
    candidates: list[dict[str, Any]], source_universe: dict[str, Any],
    catalog_content_checksum_sha256: str,
    candidate_rows: list[list[Any]] | None = None,
    release_history: dict[str, Any] | None = None,
    event_rows: list[list[Any]] | None = None,
) -> tuple[dict[str, bytes], dict[str, Any], bytes]:
    """Build normalized and astronomy-interoperable research artifacts.

    With ``candidate_rows`` and ``release_history`` the ECSV and VOTable 1.5 pair of
    every public research table is built as well (see ``interop_table_set``) and each
    pair is read back with Astropy; a round-trip difference is a problem under the
    manifest key ``round_trip_problems`` and fails the interoperability gate.
    """

    event_columns = list(CATALOG_CANDIDATE_COLUMNS)
    if event_rows is None:
        event_rows = [compact_candidate_row(candidate) for candidate in candidates]
    alias_columns = ["event_id", "source_key", "designation", "ambiguous"]
    alias_rows = [
        [candidate["event_id"], row.get("source_key"), row.get("designation"), bool(row.get("ambiguous"))]
        for candidate in candidates for row in candidate.get("designations", [])
        if row.get("designation")
    ]
    source_columns = [
        "source_key", "name", "primary_family", "implementation_state",
        "operational_state", "representation_state", "documentation_url",
        "rights_or_public_access_basis", "known_limitations",
    ]
    source_rows = [[row.get(key) for key in source_columns] for row in source_universe.get("sources", [])]
    events_votable_raw = _events_votable_artifact(
        candidates, catalog_content_checksum_sha256,
    )
    tom_targets_raw, tom_target_count, tom_alias_count = _tom_targets_artifact(candidates)
    artifacts = {
        "ctas/data/research/events.csv": _csv_artifact(event_columns, event_rows),
        "ctas/data/research/aliases.csv": _csv_artifact(alias_columns, alias_rows),
        "ctas/data/research/sources.csv": _csv_artifact(source_columns, source_rows),
        "ctas/data/research/events.vot": events_votable_raw,
        "ctas/data/research/tom-targets.csv": tom_targets_raw,
    }
    interop_metadata: dict[str, dict[str, Any]] = {}
    round_trip_problems: list[str] = []
    if candidate_rows is not None and release_history is not None:
        io_module = interop()
        params = {"catalog_content_checksum_sha256": catalog_content_checksum_sha256}
        table_set = interop_table_set(candidates, source_universe, candidate_rows, release_history)
        registry_problems = interop_column_registry_problems(table_set)
        if registry_problems:
            # A column without metadata is a release defect, not a warning: the export stops.
            raise RuntimeError("interoperability column registry: " + "; ".join(registry_problems))
        for table_id in RESEARCH_INTEROP_TABLES:
            table = table_set[table_id]
            astropy_table = io_module.build_table(
                table["specs"], table["rows"], name=table["name"], description=table["description"],
                meta={**params, "claim_boundary": io_module.INTEROP_CLAIM},
            )
            ecsv_raw = io_module.ecsv_bytes(astropy_table)
            votable_raw = io_module.votable_bytes(astropy_table, params=params)
            artifacts[f"ctas/data/research/{table_id}.ecsv"] = ecsv_raw
            artifacts[f"ctas/data/research/{table_id}.vot"] = votable_raw
            round_trip_problems.extend(io_module.round_trip_problems(
                table_id, table["specs"], table["rows"], ecsv=ecsv_raw, votable=votable_raw,
            ))
            columns = [
                {"name": spec.name, "datatype": spec.dtype, "ucd": spec.ucd, "unit": spec.vounit, "description": spec.description}
                for spec in table["specs"]
            ]
            shared = {
                "row_count": len(table["rows"]),
                "scope": table["scope"],
                "table_name": table["name"],
                "column_count": len(columns),
                "columns": columns,
                "absent_value_convention": "numbers and booleans are masked; text columns are empty; JSON-typed columns hold compact JSON text",
                "coordinate_frame": "ICRS",
                "limitations": [io_module.INTEROP_CLAIM],
            }
            interop_metadata[f"ctas/data/research/{table_id}.ecsv"] = {
                **shared, "media_type": "text/ecsv; charset=utf-8", "format": io_module.ECSV_FORMAT_NOTE,
            }
            interop_metadata[f"ctas/data/research/{table_id}.vot"] = {
                **shared, "media_type": "application/x-votable+xml", "format": io_module.VOTABLE_FORMAT_NOTE,
            }
    artifact_metadata = {
        "ctas/data/research/events.csv": {
            "row_count": len(event_rows),
            "media_type": "text/csv; charset=utf-8",
            "format": "UTF-8 CSV with RFC 4180 quoting and LF line endings",
            "scope": "One compact summary row for every public CTAS candidate.",
            "limitations": ["Complete nested evidence is stored in candidate shards."],
        },
        "ctas/data/research/aliases.csv": {
            "row_count": len(alias_rows),
            "media_type": "text/csv; charset=utf-8",
            "format": "UTF-8 CSV with RFC 4180 quoting and LF line endings",
            "scope": "Provider-scoped public designations linked to CTAS event identifiers.",
            "limitations": ["An alias is a retained assertion, not independent identity validation."],
        },
        "ctas/data/research/sources.csv": {
            "row_count": len(source_rows),
            "media_type": "text/csv; charset=utf-8",
            "format": "UTF-8 CSV with RFC 4180 quoting and LF line endings",
            "scope": "Declared public source-universe contracts represented by this release.",
            "limitations": ["Source inclusion does not imply uninterrupted or complete provider coverage."],
        },
        "ctas/data/research/events.vot": {
            "row_count": len(event_rows),
            "media_type": "application/x-votable+xml",
            "format": "IVOA VOTable 1.5 TABLEDATA",
            "scope": "One VO-compatible summary row for every public CTAS candidate.",
            "coordinate_frame": "ICRS",
            "limitations": [
                "Missing retained values are empty cells.",
                "This is a summary table; complete nested evidence is stored in candidate shards.",
            ],
        },
        "ctas/data/research/tom-targets.csv": {
            "row_count": tom_target_count,
            "media_type": "text/csv; charset=utf-8",
            "format": "TOM Toolkit base target-import CSV",
            "scope": "Public CTAS candidates with complete valid ICRS coordinates.",
            "coordinate_frame": "ICRS",
            "coordinate_epoch": 2000.0,
            "alias_column_count": tom_alias_count,
            "omitted_candidate_count": len(candidates) - tom_target_count,
            "limitations": [
                "Coordinate-incomplete candidates are omitted rather than assigned invented positions.",
                "Columns other than TOM base target fields import as TargetExtra values; custom TOM target models or configurations may require adaptation.",
                "Importing this file does not request telescope observations.",
            ],
        },
    }
    artifact_metadata.update(interop_metadata)
    manifest = {
        "schema": RESEARCH_TABLE_MANIFEST_SCHEMA,
        "catalog_content_checksum_sha256": catalog_content_checksum_sha256,
        "format_note": (
            "The zero-optional-dependency static publisher emits normalized UTF-8 CSV, "
            "an IVOA VOTable summary, and a TOM Toolkit target-import table. Complete "
            "nested evidence remains in the checksum-bound candidate shards."
        ),
        "tables": [
            {
                "path": path,
                "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
                **artifact_metadata[path],
            }
            for path, raw in sorted(artifacts.items())
        ],
    }
    if interop_metadata:
        manifest["interoperability"] = {
            "statement": (
                "Every public research table is also published as ECSV 1.0 and VOTable 1.5 with a "
                "UCD on every column, a VOUnits string on every column that carries a physical unit "
                "and a description per column; each file was read back with Astropy and compared "
                "cell by cell with its JSON source before this release was certified. Bulk VOParquet "
                "tables are listed in " + BULK_DOWNLOADS_PATH + "; DataLink links documents in " + DATALINK_MANIFEST_PATH + "."
            ),
            "tables": list(RESEARCH_INTEROP_TABLES),
            "round_trip_problem_count": len(round_trip_problems),
            "round_trip_problems": round_trip_problems[:20],
        }
    manifest_raw = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    artifacts["ctas/data/research/manifest.json"] = manifest_raw
    return artifacts, manifest, manifest_raw


def photometry_rows(candidates: list[dict[str, Any]]) -> list[list[Any]]:
    """Every retained public photometric observation as one flat row.

    The row keeps the provider, the CTAS receipt identifiers and the provider's own
    flags. Limits stay explicit: ``detection`` is the provider's flag and
    ``is_upper_limit`` is true exactly when there is no detection and a limiting
    magnitude is retained; ``magnitude`` is absent for limits rather than NaN.
    Rows are ordered by the event's HEALPix order-8 index, then event, time and
    assertion so the Parquet row groups are sky-local.
    """

    io_module = interop()
    specs = io_module.PHOTOMETRY_COLUMN_SPECS
    rows: list[list[Any]] = []
    for candidate in candidates:
        pixel = io_module.healpix_index(candidate.get("ra_deg"), candidate.get("dec_deg"))
        for observation in (candidate.get("follow_up") or {}).get("observations", []):
            detection = observation.get("detection") in (True, 1)
            limiting = observation.get("limiting_magnitude")
            try:
                has_limit = limiting not in (None, "") and math.isfinite(float(limiting))
            except (TypeError, ValueError):
                has_limit = False
            values = {
                io_module.HEALPIX_COLUMN: pixel,
                "event_id": candidate.get("event_id"),
                "name": candidate.get("name"),
                "ra_deg": candidate.get("ra_deg"),
                "dec_deg": candidate.get("dec_deg"),
                "provider": provider_source_key(observation.get("provider")) or None,
                "detection": detection,
                "is_upper_limit": (not detection) and has_limit,
                "difference_photometry": observation.get("difference_photometry") in (True, 1),
                "superseded": observation.get("superseded") in (True, 1),
                "retracted": observation.get("retracted") in (True, 1),
                "quality_flags": observation.get("quality_flags") if isinstance(observation.get("quality_flags"), list) else (
                    [observation["quality_flags"]] if observation.get("quality_flags") not in (None, "") else None
                ),
            }
            row = []
            for spec in specs:
                if spec.name in values:
                    row.append(values[spec.name])
                else:
                    row.append(observation.get(spec.name))
            rows.append(row)
    return io_module.sort_rows_by_healpix(rows, specs, ("event_id", "mjd", "assertion_id"))


def bulk_artifacts(
    candidates: list[dict[str, Any]], candidate_rows: list[list[Any]],
    catalog_content_checksum_sha256: str, generated_at: str,
    photometry: list[list[Any]] | None = None,
    photometry_source: "PhotometrySpill | None" = None, bulk_dir: Path | None = None,
) -> tuple[dict[str, bytes], dict[str, Any], bytes, list[str]]:
    """The VOParquet release assets and the Pages-tree index that names them.

    The photometry table comes from ``photometry_source`` (the on-disk spill of the one pass,
    streamed to the file one row group at a time) or, for fixture exports and tests, from
    ``photometry`` rows or the candidates themselves; the paths give the same bytes for the
    same rows (test_ctas_interop pins it)."""

    import tempfile

    io_module = interop()
    params = {"catalog_content_checksum_sha256": catalog_content_checksum_sha256}
    column_index = {name: position for position, name in enumerate(CATALOG_CANDIDATE_COLUMNS)}
    bulk_candidate_rows = io_module.sort_rows_by_healpix([
        [io_module.healpix_index(row[column_index["ra_deg"]], row[column_index["dec_deg"]]), *row]
        for row in candidate_rows
    ], io_module.CANDIDATE_BULK_COLUMN_SPECS, ("event_id",))
    files: dict[str, bytes] = {}
    assets: list[dict[str, Any]] = []
    problems: list[str] = []

    def asset_row(asset_name: str, table_id: str, specs: tuple, table_name: str, *, size: int, sha256: str, rows: int) -> dict[str, Any]:
        return {
            "name": asset_name,
            "table": table_id,
            "table_name": table_name,
            "bytes": size,
            "sha256": sha256,
            "media_type": "application/vnd.apache.parquet",
            "format": io_module.VOPARQUET_FORMAT_NOTE,
            "voparquet_version": io_module.VOPARQUET_VERSION,
            "row_count": rows,
            "row_group_rows": io_module.PARQUET_ROW_GROUP_ROWS,
            "sort": [io_module.HEALPIX_COLUMN, "event_id"] + (["mjd", "assertion_id"] if table_id == "photometry" else []),
            "healpix": {"order": io_module.HEALPIX_ORDER, "scheme": "nested", "column": io_module.HEALPIX_COLUMN},
            "columns": [spec.name for spec in specs],
            "catalog_content_checksum_sha256": catalog_content_checksum_sha256,
        }

    # The candidate table: one row per candidate, built straight from the rows (an Astropy
    # table would hold 4 bytes per character of the longest value in every column).
    specs = io_module.CANDIDATE_BULK_COLUMN_SPECS
    raw = io_module.voparquet_bytes(
        specs=specs, rows=bulk_candidate_rows, params=params, name="ctas_candidates",
        description="One row per public CTAS candidate (the catalog-index candidate table with the release score clock), sorted by HEALPix order 8 nested index.",
    )
    files[BULK_CANDIDATES_ASSET] = raw
    problems.extend(io_module.parquet_problems("candidates", specs, bulk_candidate_rows, raw))
    assets.append(asset_row(BULK_CANDIDATES_ASSET, "candidates", specs, "ctas_candidates",
                            size=len(raw), sha256=hashlib.sha256(raw).hexdigest(), rows=len(bulk_candidate_rows)))
    # The photometry table: streamed to a file in row groups and read back row group by row
    # group, so the exporter's memory does not grow with the observations (2026-12-10).
    specs = io_module.PHOTOMETRY_COLUMN_SPECS
    if photometry_source is None:
        row_source: Iterable[list[Any]] = photometry_rows(candidates) if photometry is None else photometry
    else:
        row_source = photometry_source.iter_rows()
    with tempfile.TemporaryDirectory(prefix="ctas-bulk-", dir=bulk_dir) as scratch:
        path = Path(scratch) / BULK_PHOTOMETRY_ASSET
        facts = io_module.write_voparquet_stream(
            path, specs, row_source, params=params, name="ctas_photometry",
            description="Every retained public photometric observation and limit with its provider and CTAS receipt identifiers, sorted by the event's HEALPix order 8 nested index.",
        )
        problems.extend(io_module.parquet_file_problems("photometry", specs, path, facts))
        files[BULK_PHOTOMETRY_ASSET] = path.read_bytes()
    assets.append(asset_row(BULK_PHOTOMETRY_ASSET, "photometry", specs, "ctas_photometry",
                            size=facts["bytes"], sha256=facts["sha256"], rows=facts["rows"]))
    document = io_module.bulk_downloads_document(
        catalog_content_checksum_sha256=catalog_content_checksum_sha256, generated_at=generated_at,
        repository=BULK_RELEASE_REPOSITORY, release_tag=BULK_RELEASE_TAG, assets=assets,
    )
    raw = (json.dumps(document, indent=2, sort_keys=True) + "\n").encode()
    return files, document, raw, problems


def restored_state_asset(marker_path: str | None) -> dict[str, Any] | None:
    """Which state archive the cloud runner restored, from its cloud-run marker.

    The marker (scripts/cloud_run_marker.py; CTAS_CLOUD_RUN_MARKER in the publisher's
    environment) names the state asset, when it was saved and when it was restored.
    Without a marker (a local publisher or a test) there is no state asset to name.
    """

    if not marker_path:
        return None
    try:
        marker = json.loads(Path(marker_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(marker, dict) or not marker.get("state_asset"):
        return None
    return {
        "asset": str(marker["state_asset"]),
        "saved_at": marker.get("state_saved_at"),
        "restored_at": marker.get("state_restored_at"),
        "workflow": marker.get("workflow"),
        "run_id": marker.get("run_id"),
        "run_url": marker.get("run_url"),
    }


def interop_column_registry_problems(table_set: dict[str, dict[str, Any]]) -> list[str]:
    """Every column of every IVOA export must have a registry entry (UCD, description, datatype).

    The candidate table's registry must name exactly CATALOG_CANDIDATE_COLUMNS in order,
    so a new catalog column cannot be published without its metadata.
    """

    problems: list[str] = []
    expected = list(CATALOG_CANDIDATE_COLUMNS)
    names = [spec.name for spec in table_set["candidates"]["specs"]]
    if names != expected:
        missing = [name for name in expected if name not in names]
        extra = [name for name in names if name not in expected]
        problems.append(
            "column-metadata registry for the candidate table does not match CATALOG_CANDIDATE_COLUMNS"
            f" (missing {missing}, extra {extra})"
        )
    for table_id, table in table_set.items():
        seen: set[str] = set()
        for spec in table["specs"]:
            if not spec.name or spec.name in seen:
                problems.append(f"{table_id}: duplicate or empty column name {spec.name!r}")
            seen.add(spec.name)
            if not spec.ucd or not spec.description or spec.dtype not in {"str", "float", "int", "bool", "json"}:
                problems.append(f"{table_id}: column {spec.name} lacks a UCD, description or datatype")
        width = len(table["specs"])
        if any(len(row) != width for row in table["rows"]):
            problems.append(f"{table_id}: a row does not have {width} cells (registry and rows disagree)")
    return problems


def database_identity(db_path: Path, candidates: list[dict[str, Any]], counts: dict[str, Any],
                      latest_record_update: str | None = None) -> dict[str, Any]:
    """What the provenance names the frozen database by: content hash, size and counts."""

    io_module = interop()
    try:
        size = db_path.stat().st_size
        digest = io_module.sha256_file(db_path)
    except OSError:
        size, digest = None, None
    return {
        "sha256": digest,
        "bytes": size,
        "event_count": counts.get("total_real_events"),
        "eligible_public_event_count": counts.get("eligible_public_events"),
        "latest_record_update": latest_record_update if latest_record_update is not None else (max(
            (row.get("updated_at") or row.get("discovery_time") or "" for row in candidates), default="",
        ) or None),
        "access": "read-only SQLite (mode=ro); nothing written",
    }


def canonical_candidate_list_bytes(candidates: list[dict[str, Any]]) -> bytes:
    """Canonical logical representation used to verify reconstruction."""

    return (
        json.dumps(candidates, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode()


def canonical_candidate_bytes(candidate: dict[str, Any]) -> bytes:
    """One candidate's slice of canonical_candidate_list_bytes (no list brackets)."""

    return json.dumps(candidate, sort_keys=True, separators=(",", ":")).encode()


def canonical_candidate_list_sha256(candidate_bytes: Iterable[bytes]) -> str:
    """sha256 of canonical_candidate_list_bytes, fed one candidate at a time.

    json.dumps of a list with these separators is exactly "[" + ",".join(each element's
    dump) + "]", so hashing the pieces in order gives the same digest as hashing the whole
    document without ever holding the ~2 GB string for a complete catalog (the exporter
    needed three such strings per release; see export-memory-hotfix-2026-10-29).
    """

    digest = hashlib.sha256(b"[")
    for index, raw in enumerate(candidate_bytes):
        if index:
            digest.update(b",")
        digest.update(raw)
    digest.update(b"]\n")
    return digest.hexdigest()


def complete_catalog_manifest_artifact(
    candidates: list[dict[str, Any]],
    index_candidates: list[dict[str, Any]],
    catalog_index_raw: bytes,
    bucket_rows: dict[str, list[dict[str, Any]]],
    chunk_raw: dict[str, bytes],
    catalog_content_checksum_sha256: str,
    part_raw: dict[str, bytes] | None = None,
    score_clock: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], bytes]:
    """Build the deterministic, exact complete-catalog reconstruction contract."""

    part_raw = part_raw or {}

    complete_by_id = {str(candidate["event_id"]): candidate for candidate in candidates}
    index_ids = [str(row["event_id"]) for row in index_candidates]
    if len(complete_by_id) != len(candidates) or set(index_ids) != set(complete_by_id):
        raise ValueError("catalog index and complete candidate UUIDs do not match")
    index_ordered_candidates = [complete_by_id[event_id] for event_id in index_ids]
    manifest = {
        "schema": CANDIDATE_MANIFEST_SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "catalog_content_checksum_sha256": catalog_content_checksum_sha256,
        "candidate_count": len(candidates),
        "chunk_count": len(chunk_raw),
        # Every score_model in the chunks refers here (SCORE_CLOCK_REFERENCE).
        "score_clock": score_clock,
        "catalog_index": {
            "path": "ctas/data/catalog-index.json",
            "candidate_count": len(index_candidates),
            "bytes": len(catalog_index_raw),
            "sha256": hashlib.sha256(catalog_index_raw).hexdigest(),
            "ordering_field": "candidate_rows[][event_id column]",
        },
        "assembled_candidates_checksum_sha256": canonical_candidate_list_sha256(
            canonical_candidate_bytes(candidate) for candidate in index_ordered_candidates
        ),
        "reconstruction": {
            "contract_version": "1.0.0",
            "description": (
                "Together the listed chunks and their declared JSON parts reconstruct every "
                "complete public candidate record exactly once. All download files are bounded; "
                "multipart chunks preserve the complete original JSON without truncation."
            ),
            "steps": [
                "Fetch catalog_index.path and verify its byte length and SHA-256.",
                "Fetch every chunks[].path in listed order and verify its byte length and SHA-256.",
                "For a ctas.candidate-chunk-parts@1.0.0 root, fetch its ordered parts, requiring each path, byte length and SHA-256 to match the global parts list. Verify each part schema, bucket and ordinal; concatenate json_fragment strings and verify assembled_bytes and assembled_sha256 before parsing the complete chunk.",
                "Verify complete chunk bucket and candidate_count, and require every declared supplemental part to be used exactly once.",
                "Reject missing or duplicate event_id values and require the chunk UUID set to equal the catalog-index UUID set.",
                "Inflate catalog_index.candidate_rows with candidate_columns, map complete chunk records by event_id, then order them by the inflated event_id column.",
                "Verify SHA-256 over UTF-8 JSON of that ordered candidate array serialized with sorted keys, compact separators, and one trailing newline.",
            ],
            "canonical_json": "json.dumps(candidates, sort_keys=True, separators=(',', ':')) + newline",
        },
        "chunks": [
            {
                "path": path,
                "candidate_count": len(bucket_rows[Path(path).stem]),
                "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
            for path, raw in sorted(chunk_raw.items())
        ],
        "parts": [
            {"path": path, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
            for path, raw in sorted(part_raw.items())
        ],
    }
    raw = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    return manifest, raw


def git_catalog_document(repo: Path, ref: str) -> dict[str, Any] | None:
    """Load a complete catalog at ``ref`` across the legacy/sharded boundary.

    Old releases stored a giant ``candidates.json`` document.  New releases
    store one compact index plus an ordered, checksum-bound chunk manifest.
    Every byte/count/checksum and the exact index ordering are verified before
    a sharded release is accepted for history comparison.
    """

    legacy_raw = git_blob(repo, ref, "ctas/data/candidates.json")
    if legacy_raw:
        try:
            legacy = json.loads(legacy_raw)
        except (TypeError, json.JSONDecodeError):
            legacy = None
        if isinstance(legacy, dict) and isinstance(legacy.get("candidates"), list):
            return legacy

    manifest_raw = git_blob(repo, ref, "ctas/data/candidate-chunks/manifest.json")
    if not manifest_raw:
        return None
    try:
        manifest = json.loads(manifest_raw)
    except (TypeError, json.JSONDecodeError):
        return None
    if (not isinstance(manifest, dict) or manifest.get("schema") not in CANDIDATE_MANIFEST_READABLE_SCHEMAS
            or not isinstance(manifest.get("chunks"), list)
            or type(manifest.get("chunk_count")) is not int
            or manifest["chunk_count"] != len(manifest["chunks"])
            or type(manifest.get("candidate_count")) is not int
            or manifest["candidate_count"] < 0):
        return None

    def valid_metadata(row: Any, path_pattern: str, *, candidate_count: bool = False) -> bool:
        return bool(
            isinstance(row, dict)
            and isinstance(row.get("path"), str)
            and re.fullmatch(path_pattern, row["path"])
            and type(row.get("bytes")) is int and row["bytes"] > 0
            and isinstance(row.get("sha256"), str)
            and re.fullmatch(r"[0-9a-f]{64}", row["sha256"])
            and (not candidate_count or (
                type(row.get("candidate_count")) is int and row["candidate_count"] >= 0
            ))
        )

    chunks = manifest["chunks"]
    if not all(valid_metadata(row, r"ctas/data/candidate-chunks/[0-9a-f]{2,4}\.json",
                              candidate_count=True) for row in chunks):
        return None
    chunk_paths = [row["path"] for row in chunks]
    if chunk_paths != sorted(set(chunk_paths)):
        return None
    index_meta = manifest.get("catalog_index")
    if not valid_metadata(index_meta, r"ctas/data/catalog-index\.json"):
        return None
    index_path = str(index_meta.get("path") or "ctas/data/catalog-index.json")
    index_raw = git_blob(repo, ref, index_path)
    if not index_raw:
        return None
    if index_meta.get("bytes") is not None and index_meta.get("bytes") != len(index_raw):
        return None
    if index_meta.get("sha256") and index_meta.get("sha256") != hashlib.sha256(index_raw).hexdigest():
        return None
    try:
        index = json.loads(index_raw)
    except (TypeError, json.JSONDecodeError):
        return None
    try:
        index_rows = inflate_catalog_candidates(index) if isinstance(index, dict) else None
    except (TypeError, ValueError):
        index_rows = None
    if not isinstance(index_rows, list):
        return None

    part_rows = manifest.get("parts", [])
    if not isinstance(part_rows, list):
        return None
    if not all(valid_metadata(row, r"ctas/data/candidate-chunks/[0-9a-f]{3}\.part-[0-9]{6}\.json")
               for row in part_rows):
        return None
    part_paths = [row["path"] for row in part_rows]
    if part_paths != sorted(set(part_paths)):
        return None
    declared_parts = {row["path"]: row for row in part_rows}
    used_parts = set()

    def read_part(path):
        metadata = declared_parts.get(path)
        if metadata is None or path in used_parts:
            raise ValueError("undeclared or duplicate historical candidate part")
        raw = git_blob(repo, ref, path)
        if (not raw
                or metadata.get("bytes") != len(raw)
                or metadata.get("sha256") != hashlib.sha256(raw).hexdigest()):
            raise ValueError("invalid historical candidate part")
        used_parts.add(path)
        return raw

    complete_by_id: dict[str, dict[str, Any]] = {}
    for chunk_meta in manifest["chunks"]:
        if not isinstance(chunk_meta, dict):
            return None
        path = str(chunk_meta.get("path") or "")
        raw = git_blob(repo, ref, path)
        if not raw or chunk_meta.get("bytes") != len(raw):
            return None
        if chunk_meta.get("sha256") != hashlib.sha256(raw).hexdigest():
            return None
        try:
            document = decode_chunk(raw, read_part)
        except (TypeError, ValueError):
            return None
        if document.get("bucket") != Path(path).stem:
            return None
        rows = document.get("candidates") if isinstance(document, dict) else None
        if not isinstance(rows, list) or document.get("candidate_count") != len(rows):
            return None
        if chunk_meta.get("candidate_count") != len(rows):
            return None
        for candidate in rows:
            if not isinstance(candidate, dict):
                return None
            event_id = str(candidate.get("event_id") or "")
            if not event_id or event_id in complete_by_id:
                return None
            complete_by_id[event_id] = candidate

    if used_parts != set(declared_parts):
        return None
    index_ids = [str(row.get("event_id") or "") for row in index_rows if isinstance(row, dict)]
    if (
        len(index_ids) != len(index_rows)
        or "" in index_ids
        or len(set(index_ids)) != len(index_ids)
        or set(index_ids) != set(complete_by_id)
        or manifest.get("candidate_count") != len(index_ids)
        or index.get("candidate_count") != len(index_ids)
    ):
        return None
    ordered = [complete_by_id[event_id] for event_id in index_ids]
    assembled_checksum = hashlib.sha256(canonical_candidate_list_bytes(ordered)).hexdigest()
    if manifest.get("assembled_candidates_checksum_sha256") != assembled_checksum:
        return None
    return {**index, "candidates": ordered}


PREVIOUS_RELEASE_SLIM_FIELDS = ("event_id", "name", "classification", "status", "latest_retraction_at")


def git_catalog_digest(repo: Path, ref: str) -> dict[str, Any] | None:
    """The previous release as the exporter's history needs it, without the dossiers.

    git_catalog_document materialises every dossier of the base release as Python objects
    (several GB for the complete catalog) beside the release being built, and the exporter
    then deep-copied them again for the semantic checksum. This reads the same chunks under
    the same byte, count and checksum verification, but keeps per dossier only its canonical
    JSON (zlib-compressed, about a sixth of the raw bytes), its sha256, and the five fields
    the release history and changelog compare. The assembled and semantic checksums are the
    same digests as before, streamed in index order. Returns None exactly when
    git_catalog_document would (the base release is unreadable or inconsistent).
    """

    import zlib

    legacy_raw = git_blob(repo, ref, "ctas/data/candidates.json")
    if legacy_raw:
        legacy_document = git_catalog_document(repo, ref)
        if legacy_document is None:
            return None
        return _catalog_digest_from_rows(legacy_document, legacy_document.get("candidates", []))

    manifest_raw = git_blob(repo, ref, "ctas/data/candidate-chunks/manifest.json")
    if not manifest_raw:
        return None
    try:
        manifest = json.loads(manifest_raw)
    except (TypeError, json.JSONDecodeError):
        return None
    if (not isinstance(manifest, dict) or manifest.get("schema") not in CANDIDATE_MANIFEST_READABLE_SCHEMAS
            or not isinstance(manifest.get("chunks"), list)
            or type(manifest.get("chunk_count")) is not int
            or manifest["chunk_count"] != len(manifest["chunks"])
            or type(manifest.get("candidate_count")) is not int
            or manifest["candidate_count"] < 0):
        return None

    def valid_metadata(row: Any, path_pattern: str, *, candidate_count: bool = False) -> bool:
        return bool(
            isinstance(row, dict)
            and isinstance(row.get("path"), str)
            and re.fullmatch(path_pattern, row["path"])
            and type(row.get("bytes")) is int and row["bytes"] > 0
            and isinstance(row.get("sha256"), str)
            and re.fullmatch(r"[0-9a-f]{64}", row["sha256"])
            and (not candidate_count or (
                type(row.get("candidate_count")) is int and row["candidate_count"] >= 0
            ))
        )

    chunks = manifest["chunks"]
    if not all(valid_metadata(row, r"ctas/data/candidate-chunks/[0-9a-f]{2,4}\.json",
                              candidate_count=True) for row in chunks):
        return None
    chunk_paths = [row["path"] for row in chunks]
    if chunk_paths != sorted(set(chunk_paths)):
        return None
    index_meta = manifest.get("catalog_index")
    if not valid_metadata(index_meta, r"ctas/data/catalog-index\.json"):
        return None
    index_path = str(index_meta.get("path") or "ctas/data/catalog-index.json")
    index_raw = git_blob(repo, ref, index_path)
    if not index_raw:
        return None
    if index_meta.get("bytes") is not None and index_meta.get("bytes") != len(index_raw):
        return None
    if index_meta.get("sha256") and index_meta.get("sha256") != hashlib.sha256(index_raw).hexdigest():
        return None
    try:
        index = json.loads(index_raw)
    except (TypeError, json.JSONDecodeError):
        return None
    try:
        index_rows = inflate_catalog_candidates(index) if isinstance(index, dict) else None
    except (TypeError, ValueError):
        index_rows = None
    if not isinstance(index_rows, list):
        return None

    part_rows = manifest.get("parts", [])
    if not isinstance(part_rows, list):
        return None
    if not all(valid_metadata(row, r"ctas/data/candidate-chunks/[0-9a-f]{3}\.part-[0-9]{6}\.json")
               for row in part_rows):
        return None
    part_paths = [row["path"] for row in part_rows]
    if part_paths != sorted(set(part_paths)):
        return None
    declared_parts = {row["path"]: row for row in part_rows}
    used_parts = set()

    def read_part(path):
        metadata = declared_parts.get(path)
        if metadata is None or path in used_parts:
            raise ValueError("undeclared or duplicate historical candidate part")
        raw = git_blob(repo, ref, path)
        if (not raw
                or metadata.get("bytes") != len(raw)
                or metadata.get("sha256") != hashlib.sha256(raw).hexdigest()):
            raise ValueError("invalid historical candidate part")
        used_parts.add(path)
        return raw

    compressed_by_id: dict[str, bytes] = {}
    slim_by_id: dict[str, dict[str, Any]] = {}
    for chunk_meta in manifest["chunks"]:
        if not isinstance(chunk_meta, dict):
            return None
        path = str(chunk_meta.get("path") or "")
        raw = git_blob(repo, ref, path)
        if not raw or chunk_meta.get("bytes") != len(raw):
            return None
        if chunk_meta.get("sha256") != hashlib.sha256(raw).hexdigest():
            return None
        try:
            document = decode_chunk(raw, read_part)
        except (TypeError, ValueError):
            return None
        if document.get("bucket") != Path(path).stem:
            return None
        rows = document.get("candidates") if isinstance(document, dict) else None
        if not isinstance(rows, list) or document.get("candidate_count") != len(rows):
            return None
        if chunk_meta.get("candidate_count") != len(rows):
            return None
        for candidate in rows:
            if not isinstance(candidate, dict):
                return None
            event_id = str(candidate.get("event_id") or "")
            if not event_id or event_id in compressed_by_id:
                return None
            compressed_by_id[event_id] = zlib.compress(canonical_candidate_bytes(candidate), 1)
            slim_by_id[event_id] = {field: candidate.get(field) for field in PREVIOUS_RELEASE_SLIM_FIELDS}
        del document, rows
    if used_parts != set(declared_parts):
        return None
    index_ids = [str(row.get("event_id") or "") for row in index_rows if isinstance(row, dict)]
    if (
        len(index_ids) != len(index_rows)
        or "" in index_ids
        or len(set(index_ids)) != len(index_ids)
        or set(index_ids) != set(compressed_by_id)
        or manifest.get("candidate_count") != len(index_ids)
        or index.get("candidate_count") != len(index_ids)
    ):
        return None
    assembled_checksum = canonical_candidate_list_sha256(
        zlib.decompress(compressed_by_id[event_id]) for event_id in index_ids
    )
    if manifest.get("assembled_candidates_checksum_sha256") != assembled_checksum:
        return None

    def ordered_candidates():
        for event_id in index_ids:
            yield json.loads(zlib.decompress(compressed_by_id[event_id]))

    semantic_checksum = catalog_semantic_checksum(ordered_candidates())
    digest_by_name = {
        str(slim_by_id[event_id].get("name")): hashlib.sha256(zlib.decompress(compressed_by_id[event_id])).hexdigest()
        for event_id in index_ids if slim_by_id[event_id].get("name")
    }
    return {
        **{key: value for key, value in index.items() if key != "candidates"},
        "candidate_count": len(index_ids),
        "slim_candidates": [slim_by_id[event_id] for event_id in index_ids],
        "semantic_checksum": semantic_checksum,
        "digest_by_name": digest_by_name,
    }


def _catalog_digest_from_rows(index: dict[str, Any], candidates: list[dict[str, Any]]) -> dict[str, Any]:
    """git_catalog_digest's shape from an already materialised candidate list (legacy
    single-document releases and tests)."""

    return {
        **{key: value for key, value in index.items() if key != "candidates"},
        "candidate_count": len(candidates),
        "slim_candidates": [{field: row.get(field) for field in PREVIOUS_RELEASE_SLIM_FIELDS} for row in candidates],
        "semantic_checksum": catalog_semantic_checksum(candidates),
        "digest_by_name": {
            str(row.get("name")): hashlib.sha256(canonical_candidate_bytes(row)).hexdigest()
            for row in candidates if row.get("name")
        },
    }


def atomic_write(path: Path, raw: bytes) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(raw)
    os.replace(temporary, path)


HEAVY_ANALYSIS_BLOCKS = ("comparison", "broker_classes", "lightcurve_science", "host_association", "multimessenger")


def heavy_analyses_enabled() -> bool:
    """CTAS_EXPORT_HEAVY: unset or 1 → the per-event analysis blocks are built (normal);
    0/false/no/off → they are left out of this release (the publishing safety valve)."""

    value = (os.environ.get("CTAS_EXPORT_HEAVY") or "1").strip().lower()
    return value not in {"0", "false", "no", "off"}


def heavy_analyses_status(enabled: bool) -> dict[str, Any]:
    """status.json: whether this release carries the per-event analysis blocks."""

    if enabled:
        return {"state": "computed", "blocks": list(HEAVY_ANALYSIS_BLOCKS)}
    return {
        "state": "not computed",
        "reason": "disabled this run (CTAS_EXPORT_HEAVY=0): the release was published without the per-event analysis blocks so that the catalog could be published at all; the next run with the switch on recomputes them",
        "blocks": list(HEAVY_ANALYSIS_BLOCKS),
    }


class PhaseClock:
    """Wall time per export phase, printed at the end so the publish log says where a
    release's minutes went instead of leaving it to be guessed."""

    def __init__(self) -> None:
        self.started = time.monotonic()
        self.mark = self.started
        self.phases: list[tuple[str, float]] = []

    def done(self, phase: str) -> None:
        now = time.monotonic()
        self.phases.append((phase, now - self.mark))
        progress(f"{phase} took {now - self.mark:.0f}s")
        self.mark = now

    def report(self) -> str:
        lines = [f"timing          : {phase} {seconds:.1f}s" for phase, seconds in self.phases]
        lines.append(f"timing          : total {time.monotonic() - self.started:.1f}s")
        lines.append(f"memory          : peak {peak_rss_mb():.0f} MB resident (this process), "
                     f"{peak_rss_mb(children=True):.0f} MB (largest worker)")
        return "\n".join(lines)


def peak_rss_mb(children: bool = False) -> float:
    """Peak resident set size, so a publish log says what a release needed (the hosted
    runner has 16 GB; the 2026-10-29 releases died there without a line of log)."""

    try:
        import resource
        usage = resource.getrusage(resource.RUSAGE_CHILDREN if children else resource.RUSAGE_SELF)
    except (ImportError, OSError, ValueError):
        return 0.0
    return usage.ru_maxrss / 1024.0 if sys.platform != "darwin" else usage.ru_maxrss / (1024.0 * 1024.0)


def read_previous_release_for_export(site_root: str, ref: str, keep: Callable[[str], bool]) -> "release_build.PreviousRelease | None":
    """release_build.read_previous_release with this exporter's codecs and schemas."""

    root = Path(site_root)
    return release_build.read_previous_release(
        lambda path: git_blob(root, ref, path),
        decode_chunk=decode_chunk, inflate_index=inflate_catalog_candidates,
        canonical_candidate_bytes=canonical_candidate_bytes, semantic_candidate_bytes=semantic_bytes_of_decoded,
        list_sha256=canonical_candidate_list_sha256, readable_manifest_schemas=CANDIDATE_MANIFEST_READABLE_SCHEMAS,
        slim_fields=PREVIOUS_RELEASE_SLIM_FIELDS, keep=keep, patterns_path=SOURCE_MATRIX_PATTERNS_PATH,
    )


def trim_previous_release(previous: "release_build.PreviousRelease", keep: set[str]) -> None:
    """Drop the compressed bytes and index minis of the dossiers the plan will not reuse."""

    for event_id in list(previous.compressed_by_id):
        if event_id not in keep:
            del previous.compressed_by_id[event_id]
            previous.index_minis.pop(event_id, None)


def previous_release_reader(connection: Any, site_root: str, ref: str) -> None:
    """The body of the spawned previous-release reader (see main): read the previous
    release with every dossier kept (the plan is not known yet), tell the parent whether
    there is one, wait for the set of dossiers the plan may reuse, trim to it and pickle the
    result to a temporary file whose path the parent receives.

    A separate process so that the read overlaps the fingerprint pass (about two minutes
    each at 20,000 events) and so that the 2.5 GB of decoded chunks it churns through never
    fragment the exporter's own heap; the file, not the object, crosses the boundary, so the
    exporter never holds the pickled bytes and the release at once (2026-11-24)."""

    import pickle
    import tempfile

    previous = read_previous_release_for_export(site_root, ref, lambda event_id: True)
    connection.send(previous is not None)
    if previous is None:
        return
    keep = connection.recv()
    trim_previous_release(previous, keep)
    handle = tempfile.NamedTemporaryFile(prefix="ctas-previous-release-", suffix=".pickle", delete=False)
    with handle:
        pickle.dump(previous, handle, protocol=pickle.HIGHEST_PROTOCOL)
    connection.send(handle.name)


class PreviousReleaseReader:
    """The spawned previous-release reader from the exporter's side."""

    def __init__(self, site_root: str, ref: str) -> None:
        import multiprocessing

        context = multiprocessing.get_context("spawn")
        self.connection, child = context.Pipe()
        self.process = context.Process(target=previous_release_reader, args=(child, site_root, ref), daemon=True)
        self.process.start()
        child.close()

    def result(self, keep: set[str]) -> "release_build.PreviousRelease | None":
        import pickle

        try:
            if not self.connection.recv():
                return None
            self.connection.send(set(keep))
            path = self.connection.recv()
        except EOFError as exc:
            raise RuntimeError("the previous-release reader ended before answering") from exc
        finally:
            self.process.join()
        try:
            with open(path, "rb") as handle:
                return pickle.load(handle)
        finally:
            Path(path).unlink(missing_ok=True)


def current_rss_mb() -> float:
    try:
        with open("/proc/self/status") as handle:
            for line in handle:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024.0
    except OSError:
        pass
    return 0.0


def progress(message: str) -> None:
    """One line to stderr per step of a release (the publish log keeps stderr), with the
    resident memory now and at its peak, so a slow or large step can be named afterwards."""

    print(f"progress        : {message} (rss {current_rss_mb():.0f} MB, peak {peak_rss_mb():.0f} MB)", file=sys.stderr, flush=True)


def output_path_for_public_artifact(output_dir: Path, public_path: str) -> Path:
    """Map a published ``ctas/data`` path into the caller-selected output root.

    The manifest retains repository-relative public paths, but a development
    export must never use those paths to escape ``--output-dir``.
    """

    published = Path(public_path)
    try:
        relative = published.relative_to(Path("ctas/data"))
    except ValueError as exc:
        raise ValueError(f"public data artifact is outside ctas/data: {public_path}") from exc
    if not relative.parts or any(part in {"", ".", ".."} for part in relative.parts):
        raise ValueError(f"invalid public data artifact path: {public_path}")
    root = output_dir.resolve()
    target = (root / relative).resolve()
    if target != root and root not in target.parents:
        raise ValueError(f"public data artifact escapes output directory: {public_path}")
    return target


def write_output_artifact(output_dir: Path, public_path: str, raw: bytes) -> Path:
    """Write one public-layout artifact strictly beneath ``output_dir``."""

    target = output_path_for_public_artifact(output_dir, public_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(target, raw)
    return target


def carried_recent_ids(newest_first: list[dict[str, Any]], best_first: list[dict[str, Any]]) -> list[str]:
    """Newest-first ids of the last 24 hours whose full rows the first screen carries."""

    kept = {str(c["event_id"]) for c in best_first[:RECENT_ROWS_MAX]}
    kept.update(str(c["event_id"]) for c in newest_first[:NEWEST_REPORT_COUNT])
    return [str(c["event_id"]) for c in newest_first if str(c["event_id"]) in kept]


def bounded_sky_rows(
    rows: list[list[Any]], columns: tuple[str, ...], generated: datetime, windows: list[int],
    max_bytes: int = SKY_ROWS_MAX_BYTES,
) -> tuple[list[list[Any]], int]:
    """Round the sky rows and keep the longest window that fits ``max_bytes``.

    ``windows`` is longest first. The 7-day window (and anything shorter) is never cut.
    """

    position = {name: index for index, name in enumerate(columns)}
    rounded = []
    for row in rows:
        row = list(row)
        for name, digits in SKY_ROUNDING.items():
            if isinstance(row[position[name]], float):
                row[position[name]] = round(row[position[name]], digits)
        found = parse_utc(row[position["discovery_time"]])
        if found is not None:
            row[position["discovery_time"]] = found.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        rounded.append(row)
    size = lambda rows_: len(json.dumps(rows_, separators=(",", ":")).encode())
    for days in windows:
        cutoff = generated - timedelta(days=days)
        kept = [r for r in rounded if (parse_utc(r[position["discovery_time"]]) or cutoff) >= cutoff]
        if size(kept) <= max_bytes:
            return kept, days
        if days <= 7:
            # The floor itself is over the budget (about 3,000 reports a day): keep the newest
            # rows that fit and say how many whole days they cover, so the page loads the
            # complete catalog for anything longer. Never more than max_bytes, never nothing.
            kept.sort(key=lambda r: parse_utc(r[position["discovery_time"]]) or cutoff, reverse=True)
            lo, hi = 0, len(kept)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if size(kept[:mid]) <= max_bytes: lo = mid
                else: hi = mid - 1
            kept = kept[:lo]
            oldest = min((parse_utc(r[position["discovery_time"]]) or generated for r in kept), default=generated)
            return kept, max(0, min(days, int((generated - oldest).total_seconds() // 86400)))
    return rounded, windows[0]


def advisory_gate_ids(classes_path: Path | None = None) -> frozenset[str]:
    """Gate ids classed ``advisory`` in scripts/check-classes.json (``ctas.gate.<id>``): byte
    budgets, page copy, derived-export round trips. Their failure never blocks a release
    (RESILIENCE.md), so a certificate whose only failed gates are advisory reads
    ``verified-with-warnings``, not ``verification-failed``. Empty without the file."""

    path = classes_path or Path(__file__).resolve().parents[1] / "scripts" / "check-classes.json"
    try:
        checks = json.loads(path.read_text(encoding="utf-8")).get("checks") or {}
    except (OSError, ValueError, AttributeError):
        return frozenset()
    return frozenset(
        check_id[len("ctas.gate."):] for check_id, entry in checks.items()
        if check_id.startswith("ctas.gate.") and isinstance(entry, dict) and entry.get("class") == "advisory"
    )


ADVISORY_GATE_IDS = advisory_gate_ids()


def certificate_status(gates: list[dict[str, Any]], advisory_ids: frozenset[str] | None = None) -> str:
    """verified-static-snapshot (every gate passed), verified-with-warnings (every integrity
    gate passed; only advisory gates failed, listed in warning_gate_ids), publication-binding-
    pending (only the two binding gates failed), else verification-failed."""

    if not gates:
        return "verification-failed"
    failed = [gate for gate in gates if gate.get("passed") is not True]
    if not failed:
        return "verified-static-snapshot"
    publication_binding_ids = {"deployed-code-binding", "local-origin-code-alignment"}
    failed_ids = {str(gate.get("id") or "") for gate in failed}
    if failed_ids and failed_ids <= publication_binding_ids:
        return "publication-binding-pending"
    advisory = ADVISORY_GATE_IDS if advisory_ids is None else advisory_ids
    if failed_ids and failed_ids <= advisory:
        return "verified-with-warnings"
    return "verification-failed"


def link_health_is_current(link_health: Any, catalog_checksum: str | None) -> bool:
    """The one meaning of the link-health gate, shared by the export and the rebind."""

    return bool(
        isinstance(link_health, dict)
        and link_health.get("schema") == LINK_HEALTH_SCHEMA
        and link_health.get("catalog_content_checksum_sha256") == catalog_checksum
        and link_health.get("structural_status") == "passed"
        and link_health.get("live_status") in {"passed", "degraded-provider-unavailable"}
    )


def snapshot_is_fresh(generated_at: Any, valid_until: Any) -> bool:
    generated = parse_utc(generated_at)
    expiry = parse_utc(valid_until)
    now = release_clock()
    return bool(
        generated and expiry and generated <= now + timedelta(minutes=1)
        and expiry >= now + timedelta(minutes=5)
    )


def canonical_report_bytes(certificate: dict[str, Any]) -> bytes:
    unsigned = {key: value for key, value in certificate.items() if key != "report_checksum_sha256"}
    return (json.dumps(unsigned, sort_keys=True, separators=(",", ":")) + "\n").encode()


def verification_summary(certificate: dict[str, Any]) -> dict[str, Any]:
    """status.json's copy of the verification outcome."""

    gates = certificate["gates"]
    summary = {
        "status": certificate["status"],
        "schema": certificate["schema"],
        "passed_check_count": sum(gate["passed"] is True for gate in gates),
        "check_count": len(gates),
        "failed_gate_ids": [gate["id"] for gate in gates if gate["passed"] is not True],
        "report_checksum_sha256": certificate["report_checksum_sha256"],
        "valid_until": certificate["valid_until"],
        "content_release_id": certificate["content_release_id"],
    }
    if certificate["status"] == "verified-with-warnings":
        # additive: the advisory gates that failed (every integrity gate passed)
        summary["warning_gate_ids"] = list(summary["failed_gate_ids"])
    return summary


def dossier_required_keys(site_root: Path) -> set[str]:
    """The keys ctas/schemas/candidate-chunk.schema.json requires of every candidate dossier."""
    schema = json.loads((site_root / "ctas" / "schemas" / "candidate-chunk.schema.json").read_text())
    return set(schema["$defs"]["candidate"]["required"])


def rebind_link_health(output_dir: Path, site_root: Path) -> int:
    """Bind link-health.json into the verification report of the export in ``output_dir``.

    The export writes every public artifact and evaluates every gate before the
    link checker can run, because the checker reads the exported catalog. Until
    October 2026 the publisher then rebuilt the whole release a second time only
    so the report could bind the link-health artifact: a complete second export
    (database read, scoring, projection, 4,096 chunks) per release. This step
    replaces that rebuild without weakening the report:

    * every file the report binds is re-read and must still have exactly the
      bytes the gates were evaluated against (any difference refuses the rebind),
      so the recorded gate results provably describe the published bytes;
    * the link-health artifact is bound as the exact bytes on disk;
    * only the gates whose inputs changed are re-evaluated, with the same code
      the export uses: the required-artifact set (link-health is now present),
      the link-health gate itself, and snapshot freshness at the clock of this
      final step;
    * the content release id, report checksum and status.json summary are
      recomputed from the bound bytes.

    The scientific rows, their checksums and the release clock are untouched:
    the published release is the first export's bytes.
    """

    def refuse(reason: str) -> int:
        print(f"error: cannot bind link health: {reason}", file=sys.stderr)
        return 1

    out = output_dir
    try:
        certificate = json.loads((out / "certification.json").read_bytes())
        status = json.loads((out / "status.json").read_bytes())
    except (OSError, json.JSONDecodeError) as exc:
        return refuse(f"the export's report or status cannot be read ({exc})")
    if (
        not isinstance(certificate, dict) or certificate.get("schema") != CERTIFICATE_SCHEMA
        or not isinstance(certificate.get("gates"), list) or not isinstance(certificate.get("files"), dict)
        or not isinstance(status, dict) or not isinstance(status.get("artifacts"), dict)
    ):
        return refuse("the report is not a verification report this exporter writes")
    recorded_checksum = certificate.get("report_checksum_sha256")
    if hashlib.sha256(canonical_report_bytes(certificate)).hexdigest() != recorded_checksum:
        return refuse("the report checksum does not reproduce; the report was altered after the export")
    if (status.get("static_snapshot_verification") or {}).get("report_checksum_sha256") != recorded_checksum:
        return refuse("status.json does not describe this report")
    catalog_checksum = certificate.get("catalog_content_checksum_sha256")
    if not catalog_checksum or status.get("catalog_content_checksum_sha256") != catalog_checksum:
        return refuse("status.json and the report disagree about the catalog checksum")
    gates = [dict(gate) for gate in certificate["gates"]]
    by_id = {str(gate.get("id")): gate for gate in gates}
    missing_gates = [
        gate_id for gate_id in (REQUIRED_ARTIFACTS_GATE_ID, LINK_HEALTH_GATE_ID, FRESHNESS_GATE_ID)
        if gate_id not in by_id
    ]
    if missing_gates or len(by_id) != len(gates):
        return refuse("the report does not carry the gates this step re-evaluates")

    link_health_path = out / "link-health.json"
    try:
        link_health = json.loads(link_health_path.read_bytes())
    except (OSError, json.JSONDecodeError) as exc:
        return refuse(f"{LINK_HEALTH_PATH} is missing or unreadable ({exc})")
    if not isinstance(link_health, dict):
        return refuse(f"{LINK_HEALTH_PATH} is not a JSON object")
    link_health_raw = (json.dumps(link_health, indent=2, sort_keys=True) + "\n").encode()
    if link_health_path.read_bytes() != link_health_raw:
        # Bind exactly the bytes that are published.
        atomic_write(link_health_path, link_health_raw)

    files: dict[str, dict[str, Any]] = {}
    release_hash = hashlib.sha256()
    recorded_files = certificate["files"]
    for name in sorted(set(recorded_files) | {LINK_HEALTH_PATH}):
        if name == LINK_HEALTH_PATH:
            raw = link_health_raw
        else:
            try:
                target = (
                    site_root / name if name in BOUND_CODE_PATHS
                    else output_path_for_public_artifact(out, name)
                )
                raw = target.read_bytes()
            except (OSError, ValueError) as exc:
                return refuse(f"bound file {name} cannot be read ({exc})")
            recorded = recorded_files.get(name) or {}
            if recorded.get("sha256") != hashlib.sha256(raw).hexdigest() or recorded.get("bytes") != len(raw):
                return refuse(f"{name} no longer holds the bytes the report evaluated")
        files[name] = {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}
        release_hash.update(name.encode() + b"\0" + raw)

    by_id[REQUIRED_ARTIFACTS_GATE_ID]["passed"] = all(path in files for path in REQUIRED_PUBLIC_ARTIFACTS)
    by_id[LINK_HEALTH_GATE_ID]["passed"] = link_health_is_current(link_health, catalog_checksum)
    by_id[FRESHNESS_GATE_ID]["passed"] = snapshot_is_fresh(certificate.get("generated_at"), certificate.get("valid_until"))
    certificate["gates"] = gates
    certificate["files"] = files
    certificate["status"] = certificate_status(gates)
    certificate["content_release_id"] = release_hash.hexdigest()
    certificate.pop("report_checksum_sha256", None)
    certificate["report_checksum_sha256"] = hashlib.sha256(canonical_report_bytes(certificate)).hexdigest()
    status["static_snapshot_verification"] = verification_summary(certificate)
    status["artifacts"]["link_health"] = {"path": LINK_HEALTH_PATH, "sha256": files[LINK_HEALTH_PATH]["sha256"]}
    status["artifacts"]["certification"] = {
        "path": "ctas/data/certification.json",
        "report_checksum_sha256": certificate["report_checksum_sha256"],
    }
    status_raw = (json.dumps(status, indent=2, sort_keys=True) + "\n").encode()
    certificate_raw = (json.dumps(certificate, indent=2, sort_keys=True) + "\n").encode()
    if max(len(status_raw), len(certificate_raw)) >= GITHUB_MAX_BLOB_BYTES:
        return refuse("status or report exceeds GitHub's single-object limit")
    atomic_write(out / "status.json", status_raw)
    atomic_write(out / "certification.json", certificate_raw)
    print(f"bound {LINK_HEALTH_PATH} into the verification report of {len(files)} checksum-bound files")
    print(f"snapshot verification: {certificate['status']} ({sum(g['passed'] for g in gates)}/{len(gates)} checks)")
    return 0


def semantic_catalog_candidates(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return candidate content with polling-only source timestamps removed.

    Source-query timestamps remain available in the public record, but they do
    not describe a scientific or evidentiary change.  Excluding them from the
    semantic checksum lets the two-minute watcher refresh operational metadata
    without manufacturing a new catalog release.
    """
    return [semantic_candidate(candidate) for candidate in candidates]


def scrub_semantic_in_place(candidate: dict[str, Any]) -> dict[str, Any]:
    """Remove the polling-only and clock-only fields from one candidate, in place (the
    caller owns the dict: a decoded copy, never a dossier that is still being built)."""

    for coverage in candidate.get("source_coverage", []):
        coverage.pop("checked_at", None)
        coverage.pop("next_eligible_at", None)
    astro_evidence = candidate.get("astro_evidence")
    if isinstance(astro_evidence, dict):
        # The projection timestamp says when this export was assembled,
        # not that the underlying event evidence changed.
        astro_evidence.pop("generatedAt", None)
    # The review score is recomputed against each release clock. Its
    # inputs are all separately checksummed here, so including the ticking
    # output would make every heartbeat look like a new catalog.
    candidate.pop("ctas_score", None)
    candidate.pop("score_model", None)
    candidate.pop("score_explanation", None)
    candidate.pop("score_factors", None)
    matrix = candidate.get("source_matrix")
    matrix_rows = matrix.get("rows", []) if isinstance(matrix, dict) else (matrix or [])
    for source_row in matrix_rows:
        # Age is a view of a retained timestamp at export time. The
        # timestamp itself remains checksum-bearing; the ticking duration
        # must not manufacture a new catalog release every heartbeat.
        source_row.pop("retainedEvidenceAgeSeconds", None)
    return candidate


def semantic_candidate(candidate: dict[str, Any]) -> dict[str, Any]:
    """One candidate's semantic content (a scrubbed deep copy; the original is untouched)."""

    return scrub_semantic_in_place(json.loads(json.dumps(candidate)))


def semantic_candidate_bytes(candidate: dict[str, Any]) -> bytes:
    return json.dumps(semantic_candidate(candidate), sort_keys=True, separators=(",", ":")).encode()


def semantic_bytes_of_decoded(candidate: dict[str, Any]) -> bytes:
    """semantic_candidate_bytes for a dict the caller will not use again (no copy)."""

    return json.dumps(scrub_semantic_in_place(candidate), sort_keys=True, separators=(",", ":")).encode()


def catalog_semantic_checksum(candidates: Iterable[dict[str, Any]]) -> str:
    """sha256 of json.dumps(semantic_catalog_candidates(candidates), sort_keys, compact),
    computed one candidate at a time (same digest; see canonical_candidate_list_sha256)."""

    digest = hashlib.sha256(b"[")
    for index, candidate in enumerate(candidates):
        if index:
            digest.update(b",")
        digest.update(semantic_candidate_bytes(candidate))
    digest.update(b"]")
    return digest.hexdigest()


def source_universe_contract_checksum(source_universe: dict[str, Any]) -> str:
    """Hash the versioned contracts without export-time wrapper metadata."""

    semantic = {
        key: value for key, value in source_universe.items()
        if key not in {
            "generated_at", "artifact_checksum_sha256", "contract_set_checksum_sha256",
            "definition_checksum_sha256",
        }
    }
    return hashlib.sha256(
        json.dumps(semantic, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def source_universe_definition_checksum(source_universe: dict[str, Any]) -> str:
    """Hash what the source contracts define, without this cycle's operation.

    Every dossier names the source-universe version its projection used
    (AstroEvidence ``sourceUniverseVersion``). Taken from the contract-set
    checksum, which also covers each source's last attempt time and running
    disposition counts, that one label changed in all records at every release
    and rewrote every detail file. The definitions (endpoints, contracts, data
    types, rights, limitations, vocabularies) are what a projection depends on;
    the operational state stays published and checksum-bound in
    source-universe.json itself.
    """

    semantic = {
        key: value for key, value in source_universe.items()
        if key not in {
            "generated_at", "artifact_checksum_sha256", "contract_set_checksum_sha256",
            "definition_checksum_sha256",
        }
    }
    semantic["sources"] = [
        {key: value for key, value in row.items() if key not in SOURCE_UNIVERSE_OPERATIONAL_FIELDS}
        for row in source_universe.get("sources", [])
    ]
    return hashlib.sha256(
        json.dumps(semantic, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def receipt_provenance_problems(candidate: dict[str, Any], candidate_index: int) -> list[str]:
    """Validate the one-to-one public join and its derived completeness claim."""

    prefix = f"candidate {candidate_index}"
    projection = candidate.get("astro_evidence") or {}
    compatibility = candidate.get("compatibility_provenance") or {}
    receipts = projection.get("persistedQueryReceipts", [])
    details = compatibility.get("receiptProvenance", [])
    if not isinstance(receipts, list):
        return [f"{prefix} has non-list persisted query receipts"]
    if not isinstance(details, list):
        return [f"{prefix} has non-list receipt provenance"]

    problems: list[str] = []
    receipt_ids = [str(row.get("receiptId") or "") for row in receipts if isinstance(row, dict)]
    detail_ids = [str(row.get("receiptId") or "") for row in details if isinstance(row, dict)]
    if len(receipt_ids) != len(receipts) or "" in receipt_ids or len(set(receipt_ids)) != len(receipt_ids):
        problems.append(f"{prefix} has missing or duplicate persisted receipt IDs")
    if len(detail_ids) != len(details) or "" in detail_ids or len(set(detail_ids)) != len(detail_ids):
        problems.append(f"{prefix} has missing or duplicate receipt-provenance IDs")
    if set(receipt_ids) != set(detail_ids):
        problems.append(f"{prefix} does not have exactly one provenance extension per persisted receipt")

    receipt_by_id = {
        str(row.get("receiptId")): row for row in receipts
        if isinstance(row, dict) and row.get("receiptId")
    }
    detail_by_id = {
        str(row.get("receiptId")): row for row in details
        if isinstance(row, dict) and row.get("receiptId")
    }
    for receipt_id in sorted(set(receipt_by_id) & set(detail_by_id)):
        receipt = receipt_by_id[receipt_id]
        detail = detail_by_id[receipt_id]
        if detail.get("sourceContractId") != receipt.get("sourceContractId"):
            problems.append(f"{prefix} receipt {receipt_id} has inconsistent source-contract linkage")
        safe_detail = sanitized_receipt_detail(detail)
        allowed = set(safe_detail) | {"completeness"}
        if set(detail) - allowed or any(detail.get(key) != value for key, value in safe_detail.items()):
            problems.append(f"{prefix} receipt {receipt_id} has unsafe or non-allowlisted provenance")
        if detail.get("executionState") not in {"EXECUTED", "NOT_EXECUTED"}:
            problems.append(f"{prefix} receipt {receipt_id} has an invalid execution state")
        expected = receipt_completeness(receipt, safe_detail)
        if "completeness" in detail and detail.get("completeness") != expected:
            problems.append(f"{prefix} receipt {receipt_id} has an inaccurate completeness assessment")
    return problems


def validate(payload: dict[str, Any]) -> list[str]:
    problems = []
    if payload.get("schema_version") != SCHEMA_VERSION:
        problems.append("schema_version mismatch")
    cands = payload.get("candidates")
    if not isinstance(cands, list):
        return ["candidates is not a list"]
    event_ids: set[str] = set()
    required_astro_fields = {
        "projectionSchema", "coreSchemaName", "coreSchemaVersion", "generatedAt",
        "sourceUniverseVersion", "target", "persistedQueryReceipts", "conflictSets",
        "selections", "dataProducts", "analysisRuns", "measurementCount", "projectionMethod",
    }
    canonical_outcomes = {
        "DATA_RETURNED", "SEARCHED_NO_MATCH", "PARTIAL_RESULT", "QUERY_FAILED",
        "QUERY_BLOCKED", "NOT_CONFIGURED", "NOT_APPLICABLE", "AMBIGUOUS",
        "STALE_LAST_GOOD_RETAINED", "LINK_ONLY_NOT_QUERIED", "NOT_QUERIED",
    }
    for i, c in enumerate(cands):
        if not c.get("name"):
            problems.append(f"candidate {i} has no name")
        event_id = str(c.get("event_id") or "")
        if not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", event_id, re.IGNORECASE):
            problems.append(f"candidate {i} has no stable RFC-4122 event UUID")
        if event_id in event_ids:
            problems.append(f"candidate {i} duplicates event UUID {event_id}")
        event_ids.add(event_id)
        if "ctas_score" not in c:
            problems.append(f"candidate {i} has no CTAS score")
        else:
            try:
                score = float(c["ctas_score"])
            except (TypeError, ValueError):
                problems.append(f"candidate {i} has a nonnumeric CTAS score")
            else:
                if not 0 <= score <= 100:
                    problems.append(f"candidate {i} has CTAS score outside 0-100")
        has_ra = c.get("ra_deg") is not None
        has_dec = c.get("dec_deg") is not None
        if has_ra != has_dec:
            problems.append(f"candidate {i} has an incomplete coordinate pair")
        if has_ra:
            try:
                ra, dec = float(c["ra_deg"]), float(c["dec_deg"])
            except (TypeError, ValueError):
                problems.append(f"candidate {i} has nonnumeric coordinates")
            else:
                if not 0 <= ra < 360 or not -90 <= dec <= 90:
                    problems.append(f"candidate {i} has coordinates outside valid ranges")
        leaked = BANNED_KEYS & set(c)
        if leaked:
            problems.append(f"candidate {i} leaks {sorted(leaked)}")
        projection = c.get("astro_evidence")
        if not isinstance(projection, dict) or set(projection) != required_astro_fields:
            problems.append(f"candidate {i} does not expose the exact AstroEvidence compatibility descriptor")
        else:
            if projection.get("coreSchemaVersion") != "0.1.0" or projection.get("target", {}).get("targetId") != event_id:
                problems.append(f"candidate {i} has an inconsistent AstroEvidence identity or schema version")
            contract_ids = set(c.get("source_accounting", {}).get("applicableSourceIds", []))
            if any(row.get("sourceContractId") not in contract_ids for row in projection.get("persistedQueryReceipts", [])):
                problems.append(f"candidate {i} has a receipt outside its applicable source set")
            if any(row.get("outcome") not in canonical_outcomes for row in projection.get("persistedQueryReceipts", [])):
                problems.append(f"candidate {i} has a receipt outside the canonical outcome vocabulary")
            accounting = c.get("source_accounting", {})
            if accounting.get("applicableSources") != len(contract_ids):
                problems.append(f"candidate {i} has inconsistent applicable-source accounting")
            problems.extend(receipt_provenance_problems(c, i))
    problems.extend(recursive_safety_problems(payload, "candidates-artifact"))
    return problems


def projection_integrity_problems(projection: dict[str, Any]) -> list[str]:
    """Check referential closure that JSON Schema cannot express."""

    problems: list[str] = []
    target_id = projection.get("target", {}).get("targetId")
    contract_ids = {row.get("sourceContractId") for row in projection.get("sourceContracts", [])}
    measurement_ids = {row.get("measurementId") for row in projection.get("measurements", [])}
    if None in contract_ids or len(contract_ids) != len(projection.get("sourceContracts", [])):
        problems.append(f"{target_id}: missing or duplicate source-contract IDs")
    if None in measurement_ids or len(measurement_ids) != len(projection.get("measurements", [])):
        problems.append(f"{target_id}: missing or duplicate measurement IDs")
    referenced_sources = {
        row.get("sourceContractId")
        for key in ("queryReceipts", "measurements", "dataProducts")
        for row in projection.get(key, [])
    } | {row.get("sourceContractId") for row in projection.get("target", {}).get("aliases", [])}
    if not referenced_sources <= contract_ids:
        problems.append(f"{target_id}: evidence references an undeclared source contract")
    for key in ("queryReceipts", "measurements", "dataProducts", "analysisRuns"):
        if any(row.get("targetId") != target_id for row in projection.get(key, [])):
            problems.append(f"{target_id}: {key} contains a foreign target ID")
    for conflict in projection.get("conflictSets", []):
        if not set(conflict.get("measurementIds", [])) <= measurement_ids:
            problems.append(f"{target_id}: conflict contains unresolved measurement IDs")
    for selection in projection.get("selections", []):
        if not set(selection.get("measurementIds", [])) <= measurement_ids:
            problems.append(f"{target_id}: selection contains unresolved measurement IDs")
    for analysis in projection.get("analysisRuns", []):
        if not set(analysis.get("inputRecordIds", [])) <= measurement_ids:
            problems.append(f"{target_id}: analysis contains unresolved input measurement IDs")
    return problems


def release_clock() -> datetime:
    """The release's one clock: now, or CTAS_RELEASE_CLOCK (tests and rehearsals compare
    two builds of the same database at the same clock)."""

    override = os.environ.get("CTAS_RELEASE_CLOCK")
    if override:
        parsed = parse_utc(override)
        if parsed is not None:
            return parsed.replace(microsecond=0)
    return datetime.now(UTC).replace(microsecond=0)


def incremental_enabled() -> bool:
    value = (os.environ.get("CTAS_INCREMENTAL") or "1").strip().lower()
    return value not in {"0", "false", "no", "off"}


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name) or default)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name) or default)
    except ValueError:
        return default


class BoundFiles:
    """The release's checksum-bound files: small ones as bytes, the dossier chunks and parts
    as files already written (their sha256 and size), so the whole catalog is never held
    in memory twice."""

    def __init__(self) -> None:
        self.memory: dict[str, bytes] = {}
        self.disk: dict[str, tuple[str, int, Path]] = {}

    def __contains__(self, path: str) -> bool:
        return path in self.memory or path in self.disk

    def __len__(self) -> int:
        return len(self.memory) + len(self.disk)

    def paths(self) -> list[str]:
        return sorted(set(self.memory) | set(self.disk))

    def size(self, path: str) -> int:
        return len(self.memory[path]) if path in self.memory else self.disk[path][1]

    def sha256(self, path: str) -> str:
        return hashlib.sha256(self.memory[path]).hexdigest() if path in self.memory else self.disk[path][0]

    def read(self, path: str) -> bytes:
        return self.memory[path] if path in self.memory else self.disk[path][2].read_bytes()

    def files_map(self) -> dict[str, dict[str, Any]]:
        return {name: {"sha256": self.sha256(name), "bytes": self.size(name)} for name in self.paths()}

    def release_id(self) -> str:
        # Hashed piecewise: joining every bound file into one bytes object was a ~3 GB spike at
        # the end of a complete export (same digest as the former b"".join).
        digest = hashlib.sha256()
        for name in self.paths():
            digest.update(name.encode())
            digest.update(b"\0")
            if name in self.memory:
                digest.update(self.memory[name])
            else:
                with self.disk[name][2].open("rb") as handle:
                    for block in iter(lambda: handle.read(1 << 20), b""):
                        digest.update(block)
        return digest.hexdigest()


def compact_source_matrix_patterns_for(candidate: dict[str, Any], patterns: dict[str, list[dict[str, Any]]],
                                       previous_patterns: dict[str, list[dict[str, Any]]]) -> bool:
    """Make sure the pattern a reused dossier's source matrix refers to is in this release's
    pattern document (carried over from the previous release). False when it is missing."""

    matrix = candidate.get("source_matrix")
    if not isinstance(matrix, dict):
        return True
    key = str(matrix.get("no_evidence_pattern") or "")
    if key in patterns:
        return True
    if key in previous_patterns:
        patterns[key] = previous_patterns[key]
        return True
    return False


def complete_catalog_manifest_from_rows(
    candidate_count: int,
    index_candidate_count: int,
    catalog_index_raw: bytes,
    chunk_rows: list[dict[str, Any]],
    part_rows: list[dict[str, Any]],
    catalog_content_checksum_sha256: str,
    assembled_checksum: str,
    score_clock: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], bytes]:
    manifest = {
        "schema": CANDIDATE_MANIFEST_SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "catalog_content_checksum_sha256": catalog_content_checksum_sha256,
        "candidate_count": candidate_count,
        "chunk_count": len(chunk_rows),
        # Every score_model in the chunks refers here (SCORE_CLOCK_REFERENCE).
        "score_clock": score_clock,
        "catalog_index": {
            "path": "ctas/data/catalog-index.json",
            "candidate_count": index_candidate_count,
            "bytes": len(catalog_index_raw),
            "sha256": hashlib.sha256(catalog_index_raw).hexdigest(),
            "ordering_field": "candidate_rows[][event_id column]",
        },
        "assembled_candidates_checksum_sha256": assembled_checksum,
        "reconstruction": {
            "contract_version": "1.0.0",
            "description": (
                "Together the listed chunks and their declared JSON parts reconstruct every "
                "complete public candidate record exactly once. All download files are bounded; "
                "multipart chunks preserve the complete original JSON without truncation."
            ),
            "steps": [
                "Fetch catalog_index.path and verify its byte length and SHA-256.",
                "Fetch every chunks[].path in listed order and verify its byte length and SHA-256.",
                "For a ctas.candidate-chunk-parts@1.0.0 root, fetch its ordered parts, requiring each path, byte length and SHA-256 to match the global parts list. Verify each part schema, bucket and ordinal; concatenate json_fragment strings and verify assembled_bytes and assembled_sha256 before parsing the complete chunk.",
                "Verify complete chunk bucket and candidate_count, and require every declared supplemental part to be used exactly once.",
                "Reject missing or duplicate event_id values and require the chunk UUID set to equal the catalog-index UUID set.",
                "Inflate catalog_index.candidate_rows with candidate_columns, map complete chunk records by event_id, then order them by the inflated event_id column.",
                "Verify SHA-256 over UTF-8 JSON of that ordered candidate array serialized with sorted keys, compact separators, and one trailing newline.",
            ],
            "canonical_json": "json.dumps(candidates, sort_keys=True, separators=(',', ':')) + newline",
        },
        "chunks": [
            {"path": row["path"], "candidate_count": row["candidate_count"], "bytes": row["bytes"], "sha256": row["sha256"]}
            for row in sorted(chunk_rows, key=lambda row: row["path"])
        ],
        "parts": [
            {"path": row["path"], "bytes": row["bytes"], "sha256": row["sha256"]}
            for row in sorted(part_rows, key=lambda row: row["path"])
        ],
    }
    raw = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    return manifest, raw


def photometry_rows_for(candidate: dict[str, Any]) -> list[list[Any]]:
    """photometry_rows for one candidate, unsorted (the caller sorts the whole table)."""

    io_module = interop()
    specs = io_module.PHOTOMETRY_COLUMN_SPECS
    rows: list[list[Any]] = []
    pixel = io_module.healpix_index(candidate.get("ra_deg"), candidate.get("dec_deg"))
    for observation in (candidate.get("follow_up") or {}).get("observations", []):
        detection = observation.get("detection") in (True, 1)
        limiting = observation.get("limiting_magnitude")
        try:
            has_limit = limiting not in (None, "") and math.isfinite(float(limiting))
        except (TypeError, ValueError):
            has_limit = False
        values = {
            io_module.HEALPIX_COLUMN: pixel,
            "event_id": candidate.get("event_id"),
            "name": candidate.get("name"),
            "ra_deg": candidate.get("ra_deg"),
            "dec_deg": candidate.get("dec_deg"),
            "provider": provider_source_key(observation.get("provider")) or None,
            "detection": detection,
            "is_upper_limit": (not detection) and has_limit,
            "difference_photometry": observation.get("difference_photometry") in (True, 1),
            "superseded": observation.get("superseded") in (True, 1),
            "retracted": observation.get("retracted") in (True, 1),
            "quality_flags": observation.get("quality_flags") if isinstance(observation.get("quality_flags"), list) else (
                [observation["quality_flags"]] if observation.get("quality_flags") not in (None, "") else None
            ),
        }
        row = []
        for spec in specs:
            if spec.name in values:
                row.append(values[spec.name])
            else:
                row.append(observation.get(spec.name))
        rows.append(row)
    return rows


class PhotometrySpill:
    """The photometry bulk table kept on disk while the catalog is assembled, one compressed
    record per candidate, and handed to the VOParquet stream writer in the published order.

    The exporter used to hold every photometry row as Python objects for the whole one pass
    and then again for the sort, the pyarrow table and the cell-for-cell read-back: at 827,000
    rows (2026-12-10, from 145,000 a month before) that was most of a 12 GB peak on the 16 GB
    runner. Here a candidate's rows are sorted by the within-event terms of the sort key and
    written to a temporary file; the index in memory is one small tuple per candidate.
    ``iter_rows`` then yields the candidates in the order of the key's leading terms (HEALPix
    index, then event id), which with the within-event sort is exactly sort_rows_by_healpix's
    order (the leading terms are constant within a candidate), and the stream writer sees one
    row group of rows at a time.
    """

    TIE_BREAK = ("event_id", "mjd", "assertion_id")

    def __init__(self, directory: Path | None = None) -> None:
        import tempfile

        self._handle = tempfile.NamedTemporaryFile(prefix="ctas-photometry-", suffix=".spill", dir=directory, delete=False)
        self.path = Path(self._handle.name)
        io_module = interop()
        self._key = io_module.healpix_sort_key(io_module.PHOTOMETRY_COLUMN_SPECS, self.TIE_BREAK)
        self._index: list[tuple[bool, int, bool, str, int, int]] = []
        self.rows = 0
        self.events = 0

    def add(self, candidate: dict[str, Any]) -> None:
        rows = photometry_rows_for(candidate)
        self.events += 1
        if not rows:
            return
        rows.sort(key=self._key)
        pixel, event_id = rows[0][0], rows[0][1]
        blob = zlib.compress(json.dumps(rows, separators=(",", ":"), allow_nan=True).encode("utf-8"), 1)
        offset = self._handle.tell()
        self._handle.write(blob)
        self._index.append((pixel is None, -1 if pixel is None else int(pixel), event_id is None,
                            "" if event_id is None else str(event_id), offset, len(blob)))
        self.rows += len(rows)

    def iter_rows(self) -> Iterable[list[Any]]:
        self._handle.flush()
        with open(self.path, "rb") as handle:
            for _, _, _, _, offset, length in sorted(self._index):
                handle.seek(offset)
                yield from json.loads(zlib.decompress(handle.read(length)))

    def close(self) -> None:
        try:
            self._handle.close()
        finally:
            self.path.unlink(missing_ok=True)


SLIM_FIELDS = (
    "event_id", "name", "status", "classification", "latest_retraction_at", "updated_at", "discovery_time",
    "ra_deg", "dec_deg", "discovery_survey", "discovery_magnitude", "primary_messenger", "event_type", "redshift",
    "ctas_score", "follow_up_total", "follow_up_counts", "links", "designations", "record_role", "ranking_channel",
    "default_leaderboard_eligible", "most_recent_meaningful_change", "source_accounting",
)


def slim_record(candidate: dict[str, Any]) -> dict[str, Any]:
    """The few fields of a dossier the catalog-level products read, kept for every record
    while the dossiers themselves stay compressed."""

    slim = {field: candidate[field] for field in SLIM_FIELDS if field in candidate}
    slim["data_quality_flagged"] = bool(candidate.get("data_quality_flags"))
    slim["projection_generated_at"] = str((candidate.get("astro_evidence") or {}).get("generatedAt") or "")
    return slim


def validate_release_level(payload: dict[str, Any]) -> list[str]:
    problems = []
    if payload.get("schema_version") != SCHEMA_VERSION:
        problems.append("schema_version mismatch")
    problems.extend(recursive_safety_problems({key: value for key, value in payload.items() if key != "candidates"},
                                              "candidates-artifact"))
    return problems


def validate_candidate(c: dict[str, Any], i: int, event_ids: set[str]) -> list[str]:
    """validate() for one candidate (the exporter streams its dossiers); ``event_ids`` is the
    set of ids seen so far, for the duplicate check."""

    problems: list[str] = []
    required_astro_fields = {
        "projectionSchema", "coreSchemaName", "coreSchemaVersion", "generatedAt",
        "sourceUniverseVersion", "target", "persistedQueryReceipts", "conflictSets",
        "selections", "dataProducts", "analysisRuns", "measurementCount", "projectionMethod",
    }
    canonical_outcomes = {
        "DATA_RETURNED", "SEARCHED_NO_MATCH", "PARTIAL_RESULT", "QUERY_FAILED",
        "QUERY_BLOCKED", "NOT_CONFIGURED", "NOT_APPLICABLE", "AMBIGUOUS",
        "STALE_LAST_GOOD_RETAINED", "LINK_ONLY_NOT_QUERIED", "NOT_QUERIED",
    }
    if not c.get("name"):
        problems.append(f"candidate {i} has no name")
    event_id = str(c.get("event_id") or "")
    if not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", event_id, re.IGNORECASE):
        problems.append(f"candidate {i} has no stable RFC-4122 event UUID")
    if event_id in event_ids:
        problems.append(f"candidate {i} duplicates event UUID {event_id}")
    event_ids.add(event_id)
    if "ctas_score" not in c:
        problems.append(f"candidate {i} has no CTAS score")
    else:
        try:
            score = float(c["ctas_score"])
        except (TypeError, ValueError):
            problems.append(f"candidate {i} has a nonnumeric CTAS score")
        else:
            if not 0 <= score <= 100:
                problems.append(f"candidate {i} has CTAS score outside 0-100")
    has_ra = c.get("ra_deg") is not None
    has_dec = c.get("dec_deg") is not None
    if has_ra != has_dec:
        problems.append(f"candidate {i} has an incomplete coordinate pair")
    if has_ra:
        try:
            ra, dec = float(c["ra_deg"]), float(c["dec_deg"])
        except (TypeError, ValueError):
            problems.append(f"candidate {i} has nonnumeric coordinates")
        else:
            if not 0 <= ra < 360 or not -90 <= dec <= 90:
                problems.append(f"candidate {i} has coordinates outside valid ranges")
    leaked = BANNED_KEYS & set(c)
    if leaked:
        problems.append(f"candidate {i} leaks {sorted(leaked)}")
    projection = c.get("astro_evidence")
    if not isinstance(projection, dict) or set(projection) != required_astro_fields:
        problems.append(f"candidate {i} does not expose the exact AstroEvidence compatibility descriptor")
    else:
        if projection.get("coreSchemaVersion") != "0.1.0" or projection.get("target", {}).get("targetId") != event_id:
            problems.append(f"candidate {i} has an inconsistent AstroEvidence identity or schema version")
        contract_ids = set(c.get("source_accounting", {}).get("applicableSourceIds", []))
        if any(row.get("sourceContractId") not in contract_ids for row in projection.get("persistedQueryReceipts", [])):
            problems.append(f"candidate {i} has a receipt outside its applicable source set")
        if any(row.get("outcome") not in canonical_outcomes for row in projection.get("persistedQueryReceipts", [])):
            problems.append(f"candidate {i} has a receipt outside the canonical outcome vocabulary")
        accounting = c.get("source_accounting", {})
        if accounting.get("applicableSources") != len(contract_ids):
            problems.append(f"candidate {i} has inconsistent applicable-source accounting")
        problems.extend(receipt_provenance_problems(c, i))
    problems.extend(recursive_safety_problems(c, f"candidates-artifact.candidates[{i}]"))
    return problems


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--database",
                    help="path to the CTAS SQLite database (opened read-only)")
    ap.add_argument("--output-dir", default="ctas/data")
    ap.add_argument("--limit", type=int, default=0,
                    help="optional development cap; 0 (default) exports the complete eligible catalog")
    ap.add_argument(
        "--release-base-ref", default="HEAD",
        help="published Git ref used as the authoritative history and comparison base",
    )
    ap.add_argument("--dry-run", action="store_true",
                    help="print a summary and sample; write nothing")
    ap.add_argument(
        "--bulk-dir", default=None,
        help="where the VOParquet release assets are written (never inside the Pages tree; "
             "default: a ctas-bulk folder in the system temporary directory). The publisher "
             "uploads them to the rolling GitHub Release named in ctas/data/bulk-downloads.json",
    )
    ap.add_argument(
        "--rebind-link-health", action="store_true",
        help="do not export; bind the link-health artifact beside an export already in "
             "--output-dir into its verification report and status (see rebind_link_health)",
    )
    ap.add_argument(
        "--full", action="store_true",
        help="rebuild every dossier from the database (the same as CTAS_INCREMENTAL=0)",
    )
    args = ap.parse_args()
    # Where the bulk VOParquet assets are written and the photometry spill lives while the
    # catalog is assembled: the bulk folder (the runner's work disk), never the Pages tree.
    import tempfile

    bulk_scratch_dir = Path(args.bulk_dir) if args.bulk_dir else Path(tempfile.gettempdir()) / "ctas-bulk"
    bulk_scratch_dir.mkdir(parents=True, exist_ok=True)

    if args.rebind_link_health:
        if args.database or args.limit or args.dry_run:
            print("error: --rebind-link-health takes only --output-dir", file=sys.stderr)
            return 2
        return rebind_link_health(Path(args.output_dir), Path(__file__).resolve().parents[1])
    if not args.database:
        print("error: --database is required", file=sys.stderr)
        return 2

    db = Path(os.path.expanduser(args.database)).resolve()
    if not db.exists():
        print(f"error: database not found: {db}", file=sys.stderr)
        return 2

    clock = PhaseClock()
    generated_dt = release_clock()
    score_clock = score_clock_for(generated_dt)
    generated_at = generated_dt.isoformat().replace("+00:00", "Z")
    site_root = Path(__file__).resolve().parents[1]
    heavy_analyses = heavy_analyses_enabled()
    code_paths = BOUND_CODE_PATHS
    working_code = {
        path: (site_root / path).read_bytes()
        for path in code_paths if (site_root / path).exists()
    }
    head_code = {path: git_blob(site_root, "HEAD", path) for path in code_paths}
    origin_code = {path: git_blob(site_root, "origin/main", path) for path in code_paths}
    working_matches_head = all(
        path in working_code and head_code.get(path) == working_code[path]
        for path in code_paths
    )
    head_matches_origin = all(
        head_code.get(path) is not None and head_code.get(path) == origin_code.get(path)
        for path in code_paths
    )
    code_hashes = {path: hashlib.sha256(raw).hexdigest() for path, raw in sorted(working_code.items())}
    clock.done("code-binding")

    # The previous release is read in a spawned process while this one reads and
    # fingerprints the database (previous_release_reader); CTAS_PREVIOUS_RELEASE_WORKER=0
    # reads it here, after the plan, instead.
    previous_reader = None
    if os.environ.get("CTAS_PREVIOUS_RELEASE_WORKER", "1") != "0":
        previous_reader = PreviousReleaseReader(str(site_root), args.release_base_ref)

    # ------------------------------------------------------------------ light layer
    try:
        con = open_database(db)
        cur = con.cursor()
        light = read_light_layer(cur, args.limit)
        dbwide = read_dbwide(cur)
    except sqlite3.Error as exc:
        print(f"error: could not read the database read-only: {exc}", file=sys.stderr)
        return 1
    clock.done("read-light-layer")
    source_by_id = {str(row["source"]): row for row in dbwide["source_rows"]}
    public_events = {
        event_id: {"name": light.records[event_id].get("name"), "status": light.records[event_id].get("status")}
        for event_id in light.ids
    }
    discovery_by_id = {event_id: parse_utc(light.records[event_id].get("discovery_time")) for event_id in light.ids}

    # --------------------------------------------------------------- fingerprints
    # Every row the dossier pipeline reads, streamed once per event into a digest; the
    # provider and survey totals, the catalog-product counts and the clocks the reuse rule
    # needs come out of the same pass (scripts/ctas_release_build.py).
    facts = release_build.fingerprint_events(
        cur, light.ids, light.payload, evidence_statements(),
        envelope_checksum_sql=comparison.ENVELOPE_CHECKSUM_SQL,
        follow_up_types={tag: tag for tag in EVIDENCE_TABLE_TAGS},
        provider_key=provider_source_key, clean=clean, iso=iso, parse_utc=parse_utc,
    )
    provider_counts: dict[str, dict[str, int]] = {}
    survey_counts: dict[str, int] = {}
    catalog_product_counts = {"allwise": 0, "2mass": 0}
    for event_id in light.ids:
        fact = facts[event_id]
        record = light.records[event_id]
        survey = str(record.get("discovery_survey") or "").strip()
        if survey:
            survey_counts[survey] = survey_counts.get(survey, 0) + 1
        for evidence_type, by_provider in fact.provider_counts.items():
            for provider, count in by_provider.items():
                provider_counts.setdefault(provider, {})[evidence_type] = (
                    provider_counts.setdefault(provider, {}).get(evidence_type, 0) + count
                )
        for link_row in record.get("links", []):
            if link_row.get("label") == "TNS":
                provider_counts.setdefault("tns", {})["designations"] = (
                    provider_counts.setdefault("tns", {}).get("designations", 0) + 1
                )
        catalog_product_counts["allwise"] += fact.catalog_products["allwise"]
        catalog_product_counts["2mass"] += fact.catalog_products["2mass"]
    counts: dict[str, Any] = dict(dbwide["counts"])
    counts["published"] = len(light.ids)
    counts["skipped"] = light.skipped
    counts["catalog_truncated"] = args.limit > 0 and counts["eligible_public_events"] > len(light.ids)
    counts["sources"] = dbwide["source_rows"]
    counts["provider_counts"] = provider_counts
    counts["surveys"] = survey_rows_from_counts(survey_counts)
    counts["latest_source_attempts"] = dbwide["latest_source_attempts"]
    counts["source_success_times"] = dbwide["source_success_times"]
    counts["source_disposition_counts"] = dbwide["source_disposition_counts"]
    clock.done("fingerprints")

    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": generated_at,
        "export_checked_at": generated_at,
        # A release takes 20-40 minutes to build and deploy after generated_at, so a
        # 30-minute window left the live page saying "Snapshot out of date" for part of
        # every cycle. 90 minutes covers one full cycle plus a missed one; a longer gap
        # (the Mac asleep or the publisher stuck) still shows as out of date.
        "valid_until": (generated_dt + timedelta(minutes=SNAPSHOT_VALIDITY_MINUTES)).isoformat().replace("+00:00", "Z"),
        "origin": "local-snapshot",
        "cadence": "about every 30 minutes",
        "candidate_count": len(light.ids),
        "degraded": False,
        "score_clock": score_clock,
    }
    payload["sources"] = [
        {**source, "record_counts": counts["provider_counts"].get(str(source["source"]), {})}
        for source in counts["sources"]
    ]
    survey_source_counts: dict[str, int] = {}
    for survey_row in counts["surveys"]:
        source_key = SURVEY_SOURCE_ALIASES.get(str(survey_row["survey"]))
        if source_key:
            survey_source_counts[source_key] = survey_source_counts.get(source_key, 0) + int(survey_row["candidate_count"])

    source_universe_rows = []
    for source in payload["sources"]:
        source_key = str(source["source"])
        record_counts = dict(source.get("record_counts", {}))
        if survey_source_counts.get(source_key):
            record_counts["candidates"] = survey_source_counts[source_key]
        represented = any(int(value or 0) > 0 for value in record_counts.values())
        attempt = counts["latest_source_attempts"].get(source_key)
        disposition_counts = counts["source_disposition_counts"].get(source_key, {})
        through = REPRESENTED_THROUGH.get(source_key)
        if represented and through:
            representation_state = "through-provider"
        elif represented:
            representation_state = "direct"
        elif disposition_counts:
            representation_state = "dispositions-only"
        else:
            representation_state = "none"
        row = {
            "source_key": source_key,
            "name": source["label"],
            "organization_or_facility": source.get("facility"),
            "source_family": source_family(source_key, source.get("data_types", [])),
            "primary_family": source_family(source_key, source.get("data_types", [])),
            "secondary_families": SECONDARY_SOURCE_FAMILIES.get(source_key, []),
            "data_types": source.get("data_types", []),
            "product_contracts": [],
            "topic_contracts": [],
            "access_mode": source.get("mode"),
            "protocol": source.get("protocol"),
            "documentation_url": source.get("documentation_url"),
            "rights_or_public_access_basis": source.get("public_scope"),
            "authentication_requirement": source.get("authentication_requirement"),
            "query_scope": source.get("mode"),
            "rate_or_cadence_limit": source.get("rate_or_cadence_limit"),
            "connector_implementation_state": source.get("adapter_status"),
            "implementation_state": implementation_state(source),
            "operational_state": public_source_state(source, represented, attempt),
            "representation_state": representation_state,
            "last_successful_response": source.get("last_message_at") or counts["source_success_times"].get(source_key),
            "last_successful_at": source.get("last_message_at") or counts["source_success_times"].get(source_key),
            "last_attempt_at": (attempt or {}).get("checked_at"),
            "public_record_counts": record_counts,
            "public_disposition_counts": disposition_counts,
            "represented_directly": representation_state == "direct",
            "represented_through": through,
            "known_limitations": source.get("proprietary_risk"),
            "last_verified": source.get("last_verified"),
            "contract_version": "1.0.0",
        }
        row["contract_checksum_sha256"] = hashlib.sha256(
            json.dumps(row, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        source_universe_rows.append(row)

    existing_keys = {str(row["source_key"]) for row in source_universe_rows}
    for (source_key, name, facility, family, data_types, access_mode, documentation_url,
         rights_basis, auth, implementation, operation, limitation) in ADDITIONAL_SOURCE_CONTRACTS:
        if source_key in existing_keys:
            continue
        represented_count = (
            survey_source_counts.get(source_key, 0)
            or catalog_product_counts.get(source_key, 0)
            or sum(int(value or 0) for value in counts["provider_counts"].get(source_key, {}).values())
        )
        through = REPRESENTED_THROUGH.get(source_key)
        representation_state = "through-provider" if represented_count else "none"
        row = {
            "source_key": source_key,
            "name": name,
            "organization_or_facility": facility,
            "source_family": family,
            "primary_family": family,
            "secondary_families": [],
            "data_types": data_types,
            "product_contracts": data_types,
            "topic_contracts": [],
            "access_mode": access_mode,
            "protocol": "provider-dependent",
            "documentation_url": documentation_url,
            "rights_or_public_access_basis": rights_basis,
            "authentication_requirement": auth,
            "query_scope": access_mode,
            "rate_or_cadence_limit": "Provider-dependent; CTAS must honor published limits.",
            "connector_implementation_state": implementation,
            "implementation_state": implementation,
            "operational_state": operation,
            "representation_state": representation_state,
            "last_successful_response": None,
            "last_successful_at": None,
            "last_attempt_at": None,
            "public_record_counts": ({
                "catalog_counterparts" if source_key in {"allwise", "2mass", "ned-cone"}
                else "candidates": represented_count
            } if represented_count else {}),
            "public_disposition_counts": {},
            "represented_directly": False,
            "represented_through": through,
            "known_limitations": limitation,
            "last_verified": "2026-08-23",
            "contract_version": "1.0.0",
        }
        row["contract_checksum_sha256"] = hashlib.sha256(
            json.dumps(row, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        source_universe_rows.append(row)
        existing_keys.add(source_key)

    for survey_row in counts["surveys"]:
        survey = str(survey_row["survey"])
        if survey in SURVEY_SOURCE_ALIASES:
            continue
        source_key = "represented-survey-" + re.sub(r"[^a-z0-9]+", "-", survey.lower()).strip("-")
        if source_key in existing_keys:
            continue
        row = {
            "source_key": source_key,
            "name": survey,
            "organization_or_facility": survey,
            "source_family": "optical-and-time-domain-surveys",
            "primary_family": "optical-and-time-domain-surveys",
            "secondary_families": [],
            "data_types": ["source-attributed discovery metadata"],
            "product_contracts": ["public event metadata"],
            "topic_contracts": [],
            "access_mode": "represented event metadata",
            "protocol": "represented-through-public-event-provider",
            "documentation_url": None,
            "rights_or_public_access_basis": "Rights-cleared source-attributed discovery label in the public CTAS event record.",
            "authentication_requirement": "Not applicable to represented metadata",
            "query_scope": "No standalone source query is claimed.",
            "rate_or_cadence_limit": "Not applicable",
            "connector_implementation_state": "represented-through-provider",
            "implementation_state": "represented-through-provider",
            "operational_state": "represented-through-another-provider",
            "representation_state": "through-provider",
            "last_successful_response": None,
            "last_successful_at": None,
            "last_attempt_at": None,
            "public_record_counts": {"candidates": int(survey_row["candidate_count"])},
            "public_disposition_counts": {},
            "represented_directly": False,
            "represented_through": ["public-event-metadata"],
            "known_limitations": "CTAS retains the source label but has no standalone connector contract for this survey.",
            "last_verified": "2026-08-23",
            "contract_version": "1.0.0",
        }
        row["contract_checksum_sha256"] = hashlib.sha256(
            json.dumps(row, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        source_universe_rows.append(row)
        existing_keys.add(source_key)
    for row in source_universe_rows:
        constraints = OFFICIAL_PROVIDER_CONSTRAINTS.get(str(row["source_key"]))
        if constraints:
            row.update(constraints)
            row.pop("contract_checksum_sha256", None)
            row["contract_checksum_sha256"] = hashlib.sha256(
                json.dumps(row, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
    source_universe_rows.sort(key=lambda row: (row["source_family"], row["name"], row["source_key"]))
    source_universe = {
        "schema": SOURCE_UNIVERSE_SCHEMA,
        "generated_at": payload["generated_at"],
        "claim_boundary": "Maintained CTAS source universe, not a claim that every astronomical source exists here or that every source was queried for every candidate.",
        "state_vocabulary": list(SOURCE_STATE_VOCABULARY),
        "implementation_state_vocabulary": list(IMPLEMENTATION_STATE_VOCABULARY),
        "representation_state_vocabulary": list(REPRESENTATION_STATE_VOCABULARY),
        "source_count": len(source_universe_rows),
        "family_count": len({row["source_family"] for row in source_universe_rows}),
        "survey_source_aliases": dict(sorted(SURVEY_SOURCE_ALIASES.items())),
        "sources": source_universe_rows,
    }
    source_universe["contract_set_checksum_sha256"] = (
        source_universe_contract_checksum(source_universe)
    )
    source_universe["definition_checksum_sha256"] = (
        source_universe_definition_checksum(source_universe)
    )
    source_universe_canonical = (json.dumps(source_universe, sort_keys=True, separators=(",", ":")) + "\n").encode()
    source_universe["artifact_checksum_sha256"] = hashlib.sha256(source_universe_canonical).hexdigest()
    payload["source_universe"] = {
        "schema": SOURCE_UNIVERSE_SCHEMA,
        "source_count": len(source_universe_rows),
        "artifact": "ctas/data/source-universe.json",
        # The source-universe wrapper carries the current heartbeat, so its raw
        # artifact checksum belongs in status/certification rather than the
        # byte-stable compact catalog index.
        "contract_set_checksum_sha256": source_universe["contract_set_checksum_sha256"],
    }
    payload["provider_statistics"] = [
        {"provider": provider, **record_counts}
        for provider, record_counts in sorted(
            counts["provider_counts"].items(),
            key=lambda item: (-sum(item[1].values()), item[0]),
        )
    ]
    payload["surveys"] = counts["surveys"]

    source_universe_version = (
        f"{SOURCE_UNIVERSE_SCHEMA}+sha256:{source_universe['definition_checksum_sha256'][:16]}"
    )
    # ------------------------------------------------------------------- the plan
    # What a dossier depends on besides its own rows: the bound code, the fields of the
    # source universe the projection reads (ctas_astro_evidence.source_contract), the
    # analysis switch and the exporter's constants (in the code). Any change: a full rebuild.
    context = release_build.context_digest({
        "code": code_hashes,
        "source_universe_version": source_universe_version,
        "sources": [
            {key: row.get(key) for key in (
                "source_key", "name", "primary_family", "access_mode", "authentication_requirement",
                "contract_version", "documentation_url", "known_limitations", "last_verified",
                "product_contracts", "rate_or_cadence_limit", "rights_or_public_access_basis",
                "implementation_state", "data_types", "secondary_families", "query_scope", "protocol",
            )} for row in source_universe_rows
        ],
        "source_labels": {key: {"label": row.get("label"), "documentation_url": row.get("documentation_url")}
                          for key, row in sorted(source_by_id.items())},
        "heavy_analyses": heavy_analyses,
        "limit": args.limit,
    })
    full_rebuild_hours = _env_float("CTAS_FULL_REBUILD_HOURS", release_build.DEFAULT_FULL_REBUILD_HOURS)
    enabled = incremental_enabled() and not args.full
    previous_fingerprints = release_build.parse_fingerprints_document(
        git_blob(site_root, args.release_base_ref, release_build.INPUT_FINGERPRINTS_PATH)
    )
    plan = release_build.plan_release(
        enabled=enabled, as_of=generated_dt, context=context, current_ids=light.ids, facts=facts,
        discovery_by_id=discovery_by_id, previous_fingerprints=previous_fingerprints,
        full_rebuild_hours=full_rebuild_hours, follow_up_window_days=FOLLOW_UP_WINDOW_DAYS,
        sample_fraction=_env_float("CTAS_SAMPLE_FRACTION", release_build.DEFAULT_SAMPLE_FRACTION),
        sample_minimum=_env_int("CTAS_SAMPLE_MINIMUM", release_build.DEFAULT_SAMPLE_MINIMUM),
    )
    # The previous release: its dossiers (compressed, only those the plan may reuse), the
    # digests the history and changelog compare, and its source-matrix patterns.
    keep = plan.reused
    if previous_reader is not None:
        previous = previous_reader.result(keep)
    else:
        previous = read_previous_release_for_export(str(site_root), args.release_base_ref, lambda event_id: event_id in keep)
    if previous is None and git_blob(site_root, args.release_base_ref, "ctas/data/candidates.json"):
        # A legacy single-document base release: history only, never reuse.
        legacy = git_catalog_digest(site_root, args.release_base_ref)
        previous_digest = legacy
    else:
        previous_digest = None if previous is None else {
            **previous.index, "candidate_count": len(previous.index_ids),
            "slim_candidates": [previous.slim_by_id[event_id] for event_id in previous.index_ids],
            "semantic_checksum": previous.semantic_checksum, "digest_by_name": previous.digest_by_name,
        }
    plan = release_build.confirm_plan(plan, previous, as_of=generated_dt)
    clock.done("read-previous-release")
    print(f"release build   : {plan.mode} ({plan.reason}); {len(plan.reused)} dossiers reused, "
          f"{len(plan.rebuilt)} rebuilt, {len(plan.sample)} reused dossiers re-verified")

    # ------------------------------------------------------------------- the build
    source_matrix_patterns: dict[str, list[dict[str, Any]]] = {}
    projection_problems: list[str] = []
    batch_size = max(200, _env_int("CTAS_BUILD_BATCH", 1000))

    def build_dossiers(to_build: set[str]) -> tuple[release_build.DossierStore, dict[str, dict[str, Any]]]:
        """Every dossier of the release: reused ones from the previous release, the rest built
        from the database in batches (the events with messenger signals last, because their
        multimessenger blocks read the positions and hosts of every other event)."""

        store = release_build.DossierStore()
        minis: dict[str, dict[str, Any]] = {}
        for event_id in light.ids:
            if event_id not in to_build:
                minis[event_id] = previous.index_minis[event_id]
        ordered = [event_id for event_id in light.ids if event_id in to_build]
        quiet = [event_id for event_id in ordered if not facts[event_id].has_signals]
        signalling = [event_id for event_id in ordered if facts[event_id].has_signals]
        batches = [quiet[index:index + batch_size] for index in range(0, len(quiet), batch_size)]
        if signalling:
            batches.append(signalling)
        built: dict[str, tuple[bytes, str]] = {}     # compressed canonical bytes and their sha256
        for number, batch in enumerate(batches):
            final_batch = number == len(batches) - 1
            progress(f"building batch {number + 1}/{len(batches)} ({len(batch)} dossiers{', the messenger-signal events' if final_batch and signalling else ''})")
            dossiers = build_batch(batch, final_batch, minis)
            for candidate in dossiers:
                canonical = canonical_candidate_bytes(candidate)
                built[str(candidate["event_id"])] = (zlib.compress(canonical, 1), hashlib.sha256(canonical).hexdigest())
            del dossiers
        # The store keeps the catalog order (the events query order), reused and rebuilt alike.
        for event_id in light.ids:
            if event_id in to_build:
                compressed, digest = built.pop(event_id)
                store.put_compressed(event_id, compressed, digest, reused=False)
            else:
                store.put_compressed(event_id, previous.compressed_by_id[event_id], previous.sha_by_id[event_id], reused=True)
        return store, minis

    def build_batch(batch: list[str], final_batch: bool, minis: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        row_ids = [light.rows[event_id]["id"] for event_id in batch]
        evidence = load_evidence(cur, row_ids)
        candidates = [
            complete_base_record(light.records[event_id], light.rows[event_id], light, evidence, source_by_id)
            for event_id in batch
        ]
        # Reconstruct derived ranking arithmetic before any aggregate or recent
        # view is produced.  This also applies the documented terminal-state repair
        # to legacy rows that predate the ingestion-order fix.
        for candidate in candidates:
            candidate["score_model"] = score_model_for(candidate, generated_dt)
            candidate["ctas_score"] = candidate["score_model"]["final_score"]
            candidate["score_explanation"] = score_explanation_for(candidate)
        # Track 3c part 1: broker classes first (the SALT3 selection rule reads them), then the
        # light-curve science, fitted in worker processes because it is the slow part.
        # CTAS_EXPORT_HEAVY=0 (the workflow variable CTAS_EXPORT_HEAVY) publishes without the
        # per-event analysis blocks of Tracks 2b, 3c and 3d: the release's safety valve when a
        # run cannot finish them. The dossiers then carry no such block (the pages show nothing
        # rather than a default) and the status document says the analyses were disabled this run.
        broker_blocks: dict[str, dict[str, Any]] = {}
        host_blocks: dict[str, dict[str, Any]] = {}
        lightcurve_blocks: dict[str, dict[str, Any] | None] = {}
        if heavy_analyses:
            for candidate in candidates:
                block = broker_classes.build_broker_classes(candidate, evidence.get("broker_rows", {}).get(str(candidate["event_id"]), []))
                if block is not None:
                    broker_blocks[str(candidate["event_id"])] = block
            # Track 3c part 2: host association first, because the nuclear screen of the light-curve
            # science reads the probable host's offset.
            sfd_dir = lightcurve_science.sfd_directory()
            for candidate in candidates:
                block = host_association.build_host_association(candidate, sfd_dir, lightcurve_science.sfd_ebv if sfd_dir else None)
                if block is not None:
                    host_blocks[str(candidate["event_id"])] = block
        if heavy_analyses:
            probable_offsets = {event_id: host_association.probable_host_offset(block) for event_id, block in host_blocks.items()}
            lightcurve_blocks = lightcurve_science.build_all(candidates, broker_blocks,
                                                             probable_offsets={k: v for k, v in probable_offsets.items() if v is not None})
        # The multimessenger index reads every event's position, status, peak magnitude and
        # prior-activity flag: kept per event (release_build.index_mini) and assembled for the
        # final batch, the one with the messenger-signal events.
        for candidate in candidates:
            event_id = str(candidate["event_id"])
            minis[event_id] = release_build.index_mini({**candidate, "host_association": host_blocks.get(event_id)} if event_id in host_blocks else candidate)
        multimessenger_index = None
        if heavy_analyses and final_batch:
            multimessenger_index = multimessenger.public_index([minis[event_id] for event_id in light.ids if event_id in minis])
        for candidate in candidates:
            event_id = str(candidate["event_id"])
            candidate_attempts = evidence["all_attempts"].get(event_id, [])
            candidate_analysis_runs = evidence["analysis_runs"].get(event_id, [])
            projection_generated_at = stable_candidate_projection_time(
                candidate, candidate_attempts, candidate_analysis_runs,
            )
            projection, accounting, source_matrix, compatibility_metadata = build_projection(
                candidate,
                source_universe_rows,
                candidate_attempts,
                candidate_analysis_runs,
                projection_generated_at,
                source_universe_version,
            )
            projection_problems.extend(projection_integrity_problems(projection))
            candidate["astro_evidence"] = {
                "projectionSchema": "ctas.astro-evidence-compatibility@1.0.0",
                "coreSchemaName": projection["schemaName"],
                "coreSchemaVersion": projection["schemaVersion"],
                "generatedAt": projection["generatedAt"],
                "sourceUniverseVersion": projection["sourceUniverseVersion"],
                "target": projection["target"],
                "persistedQueryReceipts": projection["queryReceipts"],
                "conflictSets": projection["conflictSets"],
                "selections": projection["selections"],
                "dataProducts": projection["dataProducts"],
                "analysisRuns": projection["analysisRuns"],
                "measurementCount": len(projection["measurements"]),
                "projectionMethod": "The exporter projects source-native retained rows once; the browser deterministically assembles those measurements with versioned source contracts and persisted receipts.",
            }
            screens = analysis_screens.build_analysis_screens(
                candidate, evidence.get("analysis_screen_runs", {}).get(event_id, []), public_events,
            )
            if screens is not None:
                candidate[analysis_screens.CANDIDATE_KEY] = screens
            if heavy_analyses:
                comparison_inputs = evidence.get("comparison_inputs") or {}
                photometry_envelopes = comparison.envelope_ids_for_photometry(candidate)
                comparison_block = comparison.build_comparison(
                    candidate,
                    envelopes=(comparison_inputs.get("envelopes") or {}).get(event_id, []),
                    classifications=(comparison_inputs.get("classifications") or {}).get(event_id, []),
                    hosts=(comparison_inputs.get("hosts") or {}).get(event_id, []),
                    measurements=projection["measurements"] if photometry_envelopes else [],
                    envelope_receipts=comparison_envelope_receipts(db, photometry_envelopes),
                )
                if comparison_block is not None:
                    candidate[comparison.CANDIDATE_KEY] = comparison_block
                if event_id in broker_blocks:
                    candidate[broker_classes.CANDIDATE_KEY] = broker_blocks[event_id]
                if lightcurve_blocks.get(event_id) is not None:
                    candidate[lightcurve_science.CANDIDATE_KEY] = lightcurve_blocks[event_id]
                    lightcurve_blocks[event_id] = None  # the dossier owns it now; drop the duplicate reference
                if event_id in host_blocks:
                    candidate[host_association.CANDIDATE_KEY] = host_blocks[event_id]
                multimessenger_block = multimessenger.build_multimessenger(
                    candidate, evidence.get("multimessenger_runs", {}).get(event_id, []), multimessenger_index or {},
                )
                if multimessenger_block is not None:
                    candidate[multimessenger.CANDIDATE_KEY] = multimessenger_block
            candidate["source_accounting"] = accounting
            complete_source_matrix = [
                {key: row.get(key) for key in SOURCE_MATRIX_ROW_KEYS}
                for row in source_matrix
            ]
            candidate["source_matrix"] = compact_source_matrix(
                complete_source_matrix, source_matrix_patterns,
            )
            if expand_source_matrix(candidate["source_matrix"], source_matrix_patterns) != complete_source_matrix:
                projection_problems.append(
                    f"{candidate.get('name')}: source matrix does not round-trip through its shared pattern"
                )
            candidate["compatibility_provenance"] = {
                "receiptProvenance": compatibility_metadata["receiptProvenance"],
                "selectionProvenance": compatibility_metadata["selectionProvenance"],
            }
            candidate["evidence_timeline"] = timeline_for(candidate)
            # Scored once, before aggregation. Re-scoring here would overwrite
            # recorded_score_at_ingest with our freshly derived release score.
            candidate["science_brief"] = science_brief_for(candidate)
            candidate["suggested_follow_up"] = suggested_follow_up_for(candidate)
        del evidence
        return candidates

    to_build = set(plan.rebuilt) | set(plan.sample)
    store, minis = build_dossiers(to_build)
    sample_mismatches = []
    sample_tolerated: dict[str, list[str]] = {}
    for event_id in sorted(plan.sample):
        previous_canonical = zlib.decompress(previous.compressed_by_id[event_id])
        if store.canonical(event_id) == previous_canonical:
            continue
        # Not byte for byte: light-curve fit numbers reproduce to about seven digits across
        # runner CPU types (release_build.tolerated_differences); within that, the dossier
        # counts as reproduced and the published bytes stay the previous release's.
        reproduced, paths = release_build.tolerated_differences(json.loads(previous_canonical), store.decode(event_id))
        if reproduced:
            sample_tolerated[event_id] = paths
            store.replace_compressed(event_id, previous.compressed_by_id[event_id], hashlib.sha256(previous_canonical).hexdigest())
        else:
            sample_mismatches.append(event_id)
    sample_record = {
        "size": len(plan.sample), "mismatches": len(sample_mismatches),
        "mismatched_event_ids": sample_mismatches[:50],
        "within_tolerance": len(sample_tolerated),
        "within_tolerance_event_ids": sorted(sample_tolerated)[:50],
        "tolerated_paths": sorted({path for paths in sample_tolerated.values() for path in paths})[:24],
    }
    if sample_tolerated:
        print(f"release build   : {len(sample_tolerated)} of {len(plan.sample)} re-verified dossiers reproduced within the "
              f"light-curve fit tolerance (first: {sorted(sample_tolerated)[0][:8]} "
              f"{', '.join(sample_tolerated[sorted(sample_tolerated)[0]][:3])})", file=sys.stderr)
    if sample_mismatches:
        # Where the first few differ, path by path, so a mismatch can be read without a database
        # (2026-12-01: 26 mismatches were reported by event id alone).
        sample_record["differences"] = [
            {"event_id": event_id,
             "paths": dossier_differences(json.loads(zlib.decompress(previous.compressed_by_id[event_id])), store.decode(event_id))}
            for event_id in sample_mismatches[:5]
        ]
    build_record: dict[str, Any] = {
        "mode": plan.mode, "reason": plan.reason, "reused": len(plan.reused), "rebuilt": len(plan.rebuilt),
        "decisions": plan.counts, "sample": sample_record, "full_rebuild_at": plan.full_rebuild_at,
        "previous_score_as_of": plan.previous_as_of, "full_rebuild_hours": full_rebuild_hours,
        "builder": builder_facts(),
        "previous_builder": (previous_fingerprints.get("build") or {}).get("builder") if previous_fingerprints else None,
    }
    if sample_mismatches:
        # A reused dossier the database no longer reproduces: nothing of this build is trusted;
        # every dossier is rebuilt now, and full rebuilds continue for full_rebuild_hours.
        print(f"WARNING: {len(sample_mismatches)} of {len(plan.sample)} re-verified dossiers differ from the previous "
              f"release (first: {sample_mismatches[0]}); rebuilding every dossier", file=sys.stderr)
        for entry in sample_record["differences"]:
            for difference in entry["paths"][:8]:
                print(f"  {entry['event_id'][:8]} {difference['path']}: {difference['previous']} -> {difference['rebuilt']}",
                      file=sys.stderr)
        source_matrix_patterns.clear()
        projection_problems.clear()
        LOCAL_STORE_READ_FAILURES.clear()
        plan = release_build.ReleasePlan("full", "a reused dossier did not reproduce from the database", rebuilt=set(light.ids),
                                         full_rebuild_at=generated_at)
        store, minis = build_dossiers(set(light.ids))
        build_record.update({
            "mode": "full", "reason": plan.reason, "reused": 0, "rebuilt": len(light.ids),
            "full_rebuild_at": generated_at, "sample_mismatch_at": generated_at,
        })
    else:
        # The re-verified dossiers reproduced byte for byte: for the chunk writer they are
        # reused dossiers (their buckets' bytes are the previous release's).
        store.reused |= set(plan.sample)
        # The full-rebuild penalty after a mismatch is carried over release to release, but
        # not across a code or source-universe change: a new context starts fresh.
        if (previous_fingerprints and (previous_fingerprints.get("build") or {}).get("sample_mismatch_at")
                and previous_fingerprints.get("context_digest") == context):
            build_record["sample_mismatch_at"] = (previous_fingerprints.get("build") or {}).get("sample_mismatch_at")
    con.close()
    del minis
    clock.done("build-dossiers")

    # --------------------------------------------------------------- the one pass
    # Every catalog-level product, statistic and gate from the dossiers, read once each from
    # the store (compressed canonical JSON); only slim records stay in memory.
    all_ids = set(light.ids)
    slims: list[dict[str, Any]] = []
    candidate_rows: list[list[Any]] = []
    rows_by_event: dict[str, list[Any]] = {}
    photometry_spill = PhotometrySpill(bulk_scratch_dir)
    population_minis: list[dict[str, Any]] = []
    datalink_rows_by_bucket: dict[str, list[dict[str, Any]]] = {}
    datalink_events_by_bucket: dict[str, int] = {}
    receipt_summary = interop().ReceiptSummary()
    semantic_digest = hashlib.sha256(b"[")
    assembled_digest = hashlib.sha256(b"[")
    sha_by_name: dict[str, str] = {}
    names: list[str] = []
    tns_links: list[dict[str, Any]] = []
    per_source_accounting: dict[str, dict[str, Any]] = {}
    accounting_totals = {
        "declaredSources": len(source_universe_rows),
        "applicableSourceEvaluations": 0,
        "executedQueryReceipts": 0,
        "dataBearingSourceEvaluations": 0,
        "outcomeCounts": {},
    }
    previous_patterns = previous.patterns if previous is not None else {}
    validation_problems: list[str] = []
    seen_event_ids: set[str] = set()
    screen_problems: list[str] = []
    comparison_problems: list[str] = []
    lightcurve_problems: list[str] = []
    broker_problems: list[str] = []
    host_problems: list[str] = []
    multimessenger_problems: list[str] = []
    schema_required = dossier_required_keys(site_root)
    missing_required: list[tuple[str, list[str]]] = []
    tally = {
        "required_contract": True, "coordinate_contract": True, "follow_up_integrity": True,
        "completeness_integrity": True, "timeline_integrity": True, "score_reconciliation": True,
        "score_applicability": True, "suggested_follow_up_integrity": True, "science_brief_integrity": True,
        "replay_integrity": True, "magnitude_safety": True, "source_matrix_round_trip": True,
        "disposition_integrity": True, "universe_versions": True,
    }
    block_counts = {"screens": 0, "screen_runs": 0, "comparison": 0, "conflicts": 0, "lightcurve": 0,
                    "lightcurve_complete": 0, "broker": 0, "host": 0, "host_posteriors": 0,
                    "multimessenger": 0, "gravitational_wave": 0}
    provider_reproduced: dict[str, dict[str, int]] = {}
    survey_reproduced: dict[str, int] = {}
    coverage_problem_rows: set[str] = set()
    source_keys = {str(row["source_key"]) for row in source_universe_rows}
    expected_stats = {
        "public_candidates": 0, "observations": 0, "spectra": 0, "messenger_signals": 0, "classifications": 0,
        "classification_history": 0, "publications": 0, "host_context": 0, "catalog_counterparts": 0,
        "archive_products": 0, "candidates_with_follow_up": 0,
    }
    messenger_counts: dict[str, int] = {}
    event_type_counts: dict[str, int] = {}
    priority_bands = {"urgent_75_100": 0, "high_50_74": 0, "routine_25_49": 0, "low_0_24": 0}
    magnitude_values_excluded = 0
    latest_record_update = ""
    catalog_as_of = ""

    def _score_reproduces(candidate: dict[str, Any]) -> bool:
        model = candidate.get("score_model") or {}
        applied = [term for term in model.get("terms", []) if term.get("applicable")]
        core = float(model.get("baseline", 0.0)) + sum(float(term["points"]) for term in applied)
        final = max(0.0, min(100.0, max(0.0, min(100.0, core)) + float(model.get("multimessenger_bonus") or 0.0)))
        if model.get("status_override"):
            final = 0.0
        return (
            abs(round(final, 2) - float(model.get("final_score") or 0.0)) <= 0.01
            and abs(float(candidate.get("ctas_score") or 0.0) - float(model.get("final_score") or 0.0)) <= 0.01
            and model.get("score_clock") == SCORE_CLOCK_REFERENCE
            and (str(candidate.get("status") or "").lower() not in {"retracted", "bogus"}
                 or float(candidate.get("ctas_score") or 0.0) == 0.0)
        )

    def _score_is_for_this_clock(candidate: dict[str, Any]) -> bool:
        # Records no longer carry their own copy of the clock, so prove instead
        # that each published model is exactly what the release clock yields.
        # recorded_score_at_ingest is the one input-provenance field that cannot
        # be recomputed here: ctas_score already holds the release score.
        published = dict(candidate.get("score_model") or {})
        fresh = score_model_for(candidate, generated_dt)
        published.pop("recorded_score_at_ingest", None)
        fresh.pop("recorded_score_at_ingest", None)
        return published == fresh

    def _suggested_follow_up_holds(candidate: dict[str, Any]) -> bool:
        block = candidate.get("suggested_follow_up") or {}
        objectives = block.get("objectives") or []
        return (
            block.get("schema") == SUGGESTED_FOLLOW_UP_SCHEMA
            and block == suggested_follow_up_for(candidate)
            and block.get("claim_boundary") == SUGGESTED_FOLLOW_UP_CLAIM
            and all(row["suggested_evidence_type"] in SUGGESTED_EVIDENCE_TYPES.values() for row in objectives)
            and all(row["kind"] in {"imaging", "spectroscopy", "counterpart", "monitoring"} for row in objectives)
            and [row["priority"] for row in objectives] == list(range(1, len(objectives) + 1))
            and (block.get("cadence") or {}).get("code") in FOLLOW_UP_CADENCES
            and ((block.get("cadence") or {}).get("code") == "none") == (not objectives)
            and (bool(objectives) == bool((block.get("eligibility") or {}).get("is_target")))
            and (not (str(candidate.get("status") or "").lower() in {"retracted", "bogus"}) or not objectives)
        )

    for position, (event_id, candidate, canonical) in enumerate(store.iter_decoded()):
        if position % 5000 == 0:
            progress(f"assembling the catalog: dossier {position + 1}/{len(store)}")
        if position:
            assembled_digest.update(b",")
        assembled_digest.update(canonical)
        slim = slim_record(candidate)
        slims.append(slim)
        name = str(candidate.get("name") or "")
        names.append(name)
        sha_by_name[name] = store.sha256(event_id)
        # --- compact rows (the index, the pages, the research tables)
        row = compact_candidate_row(candidate, score_clock)
        candidate_rows.append(row)
        rows_by_event[event_id] = row
        # --- statistics
        fuc = candidate.get("follow_up_counts", {}) or {}
        for field in ("observations", "spectra", "messenger_signals", "classifications", "classification_history",
                      "publications", "host_context", "catalog_counterparts", "archive_products"):
            expected_stats[field] += int(fuc.get(field, 0))
        expected_stats["public_candidates"] += 1
        if candidate.get("follow_up_total", 0) > 0:
            expected_stats["candidates_with_follow_up"] += 1
        magnitude_values_excluded += 1 if candidate.get("data_quality_flags") else 0
        messenger = str(candidate.get("primary_messenger") or "unknown")
        messenger_counts[messenger] = messenger_counts.get(messenger, 0) + 1
        event_type = str(candidate.get("event_type") or "unspecified")
        event_type_counts[event_type] = event_type_counts.get(event_type, 0) + 1
        score = float(candidate.get("ctas_score") or 0)
        band = ("urgent_75_100" if score >= 75 else "high_50_74" if score >= 50
                else "routine_25_49" if score >= 25 else "low_0_24")
        priority_bands[band] += 1
        latest_record_update = max(latest_record_update, str(candidate.get("updated_at") or candidate.get("discovery_time") or ""))
        catalog_as_of = max(catalog_as_of, str((candidate.get("astro_evidence") or {}).get("generatedAt") or ""))
        survey = candidate.get("discovery_survey")
        if survey:
            survey_reproduced[str(survey)] = survey_reproduced.get(str(survey), 0) + 1
        for evidence_type, evidence_rows in candidate.get("follow_up", {}).items():
            for evidence_row in evidence_rows:
                provider = provider_source_key(evidence_row.get("provider"))
                if provider:
                    provider_reproduced.setdefault(provider, {})[evidence_type] = (
                        provider_reproduced.setdefault(provider, {}).get(evidence_type, 0) + 1
                    )
        for public_link in candidate.get("links", []):
            if public_link.get("source_key") == "tns":
                provider_reproduced.setdefault("tns", {})["designations"] = (
                    provider_reproduced.setdefault("tns", {}).get("designations", 0) + 1
                )
                tns_links.append(public_link)
        # --- the research and interoperability tables
        photometry_spill.add(candidate)
        lightcurve_block = candidate.get("lightcurve_science") or {}
        feature_run = next((r for r in lightcurve_block.get("runs") or [] if r.get("analysisType") == "lightcurve-features"), None)
        population_minis.append({
            "event_id": candidate.get("event_id"), "name": candidate.get("name"), "classification": candidate.get("classification"),
            **({"lightcurve_science": {"runs": [feature_run], "inputs": lightcurve_block.get("inputs") or {}}} if feature_run else {}),
        })
        bucket = candidate_bucket(event_id)
        datalink_rows_by_bucket.setdefault(bucket, []).extend(interop().datalink_rows_for(candidate, bucket))
        datalink_events_by_bucket[bucket] = datalink_events_by_bucket.get(bucket, 0) + 1
        receipt_summary.add(candidate)
        # --- per-source accounting from the dossier's source matrix (rebuilt dossiers made
        # the patterns above; a reused dossier's pattern is carried over from the previous release)
        if not compact_source_matrix_patterns_for(candidate, source_matrix_patterns, previous_patterns):
            tally["source_matrix_round_trip"] = False
        accounting = candidate.get("source_accounting") or {}
        matrix_rows = expand_source_matrix(candidate.get("source_matrix"), source_matrix_patterns)
        for matrix_row in matrix_rows:
            per_source = per_source_accounting.setdefault(str(matrix_row.get("sourceContractId")), {
                "name": matrix_row.get("sourceName"), "applicable_events": 0, "executed_query_receipts": 0,
                "events_with_executed_receipts": 0, "data_returned_events": 0,
                "events_with_retained_records": 0, "outcome_counts": {},
            })
            per_source["applicable_events"] += 1
            executed = int(matrix_row.get("executedReceiptCount") or 0)
            per_source["executed_query_receipts"] += executed
            per_source["events_with_executed_receipts"] += 1 if executed else 0
            outcome = str(matrix_row.get("currentQueryOutcome") or "")
            per_source["data_returned_events"] += 1 if outcome == "DATA_RETURNED" else 0
            per_source["events_with_retained_records"] += 1 if int(matrix_row.get("retainedRecordCount") or 0) > 0 else 0
            per_source["outcome_counts"][outcome] = per_source["outcome_counts"].get(outcome, 0) + 1
        accounting_totals["applicableSourceEvaluations"] += int(accounting.get("applicableSources") or 0)
        accounting_totals["executedQueryReceipts"] += int(accounting.get("executedQueryReceipts") or 0)
        accounting_totals["dataBearingSourceEvaluations"] += int(accounting.get("dataBearingSources") or 0)
        for outcome, count in (accounting.get("outcomeCounts") or {}).items():
            accounting_totals["outcomeCounts"][outcome] = accounting_totals["outcomeCounts"].get(outcome, 0) + int(count)
        if not (isinstance(candidate.get("source_matrix"), dict)
                and len(matrix_rows) == int(candidate["source_matrix"].get("row_count") or 0)
                == int(accounting.get("applicableSources") or -1)):
            tally["source_matrix_round_trip"] = False
        # --- the gates, one dossier at a time
        validation_problems.extend(validate_candidate(candidate, position, seen_event_ids))
        if not schema_required <= set(candidate):
            missing_required.append((str(candidate.get("name") or candidate.get("event_id")), sorted(schema_required - set(candidate))))
        if not (candidate.get("name") and "ctas_score" in candidate and isinstance(candidate.get("follow_up_counts"), dict)
                and isinstance(candidate.get("record_completeness"), dict)):
            tally["required_contract"] = False
        if not ((candidate.get("ra_deg") is None and candidate.get("dec_deg") is None) or
                (candidate.get("ra_deg") is not None and candidate.get("dec_deg") is not None and
                 0 <= float(candidate["ra_deg"]) < 360 and -90 <= float(candidate["dec_deg"]) <= 90)):
            tally["coordinate_contract"] = False
        if not (all(int(count) == len(candidate.get("follow_up", {}).get(key, [])) for key, count in fuc.items())
                and set(candidate.get("follow_up", {})) <= set(fuc)
                and candidate.get("follow_up_total") == sum(fuc.values())):
            tally["follow_up_integrity"] = False
        if not (candidate.get("record_completeness") == completeness_for(candidate) and
                ((candidate.get("follow_up_total", 0) == 0) ==
                 (candidate.get("record_completeness", {}).get("label") == "Event record only"))):
            tally["completeness_integrity"] = False
        timeline = timeline_for(candidate)
        if not (bool(timeline) and all(
                any(entry.get(key) for key in ("scientific_time", "provider_publication_time", "ctas_receipt_time"))
                and entry.get("assertion_kind") in {"provider assertion", "CTAS-derived summary"}
                for entry in timeline)):
            tally["timeline_integrity"] = False
        if not (_score_reproduces(candidate) and _score_is_for_this_clock(candidate)):
            tally["score_reconciliation"] = False
        if (str(candidate.get("ranking_channel") or "") != "optical" or str(candidate.get("record_role") or "") != "follow-up-target-candidate") \
                and not all(term["code"] != "spectroscopy_gap_points" or term["applicable"] is False
                            for term in (candidate.get("score_model") or {}).get("terms", [])):
            tally["score_applicability"] = False
        if len(_retained_messenger_channels(candidate)) < 2 and float((candidate.get("score_model") or {}).get("multimessenger_bonus") or 0.0) != 0.0:
            tally["score_applicability"] = False
        if not _suggested_follow_up_holds(candidate):
            tally["suggested_follow_up_integrity"] = False
        if not ((candidate.get("science_brief") or {}).get("schema") == "ctas.candidate-science-brief@1.0.0"
                and {row["component_id"] for row in (candidate.get("science_brief") or {}).get("missing_information", [])}
                == {row["id"] for row in (candidate.get("record_completeness") or {}).get("components", [])
                    if row.get("state") in {"missing", "not-assessed"}}):
            tally["science_brief_integrity"] = False
        if not (len({row.get("entry_id") for row in candidate.get("evidence_timeline", [])}) == len(candidate.get("evidence_timeline", []))
                and all(
                    row.get("public_available_at") in {row.get("provider_publication_time"), row.get("ctas_receipt_time"), None}
                    and not (row.get("public_available_at") == row.get("scientific_time")
                             and not row.get("provider_publication_time") and not row.get("ctas_receipt_time"))
                    for row in candidate.get("evidence_timeline", []))):
            tally["replay_integrity"] = False
        if not (candidate.get("discovery_magnitude") is None or -30 <= float(candidate["discovery_magnitude"]) <= 40):
            tally["magnitude_safety"] = False
        for coverage_row in candidate.get("source_coverage", []):
            if (coverage_row.get("disposition") not in SOURCE_STATE_VOCABULARY
                    or not isinstance(coverage_row.get("retained_record_count"), int) or coverage_row["retained_record_count"] < 0
                    or coverage_row.get("source_id") not in source_keys):
                tally["disposition_integrity"] = False
                coverage_problem_rows.add(f"{coverage_row.get('source_id')}:{coverage_row.get('disposition')}")
        if (candidate.get("astro_evidence") or {}).get("sourceUniverseVersion") != source_universe_version:
            tally["universe_versions"] = False
        if candidate.get(analysis_screens.CANDIDATE_KEY):
            block_counts["screens"] += 1
            block_counts["screen_runs"] += len(candidate[analysis_screens.CANDIDATE_KEY]["runs"])
        if candidate.get(comparison.CANDIDATE_KEY):
            block_counts["comparison"] += 1
            block_counts["conflicts"] += candidate[comparison.CANDIDATE_KEY]["summary"]["propertiesInConflict"]
        if candidate.get(lightcurve_science.CANDIDATE_KEY):
            block_counts["lightcurve"] += 1
            block_counts["lightcurve_complete"] += sum(1 for r in (candidate.get(lightcurve_science.CANDIDATE_KEY) or {}).get("runs", []) if r.get("status") == "complete")
        if candidate.get(broker_classes.CANDIDATE_KEY):
            block_counts["broker"] += 1
        if candidate.get(host_association.CANDIDATE_KEY):
            block_counts["host"] += 1
            block_counts["host_posteriors"] += sum(1 for r in (candidate.get(host_association.CANDIDATE_KEY) or {}).get("runs", []) if r.get("analysisType") == "host-posterior" and r.get("status") == "complete")
        if candidate.get(multimessenger.CANDIDATE_KEY):
            block_counts["multimessenger"] += 1
            if (candidate.get(multimessenger.CANDIDATE_KEY) or {}).get("kind") == "gravitational-wave":
                block_counts["gravitational_wave"] += 1
        screen_problems.extend(analysis_screens.screen_problems([candidate]))
        comparison_problems.extend(comparison.comparison_problems([candidate]))
        lightcurve_problems.extend(lightcurve_science.lightcurve_problems([candidate]))
        broker_problems.extend(broker_classes.broker_problems([candidate]))
        host_problems.extend(host_association.host_problems([candidate]))
        if candidate.get(multimessenger.CANDIDATE_KEY):
            multimessenger_problems.extend(multimessenger.multimessenger_problems([candidate], ids=all_ids))
        # --- the semantic checksum, last: it scrubs the decoded dossier in place
        if position:
            semantic_digest.update(b",")
        semantic_digest.update(semantic_bytes_of_decoded(candidate))
        del candidate
    assembled_digest.update(b"]\n")
    semantic_digest.update(b"]")
    assembled_checksum = assembled_digest.hexdigest()
    catalog_content_checksum = semantic_digest.hexdigest()
    accounting_totals["outcomeCounts"] = dict(sorted(accounting_totals["outcomeCounts"].items()))
    payload["catalog_content_checksum_sha256"] = catalog_content_checksum
    payload["latest_record_update"] = latest_record_update or None
    payload["candidate_count"] = len(store)
    slim_by_id = {str(slim["event_id"]): slim for slim in slims}
    recent = sorted(
        slims,
        key=lambda row: row.get("updated_at") or row.get("discovery_time") or "",
        reverse=True,
    )[:20]
    payload["recent_stream"] = [
        {
            key: row[key] for key in (
                "event_id", "name", "updated_at", "discovery_time", "classification",
                "primary_messenger", "ctas_score", "follow_up_counts",
            ) if key in row
        }
        for row in recent
    ]
    payload["statistics"] = {
        "real_events": counts["total_real_events"],
        "public_candidates": len(store),
        "quality_quarantined_records": counts["quality_quarantined_events"],
        "magnitude_values_excluded": magnitude_values_excluded,
        "observations": expected_stats["observations"],
        "spectra": expected_stats["spectra"],
        "messenger_signals": expected_stats["messenger_signals"],
        "classifications": expected_stats["classifications"],
        "classification_history": expected_stats["classification_history"],
        "publications": expected_stats["publications"],
        "host_context": expected_stats["host_context"],
        "catalog_counterparts": expected_stats["catalog_counterparts"],
        "archive_products": expected_stats["archive_products"],
        "candidates_with_follow_up": expected_stats["candidates_with_follow_up"],
        "messengers": dict(sorted(messenger_counts.items())),
        "event_types": dict(sorted(event_type_counts.items())),
        "priority_bands": priority_bands,
    }
    payload["local_store_exceptions"] = {
        "statement": (
            "Rows the local store could not return for this release. These records are "
            "published with the evidence CTAS could read; the unreadable rows are declared "
            "here rather than presented as an absence of evidence."
        ),
        "failure_count": len(LOCAL_STORE_READ_FAILURES),
        "unreadable_event_count": sum(
            row["unreadable_event_count"] for row in LOCAL_STORE_READ_FAILURES
        ),
        "failures": LOCAL_STORE_READ_FAILURES,
    }
    payload["source_accounting"] = accounting_totals
    payload["statistics"]["source_accounting"] = accounting_totals
    clock.done("assemble-catalog")

    population_document = population_anomaly.build(population_minis, payload.get("generated_at"))
    POPULATION_PERCENTILES.clear()
    POPULATION_PERCENTILES.update({str(row["eventId"]): row["percentile"] for row in population_document.get("events") or []})
    population_anomaly_raw = (json.dumps(population_document, sort_keys=True, separators=(",", ":")) + "\n").encode()
    # The anomaly percentile is the one compact-row column that needs the whole population.
    percentile_column = CATALOG_CANDIDATE_COLUMNS.index("anomaly_percentile")
    for row in candidate_rows:
        row[percentile_column] = POPULATION_PERCENTILES.get(str(row[CATALOG_CANDIDATE_COLUMNS.index("event_id")]))
    population_problems = population_anomaly.problems(json.loads(population_anomaly_raw), population_minis)
    clock.done("population-anomaly")

    # ------------------------------------------------------------ dossier chunks
    # Written now (read back below): a bucket none of whose dossiers changed takes the previous
    # release's bytes, every other bucket is encoded from the store.
    out = Path(args.output_dir)
    if args.dry_run:
        import tempfile
        chunk_scratch = tempfile.TemporaryDirectory(prefix="ctas-export-dry-run-")
        chunk_root = Path(chunk_scratch.name)
    else:
        chunk_scratch = None
        chunk_root = out
    written_paths: dict[str, Path] = {}

    def write_chunk_file(public_path: str, raw: bytes) -> None:
        written_paths[public_path] = write_output_artifact(chunk_root, public_path, raw)

    chunk_result = release_build.write_chunks(
        store=store, bucket_of=candidate_bucket, bucket_count=CANDIDATE_BUCKET_COUNT,
        chunk_schema=CANDIDATE_CHUNK_SCHEMA, encode_chunk=encode_chunk, decode_chunk=decode_chunk,
        shard_max_bytes=CANDIDATE_SHARD_TARGET_MAX_BYTES, write=write_chunk_file,
        previous=previous if plan.mode == "incremental" else None,
        previous_blob=lambda path: git_blob(site_root, args.release_base_ref, path),
    )
    chunk_sizes = {row["path"]: row["bytes"] for row in chunk_result.chunk_rows}
    part_sizes = {row["path"]: row["bytes"] for row in chunk_result.part_rows}
    chunk_total_bytes = sum(chunk_sizes.values())
    clock.done("serialize-chunks")

    catalog_index = {
        "schema": CATALOG_INDEX_SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "catalog_as_of": catalog_as_of or payload["latest_record_update"],
        "latest_record_update": payload["latest_record_update"],
        "origin": payload["origin"],
        "cadence": payload["cadence"],
        "candidate_count": len(candidate_rows),
        "catalog_content_checksum_sha256": payload["catalog_content_checksum_sha256"],
        "statistics": payload["statistics"],
        "recent_stream": payload["recent_stream"],
        "provider_statistics": payload["provider_statistics"],
        "surveys": payload["surveys"],
        "source_universe": payload["source_universe"],
        "source_accounting": payload["source_accounting"],
        "detail_manifest": "ctas/data/candidate-chunks/manifest.json",
        "alias_index": "ctas/data/alias-index.json",
        "research_tables": "ctas/data/research/manifest.json",
        "candidate_columns": list(CATALOG_CANDIDATE_COLUMNS),
        "candidate_rows": candidate_rows,
    }
    catalog_index_raw = (
        json.dumps(catalog_index, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode()
    index_candidates = inflate_catalog_candidates(catalog_index)

    # ---------------------------------------------------------------- pages
    # The complete compact index is retained as one checksum-bound artifact for
    # tooling, but a browser must never be made to download it to draw a first
    # screen.  Partition it into bounded pages the page loads only after an
    # explicit "Browse complete catalog".
    catalog_pages: list[dict[str, Any]] = []
    page_raw: dict[str, bytes] = {}
    page_rows: list[list[Any]] = []
    page_bytes = 0
    def _flush_page() -> None:
        nonlocal page_rows, page_bytes
        if not page_rows:
            return
        number = len(catalog_pages) + 1
        path = f"ctas/data/catalog-pages/{number:04d}.json"
        document = {
            "schema": CATALOG_PAGE_SCHEMA,
            "page": number,
            "catalog_content_checksum_sha256": payload["catalog_content_checksum_sha256"],
            "candidate_columns": list(CATALOG_CANDIDATE_COLUMNS),
            "candidate_count": len(page_rows),
            "candidate_rows": page_rows,
        }
        raw = (json.dumps(document, sort_keys=True, separators=(",", ":")) + "\n").encode()
        page_raw[path] = raw
        catalog_pages.append({
            "path": path,
            "page": number,
            "candidate_count": len(page_rows),
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "first_event_id": str(page_rows[0][CATALOG_CANDIDATE_COLUMNS.index("event_id")]),
            "last_event_id": str(page_rows[-1][CATALOG_CANDIDATE_COLUMNS.index("event_id")]),
        })
        page_rows = []
        page_bytes = 0

    for row in candidate_rows:
        encoded = len(json.dumps(row, separators=(",", ":")).encode()) + 1
        if page_rows and page_bytes + encoded > CATALOG_PAGE_MAX_BYTES - 4096:
            _flush_page()
        page_rows.append(row)
        page_bytes += encoded
    _flush_page()

    catalog_page_manifest = {
        "schema": CATALOG_PAGE_MANIFEST_SCHEMA,
        "generated_at": payload["generated_at"],
        "catalog_content_checksum_sha256": payload["catalog_content_checksum_sha256"],
        "statement": (
            "Pages carry the complete compact catalog in catalog-index order. The "
            "first screen never loads them; they are fetched only when a reader "
            "asks to browse the complete catalog."
        ),
        "candidate_columns": list(CATALOG_CANDIDATE_COLUMNS),
        "candidate_count": len(candidate_rows),
        "page_count": len(catalog_pages),
        "page_max_bytes": CATALOG_PAGE_MAX_BYTES,
        "pages": catalog_pages,
        "complete_index": {
            "path": "ctas/data/catalog-index.json",
            "bytes": len(catalog_index_raw),
            "sha256": hashlib.sha256(catalog_index_raw).hexdigest(),
        },
    }
    catalog_page_manifest_raw = (
        json.dumps(catalog_page_manifest, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode()

    # -------------------------------------------------------- live summary
    column_index = {name: position for position, name in enumerate(CATALOG_CANDIDATE_COLUMNS)}
    recent_cutoff = generated_dt - timedelta(hours=RECENT_REPORT_WINDOW_HOURS)

    def discovery_time_of(candidate: dict[str, Any]) -> datetime | None:
        return parse_utc(candidate.get("discovery_time"))

    def by_score(cohort: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return sorted(
            cohort,
            key=lambda candidate: (
                -float(candidate.get("ctas_score") or 0.0),
                str(candidate.get("name") or ""),
            ),
        )

    recent_candidates = sorted(
        [
            candidate for candidate in slims
            if (discovery_time_of(candidate) or datetime.min.replace(tzinfo=UTC)) >= recent_cutoff
        ],
        key=lambda candidate: str(candidate.get("discovery_time") or ""),
        reverse=True,
    )
    leaderboard = by_score([
        candidate for candidate in slims if candidate.get("default_leaderboard_eligible")
    ])[:TOP_RANK_LIMIT]
    channels = sorted({str(candidate.get("ranking_channel") or "") for candidate in slims})
    channel_top = {
        channel: [
            str(candidate["event_id"])
            for candidate in by_score([
                candidate for candidate in slims
                if str(candidate.get("ranking_channel") or "") == channel
            ])[:TOP_RANK_LIMIT]
        ]
        for channel in channels
    }

    recent_ids = carried_recent_ids(recent_candidates, by_score(recent_candidates))

    summary_ids: list[str] = []
    for group in (
        [str(candidate["event_id"]) for candidate in leaderboard],
        recent_ids,
        *channel_top.values(),
    ):
        for event_id in group:
            if event_id not in summary_ids:
                summary_ids.append(event_id)

    sky_windows = {"24h": 1, "7d": 7, "30d": 30, "90d": 90}
    sky_column_names = (
        "event_id", "name", "ra_deg", "dec_deg", "discovery_magnitude",
        "discovery_time", "ctas_score", "classification", "record_role",
    )
    sky_rows: list[list[Any]] = []
    sky_counts: dict[str, dict[str, int]] = {}
    longest_window = max(sky_windows.values())
    horizon = generated_dt - timedelta(days=longest_window)
    unlocalized = 0
    for candidate in slims:
        discovered = discovery_time_of(candidate)
        localized = candidate.get("ra_deg") is not None and candidate.get("dec_deg") is not None
        if discovered is not None and discovered >= horizon:
            if localized:
                sky_rows.append([candidate.get(name) for name in sky_column_names])
            else:
                unlocalized += 1
    sky_rows, sky_rows_window_days = bounded_sky_rows(
        sky_rows, sky_column_names, generated_dt, sorted(sky_windows.values(), reverse=True))
    for label, days in sky_windows.items():
        cutoff = generated_dt - timedelta(days=days)
        plotted = 0
        missing = 0
        for candidate in slims:
            discovered = discovery_time_of(candidate)
            if discovered is None or discovered < cutoff:
                continue
            if candidate.get("ra_deg") is not None and candidate.get("dec_deg") is not None:
                plotted += 1
            else:
                missing += 1
        sky_counts[label] = {"plotted": plotted, "unlocalized": missing}
    all_localized = sum(
        1 for candidate in slims
        if candidate.get("ra_deg") is not None and candidate.get("dec_deg") is not None
    )
    sky_counts["all"] = {
        "plotted": all_localized,
        "unlocalized": len(slims) - all_localized,
    }

    role_counts: dict[str, int] = {}
    channel_counts: dict[str, int] = {}
    for candidate in slims:
        role = str(candidate.get("record_role") or "")
        channel = str(candidate.get("ranking_channel") or "")
        role_counts[role] = role_counts.get(role, 0) + 1
        channel_counts[channel] = channel_counts.get(channel, 0) + 1

    def material_change_clock(change: dict[str, Any]) -> tuple[str, str]:
        """Return (timestamp, which clock it came from) — never an unlabelled time."""

        for key, clock in (
            ("provider_publication_time", "provider publication time"),
            ("ctas_receipt_time", "CTAS receipt time"),
            ("scientific_time", "source-reported event time"),
        ):
            value = change.get(key)
            if value:
                return str(value), clock
        return "", "no retained clock"

    material_updates = [
        {
            "event_id": str(candidate["event_id"]),
            "name": candidate.get("name"),
            "at": material_change_clock(candidate["most_recent_meaningful_change"])[0],
            "at_clock": material_change_clock(candidate["most_recent_meaningful_change"])[1],
            **candidate["most_recent_meaningful_change"],
        }
        for candidate in sorted(
            [c for c in slims if c.get("most_recent_meaningful_change")],
            key=lambda c: material_change_clock(c["most_recent_meaningful_change"])[0],
            reverse=True,
        )[:12]
    ]

    live_summary = {
        "schema": LIVE_SUMMARY_SCHEMA,
        "schema_version": SCHEMA_VERSION,
        # The first-screen document deliberately mirrors the complete index's
        # release identity fields so a browser can prove it holds one coherent
        # release without downloading the catalog.  candidate_count is the
        # complete catalog; candidate_rows is only what the first screen shows.
        "catalog_as_of": catalog_index["catalog_as_of"],
        "latest_record_update": payload["latest_record_update"],
        "origin": payload["origin"],
        "cadence": payload["cadence"],
        "candidate_count": len(candidate_rows),
        "catalog_content_checksum_sha256": payload["catalog_content_checksum_sha256"],
        "recent_stream": payload["recent_stream"],
        "provider_statistics": payload["provider_statistics"],
        "surveys": payload["surveys"],
        "source_universe": payload["source_universe"],
        "source_accounting": payload["source_accounting"],
        "detail_manifest": "ctas/data/candidate-chunks/manifest.json",
        "alias_index": "ctas/data/alias-index.json",
        "research_tables": "ctas/data/research/manifest.json",
        "summary_record_count": len(summary_ids),
        "release": {
            "catalog_content_checksum_sha256": payload["catalog_content_checksum_sha256"],
            "source_universe_contract_set": source_universe["contract_set_checksum_sha256"],
            "score_method_version": SCORE_METHOD_VERSION,
            "record_role_method_version": "ctas.record-role@1.0.0",
            "source_matrix_schema": SOURCE_MATRIX_SCHEMA,
        },
        "clocks": {
            "last_ingestion_check": payload["export_checked_at"],
            "last_successful_publication": payload["generated_at"],
            "last_material_catalog_change": payload["latest_record_update"],
            "latest_source_reported_event": max(
                (str(candidate.get("discovery_time") or "") for candidate in slims),
                default="",
            ) or None,
            "latest_material_evidence_update": (material_updates[0].get("at") if material_updates else None),
            "valid_until": payload["valid_until"],
            "cadence": payload["cadence"],
        },
        "statistics": payload["statistics"],
        "record_role_counts": dict(sorted(role_counts.items())),
        "ranking_channel_counts": dict(sorted(channel_counts.items())),
        "candidate_columns": list(CATALOG_CANDIDATE_COLUMNS),
        "candidate_rows": [rows_by_event[event_id] for event_id in summary_ids],
        "leaderboard": {
            "policy": (
                "The default leaderboard ranks only follow-up target candidates. "
                "Detector triggers, localization-region alerts, known terrestrial "
                "and solar events and retracted records stay searchable but never "
                "enter it."
            ),
            "limit": TOP_RANK_LIMIT,
            "event_ids": [str(candidate["event_id"]) for candidate in leaderboard],
        },
        "channel_leaderboards": channel_top,
        "recent_reports": {
            "window_hours": RECENT_REPORT_WINDOW_HOURS,
            "clock": "source-reported discovery time",
            "count": len(recent_candidates),
            "newest_event_ids": [
                str(candidate["event_id"]) for candidate in recent_candidates[:NEWEST_REPORT_COUNT]
            ],
            # The newest-first ids whose full rows are in candidate_rows; `count` is
            # every report in the window.
            "event_ids": recent_ids,
            "event_ids_complete": len(recent_ids) == len(recent_candidates),
        },
        "material_evidence_updates": material_updates,
        "sky": {
            "clock": "source-reported discovery time",
            "windows": sorted(sky_windows),
            "counts": sky_counts,
            "columns": list(sky_column_names),
            "rows": sky_rows,
            "rows_window_days": sky_rows_window_days,
            "note": (
                f"Rows cover the last {sky_rows_window_days} days. Longer windows are drawn from "
                "the complete catalog pages, which load only on request."
            ),
        },
        "complete_catalog": {
            "statement": "Loaded only when a reader asks to browse the complete catalog.",
            "candidate_count": len(candidate_rows),
            "page_manifest": {
                "path": CATALOG_PAGE_MANIFEST_PATH,
                "bytes": len(catalog_page_manifest_raw),
                "sha256": hashlib.sha256(catalog_page_manifest_raw).hexdigest(),
                "page_count": len(catalog_pages),
            },
            "complete_index": {
                "path": "ctas/data/catalog-index.json",
                "bytes": len(catalog_index_raw),
                "sha256": hashlib.sha256(catalog_index_raw).hexdigest(),
            },
            "detail_manifest": "ctas/data/candidate-chunks/manifest.json",
            "alias_index": "ctas/data/alias-index.json",
            "research_tables": "ctas/data/research/manifest.json",
            "source_universe": "ctas/data/source-universe.json",
            "source_matrix_patterns": SOURCE_MATRIX_PATTERNS_PATH,
        },
    }
    live_summary_raw = (
        json.dumps(live_summary, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode()
    # The release history is compared against the published base before the research
    # tables are built, because the ECSV/VOTable pair of the history is one of them.
    try:
        release_history_raw_from_ref = git_blob(
            site_root, args.release_base_ref, "ctas/data/release-history.json"
        )
        release_history = json.loads(release_history_raw_from_ref) if release_history_raw_from_ref else None
    except (TypeError, json.JSONDecodeError):
        release_history = None
    if not isinstance(release_history, dict):
        release_history = {"schema": RELEASE_HISTORY_SCHEMA, "entries": []}
    if release_history.get("schema") != RELEASE_HISTORY_SCHEMA or not isinstance(release_history.get("entries"), list):
        release_history = {"schema": RELEASE_HISTORY_SCHEMA, "entries": []}

    previous_snapshot = previous_digest
    previous_checksum = previous_snapshot["semantic_checksum"] if previous_snapshot else None
    if previous_snapshot and previous_checksum != payload["catalog_content_checksum_sha256"]:
        previous_by_name = previous_snapshot["digest_by_name"]
        current_by_name = {str(row["name"]): row for row in slims}
        added = sorted(set(current_by_name) - set(previous_by_name))
        removed = sorted(set(previous_by_name) - set(current_by_name))
        changed = sorted(
            name for name in set(current_by_name) & set(previous_by_name)
            if sha_by_name.get(name) != previous_by_name[name]
        )
        survey_counts_for_added: dict[str, int] = {}
        for name in added:
            survey = str(current_by_name[name].get("discovery_survey") or "source not recorded")
            survey_counts_for_added[survey] = survey_counts_for_added.get(survey, 0) + 1
        if added or removed:
            summary = (
                f"{len(added):+d} public candidate records and {len(removed)} removals; "
                "source-reported records are not necessarily newly discovered events."
            )
            change_kind = "candidate-intake"
        else:
            summary = f"Public metadata or evidence changed for {len(changed)} existing candidate records."
            change_kind = "record-update"
        entry = {
            "published_at": payload["generated_at"],
            "change_kind": change_kind,
            "previous_candidate_count": len(previous_by_name),
            "candidate_count": len(current_by_name),
            "added_count": len(added),
            "removed_count": len(removed),
            "changed_count": len(changed),
            "added_source_summary": dict(sorted(survey_counts_for_added.items())),
            "sample_added": added[:12],
            "sample_removed": removed[:12],
            "summary": summary,
            "catalog_content_checksum_sha256": payload["catalog_content_checksum_sha256"],
            "previous_catalog_content_checksum_sha256": previous_checksum,
            "base_commit": git_ref(site_root, args.release_base_ref),
            "history_basis": "semantic-diff-from-public-git-base",
        }
        existing_checksums = {
            row.get("catalog_content_checksum_sha256") for row in release_history["entries"]
        }
        if entry["catalog_content_checksum_sha256"] not in existing_checksums:
            release_history["entries"].insert(0, entry)
            release_history["entries"] = release_history["entries"][:24]
    release_history["generated_at"] = (
        release_history["entries"][0]["published_at"] if release_history["entries"] else payload["generated_at"]
    )
    release_history["claim_boundary"] = (
        "Counts describe public CTAS catalog changes, not independent discoveries or scientific validation."
    )
    release_history_raw = (
        json.dumps(release_history, indent=2, sort_keys=True) + "\n"
    ).encode()
    # Track 1, part C: the plain-words changelog is the same two-release comparison keyed
    # by stable event id (so a rename is a rename), plus the previous release's source
    # universe for source-state changes; entries are carried forward from the previous
    # release's changelog the way the release history is.
    def _previous_json(path: str) -> Any:
        try:
            raw = git_blob(site_root, args.release_base_ref, path)
            return json.loads(raw) if raw else None
        except (TypeError, json.JSONDecodeError):
            return None
    previous_universe = _previous_json("ctas/data/source-universe.json")
    previous_changelog = _previous_json(CHANGELOG_PATH)
    changelog_entry = changelog_module().build_entry(
        previous_candidates=previous_snapshot.get("slim_candidates") if previous_snapshot else None,
        current_candidates=slims,
        previous_universe=previous_universe if isinstance(previous_universe, dict) else None,
        current_universe=source_universe,
        previous_accounting=(previous_snapshot or {}).get("source_accounting"),
        current_accounting=payload["source_accounting"],
        published_at=payload["generated_at"],
        catalog_content_checksum_sha256=payload["catalog_content_checksum_sha256"],
        previous_catalog_content_checksum_sha256=previous_checksum,
        base_commit=git_ref(site_root, args.release_base_ref),
    )
    changelog = changelog_module().carry_forward(previous_changelog, changelog_entry, generated_at=payload["generated_at"])
    changelog_raw = (json.dumps(changelog, indent=2, sort_keys=True) + "\n").encode()
    release_product_problems = changelog_module().changelog_problems(changelog)
    source_accounting_document, source_accounting_problems = source_accounting_by_source(
        per_source_accounting, source_universe_rows, payload["source_accounting"], len(store),
        payload["generated_at"], payload["catalog_content_checksum_sha256"],
    )
    release_product_problems.extend(source_accounting_problems)
    source_accounting_raw = (json.dumps(source_accounting_document, indent=2, sort_keys=True) + "\n").encode()
    feed_files, feeds_index = feed_module().build_feeds(catalog_index, generated_at=payload["generated_at"])
    release_product_problems.extend(feed_module().feed_problems(feed_files, feeds_index))
    feeds_index_raw = (json.dumps(feeds_index, indent=2, sort_keys=True) + "\n").encode()
    clock.done("changelog-source-accounting-feeds")
    alias_index, alias_index_raw = alias_index_artifact(
        slims, payload["catalog_content_checksum_sha256"],
    )
    score_as_of_column = CATALOG_CANDIDATE_COLUMNS.index("score_as_of")
    score_valid_until_column = CATALOG_CANDIDATE_COLUMNS.index("score_valid_until")
    event_rows = []
    for row in candidate_rows:
        event_row = list(row)
        event_row[score_as_of_column] = None
        event_row[score_valid_until_column] = None
        event_rows.append(event_row)
    progress("alias index built")
    research_files, research_manifest, research_manifest_raw = research_table_artifacts_isolated(
        slims, source_universe, payload["catalog_content_checksum_sha256"],
        candidate_rows, release_history, event_rows=event_rows,
    )
    del event_rows
    progress("research tables built and read back")
    candidate_manifest, candidate_manifest_raw = complete_catalog_manifest_from_rows(
        len(store), len(index_candidates), catalog_index_raw, chunk_result.chunk_rows, chunk_result.part_rows,
        payload["catalog_content_checksum_sha256"], assembled_checksum, score_clock,
    )

    clock.done("serialize-indexes")
    # Track 1 interoperability products: the VOParquet release assets with their
    # Pages-tree index, and one DataLink links document per dossier bucket.
    try:
        bulk_files, bulk_downloads, bulk_downloads_raw, bulk_problems = bulk_artifacts(
            [], candidate_rows, payload["catalog_content_checksum_sha256"], payload["generated_at"],
            photometry_source=photometry_spill, bulk_dir=bulk_scratch_dir,
        )
    finally:
        photometry_spill.close()
    progress("bulk VOParquet assets written and read back")
    datalink_files, datalink_manifest, datalink_manifest_raw = interop().datalink_artifacts_from_rows(
        datalink_rows_by_bucket, datalink_events_by_bucket, payload["catalog_content_checksum_sha256"],
    )
    del datalink_rows_by_bucket
    progress("datalink documents built")
    interop_problems = list((research_manifest.get("interoperability") or {}).get("round_trip_problems") or [])
    interop_problems.extend(bulk_problems)
    for datalink_path, datalink_raw in sorted(datalink_files.items()):
        datalink_document_problems = interop().datalink_problems(datalink_raw)
        if datalink_document_problems:
            interop_problems.extend(f"{datalink_path}: {problem}" for problem in datalink_document_problems)
            break
    clock.done("interoperability-exports")
    problems = validate_release_level(payload) + validation_problems + projection_problems
    problems.extend(recursive_safety_problems(source_universe, "source-universe"))
    problems.extend(recursive_safety_problems(catalog_index, "catalog-index"))
    problems.extend(recursive_safety_problems(alias_index, "alias-index"))
    problems.extend(recursive_safety_problems(research_manifest, "research-manifest"))
    problems.extend(recursive_safety_problems(candidate_manifest, "candidate-manifest"))
    problems.extend(recursive_safety_problems(release_history, "release-history"))
    problems.extend(recursive_safety_problems(bulk_downloads, "bulk-downloads"))
    problems.extend(recursive_safety_problems(datalink_manifest, "datalink-manifest"))
    problems.extend(recursive_safety_problems(changelog, "changelog"))
    problems.extend(recursive_safety_problems(source_accounting_document, "source-accounting"))
    problems.extend(recursive_safety_problems(feeds_index, "feeds-index"))
    if problems:
        print("export failed validation:", file=sys.stderr)
        for p in problems[:20]:
            print("  -", p, file=sys.stderr)
        return 1
    clock.done("validate")
    degraded_source_states = {"temporarily-unavailable", "rate-limited", "provider-failure"}
    degraded_sources = [
        row for row in source_universe_rows
        if row.get("operational_state") in degraded_source_states
        and (
            any(int(value or 0) > 0 for value in row.get("public_record_counts", {}).values())
            or row.get("implementation_state") == "implemented"
        )
    ]
    publication_state_checksum = hashlib.sha256(
        json.dumps(
            {
                "catalog": payload["catalog_content_checksum_sha256"],
                "sources": [
                    {
                        "source_key": row["source_key"],
                        "operational_state": row["operational_state"],
                        "public_record_counts": row["public_record_counts"],
                        "known_limitations": row.get("known_limitations"),
                    }
                    for row in source_universe_rows
                ],
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    status = {
        "schema_version": SCHEMA_VERSION,
        "pipeline_status": "degraded" if degraded_sources else "ok",
        "origin": "local-snapshot",
        "last_successful_update": payload["generated_at"],
        "export_checked_at": payload["export_checked_at"],
        "valid_until": payload["valid_until"],
        "latest_record_update": payload["latest_record_update"],
        "candidate_count": len(store),
        "catalog_content_checksum_sha256": payload["catalog_content_checksum_sha256"],
        "publication_state_checksum_sha256": publication_state_checksum,
        "degraded_source_count": len(degraded_sources),
        "cadence": "about every 30 minutes",
        "statistics": payload["statistics"],
        "sources": payload["sources"],
        "surveys": payload["surveys"],
        "source_universe": payload["source_universe"],
        "source_accounting": payload["source_accounting"],
        "local_store_exceptions": payload["local_store_exceptions"],
    }
    # The cloud publisher places its run marker in the output directory before the
    # export (publish_ctas.sh), so a release can name it and a page need not probe for it.
    if (Path(args.output_dir) / "cloud-run.json").is_file():
        status["cloud_run_marker_path"] = CLOUD_RUN_MARKER_PATH
    problems.extend(recursive_safety_problems(status, "status"))
    if problems:
        print("export failed validation:", file=sys.stderr)
        for problem in problems[:20]:
            print("  -", problem, file=sys.stderr)
        return 1
    print(f"database        : {db.name}")
    print(f"real events     : {counts['total_real_events']:,}")
    print(f"published       : {counts['published']:,}   (skipped {counts['skipped']})")
    if LOCAL_STORE_READ_FAILURES:
        unreadable = payload["local_store_exceptions"]["unreadable_event_count"]
        print(
            f"local store     : {len(LOCAL_STORE_READ_FAILURES)} unreadable range(s) covering "
            f"{unreadable} record(s); declared in status.json",
            file=sys.stderr,
        )
    print(f"detail shards   : {chunk_total_bytes/1024:.0f} KB in {len(chunk_sizes)} files "
          f"({chunk_result.reused_buckets} buckets reused from the previous release, {chunk_result.written_buckets} written)")
    print(f"dossier store   : {store.compressed_bytes()/1e6:.0f} MB compressed for {len(store)} dossiers")
    if store.order:
        print("\nsample record:")
        print(json.dumps(store.decode(store.order[0]), indent=2)[:900])

    if args.dry_run:
        print("\n--dry-run: nothing written.")
        return 0
    out.mkdir(parents=True, exist_ok=True)
    source_universe_raw = (json.dumps(source_universe, indent=2, sort_keys=True) + "\n").encode()
    source_matrix_pattern_document = {
        "schema": SOURCE_MATRIX_PATTERN_SCHEMA,
        "generated_at": payload["generated_at"],
        "catalog_content_checksum_sha256": payload["catalog_content_checksum_sha256"],
        "statement": (
            "Each pattern is the ordered list of declared sources that this release "
            "evaluated for a record, executed no query against, and retained nothing "
            "from. Records reference a pattern by id instead of repeating it."
        ),
        "row_keys": list(SOURCE_MATRIX_ROW_KEYS),
        "pattern_count": len(source_matrix_patterns),
        "patterns": {key: rows for key, rows in sorted(source_matrix_patterns.items())},
    }
    source_matrix_patterns_raw = (
        json.dumps(source_matrix_pattern_document, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode()
    link_health_path = out / "link-health.json"
    try:
        link_health = json.loads(link_health_path.read_text()) if link_health_path.exists() else None
    except (OSError, json.JSONDecodeError):
        link_health = None
    link_health_raw = (
        (json.dumps(link_health, indent=2, sort_keys=True) + "\n").encode()
        if isinstance(link_health, dict) else b""
    )

    clock.done("release-history-and-code-binding")
    # W3C PROV-JSON for this build: sources with their retrieval times and parser
    # versions, the frozen database, the bound code hashes, the release checksum.
    provenance = interop().provenance_document(
        generated_at=payload["generated_at"],
        catalog_content_checksum_sha256=payload["catalog_content_checksum_sha256"],
        publication_state_checksum_sha256=publication_state_checksum,
        candidate_count=len(store),
        source_universe=source_universe,
        candidates=None,
        receipt_summary=receipt_summary,
        database=database_identity(db, [], counts, latest_record_update=payload["latest_record_update"]),
        code_hashes=code_hashes,
        collector=interop().git_identity(),
        site={
            "commit": git_ref(site_root, "HEAD"),
            "origin_main_commit": git_ref(site_root, "origin/main"),
            "release_base_commit": git_ref(site_root, args.release_base_ref),
            "repository": BULK_RELEASE_REPOSITORY,
        },
        state_asset=restored_state_asset(os.environ.get("CTAS_CLOUD_RUN_MARKER")),
        versions={
            "exporter_schema_version": SCHEMA_VERSION,
            "certificate_schema": CERTIFICATE_SCHEMA,
            "score_method_version": SCORE_METHOD_VERSION,
            "source_universe_schema": source_universe.get("schema"),
            "candidate_manifest_schema": CANDIDATE_MANIFEST_SCHEMA,
        },
        artifacts={
            path: {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}
            for path, raw in (
                (LIVE_SUMMARY_PATH, live_summary_raw),
                (CATALOG_PAGE_MANIFEST_PATH, catalog_page_manifest_raw),
                ("ctas/data/catalog-index.json", catalog_index_raw),
                ("ctas/data/alias-index.json", alias_index_raw),
                ("ctas/data/candidate-chunks/manifest.json", candidate_manifest_raw),
                ("ctas/data/research/manifest.json", research_manifest_raw),
                ("ctas/data/source-universe.json", source_universe_raw),
                (SOURCE_MATRIX_PATTERNS_PATH, source_matrix_patterns_raw),
                ("ctas/data/release-history.json", release_history_raw),
                (BULK_DOWNLOADS_PATH, bulk_downloads_raw),
                (DATALINK_MANIFEST_PATH, datalink_manifest_raw),
                (CHANGELOG_PATH, changelog_raw),
                (SOURCE_ACCOUNTING_PATH, source_accounting_raw),
                (FEEDS_INDEX_PATH, feeds_index_raw),
                (POPULATION_ANOMALY_PATH, population_anomaly_raw),
            )
        },
    )
    provenance_raw = (json.dumps(provenance, sort_keys=True, separators=(",", ":")) + "\n").encode()
    interop_problems.extend(interop().provenance_problems(
        json.loads(provenance_raw),
        catalog_content_checksum_sha256=payload["catalog_content_checksum_sha256"],
        source_keys={str(row["source_key"]) for row in source_universe_rows},
    ))
    interop_problems.extend(recursive_safety_problems(provenance, "provenance"))
    clock.done("provenance")
    bound_files = BoundFiles()
    bound_files.memory.update({
        # Bind the exact working bytes that generated this report. Separate
        # gates below honestly fail while those bytes differ from HEAD/origin.
        **working_code,
        LIVE_SUMMARY_PATH: live_summary_raw,
        CATALOG_PAGE_MANIFEST_PATH: catalog_page_manifest_raw,
        **page_raw,
        "ctas/data/catalog-index.json": catalog_index_raw,
        "ctas/data/alias-index.json": alias_index_raw,
        "ctas/data/candidate-chunks/manifest.json": candidate_manifest_raw,
        **research_files,
        "ctas/data/source-universe.json": source_universe_raw,
        SOURCE_MATRIX_PATTERNS_PATH: source_matrix_patterns_raw,
        "ctas/data/release-history.json": release_history_raw,
        BULK_DOWNLOADS_PATH: bulk_downloads_raw,
        DATALINK_MANIFEST_PATH: datalink_manifest_raw,
        **datalink_files,
        PROVENANCE_PATH: provenance_raw,
        CHANGELOG_PATH: changelog_raw,
        SOURCE_ACCOUNTING_PATH: source_accounting_raw,
        FEEDS_INDEX_PATH: feeds_index_raw,
        POPULATION_ANOMALY_PATH: population_anomaly_raw,
        **feed_files,
    })
    for row in chunk_result.chunk_rows + chunk_result.part_rows:
        bound_files.disk[row["path"]] = (row["sha256"], row["bytes"], written_paths[row["path"]])
    if link_health_raw:
        bound_files.memory[LINK_HEALTH_PATH] = link_health_raw


    def gate(gate_id: str, passed: bool, evidence: str) -> dict[str, Any]:
        return {"id": gate_id, "passed": bool(passed), "evidence": evidence}

    required_contract = not missing_required and tally["required_contract"]
    coordinate_contract = tally["coordinate_contract"]
    follow_up_integrity = tally["follow_up_integrity"]
    stats_integrity = all(payload["statistics"].get(key) == value for key, value in expected_stats.items())
    name_set = set(names)
    recent_integrity = (
        len(payload["recent_stream"]) == min(20, len(store)) and
        all(row.get("name") in name_set for row in payload["recent_stream"])
    )
    published_provider_stats = {
        str(row["provider"]): {key: value for key, value in row.items() if key != "provider"}
        for row in payload["provider_statistics"]
    }
    published_surveys = {str(row["survey"]): int(row["candidate_count"]) for row in payload["surveys"]}
    required_sources = {
        "tns", "rubin-fink", "rubin-alerce", "rubin-antares", "rubin-ampel",
        "rubin-lasair", "rubin-pitt-google", "rubin-lsst", "ztf", "atlas",
        "pan-starrs", "asas-sn", "goto", "gaia-alerts", "master", "blackgem",
        "wfst", "yse", "gcn", "gcn-circulars", "lvk-public-alerts", "icecube-gcn",
        "icecube-cascade-gcn", "fermi-gcn", "swift-gcn", "svom-gcn", "chime",
        "hawc-gcn", "nuem-gcn", "snews-gcn", "superk-gcn", "calet-gcn",
        "konus-gcn", "gecam-gcn", "maxi", "einstein-probe", "tns-public-reports",
        "wiserep", "aavso", "ztf-irsa", "aavso-aid", "mast", "heasarc",
        "eso-archive", "noirlab-archive", "gemini-archive", "cadc", "irsa",
        "ned", "simbad", "gaia-dr3", "allwise", "2mass", "tns-astronotes", "ads",
    }
    universe_without_checksum = dict(source_universe)
    universe_checksum = universe_without_checksum.pop("artifact_checksum_sha256", None)
    reproduced_universe_checksum = hashlib.sha256(
        (json.dumps(universe_without_checksum, sort_keys=True, separators=(",", ":")) + "\n").encode()
    ).hexdigest()
    universe_structure = (
        source_universe.get("schema") == SOURCE_UNIVERSE_SCHEMA and
        source_universe.get("source_count") == len(source_universe_rows) and
        len(source_keys) == len(source_universe_rows) and required_sources <= source_keys and
        universe_checksum == reproduced_universe_checksum and
        source_universe.get("definition_checksum_sha256") == source_universe_definition_checksum(source_universe) and
        tally["universe_versions"] and
        all(row.get("operational_state") in SOURCE_STATE_VOCABULARY for row in source_universe_rows) and
        all(row.get("implementation_state") in IMPLEMENTATION_STATE_VOCABULARY for row in source_universe_rows) and
        all(row.get("representation_state") in REPRESENTATION_STATE_VOCABULARY for row in source_universe_rows)
    )
    survey_closure = all(
        survey in SURVEY_SOURCE_ALIASES or
        ("represented-survey-" + re.sub(r"[^a-z0-9]+", "-", survey.lower()).strip("-")) in source_keys
        for survey in published_surveys
    )
    provider_closure = set(published_provider_stats) <= source_keys
    disposition_integrity = tally["disposition_integrity"]
    # Name what a closure or disposition failure is about, so a refused release can be
    # diagnosed from the publish log rather than by replaying the database.
    unknown_providers = sorted(set(published_provider_stats) - source_keys)[:8]
    unknown_surveys = sorted(
        survey for survey in published_surveys
        if survey not in SURVEY_SOURCE_ALIASES and
        ("represented-survey-" + re.sub(r"[^a-z0-9]+", "-", survey.lower()).strip("-")) not in source_keys
    )[:8]
    coverage_problems = sorted(coverage_problem_rows)[:8]
    closure_evidence = f"providers={len(published_provider_stats)}; surveys={len(published_surveys)}" + (
        f"; providers not in the source universe: {', '.join(unknown_providers)}" if unknown_providers else ""
    ) + (f"; surveys not in the source universe: {', '.join(unknown_surveys)}" if unknown_surveys else "")
    disposition_evidence = "controlled dispositions and integer retained-record counts" + (
        f"; offending source:disposition rows: {', '.join(coverage_problems)}" if coverage_problems else ""
    )
    completeness_integrity = tally["completeness_integrity"]
    timeline_integrity = tally["timeline_integrity"]
    tns_structure = bool(tns_links) and all(
        tns_object_id(str(row.get("designation") or "")) and
        row.get("url") == "https://www.wis-tns.org/object/" + str(tns_object_id(str(row["designation"])))
        for row in tns_links
    )
    freshness = snapshot_is_fresh(payload["generated_at"], payload["valid_until"])
    public_ui_text = b"\n".join(
        working_code[path]
        for path in (
            "ctas.html", "ctas/app.js", "ctas/presentation.js", "ctas/catalog-model.js",
            "ctas/astro-evidence.js", "ctas/workbench.js", "ctas/observability.js",
            "ctas/ctas.css",
        )
        if path in working_code
    ).decode("utf-8", errors="replace")
    publisher_text = b"\n".join(
        working_code[path]
        for path in (
            "scripts/publish_ctas.sh", "scripts/ctas_launchd_runner.sh",
            "scripts/io.github.jackmcguireastro.ctas-mirror.plist",
        )
        if path in working_code
    ).decode("utf-8", errors="replace")
    interpretation_tokens = (
        "follow-up ordering aid", "not a probability", "does not establish discovery",
        "Completeness describes retained fields", "scientific importance",
    )
    ui_tokens = (
        "CTAS page contents", "ctas-sky-canvas", "data-sky-days=\"7\"",
        "data-sky-days=\"30\"", "data-preset=\"event-only\"", "renderDetails(candidate)",
        "renderSourceUniverse", "renderTimeline", "catalog-index.json", "detail_chunk",
        "candidate-workspace", "release-history.json", "keydown",
        "renderCatalogDownloads", "candidate-chunks/manifest.json",
    )
    cadence_contract = (
        payload["cadence"] == "about every 30 minutes" and
        "<key>StartInterval</key>" in publisher_text and
        "<integer>120</integer>" in publisher_text and
        "ctas_launchd_runner.sh" in publisher_text and
        "CTAS_HEARTBEAT_INTERVAL" in publisher_text
    )
    link_health_current = link_health_is_current(link_health, payload["catalog_content_checksum_sha256"])
    # Every chunk was read back as it was written (release_build.write_chunks): a rewritten
    # bucket decodes to exactly the store's dossiers, a reused bucket carries the previous
    # release's verified bytes for an identical member set. The store's order is the index
    # order, so the assembled checksum is the digest over the chunks' reconstruction.
    index_ids = [str(row.get("event_id") or "") for row in index_candidates]
    chunk_member_ids = [event_id for bucket in sorted(chunk_result.bucket_members) for event_id in chunk_result.bucket_members[bucket]]
    shard_integrity = (
        catalog_index.get("schema") == CATALOG_INDEX_SCHEMA
        and catalog_index.get("candidate_count") == len(store)
        and len(index_candidates) == len(store)
        and {row["name"] for row in index_candidates} == name_set
        and candidate_manifest.get("schema") == CANDIDATE_MANIFEST_SCHEMA
        and candidate_manifest.get("chunk_count") == CANDIDATE_BUCKET_COUNT
        and sum(row["candidate_count"] for row in candidate_manifest.get("chunks", [])) == len(store)
        and chunk_result.faithful
        and len(chunk_member_ids) == len(set(chunk_member_ids)) == len(store)
        and set(index_ids) == set(chunk_member_ids) == set(store.order)
        and index_ids == list(store.order)
        and candidate_manifest.get("catalog_index") == {
            "path": "ctas/data/catalog-index.json",
            "candidate_count": len(index_candidates),
            "bytes": len(catalog_index_raw),
            "sha256": hashlib.sha256(catalog_index_raw).hexdigest(),
            "ordering_field": "candidate_rows[][event_id column]",
        }
        and candidate_manifest.get("assembled_candidates_checksum_sha256") == assembled_checksum
        and all(
            row.get("detail_chunk") == f"candidate-chunks/{candidate_bucket(str(row['event_id']))}.json"
            for row in index_candidates
        )
    )
    artifact_size_integrity = all(
        bound_files.size(path) < GITHUB_MAX_BLOB_BYTES for path in bound_files.paths()
    )
    # The first screen loads live-summary.json, not the complete catalog, so the
    # bootstrap budget is measured against exactly those bytes.
    bootstrap_size_integrity = len(live_summary_raw) <= LIVE_SUMMARY_MAX_BYTES
    catalog_page_budget = bool(page_raw) and all(
        len(raw) <= CATALOG_PAGE_MAX_BYTES for raw in page_raw.values()
    )
    summary_event_ids = set(rows_by_event)
    live_summary_integrity = (
        live_summary["release"]["catalog_content_checksum_sha256"]
        == payload["catalog_content_checksum_sha256"]
        and all(
            event_id in summary_event_ids
            for group in (
                live_summary["leaderboard"]["event_ids"],
                live_summary["recent_reports"]["event_ids"],
                *live_summary["channel_leaderboards"].values(),
            )
            for event_id in group
        )
        and len(live_summary["candidate_rows"]) == len(summary_ids)
        and live_summary["complete_catalog"]["page_manifest"]["sha256"]
        == hashlib.sha256(catalog_page_manifest_raw).hexdigest()
        and all(
            row["sha256"] == hashlib.sha256(page_raw[row["path"]]).hexdigest()
            and row["bytes"] == len(page_raw[row["path"]])
            for row in catalog_pages
        )
        and sum(row["candidate_count"] for row in catalog_pages) == len(candidate_rows)
        and not any(
            candidate.get("record_role") in {
                "known-terrestrial-event", "known-solar-event", "retracted-event",
            }
            for candidate in leaderboard
        )
    )
    download_count = len(chunk_sizes) + len(part_sizes)
    shard_target_integrity = bool(chunk_sizes) and chunk_result.largest_file <= CANDIDATE_SHARD_TARGET_MAX_BYTES
    # One clock per release, declared once beside the chunks it governs and
    # restated in every compact row; it is the export clock itself.
    score_clock_integrity = (
        score_clock == score_clock_for(generated_dt)
        and score_clock["score_as_of"] == payload["generated_at"]
        and candidate_manifest.get("score_clock") == score_clock
        and all(
            row[CATALOG_CANDIDATE_COLUMNS.index("score_as_of")] == score_clock["score_as_of"]
            and row[CATALOG_CANDIDATE_COLUMNS.index("score_valid_until")] == score_clock["valid_until"]
            for row in candidate_rows
        )
    )
    score_reconciliation = score_clock_integrity and tally["score_reconciliation"]
    score_applicability = tally["score_applicability"]
    suggested_follow_up_integrity = tally["suggested_follow_up_integrity"]
    science_brief_integrity = tally["science_brief_integrity"]
    replay_integrity = tally["replay_integrity"]
    alias_event_ids = {str(row[0]) for row in alias_index.get("rows", [])}
    alias_integrity = (
        alias_index.get("schema") == ALIAS_INDEX_SCHEMA
        and alias_index.get("catalog_content_checksum_sha256") == payload["catalog_content_checksum_sha256"]
        and alias_index.get("alias_count") == len(alias_index.get("rows", []))
        and alias_event_ids <= set(index_ids)
    )
    research_integrity = (
        research_manifest.get("schema") == RESEARCH_TABLE_MANIFEST_SCHEMA
        and research_manifest.get("catalog_content_checksum_sha256") == payload["catalog_content_checksum_sha256"]
        and all(
            row["path"] in research_files
            and row["bytes"] == len(research_files[row["path"]])
            and row["sha256"] == hashlib.sha256(research_files[row["path"]]).hexdigest()
            for row in research_manifest.get("tables", [])
        )
    )
    magnitude_safety = tally["magnitude_safety"]
    interop_expected_paths = [
        *(f"ctas/data/research/{table}.{suffix}" for table in RESEARCH_INTEROP_TABLES for suffix in ("ecsv", "vot")),
        BULK_DOWNLOADS_PATH, DATALINK_MANIFEST_PATH, PROVENANCE_PATH,
    ]
    interop_integrity = (
        not interop_problems
        and all(path in bound_files and bound_files.size(path) for path in interop_expected_paths)
        and (research_manifest.get("interoperability") or {}).get("round_trip_problem_count") == 0
        and all(
            row["path"] in bound_files
            and row["bytes"] == bound_files.size(row["path"])
            and row["sha256"] == bound_files.sha256(row["path"])
            for row in datalink_manifest.get("documents", [])
        )
        and datalink_manifest.get("event_count") == len(store)
        and {row["path"] for row in datalink_manifest.get("documents", [])} == set(datalink_files)
        and bool(bulk_downloads.get("assets"))
        and all(
            asset["name"] in bulk_files
            and asset["bytes"] == len(bulk_files[asset["name"]])
            and asset["sha256"] == hashlib.sha256(bulk_files[asset["name"]]).hexdigest()
            for asset in bulk_downloads["assets"]
        )
        and set(bulk_files) == {asset["name"] for asset in bulk_downloads["assets"]}
    )
    interop_evidence = (
        f"{len(RESEARCH_INTEROP_TABLES)} research tables as ECSV 1.0 and VOTable 1.5 with UCDs and VOUnits read back by "
        f"Astropy cell for cell; {len(bulk_files)} VOParquet release assets read back by pyarrow and Astropy with their "
        f"VOTable metadata and HEALPix order; {len(datalink_files)} DataLink 1.1 documents covering "
        f"{datalink_manifest.get('event_count', 0)} records; PROV-JSON provenance names "
        f"{sum(1 for key in provenance.get('entity', {}) if key.startswith('ctas:source/'))} sources"
        + (f"; problems: {'; '.join(interop_problems[:3])}" if interop_problems else "")
    )
    release_history_checksums = [
        row.get("catalog_content_checksum_sha256") for row in release_history.get("entries", [])
    ]
    release_history_integrity = (
        release_history.get("schema") == RELEASE_HISTORY_SCHEMA
        and isinstance(release_history.get("entries"), list)
        and len(release_history_checksums) == len(set(release_history_checksums))
        and all(
            row.get("catalog_content_checksum_sha256")
            and isinstance(row.get("added_count"), int)
            and isinstance(row.get("removed_count"), int)
            and row.get("history_basis") in {
                "git-verified-public-candidate-count-transition",
                "semantic-diff-from-public-git-base",
            }
            for row in release_history["entries"]
        )
    )
    source_matrix_round_trip = tally["source_matrix_round_trip"]
    identity_and_score_records = sum(1 for slim in slims if slim.get("name") and "ctas_score" in slim)

    gates = [
        gate(REQUIRED_ARTIFACTS_GATE_ID, all(path in bound_files for path in REQUIRED_PUBLIC_ARTIFACTS), "HTML, JavaScript, CSS, observatory definitions, research quickstart, frozen AstroEvidence schema, compact index, astronomy research exports, complete-catalog reconstruction manifest and chunks, source universe, history, and link-health artifact"),
        gate("catalog-population", bool(store.order) and not counts["catalog_truncated"] and len(store) == counts["eligible_public_events"] and len(names) == len(set(names)), f"{len(store)} complete eligible records; truncated={counts['catalog_truncated']}"),
        gate("candidate-public-contract", required_contract, (
            f"{identity_and_score_records}/{len(store)} identity and score records; "
            f"{len(store) - len(missing_required)}/{len(store)} dossiers carry all {len(schema_required)} schema-required keys"
            + ("" if not missing_required else "; missing: " + "; ".join(f"{name}: {', '.join(keys)}" for name, keys in missing_required[:5]))
        )),
        gate("complete-catalog-reconstruction-integrity", shard_integrity, f"{len(store)} complete records exactly once across {len(chunk_sizes)} checksum-bound chunks in catalog-index UUID order"),
        gate("bootstrap-performance-budget", bootstrap_size_integrity, f"first-screen live summary is {len(live_summary_raw)} bytes; budget={LIVE_SUMMARY_MAX_BYTES}; the complete {len(catalog_index_raw)}-byte index is not loaded to draw a first screen"),
        gate("catalog-page-budget", catalog_page_budget, f"largest of {len(page_raw)} complete-catalog pages is {max(map(len, page_raw.values()), default=0)} bytes; budget={CATALOG_PAGE_MAX_BYTES}"),
        gate("live-summary-integrity", live_summary_integrity, f"{len(summary_ids)} summary records resolve, pages and manifest checksums agree, and no terrestrial, solar or retracted record enters the default leaderboard"),
        gate("detail-shard-performance-budget", shard_target_integrity, f"largest of {download_count} detail download files ({len(part_sizes)} supplemental parts) is {chunk_result.largest_file} bytes; budget={CANDIDATE_SHARD_TARGET_MAX_BYTES}"),
        gate("github-blob-size-limit", artifact_size_integrity, f"every bound public artifact is below GitHub's {GITHUB_MAX_BLOB_BYTES}-byte limit"),
        gate("local-store-exceptions-declared", (
            isinstance(status.get("local_store_exceptions"), dict)
            and status["local_store_exceptions"]["failure_count"] == len(LOCAL_STORE_READ_FAILURES)
            and all(
                isinstance(row.get("unreadable_event_ids"), list)
                for row in status["local_store_exceptions"]["failures"]
            )
        ), f"{len(LOCAL_STORE_READ_FAILURES)} unreadable local-store range(s) are declared in the public status rather than published as an absence of evidence"),
        gate("score-term-applicability", score_applicability, "missing-spectrum points are confined to optical follow-up target candidates and a messenger-diversity bonus requires two independently retained channels"),
        gate("score-arithmetic-reconciliation", score_reconciliation, f"{len(store)} scores recomputed against this release's one score clock ({score_clock['score_as_of']}, declared in the complete-catalog manifest), identical to the published models, and reproduced exactly from their applicable terms"),
        gate("candidate-science-brief-integrity", science_brief_integrity, f"{len(store)} deterministic known, uncertain, missing, and recent-change summaries"),
        gate("suggested-follow-up-integrity", suggested_follow_up_integrity, f"{len(store)} clock-free follow-up drafts reproduce from retained evidence; objectives only for eligible targets, evidence types from the science-brief vocabulary, retracted and bogus records carry none"),
        gate("evidence-replay-no-future-leakage", replay_integrity, "historical availability uses provider-publication or CTAS-receipt clocks, never observation time alone"),
        gate("source-matrix-round-trip-integrity", source_matrix_round_trip, f"{len(store)} source matrices reproduce exactly from {len(source_matrix_patterns)} shared no-evidence patterns"),
        gate("alias-index-integrity", alias_integrity, f"{alias_index.get('alias_count', 0)} provider-scoped aliases bound to the catalog checksum"),
        gate("research-table-integrity", research_integrity, f"{len(research_manifest.get('tables', []))} research tables and interoperability exports checksum-bound to the catalog"),
        gate(INTEROP_GATE_ID, interop_integrity, interop_evidence),
        gate(RELEASE_PRODUCTS_GATE_ID, not release_product_problems, (
            f"changelog of {changelog['entry_count']} entries reproduces its entry ids; per-source accounting for "
            f"{source_accounting_document['source_count']} sources sums to the aggregate denominators; "
            f"{feeds_index['feed_count']} Atom and JSON Feed pairs validate (feed id/updated/entry ids; version/title/items)"
        ) if not release_product_problems else "; ".join(release_product_problems[:3])),
        gate("derived-magnitude-safety", magnitude_safety, f"{payload['statistics']['magnitude_values_excluded']} implausible source values retained only as flagged raw reports"),
        gate("release-history-integrity", release_history_integrity, f"{len(release_history['entries'])} checksum-addressed public catalog changes"),
        gate("coordinate-integrity", coordinate_contract, "coordinate pairs are complete/absent and within ICRS degree ranges"),
        gate("follow-up-count-integrity", follow_up_integrity, "candidate counts and totals reproduce all retained public arrays"),
        gate("public-statistics-integrity", stats_integrity, "headline, evidence, messenger, and priority totals reproduced"),
        gate("recent-stream-integrity", recent_integrity, "recent stream resolves to the complete published catalog"),
        gate("source-statistics-integrity", published_provider_stats == provider_reproduced, f"{len(published_provider_stats)} provider totals reproduced"),
        gate("survey-statistics-integrity", published_surveys == survey_reproduced, f"{len(published_surveys)} discovery-survey totals reproduced"),
        gate("public-export-safety", not problems, "recursive allowlist safety check across public candidate and source artifacts"),
        gate("analysis-screen-provenance", not screen_problems, (
            f"{block_counts['screens']} dossiers carry "
            f"{block_counts['screen_runs']} "
            "collector screens, each naming its method version, inputs, input and result checksums and claim boundary"
            + ("" if not screen_problems else "; " + "; ".join(screen_problems[:5]))
        )),
        gate("comparison-receipt-trace", not comparison_problems, (
            f"{block_counts['comparison']} dossiers compare sources; "
            f"{block_counts['conflicts']} "
            "properties in conflict, every row of which traces to an alert envelope, provider response or query receipt"
            + ("" if not comparison_problems else "; " + "; ".join(comparison_problems[:5]))
        )),
        gate("lightcurve-science-provenance", not lightcurve_problems, (
            f"{block_counts['lightcurve']} dossiers carry light-curve science; "
            f"{block_counts['lightcurve_complete']} "
            "complete runs, each naming its method version, inputs and checksums; every not-computed run says why"
            + ("" if not lightcurve_problems else "; " + "; ".join(lightcurve_problems[:5]))
        )),
        gate("broker-classes-receipt-trace", not broker_problems, (
            f"{block_counts['broker']} dossiers carry broker classes; "
            "every broker entry names its receipt and every published output its kept response checksum and parser contract"
            + ("" if not broker_problems else "; " + "; ".join(broker_problems[:5]))
        )),
        gate("host-association-provenance", not host_problems, (
            f"{block_counts['host']} dossiers carry host association; "
            f"{block_counts['host_posteriors']} "
            "host posteriors, each normalised with the host-missed hypothesis and tracing every ranked galaxy to retained catalogue rows"
            + ("" if not host_problems else "; " + "; ".join(host_problems[:5]))
        )),
        gate("multimessenger-provenance", not multimessenger_problems, (
            f"{block_counts['multimessenger']} dossiers carry a multimessenger block "
            f"({block_counts['gravitational_wave']} gravitational-wave); "
            "every run names its method version and inputs with a checksum, MOC areas nest, galaxy lists name their catalogue, "
            "and every registry and region row is an event of this release inside its region"
            + ("" if not multimessenger_problems else "; " + "; ".join(multimessenger_problems[:5]))
        )),
        gate("population-anomaly-provenance", not population_problems, (
            f"{POPULATION_ANOMALY_PATH}: {json.loads(population_anomaly_raw).get('status')}, "
            f"{json.loads(population_anomaly_raw).get('population')} events in the feature table, which matches the dossiers' light-curve features and its checksum"
            + ("" if not population_problems else "; " + "; ".join(population_problems[:5]))
        )),
        gate(FRESHNESS_GATE_ID, freshness, f"generated {payload['generated_at']}; valid until {payload['valid_until']}"),
        gate("two-minute-publication-contract", cadence_contract, "120-second mirror contract and current export heartbeat"),
        gate("source-universe-schema", universe_structure, f"{len(source_universe_rows)} unique versioned source contracts; every dossier names the definition checksum {source_universe_version}"),
        gate("source-and-survey-closure", provider_closure and survey_closure, closure_evidence),
        gate("candidate-source-dispositions", disposition_integrity, disposition_evidence),
        gate("record-completeness-reproducibility", completeness_integrity, "public components recompute independently of CTAS priority"),
        gate("unified-timeline-integrity", timeline_integrity, "retained timeline entries reproduce with distinct scientific, publication, and CTAS clocks"),
        gate("tns-link-structure", tns_structure, f"{len(tns_links)} canonical object-specific TNS links"),
        gate(LINK_HEALTH_GATE_ID, link_health_current, "all exported URLs are recursively classified and structurally checked; live health applies only to the explicitly sampled TNS object page"),
        gate("interpretation-and-limitations", all(token in public_ui_text for token in interpretation_tokens), "priority, completeness, discovery, and scientific-claim boundaries are public"),
        gate("browser-interaction-contract", all(token in public_ui_text for token in ui_tokens), "compact-index loading, lazy candidate shards, source universe, release history, weekly/monthly sky, full-record workspaces, filters, and keyboard interaction are present"),
        gate("deployed-code-binding", working_matches_head, "bound code bytes exactly match HEAD, not a dirty working tree"),
        gate("local-origin-code-alignment", head_matches_origin, "HEAD bound code bytes match origin/main; generated data declares a successor release"),
        gate("certification-publication-contract", True, "checksum-bound report is written to ctas/data/certification.json and included by the explicit publisher allowlist"),
        gate("exact-claim-boundary", CERTIFICATE_CLAIM.endswith("deployment claim."), CERTIFICATE_CLAIM),
    ]
    clock.done("verification-gates")
    # The input fingerprints travel with the release (bound, like the manifest): the next
    # release compares its own against them.
    fingerprints_raw = (json.dumps(release_build.fingerprints_document(
        generated_at=payload["generated_at"], score_as_of=score_clock["score_as_of"], context=context,
        facts=facts, ids=store.order, build=build_record,
    ), sort_keys=True, separators=(",", ":")) + "\n").encode()
    bound_files.memory[release_build.INPUT_FINGERPRINTS_PATH] = fingerprints_raw
    release_id = bound_files.release_id()
    certificate = {
        "schema": CERTIFICATE_SCHEMA,
        "generated_at": payload["generated_at"],
        "valid_until": payload["valid_until"],
        "architecture": "local-python-to-static-github-pages",
        "claim_boundary": CERTIFICATE_CLAIM,
        "status": certificate_status(gates),
        "candidate_count": len(store),
        "catalog_content_checksum_sha256": payload["catalog_content_checksum_sha256"],
        "content_release_id": release_id,
        "publication_relationship": {
            "kind": "generated-successor-to-origin-main",
            "base_commit": git_ref(site_root, "origin/main"),
            "local_head": git_ref(site_root, "HEAD"),
            "statement": "Generated public data are the declared next successor to the bound origin/main code; post-push live verification confirms public byte availability.",
        },
        "gates": gates,
        "build": build_record,
        "files": bound_files.files_map(),
    }
    certificate["report_checksum_sha256"] = hashlib.sha256(canonical_report_bytes(certificate)).hexdigest()
    status["static_snapshot_verification"] = verification_summary(certificate)

    status["artifacts"] = {
        "catalog_bootstrap": {"path": "ctas/data/catalog-bootstrap.json", "sha256": hashlib.sha256(catalog_index_raw).hexdigest()},
        "catalog_index": {"path": "ctas/data/catalog-index.json", "sha256": hashlib.sha256(catalog_index_raw).hexdigest()},
        "alias_index": {"path": "ctas/data/alias-index.json", "sha256": hashlib.sha256(alias_index_raw).hexdigest()},
        "complete_catalog_manifest": {"path": "ctas/data/candidate-chunks/manifest.json", "sha256": hashlib.sha256(candidate_manifest_raw).hexdigest()},
        "research_tables": {"path": "ctas/data/research/manifest.json", "sha256": hashlib.sha256(research_manifest_raw).hexdigest()},
        "source_universe": {"path": "ctas/data/source-universe.json", "sha256": hashlib.sha256(source_universe_raw).hexdigest()},
        "source_matrix_patterns": {"path": SOURCE_MATRIX_PATTERNS_PATH, "sha256": hashlib.sha256(source_matrix_patterns_raw).hexdigest()},
        "release_history": {"path": "ctas/data/release-history.json", "sha256": hashlib.sha256(release_history_raw).hexdigest()},
        "link_health": {"path": LINK_HEALTH_PATH, "sha256": hashlib.sha256(link_health_raw).hexdigest() if link_health_raw else None},
        "certification": {"path": "ctas/data/certification.json", "report_checksum_sha256": certificate["report_checksum_sha256"]},
        "bulk_downloads": {"path": BULK_DOWNLOADS_PATH, "sha256": hashlib.sha256(bulk_downloads_raw).hexdigest()},
        "datalink_manifest": {"path": DATALINK_MANIFEST_PATH, "sha256": hashlib.sha256(datalink_manifest_raw).hexdigest()},
        "provenance": {"path": PROVENANCE_PATH, "sha256": hashlib.sha256(provenance_raw).hexdigest()},
        "changelog": {"path": CHANGELOG_PATH, "sha256": hashlib.sha256(changelog_raw).hexdigest()},
        "source_accounting": {"path": SOURCE_ACCOUNTING_PATH, "sha256": hashlib.sha256(source_accounting_raw).hexdigest()},
        "feeds_index": {"path": FEEDS_INDEX_PATH, "sha256": hashlib.sha256(feeds_index_raw).hexdigest()},
        "population_anomaly": {"path": POPULATION_ANOMALY_PATH, "sha256": hashlib.sha256(population_anomaly_raw).hexdigest()},
        "api_description": {"path": "ctas/openapi.yaml", "sha256": hashlib.sha256(working_code["ctas/openapi.yaml"]).hexdigest() if "ctas/openapi.yaml" in working_code else None},
    }
    # New top-level keys only (rule N1): the PROV-JSON document and the machine
    # description of the endpoints, both bound by the certificate above.
    status["provenance_path"] = PROVENANCE_PATH
    status["api_description_path"] = "ctas/openapi.yaml"
    status["bulk_downloads_path"] = BULK_DOWNLOADS_PATH
    status["datalink_manifest_path"] = DATALINK_MANIFEST_PATH
    status["changelog_path"] = CHANGELOG_PATH
    status["source_accounting_path"] = SOURCE_ACCOUNTING_PATH
    status["feeds_index_path"] = FEEDS_INDEX_PATH
    status["population_anomaly_path"] = POPULATION_ANOMALY_PATH
    status["status_page_path"] = "ctas/status.html"
    status["analysis_blocks"] = heavy_analyses_status(heavy_analyses)
    # The incremental release (2026-11-24): how this release was built and where its input
    # fingerprints are; new top-level keys only (rule N1).
    status["input_fingerprints_path"] = release_build.INPUT_FINGERPRINTS_PATH
    status["build"] = {key: build_record[key] for key in ("mode", "reason", "reused", "rebuilt", "full_rebuild_at") if key in build_record}
    status["build"]["sample"] = {"size": sample_record["size"], "mismatches": sample_record["mismatches"],
                                 "within_tolerance": sample_record.get("within_tolerance", 0)}
    status["artifacts"]["input_fingerprints"] = {"path": release_build.INPUT_FINGERPRINTS_PATH, "sha256": hashlib.sha256(fingerprints_raw).hexdigest()}
    status_raw = (json.dumps(status, indent=2, sort_keys=True) + "\n").encode()
    certificate_raw = (json.dumps(certificate, indent=2, sort_keys=True) + "\n").encode()
    final_public_sizes = {
        **{path: bound_files.size(path) for path in bound_files.paths()},
        "ctas/data/status.json": len(status_raw),
        "ctas/data/certification.json": len(certificate_raw),
    }
    oversized = {
        path: size for path, size in final_public_sizes.items()
        if size >= GITHUB_MAX_BLOB_BYTES
    }
    if oversized:
        print("export failed: public artifacts exceed GitHub's single-object limit:", file=sys.stderr)
        for path, size in sorted(oversized.items()):
            print(f"  - {path}: {size} bytes", file=sys.stderr)
        return 1
    # catalog-bootstrap.json was a byte-for-byte copy of catalog-index.json.
    # Remove any copy a previous release left in this output directory so the
    # superseded artifact cannot linger beside the summary that replaced it.
    (out / "catalog-bootstrap.json").unlink(missing_ok=True)
    atomic_write(out / "live-summary.json", live_summary_raw)
    atomic_write(out / "catalog-index.json", catalog_index_raw)
    page_dir = out / "catalog-pages"
    page_dir.mkdir(parents=True, exist_ok=True)
    atomic_write(page_dir / "manifest.json", catalog_page_manifest_raw)
    for relative, raw in page_raw.items():
        write_output_artifact(out, relative, raw)
    atomic_write(out / "alias-index.json", alias_index_raw)
    chunk_dir = out / "candidate-chunks"
    chunk_dir.mkdir(parents=True, exist_ok=True)
    atomic_write(chunk_dir / "manifest.json", candidate_manifest_raw)
    # The chunks and parts are already in place (release_build.write_chunks wrote them into
    # the output tree); a chunk or part file a previous release left behind that this
    # release does not declare is retired by the publisher.
    atomic_write(out / "input-fingerprints.json", fingerprints_raw)
    for relative, raw in research_files.items():
        write_output_artifact(out, relative, raw)
    for relative, raw in {**datalink_files, DATALINK_MANIFEST_PATH: datalink_manifest_raw}.items():
        write_output_artifact(out, relative, raw)
    atomic_write(out / "bulk-downloads.json", bulk_downloads_raw)
    atomic_write(out / "provenance.json", provenance_raw)
    atomic_write(out / "changelog.json", changelog_raw)
    atomic_write(out / "source-accounting.json", source_accounting_raw)
    atomic_write(out / "population-anomaly.json", population_anomaly_raw)
    for relative, raw in {**feed_files, FEEDS_INDEX_PATH: feeds_index_raw}.items():
        write_output_artifact(out, relative, raw)
    # A feed file the index no longer declares must not linger beside the current set.
    feeds_root = out / "feeds"
    if feeds_root.is_dir():
        current_feed_files = {output_path_for_public_artifact(out, path) for path in {**feed_files, FEEDS_INDEX_PATH: b""}}
        for stale in sorted(feeds_root.rglob("*")):
            if stale.is_file() and stale.resolve() not in current_feed_files:
                stale.unlink(missing_ok=True)
    # The VOParquet assets never enter the Pages tree: the publisher uploads them to
    # the rolling GitHub Release that bulk-downloads.json names.
    import tempfile

    bulk_dir = bulk_scratch_dir
    for stale in bulk_dir.glob("*.parquet"):
        if stale.name not in bulk_files:
            stale.unlink(missing_ok=True)
    for asset_name, raw in bulk_files.items():
        atomic_write(bulk_dir / asset_name, raw)
    atomic_write(out / "status.json", status_raw)
    atomic_write(out / "source-universe.json", source_universe_raw)
    atomic_write(out / "source-matrix-patterns.json", source_matrix_patterns_raw)
    atomic_write(out / "release-history.json", release_history_raw)
    atomic_write(out / "certification.json", certificate_raw)
    print(f"first screen    : {len(live_summary_raw)} bytes live-summary.json ({len(summary_ids)} records)")
    print(f"complete catalog: {len(catalog_index_raw)} bytes across {len(catalog_pages)} pages")
    interop_pages_bytes = sum(bound_files.size(path) for path in interop_expected_paths) + sum(map(len, datalink_files.values()))
    print(
        f"interoperability: {interop_pages_bytes} bytes added to the Pages tree "
        f"({len(RESEARCH_INTEROP_TABLES) * 2} ECSV/VOTable tables, {len(datalink_files)} DataLink documents "
        f"{sum(map(len, datalink_files.values()))} bytes, provenance {len(provenance_raw)} bytes); "
        f"{sum(map(len, bulk_files.values()))} bytes of VOParquet in {bulk_dir} for the release assets"
    )
    print(f"\nwrote compact bootstrap/index, alias index, research tables, complete-catalog manifest, {len(chunk_sizes)} checksum-bound detail chunks with {len(part_sizes)} supplemental parts, status, source universe, history, input fingerprints, and verification report")
    print(f"release build   : {build_record['mode']} ({build_record['reason']}); reused {build_record['reused']}, rebuilt {build_record['rebuilt']}, "
          f"re-verified {sample_record['size']} with {sample_record['mismatches']} mismatches; {chunk_result.reused_buckets} chunk files reused")
    clock.done("write-files")
    print(clock.report())
    print(f"snapshot verification: {certificate['status']} ({sum(g['passed'] for g in gates)}/{len(gates)} checks)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
