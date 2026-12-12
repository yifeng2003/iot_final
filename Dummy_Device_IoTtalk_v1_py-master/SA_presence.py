"""
用 MediaPipe 臉部偵測判斷「人在不在電腦前」，透過 IoTtalk Dummy_Device 送出 [電腦編號, 狀態]：
    狀態：在位子前 = 1，離開 = 0，未知 = -1（攝影機故障、畫面卡住、還沒啟動或程式結束中）
    → IDF: Dummy_Sensor → IoTtalk → SA_relay（中繼器）→ Grafana Cloud

執行方式（在這個資料夾裡，兩台電腦用不同的編號）：
    python DAI.py SA_presence 1      ← 電腦 1（PC1）
    python DAI.py SA_presence 2      ← 電腦 2（PC2）
不寫編號就是 SEAT_ID 的預設值。

只想看攝影機拍到甚麼、框到哪張臉（預覽模式，不連 IoTtalk；Mac 也會開視窗）：
    python SA_presence.py 2

結束：在攝影機視窗按 q，或直接關掉攝影機視窗（結束前會通知中繼器這台電腦離線）。
Mac：不顯示攝影機視窗（原因見 SHOW_WINDOW），每隔幾秒在終端機印一次偵測細節；按 Ctrl+C 結束。
"""
import os
import sys
import threading
import time
import traceback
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
_args = sys.argv[1:] if __name__ == '__main__' else sys.argv[2:]  # 預覽模式（python SA_presence.py 2）編號在第 1 個參數
if _args and _args[0].isdigit():
    SEAT_ID = int(_args[0])
SEAT_LABEL = f'PC{SEAT_ID}'

device_model = 'CV-endpoint'
IDF_list = ['CV-endpoint-id', 'CV-endpoint-state']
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
STALE_AFTER = 3.0      # 超過幾秒拿不到「新」畫面（攝影機卡住、畫面凍結），就改回報未知（-1），不沿用最後的狀態
STATUS_EVERY = 5.0     # 不顯示視窗時，每幾秒在終端機印一次偵測細節（臉數、臉寬比例、信心、每秒張數）
IS_MAC = sys.platform == 'darwin'
# False = 不顯示攝影機視窗（背景執行，用 Ctrl+C 或關掉命令視窗結束）。
# Mac 預設 False：macOS 的 OpenCV 視窗只能在主執行緒開啟，但 DAI.py 的主執行緒在跑 MQTT，
# 偵測是在背景執行緒，硬開視窗會讓程式當掉。偵測本身不受影響，狀態變化會印在終端機。
SHOW_WINDOW = not IS_MAC
WINDOW_NAME = f'presence - {SEAT_LABEL}'

_present = False    # 目前狀態，由偵測執行緒更新，Dummy_Sensor() 讀取
_camera_ok = False  # 攝影機正常運作中；False 時回報未知（-1）
_last_frame = 0.0   # 最後一次拿到新畫面並偵測完的時間（time.monotonic()）
_stale = False      # 目前是否因為畫面沒更新而回報未知
_started = False


# ===== IoTtalk 會呼叫的函式 =====
def CV_endpoint_id():
    return SEAT_ID

def CV_endpoint_state():
    """DAI.py 每 exec_interval 秒呼叫一次，回傳的 (座位編號, 狀態) 會被推到 IoTtalk。"""
    global _stale
    if not _camera_ok:
        return -1
    # 偵測卡住或畫面凍結時 _present 不會再變，沿用下去就會一直是 1；改回報未知
    stale = time.monotonic() - _last_frame > STALE_AFTER
    if stale != _stale:
        _stale = stale
        _log(f'{SEAT_LABEL} 攝影機畫面超過 {STALE_AFTER:g} 秒沒有更新（卡住或鏡頭被遮住？），改回報未知 -1'
             if stale else f'{SEAT_LABEL} 攝影機畫面恢復更新')
    if stale:
        return -1
    return 1 if _present else 0


def Dummy_Control(data: list):
    print('Dummy_Control:', data[0])


def on_register(r):
    """註冊成功後由 DAI.py 呼叫（在背景執行緒裡），在這裡啟動攝影機偵測。"""
    global _started
    print(f'Device name: {r["d_name"]}（{SEAT_LABEL}）')
    if not _started:
        _started = True
        if _detect_loop(SHOW_WINDOW):
            _quit()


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


def _status_line(detections, w, fps):
    """終端機的偵測細節：目前狀態、偵測到幾張臉、最大的臉佔畫面寬幾 %、信心分數、每秒偵測幾張。"""
    state = '在位 1' if _present else '離開 0'
    if detections:
        big = max(detections, key=lambda d: d.bounding_box.width)
        ratio = big.bounding_box.width / w
        score = big.categories[0].score if big.categories else 0.0
        counted = sum(1 for d in detections if d.bounding_box.width / w >= MIN_FACE_RATIO)
        face = (f'臉 {len(detections)} 張（夠大的 {counted} 張），最大臉寬 {ratio:.0%}'
                f'（門檻 {MIN_FACE_RATIO:.0%}），信心 {score:.2f}')
    else:
        face = '沒偵測到臉'
    return f'{SEAT_LABEL} {state} | {face} | {fps:.1f} 張/秒'


def _detect_loop(show_window):
    """開攝影機持續偵測、更新 _present。
    攝影機開不起來回傳 False（之後一直回報未知）；偵測結束（按 q、關視窗、讀不到畫面、出錯）回傳 True。"""
    global _present, _camera_ok, _last_frame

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
        return False

    last_seen = 0.0     # 最後一次看到臉的時間
    first_seen = None   # 這一段連續看到臉的起始時間
    last_ts = -1
    prev_sig = None     # 上一張畫面的縮圖，用來判斷畫面有沒有更新
    stat_t, stat_n = time.monotonic(), 0  # 終端機偵測細節：上次印的時間、之後偵測了幾張
    _log('攝影機已啟動，開始偵測。' +
         ('' if show_window else f'（不顯示視窗，每 {STATUS_EVERY:g} 秒印一次偵測細節；按 Ctrl+C 結束）'))

    try:
        with vision.FaceDetector.create_from_options(options) as detector:
            while True:
                ok, frame = cap.read()
                if not ok:
                    _log('讀不到攝影機畫面，停止偵測。')
                    break

                # 真的攝影機有雜訊，每張畫面都會有些微差異；跟上一張完全一樣代表畫面凍結，不算新畫面
                sig = frame[::8, ::8].copy()
                fresh = prev_sig is None or sig.shape != prev_sig.shape or not (sig == prev_sig).all()
                prev_sig = sig

                now = time.monotonic()
                ts = max(int(now * 1000), last_ts + 1)  # VIDEO 模式的時間戳必須遞增
                last_ts = ts

                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                result = detector.detect_for_video(
                    mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb), ts)
                if fresh:
                    _last_frame = now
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

                stat_n += 1
                if show_window:
                    # 綠框：夠大、有算進去的臉；黃框：太小（太遠）不算的臉；框上的 % 是臉寬佔畫面寬的比例
                    for d in result.detections:
                        b = d.bounding_box
                        color = (0, 255, 0) if b.width / w >= MIN_FACE_RATIO else (0, 200, 255)
                        cv2.rectangle(frame, (b.origin_x, b.origin_y),
                                      (b.origin_x + b.width, b.origin_y + b.height), color, 2)
                        cv2.putText(frame, f'{b.width / w:.0%}', (b.origin_x, max(b.origin_y - 8, 15)),
                                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, color, 2)
                    cv2.putText(frame, f'{SEAT_LABEL} ' + ('PRESENT (1)' if _present else 'AWAY (0)'), (10, 30),
                                cv2.FONT_HERSHEY_SIMPLEX, 1,
                                (0, 255, 0) if _present else (0, 0, 255), 2)
                    cv2.imshow(WINDOW_NAME, frame)
                    key = cv2.waitKey(1) & 0xFF
                    # Mac 只用 q 結束：視窗屬性在 macOS 上的回傳值和 Windows 不一定相同，避免一開視窗就被判定成已關閉
                    closed = not IS_MAC and cv2.getWindowProperty(WINDOW_NAME, cv2.WND_PROP_VISIBLE) < 1
                    if key == ord('q') or closed:
                        break
                else:
                    if now - stat_t >= STATUS_EVERY:
                        _log(_status_line(result.detections, w, stat_n / (now - stat_t)))
                        stat_t, stat_n = now, 0
                    time.sleep(0.1)  # 不顯示視窗時降低偵測頻率，省 CPU
    except Exception:
        # 沒接住的話偵測執行緒會默默結束，_present 停在最後的值（例如一直是 1）
        _log('偵測發生錯誤，停止偵測：\n' + traceback.format_exc())
    finally:
        cap.release()
        if show_window:
            cv2.destroyAllWindows()
    return True


if __name__ == '__main__':
    # 預覽模式：python SA_presence.py 2 → 只開攝影機視窗看偵測結果，不連 IoTtalk、不送資料。
    # 偵測跑在主執行緒，所以 Mac 也能開視窗。按 q 結束。
    _log(f'預覽模式（{SEAT_LABEL}，不連 IoTtalk）：綠框 = 有算進去的臉，黃框 = 太小不算的臉；按 q 結束。')
    _detect_loop(show_window=True)
