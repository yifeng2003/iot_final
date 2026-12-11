"""
用 MediaPipe 臉部偵測判斷「人在不在電腦前」，透過 IoTtalk Dummy_Device 送出 [電腦編號, 狀態]：
    狀態：在位子前 = 1，離開 = 0，未知 = -1（攝影機故障、還沒啟動或程式結束中）
    → IDF: Dummy_Sensor → IoTtalk → SA_relay（中繼器）→ Grafana Cloud

執行方式（在這個資料夾裡，兩台電腦用不同的編號）：
    python DAI.py SA_presence 1      ← 電腦 1（PC1）
    python DAI.py SA_presence 2      ← 電腦 2（PC2）
不寫編號就是 SEAT_ID 的預設值。

結束：在攝影機視窗按 q，或直接關掉攝影機視窗（結束前會通知中繼器這台電腦離線）。
Mac：不顯示攝影機視窗（原因見 SHOW_WINDOW），狀態印在終端機；按 Ctrl+C 結束。
"""
import os
import sys
import threading
import time
import urllib.request
import uuid
from pathlib import Path

import cv2
import mediapipe as mp
from mediapipe.tasks import python as mp_python
from mediapipe.tasks.python import vision

import env_config  # 帳密從同資料夾的 .env 讀取

# ===== IoTtalk 設定（格式和 SA.py 相同）=====
ServerURL = 'https://class.iottalk.tw'
MQTT_broker = 'iot.iottalk.tw'  # 不用 MQTT 就改成 None
MQTT_port = 1883
MQTT_encryption = False
MQTT_User = env_config.get('MQTT_USER')
MQTT_PW = env_config.get('MQTT_PW')

# ===== 電腦編號 =====
SEAT_ID = 1  # 預設電腦編號；也可以在執行時指定：python DAI.py SA_presence 2
if len(sys.argv) > 2 and sys.argv[2].isdigit():
    SEAT_ID = int(sys.argv[2])
SEAT_LABEL = f'PC{SEAT_ID}'

device_model = 'Dummy_Device'
IDF_list = ['Dummy_Sensor']
ODF_list = ['Dummy_Control']
# 每台電腦有自己固定的裝置 ID：重開程式還是同一台裝置，不用在 IoTtalk 重新綁定；兩台也不會撞號
PROJECT_KEY = 'bbf46e19699f41f0827929b885dd4521'
device_id = uuid.uuid5(uuid.NAMESPACE_URL, f'smartseat/{PROJECT_KEY}/seat/{SEAT_ID}').hex
device_name = f'Presence{SEAT_LABEL}'  # 在 IoTtalk 上看到的裝置名稱，例如 PresencePC1
exec_interval = 1  # 每 1 秒把目前狀態推到 IoTtalk 一次

# ===== 偵測設定 =====
MODEL_URL = ('https://storage.googleapis.com/mediapipe-models/face_detector/'
             'blaze_face_short_range/float16/latest/blaze_face_short_range.tflite')
MODEL_PATH = Path(__file__).with_name('blaze_face_short_range.tflite')
CAMERA_INDEX = 0       # 有多支攝影機時改成 1、2...
ABSENT_AFTER = 1.0     # 連續幾秒沒看到臉，才判定「離開」(0)
PRESENT_AFTER = 0.5    # 連續幾秒看到臉，才判定「在位子前」(1)
MIN_FACE_RATIO = 0.08  # 臉寬佔畫面寬的最小比例；太小代表遠處路過的人，不算
IS_MAC = sys.platform == 'darwin'
# False = 不顯示攝影機視窗（背景執行，用 Ctrl+C 或關掉命令視窗結束）。
# Mac 預設 False：macOS 的 OpenCV 視窗只能在主執行緒開啟，但 DAI.py 的主執行緒在跑 MQTT，
# 偵測是在背景執行緒，硬開視窗會讓程式當掉。偵測本身不受影響，狀態變化會印在終端機。
SHOW_WINDOW = not IS_MAC
WINDOW_NAME = f'presence - {SEAT_LABEL}'

_present = False    # 目前狀態，由偵測執行緒更新，Dummy_Sensor() 讀取
_camera_ok = False  # 攝影機正常運作中；False 時回報未知（-1）
_started = False


# ===== IoTtalk 會呼叫的函式 =====
def Dummy_Sensor():
    """DAI.py 每 exec_interval 秒呼叫一次，回傳的 (座位編號, 狀態) 會被推到 IoTtalk。"""
    if not _camera_ok:
        return SEAT_ID, -1
    return SEAT_ID, 1 if _present else 0


def Dummy_Control(data: list):
    print('Dummy_Control:', data[0])


def on_register(r):
    """註冊成功後由 DAI.py 呼叫（在背景執行緒裡），在這裡啟動攝影機偵測。"""
    global _started
    print(f'Device name: {r["d_name"]}（{SEAT_LABEL}）')
    if not _started:
        _started = True
        _detect_loop()


# ===== 偵測 =====
def _log(msg):
    print(time.strftime('[%Y-%m-%d %H:%M:%S]'), msg)


def _quit():
    """先回報未知（-1），讓中繼器知道這台電腦離線，然後結束整個程式。"""
    global _present, _camera_ok
    _present = False
    _camera_ok = False
    _log('結束中，通知中繼器這台電腦離線...')
    time.sleep(exec_interval + 0.5)  # 等 DAI.py 下一輪把 -1 推上去（HTTP 或 MQTT 都適用）
    _log('Bye~')
    os._exit(0)


def _detect_loop():
    global _present, _camera_ok

    if not MODEL_PATH.exists():
        _log('下載臉部偵測模型中...')
        urllib.request.urlretrieve(MODEL_URL, MODEL_PATH)

    # 用 bytes 載入模型：mediapipe 開不了含中文字的路徑（例如 D:\研究所資料\...）
    options = vision.FaceDetectorOptions(
        base_options=mp_python.BaseOptions(model_asset_buffer=MODEL_PATH.read_bytes()),
        running_mode=vision.RunningMode.VIDEO,
        min_detection_confidence=0.5,
    )

    # 依作業系統選攝影機驅動：Windows 用 DirectShow（開啟較快）、Mac 用 AVFoundation，其他交給 OpenCV 自動選
    if sys.platform == 'win32':
        backend = cv2.CAP_DSHOW
    elif IS_MAC:
        backend = cv2.CAP_AVFOUNDATION
    else:
        backend = cv2.CAP_ANY
    cap = cv2.VideoCapture(CAMERA_INDEX, backend)
    if not cap.isOpened():
        if IS_MAC:
            _log('無法開啟攝影機：請到「系統設定 → 隱私權與安全性 → 相機」允許「終端機」（或 VS Code）使用相機，'
                 '關掉終端機重開後再執行一次。之後會一直回報未知（-1）。')
        else:
            _log('無法開啟攝影機（是否被其他程式佔用？），之後會一直回報未知（-1）。')
        return

    last_seen = 0.0     # 最後一次看到臉的時間
    first_seen = None   # 這一段連續看到臉的起始時間
    last_ts = -1
    _log('攝影機已啟動，開始偵測。' + ('' if SHOW_WINDOW else '（不顯示視窗，狀態會印在這裡；按 Ctrl+C 結束）'))

    try:
        with vision.FaceDetector.create_from_options(options) as detector:
            while True:
                ok, frame = cap.read()
                if not ok:
                    _log('讀不到攝影機畫面，停止偵測。')
                    break

                now = time.monotonic()
                ts = max(int(now * 1000), last_ts + 1)  # VIDEO 模式的時間戳必須遞增
                last_ts = ts

                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                result = detector.detect_for_video(
                    mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb), ts)
                _camera_ok = True  # 攝影機和偵測都正常，開始回報 1/0

                w = frame.shape[1]
                faces = [d for d in result.detections
                         if d.bounding_box.width / w >= MIN_FACE_RATIO]

                # 防抖動：狀態要持續一段時間才切換
                if faces:
                    last_seen = now
                    if first_seen is None:
                        first_seen = now
                    if not _present and now - first_seen >= PRESENT_AFTER:
                        _present = True
                        _log(f'{SEAT_LABEL} 有人在電腦前 -> 1')
                else:
                    first_seen = None
                    if _present and now - last_seen >= ABSENT_AFTER:
                        _present = False
                        _log(f'{SEAT_LABEL} 人離開了 -> 0')

                if SHOW_WINDOW:
                    for d in faces:
                        b = d.bounding_box
                        cv2.rectangle(frame, (b.origin_x, b.origin_y),
                                      (b.origin_x + b.width, b.origin_y + b.height),
                                      (0, 255, 0), 2)
                    cv2.putText(frame, f'{SEAT_LABEL} ' + ('PRESENT (1)' if _present else 'AWAY (0)'), (10, 30),
                                cv2.FONT_HERSHEY_SIMPLEX, 1,
                                (0, 255, 0) if _present else (0, 0, 255), 2)
                    cv2.imshow(WINDOW_NAME, frame)
                    key = cv2.waitKey(1) & 0xFF
                    closed = cv2.getWindowProperty(WINDOW_NAME, cv2.WND_PROP_VISIBLE) < 1
                    if key == ord('q') or closed:
                        break
                else:
                    time.sleep(0.1)  # 不顯示視窗時降低偵測頻率，省 CPU
    finally:
        cap.release()
        cv2.destroyAllWindows()

    _quit()
