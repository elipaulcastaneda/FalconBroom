"""Passphrase-encrypted logical backups for authenticated cloud accounts."""

import json
import os
import shutil
import stat
import tempfile
import uuid
import zipfile
import zlib
from pathlib import Path, PurePosixPath

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from . import desktop_vault

_MAGIC = b"FBACCT1\0"
_SALT_SIZE = 16
_NONCE_SIZE = 12
_TAG_SIZE = 16
_HEADER_SIZE = len(_MAGIC) + _SALT_SIZE + _NONCE_SIZE
_MAX_ARCHIVE_ENTRIES = 100_000
_MAX_RECORD_JSON_BYTES = 128 * 1024 * 1024
_STORAGE_RESERVE_BYTES = 512 * 1024 * 1024
_ROOTS = frozenset({"uploads", "outputs", "recipes", "history", "inspections"})


class AccountBackupError(ValueError):
    pass


def _passphrase_key(passphrase: str, salt: bytes) -> bytes:
    if not isinstance(passphrase, str) or not 20 <= len(passphrase) <= 1024:
        raise AccountBackupError("Use a passphrase of 20 to 1024 characters.")
    try:
        password = passphrase.encode("utf-8")
    except UnicodeError as error:
        raise AccountBackupError("The passphrase must be valid UTF-8.") from error
    return Scrypt(salt=salt, length=32, n=2**15, r=8, p=1).derive(password)


def _redirected(path: Path) -> bool:
    return path.is_symlink() or bool(getattr(path, "is_junction", lambda: False)())


def _private_temp_root(path: Path) -> Path:
    if _redirected(path):
        raise AccountBackupError("Temporary storage is redirected.")
    path.mkdir(parents=True, exist_ok=True)
    return path.resolve()


def _owner_id(record) -> str | None:
    if not isinstance(record, dict) or not isinstance(record.get("owner"), dict):
        return None
    value = record["owner"].get("user_id")
    return str(value) if value is not None else None


def _read_json(path: Path):
    try:
        return json.loads(desktop_vault.read_text(path))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise AccountBackupError("An account record could not be read for backup.") from error


def _account_files(user_id: str, roots: dict[str, Path]) -> list[tuple[str, Path]]:
    if set(roots) != _ROOTS:
        raise AccountBackupError("Account backup storage roots are invalid.")
    selected = []
    for root_name in sorted(_ROOTS):
        root = Path(roots[root_name])
        if _redirected(root):
            raise AccountBackupError("Account storage is redirected.")
        if not root.exists():
            continue
        root = root.resolve()

        def fail_walk(error):
            raise AccountBackupError("Cannot inspect all account files for backup.") from error

        for folder, directories, _ in os.walk(root, topdown=True, onerror=fail_walk, followlinks=False):
            current = Path(folder)
            for directory in directories:
                child = current / directory
                if _redirected(child) or not child.resolve().is_relative_to(root):
                    raise AccountBackupError("Account storage contains a redirected directory.")
            for path in desktop_vault.logical_files(current):
                relative = path.relative_to(root)
                if path.name.endswith(".meta.json"):
                    continue
                encrypted = desktop_vault.encrypted_path(path)
                if _redirected(path) or _redirected(encrypted):
                    raise AccountBackupError("Account storage contains a redirected record.")
                record = None
                if path.suffix.lower() == ".json":
                    record = _read_json(path)
                    if (
                        not isinstance(record, dict)
                        or _owner_id(record) != user_id
                        or record.get("type") == "local_folder_helper_device"
                    ):
                        continue
                metadata_path = path.with_name(path.name + ".meta.json")
                if desktop_vault.exists(metadata_path):
                    if _redirected(metadata_path) or _redirected(desktop_vault.encrypted_path(metadata_path)):
                        raise AccountBackupError("Account metadata is redirected.")
                    if _owner_id(_read_json(metadata_path)) != user_id:
                        continue
                elif record is None:
                    continue
                archive_path = PurePosixPath(".data", root_name, *relative.parts).as_posix()
                selected.append((archive_path, path))
                if desktop_vault.exists(metadata_path):
                    metadata_relative = relative.with_name(relative.name + ".meta.json")
                    metadata_archive_path = PurePosixPath(
                        ".data", root_name, *metadata_relative.parts,
                    ).as_posix()
                    selected.append((metadata_archive_path, metadata_path))
    return selected


class _EncryptingWriter:
    def __init__(self, output, encryptor):
        self.output = output
        self.encryptor = encryptor
        self.finished = False

    def write(self, data: bytes) -> int:
        encrypted = self.encryptor.update(data)
        if encrypted:
            self.output.write(encrypted)
        return len(data)

    def flush(self):
        self.output.flush()

    def finish(self):
        if self.finished:
            return
        tail = self.encryptor.finalize()
        if tail:
            self.output.write(tail)
        self.output.write(self.encryptor.tag)
        self.output.flush()
        os.fsync(self.output.fileno())
        self.finished = True


def create_backup(
    user_id: str, roots: dict[str, Path], temp_root: Path, passphrase: str,
) -> Path:
    if not isinstance(user_id, str) or not user_id:
        raise AccountBackupError("A signed-in account is required.")
    temp_root = _private_temp_root(Path(temp_root))
    selected = _account_files(user_id, roots)
    estimate = sum(
        (encrypted if encrypted.is_file() else path).stat().st_size
        for _, path in selected
        for encrypted in (desktop_vault.encrypted_path(path),)
    )
    if shutil.disk_usage(temp_root).free < estimate + _STORAGE_RESERVE_BYTES:
        raise AccountBackupError(
            "Not enough temporary storage to safely create an account backup."
        )
    salt, nonce = os.urandom(_SALT_SIZE), os.urandom(_NONCE_SIZE)
    header = _MAGIC + salt + nonce
    key = _passphrase_key(passphrase, salt)
    encryptor = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
    encryptor.authenticate_additional_data(header)
    destination = temp_root / f"account-backup-{uuid.uuid4().hex}.fbaccountbackup"
    try:
        with destination.open("xb") as output:
            output.write(header)
            encrypted_output = _EncryptingWriter(output, encryptor)
            with zipfile.ZipFile(
                encrypted_output, mode="w", compression=zipfile.ZIP_DEFLATED,
                allowZip64=True,
            ) as archive:
                manifest = {
                    "format": "falconbroom-account-backup",
                    "version": 1,
                    "account_id": user_id,
                    "files": [name for name, _ in selected],
                }
                archive.writestr(
                    "manifest.json",
                    json.dumps(manifest, separators=(",", ":"), ensure_ascii=True),
                )
                for name, path in selected:
                    with archive.open(name, "w", force_zip64=True) as target:
                        desktop_vault.copy_plaintext_to(path, target)
            encrypted_output.finish()
        try:
            destination.chmod(stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            destination.unlink(missing_ok=True)
            raise
        return destination
    except BaseException:
        destination.unlink(missing_ok=True)
        raise


def _decrypt_archive(source: Path, destination: Path, passphrase: str) -> None:
    try:
        size = source.stat().st_size
        if size < _HEADER_SIZE + _TAG_SIZE:
            raise AccountBackupError("Unrecognized account backup.")
        with source.open("rb") as encrypted, destination.open("xb") as archive:
            destination.chmod(stat.S_IRUSR | stat.S_IWUSR)
            header = encrypted.read(_HEADER_SIZE)
            if len(header) != _HEADER_SIZE or not header.startswith(_MAGIC):
                raise AccountBackupError("Unrecognized account backup.")
            salt = header[len(_MAGIC):len(_MAGIC) + _SALT_SIZE]
            nonce = header[len(_MAGIC) + _SALT_SIZE:]
            encrypted.seek(-_TAG_SIZE, os.SEEK_END)
            tag = encrypted.read(_TAG_SIZE)
            encrypted.seek(_HEADER_SIZE)
            remaining = size - _HEADER_SIZE - _TAG_SIZE
            if shutil.disk_usage(destination.parent).free < remaining + _STORAGE_RESERVE_BYTES:
                raise AccountBackupError(
                    "Not enough temporary storage to safely restore this backup."
                )
            decryptor = Cipher(
                algorithms.AES(_passphrase_key(passphrase, salt)),
                modes.GCM(nonce, tag),
            ).decryptor()
            decryptor.authenticate_additional_data(header)
            while remaining:
                chunk = encrypted.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise AccountBackupError("The account backup is truncated.")
                remaining -= len(chunk)
                plain = decryptor.update(chunk)
                if plain:
                    if shutil.disk_usage(destination.parent).free < len(plain) + _STORAGE_RESERVE_BYTES:
                        raise AccountBackupError(
                            "The backup exceeds the currently available temporary storage."
                        )
                    archive.write(plain)
            tail = decryptor.finalize()
            if tail:
                if shutil.disk_usage(destination.parent).free < len(tail) + _STORAGE_RESERVE_BYTES:
                    raise AccountBackupError(
                        "The backup exceeds the currently available temporary storage."
                    )
                archive.write(tail)
            archive.flush()
            os.fsync(archive.fileno())
    except InvalidTag as error:
        raise AccountBackupError("The account backup or passphrase is incorrect.") from error
    except OSError as error:
        raise AccountBackupError("The account backup could not be read.") from error


def _member_path(name: str) -> tuple[str, PurePosixPath]:
    path = PurePosixPath(name)
    if (
        path.is_absolute() or len(path.parts) < 3 or path.parts[0] != ".data"
        or path.parts[1] not in _ROOTS or path.parts[2] in {"", ".", ".."}
        or any(part in {"", ".", ".."} or ":" in part for part in path.parts)
        or "\\" in name or path.as_posix() != name
    ):
        raise AccountBackupError("The backup contains an invalid storage path.")
    return path.parts[1], PurePosixPath(*path.parts[2:])


def _validate_archive(archive: zipfile.ZipFile, user_id: str):
    infos = archive.infolist()
    if len(infos) > _MAX_ARCHIVE_ENTRIES:
        raise AccountBackupError("The backup contains too many files.")
    by_name = {}
    for info in infos:
        if info.filename in by_name or info.is_dir():
            raise AccountBackupError("The backup contains duplicate or invalid files.")
        if (
            info.flag_bits & 0x1
            or info.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
        ):
            raise AccountBackupError("The backup uses an unsupported archive encoding.")
        if stat.S_ISLNK(info.external_attr >> 16):
            raise AccountBackupError("The backup contains an invalid file.")
        by_name[info.filename] = info
    if "manifest.json" not in by_name:
        raise AccountBackupError("The backup manifest is missing.")
    if by_name["manifest.json"].file_size > 16 * 1024 * 1024:
        raise AccountBackupError("The backup manifest is too large.")
    try:
        manifest = json.loads(archive.read("manifest.json"))
    except (KeyError, UnicodeError, json.JSONDecodeError, zipfile.BadZipFile, zlib.error) as error:
        raise AccountBackupError("The backup manifest is invalid.") from error
    if (
        not isinstance(manifest, dict)
        or manifest.get("format") != "falconbroom-account-backup"
        or manifest.get("version") != 1
        or manifest.get("account_id") != user_id
        or not isinstance(manifest.get("files"), list)
        or len(manifest["files"]) != len(by_name) - 1
    ):
        raise AccountBackupError("This backup does not belong to the signed-in account.")
    expected = set()
    for name in manifest["files"]:
        if not isinstance(name, str) or name in expected or name == "manifest.json":
            raise AccountBackupError("The backup manifest has an invalid file list.")
        root_name, relative = _member_path(name)
        if name not in by_name:
            raise AccountBackupError("A file listed in the backup is missing.")
        expected.add(name)
        if relative.suffix.lower() == ".json" and by_name[name].file_size > _MAX_RECORD_JSON_BYTES:
            raise AccountBackupError("An account record in the backup is too large to validate.")
        if relative.as_posix().endswith(".meta.json"):
            try:
                metadata = json.loads(archive.read(name))
            except (UnicodeError, json.JSONDecodeError, zipfile.BadZipFile, zlib.error) as error:
                raise AccountBackupError("Account ownership metadata is invalid.") from error
            if _owner_id(metadata) != user_id:
                raise AccountBackupError("The backup contains data owned by another account.")
        elif relative.suffix.lower() == ".json":
            try:
                record = json.loads(archive.read(name))
            except (UnicodeError, json.JSONDecodeError, zipfile.BadZipFile, zlib.error) as error:
                raise AccountBackupError("An account record in the backup is invalid.") from error
            if (
                not isinstance(record, dict) or _owner_id(record) != user_id
                or record.get("type") == "local_folder_helper_device"
            ):
                raise AccountBackupError("The backup contains data that cannot be restored.")
        else:
            metadata_name = f".data/{root_name}/{relative.as_posix()}.meta.json"
            if metadata_name not in by_name:
                raise AccountBackupError("An account file has no ownership record.")
    if expected != set(by_name) - {"manifest.json"}:
        raise AccountBackupError("The backup contains unlisted files.")
    for info in infos:
        with archive.open(info) as source:
            shutil.copyfileobj(source, _NullWriter(), 1024 * 1024)
    return manifest["files"]


class _NullWriter:
    def write(self, data: bytes) -> int:
        return len(data)


def _safe_restore_target(root: Path, relative: PurePosixPath) -> Path:
    root = Path(root)
    if _redirected(root):
        raise AccountBackupError("Account storage is redirected.")
    root.mkdir(parents=True, exist_ok=True)
    resolved_root = root.resolve()
    target = root
    for component in relative.parts:
        target = target / component
        if _redirected(target):
            raise AccountBackupError("The restore destination contains a redirected path.")
        if target.exists() and not target.resolve().is_relative_to(resolved_root):
            raise AccountBackupError("The restore destination is outside account storage.")
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def restore_backup(
    user_id: str, roots: dict[str, Path], temp_root: Path, source, passphrase: str,
) -> dict[str, int]:
    if not isinstance(user_id, str) or not user_id or set(roots) != _ROOTS:
        raise AccountBackupError("A signed-in account is required.")
    temp_root = _private_temp_root(Path(temp_root))
    uploaded_name = temp_root / f"account-backup-upload-{uuid.uuid4().hex}.tmp"
    archive_name = temp_root / f"account-backup-plain-{uuid.uuid4().hex}.tmp"
    imported = skipped = 0
    try:
        with uploaded_name.open("xb") as target:
            uploaded_name.chmod(stat.S_IRUSR | stat.S_IWUSR)
            while chunk := source.read(1024 * 1024):
                if shutil.disk_usage(temp_root).free < len(chunk) + _STORAGE_RESERVE_BYTES:
                    raise AccountBackupError(
                        "Not enough temporary storage to accept this backup safely."
                    )
                target.write(chunk)
        _decrypt_archive(uploaded_name, archive_name, passphrase)
        with zipfile.ZipFile(archive_name, "r") as archive:
            infos = archive.infolist()
            restore_bytes = sum(info.file_size for info in infos)
            largest_file = max((info.file_size for info in infos), default=0)
            free_bytes = shutil.disk_usage(temp_root).free
            if restore_bytes + largest_file + _STORAGE_RESERVE_BYTES > free_bytes:
                raise AccountBackupError(
                    "The backup exceeds the currently available storage budget. Free space and retry."
                )
        with zipfile.ZipFile(archive_name, "r") as archive:
            files = _validate_archive(archive, user_id)
            entries = {info.filename: info for info in archive.infolist()}
            groups = {}
            for name in files:
                root_name, relative = _member_path(name)
                if relative.as_posix().endswith(".meta.json"):
                    base = PurePosixPath(relative.as_posix()[:-len(".meta.json")])
                    groups.setdefault((root_name, base), set()).add(name)
                else:
                    groups.setdefault((root_name, relative), set()).add(name)
            planned = []
            for (root_name, relative), names in groups.items():
                sidecar_name = f".data/{root_name}/{relative.as_posix()}.meta.json"
                if sidecar_name in entries:
                    names.add(sidecar_name)
                target = _safe_restore_target(Path(roots[root_name]), relative)
                if desktop_vault.exists(target) or desktop_vault.exists(
                    target.with_name(target.name + ".meta.json")
                ):
                    skipped += len(names)
                    continue
                planned.extend(
                    (name, _safe_restore_target(
                        Path(roots[root_name]), _member_path(name)[1],
                    ))
                    for name in names
                )
            for name, target in planned:
                temporary = temp_root / f"account-restore-{uuid.uuid4().hex}.tmp"
                try:
                    with archive.open(entries[name]) as member, temporary.open("xb") as output:
                        temporary.chmod(stat.S_IRUSR | stat.S_IWUSR)
                        shutil.copyfileobj(member, output, 1024 * 1024)
                        output.flush()
                        os.fsync(output.fileno())
                    desktop_vault.seal_file(temporary, desktop_vault.encrypted_path(target))
                    imported += 1
                finally:
                    temporary.unlink(missing_ok=True)
        return {"imported": imported, "skipped_existing": skipped}
    except (zipfile.BadZipFile, zlib.error) as error:
        raise AccountBackupError("The account backup archive is invalid.") from error
    finally:
        uploaded_name.unlink(missing_ok=True)
        archive_name.unlink(missing_ok=True)
