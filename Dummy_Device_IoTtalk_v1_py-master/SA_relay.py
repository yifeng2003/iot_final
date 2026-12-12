"""
SmartSeat 2 對 1 監督系統：中繼器 DA

兩台電腦各自開攝影機執行 SA_presence，經 IoTtalk 送到這支中繼器，中繼器每秒統計一次再送到 Grafana Cloud：

    電腦 1：SA_presence 1 ─Dummy_Sensor [1, 狀態]─┐
                                                  ├→ IoTtalk Join → Dummy_Control → SA_relay（中繼器）→ Grafana Cloud
    電腦 2：SA_presence 2 ─Dummy_Sensor [2, 狀態]─┘

狀態：1 = 在位、0 = 離開、-1 = 未知（攝影機故障、程式結束）。
超過 OFFLINE_AFTER 秒沒收到某台電腦的資料，也視為未知（離線）。

送到 Grafana Cloud 的指標（seat 標籤是 PC1、PC2）：
    presence{seat="PC1"}     在位 1 / 離開 0（只送線上的電腦，計算在位率和在位時間用）
    seat_state{seat="PC1"}   1 / 0 / -1（含未知，給時間軸用）
    seat_state_duration{seat="PC1"}   目前的狀態已經持續幾秒（中繼器重開後從 0 算起）
    space_online / space_occupied / space_away / space_unknown / space_total   台數
    space_rate               即時在席率 = 在位電腦 ÷ 線上電腦 × 100
    space_coverage           監測覆蓋率 = 線上電腦 ÷ 全部電腦 × 100

執行方式（在這個資料夾裡）：
    python DAI.py SA_relay
"""
import threading
import time
import uuid

import requests

import env_config  # 帳密和 token 從同資料夾的 .env 讀取

# ===== IoTtalk 設定 =====
ServerURL = 'https://class.iottalk.tw'
MQTT_broker = 'iot.iottalk.tw'  # 不用 MQTT 就改成 None
MQTT_port = 1883
MQTT_encryption = False
MQTT_User = env_config.get('MQTT_USER')
MQTT_PW = env_config.get('MQTT_PW')

PROJECT_KEY = 'bbf46e19699f41f0827929b885dd4521'  # 用來產生本專題專屬的裝置 ID，避免和別組撞號
device_model = 'CV-relay'
IDF_list = []                  # 中繼器只收資料
ODF_list = ['CV-relay-merged']   # 兩台電腦的 Dummy_Sensor 都接到這裡
device_id = uuid.uuid5(uuid.NAMESPACE_URL, f'smartseat/{PROJECT_KEY}/relay').hex
device_name = 'SmartSeatRelay'
exec_interval = 1

# ===== 電腦設定 =====
SEATS = [1, 2]        # 要監測的電腦編號（還沒連上的會顯示未知）；之後要擴充成更多台，在這裡加編號即可
OFFLINE_AFTER = 5.0   # 幾秒沒收到某台電腦的資料，就視為未知（離線）
REPORT_EVERY = 30     # 每幾秒在終端機印一次總表（狀態有變化時也會印）

# ===== Grafana Cloud 設定：值寫在 .env（不會上傳到 GitHub），這裡只負責讀取 =====
GRAFANA_URL = env_config.get('GRAFANA_URL')
GRAFANA_USER = env_config.get('GRAFANA_USER')
GRAFANA_TOKEN = env_config.get('GRAFANA_TOKEN')

STATUS_TEXT = {1: '在位', 0: '離開', -1: '未知'}

_lock = threading.Lock()
_seats = {}        # 電腦編號 -> {'status': 最後回報的狀態, 'last': 最後收到資料的時間, 'shown': 目前判定的狀態,
#                              'since': 進入目前判定狀態的時間}
_started = False


def seat_label(n):
    return f'PC{n}'


def _log(msg):
    print(time.strftime('[%Y-%m-%d %H:%M:%S]'), msg)


# ===== 收資料 =====
def _parse(data):
    """把 IoTtalk 送來的資料解析成 (電腦編號, 狀態)。舊版只送一個值時，當作電腦 1。"""
    vals = list(data)
    if len(vals) == 1 and isinstance(vals[0], (list, tuple)):  # 有時會多包一層
        vals = list(vals[0])
    if len(vals) >= 2:
        seat, status = int(float(vals[0])), int(float(vals[1]))
    elif len(vals) == 1:
        seat, status = 1, int(float(vals[0]))
    else:
        raise ValueError('沒有資料')
    if seat < 1 or status not in STATUS_TEXT:
        raise ValueError(f'不合理的值: {data}')
    return seat, status


def CV_relay_merged(data: list):
    """IoTtalk 每轉來一筆資料就呼叫一次（兩台電腦送的都會到這裡）。"""
    try:
        seat, status = _parse(data)
    except (TypeError, ValueError):
        _log(f'收到無法解析的資料，略過: {data}')
        return
    with _lock:
        s = _seats.setdefault(seat, {'status': None, 'last': None, 'shown': None, 'since': None})
        s['status'] = status
        s['last'] = time.monotonic()


# ===== 統計 =====
def _snapshot(now):
    """回傳 ({電腦: 判定狀態}, {電腦: 目前狀態已持續秒數}, [(電腦, 舊狀態, 新狀態), ...])。
    太久沒資料的電腦判定為未知。"""
    changes = []
    with _lock:
        for n in SEATS:
            _seats.setdefault(n, {'status': None, 'last': None, 'shown': None, 'since': None})
        rows, held = {}, {}
        for n, s in sorted(_seats.items()):
            fresh = s['last'] is not None and now - s['last'] <= OFFLINE_AFTER
            state = s['status'] if fresh and s['status'] is not None else -1
            if state != s['shown']:  # 第一次統計時 shown 是 None，一定會進來，since 也就有值
                changes.append((n, s['shown'], state))
                s['shown'] = state
                s['since'] = now
            rows[n] = state
            held[n] = now - s['since']
    return rows, held, changes


def _summary(rows):
    total = len(rows)
    online = sum(1 for v in rows.values() if v != -1)
    occupied = sum(1 for v in rows.values() if v == 1)
    return {
        'total': total,
        'online': online,
        'occupied': occupied,
        'away': sum(1 for v in rows.values() if v == 0),
        'unknown': total - online,
        'rate': occupied / online * 100 if online else None,      # 沒有線上電腦時不計算
        'coverage': online / total * 100 if total else None,
    }


def _lines(rows, held, sm, ts):
    """組成 InfluxDB line protocol（Grafana Cloud 會轉成 Prometheus 指標）。"""
    out = []
    for n, state in rows.items():
        tag = f'seat={seat_label(n)}'
        out.append(f'seat_state,{tag} value={state} {ts}')
        out.append(f'seat_state_duration,{tag} value={held[n]:.0f} {ts}')
        if state != -1:
            out.append(f'presence,{tag} value={state} {ts}')
    fields = [f'{k}={sm[k]}i' if isinstance(sm[k], int) else f'{k}={sm[k]:.2f}'
              for k in ('total', 'online', 'occupied', 'away', 'unknown', 'rate', 'coverage')
              if sm[k] is not None]
    out.append(f'space {",".join(fields)} {ts}')
    return out


def _report(rows, sm):
    rate = f'{sm["rate"]:.0f}%' if sm['rate'] is not None else '—'
    pcs = '  '.join(f'{seat_label(n)} {STATUS_TEXT[v]}' for n, v in rows.items())
    _log(f'在位 {sm["occupied"]}／線上 {sm["online"]}／共 {sm["total"]} 台（在席率 {rate}）｜{pcs}')


# ===== 送到 Grafana Cloud =====
def _push_url(url):
    url = url.strip().rstrip('/')
    if url.endswith('/api/prom/push'):
        url = url[:-len('/api/prom/push')]
    if url.endswith('/api/v1/push/influx/write'):
        return url
    if url.endswith('/api/v1/push/influx'):
        return url + '/write'
    return url + '/api/v1/push/influx/write'


def _grafana_conf():
    return GRAFANA_URL.strip(), GRAFANA_USER.strip(), GRAFANA_TOKEN.strip()


def _relay_loop():
    url, user, token = _grafana_conf()
    send = bool(url and user and token)
    if send:
        url = _push_url(url)
        _log(f'Grafana Cloud 推送網址: {url}')
    else:
        _log('.env 裡沒有 GRAFANA_URL / GRAFANA_USER / GRAFANA_TOKEN，只在終端機顯示統計。')

    session = requests.Session()
    last_ts, last_report, last_err, sent_ok = 0, 0.0, 0.0, False
    while True:
        tick = time.monotonic()
        rows, held, changes = _snapshot(tick)
        for n, old, new in changes:
            if old is None:
                _log(f'{seat_label(n)} 加入：{STATUS_TEXT[new]}')
            else:
                _log(f'{seat_label(n)}：{STATUS_TEXT[old]} → {STATUS_TEXT[new]}')
        sm = _summary(rows)
        if changes or tick - last_report >= REPORT_EVERY:
            _report(rows, sm)
            last_report = tick

        if send and rows:
            last_ts = max(time.time_ns(), last_ts + 1_000_000)
            try:
                r = session.post(url, data='\n'.join(_lines(rows, held, sm, last_ts)),
                                 headers={'Content-Type': 'text/plain'}, auth=(user, token), timeout=5)
                if r.status_code in (200, 204):
                    if not sent_ok:
                        _log('已開始每秒送出統計到 Grafana Cloud。')
                        sent_ok = True
                elif tick - last_err >= 30:
                    _log(f'Grafana Cloud 拒絕資料 HTTP {r.status_code}: {r.text[:200]}')
                    last_err = tick
            except requests.RequestException as e:
                if tick - last_err >= 30:
                    _log(f'連不到 Grafana Cloud: {e}')
                    last_err = tick

        time.sleep(max(0.0, 1.0 - (time.monotonic() - tick)))


def on_register(r):
    """註冊成功後由 DAI.py 呼叫（在背景執行緒裡），在這裡開始每秒統計和轉送。"""
    global _started
    print(f'Device name: {r["d_name"]}（中繼器）')
    if not _started:
        _started = True
        _relay_loop()
