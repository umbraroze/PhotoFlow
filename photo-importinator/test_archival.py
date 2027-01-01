#!/usr/bin/python
##########################################################################
# Photo Importinator III: This Time It's Python For Some Reason
##########################################################################
# Distributed under the MIT license. See the LICENSE file in parent folder
# for the full license terms.

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile, ZipInfo

import py7zr

import archival
from configuration import Configuration


def _make_cloud_config(
    cloud_dir: Path,
    *,
    dry_run: bool = False,
    leave_originals: bool = False,
    overwrite_target: bool = False,
    is_cloud: bool = True,
) -> Configuration:
    """Create a Configuration pointed at `cloud_dir` without needing a global TOML file."""
    cfg_dir = cloud_dir.parent
    cfg_file = cfg_dir / "test_config.toml"
    cloud_posix = cloud_dir.as_posix()
    target_dir = (cfg_dir / "target").as_posix()
    backup_dir = (cfg_dir / "backup").as_posix()
    card_value = "TestCloud" if is_cloud else str(cloud_dir)
    cfg_file.write_text(
        f"""
[Target]
default = 'TEST'

[Target.TEST]
path = '{target_dir}'
backup_path = '{backup_dir}'
folder_structure = '{{year:04d}}/{{month:02d}}/{{day:02d}}'

[Cloud]
TestCloud = '{cloud_posix}'

[Cameras]
default = 'None'

[Cameras.TestPhone]
card = '{card_value}'
""".strip()
        + "\n",
        encoding="utf-8",
    )
    config = Configuration()
    config.action = Configuration.Action.UNPACK
    config.configuration_file = cfg_file
    config.camera = "TestPhone"
    config.dry_run = dry_run
    config.leave_originals = leave_originals
    config.overwrite_target = overwrite_target
    config.read_configuration()
    config.parse_configuration()
    if is_cloud:
        config.find_source_path()
    else:
        config.source_path = cloud_dir
    return config


def _create_7z(archive_path: Path, files: dict[str, bytes], *, password: str | None = None, encrypt_header: bool = False) -> None:
    """Helper to build a .7z archive from a mapping of relative path -> bytes."""
    with tempfile.TemporaryDirectory() as staging:
        staging_dir = Path(staging)
        with py7zr.SevenZipFile(archive_path, "w", password=password) as zf:
            if encrypt_header:
                zf.set_encrypted_header(True)
            for rel_name, payload in files.items():
                src = staging_dir / rel_name
                src.parent.mkdir(parents=True, exist_ok=True)
                src.write_bytes(payload)
                zf.write(src, rel_name)


class TestUnpackAll(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cloud = self.root / "cloud"
        self.cloud.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def test_unpack_zip_happy_path_and_deletes_archive(self):
        archive = self.cloud / "phone_batch.zip"
        with ZipFile(archive, "w") as zf:
            zf.writestr("sub/", "")
            zf.writestr("IMG_001.jpg", b"jpeg-one")
            zf.writestr("sub/IMG_002.jpg", b"jpeg-two")
            zf.writestr("empty.jpg", b"")

        config = _make_cloud_config(self.cloud)
        result = archival.unpack_all(config)

        self.assertFalse(result.has_errors)
        self.assertEqual(result.extracted, 3)
        self.assertEqual(result.skipped, 0)
        self.assertEqual(result.archives_processed, 1)
        self.assertEqual(result.archives_deleted, 1)
        self.assertFalse(archive.exists())
        self.assertEqual((self.cloud / "IMG_001.jpg").read_bytes(), b"jpeg-one")
        self.assertEqual((self.cloud / "sub" / "IMG_002.jpg").read_bytes(), b"jpeg-two")
        self.assertEqual((self.cloud / "empty.jpg").read_bytes(), b"")

    def test_unpack_7z_happy_path_and_deletes_archive(self):
        archive = self.cloud / "phone_batch.7z"
        _create_7z(
            archive,
            {
                "IMG_001.jpg": b"sevenzip-one",
                "nested/deep/IMG_002.jpg": b"sevenzip-two",
                "zero.jpg": b"",
            },
        )

        config = _make_cloud_config(self.cloud)
        result = archival.unpack_all(config)

        self.assertFalse(result.has_errors)
        self.assertEqual(result.extracted, 3)
        self.assertEqual(result.skipped, 0)
        self.assertEqual(result.archives_processed, 1)
        self.assertEqual(result.archives_deleted, 1)
        self.assertFalse(archive.exists())
        self.assertEqual((self.cloud / "IMG_001.jpg").read_bytes(), b"sevenzip-one")
        self.assertEqual((self.cloud / "nested" / "deep" / "IMG_002.jpg").read_bytes(), b"sevenzip-two")
        self.assertEqual((self.cloud / "zero.jpg").read_bytes(), b"")

    def test_uppercase_extensions_and_non_archive_files_and_dirs(self):
        zip_upper = self.cloud / "BATCH1.ZIP"
        with ZipFile(zip_upper, "w") as zf:
            zf.writestr("a.jpg", b"aaa")
        sz_upper = self.cloud / "BATCH2.7Z"
        _create_7z(sz_upper, {"b.jpg": b"bbb"})
        # Non-archive file and a directory ending in .zip must be ignored
        (self.cloud / "notes.txt").write_text("keep me", encoding="utf-8")
        (self.cloud / "fake.zip").mkdir()

        config = _make_cloud_config(self.cloud)
        result = archival.unpack_all(config)

        self.assertFalse(result.has_errors)
        self.assertEqual(result.archives_processed, 2)
        self.assertEqual(result.extracted, 2)
        self.assertEqual(result.archives_deleted, 2)
        self.assertEqual((self.cloud / "a.jpg").read_bytes(), b"aaa")
        self.assertEqual((self.cloud / "b.jpg").read_bytes(), b"bbb")
        self.assertTrue((self.cloud / "notes.txt").is_file())
        self.assertTrue((self.cloud / "fake.zip").is_dir())

    def test_dry_run_makes_no_changes_for_zip_and_7z(self):
        zip_path = self.cloud / "one.zip"
        with ZipFile(zip_path, "w") as zf:
            zf.writestr("z1.jpg", b"new-zip")
        sz_path = self.cloud / "two.7z"
        _create_7z(sz_path, {"s1.jpg": b"new-7z"})
        existing = self.cloud / "z1.jpg"
        existing.write_bytes(b"old-content")

        config = _make_cloud_config(self.cloud, dry_run=True, overwrite_target=True)
        result = archival.unpack_all(config)

        self.assertFalse(result.has_errors)
        self.assertEqual(result.extracted, 0)
        self.assertEqual(result.archives_deleted, 0)
        self.assertTrue(zip_path.exists())
        self.assertTrue(sz_path.exists())
        self.assertEqual(existing.read_bytes(), b"old-content")
        self.assertFalse((self.cloud / "s1.jpg").exists())

    def test_leave_originals_keeps_archives_for_zip_and_7z(self):
        zip_path = self.cloud / "one.zip"
        with ZipFile(zip_path, "w") as zf:
            zf.writestr("z1.jpg", b"zip-data")
        sz_path = self.cloud / "two.7z"
        _create_7z(sz_path, {"s1.jpg": b"7z-data"})

        config = _make_cloud_config(self.cloud, leave_originals=True)
        result = archival.unpack_all(config)

        self.assertFalse(result.has_errors)
        self.assertEqual(result.extracted, 2)
        self.assertEqual(result.archives_deleted, 0)
        self.assertTrue(zip_path.exists())
        self.assertTrue(sz_path.exists())
        self.assertEqual((self.cloud / "z1.jpg").read_bytes(), b"zip-data")
        self.assertEqual((self.cloud / "s1.jpg").read_bytes(), b"7z-data")

    def test_existing_file_skipped_preserves_original_archive(self):
        zip_path = self.cloud / "one.zip"
        with ZipFile(zip_path, "w") as zf:
            zf.writestr("existing_z.jpg", b"new-zip")
            zf.writestr("fresh_z.jpg", b"fresh-zip")
        sz_path = self.cloud / "two.7z"
        _create_7z(
            sz_path,
            {
                "existing_7z.jpg": b"new-7z",
                "fresh_7z.jpg": b"fresh-7z",
            },
        )
        (self.cloud / "existing_z.jpg").write_bytes(b"original-zip")
        (self.cloud / "existing_7z.jpg").write_bytes(b"original-7z")

        config = _make_cloud_config(self.cloud, overwrite_target=False)
        result = archival.unpack_all(config)

        self.assertFalse(result.has_errors)
        self.assertEqual(result.extracted, 2)
        self.assertEqual(result.skipped, 2)
        self.assertEqual(result.archives_deleted, 0)
        # Original archives kept because some files were skipped
        self.assertTrue(zip_path.exists())
        self.assertTrue(sz_path.exists())
        # Existing files untouched, fresh files unpacked
        self.assertEqual((self.cloud / "existing_z.jpg").read_bytes(), b"original-zip")
        self.assertEqual((self.cloud / "existing_7z.jpg").read_bytes(), b"original-7z")
        self.assertEqual((self.cloud / "fresh_z.jpg").read_bytes(), b"fresh-zip")
        self.assertEqual((self.cloud / "fresh_7z.jpg").read_bytes(), b"fresh-7z")

    def test_overwrite_target_replaces_existing_files_for_zip_and_7z(self):
        zip_path = self.cloud / "one.zip"
        with ZipFile(zip_path, "w") as zf:
            zf.writestr("existing_z.jpg", b"overwritten-zip")
        sz_path = self.cloud / "two.7z"
        _create_7z(sz_path, {"existing_7z.jpg": b"overwritten-7z"})
        (self.cloud / "existing_z.jpg").write_bytes(b"old-zip")
        (self.cloud / "existing_7z.jpg").write_bytes(b"old-7z")

        config = _make_cloud_config(self.cloud, overwrite_target=True)
        result = archival.unpack_all(config)

        self.assertFalse(result.has_errors)
        self.assertEqual(result.extracted, 2)
        self.assertEqual(result.skipped, 0)
        self.assertEqual(result.archives_deleted, 2)
        self.assertFalse(zip_path.exists())
        self.assertFalse(sz_path.exists())
        self.assertEqual((self.cloud / "existing_z.jpg").read_bytes(), b"overwritten-zip")
        self.assertEqual((self.cloud / "existing_7z.jpg").read_bytes(), b"overwritten-7z")

    def test_corrupt_archives_handled_gracefully_and_valid_sibling_still_unpacked(self):
        bad_zip = self.cloud / "a_corrupt.zip"
        bad_zip.write_bytes(b"not a valid zip")
        bad_7z = self.cloud / "b_corrupt.7z"
        bad_7z.write_bytes(b"not a valid 7z")
        good_7z = self.cloud / "c_good.7z"
        _create_7z(good_7z, {"ok.jpg": b"good-photo"})

        config = _make_cloud_config(self.cloud)
        result = archival.unpack_all(config)

        self.assertTrue(result.has_errors)
        self.assertEqual(result.archives_processed, 3)
        self.assertEqual(result.archives_failed, 2)
        self.assertEqual(result.archives_deleted, 1)
        self.assertEqual(result.extracted, 1)
        self.assertTrue(bad_zip.exists())
        self.assertTrue(bad_7z.exists())
        self.assertFalse(good_7z.exists())
        self.assertEqual((self.cloud / "ok.jpg").read_bytes(), b"good-photo")

    def test_corrupt_zip_crc_does_not_clobber_existing_file_on_overwrite(self):
        zip_path = self.cloud / "badcrc.zip"
        with ZipFile(zip_path, "w") as zf:
            zf.writestr("photo.jpg", b"good-data-123456")
        # Corrupt the CRC32 bytes inside the zip file
        raw = bytearray(zip_path.read_bytes())
        # Corrupt payload byte right before central directory header ("PK\x01\x02")
        cd_idx = raw.index(b"PK\x01\x02")
        raw[cd_idx - 1] ^= 0xFF
        zip_path.write_bytes(bytes(raw))

        target = self.cloud / "photo.jpg"
        target.write_bytes(b"precious-existing-photo")

        config = _make_cloud_config(self.cloud, overwrite_target=True)
        result = archival.unpack_all(config)

        self.assertTrue(result.has_errors)
        self.assertEqual(result.failed, 1)
        self.assertEqual(result.extracted, 0)
        self.assertTrue(zip_path.exists())
        # Atomic replacement preserved the pre-existing file
        self.assertEqual(target.read_bytes(), b"precious-existing-photo")

    def test_corrupt_7z_does_not_clobber_existing_file_on_overwrite(self):
        sz_path = self.cloud / "badcrc.7z"
        _create_7z(sz_path, {"photo.jpg": b"good-7z-data-" * 100})
        # Corrupt compressed stream bytes right after the 32-byte 7z signature header
        raw = bytearray(sz_path.read_bytes())
        raw[36] ^= 0xFF
        sz_path.write_bytes(bytes(raw))

        target = self.cloud / "photo.jpg"
        target.write_bytes(b"precious-existing-7z-photo")

        config = _make_cloud_config(self.cloud, overwrite_target=True)
        result = archival.unpack_all(config)

        self.assertTrue(result.has_errors)
        self.assertEqual(result.extracted, 0)
        self.assertTrue(sz_path.exists())
        self.assertEqual(target.read_bytes(), b"precious-existing-7z-photo")

    def test_password_protected_archives_fail_gracefully(self):
        enc_7z = self.cloud / "enc.7z"
        _create_7z(enc_7z, {"secret.jpg": b"hidden"}, password="pw")
        enc_hdr_7z = self.cloud / "enc_hdr.7z"
        _create_7z(enc_hdr_7z, {"secret2.jpg": b"hidden2"}, password="pw", encrypt_header=True)

        # Mark a zip entry as encrypted (general purpose bit 0 in local & central headers)
        enc_zip = self.cloud / "enc.zip"
        with ZipFile(enc_zip, "w") as zf:
            zf.writestr("secret_zip.jpg", b"encrypted-bytes")
        raw = bytearray(enc_zip.read_bytes())
        # Local file header general purpose bit flag is at offset 6
        raw[6] |= 0x01
        # Central directory header general purpose bit flag is at offset +8 from PK\x01\x02
        cd_idx = raw.index(b"PK\x01\x02")
        raw[cd_idx + 8] |= 0x01
        enc_zip.write_bytes(bytes(raw))

        config = _make_cloud_config(self.cloud)
        result = archival.unpack_all(config)

        self.assertTrue(result.has_errors)
        self.assertEqual(result.extracted, 0)
        self.assertEqual(result.archives_deleted, 0)
        self.assertTrue(enc_7z.exists())
        self.assertTrue(enc_hdr_7z.exists())
        self.assertTrue(enc_zip.exists())

    def test_empty_archives_are_kept(self):
        empty_zip = self.cloud / "empty.zip"
        with ZipFile(empty_zip, "w") as zf:
            zf.writestr("only_dir/", "")
        empty_7z = self.cloud / "empty.7z"
        _create_7z(empty_7z, {})

        config = _make_cloud_config(self.cloud)
        result = archival.unpack_all(config)

        self.assertFalse(result.has_errors)
        self.assertEqual(result.extracted, 0)
        self.assertEqual(result.archives_deleted, 0)
        self.assertTrue(empty_zip.exists())
        self.assertTrue(empty_7z.exists())

    def test_unsafe_paths_and_symlinks_rejected(self):
        evil_zip = self.cloud / "evil.zip"
        with ZipFile(evil_zip, "w") as zf:
            zf.writestr("../escaped.jpg", b"escape!")
            zf.writestr("/abs_escaped.jpg", b"abs!")
            zf.writestr("C:/win_escaped.jpg", b"win!")
            sym = ZipInfo("link.jpg")
            sym.external_attr = (0o120777 << 16)
            zf.writestr(sym, b"/etc/passwd")

        config = _make_cloud_config(self.cloud)
        result = archival.unpack_all(config)

        self.assertTrue(result.has_errors)
        self.assertEqual(result.failed, 4)
        self.assertEqual(result.extracted, 0)
        self.assertTrue(evil_zip.exists())
        self.assertFalse((self.root / "escaped.jpg").exists())
        self.assertFalse((self.cloud / "link.jpg").exists())

    def test_target_is_directory_fails_safely(self):
        (self.cloud / "collision").mkdir()
        zip_path = self.cloud / "col.zip"
        with ZipFile(zip_path, "w") as zf:
            zf.writestr("collision", b"file-data")
        sz_path = self.cloud / "col.7z"
        _create_7z(sz_path, {"collision": b"file-data"})

        config = _make_cloud_config(self.cloud, overwrite_target=True)
        result = archival.unpack_all(config)

        self.assertTrue(result.has_errors)
        self.assertEqual(result.failed, 2)
        self.assertTrue(zip_path.exists())
        self.assertTrue(sz_path.exists())
        self.assertTrue((self.cloud / "collision").is_dir())

    def test_non_cloud_source_exits(self):
        config = _make_cloud_config(self.cloud, is_cloud=False)
        with self.assertRaises(SystemExit) as cm:
            archival.unpack_all(config)
        self.assertEqual(cm.exception.code, 1)

    def test_cli_unpack_end_to_end(self):
        archive = self.cloud / "cli_batch.7z"
        _create_7z(archive, {"cli_photo.jpg": b"from-cli"})
        config = _make_cloud_config(self.cloud)
        script = Path(__file__).parent / "photo_importinator.py"
        env = os.environ.copy()
        env["PHOTO_IMPORTINATOR_LOGFILE"] = str(self.root / "test.log")

        proc = subprocess.run(
            [
                sys.executable,
                str(script),
                "unpack",
                "TestPhone",
                "-C",
                str(config.configuration_file),
            ],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + "\n" + proc.stderr)
        self.assertFalse(archive.exists())
        self.assertEqual((self.cloud / "cli_photo.jpg").read_bytes(), b"from-cli")

        # Now test non-zero exit code when an archive is corrupt
        bad = self.cloud / "broken.7z"
        bad.write_bytes(b"corrupt")
        proc_err = subprocess.run(
            [
                sys.executable,
                str(script),
                "unpack",
                "TestPhone",
                "-C",
                str(config.configuration_file),
            ],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(proc_err.returncode, 1, msg=proc_err.stdout + "\n" + proc_err.stderr)
        self.assertTrue(bad.exists())


if __name__ == "__main__":
    unittest.main()
