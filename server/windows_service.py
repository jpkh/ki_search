"""Native Windows SCM adapter using only Python stdlib ctypes."""
import ctypes
from ctypes import wintypes
import threading
import traceback

NAME="KI-SearchInventory"
STOPPED,START_PENDING,STOP_PENDING,RUNNING=1,2,3,4
CONTROL_STOP,CONTROL_SHUTDOWN=1,5
ACCEPT_STOP,ACCEPT_SHUTDOWN=1,4
OWN_PROCESS=0x10

def dispatch(run):
    if not hasattr(ctypes,'WinDLL'):
        raise OSError("Windows service mode is only supported on Windows.")
    advapi=ctypes.WinDLL('advapi32',use_last_error=True)
    service_main_type=ctypes.WINFUNCTYPE(None,wintypes.DWORD,ctypes.POINTER(wintypes.LPWSTR))
    handler_type=ctypes.WINFUNCTYPE(wintypes.DWORD,wintypes.DWORD,wintypes.DWORD,
                                    wintypes.LPVOID,wintypes.LPVOID)
    class Status(ctypes.Structure):
        _fields_=[(n,wintypes.DWORD) for n in ('dwServiceType','dwCurrentState','dwControlsAccepted',
            'dwWin32ExitCode','dwServiceSpecificExitCode','dwCheckPoint','dwWaitHint')]
    class Entry(ctypes.Structure):
        _fields_=[('lpServiceName',wintypes.LPWSTR),('lpServiceProc',service_main_type)]
    advapi.RegisterServiceCtrlHandlerExW.argtypes=[wintypes.LPCWSTR,handler_type,wintypes.LPVOID]
    advapi.RegisterServiceCtrlHandlerExW.restype=wintypes.HANDLE
    advapi.SetServiceStatus.argtypes=[wintypes.HANDLE,ctypes.POINTER(Status)]
    advapi.SetServiceStatus.restype=wintypes.BOOL
    advapi.StartServiceCtrlDispatcherW.argtypes=[ctypes.POINTER(Entry)]
    advapi.StartServiceCtrlDispatcherW.restype=wintypes.BOOL
    stop=threading.Event()
    handle=None
    def report(state,code=0):
        controls=ACCEPT_STOP|ACCEPT_SHUTDOWN if state==RUNNING else 0
        pending=state in (START_PENDING,STOP_PENDING)
        status=Status(OWN_PROCESS,state,controls,code,0,1 if pending else 0,15000 if pending else 0)
        if not advapi.SetServiceStatus(handle,ctypes.byref(status)):
            raise ctypes.WinError(ctypes.get_last_error())
    @handler_type
    def on_control(control,event_type,event_data,context):
        if control in (CONTROL_STOP,CONTROL_SHUTDOWN):
            stop.set()
            try: report(STOP_PENDING)
            except OSError: pass
        return 0
    @service_main_type
    def main(argc,argv):
        nonlocal handle
        handle=advapi.RegisterServiceCtrlHandlerExW(NAME,on_control,None)
        if not handle: return
        exit_code=0
        try:
            report(START_PENDING)
            run(stop,lambda: report(RUNNING) if not stop.is_set() else None)
        except Exception:
            exit_code=1
            traceback.print_exc()
        finally:
            report(STOPPED,exit_code)
    table=(Entry*2)()
    table[0].lpServiceName=NAME
    table[0].lpServiceProc=main
    if not advapi.StartServiceCtrlDispatcherW(table):
        raise ctypes.WinError(ctypes.get_last_error())
