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
from typing import Iterator

import cv2
import numpy as np

logger = logging.getLogger(__name__)


def _open(source: str) -> cv2.VideoCapture:
    src: str | int = int(source) if source.isdigit() else source
    cap = cv2.VideoCapture(src)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    return cap


class LiveFrameReader:
    """Фоновое чтение живого потока с автопереподключением.

    Пример::

        reader = LiveFrameReader("rtsp://...")
        reader.start()
        frame = reader.latest(max_age_s=10)   # None, если свежих кадров нет
        reader.stop()
    """

    def __init__(self, source: str, reconnect_delay_s: float = 5.0) -> None:
        self.source = source
        self.reconnect_delay_s = reconnect_delay_s
        self._frame: np.ndarray | None = None
        self._frame_time = 0.0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> "LiveFrameReader":
        self._thread = threading.Thread(target=self._run, name="camera-frame-reader", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def latest(self, max_age_s: float = 10.0) -> np.ndarray | None:
        """Последний кадр или ``None``, если он старше ``max_age_s`` (камера офлайн)."""
        with self._lock:
            if self._frame is None or time.time() - self._frame_time > max_age_s:
                return None
            return self._frame.copy()

    def _run(self) -> None:
        try:
            self._read_frames()
        except Exception:
            logger.error("Camera frame reader stopped; check the configured source")

    def _read_frames(self) -> None:
        while not self._stop.is_set():
            cap = _open(self.source)
            if not cap.isOpened():
                cap.release()
                self._stop.wait(self.reconnect_delay_s)
                continue
            try:
                while not self._stop.is_set():
                    ok, frame = cap.read()
                    if not ok:
                        break
                    with self._lock:
                        self._frame, self._frame_time = frame, time.time()
            finally:
                cap.release()
            self._stop.wait(self.reconnect_delay_s)


def iter_file_frames(path: str, interval_s: float) -> Iterator[tuple[float, np.ndarray]]:
    """Кадры из видеофайла с шагом ``interval_s`` секунд *видео* (без ожидания).

    Yields:
        ``(время в видео в секундах, кадр)``.
    """
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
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
        while reader.latest(max_age_s) is None and time.monotonic() < deadline:
            time.sleep(0.5)
        next_tick = time.monotonic()
        while True:
            yield reader.latest(max_age_s)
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
