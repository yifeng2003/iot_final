# SmartSeat：AIoT 座位在席偵測（MediaPipe × IoTtalk × Grafana）

用攝影機和 MediaPipe 臉部偵測判斷「人在不在座位上」，透過 IoTtalk 傳到中繼器統計，再送到 Grafana Cloud 顯示。

## 架構（2 對 1）

```
電腦 1：SA_presence 1 ─Dummy_Sensor [1, 狀態]─┐
                                              ├→ IoTtalk Join → Dummy_Control → SA_relay（中繼器）→ Grafana Cloud
電腦 2：SA_presence 2 ─Dummy_Sensor [2, 狀態]─┘
```

狀態：`1` = 在位、`0` = 離開、`-1` = 未知（攝影機故障、程式結束或斷線）。

## 檔案

| 檔案 | 用途 |
|---|---|
| `Dummy_Device_IoTtalk_v1_py-master/SA_presence.py` | 攝影機端：MediaPipe 偵測人臉，送出 `[電腦編號, 狀態]` |
| `Dummy_Device_IoTtalk_v1_py-master/SA_relay.py` | 中繼器：接收兩台電腦的資料，每秒統計後送到 Grafana Cloud |
| `Dummy_Device_IoTtalk_v1_py-master/SA_sim.py` | 測試用：沒有第二支攝影機時模擬一台電腦 |
| `Dummy_Device_IoTtalk_v1_py-master/SA_grafana.py` | 1 對 1 版本的 Grafana 橋接（2 對 1 時不用執行） |
| `Dummy_Device_IoTtalk_v1_py-master/env_config.py` | 從 `.env` 讀取帳密 |
| `Dummy_Device_IoTtalk_v1_py-master/DAI.py`、`DAN.py`、`csmapi.py` | IoTtalk 官方 Dummy Device 範例（[IoTtalk/Dummy_Device_IoTtalk_v1_py](https://github.com/IoTtalk/Dummy_Device_IoTtalk_v1_py)） |
| `grafana/smartseat_2to1_dashboard.json` | 2 對 1 的 Grafana 儀表板，用 Dashboards → New → Import 匯入 |
| `grafana/presence_dashboard.json` | 1 對 1 的 Grafana 儀表板 |

## 安裝

```
pip install -r requirements.txt
```

在 Python 3.12 測試過。中繼器只需要 `requests` 和 `paho-mqtt`：`pip install requests "paho-mqtt~=2.1.0"`。

## 設定帳密

帳號、密碼和 token 都放在 `.env`，**不會上傳到 GitHub**：

1. 把 `Dummy_Device_IoTtalk_v1_py-master/.env.example` 複製成同資料夾的 `.env`
2. 填入 MQTT 帳密（向組員取得）；執行中繼器的電腦另外填 Grafana Cloud 的三個值

## 執行（在 `Dummy_Device_IoTtalk_v1_py-master` 資料夾裡，先開中繼器）

```
python DAI.py SA_relay          # 中繼器
python DAI.py SA_presence 1     # 電腦 1
python DAI.py SA_presence 2     # 電腦 2（沒有第二支攝影機時改用 python DAI.py SA_sim 2）
```

IoTtalk 專案裡：兩個 `Dummy_Device`（勾 `Dummy_Sensor`）接到同一個 Join，再連到中繼器的 `Dummy_Device`（勾 `Dummy_Control`），
分別綁定 `PresencePC1`、`PresencePC2`（或 `SimPC2`）和 `SmartSeatRelay`。
