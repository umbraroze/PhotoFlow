#!/usr/bin/python
##########################################################################
# Photo Importinator III: This Time It's Python For Some Reason
##########################################################################
# (c) 2025,2026 Rose Midford.
# Distributed under the MIT license. See the LICENSE file in parent folder
# for the full license terms.

from dataclasses import dataclass
import logging
import lzma
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
from zipfile import BadZipFile, ZipFile, ZipInfo
import zlib

import py7zr
import py7zr.callbacks
from dazzle import *
from rich import print
from rich.progress import Progress, SpinnerColumn, FileSizeColumn, TotalFileSizeColumn, TaskID
from configuration import Configuration

logger = logging.getLogger(__name__)

###### Creating backup archives ##########################################

def archive(source:Path, target:Path):
    """Archive all files under `source` to 7-Zip file `target`.

    TODO: This should probably be a bit more elegant. Yet, since this
    part of the process can't really be made parallel, expressing these
    as photo_processing.Task isn't really feasible. So this is
    really just a helper function at this point.
    """
    backup_source_files = enumerate_source(source)
    total_size = total_source_size(backup_source_files)
    logger.info(f"Backing up {source} to {target}.")
    with py7zr.SevenZipFile(target, 'w') as output_archive, \
        Progress(
            SpinnerColumn(),
            *Progress.get_default_columns(),
            ' | ',
            FileSizeColumn(),
            '/',
            TotalFileSizeColumn()
        ) as bar:
        bar_task = bar.add_task("[yellow]Backing up...", total=total_size)
        for file, size in backup_source_files:
            rel_file = file.relative_to(source)
            logger.info(f"Backing up: {rel_file}")
            logger.debug(f"Full path {file}, size {size} bytes")
            print(f"Backing up: {rel_file}")
            output_archive.write(file, rel_file)
            bar.update(bar_task,advance=size)
    arc_size = os.path.getsize(target)
    ratio = (arc_size / total_size) * 100
    report = f"{len(backup_source_files)} files, " + \
          f"{human_size(total_size)} bytes, " + \
          f"{human_size(arc_size)} compressed ({ratio:.2f}% of original))"
    logger.info(f"Archival complete. {report}")
    success(f"Archival complete. {report}")

###### Unarchiving task ##################################################

@dataclass
class _ArchiveResult:
    """Extraction outcome for a single archive file."""
    total_entries: int = 0
    extracted: int = 0
    skipped: int = 0
    failed: int = 0
    archive_error: bool = False


@dataclass
class UnpackResult:
    """Aggregated outcome of `unpack_all()`."""
    extracted: int = 0
    skipped: int = 0
    failed: int = 0
    archives_processed: int = 0
    archives_deleted: int = 0
    archives_failed: int = 0

    @property
    def has_errors(self) -> bool:
        return self.failed > 0 or self.archives_failed > 0


class _SevenZipProgressCallback(py7zr.callbacks.ExtractCallback):
    """Bridge py7zr extraction callbacks to a Rich progress bar."""

    def __init__(self, bar: Progress, bar_task: TaskID, target_map: dict[str, Path]):
        self._bar = bar
        self._bar_task = bar_task
        self._target_map = target_map
        self.reported: set[str] = set()

    def report_start_preparation(self) -> None:
        pass

    def report_start(self, processing_file_path: str, processing_bytes: str) -> None:
        pass

    def report_update(self, decompressed_bytes: str) -> None:
        pass

    def report_end(self, processing_file_path: str, wrote_bytes: str) -> None:
        key = Path(processing_file_path.replace('\\', '/')).as_posix()
        if key in self._target_map and key not in self.reported:
            self.reported.add(key)
            self._bar.update(self._bar_task, advance=1)

    def report_warning(self, message: str) -> None:
        logger.warning(f"7z unpack warning: {message}")
        warn(message)

    def report_postprocess(self) -> None:
        pass


def _resolve_safe_output_path(source: Path, entry_name: str) -> Path | None:
    """Resolve `entry_name` under `source`, rejecting absolute or escaping paths."""
    normalized = entry_name.replace('\\', '/')
    if not normalized or normalized.startswith('/') or re.match(r'^[A-Za-z]:', normalized):
        return None
    rel = Path(normalized)
    if rel.is_absolute() or '..' in rel.parts:
        return None
    resolved_source = source.resolve()
    resolved_target = (resolved_source / rel).resolve()
    if not resolved_target.is_relative_to(resolved_source) or resolved_target == resolved_source:
        return None
    return source / rel


def _is_zip_symlink(entry: ZipInfo) -> bool:
    """Return True if a ZipInfo entry represents a symbolic link."""
    return stat.S_ISLNK(entry.external_attr >> 16)


def _verify_extracted_file(out_path: Path, expected_size: int) -> str | None:
    """Verify that `out_path` exists as a regular file with `expected_size` bytes."""
    if not out_path.is_file():
        return f"Expected file {out_path} was not created"
    actual_size = out_path.stat().st_size
    if actual_size != expected_size:
        return (
            f"Size mismatch for {out_path}: "
            f"expected {expected_size} bytes, got {actual_size} bytes"
        )
    return None


def _move_verified_file(src: Path, dst: Path) -> None:
    """Move `src` to `dst`, overwriting `dst` if it exists (including across drives)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(src, dst)
    except OSError:
        shutil.copy2(src, dst)
        os.unlink(src)


def _extract_zip_entry(archive_file: ZipFile, entry: ZipInfo, out_path: Path) -> None:
    """Extract a single zip entry via a temp file with CRC verification, then move to `out_path`."""
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(delete=False) as tmp_file:
            tmp_path = Path(tmp_file.name)
            with archive_file.open(entry, 'r') as src_stream:
                shutil.copyfileobj(src_stream, tmp_file)
        _move_verified_file(tmp_path, out_path)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _unpack_zip(file: Path, source: Path, configuration: Configuration) -> _ArchiveResult:
    """Unpack a single .zip archive into `source`."""
    result = _ArchiveResult()
    try:
        with (ZipFile(file, 'r') as archive_file,
              Progress(SpinnerColumn(), *Progress.get_default_columns()) as bar):
            file_entries = [entry for entry in archive_file.infolist() if not entry.is_dir()]
            result.total_entries = len(file_entries)
            if not file_entries:
                warn(f"Archive {file} contains no files.")
                logger.warning(f"Archive {file} contains no files.")
                return result

            bar_task = bar.add_task("[white]Unpacking...", total=len(file_entries))
            for entry in file_entries:
                if _is_zip_symlink(entry):
                    warn(f"Refusing to unpack symlink entry {entry.filename} in {file}")
                    logger.error(f"Refused symlink entry {entry.filename} in {file}")
                    result.failed += 1
                    bar.update(bar_task, advance=1)
                    continue

                out_path = _resolve_safe_output_path(source, entry.filename)
                if out_path is None:
                    warn(f"Refusing to unpack unsafe path {entry.filename} in {file}")
                    logger.error(f"Refused unsafe archive path {entry.filename} in {file}")
                    result.failed += 1
                    bar.update(bar_task, advance=1)
                    continue

                if out_path.exists():
                    if out_path.is_dir():
                        warn(f"Cannot unpack {entry.filename}: target {out_path} is a directory")
                        logger.error(f"Target {out_path} is a directory, cannot extract {entry.filename}")
                        result.failed += 1
                        bar.update(bar_task, advance=1)
                        continue
                    if not configuration.overwrite_target:
                        skip_warn(f"Target file {out_path} already exists")
                        logger.warning(f"Target file {out_path} already exists, skipped")
                        result.skipped += 1
                        bar.update(bar_task, advance=1)
                        continue

                if configuration.dry_run:
                    if out_path.exists():
                        print(f"{Emoji.SKIP} [yellow]Would overwrite: {out_path}[/yellow] (Dry run)")
                        logger.debug(f"Dry run: would have overwritten {out_path}")
                    else:
                        print(f"{Emoji.SKIP} [yellow]Skipped: {out_path}[/yellow] (Dry run)")
                        logger.debug(f"Dry run: would have unpacked {out_path}")
                    bar.update(bar_task, advance=1)
                    continue

                if entry.flag_bits & 0x1:
                    warn(f"Cannot unpack encrypted entry {entry.filename} in {file}")
                    logger.error(f"Encrypted entry {entry.filename} in {file} cannot be unpacked")
                    result.failed += 1
                    bar.update(bar_task, advance=1)
                    continue

                try:
                    _extract_zip_entry(archive_file, entry, out_path)
                except (BadZipFile, RuntimeError, OSError, EOFError, zlib.error) as exc:
                    warn(f"Failed to unpack {entry.filename} from {file}: {exc}")
                    logger.error(f"Failed to unpack {entry.filename} from {file}: {exc}")
                    result.failed += 1
                    bar.update(bar_task, advance=1)
                    continue

                sanity_error = _verify_extracted_file(out_path, entry.file_size)
                if sanity_error is not None:
                    warn(f"Sanity check failed for {out_path}: {sanity_error}")
                    logger.error(f"Sanity check failed for {out_path}: {sanity_error}")
                    result.failed += 1
                else:
                    print(f"{Emoji.SUCCESS} Extracted {out_path}")
                    logger.debug(f"Unpacked {out_path}")
                    result.extracted += 1
                bar.update(bar_task, advance=1)
    except (BadZipFile, OSError, EOFError, zlib.error, RuntimeError) as exc:
        warn(f"Failed to open or read zip archive {file}: {exc}")
        logger.error(f"Failed to open or read zip archive {file}: {exc}")
        result.archive_error = True
    return result


def _unpack_7z(file: Path, source: Path, configuration: Configuration) -> _ArchiveResult:
    """Unpack a single .7z archive into `source`."""
    result = _ArchiveResult()
    try:
        with (py7zr.SevenZipFile(file, 'r') as archive_file,
              Progress(SpinnerColumn(), *Progress.get_default_columns()) as bar):
            if archive_file.needs_password():
                warn(f"Cannot unpack password-protected 7-zip archive {file}")
                logger.error(f"7-zip archive {file} is password-protected")
                result.archive_error = True
                return result

            entries = [info for info in archive_file.list() if info.is_file or info.is_symlink]
            result.total_entries = len(entries)
            if not entries:
                warn(f"Archive {file} contains no files.")
                logger.warning(f"Archive {file} contains no files.")
                return result

            bar_task = bar.add_task("[white]Unpacking...", total=len(entries))
            planned: list[tuple[str, Path, int]] = []

            for info in entries:
                if info.is_symlink:
                    warn(f"Refusing to unpack symlink entry {info.filename} in {file}")
                    logger.error(f"Refused symlink entry {info.filename} in {file}")
                    result.failed += 1
                    bar.update(bar_task, advance=1)
                    continue

                out_path = _resolve_safe_output_path(source, info.filename)
                if out_path is None:
                    warn(f"Refusing to unpack unsafe path {info.filename} in {file}")
                    logger.error(f"Refused unsafe archive path {info.filename} in {file}")
                    result.failed += 1
                    bar.update(bar_task, advance=1)
                    continue

                if out_path.exists():
                    if out_path.is_dir():
                        warn(f"Cannot unpack {info.filename}: target {out_path} is a directory")
                        logger.error(f"Target {out_path} is a directory, cannot extract {info.filename}")
                        result.failed += 1
                        bar.update(bar_task, advance=1)
                        continue
                    if not configuration.overwrite_target:
                        skip_warn(f"Target file {out_path} already exists")
                        logger.warning(f"Target file {out_path} already exists, skipped")
                        result.skipped += 1
                        bar.update(bar_task, advance=1)
                        continue

                if configuration.dry_run:
                    if out_path.exists():
                        print(f"{Emoji.SKIP} [yellow]Would overwrite: {out_path}[/yellow] (Dry run)")
                        logger.debug(f"Dry run: would have overwritten {out_path}")
                    else:
                        print(f"{Emoji.SKIP} [yellow]Skipped: {out_path}[/yellow] (Dry run)")
                        logger.debug(f"Dry run: would have unpacked {out_path}")
                    bar.update(bar_task, advance=1)
                    continue

                planned.append((info.filename, out_path, info.uncompressed))

            if not configuration.dry_run and planned:
                target_names = [name for name, _, _ in planned]
                target_map = {
                    Path(name.replace('\\', '/')).as_posix(): out_path
                    for name, out_path, _ in planned
                }
                callback = _SevenZipProgressCallback(bar, bar_task, target_map)
                with tempfile.TemporaryDirectory() as staging:
                    staging_dir = Path(staging)
                    archive_file.extract(path=staging_dir, targets=target_names, callback=callback)

                    for name, out_path, expected_size in planned:
                        norm_name = Path(name.replace('\\', '/')).as_posix()
                        if norm_name not in callback.reported:
                            bar.update(bar_task, advance=1)
                        staged_path = staging_dir / Path(norm_name)
                        sanity_error = _verify_extracted_file(staged_path, expected_size)
                        if sanity_error is not None:
                            warn(f"Sanity check failed for {out_path}: {sanity_error}")
                            logger.error(f"Sanity check failed for {out_path}: {sanity_error}")
                            result.failed += 1
                            continue
                        try:
                            _move_verified_file(staged_path, out_path)
                        except OSError as exc:
                            warn(f"Failed to move extracted file to {out_path}: {exc}")
                            logger.error(f"Failed to move extracted file to {out_path}: {exc}")
                            result.failed += 1
                            continue
                        final_error = _verify_extracted_file(out_path, expected_size)
                        if final_error is not None:
                            warn(f"Sanity check failed for {out_path}: {final_error}")
                            logger.error(f"Sanity check failed for {out_path}: {final_error}")
                            result.failed += 1
                        else:
                            print(f"{Emoji.SUCCESS} Extracted {out_path}")
                            logger.debug(f"Unpacked {out_path}")
                            result.extracted += 1
    except (
        py7zr.Bad7zFile,
        py7zr.PasswordRequired,
        py7zr.DecompressionError,
        py7zr.UnsupportedCompressionMethodError,
        py7zr.DecompressionBombError,
        py7zr.exceptions.ArchiveError,
        lzma.LZMAError,
        zlib.error,
        EOFError,
        RuntimeError,
        OSError,
    ) as exc:
        warn(f"Failed to unpack 7-zip archive {file}: {exc}")
        logger.error(f"Failed to unpack 7-zip archive {file}: {exc}")
        result.archive_error = True
    return result


def unpack_all(configuration:Configuration) -> UnpackResult:
    """Unarchive all .zip and .7z archives in the target card, per given configuration."""

    summary = UnpackResult()

    # Sanity checks before proceeding
    if not configuration.is_cloud_source():
        logger.error(f"Unpack all: {configuration.camera} is not a cloud source")
        die(f"{configuration.camera} is not a cloud source")

    # Print the configuration
    print_boxed_text("UNPACK")
    print(f" - Camera: {configuration.camera}")
    print(f" - Cloud drive: {Emoji.CLOUD} {configuration.card}")
    if configuration.dry_run:
        print(" - Dry run")
    if configuration.leave_originals:
        print(" - Leave originals")
    if configuration.overwrite_target:
        print(" - Overwrite target files")
    print()

    # Go over each source folder
    for source in configuration.get_source_folders():
        print(f"Source folder: {source}")
        if not source.is_dir():
            logger.error(f"Unarchive all in {source} failed: not a directory")
            die(f"Unarchive all in {source} failed: not a directory")
        for file in sorted(source.iterdir()):
            if not file.is_file():
                continue
            suffix = file.suffix.lower()
            if suffix not in ('.7z', '.zip'):
                continue

            summary.archives_processed += 1
            print(f"Unarchive file: {file}")
            if suffix == '.7z':
                archive_result = _unpack_7z(file, source, configuration)
            else:
                archive_result = _unpack_zip(file, source, configuration)

            summary.extracted += archive_result.extracted
            summary.skipped += archive_result.skipped
            summary.failed += archive_result.failed
            if archive_result.archive_error:
                summary.archives_failed += 1

            # Only remove the original archive when every file in it was extracted and verified.
            if configuration.dry_run:
                logger.debug(f"Dry run: didn't delete original archive {file}")
            elif configuration.leave_originals:
                logger.debug(f"Leaving original archive {file}")
            elif archive_result.archive_error or archive_result.failed > 0:
                warn(f"Keeping original archive {file} because unpacking had errors.")
                logger.warning(f"Kept original archive {file} due to unpacking errors")
            elif archive_result.total_entries == 0:
                warn(f"Keeping original archive {file} because it contained no files.")
                logger.warning(f"Kept empty archive {file}")
            elif archive_result.skipped > 0:
                warn(
                    f"Keeping original archive {file} because {archive_result.skipped} "
                    f"file(s) were skipped (use --overwrite-target to overwrite)."
                )
                logger.warning(
                    f"Kept original archive {file} because {archive_result.skipped} file(s) were skipped"
                )
            elif archive_result.extracted != archive_result.total_entries:
                warn(
                    f"Keeping original archive {file}: extracted {archive_result.extracted} "
                    f"of {archive_result.total_entries} files."
                )
                logger.warning(
                    f"Kept original archive {file}: extracted "
                    f"{archive_result.extracted}/{archive_result.total_entries}"
                )
            else:
                try:
                    os.unlink(file)
                    summary.archives_deleted += 1
                    logger.info(f"Deleted successfully unpacked file {file}")
                except OSError as exc:
                    warn(f"Unpacked {file}, but failed to delete original archive: {exc}")
                    logger.error(f"Failed to delete original archive {file}: {exc}")
                    summary.archives_failed += 1

    if summary.archives_processed == 0:
        print("No archive files found.")
        logger.info("No archive files found.")
    else:
        if summary.extracted > 0:
            success(f"{summary.extracted} files unpacked in total")
            logger.info(f"{summary.extracted} files unpacked in total")
        if summary.skipped > 0:
            skip_warn(f"{summary.skipped} files skipped in total")
            logger.info(f"{summary.skipped} files skipped in total")
        if summary.has_errors:
            warn(
                f"Unpacking finished with errors "
                f"({summary.archives_failed} failed archive(s), {summary.failed} failed file(s))."
            )
            logger.error(
                f"Unpacking finished with errors: "
                f"{summary.archives_failed} failed archive(s), {summary.failed} failed file(s)"
            )

    return summary

###### Archival-related utility functions ################################

def total_source_size(sources:list) -> int:
    """Given a source file list of (Path,int) tuples (path and file size),
    return total file size"""
    total_size = 0
    for _,size in sources:
        total_size += size
    return total_size

def enumerate_source(source:Path) -> list:
    """Find all regular files in the source path.

    Returns a list of (Path,int) tuples with file path and file size.

    Will throw exception if running into a file that is not readable."""

    # TODO: See Issue #8 for the next generation enumeration discussion.

    source_files = []
    for root, _, files in os.walk(source):
        for file in files:
            file = Path(root) / file
            if not os.path.isfile(file):
                continue
            if not os.access(file,os.R_OK):
                logger.error(f"Backup: File {file} isn't readable.")
                raise IOError(f"File {file} isn't readable")
            f_info = (file,os.path.getsize(file))
            source_files.append(f_info)
    return source_files

def human_size(size:int) -> str:
    """Return `size` byte count as a human-friendly value."""
    
    # TODO: There's python_utils.converters.scale_1024() too?
    # (Might need to add python_utils as an explicit requirement though)
    if size > 1024*1024*1024:
        c = size / (1024*1024*1024)
        return f"{c:.1f} GiB"
    elif size > 1024*1024:
        c = size / (1024*1024)
        return f"{c:.1f} MiB"
    elif size > 1024:
        c = size / 1024
        return f"{c:.1f} KiB"
    else:
        return f"{size} Bytes"