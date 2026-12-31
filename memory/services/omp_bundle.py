"""Read an Open Memory Protocol bundle: an archive of a manifest and record files.

A bundle is a zip or tar holding ``manifest.json`` and the JSON Lines files it
lists. It is read in memory and never unpacked to disk, and it becomes the
same single-file form a pasted export has, so one import path handles both.
"""

import hashlib
import json
import tarfile
import zipfile
from pathlib import PurePosixPath
from typing import Any, BinaryIO, Dict, List

from memory.constants import OMP_BUNDLE_MAX_BYTES
from memory.models import MemoryImportRun
from memory.services.omp_import import OmpImportError, import_archive

_MANIFEST = "manifest.json"
_RECORD_SUFFIXES = frozenset({".json", ".jsonl"})
_RECORD_KINDS = ("tombstones", "memories")


def import_bundle(user, upload: BinaryIO) -> MemoryImportRun:
    """Import an uploaded bundle and return the run with its receipt."""
    return import_archive(user, read_bundle(upload))


def read_bundle(upload: BinaryIO) -> Dict[str, Any]:
    """The bundle as one file: its manifest with the records beside it."""
    members = _members(upload)
    manifests = [name for name in members if PurePosixPath(name).name == _MANIFEST]
    if not manifests:
        raise OmpImportError("The archive has no manifest.json.")
    # A zipped folder puts everything one level down, so the shallowest wins.
    root = min(manifests, key=len)
    manifest = _json(members[root], _MANIFEST)
    files = manifest.get("files") if isinstance(manifest, dict) else None
    if not isinstance(files, list):
        raise OmpImportError("The manifest does not list its record files.")

    folder = PurePosixPath(root).parent
    records: Dict[str, List[Any]] = {kind: [] for kind in _RECORD_KINDS}
    for entry in files:
        kind = entry.get("kind") if isinstance(entry, dict) else None
        # Bodies carried by reference are not read: a memory that points to
        # one is refused on its own, with a reason.
        if kind not in records:
            continue
        path = entry.get("path")
        data = members.get(str(folder / path)) if isinstance(path, str) else None
        if data is None:
            raise OmpImportError(f"The manifest lists {path!r}, which is missing.")
        checksum = entry.get("checksum")
        if (
            isinstance(checksum, str)
            and checksum.startswith("sha256:")
            and checksum != f"sha256:{hashlib.sha256(data).hexdigest()}"
        ):
            raise OmpImportError(f"{path} does not match its checksum.")
        lines = [_json(line, path) for line in data.splitlines() if line.strip()]
        if entry.get("count") != len(lines):
            raise OmpImportError(
                f"{path} holds {len(lines)} records, not the "
                f"{entry.get('count')} the manifest lists."
            )
        records[kind] += lines

    header = {key: value for key, value in manifest.items() if key != "files"}
    return {**header, **records}


def _members(upload: BinaryIO) -> Dict[str, bytes]:
    """The archive's JSON files by path, within the size limit."""
    if zipfile.is_zipfile(upload):
        upload.seek(0)
        with zipfile.ZipFile(upload) as archive:
            wanted = [
                info
                for info in archive.infolist()
                if not info.is_dir() and _is_record_file(info.filename)
            ]
            _check_size(sum(info.file_size for info in wanted))
            return {_clean(info.filename): archive.read(info) for info in wanted}
    upload.seek(0)
    try:
        with tarfile.open(fileobj=upload, mode="r:*") as archive:
            wanted = [
                member
                for member in archive.getmembers()
                if member.isfile() and _is_record_file(member.name)
            ]
            _check_size(sum(member.size for member in wanted))
            return {
                _clean(member.name): archive.extractfile(member).read()
                for member in wanted
            }
    except tarfile.ReadError as error:
        raise OmpImportError("This is not a zip or tar archive.") from error


def _is_record_file(name: str) -> bool:
    return PurePosixPath(name).suffix in _RECORD_SUFFIXES


def _clean(name: str) -> str:
    return PurePosixPath(name).as_posix()


def _check_size(total: int) -> None:
    if total > OMP_BUNDLE_MAX_BYTES:
        raise OmpImportError(
            f"The archive unpacks to {total // (1024 * 1024)} MB; the limit is "
            f"{OMP_BUNDLE_MAX_BYTES // (1024 * 1024)} MB."
        )


def _json(data: bytes, name: str) -> Any:
    try:
        return json.loads(data)
    except ValueError as error:
        raise OmpImportError(f"{name} is not valid JSON.") from error
