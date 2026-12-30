"""Behaviour test for the Windows BloodGain DLL: a minimal VST3 host written with ctypes.

Run after scripts/build_win.ps1:  python tests/test_win_vst3.py [path\\to\\BloodGain.vst3]
"""
import ctypes as C
import struct
import sys
import threading
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DLL = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else str(
    ROOT / "build" / "BloodGain.vst3" / "Contents" / "x86_64-win" / "BloodGain.vst3")

u8, i32, u32, u64, f32, f64, vp = (C.c_uint8, C.c_int32, C.c_uint32, C.c_uint64,
                                    C.c_float, C.c_double, C.c_void_p)


def guid(a, b, c, d):
    """Windows byte order of Steinberg's INLINE_UID(a, b, c, d)."""
    return struct.pack("<IHH", a, b >> 16, b & 0xFFFF) + struct.pack(">II", c, d)


IID_COMPONENT = guid(0xE831FF31, 0xF2D54301, 0x928EBBEE, 0x25697802)
IID_PROCESSOR = guid(0x42043F99, 0xB7DA453C, 0xA569E79D, 0x9AAEC33D)
IID_CONTROLLER = guid(0xDCD7BBE3, 0x7742448D, 0xA874AACC, 0x979C759E)


def call(obj, slot, res, types, *args):
    vtable = u64.from_address(obj).value
    fn = u64.from_address(vtable + slot * 8).value
    return C.CFUNCTYPE(res, u64, *types)(fn)(obj, *args)


class HostObject:
    """A COM object implemented in Python: methods after FUnknown's three slots."""

    def __init__(self, *methods):
        unknown = [C.CFUNCTYPE(i32, u64, u64, u64)(lambda *a: 1),
                   C.CFUNCTYPE(u32, u64)(lambda *a: 1),
                   C.CFUNCTYPE(u32, u64)(lambda *a: 1)]
        self.keep = unknown + list(methods)
        self.vtable = (u64 * len(self.keep))(*[C.cast(f, vp).value for f in self.keep])
        self.object = (u64 * 1)(C.addressof(self.vtable))
        self.addr = C.addressof(self.object)


def memory_stream(data=b""):
    buf, pos = bytearray(data), [0]

    def read(this, out, n, done):
        chunk = bytes(buf[pos[0]:pos[0] + n])
        C.memmove(out, chunk, len(chunk))
        pos[0] += len(chunk)
        if done:
            i32.from_address(done).value = len(chunk)
        return 0

    def write(this, src, n, done):
        buf.extend(C.string_at(src, n))
        if done:
            i32.from_address(done).value = n
        return 0

    stream = HostObject(C.CFUNCTYPE(i32, u64, u64, i32, u64)(read),
                        C.CFUNCTYPE(i32, u64, u64, i32, u64)(write))
    stream.data = buf
    return stream


def param_changes(param_id, value):
    def point(this, index, offset, out):
        i32.from_address(offset).value = 0
        f64.from_address(out).value = value
        return 0

    queue = HostObject(C.CFUNCTYPE(u32, u64)(lambda t: param_id),
                       C.CFUNCTYPE(i32, u64)(lambda t: 1),
                       C.CFUNCTYPE(i32, u64, i32, u64, u64)(point))
    changes = HostObject(C.CFUNCTYPE(i32, u64)(lambda t: 1),
                         C.CFUNCTYPE(u64, u64, i32)(lambda t, i: queue.addr))
    changes.queue = queue
    return changes


class Bus(C.Structure):
    _fields_ = [("num_channels", i32), ("silence_flags", u64), ("channels", C.POINTER(vp))]


class ProcessData(C.Structure):
    _fields_ = [("process_mode", i32), ("sample_size", i32), ("num_samples", i32),
                ("num_inputs", i32), ("num_outputs", i32), ("inputs", C.POINTER(Bus)),
                ("outputs", C.POINTER(Bus)), ("in_changes", u64), ("out_changes", u64),
                ("in_events", u64), ("out_events", u64), ("context", u64)]


def process(proc, left, right, changes=None, in_place=False, silence=0):
    n = len(left)
    ins = [(f32 * n)(*left), (f32 * n)(*right)]
    outs = ins if in_place else [(f32 * n)(*[9.0] * n), (f32 * n)(*[9.0] * n)]
    in_ptrs = (vp * 2)(*[C.addressof(b) for b in ins])
    out_ptrs = (vp * 2)(*[C.addressof(b) for b in outs])
    in_bus, out_bus = Bus(2, silence, in_ptrs), Bus(2, 0, out_ptrs)
    data = ProcessData(0, 0, n, 1, 1, C.pointer(in_bus), C.pointer(out_bus),
                       changes.addr if changes else 0, 0, 0, 0, 0)
    assert call(proc, 9, i32, [u64], C.addressof(data)) == 0
    return list(outs[0]), list(outs[1]), out_bus.silence_flags


def close(got, want):
    return all(abs(g - w) < 1e-6 for g, w in zip(got, want)) and len(got) == len(want)


def check_editor(ctrl):
    """Attach the editor to a hidden host window and drive it with mouse messages."""
    user32 = C.WinDLL("user32")
    if "--screenshot" in sys.argv:
        user32.SetProcessDPIAware()  # capture at the display's real scaling
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = [u32, wintypes.LPCWSTR, wintypes.LPCWSTR, u32, i32, i32, i32, i32,
                                       wintypes.HWND, vp, vp, vp]
    user32.FindWindowExW.restype = wintypes.HWND
    user32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.SendMessageW.argtypes = [wintypes.HWND, u32, u64, u64]
    user32.DestroyWindow.argtypes = [wintypes.HWND]

    edits = []
    handler = HostObject(
        C.CFUNCTYPE(i32, u64, u32)(lambda t, i: edits.append(("begin", i)) or 0),
        C.CFUNCTYPE(i32, u64, u32, f64)(lambda t, i, v: edits.append(("perform", i, v)) or 0),
        C.CFUNCTYPE(i32, u64, u32)(lambda t, i: edits.append(("end", i)) or 0))
    assert call(ctrl, 16, i32, [u64], handler.addr) == 0

    view = call(ctrl, 17, u64, [C.c_char_p], b"editor")
    assert view, "createView returned no editor"
    assert call(view, 3, i32, [C.c_char_p], b"HWND") == 0
    rect = (i32 * 4)()
    assert call(view, 9, i32, [u64], C.addressof(rect)) == 0
    width, height = rect[2], rect[3]

    parent = user32.CreateWindowExW(0, "STATIC", None, 0x90000000, 0, 0, width, height, None, None, None, None)
    assert call(view, 4, i32, [u64, C.c_char_p], parent, b"HWND") == 0
    child = user32.FindWindowExW(parent, None, "BloodVstView", None)
    assert child, "editor window was not created"

    scale = width / 360
    x = lambda fraction: int((16 + fraction * 328) * scale)
    at = lambda px: (int(44 * scale) << 16) | px
    user32.SendMessageW(child, 0x0201, 1, at(x(0.75)))  # press
    user32.SendMessageW(child, 0x0200, 1, at(x(0.25)))  # drag
    user32.SendMessageW(child, 0x0202, 0, at(x(0.25)))  # release
    assert [e[0] for e in edits] == ["begin", "perform", "perform", "end"], edits
    assert abs(call(ctrl, 14, f64, [u32], 0) - 0.25) < 0.01
    edits.clear()
    user32.SendMessageW(child, 0x0203, 1, at(x(0.9)))  # double-click restores the default
    assert [e[0] for e in edits] == ["begin", "perform", "end"], edits
    assert call(ctrl, 14, f64, [u32], 0) == 0.5
    call(ctrl, 15, i32, [u32, f64], 0, 0.25)

    if "--screenshot" in sys.argv:
        user32.UpdateWindow.argtypes = [wintypes.HWND]
        user32.UpdateWindow(child)
        save_window(child, width, height, sys.argv[sys.argv.index("--screenshot") + 1])

    assert call(view, 5, i32, []) == 0
    assert call(view, 2, u32, []) == 0, "leaked view reference"
    user32.DestroyWindow(parent)
    assert call(ctrl, 16, i32, [u64], 0) == 0


def save_window(hwnd, width, height, path):
    from PIL import Image

    user32, gdi32 = C.WinDLL("user32"), C.WinDLL("gdi32")
    user32.GetDC.restype = gdi32.CreateCompatibleDC.restype = gdi32.CreateCompatibleBitmap.restype = vp
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.PrintWindow.argtypes = [wintypes.HWND, vp, u32]
    gdi32.CreateCompatibleDC.argtypes = [vp]
    gdi32.CreateCompatibleBitmap.argtypes = [vp, i32, i32]
    gdi32.SelectObject.argtypes = [vp, vp]
    gdi32.GetDIBits.argtypes = [vp, vp, u32, u32, vp, vp, u32]
    screen = user32.GetDC(None)
    dc = gdi32.CreateCompatibleDC(screen)
    bitmap = gdi32.CreateCompatibleBitmap(screen, width, height)
    gdi32.SelectObject(dc, bitmap)
    user32.PrintWindow(hwnd, dc, 2)  # PW_RENDERFULLCONTENT
    header = C.create_string_buffer(struct.pack("<IiiHHIIiiII", 40, width, -height, 1, 32, 0, 0, 0, 0, 0, 0))
    pixels = C.create_string_buffer(width * height * 4)
    gdi32.GetDIBits(dc, bitmap, 0, height, pixels, header, 0)
    Image.frombuffer("RGB", (width, height), pixels, "raw", "BGRX", 0, 1).save(path)


def main():
    k32 = C.WinDLL("kernel32", use_last_error=True)
    k32.LoadLibraryW.restype = wintypes.HMODULE
    k32.LoadLibraryW.argtypes = [wintypes.LPCWSTR]
    k32.FreeLibrary.argtypes = [wintypes.HMODULE]
    k32.GetProcAddress.restype = vp
    k32.GetProcAddress.argtypes = [wintypes.HMODULE, C.c_char_p]
    module = k32.LoadLibraryW(DLL)
    assert module, f"cannot load {DLL}: error {C.get_last_error()}"

    def export(name, res):
        address = k32.GetProcAddress(module, name)
        assert address, f"missing export {name}"
        return C.CFUNCTYPE(res)(address)

    assert export(b"InitDll", C.c_bool)()
    factory = export(b"GetPluginFactory", u64)()
    assert factory

    class_info = C.create_string_buffer(116)
    assert call(factory, 5, i32, [i32, u64], 0, C.addressof(class_info)) == 0
    cid = class_info.raw[:16]

    def instance():
        out = u64()
        assert call(factory, 6, i32, [C.c_char_p, C.c_char_p, u64],
                    cid, IID_COMPONENT, C.addressof(out)) == 0
        comp = out.value
        faces = []
        for iid in (IID_PROCESSOR, IID_CONTROLLER):
            face = u64()
            assert call(comp, 0, i32, [C.c_char_p, u64], iid, C.addressof(face)) == 0
            faces.append(face.value)
        return comp, faces[0], faces[1]

    comp, proc, ctrl = instance()
    signal = [0.5, -0.25, 1.0, -1.0, 0.125, 0.0]
    other = [-x for x in signal]

    left, right, silent = process(proc, signal, other)
    assert close(left, signal) and close(right, other) and silent == 0, "default must be unity"

    process(proc, signal, other, param_changes(0, 0.25))  # ramp block
    left, right, _ = process(proc, signal, other)
    assert close(left, [x * 0.5 for x in signal]), left
    left, right, _ = process(proc, signal, other, in_place=True)
    assert close(left, [x * 0.5 for x in signal]) and close(right, [x * 0.5 for x in other])

    left, right, silent = process(proc, signal, other, silence=3)
    assert left == right == [0.0] * len(signal) and silent == 3, "silent input gives silence"

    text = (C.c_uint16 * 128)()
    assert call(ctrl, 10, i32, [u32, f64, u64], 0, 0.25, C.addressof(text)) == 0
    assert C.wstring_at(text) == "50.0", C.wstring_at(text)

    state = memory_stream()
    assert call(comp, 13, i32, [u64], state.addr) == 0
    assert bytes(state.data[:4]) == b"BVST"
    comp2, proc2, ctrl2 = instance()
    saved = memory_stream(state.data)  # must outlive the call
    assert call(comp2, 12, i32, [u64], saved.addr) == 0
    assert call(ctrl2, 14, f64, [u32], 0) == 0.25, "state round trip"

    check_editor(ctrl)

    errors = []

    def audio_thread():
        try:
            for _ in range(500):
                process(proc2, signal, other)
        except Exception as error:  # surfaced after join
            errors.append(error)

    worker = threading.Thread(target=audio_thread)
    worker.start()
    for step in range(500):
        call(ctrl2, 15, i32, [u32, f64], 0, step / 500)
    worker.join()
    assert not errors, errors

    for comp_, proc_, ctrl_ in ((comp, proc, ctrl), (comp2, proc2, ctrl2)):
        call(ctrl_, 2, u32, [])
        call(proc_, 2, u32, [])
        assert call(comp_, 2, u32, []) == 0, "leaked instance reference"
    assert call(factory, 2, u32, []) == 0
    assert export(b"ExitDll", C.c_bool)()
    k32.FreeLibrary(module)  # the DLL pins itself; exiting afterwards must not crash
    print("ok: unity, gain, in-place, silence, display, state, editor, threading, release, unload")


if __name__ == "__main__":
    main()
