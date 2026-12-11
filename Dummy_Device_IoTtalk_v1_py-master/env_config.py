"""
讀取同資料夾的 .env（每行 KEY=VALUE），放進環境變數。不需要安裝額外套件。

.env 放帳號、密碼、token 這些不能上傳到 GitHub 的設定；第一次使用時把 .env.example 複製成 .env 再填入。
"""
import os
from pathlib import Path

ENV_PATH = Path(__file__).with_name('.env')


def _load(path=ENV_PATH):
    if not path.exists():
        print(f'[env_config] 找不到 {path.name}：請把 .env.example 複製成 .env，並填入 MQTT 和 Grafana 的帳密。')
        return
    for line in path.read_text(encoding='utf-8-sig').splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, _, value = line.partition('=')
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in '"\'':
            value = value[1:-1]
        os.environ.setdefault(key.strip(), value)


def get(key, default=''):
    return os.environ.get(key, default)


_load()
