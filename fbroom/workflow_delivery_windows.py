"""Handle-relative Windows delivery for workflow outputs."""

import ctypes
import os
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path


_FILE_READ_ATTRIBUTES = 0x80
_FILE_WRITE_DATA = 0x02
_DELETE = 0x10000
_SYNCHRONIZE = 0x100000
_FILE_SHARE_READ_WRITE = 0x03
_FILE_OPEN = 1
_FILE_CREATE = 2
_FILE_DIRECTORY_FILE = 0x01
_FILE_NON_DIRECTORY_FILE = 0x40
_FILE_SYNCHRONOUS_IO_NONALERT = 0x20
_FILE_OPEN_REPARSE_POINT = 0x200000
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400
_FILE_ATTRIBUTE_DIRECTORY = 0x10
_FILE_ATTRIBUTE_NORMAL = 0x80
_OBJ_CASE_INSENSITIVE = 0x40
_FILE_ATTRIBUTE_TAG_INFO = 9
_FILE_ID_INFO = 18
_FILE_RENAME_INFORMATION = 10
_FILE_DISPOSITION_INFO = 4


class DeliveryError(ValueError):
    pass


class TemporaryNotFound(DeliveryError):
    pass


class _UnicodeString(ctypes.Structure):
    _fields_ = [("length", wintypes.USHORT), ("maximum_length", wintypes.USHORT),
                ("buffer", wintypes.LPWSTR)]


class _ObjectAttributes(ctypes.Structure):
    _fields_ = [("length", wintypes.ULONG), ("root_directory", wintypes.HANDLE),
                ("object_name", ctypes.POINTER(_UnicodeString)), ("attributes", wintypes.ULONG),
                ("security_descriptor", ctypes.c_void_p), ("security_qos", ctypes.c_void_p)]


class _IoStatusBlock(ctypes.Structure):
    _fields_ = [("status", ctypes.c_void_p), ("information", ctypes.c_size_t)]


class _FileIdInfo(ctypes.Structure):
    _fields_ = [("volume", ctypes.c_ulonglong), ("file_id", ctypes.c_ubyte * 16)]


class _AttributeTagInfo(ctypes.Structure):
    _fields_ = [("attributes", wintypes.DWORD), ("tag", wintypes.DWORD)]


class _RenameInfo(ctypes.Structure):
    _fields_ = [("replace", wintypes.BOOLEAN), ("root", wintypes.HANDLE),
                ("length", wintypes.DWORD), ("name", wintypes.WCHAR * 1)]


def _apis():
    if os.name != "nt":
        raise DeliveryError("Secure local delivery requires Windows.")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    nt = ctypes.WinDLL("ntdll", use_last_error=True)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                   wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    kernel.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.GetFileInformationByHandleEx.restype = wintypes.BOOL
    kernel.SetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.SetFileInformationByHandle.restype = wintypes.BOOL
    kernel.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
    kernel.GetDriveTypeW.restype = wintypes.UINT
    nt.NtCreateFile.argtypes = [ctypes.POINTER(wintypes.HANDLE), wintypes.ULONG,
                                ctypes.POINTER(_ObjectAttributes), ctypes.POINTER(_IoStatusBlock),
                                ctypes.c_void_p, wintypes.ULONG, wintypes.ULONG, wintypes.ULONG,
                                wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG]
    nt.NtCreateFile.restype = ctypes.c_long
    nt.NtSetInformationFile.argtypes = [wintypes.HANDLE, ctypes.POINTER(_IoStatusBlock), ctypes.c_void_p,
                                        wintypes.ULONG, ctypes.c_int]
    nt.NtSetInformationFile.restype = ctypes.c_long
    return kernel, nt


def _open_relative(nt, parent, name, *, create=False, delete=False):
    try:
        encoded = name.encode("utf-16-le")
    except UnicodeEncodeError as error:
        raise DeliveryError("Invalid local delivery path component.") from error
    if not name or name in {".", ".."} or any(char in name for char in "\\/:\x00") or len(encoded) > 65532:
        raise DeliveryError("Invalid local delivery path component.")
    buffer = ctypes.create_string_buffer(encoded + b"\x00\x00")
    text = _UnicodeString(len(encoded), len(encoded) + 2, ctypes.cast(buffer, wintypes.LPWSTR))
    attributes = _ObjectAttributes(ctypes.sizeof(_ObjectAttributes), parent, ctypes.pointer(text), _OBJ_CASE_INSENSITIVE, None, None)
    status_block = _IoStatusBlock()
    handle = wintypes.HANDLE()
    access = _FILE_READ_ATTRIBUTES | _SYNCHRONIZE
    if create or delete:
        access |= _DELETE
    if create:
        access |= _FILE_WRITE_DATA
    options = _FILE_OPEN_REPARSE_POINT | _FILE_SYNCHRONOUS_IO_NONALERT | (
        _FILE_NON_DIRECTORY_FILE if create or delete else _FILE_DIRECTORY_FILE)
    status = nt.NtCreateFile(ctypes.byref(handle), access, ctypes.byref(attributes), ctypes.byref(status_block),
                             None, _FILE_ATTRIBUTE_NORMAL if create else 0,
                             0 if create or delete else _FILE_SHARE_READ_WRITE, _FILE_CREATE if create else _FILE_OPEN,
                             options, None, 0)
    if status < 0:
        if delete and status & 0xffffffff == 0xC0000034:
            raise TemporaryNotFound("The recorded temporary file is no longer present.")
        operation = "create the output" if create else "open the temporary file" if delete else "open the destination folder"
        raise DeliveryError(f"Could not securely {operation} (Windows status 0x{status & 0xffffffff:08x}).")
    return handle


def _identity(kernel, handle, *, directory=True):
    tag = _AttributeTagInfo()
    if not kernel.GetFileInformationByHandleEx(handle, _FILE_ATTRIBUTE_TAG_INFO, ctypes.byref(tag), ctypes.sizeof(tag)):
        raise DeliveryError("Could not verify delivery object attributes.")
    if tag.attributes & _FILE_ATTRIBUTE_REPARSE_POINT or bool(tag.attributes & _FILE_ATTRIBUTE_DIRECTORY) != directory:
        raise DeliveryError("Redirected or unexpected delivery objects are not supported.")
    identity = _FileIdInfo()
    if not kernel.GetFileInformationByHandleEx(handle, _FILE_ID_INFO, ctypes.byref(identity), ctypes.sizeof(identity)):
        raise DeliveryError("This filesystem cannot securely identify the destination folder.")
    return {"volume": f"{identity.volume:016x}", "file_id": bytes(identity.file_id).hex()}


@contextmanager
def open_folder(value, expected_identity=None):
    if not isinstance(value, str) or not value or len(value) > 1024 or "\x00" in value:
        raise DeliveryError("Choose a valid local destination folder.")
    path = Path(value)
    if os.name != "nt" or not path.is_absolute() or len(path.drive) != 2 or path.drive[1] != ":" or ".." in path.parts:
        raise DeliveryError("Choose a folder on a local Windows drive.")
    try:
        kernel, nt = _apis()
    except (OSError, AttributeError) as error:
        raise DeliveryError("The Windows secure delivery APIs are unavailable.") from error
    if kernel.GetDriveTypeW(path.anchor) not in (2, 3):
        raise DeliveryError("Choose a folder on a local fixed or removable drive.")
    handles = []
    try:
        root = kernel.CreateFileW(path.anchor, _FILE_READ_ATTRIBUTES | _SYNCHRONIZE,
                                  _FILE_SHARE_READ_WRITE, None, 3,
                                  _FILE_FLAG_BACKUP_SEMANTICS | _FILE_OPEN_REPARSE_POINT, None)
        if root == ctypes.c_void_p(-1).value:
            raise DeliveryError("Could not securely open the destination drive.")
        handles.append(root)
        _identity(kernel, root)
        for component in path.parts[1:]:
            handle = _open_relative(nt, handles[-1], component)
            handles.append(handle)
            _identity(kernel, handle)
        identity = _identity(kernel, handles[-1])
        if expected_identity is not None and identity != expected_identity:
            raise DeliveryError("The destination folder has changed. Choose and authorize it again.")
        yield kernel, nt, handles[-1], identity
    finally:
        for handle in reversed(handles):
            kernel.CloseHandle(handle)


def folder_identity(folder):
    with open_folder(folder) as (_, _, _, identity):
        return identity


def temporary_identity(folder, folder_id, name, expected_file_id=None, remove=False):
    with open_folder(folder, folder_id) as (kernel, nt, directory, _):
        handle = _open_relative(nt, directory, name, delete=True)
        try:
            identity = _identity(kernel, handle, directory=False)
            if expected_file_id is not None and identity != expected_file_id:
                raise DeliveryError("The temporary file has changed since review.")
            if remove:
                _delete_on_close(kernel, handle)
            return identity
        finally:
            kernel.CloseHandle(handle)


def _rename(nt, file_handle, folder_handle, filename):
    try:
        encoded = filename.encode("utf-16-le")
    except UnicodeEncodeError as error:
        raise DeliveryError("Invalid output filename.") from error
    if not filename or filename in {".", ".."} or any(char in filename for char in "\\/:\x00"):
        raise DeliveryError("Invalid output filename.")
    size = _RenameInfo.name.offset + len(encoded)
    buffer = ctypes.create_string_buffer(max(size, ctypes.sizeof(_RenameInfo)))
    info = _RenameInfo.from_buffer(buffer)
    info.replace = False
    info.root = folder_handle
    info.length = len(encoded)
    ctypes.memmove(ctypes.addressof(buffer) + _RenameInfo.name.offset, encoded, len(encoded))
    status_block = _IoStatusBlock()
    status = nt.NtSetInformationFile(file_handle, ctypes.byref(status_block), buffer, len(buffer), _FILE_RENAME_INFORMATION)
    if status < 0:
        raise DeliveryError(f"Could not publish the output; existing files are never overwritten (Windows status 0x{status & 0xffffffff:08x}).")


def _delete_on_close(kernel, file_handle):
    flag = wintypes.BOOLEAN(True)
    if not kernel.SetFileInformationByHandle(file_handle, _FILE_DISPOSITION_INFO, ctypes.byref(flag), ctypes.sizeof(flag)):
        raise DeliveryError("Could not remove an incomplete temporary output; inspect the destination folder.")


def publish(folder, filename, data, expected_identity, temporary_name):
    return _publish_chunks(
        folder, filename, (data,), expected_identity, temporary_name,
    )


def publish_file(folder, filename, source_path, expected_identity, temporary_name):
    source_path = Path(source_path)
    if source_path.is_symlink() or not source_path.is_file():
        raise DeliveryError("The downloaded output is unavailable or redirected.")
    with source_path.open("rb") as source:
        return _publish_chunks(
            folder, filename, iter(lambda: source.read(1024 * 1024), b""),
            expected_identity, temporary_name,
        )


def _publish_chunks(folder, filename, chunks, expected_identity, temporary_name):
    import msvcrt

    if expected_identity is None:
        raise DeliveryError("Choose and authorize the destination folder.")
    with open_folder(folder, expected_identity) as (kernel, nt, directory, _):
        handle = _open_relative(nt, directory, temporary_name, create=True)
        try:
            fd = msvcrt.open_osfhandle(handle.value, os.O_WRONLY | os.O_BINARY)
        except OSError:
            try:
                _delete_on_close(kernel, handle)
            finally:
                kernel.CloseHandle(handle)
            raise
        try:
            file = os.fdopen(fd, "wb")
        except OSError:
            try:
                _delete_on_close(kernel, msvcrt.get_osfhandle(fd))
            finally:
                os.close(fd)
            raise
        with file:
            file_handle = msvcrt.get_osfhandle(file.fileno())
            try:
                if _identity(kernel, directory) != expected_identity:
                    raise DeliveryError("The destination folder has changed. Choose and authorize it again.")
                for chunk in chunks:
                    file.write(chunk)
                file.flush()
                os.fsync(file.fileno())
                _rename(nt, file_handle, directory, filename)
            except BaseException:
                _delete_on_close(kernel, file_handle)
                raise
    return str(Path(folder) / filename)
