"""Regression tests for the GitHub Releases updater."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

# Running a test file directly puts tests/ rather than the repository root
# on sys.path. Add the project root so the updater module is importable in CI.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import updater
import updater_app
import main


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, _limit=-1):
        return json.dumps(self.payload).encode("utf-8")


def release_payload(tag="build-" + "a" * 40, digest="sha256:" + "b" * 64):
    return {
        "tag_name": tag,
        "name": "VBCCPAS Soft test build",
        "draft": False,
        "prerelease": False,
        "assets": [{
            "name": updater.UPDATE_ASSET,
            "url": "https://api.github.com/repos/" + updater.REPOSITORY + "/releases/assets/12345",
            "browser_download_url": (
                "https://github.com/" + updater.REPOSITORY
                + "/releases/download/" + tag + "/" + updater.UPDATE_ASSET
            ),
            "digest": digest,
            "size": 1234,
        }],
    }


class FakeBinaryResponse:
    def __init__(self, payload):
        self.payload = payload
        self.headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, _limit=-1):
        return self.payload


def complete_package_bytes():
    import io
    import zipfile
    files = {
        "VBCCPAS-Soft.exe": b"application",
        "VBCCPAS-Updater.exe": b"updater",
        "updater.ps1": b"installer",
        "Recover-VBCCPAS.bat": b"recovery",
    }
    manifest = json.dumps({"schema_version": 1, "files": sorted(files)})
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
        archive.writestr(updater.MANIFEST_NAME, manifest)
    return buffer.getvalue()


class UpdaterTests(unittest.TestCase):
    def test_fresh_database_uses_random_recoverable_admin_password(self):
        import sqlite3
        import tempfile
        from unittest.mock import patch

        previous_password = main.INITIAL_ADMIN_PASSWORD
        previous_password_file = main.INITIAL_ADMIN_PASSWORD_FILE
        with tempfile.TemporaryDirectory() as folder:
            local_app_data = Path(folder) / "local"
            database_path = Path(folder) / "society.db"
            try:
                main.INITIAL_ADMIN_PASSWORD = None
                main.INITIAL_ADMIN_PASSWORD_FILE = None
                with patch.object(main, "DB_PATH", str(database_path)), patch.dict(
                    main.os.environ,
                    {"LOCALAPPDATA": str(local_app_data), "VBCCPAS_ADMIN_PASSWORD": ""},
                ):
                    main.setup_database()
                    password_file = Path(main.get_initial_admin_password_file())
                    generated_password = password_file.read_text(encoding="utf-8")
                    self.assertTrue(generated_password)
                    self.assertNotEqual(generated_password, "admin123")
                    self.assertEqual(main.INITIAL_ADMIN_PASSWORD, generated_password)

                    connection = sqlite3.connect(database_path)
                    try:
                        stored_hash = connection.execute(
                            "SELECT Password FROM Users WHERE Username='admin'"
                        ).fetchone()[0]
                    finally:
                        connection.close()
                    self.assertTrue(main.verify_password(generated_password, stored_hash))

                    # If the first-run dialog is dismissed before sign-in,
                    # the same temporary credential is redisplayed next time.
                    main.INITIAL_ADMIN_PASSWORD = None
                    main.setup_database()
                    self.assertEqual(main.INITIAL_ADMIN_PASSWORD, generated_password)
                    main.clear_initial_admin_password_file()
                    self.assertFalse(password_file.exists())
            finally:
                main.INITIAL_ADMIN_PASSWORD = previous_password
                main.INITIAL_ADMIN_PASSWORD_FILE = previous_password_file

    def test_managed_admin_password_override_is_not_displayed_or_saved(self):
        import sqlite3
        import tempfile
        from unittest.mock import patch

        previous_password = main.INITIAL_ADMIN_PASSWORD
        previous_password_file = main.INITIAL_ADMIN_PASSWORD_FILE
        with tempfile.TemporaryDirectory() as folder:
            local_app_data = Path(folder) / "local"
            database_path = Path(folder) / "society.db"
            try:
                main.INITIAL_ADMIN_PASSWORD = None
                main.INITIAL_ADMIN_PASSWORD_FILE = None
                with patch.object(main, "DB_PATH", str(database_path)), patch.dict(
                    main.os.environ,
                    {"LOCALAPPDATA": str(local_app_data), "VBCCPAS_ADMIN_PASSWORD": "Managed-Secret-Only"},
                ):
                    main.setup_database()
                    connection = sqlite3.connect(database_path)
                    try:
                        stored_hash = connection.execute(
                            "SELECT Password FROM Users WHERE Username='admin'"
                        ).fetchone()[0]
                    finally:
                        connection.close()
                    self.assertTrue(main.verify_password("Managed-Secret-Only", stored_hash))
                    self.assertIsNone(main.INITIAL_ADMIN_PASSWORD)
                    self.assertFalse(Path(main.get_initial_admin_password_file()).exists())
            finally:
                main.INITIAL_ADMIN_PASSWORD = previous_password
                main.INITIAL_ADMIN_PASSWORD_FILE = previous_password_file

    def test_main_window_geometry_fits_common_windows_workspaces(self):
        for screen_width, screen_height in (
            (1920, 1080),
            (1366, 768),
            (1280, 720),
            (1024, 768),
        ):
            with self.subTest(screen=(screen_width, screen_height)):
                layout = main.calculate_window_geometry(screen_width, screen_height)
                self.assertLessEqual(layout["width"], screen_width)
                self.assertLessEqual(layout["height"], screen_height)
                self.assertLessEqual(layout["min_width"], layout["width"])
                self.assertLessEqual(layout["min_height"], layout["height"])
                self.assertGreaterEqual(layout["x"], 0)
                self.assertGreaterEqual(layout["y"], 0)

    def test_updater_window_cannot_close_during_update(self):
        from unittest.mock import patch

        class FakeRoot:
            def __init__(self):
                self.destroyed = False
            def destroy(self):
                self.destroyed = True

        window = object.__new__(updater_app.UpdaterWindow)
        window.root = FakeRoot()
        window.busy = True
        with patch.object(updater_app.messagebox, "showwarning") as warning:
            window.close_window()
        warning.assert_called_once()
        self.assertFalse(window.root.destroyed)

        window.busy = False
        window.close_window()
        self.assertTrue(window.root.destroyed)

    def test_updater_window_log_writes_one_record_per_line(self):
        import tempfile
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as folder:
            with patch.dict(updater_app.os.environ, {"LOCALAPPDATA": folder}):
                updater_app._log("first window diagnostic")
                updater_app._log("second window diagnostic")
            log_path = Path(folder) / "VBCCPAS" / "updater-launch.log"
            lines = log_path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2)
            self.assertIn("first window diagnostic", lines[0])
            self.assertIn("second window diagnostic", lines[1])

    def test_handoff_log_writes_one_record_per_line(self):
        import tempfile
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as folder:
            with patch.dict(updater.os.environ, {"LOCALAPPDATA": folder}):
                updater._log_handoff("first diagnostic")
                updater._log_handoff("second diagnostic")
            log_path = Path(folder) / "VBCCPAS" / "updater-launch.log"
            lines = log_path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2)
            self.assertIn("first diagnostic", lines[0])
            self.assertIn("second diagnostic", lines[1])
    def test_returns_none_when_latest_release_is_current_build(self):
        commit = "a" * 40
        with patch.object(updater, "_request", return_value=FakeResponse(release_payload())):
            self.assertIsNone(updater.check_for_update(commit))

    def test_force_mode_returns_current_release_for_repair(self):
        payload = release_payload()
        with patch.object(updater, "_request", return_value=FakeResponse(payload)):
            result = updater.check_for_update("a" * 40, force=True)
        self.assertEqual(result["tag_name"], "build-" + "a" * 40)
        self.assertEqual(result["_update_asset"]["digest"], "b" * 64)

    def test_recovery_bootstrap_is_invoked_when_present(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "updater-recovery.ps1"
            script.write_text("param([switch]$RestartAfterRecovery)", encoding="utf-8")
            completed = type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()
            with patch.object(updater.subprocess, "run", return_value=completed) as run:
                updater.recover_interrupted_update(Path(folder) / "VBCCPAS-Soft.exe", script)
            self.assertIn("-RecoverOnly", run.call_args.args[0])
            self.assertIn("-RestartAfterRecovery", run.call_args.args[0])

    def test_older_recovery_bootstrap_does_not_receive_new_switch(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "updater-recovery.ps1"
            script.write_text("# older recovery bootstrap", encoding="utf-8")
            completed = type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()
            with patch.object(updater.subprocess, "run", return_value=completed) as run:
                updater.recover_interrupted_update(Path(folder) / "VBCCPAS-Soft.exe", script)
            self.assertIn("-RecoverOnly", run.call_args.args[0])
            self.assertNotIn("-RestartAfterRecovery", run.call_args.args[0])

    def test_recovery_bootstrap_failure_blocks_new_update(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "updater-recovery.ps1"
            script.write_text("# recovery bootstrap", encoding="utf-8")
            completed = type("Result", (), {"returncode": 1, "stdout": "", "stderr": "rollback failed"})()
            with patch.object(updater.subprocess, "run", return_value=completed):
                with self.assertRaisesRegex(RuntimeError, "rollback failed"):
                    updater.recover_interrupted_update(Path(folder) / "VBCCPAS-Soft.exe", script)

    def test_returns_verified_asset_details_for_new_build(self):
        payload = release_payload()
        with patch.object(updater, "_request", return_value=FakeResponse(payload)):
            result = updater.check_for_update("c" * 40)
        self.assertEqual(result["_update_asset"]["digest"], "b" * 64)
        self.assertEqual(result["_update_asset"]["size"], 1234)

    def test_rejects_release_without_sha256_digest(self):
        payload = release_payload(digest="")
        with patch.object(updater, "_request", return_value=FakeResponse(payload)):
            with self.assertRaisesRegex(ValueError, "SHA-256 checksum"):
                updater.check_for_update("c" * 40)

    def test_rejects_malformed_build_tag(self):
        payload = release_payload(tag="latest")
        with patch.object(updater, "_request", return_value=FakeResponse(payload)):
            with self.assertRaisesRegex(ValueError, "build tag"):
                updater.check_for_update("c" * 40)

    def test_rejects_untrusted_download_url(self):
        payload = release_payload()
        payload["assets"][0]["url"] = "https://example.com/update.zip"
        with patch.object(updater, "_request", return_value=FakeResponse(payload)):
            with self.assertRaisesRegex(ValueError, "private update-asset API address"):
                updater.check_for_update("c" * 40)

    def test_download_rejects_incomplete_package_before_launch(self):
        import tempfile
        package = complete_package_bytes()
        release = {"_update_asset": {
            "url": "https://api.github.com/repos/" + updater.REPOSITORY + "/releases/assets/12345",
            "size": len(package) + 1,
            "digest": __import__("hashlib").sha256(package).hexdigest(),
        }}
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "VBCCPAS-Soft.exe"
            target.write_bytes(b"old application")
            with patch.object(updater, "_request", return_value=FakeBinaryResponse(package)), \
                 patch.object(updater.subprocess, "Popen") as launch:
                with self.assertRaisesRegex(ValueError, "incomplete"):
                    updater.download_and_launch(release, target, 0)
            launch.assert_not_called()
            self.assertEqual(target.read_bytes(), b"old application")

    def test_download_rejects_bad_sha256_before_launch(self):
        import tempfile
        package = complete_package_bytes()
        release = {"_update_asset": {
            "url": "https://api.github.com/repos/" + updater.REPOSITORY + "/releases/assets/12345",
            "size": len(package),
            "digest": "0" * 64,
        }}
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "VBCCPAS-Soft.exe"
            target.write_bytes(b"old application")
            with patch.object(updater, "_request", return_value=FakeBinaryResponse(package)), \
                 patch.object(updater.subprocess, "Popen") as launch:
                with self.assertRaisesRegex(ValueError, "checksum"):
                    updater.download_and_launch(release, target, 0)
            launch.assert_not_called()
            self.assertEqual(target.read_bytes(), b"old application")

    def test_download_verifies_and_launches_a_complete_package(self):
        import hashlib
        import shutil
        import tempfile
        package = complete_package_bytes()
        release = {"_update_asset": {
            "url": "https://api.github.com/repos/" + updater.REPOSITORY + "/releases/assets/12345",
            "size": len(package),
            "digest": hashlib.sha256(package).hexdigest(),
        }}
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "VBCCPAS-Soft.exe"
            target.write_bytes(b"old application")
            with patch.object(updater, "_request", return_value=FakeBinaryResponse(package)) as download, \
                 patch.object(updater.subprocess, "Popen") as launch:
                updater.download_and_launch(release, target, 0)
            download.assert_called_once_with(release["_update_asset"]["url"], accept="application/octet-stream", timeout=60)
            launch.assert_called_once()
            command = launch.call_args.args[0]
            script_path = Path(command[command.index("-File") + 1])
            self.assertEqual(script_path.name, "updater.ps1")
            self.assertTrue((script_path.parent / updater.MANIFEST_NAME).is_file())
            self.assertEqual(target.read_bytes(), b"old application")
            shutil.rmtree(script_path.parent.parent, ignore_errors=True)


    def test_elevated_handoff_exit_keeps_staged_package_available(self):
        import hashlib
        import shutil
        import tempfile
        from unittest.mock import MagicMock
        package = complete_package_bytes()
        release = {"_update_asset": {
            "url": "https://api.github.com/repos/" + updater.REPOSITORY + "/releases/assets/12345",
            "size": len(package),
            "digest": hashlib.sha256(package).hexdigest(),
        }}
        with tempfile.TemporaryDirectory() as folder:
            local_app_data = Path(folder) / "local"
            local_app_data.mkdir()
            target = Path(folder) / "VBCCPAS-Soft.exe"
            target.write_bytes(b"old application")
            child = MagicMock()
            child.pid = 4567
            child.wait.return_value = updater.ELEVATED_HANDOFF_EXIT_CODE
            with patch.dict(updater.os.environ, {"LOCALAPPDATA": str(local_app_data)}), \
                 patch.object(updater, "_request", return_value=FakeBinaryResponse(package)), \
                 patch.object(updater.subprocess, "Popen", return_value=child) as launch:
                updater.download_and_launch(release, target, 0, updater_process_id=1234)
                command = launch.call_args.args[0]
                payload = Path(command[command.index("-PackageDirectory") + 1])
                stage = payload.parent
                self.assertTrue(payload.is_dir())
                self.assertTrue((payload / "VBCCPAS-Soft.exe").is_file())
                log = (local_app_data / "VBCCPAS" / "updater-launch.log").read_text(encoding="utf-8")
                self.assertIn("preserving staged package for the elevated process", log)
            shutil.rmtree(stage, ignore_errors=True)


    def test_private_repository_request_requires_saved_token(self):
        with patch.object(updater, "get_github_token", side_effect=RuntimeError("token required")):
            with patch.object(updater.urllib.request, "urlopen") as open_url:
                with self.assertRaisesRegex(RuntimeError, "token required"):
                    updater._request("https://api.github.com/repos/" + updater.REPOSITORY)
                open_url.assert_not_called()

    def test_private_repository_request_sends_bearer_token(self):
        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *_args):
                return False
        with patch.object(updater, "get_github_token", return_value="github_pat_test_token"):
            with patch.object(updater.urllib.request, "urlopen", return_value=Response()) as open_url:
                with updater._request("https://api.github.com/repos/" + updater.REPOSITORY):
                    pass
        request = open_url.call_args.args[0]
        self.assertEqual(request.get_header("Authorization"), "Bearer github_pat_test_token")

    def test_github_token_is_verified_against_the_exact_private_release(self):
        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *_args):
                return False
            def read(self, _limit=-1):
                return json.dumps({
                    "tag_name": "build-" + "a" * 40,
                    "draft": False,
                    "prerelease": False,
                    "assets": [{
                        "name": updater.UPDATE_ASSET,
                        "url": "https://api.github.com/repos/" + updater.REPOSITORY + "/releases/assets/123",
                    }],
                }).encode("utf-8")
        with patch.object(updater.urllib.request, "urlopen", return_value=Response()) as open_url:
            self.assertTrue(updater.validate_github_token("github_pat_valid_test_token_123456"))
        request = open_url.call_args.args[0]
        self.assertEqual(request.get_header("Authorization"), "Bearer github_pat_valid_test_token_123456")
        self.assertEqual(request.full_url, updater.RELEASE_API)

    def test_github_token_rejects_release_without_the_windows_package(self):
        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *_args):
                return False
            def read(self, _limit=-1):
                return json.dumps({
                    "tag_name": "build-" + "a" * 40,
                    "draft": False,
                    "prerelease": False,
                    "assets": [],
                }).encode("utf-8")
        with patch.object(updater.urllib.request, "urlopen", return_value=Response()):
            with self.assertRaisesRegex(ValueError, "package is unavailable"):
                updater.validate_github_token("github_pat_valid_test_token_123456")

    def test_github_token_is_saved_only_after_release_validation(self):
        class FakeKeyring:
            def __init__(self):
                self.saved = None
            def set_password(self, service, username, token):
                self.saved = (service, username, token)
        backend = FakeKeyring()
        with patch.object(updater, "validate_github_token") as validate:
            with patch.object(updater, "_credential_store", return_value=backend):
                self.assertTrue(updater.save_github_token("github_pat_valid_test_token_123456"))
        validate.assert_called_once_with("github_pat_valid_test_token_123456")
        self.assertEqual(
            backend.saved,
            (updater.GITHUB_TOKEN_SERVICE, updater.GITHUB_TOKEN_USERNAME,
             "github_pat_valid_test_token_123456"),
        )


    def test_download_retries_a_transient_network_failure(self):
        import hashlib
        import tempfile
        from urllib.error import URLError
        package = complete_package_bytes()
        asset = {
            "url": "https://api.github.com/repos/" + updater.REPOSITORY + "/releases/assets/12345",
            "size": len(package),
            "digest": hashlib.sha256(package).hexdigest(),
        }
        with patch.object(updater, "_request", side_effect=[URLError("temporary network issue"), FakeBinaryResponse(package)]) as download:
            with patch.object(updater.time, "sleep") as sleep:
                result = updater._download_verified_package(asset)
        self.assertEqual(result, package)
        self.assertEqual(download.call_count, 2)
        sleep.assert_called_once_with(1)


if __name__ == "__main__":
    unittest.main()
