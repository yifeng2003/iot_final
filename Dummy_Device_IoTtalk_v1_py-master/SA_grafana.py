"""
IoTtalk → Grafana Cloud 橋接裝置（取代 Dashboard）

從 IoTtalk 的 ODF「Dummy_Control」收到 1/0，送到 Grafana Cloud（免費版）的 Metrics，
在 Grafana 裡用查詢 `presence` 畫圖。

    SA_presence.py ─Dummy_Sensor→ IoTtalk ─Dummy_Control→ SA_grafana.py → Grafana Cloud

執行方式（在這個資料夾裡，另開一個終端機，和 SA_presence 同時跑）：
    python DAI.py SA_grafana
"""
import queue
import threading
import time

import requests

import env_config  # 帳密從同資料夾的 .env 讀取

# ===== IoTtalk 設定（和 SA_presence.py 相同的伺服器）=====
ServerURL = 'https://class.iottalk.tw'
MQTT_broker = 'iot.iottalk.tw'  # 不用 MQTT 就改成 None
MQTT_port = 1883
MQTT_encryption = False
MQTT_User = env_config.get('MQTT_USER')
MQTT_PW = env_config.get('MQTT_PW')

device_model = 'Dummy_Device'
IDF_list = []                  # 這台只收資料，不送資料
ODF_list = ['Dummy_Control']
device_id = '4ea60f79476a439eb2b8f17d18690e53'  # 固定 ID，重開不用重新綁定
device_name = 'GrafanaBridge'  # 在 IoTtalk 上看到的裝置名稱
exec_interval = 1

# ===== Grafana Cloud 設定：值寫在 .env（不會上傳到 GitHub），這裡只負責讀取 =====
# 到 Grafana Cloud Portal → 你的 stack → Prometheus 卡片的 Details：
#   GRAFANA_URL  ：「Remote Write Endpoint」，例如
#                  https://prometheus-prod-XX-prod-XXXX.grafana.net/api/prom/push
#                  （程式會自動換成送資料用的 /api/v1/push/influx/write）
#   GRAFANA_USER ：同一頁的 Instance ID / Username（一串數字）
#   GRAFANA_TOKEN：有 metrics:write 權限的 Access Policy Token
GRAFANA_URL = env_config.get('GRAFANA_URL')
GRAFANA_USER = env_config.get('GRAFANA_USER')
GRAFANA_TOKEN = env_config.get('GRAFANA_TOKEN')
MEASUREMENT = 'presence'  # 在 Grafana Cloud 的指標名稱就是 presence（欄位叫 value 時不加後綴）

_queue = queue.Queue(maxsize=600)  # 網路慢時先暫存，最多約 10 分鐘的資料
_sender_started = False
_last_ts = 0


def _push_url(url):
    """把 Remote Write Endpoint 等各種貼法，統一換成 Influx 推送網址。"""
    url = url.strip().rstrip('/')
    if url.endswith('/api/prom/push'):
        url = url[:-len('/api/prom/push')]
    if url.endswith('/api/v1/push/influx/write'):
        return url
    if url.endswith('/api/v1/push/influx'):
        return url + '/write'
    return url + '/api/v1/push/influx/write'


def _configured():
    return all(s.strip() for s in (GRAFANA_URL, GRAFANA_USER, GRAFANA_TOKEN))


def _log(msg):
    print(time.strftime('[%Y-%m-%d %H:%M:%S]'), msg)


def _sender():
    """背景執行緒：把收到的資料批次送到 Grafana Cloud，網路慢也不會卡住 IoTtalk 的接收。"""
    url = _push_url(GRAFANA_URL)
    session = requests.Session()
    while True:
        lines = [_queue.get()]
        while len(lines) < 100:
            try:
                lines.append(_queue.get_nowait())
            except queue.Empty:
                break
        try:
            r = session.post(url, data='\n'.join(lines),
                             headers={'Content-Type': 'text/plain'},
                             auth=(GRAFANA_USER.strip(), GRAFANA_TOKEN.strip()), timeout=5)
            last_value = lines[-1].split('value=')[1].split()[0]
            if r.status_code in (200, 204):
                _log(f'已送到 Grafana Cloud: {last_value}' + (f'（共 {len(lines)} 筆）' if len(lines) > 1 else ''))
            else:
                _log(f'Grafana Cloud 拒絕資料 HTTP {r.status_code}: {r.text[:200]}')
                if r.status_code in (401, 403):
                    _log('→ 請檢查 GRAFANA_USER（Instance ID）和 GRAFANA_TOKEN（要有 metrics:write 權限）')
        except requests.RequestException as e:
            _log(f'連不到 Grafana Cloud，這批 {len(lines)} 筆資料略過: {e}')


def Dummy_Control(data: list):
    """IoTtalk 每送來一筆 ODF 資料就呼叫一次，data 是 list，例如 [1]。"""
    if not _configured():
        return
    try:
        value = int(float(data[0]))
    except (TypeError, ValueError, IndexError):
        _log(f'收到無法解析的資料，略過: {data}')
        return
    # 時間戳記（奈秒）至少比上一筆晚 1 ms：Grafana Cloud 以毫秒儲存，同一毫秒兩筆會被拒絕
    global _last_ts
    _last_ts = max(time.time_ns(), _last_ts + 1_000_000)
    try:
        # InfluxDB line protocol
        _queue.put_nowait(f'{MEASUREMENT} value={value} {_last_ts}')
    except queue.Full:
        pass


def on_register(r):
    global _sender_started
    print(f'Device name: {r["d_name"]}')
    if not _configured():
        _log('還沒填 GRAFANA_URL / GRAFANA_USER / GRAFANA_TOKEN，資料不會送到 Grafana Cloud。')
        return
    if not _sender_started:
        _sender_started = True
        threading.Thread(target=_sender, daemon=True).start()
        _log(f'Grafana Cloud 推送網址: {_push_url(GRAFANA_URL)}')
