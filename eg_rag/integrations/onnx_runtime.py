"""Load the current Windows C++ runtime before ONNX in Anaconda-based venvs."""
import os
from pathlib import Path
from threading import Lock

_handles = []
_lock = Lock()

def prepare():
    if os.name != 'nt':
        return
    with _lock:
        if _handles:
            return
        import ctypes
        system = Path(os.environ.get('SystemRoot', 'C:/Windows')) / 'System32'
        handles = []
        for name in ('msvcp140.dll', 'msvcp140_1.dll', 'msvcp140_2.dll',
                     'msvcp140_atomic_wait.dll', 'concrt140.dll'):
            path = system / name
            if path.is_file():
                handles.append(ctypes.WinDLL(str(path)))
        _handles.extend(handles)


def pdf_module():
    """PyMuPDF can be the first client of MSVCP140, before any vector search."""
    prepare()
    import pymupdf
    return pymupdf
