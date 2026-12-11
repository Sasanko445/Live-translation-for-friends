# -*- coding: utf-8 -*-
"""Подготовка DLL CUDA из pip-пакетов nvidia-* для ctranslate2."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def prepare_cuda_dlls() -> None:
    try:
        import ctypes

        site = Path(sys.prefix) / "Lib" / "site-packages"
        nvidia = site / "nvidia"
        directories = [d for d in nvidia.glob("*/bin") if d.is_dir()]
        if not directories:
            return
        for directory in directories:
            try:
                os.add_dll_directory(str(directory))
            except OSError:
                pass
        os.environ["PATH"] = os.pathsep.join(
            [str(d) for d in directories] + [os.environ.get("PATH", "")]
        )
        for name in (
            "cublas64_12.dll",
            "cublasLt64_12.dll",
            "cudnn_ops64_9.dll",
            "cudnn_cnn64_9.dll",
            "cudnn_adv64_9.dll",
            "cudnn64_9.dll",
        ):
            for directory in directories:
                path = directory / name
                if path.is_file():
                    try:
                        ctypes.WinDLL(str(path))
                    except OSError:
                        pass
                    break
    except Exception:
        pass
