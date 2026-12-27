"""Per-user configuration and optional Windows DPAPI credential storage."""
import ctypes, hashlib, os, pathlib, tempfile


def config_dir():
    if os.name=='nt': return pathlib.Path(os.environ.get('LOCALAPPDATA') or pathlib.Path.home()/'AppData'/'Local')/'KI-Search'
    return pathlib.Path(os.environ.get('XDG_CONFIG_HOME') or pathlib.Path.home()/'.config')/'ki-search'


def atomic_write(path,data):
    path=pathlib.Path(path);path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    fd,temp=tempfile.mkstemp(prefix='.ki-search-',dir=path.parent)
    try:
        with os.fdopen(fd,'wb') as f: f.write(data);f.flush();os.fsync(f.fileno())
        os.replace(temp,path)
    finally:
        if os.path.exists(temp): os.unlink(temp)


def credential_path(url):
    return config_dir()/('token-'+hashlib.sha256(url.encode()).hexdigest()+'.dpapi')


def dpapi(data,decrypt=False):
    if os.name!='nt': raise RuntimeError('Persistent credential storage is supported on Windows; use a session token on this OS.')
    from ctypes import wintypes
    class Blob(ctypes.Structure):
        _fields_=[('size',wintypes.DWORD),('data',ctypes.POINTER(ctypes.c_ubyte))]
    buf=(ctypes.c_ubyte*len(data)).from_buffer_copy(data)
    src=Blob(len(data),buf);dst=Blob()
    crypt=ctypes.WinDLL('crypt32',use_last_error=True)
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    f=crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    f.argtypes=[ctypes.POINTER(Blob),ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,wintypes.DWORD,ctypes.POINTER(Blob)]
    f.restype=wintypes.BOOL
    kernel.LocalFree.argtypes=[ctypes.c_void_p];kernel.LocalFree.restype=ctypes.c_void_p
    if not f(ctypes.byref(src),None,None,None,None,1,ctypes.byref(dst)):
        raise RuntimeError('Windows credential encryption/decryption failed.')
    try:return ctypes.string_at(dst.data,dst.size)
    finally:kernel.LocalFree(dst.data)


def save_credential(url,token):
    atomic_write(credential_path(url),dpapi(token.encode('ascii')))


def load_credential(url):
    try:return dpapi(credential_path(url).read_bytes(),True).decode('ascii')
    except (OSError,ValueError,RuntimeError):return ''


def clear_credential(url):
    path=credential_path(url)
    if path.exists():path.unlink()
