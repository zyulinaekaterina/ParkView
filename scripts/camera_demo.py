"""Local, frozen camera comparison. Run from the root with python -m scripts.camera_demo."""
import argparse
import base64
import json
import time
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from urllib.request import urlopen

import cv2
import numpy as np
import uvicorn

from backend.main import DEMO_ID, create_app, spot_sort_key
from backend.occupancy import FIXTURE, ML, ROOT, OccupancyService, Snapshot
from ml.parkview_ml import detect_occupancy, load_model, load_zones

CACHE = ROOT / 'data' / 'camera-demo'
CALTRANS = 'https://cwwp2.dot.ca.gov/data/d8/cctv/image/'


@dataclass(frozen=True)
class Camera:
    id: str
    name: str
    source: str
    address: str
    lat: float
    lng: float
    url: str


CAMERAS = [
    Camera('ny-brooklyn', 'Brooklyn · 8 Ave', 'NYC DOT', '8 Ave × 9 St, Brooklyn',
           40.665895, -73.979249,
           'https://webcams.nyctmc.org/api/cameras/6851bbf7-e079-4379-b021-e5c7dafcb8c9/image'),
    Camera('ca-park-ride-west', 'Park & Ride West', 'Caltrans CCTV 398', 'I-15 × Limonite, California',
           33.97565, -117.54727, CALTRANS + 'i15398parkandridewest/i15398parkandridewest.jpg'),
    Camera('ca-park-ride-east', 'Park & Ride East', 'Caltrans CCTV 399', 'I-15 × Limonite, California',
           33.97565, -117.54504, CALTRANS + 'i15399parkandrideeast/i15399parkandrideeast.jpg'),
]


def make_report(zones, raw, result, parking_id, name, source, url=None, saved=None):
    report = zones.to_dict()
    report['spots'].sort(key=lambda spot: spot_sort_key(spot['spot_id']))
    return {
        **report, 'parking_id': parking_id, 'name': name, 'url': url, 'source': source,
        'saved': saved, 'jpeg': base64.b64encode(raw).decode('ascii'),
        'scores': result.to_dict()['spots'], 'boxes': [list(d.box) for d in result.detections],
    }


def forest_report(service, detector):
    raw = (FIXTURE / 'forest_lake.jpg').read_bytes()
    frame = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    if frame is None or frame.shape[1::-1] != service.zones.frame_size:
        raise ValueError('Проверьте демо-кадр Forest Lake и файл зон')
    result = detect_occupancy(detector, frame, service.zones)
    service.publish(result)
    return make_report(service.zones, raw, result, DEMO_ID, 'Forest Lake', 'MnDOT')


def analyze(camera, detector, refresh):
    zones = load_zones(ML / 'zones' / f'{camera.id}.json')
    path = CACHE / f'{camera.id}.jpg'
    if refresh:
        with urlopen(camera.url, timeout=15) as response:
            raw = response.read(2_000_000)
    else:
        raw = path.read_bytes()
    image = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    if image is None or image.shape[1::-1] != zones.frame_size or zones.camera_id != camera.id:
        raise ValueError(f'{camera.id}: проверьте размер кадра и файл зон')
    result = detect_occupancy(detector, image, zones)
    if refresh:
        path.write_bytes(raw)
    statuses = {key: value.status for key, value in result.spots.items()}
    snapshot = Snapshot(statuses, path.stat().st_mtime, time.monotonic())
    area = {
        'id': camera.id, 'name': camera.name, 'shortName': camera.name,
        'address': camera.address, 'type': 'bc', 'lat': camera.lat, 'lng': camera.lng,
        'level': 'Условные зоны у бордюра' if camera.id == 'ny-brooklyn' else 'Ближний ряд',
        'hint': 'Сохранённый снимок', 'entranceLabel': 'Часть ряда', 'showOnMap': False,
        'cameras': [{'id': camera.id, 'name': camera.source}],
        'rows': [[{'id': key, 'label': key} for key in statuses]],
    }
    report = make_report(zones, raw, result, camera.id, camera.name, camera.source,
                         camera.url, snapshot.timestamp)
    return (area, snapshot), report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--refresh', action='store_true', help='Скачать новые JPEG вместо локальных')
    parser.add_argument('--report-only', action='store_true', help='Не запускать ParkView')
    parser.add_argument('--no-browser', action='store_true')
    parser.add_argument('--port', type=int, default=8000)
    args = parser.parse_args()
    CACHE.mkdir(parents=True, exist_ok=True)
    detector = load_model(str(ML / 'weights' / 'yolo11n.onnx'), imgsz=1280)
    service = OccupancyService('demo')
    areas, reports = [], [forest_report(service, detector)]
    for camera in CAMERAS:
        try:
            area, report = analyze(camera, detector, args.refresh)
        except (OSError, ValueError, cv2.error) as error:
            print(f'{camera.id}: нет данных ({type(error).__name__}), пропускаю')
            continue
        areas.append(area)
        reports.append(report)
    if not areas:
        print('Доступен только Forest Lake. Для загрузки остальных камер добавьте --refresh.')
    template = Path(__file__).with_name('camera_demo.html').read_text(encoding='utf-8')
    output = CACHE / 'index.html'
    payload = json.dumps(reports).replace('<', r'\u003c')
    output.write_text(template.replace('/*CAMERAS*/', payload).replace('PORT_NUMBER', str(args.port)), encoding='utf-8')
    print(output)
    if not args.no_browser:
        webbrowser.open(output.as_uri(), new=2)
    if not args.report_only:
        app = create_app(service, demo_areas=areas)
        uvicorn.run(app, host='127.0.0.1', port=args.port)


if __name__ == '__main__':
    main()
