"""
模擬電腦（測試 2 對 1 用，不需要攝影機）

手邊只有一台電腦有攝影機時，可以用這支程式假裝是另一台電腦：
    python DAI.py SA_sim 2      ← 模擬電腦 2（PC2）

會隨機在「在位 20～60 秒」和「離開 5～20 秒」之間切換，送出的格式和 SA_presence 一樣：[電腦編號, 狀態]。
編號不要和真的攝影機電腦重複。這只用來測試系統，不能當成實測結果。
結束：直接關掉終端機，或按 Ctrl+C。中繼器約 5 秒後會把這台電腦判定為未知（離線）。
（Ctrl+C 會讓 DAI.py 向 IoTtalk 取消註冊，下次執行後可能要在專案裡重新綁定。）
"""
import random
import sys
import time
import uuid

import env_config  # 帳密從同資料夾的 .env 讀取

# ===== IoTtalk 設定（和 SA_presence.py 相同）=====
ServerURL = 'https://class.iottalk.tw'
MQTT_broker = 'iot.iottalk.tw'
MQTT_port = 1883
MQTT_encryption = False
MQTT_User = env_config.get('MQTT_USER')
MQTT_PW = env_config.get('MQTT_PW')

SEAT_ID = 2  # 預設模擬電腦 2；也可以在執行時指定：python DAI.py SA_sim 3
if len(sys.argv) > 2 and sys.argv[2].isdigit():
    SEAT_ID = int(sys.argv[2])
SEAT_LABEL = f'PC{SEAT_ID}'

PROJECT_KEY = 'bbf46e19699f41f0827929b885dd4521'
device_model = 'Dummy_Device'
IDF_list = ['Dummy_Sensor']
ODF_list = ['Dummy_Control']
device_id = uuid.uuid5(uuid.NAMESPACE_URL, f'smartseat/{PROJECT_KEY}/sim/{SEAT_ID}').hex
device_name = f'Sim{SEAT_LABEL}'  # 在 IoTtalk 上看到的裝置名稱，例如 SimPC2
exec_interval = 1

PRESENT_SECONDS = (20, 60)  # 每次「在位」持續的秒數範圍
AWAY_SECONDS = (5, 20)      # 每次「離開」持續的秒數範圍

_state = -1  # 還沒開始模擬前回報未知


def Dummy_Sensor():
    return SEAT_ID, _state


def Dummy_Control(data: list):
    pass


def _log(msg):
    print(time.strftime('[%Y-%m-%d %H:%M:%S]'), msg)


def on_register(r):
    """註冊成功後開始模擬：在位、離開輪流切換。"""
    global _state
    print(f'Device name: {r["d_name"]}（模擬 {SEAT_LABEL}）')
    _state = 1
    while True:
        low, high = PRESENT_SECONDS if _state == 1 else AWAY_SECONDS
        duration = random.randint(low, high)
        _log(f'{SEAT_LABEL} {"在位" if _state == 1 else "離開"} {duration} 秒')
        time.sleep(duration)
        _state = 0 if _state == 1 else 1
