"""Windows file-drop target for Tk widgets when tkdnd is not installed.

Explorer delivers CF_HDROP as WM_DROPFILES after DragAcceptFiles. The window
procedure only records paths. Tk reads them on the next after() tick so the
callback does not re-enter Tcl.
"""

from __future__ import annotations

import sys

if sys.platform != "win32":
    def register_file_drop(widget, callback) -> bool:
        return False
else:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)

    GWLP_WNDPROC = -4
    WM_DROPFILES = 0x0233
    LRESULT = ctypes.c_ssize_t

    _WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    user32.CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.CallWindowProcW.restype = LRESULT
    user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongPtrW.restype = ctypes.c_void_p
    user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
    user32.SetWindowLongPtrW.restype = ctypes.c_void_p
    shell32.DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]
    shell32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
    shell32.DragQueryFileW.restype = wintypes.UINT
    shell32.DragFinish.argtypes = [wintypes.HANDLE]

    _LIVE: dict[int, tuple] = {}

    def _paths_from_hdrop(handle) -> list[str]:
        count = int(shell32.DragQueryFileW(handle, 0xFFFFFFFF, None, 0))
        paths: list[str] = []
        for index in range(count):
            length = int(shell32.DragQueryFileW(handle, index, None, 0))
            buffer = ctypes.create_unicode_buffer(length + 1)
            shell32.DragQueryFileW(handle, index, buffer, length + 1)
            if buffer.value:
                paths.append(buffer.value)
        return paths

    def _restore(hwnd: int) -> None:
        state = _LIVE.pop(int(hwnd), None)
        if state is None:
            return
        _proc, old, _pending = state
        try:
            user32.SetWindowLongPtrW(hwnd, GWLP_WNDPROC, old)
            shell32.DragAcceptFiles(hwnd, False)
        except OSError:
            pass

    def register_file_drop(widget, callback) -> bool:
        """Accept file drops on ``widget``. ``callback`` receives a list of paths."""
        try:
            widget.update_idletasks()
            hwnd = int(widget.winfo_id())
        except (OSError, AttributeError, ValueError, RuntimeError):
            return False
        if hwnd <= 0:
            return False
        if hwnd in _LIVE:
            return True
        old = user32.GetWindowLongPtrW(hwnd, GWLP_WNDPROC)
        if not old:
            return False
        pending: list[list[str]] = []
        state = {"after_id": None}

        @_WNDPROC
        def proc(hwnd_value, msg, wparam, lparam):
            if msg == WM_DROPFILES:
                try:
                    pending.append(_paths_from_hdrop(wparam))
                except OSError:
                    pending.append([])
                shell32.DragFinish(wparam)
                return 0
            return user32.CallWindowProcW(old, hwnd_value, msg, wparam, lparam)

        stored = ctypes.cast(proc, ctypes.c_void_p)
        previous = user32.SetWindowLongPtrW(hwnd, GWLP_WNDPROC, stored)
        if not previous:
            return False
        shell32.DragAcceptFiles(hwnd, True)
        _LIVE[hwnd] = (proc, old, pending)

        def _cancel(target=widget) -> None:
            after_id = state.get("after_id")
            state["after_id"] = None
            if not after_id:
                return
            try:
                target.after_cancel(after_id)
            except Exception:
                pass

        def _on_destroy(_event=None, hwnd_value=hwnd) -> None:
            _cancel()
            _restore(hwnd_value)

        def _pump(hwnd_value=hwnd, target=widget) -> None:
            if hwnd_value not in _LIVE:
                return
            try:
                alive = bool(target.winfo_exists())
            except Exception:
                _restore(hwnd_value)
                return
            if not alive:
                _restore(hwnd_value)
                return
            while pending:
                paths = pending.pop(0)
                if paths:
                    callback(paths)
            try:
                state["after_id"] = target.after(50, _pump)
            except Exception:
                _restore(hwnd_value)

        try:
            widget.bind("<Destroy>", _on_destroy, add="+")
            state["after_id"] = widget.after(50, _pump)
        except Exception:
            _restore(hwnd)
            return False
        return True
