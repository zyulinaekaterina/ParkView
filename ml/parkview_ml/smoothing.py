"""Сглаживание статусов во времени.

Один кадр может ошибаться: мимо места проехала машина, прошёл человек,
модель на секунду «потеряла» припаркованную машину. Чтобы статус на сайте
не мигал, новый статус места принимается, только если он держится
``min_consecutive`` кадров подряд.

При обработке раз в 2 секунды и ``min_consecutive=3`` статус меняется
примерно через 6 секунд после реального изменения — для парковки это нормально.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from .inference import UNCOVERED, OccupancyResult, SpotResult


@dataclass
class _SpotState:
    stable: SpotResult
    candidate: str
    streak: int


class StatusSmoother:
    """Хранит устойчивые статусы мест одной камеры.

    Использование: один объект на камеру, на каждый новый результат
    вызывать :meth:`update` и сохранять уже сглаженный результат::

        smoother = StatusSmoother(min_consecutive=3)
        while True:
            raw = detect_occupancy(detector, frame, zones)
            stable = smoother.update(raw)
            save_to_db(stable.to_dict())

    Статус ``uncovered`` (камера офлайн) применяется сразу, без ожидания:
    лучше честно показать «нет данных», чем устаревший статус.
    """

    def __init__(self, min_consecutive: int = 3) -> None:
        if min_consecutive < 1:
            raise ValueError("min_consecutive должен быть >= 1")
        self.min_consecutive = min_consecutive
        self._states: dict[str, _SpotState] = {}

    def update(self, result: OccupancyResult) -> OccupancyResult:
        """Принять новый «сырой» результат и вернуть сглаженный."""
        smoothed: dict[str, SpotResult] = {}
        for spot_id, current in result.spots.items():
            state = self._states.get(spot_id)
            if state is None or current.status == UNCOVERED or state.stable.status == UNCOVERED:
                # Первое наблюдение, камера пропала или камера только что вернулась — верим сразу.
                state = _SpotState(stable=current, candidate=current.status, streak=0)
            elif current.status == state.stable.status:
                state.stable = current  # статус тот же, обновляем score
                state.candidate, state.streak = current.status, 0
            else:
                if current.status == state.candidate:
                    state.streak += 1
                else:
                    state.candidate, state.streak = current.status, 1
                if state.streak >= self.min_consecutive:
                    state.stable = current
                    state.streak = 0
            self._states[spot_id] = state
            smoothed[spot_id] = state.stable
        # Места, удалённые из разметки, забываем.
        for gone in set(self._states) - set(result.spots):
            del self._states[gone]
        return replace(result, spots=smoothed)

    def reset(self) -> None:
        """Забыть историю (например, после изменения разметки камеры)."""
        self._states.clear()
