# -*- coding: utf-8 -*-
"""Декодирование аудиофайлов в float32 mono 16 кГц через PyAV.

Своя реализация вместо faster_whisper.decode_audio: та падает на новых
версиях PyAV (аргумент metadata_errors).
"""

from __future__ import annotations

import numpy as np

RATE = 16000


def decode_audio_file(path: str, rate: int = RATE) -> np.ndarray:
    import av

    chunks = []

    def collect(frames):
        for frame in frames or ():
            array = frame.to_ndarray()
            if array.ndim > 1:
                array = array.reshape(-1)
            chunks.append(array.astype("float32", copy=False))

    with av.open(str(path)) as container:
        stream = container.streams.audio[0]
        resampler = av.AudioResampler(format="flt", layout="mono", rate=int(rate))
        for frame in container.decode(stream):
            collect(resampler.resample(frame))
        collect(resampler.resample(None))

    if not chunks:
        return np.zeros(0, dtype="float32")
    return np.concatenate(chunks).astype("float32", copy=False)
