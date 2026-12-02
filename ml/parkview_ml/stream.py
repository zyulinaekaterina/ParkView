"""Получение кадров с камеры раз в N секунд.

Источник — всё, что открывает OpenCV/FFmpeg:

* RTSP-камера: ``rtsp://user:pass@192.168.1.10:554/stream1``
* HLS/HTTP-поток: ``https://.../playlist.m3u8``
* видеофайл: ``data/yard.mp4``
* веб-камера ноутбука: ``0``

Для живого потока кадры читаются в фоновом потоке непрерывно, а наружу отдаётся
только самый свежий: иначе буфер OpenCV копит старые кадры, и через минуту
мы обрабатывали бы картинку минутной давности. Кадры нигде не сохраняются.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass, replace
from typing import Iterator

import cv2
import numpy as np

logger = logging.getLogger(__name__)
OPEN_TIMEOUT_MS = 30_000
READ_TIMEOUT_MS = 10_000
CAPTURE_STOP_TIMEOUT_S = max(OPEN_TIMEOUT_MS, READ_TIMEOUT_MS) / 1000 + 1


@dataclass(frozen=True)
class CapturedFrame:
    image: np.ndarray
    sequence: int
    timestamp: float  # Unix time of receipt, for display
    received: float  # Monotonic time of receipt, for expiry


def _open(source: str) -> cv2.VideoCapture:
    if source.isdigit():
        cap = cv2.VideoCapture(int(source))
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        return cap
    # These options are only available when opening an FFmpeg or GStreamer capture.
    return cv2.VideoCapture(source, cv2.CAP_FFMPEG, [
        cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, OPEN_TIMEOUT_MS,
        cv2.CAP_PROP_READ_TIMEOUT_MSEC, READ_TIMEOUT_MS,
    ])


class LiveFrameReader:
    """Фоновое чтение живого потока с автопереподключением.

    Пример::

        reader = LiveFrameReader("rtsp://...")
        reader.start()
        captured = reader.latest_frame(max_age_s=10)  # None, если свежих кадров нет
        reader.stop()
    """

    def __init__(self, source: str, reconnect_delay_s: float = 5.0) -> None:
        self.source = source
        self.reconnect_delay_s = reconnect_delay_s
        self._frame: CapturedFrame | None = None
        self._sequence = 0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> "LiveFrameReader":
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._stop.clear()
                self._thread = threading.Thread(target=self._run, name="camera-frame-reader", daemon=True)
                self._thread.start()
        return self

    def stop(self) -> None:
        with self._lock:
            self._stop.set()
            self._frame = None
            thread = self._thread
        if thread:
            thread.join(timeout=CAPTURE_STOP_TIMEOUT_S)
            if thread.is_alive():
                logger.error("Camera frame reader did not stop within %g seconds", CAPTURE_STOP_TIMEOUT_S)

    def latest(self, max_age_s: float = 10.0) -> np.ndarray | None:
        """Последний кадр BGR или ``None``, если он устарел."""
        captured = self.latest_frame(max_age_s)
        return captured.image if captured is not None else None

    def latest_frame(self, max_age_s: float = 10.0) -> CapturedFrame | None:
        """Последний свежий кадр вместе с номером и временем получения."""
        with self._lock:
            captured = self._frame
        if captured is None or time.monotonic() - captured.received > max_age_s:
            return None
        return replace(captured, image=captured.image.copy())

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._read_frames()
            except Exception:
                with self._lock:
                    self._frame = None
                logger.error("Camera capture failed; retrying")
            self._stop.wait(self.reconnect_delay_s)

    def _read_frames(self) -> None:
        cap = _open(self.source)
        try:
            if not cap.isOpened():
                return
            while not self._stop.is_set():
                ok, frame = cap.read()
                if not ok or frame is None:
                    return
                timestamp, received = time.time(), time.monotonic()
                with self._lock:
                    if self._stop.is_set():
                        return
                    self._sequence += 1
                    self._frame = CapturedFrame(frame, self._sequence, timestamp, received)
        finally:
            cap.release()


def iter_file_frames(path: str, interval_s: float) -> Iterator[tuple[float, np.ndarray]]:
    """Кадры из видеофайла с шагом ``interval_s`` секунд *видео* (без ожидания).

    Yields:
        ``(время в видео в секундах, кадр)``.
    """
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        cap.release()
        raise FileNotFoundError(f"Не удалось открыть видео: {path}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    step = max(1, round(fps * interval_s))
    index = 0
    try:
        while True:
            cap.set(cv2.CAP_PROP_POS_FRAMES, index)
            ok, frame = cap.read()
            if not ok:
                return
            yield index / fps, frame
            index += step
    finally:
        cap.release()


def iter_frames(
    source: str,
    interval_s: float = 2.0,
    max_age_s: float = 10.0,
    first_frame_timeout_s: float = 60.0,
) -> Iterator[np.ndarray | None]:
    """Универсальный генератор кадров раз в ``interval_s`` секунд.

    Для файла кадры идут подряд с шагом по времени видео (удобно для тестов),
    для живого потока — раз в ``interval_s`` секунд реального времени.
    При старте живого потока генератор до ``first_frame_timeout_s`` секунд ждёт первый кадр
    (HLS-поток может подключаться 10–40 с), чтобы не отдавать лишние ``None``.

    Yields:
        Кадр BGR или ``None``, если камера сейчас недоступна
        (это значит, что все места надо пометить ``uncovered``).
    """
    if os.path.isfile(source):
        for _, frame in iter_file_frames(source, interval_s):
            yield frame
        return

    reader = LiveFrameReader(source).start()
    try:
        deadline = time.monotonic() + first_frame_timeout_s
        while reader.latest_frame(max_age_s) is None and time.monotonic() < deadline:
            time.sleep(0.5)
        next_tick = time.monotonic()
        last_sequence = None
        while True:
            captured = reader.latest_frame(max_age_s)
            if captured is None:
                yield None
            elif captured.sequence != last_sequence:
                last_sequence = captured.sequence
                yield captured.image
            next_tick += interval_s
            time.sleep(max(0.0, next_tick - time.monotonic()))
    finally:
        reader.stop()


def grab_one_frame(source: str, timeout_s: float = 15.0) -> np.ndarray:
    """Взять один кадр из любого источника (картинка, видео, поток) — например, для разметки."""
    if os.path.isfile(source):
        image = cv2.imread(source)
        if image is not None:
            return image
        for _, frame in iter_file_frames(source, 1.0):
            return frame
        raise ValueError(f"В файле нет кадров: {source}")
    cap = _open(source)
    deadline = time.time() + timeout_s
    try:
        while time.time() < deadline:
            ok, frame = cap.read()
            if ok:
                return frame
            time.sleep(0.2)
    finally:
        cap.release()
    raise TimeoutError(f"Не удалось получить кадр из {source} за {timeout_s} с")
