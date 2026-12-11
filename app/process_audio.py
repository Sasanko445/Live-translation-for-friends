# -*- coding: utf-8 -*-
"""Захват звука конкретного приложения (Windows process loopback).

Работает на Windows 10 2004+ через ActivateAudioInterfaceAsync с
виртуальным устройством «VAD\\Process_Loopback»: можно слушать только
Discord или только выбранную программу, независимо от устройства вывода.
"""

from __future__ import annotations

import audioop
import ctypes
import ctypes.wintypes as wt
import threading
import uuid
from ctypes import (
    POINTER,
    Structure,
    byref,
    c_int,
    c_long,
    c_longlong,
    c_ubyte,
    c_uint16,
    c_uint32,
    c_uint64,
    c_ulong,
    c_ushort,
    c_void_p,
    cast,
)

import numpy as np

TARGET_RATE = 16000
HRESULT = c_long
WINFUNCTYPE = ctypes.WINFUNCTYPE

S_OK = 0
E_NOINTERFACE = -2147467262
VT_BLOB = 65
ACTIVATION_PROCESS_LOOPBACK = 1
PROCESS_LOOPBACK_INCLUDE_TREE = 0

CLSCTX_ALL = 23
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TH32CS_SNAPPROCESS = 0x00000002


class GUID(Structure):
    _fields_ = [
        ("Data1", c_uint32),
        ("Data2", c_uint16),
        ("Data3", c_uint16),
        ("Data4", c_ubyte * 8),
    ]


def _guid(text: str) -> GUID:
    value = GUID()
    ctypes.memmove(byref(value), uuid.UUID(text).bytes_le, 16)
    return value


IID_IAudioClient = _guid("1CB9AD4C-DBFA-4C32-B178-C2F568A703B2")
IID_IAudioCaptureClient = _guid("C8ADBD64-E71E-48A0-A4DE-185C395CD317")
IID_IUnknown = _guid("00000000-0000-0000-C000-000000000046")
IID_IHandler = _guid("41D949AB-9862-444A-80F6-C261334DA5EB")
IID_IAgileObject = _guid("94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90")


class BLOB(Structure):
    _fields_ = [("cbSize", c_uint32), ("pBlobData", POINTER(c_ubyte))]


class PROPVARIANT(Structure):
    _fields_ = [
        ("vt", c_ushort),
        ("wReserved1", c_ushort),
        ("wReserved2", c_ushort),
        ("wReserved3", c_ushort),
        ("blob", BLOB),
    ]


class PROCESS_LOOPBACK_PARAMS(Structure):
    _fields_ = [("TargetProcessId", c_uint32), ("ProcessLoopbackMode", c_int)]


class AUDIOCLIENT_ACTIVATION_PARAMS(Structure):
    _fields_ = [
        ("ActivationType", c_int),
        ("ProcessLoopbackParams", PROCESS_LOOPBACK_PARAMS),
    ]


class WAVEFORMATEX(Structure):
    _fields_ = [
        ("wFormatTag", c_ushort),
        ("nChannels", c_ushort),
        ("nSamplesPerSec", c_uint32),
        ("nAvgBytesPerSec", c_uint32),
        ("nBlockAlign", c_ushort),
        ("wBitsPerSample", c_ushort),
        ("cbSize", c_ushort),
    ]


class _HandlerVtbl(Structure):
    _fields_ = [
        ("QueryInterface", WINFUNCTYPE(HRESULT, c_void_p, POINTER(GUID), POINTER(c_void_p))),
        ("AddRef", WINFUNCTYPE(c_ulong, c_void_p)),
        ("Release", WINFUNCTYPE(c_ulong, c_void_p)),
        ("ActivateCompleted", WINFUNCTYPE(HRESULT, c_void_p, c_void_p)),
    ]


class _Handler(Structure):
    _fields_ = [("vtbl", POINTER(_HandlerVtbl))]


class _ActivationState:
    def __init__(self):
        self.event = threading.Event()
        self.hr = None
        self.unknown = None
        self.get_result = None
        self.vtbl = None
        self.handler = None


def _make_handler(state: _ActivationState) -> _Handler:
    def query_interface(this, riid, ppv):
        data = ctypes.string_at(byref(riid.contents), 16)
        if data in (
            ctypes.string_at(byref(IID_IUnknown), 16),
            ctypes.string_at(byref(IID_IHandler), 16),
            ctypes.string_at(byref(IID_IAgileObject), 16),
        ):
            ppv[0] = this
            return S_OK
        return E_NOINTERFACE

    def add_ref(this):
        return 1

    def release(this):
        return 1

    def completed(this, operation):
        hr = HRESULT(0)
        unknown = c_void_p()
        vtbl = cast(operation, POINTER(POINTER(c_void_p))).contents
        get_result = WINFUNCTYPE(
            HRESULT, c_void_p, POINTER(HRESULT), POINTER(c_void_p)
        )(vtbl[3])
        state.get_result = get_result(operation, byref(hr), byref(unknown))
        state.hr = hr.value
        state.unknown = unknown.value
        state.event.set()
        return S_OK

    vtbl = _HandlerVtbl()
    vtbl.QueryInterface = WINFUNCTYPE(
        HRESULT, c_void_p, POINTER(GUID), POINTER(c_void_p)
    )(query_interface)
    vtbl.AddRef = WINFUNCTYPE(c_ulong, c_void_p)(add_ref)
    vtbl.Release = WINFUNCTYPE(c_ulong, c_void_p)(release)
    vtbl.ActivateCompleted = WINFUNCTYPE(HRESULT, c_void_p, c_void_p)(completed)
    state.vtbl = vtbl
    handler = _Handler()
    handler.vtbl = ctypes.pointer(vtbl)
    state.handler = handler
    return handler


def _method(pointer: int, index: int, prototype):
    vtbl = cast(c_void_p(pointer), POINTER(POINTER(c_void_p))).contents
    return WINFUNCTYPE(*prototype)(vtbl[index])


def _activate(pid: int) -> c_void_p | None:
    ole32 = ctypes.WinDLL("ole32")
    ole32.CoInitializeEx(None, 0)
    mmdevapi = ctypes.WinDLL("Mmdevapi")
    activate = mmdevapi.ActivateAudioInterfaceAsync
    activate.restype = HRESULT
    activate.argtypes = [
        wt.LPCWSTR,
        POINTER(GUID),
        POINTER(PROPVARIANT),
        c_void_p,
        POINTER(c_void_p),
    ]

    params = AUDIOCLIENT_ACTIVATION_PARAMS()
    params.ActivationType = ACTIVATION_PROCESS_LOOPBACK
    params.ProcessLoopbackParams.TargetProcessId = int(pid)
    params.ProcessLoopbackParams.ProcessLoopbackMode = PROCESS_LOOPBACK_INCLUDE_TREE

    prop = PROPVARIANT()
    prop.vt = VT_BLOB
    prop.blob.cbSize = ctypes.sizeof(params)
    prop.blob.pBlobData = cast(byref(params), POINTER(c_ubyte))

    state = _ActivationState()
    handler = _make_handler(state)
    operation = c_void_p()
    result = activate(
        "VAD\\Process_Loopback",
        byref(IID_IAudioClient),
        byref(prop),
        cast(byref(handler), c_void_p),
        byref(operation),
    )
    if result < 0:
        raise RuntimeError(f"ActivateAudioInterfaceAsync: 0x{result & 0xFFFFFFFF:08X}")
    if not state.event.wait(8):
        raise RuntimeError("активация process loopback не ответила")
    if state.hr != 0 or not state.unknown:
        code = (state.hr or 0) & 0xFFFFFFFF
        raise RuntimeError(f"process loopback: 0x{code:08X}")

    unknown = c_void_p(state.unknown)
    query_interface = _method(
        unknown.value, 0, (HRESULT, c_void_p, POINTER(GUID), POINTER(c_void_p))
    )
    client = c_void_p()
    hr = query_interface(unknown, byref(IID_IAudioClient), byref(client))
    if hr < 0:
        raise RuntimeError(f"IAudioClient: 0x{hr & 0xFFFFFFFF:08X}")
    return client


def _read_packets(capture_client: int, on_frames, stop_event: threading.Event) -> None:
    get_packet = _method(
        capture_client,
        5,
        (HRESULT, c_void_p, POINTER(c_uint32)),
    )
    get_buffer = _method(
        capture_client,
        3,
        (
            HRESULT,
            c_void_p,
            POINTER(POINTER(c_ubyte)),
            POINTER(c_uint32),
            POINTER(c_uint32),
            POINTER(c_uint64),
            POINTER(c_uint64),
        ),
    )
    release_buffer = _method(capture_client, 4, (HRESULT, c_void_p, c_uint32))

    while not stop_event.is_set():
        available = c_uint32(0)
        get_packet(capture_client, byref(available))
        if available.value == 0:
            stop_event.wait(0.01)
            continue
        data = POINTER(c_ubyte)()
        frames = c_uint32(0)
        flags = c_uint32(0)
        position = c_uint64(0)
        qpc = c_uint64(0)
        hr = get_buffer(
            capture_client,
            byref(data),
            byref(frames),
            byref(flags),
            byref(position),
            byref(qpc),
        )
        if hr < 0:
            break
        if frames.value and data:
            raw = ctypes.string_at(data, frames.value * 4)
            on_frames(raw)
        release_buffer(capture_client, frames.value)


class ProcessLoopbackCapture:
    """Пишет звук выбранного процесса и его дочерних процессов."""

    def __init__(self, on_audio, process_hint, log=print):
        self.on_audio = on_audio
        self.process_hint = process_hint
        self.log = log
        self.device_name = f"приложение {process_hint}"
        self.pid: int | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._error: str | None = None
        self._client: int | None = None
        self._resample_state = None

    def start(self) -> None:
        pid = resolve_process(str(self.process_hint or ""))
        if pid is None:
            raise RuntimeError(f"процесс «{self.process_hint}» не найден")
        self.pid = pid
        self.device_name = f"{self.process_hint} (pid {pid})"
        self._ready.clear()
        self._error = None
        self._thread = threading.Thread(
            target=self._run, name="process-loopback", daemon=True
        )
        self._thread.start()
        if not self._ready.wait(8):
            raise RuntimeError("process loopback не запустился")
        if self._error:
            raise RuntimeError(self._error)

    def _run(self) -> None:
        client = None
        try:
            client = _activate(self.pid or 0)
            self._client = client.value if client else None
            initialize = _method(
                client.value,
                3,
                (
                    HRESULT,
                    c_void_p,
                    c_int,
                    c_ulong,
                    c_longlong,
                    c_longlong,
                    POINTER(WAVEFORMATEX),
                    c_void_p,
                ),
            )
            get_service = _method(
                client.value,
                14,
                (HRESULT, c_void_p, POINTER(GUID), POINTER(c_void_p)),
            )
            start = _method(client.value, 10, (HRESULT, c_void_p))

            fmt = WAVEFORMATEX()
            fmt.wFormatTag = 1
            fmt.nChannels = 2
            fmt.nSamplesPerSec = 48000
            fmt.wBitsPerSample = 16
            fmt.nBlockAlign = 4
            fmt.nAvgBytesPerSec = 48000 * 4
            fmt.cbSize = 0

            hr = initialize(
                client,
                0,
                0x00020000,  # AUDCLNT_STREAMFLAGS_LOOPBACK
                10000000,
                0,
                byref(fmt),
                None,
            )
            if hr < 0:
                raise RuntimeError(f"Initialize: 0x{hr & 0xFFFFFFFF:08X}")

            capture_client = c_void_p()
            hr = get_service(
                client, byref(IID_IAudioCaptureClient), byref(capture_client)
            )
            if hr < 0:
                raise RuntimeError(f"GetService: 0x{hr & 0xFFFFFFFF:08X}")

            hr = start(client)
            if hr < 0:
                raise RuntimeError(f"Start: 0x{hr & 0xFFFFFFFF:08X}")
            self.log(f"Захват приложения: {self.device_name} (48 кГц, 2 кан.)")
            self._ready.set()
            _read_packets(capture_client.value, self._on_frames, self._stop)
        except Exception as exc:  # noqa: BLE001
            self._error = str(exc)
            self.log(f"Захват приложения не удался: {exc}")
        finally:
            self._ready.set()
            if client is not None:
                try:
                    _method(client.value, 11, (HRESULT, c_void_p))(client)
                except Exception:  # noqa: BLE001
                    pass
            self._client = None

    def _on_frames(self, raw: bytes) -> None:
        samples = np.frombuffer(raw, dtype=np.int16)
        if samples.size == 0:
            return
        samples = samples.reshape(-1, 2).mean(axis=1) / 32768.0
        pcm16 = (samples * 32767.0).astype(np.int16).tobytes()
        converted, self._resample_state = audioop.ratecv(
            pcm16, 2, 1, 48000, TARGET_RATE, self._resample_state
        )
        audio = np.frombuffer(converted, dtype=np.int16).astype(np.float32) / 32768.0
        try:
            self.on_audio(audio)
        except Exception as exc:  # noqa: BLE001
            self.log(f"Ошибка обработки звука приложения: {exc}")

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None


# ----------------------------------------------------------------------------
# Поиск процессов и окон
# ----------------------------------------------------------------------------
class _PROCESSENTRY32W(Structure):
    _fields_ = [
        ("dwSize", c_uint32),
        ("cntUsage", c_uint32),
        ("th32ProcessID", c_uint32),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", c_uint32),
        ("cntThreads", c_uint32),
        ("th32ParentProcessID", c_uint32),
        ("pcPriClassBase", c_long),
        ("dwFlags", c_uint32),
        ("szExeFile", c_ushort * 260),
    ]


def list_processes() -> dict[int, str]:
    """Карта pid → имя exe для всех процессов."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wt.HANDLE
    kernel32.CreateToolhelp32Snapshot.argtypes = [c_uint32, c_uint32]
    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    result: dict[int, str] = {}
    if snapshot in (-1, 0xFFFFFFFF):
        return result
    entry = _PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(entry)
    try:
        if kernel32.Process32FirstW(snapshot, byref(entry)):
            while True:
                name = ctypes.wstring_at(entry.szExeFile)
                result[int(entry.th32ProcessID)] = name
                if not kernel32.Process32NextW(snapshot, byref(entry)):
                    break
    finally:
        kernel32.CloseHandle(snapshot)
    return result


def _window_processes() -> dict[int, str]:
    """pid → заголовок видимого окна с непустым именем."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    result: dict[int, str] = {}

    @WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        title = buffer.value.strip()
        if not title:
            return True
        pid = c_uint32(0)
        user32.GetWindowThreadProcessId(hwnd, byref(pid))
        if pid.value:
            result.setdefault(int(pid.value), title)
        return True

    user32.EnumWindows(callback, 0)
    return result


def list_app_processes() -> list[tuple[str, str]]:
    """Приложения с видимыми окнами: [(подпись, имя exe)]."""
    processes = list_processes()
    windows = _window_processes()
    own = ctypes.windll.kernel32.GetCurrentProcessId()
    seen: set[str] = set()
    items: list[tuple[str, str]] = []
    for pid, title in windows.items():
        exe = processes.get(pid)
        if not exe or pid == own:
            continue
        key = exe.lower()
        if key in seen:
            continue
        seen.add(key)
        items.append((f"{title[:48]} — {exe}", exe))
    items.sort(key=lambda item: item[0].lower())
    return items


def _pid_has_window() -> set[int]:
    return set(_window_processes().keys())


def resolve_process(hint: str) -> int | None:
    hint = (hint or "").strip()
    if not hint:
        return None
    if hint.isdigit():
        return int(hint)
    wanted = hint.lower()
    processes = list_processes()
    matches = [pid for pid, exe in processes.items() if exe.lower() == wanted]
    if not matches:
        matches = [
            pid for pid, exe in processes.items() if wanted in exe.lower()
        ]
    if not matches:
        return None
    with_window = _pid_has_window()
    for pid in matches:
        if pid in with_window:
            return pid
    return matches[0]


def find_discord_pid() -> int | None:
    return resolve_process("Discord.exe")
