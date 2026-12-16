"""macOS login Keychain only. No passwords in subprocess arguments or files."""
from ctypes import CDLL, byref, c_void_p, c_char_p, c_uint32, string_at
from hashlib import sha256

SERVICE = b"Deutsch Studio Bridge"

def account(profile, endpoint):
    return sha256((str(profile) + "\0" + endpoint.strip().rstrip("/")).encode()).hexdigest()

def _item(label, value=None):
    sec = CDLL('/System/Library/Frameworks/Security.framework/Security')
    cf = CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
    key = label.encode()
    args = (None, len(SERVICE), SERVICE, len(key), key)
    data, length, item = c_void_p(), c_uint32(), c_void_p()
    rc = sec.SecKeychainFindGenericPassword(*args, byref(length), byref(data), byref(item))
    try:
        if rc == -25300:
            if value is None or not value:
                return ""
            rc = sec.SecKeychainAddGenericPassword(*args, len(value), c_char_p(value), None)
        elif not rc:
            if value is None:
                return string_at(data, length.value).decode()
            if value:
                rc = sec.SecKeychainItemModifyAttributesAndData(item, None, len(value), c_char_p(value))
            else:
                rc = sec.SecKeychainItemDelete(item)
        if rc:
            raise OSError("无法访问 macOS 钥匙串 (%d)" % rc)
        return ""
    finally:
        if data.value:
            sec.SecKeychainItemFreeContent(None, data)
        if item.value:
            cf.CFRelease(item)

def read(label):
    return _item(label)

def save(label, value):
    if not isinstance(value, str) or not value.strip() or len(value) > 4096:
        raise ValueError("无效凭证")
    _item(label, value.strip().encode())
    if read(label) != value.strip():
        raise OSError("钥匙串写入校验失败")

def remove(label):
    _item(label, b'')
