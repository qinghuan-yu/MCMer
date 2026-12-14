"""Build auditable task-workspace archives with an explicit evidence contract."""

from __future__ import annotations

import hashlib
import json
import platform
import tempfile
import zipfile
from importlib import metadata
from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class WorkspaceArchiveContract(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class WorkspaceFileRecord(WorkspaceArchiveContract):
    path: str
    size_bytes: int
    sha256: str


class OperatorVersionRecord(WorkspaceArchiveContract):
    node_id: str
    operator_id: str
    version: str


class WorkspaceArtifactGroups(WorkspaceArchiveContract):
    original_inputs: list[str] = Field(default_factory=list)
    input_catalog: list[str] = Field(default_factory=list)
    evidence_profile: list[str] = Field(default_factory=list)
    fact_traceability: list[str] = Field(default_factory=list)
    model_ir: list[str] = Field(default_factory=list)
    model_reviews: list[str] = Field(default_factory=list)
    execution_plan: list[str] = Field(default_factory=list)
    execution_manifest: list[str] = Field(default_factory=list)
    operator_versions: list[OperatorVersionRecord] = Field(default_factory=list)
    code_exports: list[str] = Field(default_factory=list)
    registries: list[str] = Field(default_factory=list)
    verification_reports: list[str] = Field(default_factory=list)
    figures: list[str] = Field(default_factory=list)
    guidance: list[str] = Field(default_factory=list)


class WorkspaceArchiveManifest(WorkspaceArchiveContract):
    schema_version: Literal["1.0"] = "1.0"
    task_id: str
    task_status: str = "unknown"
    runtime_versions: dict[str, str] = Field(default_factory=dict)
    guidance_sha256: str | None = None
    execution_status: str
    completeness_status: Literal["complete", "partial"]
    missing_required_groups: list[str] = Field(default_factory=list)
    artifact_groups: WorkspaceArtifactGroups
    files: list[WorkspaceFileRecord]


class WorkspaceArchiveIncompleteError(ValueError):
    def __init__(self, missing_required_groups: list[str]) -> None:
        self.missing_required_groups = tuple(missing_required_groups)
        super().__init__(
            "passed execution is missing required workspace evidence: "
            + ", ".join(missing_required_groups)
        )


def runtime_versions() -> dict[str, str]:
    """Snapshot the numerical runtime at execution time, never from the downloader."""
    versions = {"python": platform.python_version()}
    for name in ("numpy", "scipy", "openpyxl", "pandas", "pydantic"):
        try:
            versions[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            continue
    return versions


def publication_files_sha256(work_dir: Path) -> dict[str, str]:
    """Freeze the public evidence before writing its publication receipt."""
    result = {}
    for path in _workspace_files(work_dir):
        name = path.relative_to(work_dir).as_posix()
        if name in {"guidance.md", "guidance_context.json", "guidance_audit_report.json"}:
            continue
        with path.open("rb") as stream:
            result[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    return result


def unpublished_guidance(task: dict) -> bool:
    return (task.get("task_type") in {"guidance", "writing"}
            and task.get("status") not in {"completed", "partial", "blocked"})


def _publication_issues(
    work_dir: Path, digests: dict[str, str], task_id: str | None, task_status: str | None,
) -> list[str]:
    path = work_dir / "guidance_audit_report.json"
    audit = _read_json(path)
    task = _read_json(work_dir / "task_info.json") or {}
    if unpublished_guidance(task):
        return ["task_status"]
    # A preflight diagnostic may stop before any solver runtime exists.
    # The receipt below checks every file that actually existed at publication.
    if task.get("requires_guidance_receipt") and (not audit or not audit.get("published_files_sha256")):
        return ["verification_reports"]
    if audit is None:
        return ["verification_reports"] if path.exists() or "workspace_runtime.json" in digests else []
    missing = []
    current_task = "published_files_sha256" in audit or (
        task_status in {"completed", "partial", "blocked"} and "workspace_runtime.json" in digests
    )
    if "guidance_sha256" in audit or "publication_status" in audit or current_task:
        if not audit.get("guidance_sha256") or audit["guidance_sha256"] != digests.get("guidance.md"):
            missing.append("guidance")
        if task_status == "completed" and (
            audit.get("status") != "PASS" or audit.get("publication_status") != "verified"
        ):
            missing.append("verification_reports")
        if current_task and task_status in {"partial", "blocked"} and audit.get("publication_status") != task_status:
            missing.append("verification_reports")
    if task_id is not None and ("task_id" in audit or current_task) and task_id != audit.get("task_id"):
        missing.append("task_id")
    snapshots = audit.get("published_files_sha256", {})
    if not isinstance(snapshots, dict) or (current_task and not snapshots):
        return [*missing, "verification_reports"]
    if current_task:
        # An unknown attachment must not become part of a signed-off task
        # simply because it appeared on disk after publication.
        extra = digests.keys() - snapshots.keys() - {"guidance.md", "guidance_context.json", "guidance_audit_report.json"}
        for name in extra:
            missing.append("original_inputs" if name.startswith(("inputs/", "data/", "source_bundle/"))
                           else "verification_reports")
    for name, expected in snapshots.items():
        if isinstance(expected, str) and expected == digests.get(name):
            continue
        if name.startswith(("inputs/", "data/", "source_bundle/")):
            missing.append("original_inputs")
        elif name in ("approved_model_ir.json", "model_ir.json"):
            missing.append("model_ir")
        elif name in ("model_review.json", "model_review_submission.json", "revision_request.json"):
            missing.append("model_reviews")
        else:
            missing.append("verification_reports")
    return missing


def validate_publication(
    work_dir: Path, *, task_id: str | None = None, task_status: str | None = None,
) -> None:
    digests = publication_files_sha256(work_dir)
    guidance = work_dir / "guidance.md"
    if guidance.is_file() and not guidance.is_symlink():
        with guidance.open("rb") as stream:
            digests["guidance.md"] = hashlib.file_digest(stream, "sha256").hexdigest()
    missing = _publication_issues(work_dir, digests, task_id, task_status)
    if missing:
        raise WorkspaceArchiveIncompleteError(list(dict.fromkeys(missing)))


def _document_directory(workspaces: Path, name: str) -> Path:
    parent = workspaces / name
    if (not name or parent.name != name or parent.is_symlink()
            or parent.resolve().parent != workspaces.resolve()):
        raise ValueError("invalid document directory")
    return parent


def validate_revision_source(workspaces: Path, origin: dict, paper: str) -> None:
    """Re-open the original audit instead of trusting a previous polish task."""
    from app.artifacts.document_validation import FinalizationValidationError, validate_guidance_wording

    try:
        owner = origin["task_id"]
        parent = _document_directory(workspaces, owner)
        task = _read_json(parent / "task_info.json") or {}
        audit_path = parent / "guidance_audit_report.json"
        if (task.get("task_id") != owner or task.get("task_type") not in {"guidance", "writing"}
                or task.get("status") not in {"completed", "partial", "blocked"}
                or task.get("status") != origin["status"] or audit_path.is_symlink()
                or hashlib.sha256(audit_path.read_bytes()).hexdigest() != origin["audit_sha256"]
                or not (_read_json(audit_path) or {}).get("published_files_sha256")):
            raise ValueError("original receipt changed")
        validate_publication(parent, task_id=owner, task_status=origin["status"])
        report = (parent / "guidance.md").read_bytes()
        if hashlib.sha256(report).hexdigest() != origin["guidance_sha256"]:
            raise ValueError("original publication changed")
        validate_guidance_wording(report.decode("utf-8"), paper)
    except (OSError, ValueError, TypeError, LookupError) as exc:
        raise FinalizationValidationError(
            "原报告、来源或证据已变化，请重新核验原任务，必要时重新建模。",
            error_code="POLISH_SOURCE_CHANGED",
        ) from exc


def guidance_revision(task: dict) -> bool:
    return "guidance_origin" in task or "revision_sha256" in task or (
        task.get("task_type") == "polish" and bool(task.get("requires_guidance_receipt"))
    )


def revision_bytes(root: Path, task: dict, *, expected: str | None = None) -> bytes:
    """Check the actual exported Markdown before completion and on every subsequent read."""
    path = root / "res.md"
    try:
        if path.is_symlink() or root.is_symlink():
            raise ValueError("unexpected document path")
        raw = path.read_bytes()
        text = raw.decode("utf-8").replace("\r\n", "\n")
        origin = task["guidance_origin"]
        if expected is not None:
            if text != expected.replace("\r\n", "\n").strip("\n") + "\n":
                raise ValueError("changed export")
        else:
            stored = _read_json(root / "task_info.json") or {}
            for record in (stored, task):
                if (record.get("task_id") != root.name or record.get("task_type") != "polish"
                        or record.get("status") != "completed" or record.get("guidance_origin") != origin
                        or record.get("revision_sha256") != hashlib.sha256(raw).hexdigest()):
                    raise ValueError("missing or invalid revision receipt")
        validate_revision_source(root.parent, origin, text)
        return raw
    except (OSError, ValueError, TypeError, LookupError) as exc:
        raise WorkspaceArchiveIncompleteError(["revision", "guidance"]) from exc


def validate_revision_input(root: Path, task: dict) -> None:
    """The user must see and send exactly the publication selected in the revision form."""
    from app.artifacts.document_validation import FinalizationValidationError

    try:
        origin = task["guidance_origin"]
        selected = task["parent_task_id"]
        parent = _document_directory(root.parent, selected)
        if parent == root:
            raise ValueError("invalid parent")
        if selected == origin["task_id"]:
            raw = (parent / "guidance.md").read_bytes()
            validate_revision_source(root.parent, origin, raw.decode("utf-8"))
        else:
            previous = _read_json(parent / "task_info.json") or {}
            if previous.get("guidance_origin") != origin:
                raise ValueError("different original publication")
            raw = revision_bytes(parent, previous)
        if raw.decode("utf-8").replace("\r\n", "\n") != task["paper_content"]:
            raise ValueError("changed source")
    except (OSError, ValueError, TypeError, LookupError) as exc:
        raise FinalizationValidationError(
            "原报告、所选版本或证据已变化，请重新核验原任务后提交。",
            error_code="POLISH_SOURCE_CHANGED",
        ) from exc


def workspace_manifest(
    task_id: str, work_dir: Path, records: list[WorkspaceFileRecord], *, task_status: str | None,
) -> WorkspaceArchiveManifest:
    digests = {record.path: record.sha256 for record in records}
    execution = _read_json(work_dir / "execution_manifest.json") or {}
    status = execution.get("status")
    execution_status = status if isinstance(status, str) and status else "unknown"
    groups, operator_versions_complete = _artifact_groups(work_dir, list(digests))
    missing = _missing_required_groups(groups, operator_versions_complete)
    publication_issues = _publication_issues(work_dir, digests, task_id, task_status)
    missing.extend(publication_issues)
    if task_status == "completed" and execution_status != "passed":
        missing.append("execution_manifest")
    if not _figures_complete(work_dir, groups, digests):
        missing.append("figures")
    for field, group in (("source_files_sha256", "original_inputs"), ("input_files_sha256", "original_inputs"),
                         ("output_files_sha256", "execution_outputs")):
        snapshots = execution.get(field, {})
        if not _snapshots_match(snapshots, digests):
            missing.append(group)
    declared = execution.get("generated_files", [])
    if not isinstance(declared, list) or any(not isinstance(path, str) or path not in digests for path in declared):
        missing.append("execution_outputs")
    missing = list(dict.fromkeys(missing))
    if publication_issues or (missing and (execution_status == "passed" or task_status == "completed")):
        raise WorkspaceArchiveIncompleteError(missing)

    return WorkspaceArchiveManifest(
        task_id=task_id,
        task_status=task_status or "unknown",
        runtime_versions=(_read_json(work_dir / "workspace_runtime.json") or {})
        if "workspace_runtime.json" in digests else {},
        guidance_sha256=digests.get("guidance.md"),
        execution_status=execution_status,
        completeness_status="complete" if not missing else "partial",
        missing_required_groups=missing,
        artifact_groups=groups,
        files=records,
    )


def build_workspace_archive(task_id: str, work_dir: Path, *, task_status: str | None = None) -> Path:
    archive_path = _temporary_archive_path(task_id)
    try:
        with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            records = []
            for path in _workspace_files(work_dir):
                name = path.relative_to(work_dir).as_posix()
                digest = hashlib.sha256()
                size = 0
                with path.open("rb") as source, archive.open(name, "w") as target:
                    for chunk in iter(lambda: source.read(1024 * 1024), b""):
                        target.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
                records.append(WorkspaceFileRecord(path=name, size_bytes=size, sha256=digest.hexdigest()))
            manifest = workspace_manifest(task_id, work_dir, records, task_status=task_status)
            # Like the evidence entries, use ZipInfo's fixed timestamp. Passing a filename to
            # writestr() stamps the download time and invalidates a previously saved ZIP digest.
            archive.writestr(
                zipfile.ZipInfo("workspace_manifest.json"), manifest.model_dump_json(indent=2),
                compress_type=zipfile.ZIP_DEFLATED,
            )
    except Exception:
        archive_path.unlink(missing_ok=True)
        raise
    return archive_path


# Never export private recovery caches, request traces, task settings or local logs.
_PUBLIC_FILES = {
    "offline_example.json",
    "input_catalog.json", "evidence_profile.json", "problem_spec.json", "problem_spec_original.json",
    "problem_spec_initial.json", "source_resolution.json", "source_adjudication.json", "source_preflight.json",
    "model_ir.json", "model_ir_initial.json", "approved_model_ir.json", "approved_model_ir_initial.json",
    "model_review.json", "model_review_submission.json", "revision_request.json", "compilation_result.json",
    "execution_plan.json", "execution_manifest.json", "workspace_runtime.json", "notebook.ipynb",
    "parameter_registry.json", "result_registry.json", "figure_registry.json", "problem_contract.json",
    "verification_report.json", "guidance_audit_report.json", "guidance.md", "guidance_context.json",
}
_PUBLIC_DIRS = {"data", "inputs", "source_bundle", "figures", "code", "tables"}


def is_workspace_artifact(name: str) -> bool:
    path = PurePosixPath(name)
    if len(path.parts) < 2:
        return name in _PUBLIC_FILES
    return (
        path.parts[0] in _PUBLIC_DIRS
        and not any(part.startswith(".") for part in path.parts)
        and path.suffix.lower() not in {".key", ".pem", ".env", ".p12", ".pfx"}
        and path.name.lower() not in {"config.json", "settings.json", "credentials.json", "secrets.json"}
    )


def _workspace_files(work_dir: Path) -> list[Path]:
    root = work_dir.resolve()
    files: list[Path] = []
    for path in sorted(work_dir.rglob("*")):
        if not is_workspace_artifact(path.relative_to(work_dir).as_posix()):
            continue
        if path.is_symlink() or not path.is_file():
            continue
        try:
            path.resolve().relative_to(root)
        except ValueError:
            continue
        files.append(path)
    return files


def _artifact_groups(
    work_dir: Path,
    relative_paths: list[str],
) -> tuple[WorkspaceArtifactGroups, bool]:
    available = set(relative_paths)
    original_inputs = sorted(
        path
        for path in relative_paths
        if path.split("/", 1)[0] in {"data", "inputs", "source_bundle"}
    )
    input_catalog = ["input_catalog.json"] if "input_catalog.json" in available else []
    evidence_profile = ["evidence_profile.json"] if "evidence_profile.json" in available else []
    fact_traceability = sorted(available & {
        "approved_model_ir.json",
        "problem_spec.json",
    })
    model_ir = sorted(available & {
        "model_ir.json",
        "model_ir_initial.json",
        "approved_model_ir.json",
    })
    model_reviews = sorted(available & {
        "model_review.json",
        "model_review_submission.json",
        "revision_request.json",
    })
    execution_plan = ["execution_plan.json"] if "execution_plan.json" in available else []
    operator_versions, versions_complete = _operator_versions(work_dir / "execution_plan.json")
    code_exports = sorted(
        path
        for path in relative_paths
        if path == "notebook.ipynb" or path.startswith("code/")
    )
    registries = sorted(available & {
        "parameter_registry.json",
        "result_registry.json",
        "figure_registry.json",
    })
    verification_reports = sorted(available & {
        "verification_report.json",
        "guidance_audit_report.json",
    })
    figures = sorted(
        path
        for path in relative_paths
        if path.startswith("figures/")
        and Path(path).suffix.lower() in {".png", ".jpg", ".jpeg", ".svg", ".webp", ".pdf"}
    )
    guidance = ["guidance.md"] if "guidance.md" in available else []
    return WorkspaceArtifactGroups(
        original_inputs=original_inputs,
        input_catalog=input_catalog,
        evidence_profile=evidence_profile,
        fact_traceability=fact_traceability,
        model_ir=model_ir,
        model_reviews=model_reviews,
        execution_plan=execution_plan,
        execution_manifest=["execution_manifest.json"] if "execution_manifest.json" in available else [],
        operator_versions=operator_versions,
        code_exports=code_exports,
        registries=registries,
        verification_reports=verification_reports,
        figures=figures,
        guidance=guidance,
    ), versions_complete


def _operator_versions(path: Path) -> tuple[list[OperatorVersionRecord], bool]:
    payload = _read_json(path)
    if payload is None:
        return [], False
    graph = payload.get("graph")
    nodes = graph.get("nodes") if isinstance(graph, dict) else None
    if not isinstance(nodes, list):
        return [], False
    records: list[OperatorVersionRecord] = []
    for node in nodes:
        if not isinstance(node, dict):
            return records, False
        node_id = node.get("node_id")
        operator_id = node.get("operator_id")
        version = node.get("operator_version")
        if not all(isinstance(value, str) and value.strip() for value in (node_id, operator_id, version)):
            return records, False
        records.append(OperatorVersionRecord(
            node_id=node_id,
            operator_id=operator_id,
            version=version,
        ))
    return records, True


def _missing_required_groups(
    groups: WorkspaceArtifactGroups,
    operator_versions_complete: bool,
) -> list[str]:
    missing: list[str] = []
    if not groups.original_inputs:
        missing.append("original_inputs")
    if groups.input_catalog != ["input_catalog.json"]:
        missing.append("input_catalog")
    if groups.evidence_profile != ["evidence_profile.json"]:
        missing.append("evidence_profile")
    if groups.fact_traceability != ["approved_model_ir.json", "problem_spec.json"]:
        missing.append("fact_traceability")
    if not {"model_ir.json", "approved_model_ir.json"}.issubset(groups.model_ir):
        missing.append("model_ir")
    if not {"model_review.json", "model_review_submission.json"}.issubset(
        groups.model_reviews
    ):
        missing.append("model_reviews")
    if groups.execution_plan != ["execution_plan.json"]:
        missing.append("execution_plan")
    if not operator_versions_complete:
        missing.append("operator_versions")
    if not groups.code_exports:
        missing.append("code_exports")
    if set(groups.registries) != {
        "parameter_registry.json",
        "result_registry.json",
        "figure_registry.json",
    }:
        missing.append("registries")
    if set(groups.verification_reports) != {
        "verification_report.json",
        "guidance_audit_report.json",
    }:
        missing.append("verification_reports")
    if groups.guidance != ["guidance.md"]:
        missing.append("guidance")
    return missing


def _figures_complete(root: Path, groups: WorkspaceArtifactGroups, files: dict[str, str]) -> bool:
    registry = _read_json(root / "figure_registry.json") or {}
    figures = registry.get("figures")
    if not isinstance(figures, list):
        return False
    summary = registry.get("summary", {})
    if not isinstance(summary, dict) or summary.get("total_count", len(figures)) != len(figures):
        return False
    registered = set()
    for entry in figures:
        path = entry.get("path") if isinstance(entry, dict) else None
        if not isinstance(path, str) or not path or path not in files:
            return False
        registered.add(path)
    groups.figures = sorted(set(groups.figures) | registered)
    report = _read_json(root / "verification_report.json") or {}
    refs = report.get("artifact_refs", {})
    if not isinstance(refs, dict):
        return False
    if "figures" in refs:
        if not isinstance(refs["figures"], list):
            return False
        for entry in refs["figures"]:
            path = entry.get("path") if isinstance(entry, dict) else entry
            if not isinstance(path, str) or path not in registered:
                return False
    contract = _read_json(root / "problem_contract.json") or {}
    if contract.get("paper_requires_figures") is True and not registered:
        return False
    plan = _read_json(root / "execution_plan.json") or {}
    graph = plan.get("graph")
    nodes = graph.get("nodes") if isinstance(graph, dict) else None
    if not isinstance(nodes, list):
        return False
    for node in nodes:
        if isinstance(node, dict) and node.get("operator_id") == "plot.xy_evidence":
            parameters = node.get("parameters")
            planned_path = parameters.get("path") if isinstance(parameters, dict) else None
            if not isinstance(planned_path, str) or planned_path not in registered:
                return False
    return True


def _snapshots_match(snapshots: object, digests: dict[str, str]) -> bool:
    if not isinstance(snapshots, dict):
        return False
    for reference, expected in snapshots.items():
        # Source citations may address a paragraph in a registered file.
        path = PurePosixPath(reference.partition("#")[0].replace("\\", "/")).as_posix()
        if not isinstance(expected, str) or digests.get(path) != expected:
            return False
    return True


def _read_json(path: Path) -> dict | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _temporary_archive_path(task_id: str) -> Path:
    handle = tempfile.NamedTemporaryFile(
        prefix=f"{task_id}-workspace-",
        suffix=".zip",
        delete=False,
    )
    path = Path(handle.name)
    handle.close()
    return path
