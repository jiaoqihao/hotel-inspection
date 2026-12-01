"""Protect camera credentials for the current service account."""
import ctypes
from ctypes import wintypes
import os


class Blob(ctypes.Structure):
    _fields_ = [('size', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_ubyte))]


def protect(value: bytes, decrypt=False) -> bytes:
    if os.name != 'nt':
        from cryptography.fernet import Fernet
        cipher = Fernet(os.environ['HOTEL_CREDENTIAL_KEY'].encode('ascii'))
        return cipher.decrypt(value) if decrypt else cipher.encrypt(value)
    # Windows DPAPI, current user; keep the entire RTSP URI out of plaintext storage.
    buf = (ctypes.c_ubyte * len(value)).from_buffer_copy(value)
    source, result = Blob(len(value), buf), Blob()
    operation = (ctypes.windll.crypt32.CryptUnprotectData if decrypt
                 else ctypes.windll.crypt32.CryptProtectData)
    if not operation(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise RuntimeError('无法使用当前 Windows 账户读取或保存摄像头凭据')
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.cast(result.data, ctypes.c_void_p))
