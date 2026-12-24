#!/usr/bin/python
##########################################################################
# Photo Importinator III: This Time It's Python For Some Reason
##########################################################################
# (c) 2024,2025,2026 Rose Midford.
# Distributed under the MIT license. See the LICENSE file in parent folder
# for the full license terms.

import os, sys
import datetime
from pathlib import Path
from dataclasses import dataclass
from abc import ABC, abstractmethod
import time
from enum import Enum
import logging
import subprocess
import shutil
import exiv2
from rich import print
from rich.progress import Progress, SpinnerColumn
from dazzle import *
import archival
from configuration import Configuration
from running_stats import RunningStats

logger = logging.getLogger(__name__)

###### Utility functions #################################################

def dng_suffix_for(file:Path) -> Path:
    return file.parent / Path(file.stem + ".DNG")

def identify_file(file:Path) -> str:
    """Returns a normalised file identification."""
    s = file.suffix[1:].upper()
    match s:
        case 'JPG' | 'JPEG' | 'JFIF':
            return 'JPEG'
        case _:
            return s

def read_date(file:Path) -> datetime.datetime | None:
    """Reads the date for the specified image file. Will try to grab the
    original date from EXIF, or failing that, file modification time. Returns
    None if file is unreadable by Exiv2."""
    mtime = datetime.datetime.fromtimestamp(os.path.getmtime(file))
    try:
        img = exiv2.ImageFactory.open(str(file))
    except exiv2.Exiv2Error:
        return None
    img.readMetadata()
    img_data = img.exifData()
    date_raw = img_data["Exif.Photo.DateTimeOriginal"].getValue()
    if date_raw is None:
        date = mtime
    else:
        try:
            date = datetime.datetime.strptime(str(date_raw),'%Y:%m:%d %H:%M:%S')
        except ValueError:
            date = mtime
    return date

def fix_dng_rating_from_raw(source_raw:Path, target_dng:Path):
    """Read XMP rating from specified Raw format image.
    If the rating is present and isn't 0, save the rating to the
    specified DNG format image.
    This is to fix the rating not getting carried over during conversion
    for some reason or other."""
    if not source_raw.exists():
        logger.info(f"DNG rating fix: source {source_raw} doesn't exist.")
        return
    if not target_dng.exists():
        logger.info(f"DNG rating fix: target {target_dng} doesn't exist.")
        return
    try:
        source_img = exiv2.ImageFactory.open(str(source_raw))
    except exiv2.Exiv2Error:
        logger.info(f"DNG rating fix: Opening source image {source_raw} for reading failed.")
        return
    try:
        target_img = exiv2.ImageFactory.open(str(target_dng))
    except exiv2.Exiv2Error:
        logger.info(f"DNG rating fix: Opening targer image {target_dng} for reading failed.")
        return
    source_img.readMetadata()
    target_img.readMetadata()
    source_img_data = source_img.xmpData()
    target_img_data = target_img.xmpData()
    try:
        rating = source_img_data["Xmp.xmp.Rating"].getValue()
    except exiv2.Exiv2Error:
        rating = 0
    if rating != 0:
        try:
            target_img_data["Xmp.xmp.Rating"] = rating
            target_img.writeMetadata()
        except exiv2.Exiv2Error:
            logger.info(f"DNG rating fix: Saving metadata to {target_dng} failed.")
            warn(f"Copying rating from {source_raw} to {target_dng} failed.")

###### Photo processing task #############################################

@dataclass
class Task(ABC):
    """A (potentially parallelisable) task. Keeps track of the state of the
    process and stats. Must be subclassed."""
    class Status(Enum):
        """Status of a task."""
        UNKNOWN = 0
        READY = 1
        RUNNING = 2
        DONE = 3
        SKIPPED = 4
        FAILURE = 5
        def __str__(self):
            return f'{self.name.capitalize()}'
    status:Status = Status.UNKNOWN
    start_time: float | None = None
    end_time: float | None = None
    total_time: float| None = None

    @abstractmethod
    def _execute(self):
        """Actual implementation of the task's execution."""
        pass
    
    def execute(self):
        """Perform the task. This method will actually just perform the timekeeping
        for the task; actual task is defined in the _execute method in the subclass."""
        self.start_time = time.time()
        self._execute()
        self.end_time = time.time()
        # Shut up, linter
        assert self.start_time is not None
        assert self.end_time is not None
        # ...Thank you.
        self.total_time = self.end_time - self.start_time

@dataclass
class BackupTask(Task):
    """A task for performing backups. Will pack files from source folder to an archive file."""
    source: Path | None = None
    target: Path | None = None
    skip: bool = False
    def __init__(self,configuration:Configuration):
        assert configuration.backup_path is not None
        assert configuration.source_path is not None
        if configuration.dry_run or configuration.skip_backup:
            self.skip = True
        self.target = configuration.backup_path / Path(f"{configuration.camera}_{configuration.date_to_filename()}.7z")
        self.source = configuration.source_path
    def _execute(self):
        assert self.source is not None
        assert self.target is not None
        if not self.skip:
            logger.info(f"Backup: {self.source} to {self.target}")
            print(f"Backing up from {self.source} to {self.target}...")
            archival.archive(self.source, self.target)
            print(f"Done!")
            self.status = Task.Status.DONE
        else:
            logger.info(f"Backup skipped: Would have archived {self.source} to {self.target}")
            skip_warn("Backup skipped.")
            self.status = Task.Status.SKIPPED

@dataclass
class MoveTask(Task):
    """Task representing image moving or conversion."""

    source_file: Path | None = None
    target_file: Path | None = None
    pertinent_date: datetime.datetime | None = None
    file_type: str | None = None
    convert: bool = False
    dry_run: bool = False
    skip_import: bool = False
    leave_originals: bool = False
    overwrite_target: bool = False
    dnglab_path: Path | None = None
    dnglab_flags: list | None = None
    def __init__(self,configuration: Configuration,
                 source_file: Path,
                 target_file: Path,
                 pertinent_date: datetime.datetime | None = None):
        # Note: configuration is only read, not stored.
        # TODO: Is it really such a bad thing not to store the configuration locally?
        self.source_file = source_file
        self.target_file = target_file
        self.pertinent_date = pertinent_date
        self.file_type = identify_file(source_file)
        self.convert = configuration.is_conversion_needed(source_file)
        self.skip_import = configuration.skip_import
        self.dry_run = configuration.dry_run
        self.leave_originals = configuration.leave_originals
        self.overwrite_target = configuration.overwrite_target
        if self.convert:
            assert self.target_file is not None
            self.target_file = dng_suffix_for(self.target_file)
        self.status = Task.Status.READY
        self.dnglab_path = configuration.dnglab_path
        self.dnglab_flags = configuration.dnglab_flags

    def _move(self):
        """Will either move the file to target folder, or copy it,
        depending on whether we want to leave the originals."""
        # TODO: Error checking?
        assert self.source_file is not None
        assert self.target_file is not None
        move_msg(self.source_file,self.target_file)
        if self.leave_originals:                
            shutil.copy(self.source_file,self.target_file)
            logger.info(f"Copied: {self.source_file} to {self.target_file}")
        else:
            shutil.move(self.source_file,self.target_file)
            logger.info(f"Moved: {self.source_file} to {self.target_file}")
        self.status = Task.Status.DONE

    def _convert(self):
        """Convert the raw file using dnglab and remove the original
        (if desired)."""
        assert self.source_file is not None
        assert self.target_file is not None
        assert self.dnglab_path is not None
        convert_msg(self.source_file,self.target_file)
        logger.info(f"Converting: {self.source_file} to {self.target_file}")
        self.status = Task.Status.RUNNING

        if self.target_file.exists():
            if self.overwrite_target:
                logger.debug(f"{self.source_file}: pre-existing target file {self.target_file} removed.")
                os.unlink(self.target_file)
            else:
                logger.info(f"{self.source_file} skipped, {self.target_file} exists.")
                skip_warn(f"{self.source_file}: Target file {self.target_file} exists. Skipped.")
                self.status = Task.Status.SKIPPED
                return

        # Come up with full command line invocation of dnglab, as a list.
        if self.dnglab_flags is not None:
            cmd = [self.dnglab_path,'convert']
            cmd.extend(self.dnglab_flags)
            cmd.append(self.source_file)
            cmd.append(self.target_file)
        else:
            cmd = [self.dnglab_path,'convert',self.source_file,self.target_file]
        logger.info(f"Convert parameters: {cmd}")

        # Run dnglab and deal with the results.
        try:
            # Let's try running dnglab.
            result = subprocess.run(cmd,capture_output=True,check=True)
            # OK, if it didn't blow up immediately, we have some results to deal with now.
            try:
                # If everything went well, dnglab will report 1/1 files converted.
                # Snoop that out of the output just to be sure.
                str(result.stdout).index("Converted 1/1 files")
                run_successfully = True
            except ValueError:
                # So dnglab didn't report 1/1 converted. Either it ran successfully
                # and said the file already existed, or conversion failed for
                # some obscure reason.
                logger.error(f"Conversion failed, dnglab reported no conversion, "+
                             f"return code {result.returncode} - "+
                             f"stdout: {result.stdout} stderr: {result.stderr}")
                warn("dnglab reported no conversion took place.")
                run_successfully = False
                self.status = Task.Status.FAILURE
        except subprocess.CalledProcessError:
            # Something went so wrong running dnglab that there was a non-zero
            # return code. Which means something went horribly wrong with the
            # conversion.
            logger.error(f"Conversion failed with return code {result.returncode} - "+
                         f"stdout: {result.stdout} stderr: {result.stderr}")
            warn(f"dnglab reported an error. See log file. (Return code {result.returncode})")
            run_successfully = False
            self.status = Task.Status.FAILURE
        # Fix the rating.
        fix_dng_rating_from_raw(self.source_file,self.target_file)
        # If we failed to convert, delete the target file.
        if not run_successfully and self.target_file.exists():
            os.unlink(self.target_file)
        # Delete source file if we were successful (and we actually want it)
        if run_successfully and not self.leave_originals:
            os.unlink(self.source_file)
        # If we didn't report anything weird before, we're ready to call it quits now.
        if self.status == Task.Status.RUNNING:
            self.status = Task.Status.DONE

    def _execute(self):
        assert self.source_file is not None
        assert self.target_file is not None
        if self.skip_import or self.dry_run:
            logger.info(f"Skipped: {self.source_file} to {self.target_file}")
            skip_warn(f"Skipped: {self.source_file} to {self.target_file}")
            self.status = Task.Status.SKIPPED
            return
        # Create target folder if it doesn't exist
        if not self.target_file.parent.exists():
            self.target_file.parent.mkdir(parents=True,exist_ok=True) # Basically same as mkdirhier
            logger.info(f"Created directory {self.target_file.parent}")
        # We handle the file. Finally.
        if not self.convert:
            # Move or copy the file.
            self._move()
        else:
            self._convert()
        # TODO: Further error checking/reporting here?
    def print_status(self):
        print(f"{self.source_file}\n  Format: {self.file_type} * Convert: {self.convert} * Dry run: {self.dry_run}\n {Emoji.MOVE} {self.target_file}")

###### Import queue ######################################################

class ImportQueue:
    """The main photo import queue."""

    _config: Configuration
    running_stats: RunningStats
    jobs:list = []

    day_counts:dict = {}
    status_counts:dict = {}

    def __init__(self,configuration:Configuration):
        """Create the import queue."""
        self._config = configuration
        self.running_stats = RunningStats(self._config)

    def populate(self):
        """Populates the job queue. Will walk the source folder, create tasks, and add them to the queue."""

        # TODO: See Issue #8 for the next generation enumeration discussion.

        source_dirs = self._config.get_source_folders()
        for source_path in source_dirs:
            print(f"Processing source path: {source_path}")
            for root, dirs, files in os.walk(source_path):
                for file in files:
                    # Get the file's full name
                    fq_file = Path(root) / file
                    # Skip non-files
                    if not os.path.isfile(fq_file):
                        continue
                    # Is this one of the files we want to ignore?
                    if self._config.ignore is not None:
                        ign = False
                        for ignored in self._config.ignore:
                            if str(file) == ignored:
                                ign = True
                        if ign == True:
                            logger.info(f"{fq_file} ignored")
                            skip_warn(f"{fq_file} ignored")
                            continue
                    # OK, we're now positive we have a file we need to deal with somehow.
                    # Read the date.
                    date = read_date(fq_file)
                    if date is None:
                        logger.warning(f"File {fq_file} cannot be read by Exiv2. Skipping.")
                        skip_warn(f"Date for {fq_file} cannot be read. Skipping.")
                        continue
                    # Figure out target directory and file name.
                    assert self._config.target_path is not None
                    target_dir = self._config.target_path / self._config.date_to_path(date)
                    target_file = target_dir / file
                    # Create the actual move task and put it in the queue.
                    task = MoveTask(self._config,fq_file,target_file,date)
                    self.jobs.append(task)

    
    def update_stats(self):
        """Recalculate job queue statistics."""
        self.day_counts = {}
        self.status_counts = {}
        for job in self.jobs:
            # Update status counts.
            if job.status not in self.status_counts:
                self.status_counts[job.status] = 1
            else:
                self.status_counts[job.status] += 1
            # Update day count.
            if type(job) is MoveTask \
                and job.pertinent_date is not None \
                and job.status == Task.Status.DONE:
                self.running_stats.increment_day(job.pertinent_date.date())
        self.running_stats.save()
    def print_status_counts(self):
        """Prints out queue status statistics."""
        print("\n[bright_white]Statuses:[/bright_white]")
        for s in self.status_counts.keys():
            print(f" - {s}: {self.status_counts[s]}")
    def print_day_counts(self):
        """Prints out daily counts of jobs per the pertinent date."""
        print("\n[bright_white]Day summary:[/bright_white]")
        self.running_stats.print_session_stats()

    def print_status(self):
        """Print out the current status of job queue and statistics.
        Will refresh statistics."""
        print_boxed_text("Queue Statistics")
        self.update_stats()
        job_cnt = len(self.jobs)        
        print(f"{job_cnt} jobs queued.")
        self.print_status_counts()
        self.print_day_counts()

    def run(self):
        """Run all of the tasks in the queue."""
        with Progress(
            SpinnerColumn(),
            *Progress.get_default_columns()
        ) as bar:
            bar_task = bar.add_task("[yellow]Running queued jobs...",total=len(self.jobs))
            for job in self.jobs:
                job.execute()
                bar.update(bar_task,advance=1)
