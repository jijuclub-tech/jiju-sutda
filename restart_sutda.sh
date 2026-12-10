#!/bin/bash
# 지주 섯다 재시작 스크립트
# 1) 지갑 DB 백업 → 2) 기존 서버 종료 → 3) 지갑·게임 서버 다시 켜기
set -e
cd "$(dirname "$0")"

# 백업이 실패하면 기존 프로세스를 계속 실행합니다.
: "${WALLET_API_KEY:?WALLET_API_KEY must be set and exported}"
python3 - <<'BACKUP'
import os
import sqlite3
from datetime import datetime
from pathlib import Path

source = Path(os.environ.get("WALLET_DB", "jiju_wallet.db")).resolve()
if source.exists():
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    backup = source.with_name(f"{source.name}.bak_{stamp}")
    src = sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)
    dst = sqlite3.connect(backup)
    try:
        src.backup(dst)
        if dst.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise RuntimeError("Wallet backup integrity check failed")
    finally:
        dst.close()
        src.close()
    print(f"DB 백업 완료: {backup}")
BACKUP

pkill -f "wallet_api.py" || true
pkill -f "server_sutda.py" || true
sleep 1

nohup python3 wallet_api.py > wallet.log 2>&1 &
sleep 2
nohup python3 server_sutda.py > sutda.log 2>&1 &
sleep 1

echo "--- 실행 중인 프로세스 ---"
pgrep -af "wallet_api.py|server_sutda.py" || echo "실행 안 됨: wallet.log / sutda.log 를 확인하세요"
