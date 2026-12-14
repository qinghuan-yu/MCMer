"""上传源材料解析服务。"""
from __future__ import annotations

import hashlib
import os
import posixpath
import re
import shutil
import zipfile
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from typing import Any

from app.artifacts.input_catalog import build_input_catalog


QUESTION_SOURCE_EXTENSIONS = {".pdf", ".docx", ".txt", ".md"}
PAPER_SOURCE_EXTENSIONS = {".zip", ".md", ".docx", ".pdf"}
SUPPLEMENTARY_EXTENSIONS = {
    ".csv",
    ".xlsx",
    ".xls",
    ".json",
    ".txt",
    ".dat",
    ".tsv",
    ".md",
    ".png",
    ".jpg",
    ".jpeg",
    ".svg",
    ".webp",
}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".svg", ".webp", ".gif", ".bmp"}
MARKDOWN_IMAGE_PATTERN = re.compile(r"!\[[^\]]*\]\(([^)]+)\)")

PRIMARY_QUESTION_HINTS = ("problem", "question", "题目", "原题", "赛题")
SECONDARY_QUESTION_HINTS = ("附录", "appendix", "术语", "说明")
PASTED_QUESTION_PATH = Path("inputs/form/question.txt")


class SourceIngestError(RuntimeError):
    """源材料解析失败。"""


def upload_path(root: Path, filename: str, purpose: str) -> Path:
    name = PureWindowsPath(filename)
    if (not filename or name.name != filename or name.is_reserved() or any(c in filename for c in ':/\\\0<>|"*?')
            or filename.endswith((" ", "."))):
        raise ValueError("文件名无效，请使用不含路径的普通文件名。")
    folder = {"question_source": "inputs/question", "paper_source": "inputs/paper",
              "supplementary_data": "data", "data": "data"}.get(purpose)
    if not folder:
        raise ValueError("附件用途无效。")
    return root / folder / filename


def pending_inputs(task: dict) -> dict:
    """Only a fresh receipt can satisfy a declared replacement, even if an old file was copied."""
    root = Path(task["work_dir"])
    missing = []
    for item in task.get("expected_uploads", []):
        path = upload_path(root, **item)
        digest = task.get("upload_receipts", {}).get(item["filename"])
        if digest and path.is_file() and not path.is_symlink():
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() == digest:
                    continue
        missing.append(item)
    polish = task.get("task_type") == "polish"
    primary = task.get("source_paper_file" if polish else "source_question_file") or ""
    input_error = ""
    question = ""
    if polish:
        from app.artifacts.workspace_archive import guidance_revision, validate_revision_input
        from app.core.workflow_runtime import _resolve_question

        question = _resolve_question(task)
        if guidance_revision(task):
            try:
                validate_revision_input(root, task)
            except ValueError as exc:
                input_error = str(exc)
    else:
        try:
            question = guidance_question_text(task)
            if primary and not any(item["purpose"] == "question_source" for item in missing):
                _check_pending_source(task, root, Path(primary))
        except (SourceIngestError, OSError, ValueError):
            input_error = "题面原件或来源目录缺失，或与已登记的摘要不符。请核对原件后重新提交。"
    content = task.get("paper_content") if polish else question
    needs_source = not str(content or "").strip() or (bool(primary) and not Path(primary).is_file())
    return {
        "ready": not missing and not needs_source and not input_error,
        "input_error": input_error,
        "primary": Path(primary).name if primary else "",
        "question": question,
        "paper_content": task.get("paper_content", "") if polish and not input_error else "",
        "polishing_requirements": (task.get("polishing_requirements") or task.get("feedback", "")) if polish else "",
        "files": sorted(p.name for p in (root / "data").glob("*") if p.is_file() and not p.is_symlink()),
        "missing_uploads": missing,
        "needs_source": needs_source,
        "offline_example": task.get("offline_example", ""),
    }


def _check_pending_source(task: dict, root: Path, source: Path) -> None:
    """The decomposition stage uses both the reviewed text and this catalog."""
    from app.artifacts.input_catalog import InputCatalog

    raw = (root / "input_catalog.json").read_bytes()
    digest = task.get("input_catalog_sha256")
    if digest and hashlib.sha256(raw).hexdigest() != digest:
        raise SourceIngestError("题面目录摘要不一致。")
    catalog = InputCatalog.model_validate_json(raw)
    if source.is_symlink() or source.resolve().relative_to(root.resolve()).as_posix() != catalog.source_file:
        raise SourceIngestError("题面原件与目录不匹配。")
    with source.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != catalog.source_sha256:
            raise SourceIngestError("题面原件摘要不一致。")


def _safe_extract_zip(zip_path: str, dest_dir: str) -> None:
    dest_root = Path(dest_dir).resolve()
    with zipfile.ZipFile(zip_path, "r") as archive:
        for member in archive.infolist():
            member_path = (dest_root / member.filename).resolve()
            if not str(member_path).startswith(str(dest_root)):
                raise SourceIngestError("压缩包包含非法路径")
        archive.extractall(dest_root)


def _extract_pdf_text(filepath: str) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise SourceIngestError("缺少 pypdf，无法解析 PDF") from exc

    try:
        reader = PdfReader(filepath)
        parts = [(page.extract_text() or "").strip() for page in reader.pages]
    except Exception as exc:
        raise SourceIngestError(f"PDF 解析失败: {exc}") from exc

    text = "\n\n".join(part for part in parts if part)
    if not text.strip():
        raise SourceIngestError("PDF 未提取到可用文本")
    return text


def _extract_docx_text(filepath: str) -> str:
    try:
        from docx import Document
    except ImportError as exc:
        raise SourceIngestError("缺少 python-docx，无法解析 DOCX") from exc

    try:
        document = Document(filepath)
    except Exception as exc:
        raise SourceIngestError(f"DOCX 解析失败: {exc}") from exc

    lines: list[str] = []
    for paragraph in document.paragraphs:
        content = paragraph.text.strip()
        if content:
            lines.append(content)

    for table in document.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
            if cells:
                lines.append(" | ".join(cells))

    text = "\n".join(lines).strip()
    if not text:
        raise SourceIngestError("DOCX 未提取到可用文本")
    return text


def _read_text_like_file(filepath: str) -> str:
    ext = Path(filepath).suffix.lower()
    if ext == ".pdf":
        return _extract_pdf_text(filepath)
    if ext == ".docx":
        return _extract_docx_text(filepath)

    try:
        return Path(filepath).read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise SourceIngestError("文件含无效文本，请转成 UTF-8 后重新上传。") from exc
    except Exception as exc:
        raise SourceIngestError(f"文件读取失败: {exc}") from exc


def _pick_primary_markdown(bundle_dir: Path) -> Path:
    preferred_names = ["res.md", "paper.md", "main.md", "index.md", "README.md"]
    markdown_files = sorted(bundle_dir.rglob("*.md"))
    if not markdown_files:
        raise SourceIngestError("压缩包中未找到 Markdown 文档")

    for preferred in preferred_names:
        for candidate in markdown_files:
            if candidate.name.lower() == preferred.lower():
                return candidate
    return markdown_files[0]


def _normalize_markdown_refs(markdown_text: str, markdown_path: Path, bundle_dir: Path, bundle_prefix: str) -> tuple[str, list[str]]:
    referenced_assets: list[str] = []

    def replace(match: re.Match[str]) -> str:
        raw_path = match.group(1).strip()
        if not raw_path or raw_path.startswith(("http://", "https://", "data:", "#")):
            return match.group(0)

        candidate = raw_path.split("?", 1)[0].split("#", 1)[0].strip()
        resolved = (markdown_path.parent / candidate).resolve()
        try:
            relative_in_bundle = resolved.relative_to(bundle_dir.resolve()).as_posix()
        except ValueError:
            return match.group(0)

        normalized = posixpath.join(bundle_prefix, relative_in_bundle)
        referenced_assets.append(normalized)
        return match.group(0).replace(raw_path, normalized)

    normalized_text = MARKDOWN_IMAGE_PATTERN.sub(replace, markdown_text)
    return normalized_text, referenced_assets


def _build_image_manifest(bundle_dir: Path, bundle_prefix: str, referenced_assets: set[str]) -> list[dict[str, Any]]:
    manifest: list[dict[str, Any]] = []
    for image_path in sorted(bundle_dir.rglob("*")):
        if not image_path.is_file() or image_path.suffix.lower() not in IMAGE_EXTENSIONS:
            continue

        relative_path = image_path.relative_to(bundle_dir).as_posix()
        normalized = posixpath.join(bundle_prefix, relative_path)
        manifest.append(
            {
                "path": normalized,
                "filename": image_path.name,
                "size_kb": round(image_path.stat().st_size / 1024, 1),
                "referenced": normalized in referenced_assets,
            }
        )
    return manifest


def _score_question_source(path: str, text: str = "") -> int:
    filename = Path(path).stem.lower()
    lowered_text = (text or "").strip().lower()
    score = 0

    if any(token in filename for token in PRIMARY_QUESTION_HINTS):
        score += 10
    if any(token in filename for token in SECONDARY_QUESTION_HINTS):
        score -= 10

    if any(token in lowered_text for token in ("问题一", "问题二", "问题三", "题目", "背景", "赛题")):
        score += 3
    if lowered_text.startswith("附录") or "附录1" in lowered_text:
        score -= 3

    return score


def validate_question_text(text: str) -> str:
    text = text.removeprefix("\ufeff").strip()
    if not text or "\x00" in text or "\ufffd" in text:
        raise SourceIngestError("题面为空或存在无法读取的字符，请核对原件或重新粘贴。")
    return text


def ingest_question_source(saved_path: str, task: dict, *, staging_root: Path | None = None) -> dict[str, Any]:
    root = Path(task["work_dir"])
    source = Path(saved_path)
    if staging_root is not None:
        source = staging_root / source.relative_to(root)
    text = validate_question_text(_read_text_like_file(str(source)))
    updates: dict[str, Any] = {}
    current_source_file = str(task.get("source_question_file") or "").strip()
    previous_text = str(task.get("source_question_text") or "").strip()
    current_score = _score_question_source(current_source_file, previous_text) if current_source_file else -10**9
    new_score = _score_question_source(saved_path, text)

    pasted = root / PASTED_QUESTION_PATH
    if (not current_source_file or Path(current_source_file) in {pasted, Path(saved_path)}
            or new_score >= current_score):
        build_input_catalog(
            source,
            work_dir=staging_root or root,
            extracted_text=text,
        )
        updates.update({
            "source_question_text": text,
            "source_question_file": saved_path,
            "input_catalog_ref": "input_catalog.json",
            "input_catalog_sha256": hashlib.sha256(((staging_root or root) / "input_catalog.json").read_bytes()).hexdigest(),
        })
        if task.get("pasted_question_sha256") or str(task.get("source_question") or "").strip() == previous_text:
            updates["source_question"] = text
        if not task.get("pasted_question_sha256") and str(task.get("question") or "").strip() == previous_text:
            updates["question"] = text
    return updates


def save_question_upload(filepath: str, content: bytes, task: dict) -> dict[str, Any]:
    """Validate the bytes and build their catalog before replacing either original."""
    target = Path(filepath)
    if target.suffix.lower() not in QUESTION_SOURCE_EXTENSIONS:
        raise SourceIngestError("题面请使用 TXT、MD、DOCX 或可提取文本的 PDF。")
    root = Path(task["work_dir"])
    with TemporaryDirectory(dir=root) as temp:
        staging = Path(temp)
        source = staging / target.relative_to(root)
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(content)
        try:
            updates = ingest_question_source(filepath, task, staging_root=staging)
        except (SourceIngestError, OSError):
            raise
        except Exception as exc:
            raise SourceIngestError("题面无法解析，请检查文档内容，或粘贴题面文字。") from exc
        target.parent.mkdir(parents=True, exist_ok=True)
        backup = staging / "previous"
        if updates and target.exists():
            shutil.copyfile(target, backup)
        source.replace(target)
        if updates:
            try:
                (staging / "input_catalog.json").replace(root / "input_catalog.json")
            except OSError:
                if backup.exists():
                    backup.replace(target)
                else:
                    target.unlink()
                raise
        return updates


def ingest_pasted_question(task: dict) -> dict[str, Any]:
    text = task.get("source_question") or task.get("question") or ""
    if not text.strip() or task.get("source_question_file") or task.get("input_catalog_ref"):
        return {}
    root = Path(task["work_dir"])
    if (root / "input_catalog.json").exists() or (root / "source_preflight.json").exists():
        return {}
    source = root / PASTED_QUESTION_PATH
    data = text.encode("utf-8")
    source.parent.mkdir(parents=True, exist_ok=True)
    # 旧任务可重试。先写完整原件，再以不可覆盖的方式发布到固定来源路径。
    with TemporaryDirectory(dir=source.parent) as directory:
        staged = Path(directory) / "question.txt"
        staged.write_bytes(data)
        try:
            # Windows rename refuses an existing destination and does not
            # require hard-link privileges. POSIX rename could overwrite it.
            if os.name == "nt":
                os.rename(staged, source)
            else:
                os.link(staged, source)
        except FileExistsError:
            if source.read_bytes() != data:
                raise SourceIngestError("已保存的粘贴题面与任务文字不一致。")
    return {**ingest_question_source(str(source), task), "pasted_question_sha256": hashlib.sha256(data).hexdigest()}


def guidance_question_text(task: dict) -> str:
    question = str(task.get("source_question") or task.get("question") or "").strip()
    digest = task.get("pasted_question_sha256")
    if not digest:
        return question
    data = (Path(task["work_dir"]) / PASTED_QUESTION_PATH).read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise SourceIngestError("粘贴题面原件与登记摘要不一致。")
    # 表单可以附在上传的原题旁。仅所选原件进入事实目录，其余文字保留为用户要求。
    texts = (question, data.decode("utf-8").strip(), str(task.get("question") or "").strip())
    primary, *notes = dict.fromkeys(text.replace("\r\n", "\n") for text in texts if text)
    return "\n\n".join([primary, *(f"用户补充要求（题面事实以来源目录中的原件为准）：\n{text}" for text in notes)])


def ingest_paper_source(saved_path: str, task: dict) -> dict[str, Any]:
    ext = Path(saved_path).suffix.lower()
    if ext == ".zip":
        bundle_dir = Path(task["work_dir"]) / "source_bundle"
        if bundle_dir.exists():
            shutil.rmtree(bundle_dir)
        bundle_dir.mkdir(parents=True, exist_ok=True)

        _safe_extract_zip(saved_path, str(bundle_dir))
        markdown_path = _pick_primary_markdown(bundle_dir)
        raw_markdown = _read_text_like_file(str(markdown_path)).strip()
        normalized_markdown, referenced_assets = _normalize_markdown_refs(
            raw_markdown,
            markdown_path,
            bundle_dir,
            "source_bundle",
        )
        manifest = _build_image_manifest(bundle_dir, "source_bundle", set(referenced_assets))
        return {
            "paper_content": normalized_markdown,
            "source_paper_file": saved_path,
            "source_bundle_dir": str(bundle_dir),
            "source_markdown_file": str(markdown_path),
            "source_image_manifest": manifest,
        }

    paper_text = _read_text_like_file(saved_path).strip()
    updates = {
        "paper_content": paper_text,
        "source_paper_file": saved_path,
        "source_bundle_dir": "",
        "source_markdown_file": saved_path if ext == ".md" else "",
        "source_image_manifest": [],
    }
    return updates


def purpose_for_upload(task_type: str, filename: str, declared_purpose: str = "auto") -> str:
    if declared_purpose and declared_purpose != "auto":
        return declared_purpose

    ext = Path(filename or "").suffix.lower()
    if task_type == "writing" and ext in QUESTION_SOURCE_EXTENSIONS:
        return "question_source"
    if task_type == "polish" and ext in PAPER_SOURCE_EXTENSIONS:
        return "paper_source"
    return "supplementary_data"
