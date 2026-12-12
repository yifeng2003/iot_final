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
| `grafana/smartseat_2to1_dashboard.json` | 2 對 1 的 Grafana 儀表板（全體總覽＋「使用者」選單＋每位使用者的個人狀況）。第一次用 Dashboards → New → Import 匯入；已經有這個儀表板就到 Edit → Settings → JSON Model 整份貼上後 Save |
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

## Mac 使用者

在「終端機」依序執行（建議 Python 3.12；`python3 --version` 是 3.13 以上且 `pip install` 失敗時，請改裝 3.12）：

```
git clone https://github.com/yifeng2003/iot_final.git
cd iot_final
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cd Dummy_Device_IoTtalk_v1_py-master
cp .env.example .env
open -e .env                     # 填入 MQTT_USER、MQTT_PW 後存檔
python DAI.py SA_presence 2      # 編號不要和別台重複
```

- 第一次執行時 macOS 會詢問是否允許「終端機」使用相機，請按允許。如果出現「無法開啟攝影機」，到「系統設定 → 隱私權與安全性 → 相機」打開「終端機」（或 VS Code），關掉終端機重開後再執行。
- Mac 不會顯示攝影機視窗（macOS 只允許在主執行緒開視窗，而 DAI.py 的主執行緒在跑 MQTT），偵測照常進行，狀態變化會印在終端機，
  另外每 5 秒印一次偵測細節，例如 `PC2 離開 0 | 沒偵測到臉 | 9.8 張/秒`。
- 想看攝影機實際拍到甚麼、框到哪張臉：`python SA_presence.py 2`（預覽模式，只開視窗、不連 IoTtalk；按 q 結束）。
  綠框是有算進去的臉，黃框是太小（太遠）不算的臉，框上的 % 是臉寬佔畫面寬的比例。
- 人離開了還是一直回報 1：看偵測細節。離開時還寫「夠大的 1 張」，代表背景有東西被當成臉（海報、照片、後面的人），
  用預覽模式找出來，移開它或把 `SA_presence.py` 的 `MIN_FACE_RATIO` 調高；
  如果出現「畫面超過 3 秒沒有更新」或「偵測發生錯誤」，把終端機畫面截圖回報。
- 結束：按 Ctrl+C。DAI.py 會向 IoTtalk 取消註冊，下次執行後可能要在專案裡重新綁定。
- 之後每次開新的終端機，都要先 `cd iot_final` 再 `source .venv/bin/activate`。
- `.env` 在 Finder 裡預設看不到（檔名以點開頭），按 ⌘ + Shift + . 可以顯示。

IoTtalk 專案裡：兩個 `Dummy_Device`（勾 `Dummy_Sensor`）接到同一個 Join，再連到中繼器的 `Dummy_Device`（勾 `Dummy_Control`），
分別綁定 `PresencePC1`、`PresencePC2`（或 `SimPC2`）和 `SmartSeatRelay`。
