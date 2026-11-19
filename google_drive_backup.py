"""Google Drive backup support for VBCCPAS Soft.

Uses the least-privilege drive.file scope. OAuth client JSON is copied to the
current user's VBCCPAS profile; refresh tokens are stored with keyring
(Windows Credential Manager on Windows), never in the repository.
"""
from __future__ import annotations

import hashlib
import io
import shutil
import json
import os
import sqlite3
import tempfile
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

APP_FOLDER_NAME = "VBCCPAS Database Archives"
OAUTH_SCOPE = ["https://www.googleapis.com/auth/drive.file"]
KEYRING_SERVICE = "VBCCPAS Soft Google Drive"
KEYRING_USER = "oauth-token"


def user_data_dir() -> Path:
    root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share")
    path = root / "VBCCPAS" / "GoogleDrive"
    path.mkdir(parents=True, exist_ok=True)
    return path


def credentials_path() -> Path:
    return user_data_dir() / "credentials.json"


def _load_google_dependencies():
    try:
        import keyring
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build
        from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload
    except ImportError as exc:
        raise RuntimeError(
            "Google Drive support is not installed. Update VBCCPAS Soft to a build "
            "that includes its Google Drive components."
        ) from exc
    return keyring, Request, Credentials, InstalledAppFlow, build, MediaFileUpload, MediaIoBaseDownload, AESGCM


def store_oauth_client(source_json: str | os.PathLike[str]) -> Path:
    """Validate and copy the downloaded desktop OAuth client file into AppData."""
    source = Path(source_json).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError("The selected OAuth JSON file does not exist.")
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("The selected file is not valid OAuth JSON.") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("installed"), dict):
        raise ValueError("Select the OAuth client JSON for a Desktop app, not a web client.")
    installed = payload["installed"]
    if not installed.get("client_id") or not installed.get("client_secret") or not installed.get("auth_uri") or not installed.get("token_uri"):
        raise ValueError("The OAuth desktop client file is missing required fields.")
    destination = credentials_path()
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    try:
        os.chmod(destination, 0o600)
    except OSError:
        pass
    return destination


def _credentials():
    keyring, Request, Credentials, InstalledAppFlow, build, MediaFileUpload, MediaIoBaseDownload, AESGCM = _load_google_dependencies()
    token_text = keyring.get_password(KEYRING_SERVICE, KEYRING_USER)
    creds = None
    if token_text:
        try:
            creds = Credentials.from_authorized_user_info(json.loads(token_text), OAUTH_SCOPE)
        except (ValueError, TypeError, json.JSONDecodeError):
            keyring.delete_password(KEYRING_SERVICE, KEYRING_USER)
            creds = None
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except Exception as exc:
            from google.auth.exceptions import RefreshError
            if not isinstance(exc, RefreshError):
                raise
            try:
                keyring.delete_password(KEYRING_SERVICE, KEYRING_USER)
            except Exception:
                pass
            creds = None
    if not creds or not creds.valid:
        client_file = credentials_path()
        if not client_file.is_file():
            raise FileNotFoundError("Connect your Google account by selecting the OAuth desktop JSON file first.")
        flow = InstalledAppFlow.from_client_secrets_file(
            str(client_file), OAUTH_SCOPE, autogenerate_code_verifier=True
        )
        creds = flow.run_local_server(host="127.0.0.1", port=0, open_browser=True)
    keyring.set_password(KEYRING_SERVICE, KEYRING_USER, creds.to_json())
    return creds, (keyring, Request, Credentials, InstalledAppFlow, build, MediaFileUpload, MediaIoBaseDownload)


def drive_service():
    creds, deps = _credentials()
    return deps[4]("drive", "v3", credentials=creds, cache_discovery=False), deps


def database_report(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Read-only SQLite integrity, row counts and SHA-256 for a database."""
    db = Path(path).expanduser().resolve()
    if not db.is_file():
        raise FileNotFoundError(f"Database not found: {db}")
    uri = db.as_uri() + "?mode=ro"
    with sqlite3.connect(uri, uri=True, timeout=15) as conn:
        integrity_rows = conn.execute("PRAGMA integrity_check").fetchall()
        integrity = [row[0] for row in integrity_rows]
        if integrity != ["ok"]:
            raise sqlite3.DatabaseError("SQLite integrity check failed: " + "; ".join(integrity))
        tables = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        counts = {}
        for (table,) in tables:
            quoted = '"' + table.replace('"', '""') + '"'
            counts[table] = conn.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0]
    digest = hashlib.sha256()
    with db.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return {"integrity": "ok", "tables": counts, "sha256": digest.hexdigest(), "size": db.stat().st_size}


def create_backup(database_path: str | os.PathLike[str], backup_dir: str | os.PathLike[str]) -> tuple[Path, dict[str, Any]]:
    """Create an online backup and verify integrity/table counts before upload."""
    source = Path(database_path).expanduser().resolve()
    before = database_report(source)
    directory = Path(backup_dir).expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    destination = directory / f"VBCCPAS_{stamp}_{before['sha256'][:10]}.db"
    fd, temporary_name = tempfile.mkstemp(prefix=".vbccpas-", suffix=".tmp", dir=directory)
    os.close(fd)
    temporary = Path(temporary_name)
    try:
        with sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=15) as src:
            with sqlite3.connect(str(temporary), timeout=15) as dst:
                src.backup(dst)
        after = database_report(temporary)
        if after["integrity"] != "ok" or after["tables"] != before["tables"]:
            raise sqlite3.DatabaseError("Backup verification failed: integrity or table counts differ.")
        os.replace(temporary, destination)
        return destination, after
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def _ensure_archive_folder(service) -> str:
    response = service.files().list(
        q="name = '{}' and mimeType = 'application/vnd.google-apps.folder' and trashed = false".format(APP_FOLDER_NAME),
        spaces="drive", fields="files(id,name)", pageSize=100,
    ).execute()
    folders = response.get("files", [])
    if folders:
        return folders[0]["id"]
    folder = service.files().create(body={
        "name": APP_FOLDER_NAME, "mimeType": "application/vnd.google-apps.folder"
    }, fields="id").execute()
    return folder["id"]


def encrypt_backup_file(source: str | os.PathLike[str], destination: str | os.PathLike[str], key: bytes) -> Path:
    """Write an authenticated AES-256-GCM encrypted archive."""
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError as exc:
        raise RuntimeError("Cryptographic support is not installed.") from exc
    if len(key) != 32:
        raise ValueError("Backup encryption key must be 256 bits.")
    source_path = Path(source)
    destination_path = Path(destination)
    nonce = secrets.token_bytes(12)
    ciphertext = AESGCM(key).encrypt(nonce, source_path.read_bytes(), b"VBCCPAS-DB-BACKUP")
    destination_path.write_bytes(b"VBCCPAS-AESGCM-1" + nonce + ciphertext)
    try:
        os.chmod(destination_path, 0o600)
    except OSError:
        pass
    return destination_path


def decrypt_backup_bytes(payload: bytes, key: bytes) -> bytes:
    """Authenticate and decrypt an archive; reject unknown or modified data."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    magic = b"VBCCPAS-AESGCM-1"
    if not payload.startswith(magic) or len(payload) < len(magic) + 12 + 16:
        raise ValueError("Unrecognised or incomplete VBCCPAS encrypted backup.")
    nonce = payload[len(magic):len(magic) + 12]
    return AESGCM(key).decrypt(nonce, payload[len(magic) + 12:], b"VBCCPAS-DB-BACKUP")


def upload_backup(backup_path: str | os.PathLike[str], report: dict[str, Any] | None = None) -> dict[str, Any]:
    """Upload a verified backup and confirm Drive's size and MD5 metadata."""
    path = Path(backup_path).resolve()
    report = report or database_report(path)
    if report.get("integrity") != "ok" or report.get("size") != path.stat().st_size:
        raise ValueError("Only a locally verified, unchanged backup can be uploaded.")
    if not recovery_key_exported():
        raise RuntimeError(
            "Export the backup recovery key from Maintenance & Backups before uploading. "
            "Keep that key in a separate secure location; it is required if this Windows profile is lost."
        )
    # Never silently rotate a missing key: that would make older archives
    # unrecoverable with the user's existing recovery-key file.
    encryption_key = get_backup_encryption_key()
    service, deps = drive_service()
    MediaFileUpload = deps[5]
    current_report = database_report(path)
    if current_report["sha256"] != report["sha256"] or current_report["tables"] != report["tables"]:
        raise ValueError("The backup changed after verification; create a fresh backup before uploading.")
    encrypted_path = path.with_name(path.name + ".vbccpas.enc")
    try:
        encrypt_backup_file(path, encrypted_path, encryption_key)
        folder_id = _ensure_archive_folder(service)
        metadata = {
            "name": path.name + ".vbccpas.enc",
            "parents": [folder_id],
            "description": json.dumps({
                "application": "VBCCPAS Soft",
                "verified_sqlite_integrity": True,
                "sha256": report["sha256"],
                "uploaded_at": datetime.now(timezone.utc).isoformat(),
                "table_counts": report["tables"],
            }, sort_keys=True),
        }
        media = MediaFileUpload(str(encrypted_path), mimetype="application/octet-stream", resumable=True)
        result = service.files().create(body=metadata, media_body=media, fields="id,name,size,md5Checksum").execute()
        if int(result.get("size", -1)) != encrypted_path.stat().st_size:
            raise IOError("Google Drive upload size verification failed.")
        if result.get("md5Checksum"):
            digest = hashlib.md5()
            with encrypted_path.open("rb") as uploaded_file:
                for chunk in iter(lambda: uploaded_file.read(1024 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest().lower() != result["md5Checksum"].lower():
                raise IOError("Google Drive upload checksum verification failed.")
        return {"id": result["id"], "name": result["name"], "size": int(result["size"]),
                "sha256": report["sha256"], "encrypted": True, "md5": result.get("md5Checksum")}
    finally:
        encrypted_path.unlink(missing_ok=True)



def get_backup_encryption_key(create: bool = False) -> bytes:
    """Retrieve the local AES key, optionally creating it for first use."""
    keyring, *_ = _load_google_dependencies()
    stored = keyring.get_password(KEYRING_SERVICE, "backup-encryption-key")
    if stored:
        try:
            key = bytes.fromhex(stored)
        except ValueError as exc:
            raise ValueError("The saved backup encryption key is invalid.") from exc
        if len(key) != 32:
            raise ValueError("The saved backup encryption key has an invalid length.")
        return key
    if not create:
        raise FileNotFoundError("No local backup encryption key is available.")
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    key = AESGCM.generate_key(bit_length=256)
    keyring.set_password(KEYRING_SERVICE, "backup-encryption-key", key.hex())
    return key


def export_backup_recovery_key(destination: str | os.PathLike[str]) -> Path:
    """Export the encryption key to a user-selected offline recovery file."""
    key = get_backup_encryption_key(create=True)
    target = Path(destination).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("VBCCPAS-RECOVERY-KEY-1\n" + key.hex() + "\n", encoding="utf-8")
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    marker = user_data_dir() / "recovery-key-exported.txt"
    marker.write_text(datetime.now(timezone.utc).isoformat(), encoding="utf-8")
    try:
        os.chmod(marker, 0o600)
    except OSError:
        pass
    return target


def recovery_key_exported() -> bool:
    """Whether the user has exported a separate recovery copy of the AES key."""
    return (user_data_dir() / "recovery-key-exported.txt").is_file()


def _store_backup_encryption_key(key: bytes) -> None:
    """Restore the local Credential Manager copy from a verified recovery key."""
    if len(key) != 32:
        raise ValueError("Backup encryption key must be 256 bits.")
    import keyring
    keyring.set_password(KEYRING_SERVICE, "backup-encryption-key", key.hex())


def _read_recovery_key(path: str | os.PathLike[str]) -> bytes:
    lines = Path(path).expanduser().read_text(encoding="utf-8").splitlines()
    if len(lines) != 2 or lines[0] != "VBCCPAS-RECOVERY-KEY-1":
        raise ValueError("This is not a valid VBCCPAS recovery-key file.")
    try:
        key = bytes.fromhex(lines[1])
    except ValueError as exc:
        raise ValueError("The recovery-key file is invalid.") from exc
    if len(key) != 32:
        raise ValueError("The recovery key has an invalid length.")
    return key


def list_drive_backups() -> list[dict[str, Any]]:
    """List this application's encrypted archives in its private Drive folder."""
    service, _ = drive_service()
    folder_id = _ensure_archive_folder(service)
    response = service.files().list(
        q="'{}' in parents and trashed = false".format(folder_id),
        spaces="drive", orderBy="createdTime desc",
        fields="files(id,name,size,createdTime,description,mimeType)",
        pageSize=100,
    ).execute()
    return [item for item in response.get("files", [])
            if item.get("name", "").endswith(".vbccpas.enc")]


def download_drive_backup(file_id: str, destination: str | os.PathLike[str]) -> Path:
    """Download an encrypted archive to a local file without decrypting it."""
    service, deps = drive_service()
    MediaIoBaseDownload = deps[6]
    target = Path(destination).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    request = service.files().get_media(fileId=file_id)
    temporary = target.with_name(target.name + ".download")
    try:
        with temporary.open("wb") as stream:
            downloader = MediaIoBaseDownload(stream, request)
            done = False
            while not done:
                _, done = downloader.next_chunk()
        if temporary.stat().st_size == 0:
            raise IOError("Google Drive returned an empty backup file.")
        os.replace(temporary, target)
        return target
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def restore_backup(
    encrypted_archive: str | os.PathLike[str],
    database_path: str | os.PathLike[str],
    recovery_key_file: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Validate/decrypt an archive, preserve the current DB, then replace atomically."""
    archive = Path(encrypted_archive).expanduser().resolve()
    target = Path(database_path).expanduser().resolve()
    if not archive.is_file():
        raise FileNotFoundError("The selected encrypted backup does not exist.")
    key = _read_recovery_key(recovery_key_file) if recovery_key_file else get_backup_encryption_key()
    plaintext = decrypt_backup_bytes(archive.read_bytes(), key)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, staged_name = tempfile.mkstemp(prefix=".vbccpas-restore-", suffix=".db", dir=target.parent)
    os.close(fd)
    staged = Path(staged_name)
    try:
        staged.write_bytes(plaintext)
        staged_report = database_report(staged)
        if recovery_key_file:
            _store_backup_encryption_key(key)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        preserved = None
        preserved_sidecars = []
        target_sidecars = [Path(str(target) + suffix) for suffix in ("-wal", "-shm", "-journal")]
        if target.exists():
            preserved = target.with_name(target.name + ".pre-restore-" + stamp + ".bak")
            shutil.copy2(target, preserved)
            for sidecar in target_sidecars:
                if sidecar.exists():
                    saved_sidecar = Path(str(preserved) + sidecar.name[len(target.name):])
                    shutil.copy2(sidecar, saved_sidecar)
                    preserved_sidecars.append((sidecar, saved_sidecar))
        try:
            # Old SQLite WAL/journal files must not be replayed against the
            # restored database. They are preserved alongside the rollback copy.
            for sidecar in target_sidecars:
                sidecar.unlink(missing_ok=True)
            os.replace(staged, target)
        except Exception:
            for original, saved in preserved_sidecars:
                if saved.exists():
                    shutil.copy2(saved, original)
            raise
        return {"restored": str(target), "report": staged_report,
                "previous_database_backup": str(preserved) if preserved else None}
    except Exception:
        staged.unlink(missing_ok=True)
        raise


def scheduled_backup_due(now: datetime | None = None) -> bool:
    """Return true if no successful automatic backup has been recorded today."""
    current = now or datetime.now().astimezone()
    marker = user_data_dir() / "last-successful-backup.txt"
    try:
        saved = datetime.fromisoformat(marker.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return True
    return saved.date() < current.date()


def mark_scheduled_backup(now: datetime | None = None) -> Path:
    """Record a successful automatic or manual cloud backup date."""
    current = now or datetime.now().astimezone()
    marker = user_data_dir() / "last-successful-backup.txt"
    marker.write_text(current.isoformat(), encoding="utf-8")
    try:
        os.chmod(marker, 0o600)
    except OSError:
        pass
    return marker


def disconnect_google_account() -> None:
    keyring, *_ = _load_google_dependencies()
    try:
        keyring.delete_password(KEYRING_SERVICE, KEYRING_USER)
    except Exception:
        pass
