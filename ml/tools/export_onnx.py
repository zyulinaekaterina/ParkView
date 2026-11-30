"""Экспорт YOLO из PyTorch (.pt) в ONNX для запуска без torch.

Нужен один раз, на машине с установленным ultralytics (``pip install -r requirements-export.txt``).
На сервере потом достаточно ``requirements.txt`` (numpy, opencv, onnxruntime).

Запуск из папки ``ml/``::

    python tools/export_onnx.py                       # weights/yolo11n.pt -> weights/yolo11n.onnx
    python tools/export_onnx.py --weights yolo11s.pt  # другая модель (скачается автоматически)

Модель экспортируется с динамическим размером входа, поэтому ``imgsz`` можно менять
при загрузке (``load_model("weights/yolo11n.onnx", imgsz=1280)``) без повторного экспорта.
"""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description="Экспорт YOLO .pt -> .onnx")
    parser.add_argument("--weights", default="weights/yolo11n.pt", help="Исходные веса .pt")
    parser.add_argument("--out", default=None, help="Куда положить .onnx (по умолчанию рядом с .pt в weights/)")
    parser.add_argument("--opset", type=int, default=17, help="Версия ONNX opset")
    args = parser.parse_args()

    from ultralytics import YOLO

    model = YOLO(args.weights)
    exported = Path(model.export(format="onnx", dynamic=True, simplify=True, opset=args.opset, imgsz=640))
    out = Path(args.out) if args.out else Path("weights") / exported.name
    out.parent.mkdir(parents=True, exist_ok=True)
    if exported.resolve() != out.resolve():
        shutil.move(str(exported), out)
    print(f"Готово: {out} ({out.stat().st_size / 1e6:.1f} МБ)")


if __name__ == "__main__":
    main()
