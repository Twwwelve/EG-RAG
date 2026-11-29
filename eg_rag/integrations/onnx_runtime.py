"""Load the current Windows C++ runtime before ONNX in Anaconda-based venvs."""
import os
from pathlib import Path

_handles = []

def prepare():
    if os.name == 'nt' and not _handles:
        import ctypes
        system = Path(os.environ.get('SystemRoot', 'C:/Windows')) / 'System32'
        for name in ('msvcp140.dll', 'msvcp140_1.dll', 'msvcp140_2.dll',
                     'msvcp140_atomic_wait.dll', 'concrt140.dll'):
            path = system / name
            if path.is_file():
                _handles.append(ctypes.WinDLL(str(path)))
