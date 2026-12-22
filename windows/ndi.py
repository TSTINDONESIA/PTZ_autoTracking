# NDI via the runtime DLL installed by NDI Tools. NDI is a registered trademark of Vizrt NDI AB.
import ctypes as C, os, threading
import numpy as np

class Source(C.Structure): _fields_ = [("name", C.c_char_p), ("url", C.c_char_p)]
class RecvCreate(C.Structure): _fields_ = [("source", Source), ("color", C.c_int), ("bandwidth", C.c_int), ("fields", C.c_bool), ("name", C.c_char_p)]
class Video(C.Structure): _fields_ = [("w", C.c_int), ("h", C.c_int), ("fourcc", C.c_uint32), ("fn", C.c_int), ("fd", C.c_int), ("aspect", C.c_float), ("format", C.c_int), ("timecode", C.c_int64), ("data", C.c_void_p), ("stride", C.c_int), ("meta", C.c_char_p), ("timestamp", C.c_int64)]

def load():
    for var in ("NDI_RUNTIME_DIR_V6", "NDI_RUNTIME_DIR_V5"):
        path = os.path.join(os.environ.get(var, ""), "Processing.NDI.Lib.x64.dll")
        if os.environ.get(var) and os.path.exists(path):
            lib = C.CDLL(path)
            def sig(n, res, *args):
                f = getattr(lib, "NDIlib_" + n); f.restype, f.argtypes = res, list(args)
            P, F, B = C.c_void_p, C.c_float, C.c_bool
            sig("initialize", B); sig("find_create_v2", P, P)
            sig("find_get_current_sources", C.POINTER(Source), P, C.POINTER(C.c_uint32))
            sig("recv_create_v3", P, C.POINTER(RecvCreate)); sig("recv_destroy", None, P)
            sig("recv_capture_v2", C.c_int, P, C.POINTER(Video), P, P, C.c_uint32)
            sig("recv_free_video_v2", None, P, C.POINTER(Video))
            sig("recv_ptz_is_supported", B, P); sig("recv_ptz_pan_tilt_speed", B, P, F, F)
            sig("recv_ptz_zoom_speed", B, P, F); sig("recv_ptz_auto_focus", B, P)
            sig("recv_ptz_recall_preset", B, P, C.c_int, F); sig("recv_ptz_store_preset", B, P, C.c_int)
            return lib if lib.NDIlib_initialize() else None
    return None

lib = load()
finder = lib.NDIlib_find_create_v2(None) if lib else None

def sources():
    if not finder: return []
    n = C.c_uint32(); found = lib.NDIlib_find_get_current_sources(finder, C.byref(n))
    return [found[i].name.decode("utf-8", "replace") for i in range(n.value)]

class Receiver:
    def __init__(s, name):
        cfg = RecvCreate(Source(name.encode(), None), 0, 100, False, b"TST PTZ_autotracking")
        s.lock, s.ptr = threading.Lock(), lib.NDIlib_recv_create_v3(C.byref(cfg))
    def read(s):
        v = Video()
        if lib.NDIlib_recv_capture_v2(s.ptr, C.byref(v), None, None, 1000) != 1: return False, None
        raw = np.ctypeslib.as_array(C.cast(v.data, C.POINTER(C.c_uint8)), (v.h, v.stride))
        img = raw[:, :v.w * 4].reshape(v.h, v.w, 4)[:, :, :3].copy()
        lib.NDIlib_recv_free_video_v2(s.ptr, C.byref(v))
        return True, img
    def ptz(s, fn, *args):
        with s.lock:
            if not s.ptr or not lib.NDIlib_recv_ptz_is_supported(s.ptr): return False
            return getattr(lib, "NDIlib_recv_ptz_" + fn)(s.ptr, *args)
    def release(s):
        with s.lock:
            if s.ptr: lib.NDIlib_recv_destroy(s.ptr); s.ptr = None
