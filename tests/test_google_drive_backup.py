"""Offline tests for Google Drive database backup safety; no real Drive calls."""
import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import google_drive_backup as drive


class GoogleDriveBackupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db = self.root / "dummy.db"
        with sqlite3.connect(self.db) as conn:
            conn.executescript("""
                CREATE TABLE Members (MemberID INTEGER PRIMARY KEY, Name TEXT);
                CREATE TABLE BorrowedItems (BorrowID INTEGER PRIMARY KEY, MemberID INTEGER);
                INSERT INTO Members VALUES (1, 'TEST ONLY');
                INSERT INTO BorrowedItems VALUES (2, 1);
            """)

    def tearDown(self):
        self.temp.cleanup()

    def test_database_report_is_read_only_and_reports_integrity(self):
        before = drive.database_report(self.db)
        self.assertEqual(before["integrity"], "ok")
        self.assertEqual(before["tables"], {"BorrowedItems": 1, "Members": 1})
        with sqlite3.connect(self.db) as conn:
            self.assertEqual(conn.execute("SELECT Name FROM Members").fetchone()[0], "TEST ONLY")
            self.assertFalse(conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name='SchemaMigrations'"
            ).fetchone())

    def test_create_backup_preserves_schema_and_row_counts(self):
        backup, report = drive.create_backup(self.db, self.root / "archives")
        self.assertTrue(backup.is_file())
        self.assertEqual(report["integrity"], "ok")
        self.assertEqual(report["tables"], drive.database_report(self.db)["tables"])
        self.assertEqual(report["sha256"], drive.database_report(backup)["sha256"])

    def test_missing_database_fails_without_creating_a_backup(self):
        with self.assertRaises(FileNotFoundError):
            drive.create_backup(self.root / "missing.db", self.root / "archives")
        self.assertFalse((self.root / "archives").exists())

    def test_desktop_oauth_json_is_validated_and_copied_outside_repo(self):
        client = self.root / "client.json"
        client.write_text(json.dumps({"installed": {
            "client_id": "dummy.apps.googleusercontent.com", "client_secret": "dummy",
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token"
        }}), encoding="utf-8")
        target = self.root / "profile" / "credentials.json"
        with patch.object(drive, "credentials_path", return_value=target):
            self.assertEqual(drive.store_oauth_client(client), target)
        self.assertTrue(target.is_file())
        self.assertNotEqual(target, client)

    def test_web_oauth_client_json_is_rejected(self):
        client = self.root / "web.json"
        client.write_text(json.dumps({"web": {"client_id": "dummy"}}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Desktop app"):
            drive.store_oauth_client(client)

    def test_backup_encryption_hides_plaintext_and_detects_tampering(self):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        key = AESGCM.generate_key(bit_length=256)
        encrypted = drive.encrypt_backup_file(self.db, self.root / "encrypted.bin", key)
        payload = encrypted.read_bytes()
        self.assertNotIn(b"TEST ONLY", payload)
        self.assertEqual(drive.decrypt_backup_bytes(payload, key), self.db.read_bytes())
        damaged = payload[:-1] + bytes([payload[-1] ^ 1])
        with self.assertRaises(Exception):
            drive.decrypt_backup_bytes(damaged, key)

    def test_upload_refuses_unverified_or_changed_backup_before_network(self):
        with self.assertRaisesRegex(ValueError, "verified"):
            drive.upload_backup(self.db, {"integrity": "failed", "size": self.db.stat().st_size})


    def test_recovery_key_export_and_restore_preserve_previous_database(self):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        class FakeKeyring:
            values = {}
            def get_password(self, service, username):
                return self.values.get((service, username))
            def set_password(self, service, username, value):
                self.values[(service, username)] = value

        fake = FakeKeyring()
        dependencies = (fake, None, None, None, None, None, None, AESGCM)
        profile = self.root / "profile"
        profile.mkdir()
        with patch.object(drive, "user_data_dir", return_value=profile):
            with patch.object(drive, "_load_google_dependencies", return_value=dependencies):
                key_file = drive.export_backup_recovery_key(self.root / "recovery.key")
                key = drive.get_backup_encryption_key()
        archive = drive.encrypt_backup_file(self.db, self.root / "archive.enc", key)
        target = self.root / "live.db"
        with sqlite3.connect(target) as conn:
            conn.execute("CREATE TABLE ExistingData (Value TEXT)")
            conn.execute("INSERT INTO ExistingData VALUES ('KEEP AS ROLLBACK')")
        Path(str(target) + "-wal").write_bytes(b"OLD WAL SIDE-CAR")
        with patch.object(drive, "_store_backup_encryption_key") as store_key:
            result = drive.restore_backup(archive, target, key_file)
            store_key.assert_called_once_with(key)
        self.assertEqual(result["report"]["integrity"], "ok")
        self.assertTrue(Path(result["previous_database_backup"]).is_file())
        self.assertFalse(Path(str(target) + "-wal").exists())
        self.assertEqual(Path(result["previous_database_backup"] + "-wal").read_bytes(), b"OLD WAL SIDE-CAR")
        with sqlite3.connect(target) as conn:
            self.assertEqual(conn.execute("SELECT Name FROM Members").fetchone()[0], "TEST ONLY")
        with sqlite3.connect(result["previous_database_backup"]) as conn:
            self.assertEqual(conn.execute("SELECT Value FROM ExistingData").fetchone()[0],
                             "KEEP AS ROLLBACK")

    def test_tampered_restore_does_not_replace_live_database(self):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        key = AESGCM.generate_key(bit_length=256)
        archive = drive.encrypt_backup_file(self.db, self.root / "archive.enc", key)
        damaged = archive.read_bytes()[:-1] + bytes([archive.read_bytes()[-1] ^ 1])
        archive.write_bytes(damaged)
        target = self.root / "live.db"
        with sqlite3.connect(target) as conn:
            conn.execute("CREATE TABLE ExistingData (Value TEXT)")
            conn.execute("INSERT INTO ExistingData VALUES ('UNCHANGED')")
        key_file = self.root / "recovery.key"
        key_file.write_text("VBCCPAS-RECOVERY-KEY-1\n" + key.hex() + "\n", encoding="utf-8")
        with self.assertRaises(Exception):
            drive.restore_backup(archive, target, recovery_key_file=key_file)
        with sqlite3.connect(target) as conn:
            self.assertEqual(conn.execute("SELECT Value FROM ExistingData").fetchone()[0],
                             "UNCHANGED")


    def test_upload_encrypts_verified_backup_before_drive_transfer(self):
        class FakeKeyring:
            values = {}
            def get_password(self, service, username):
                return self.values.get((service, username))
            def set_password(self, service, username, value):
                self.values[(service, username)] = value

        class FakeMedia:
            def __init__(self, filename, **kwargs):
                self.filename = filename

        class FakeRequest:
            def __init__(self, result):
                self.result = result
            def execute(self):
                return self.result

        class FakeFiles:
            def list(self, **kwargs):
                return FakeRequest({"files": []})
            def create(self, body, media_body=None, fields=None):
                if body.get("mimeType") == "application/vnd.google-apps.folder":
                    return FakeRequest({"id": "folder-id"})
                payload = Path(media_body.filename).read_bytes()
                self.assert_encrypted = payload
                return FakeRequest({
                    "id": "backup-id", "name": body["name"],
                    "size": str(len(payload)), "md5Checksum": hashlib.md5(payload).hexdigest()
                })

        class FakeService:
            def __init__(self):
                self.file_api = FakeFiles()
            def files(self):
                return self.file_api

        fake_keyring = FakeKeyring()
        fake_service = FakeService()
        deps = (fake_keyring, None, None, None, None, FakeMedia, None)
        profile = self.root / "profile"
        profile.mkdir()
        with patch.object(drive, "user_data_dir", return_value=profile):
            with patch.object(drive, "_load_google_dependencies", return_value=deps):
                drive.export_backup_recovery_key(self.root / "recovery.key")
                with patch.object(drive, "drive_service", return_value=(fake_service, deps)):
                    report = drive.database_report(self.db)
                    uploaded = drive.upload_backup(self.db, report)
        self.assertTrue(uploaded["encrypted"])
        self.assertEqual(uploaded["id"], "backup-id")
        self.assertNotIn(b"TEST ONLY", fake_service.file_api.assert_encrypted)
        self.assertIn((drive.KEYRING_SERVICE, "backup-encryption-key"),
                      fake_keyring.values)


    def test_scheduled_backup_marker_tracks_successful_day(self):
        from datetime import datetime, timezone, timedelta
        marker_dir = self.root / "profile"
        marker_dir.mkdir()
        with patch.object(drive, "user_data_dir", return_value=marker_dir):
            now = datetime(2026, 11, 19, 12, 0, tzinfo=timezone.utc)
            self.assertTrue(drive.scheduled_backup_due(now))
            drive.mark_scheduled_backup(now)
            self.assertFalse(drive.scheduled_backup_due(now))
            self.assertTrue(drive.scheduled_backup_due(now + timedelta(days=1)))


    def test_upload_requires_recovery_key_export_before_network(self):
        with patch.object(drive, "recovery_key_exported", return_value=False):
            with patch.object(drive, "drive_service") as service:
                with self.assertRaisesRegex(RuntimeError, "Export the backup recovery key"):
                    drive.upload_backup(self.db, drive.database_report(self.db))
                service.assert_not_called()


    def test_upload_does_not_rotate_missing_encryption_key(self):
        class EmptyKeyring:
            def get_password(self, service, username):
                return None
        deps = (EmptyKeyring(), None, None, None, None, None, None, None)
        with patch.object(drive, "recovery_key_exported", return_value=True):
            with patch.object(drive, "_load_google_dependencies", return_value=deps):
                with patch.object(drive, "drive_service") as service:
                    with self.assertRaisesRegex(FileNotFoundError, "No local backup encryption key"):
                        drive.upload_backup(self.db, drive.database_report(self.db))
                    service.assert_not_called()


if __name__ == "__main__":
    unittest.main()
