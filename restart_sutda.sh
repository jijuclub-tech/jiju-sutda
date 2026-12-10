#!/bin/bash
# 지주 섯다 재시작 스크립트
# 1) 지갑 DB 백업 → 2) 기존 서버 종료 → 3) 지갑·게임 서버 다시 켜기
set -e
cd "$(dirname "$0")"

# 새 판 서버는 처음 켤 때 DB 에 칸을 덧붙이므로, 만일을 위해 먼저 백업
if [ -f jiju_wallet.db ]; then
  cp jiju_wallet.db "jiju_wallet.db.bak_$(date +%Y%m%d_%H%M%S)"
  echo "DB 백업 완료"
fi

pkill -f "wallet_api.py" || true
pkill -f "server_sutda.py" || true
sleep 1

nohup python3 wallet_api.py > wallet.log 2>&1 &
sleep 2
nohup python3 server_sutda.py > sutda.log 2>&1 &
sleep 1

echo "--- 실행 중인 프로세스 ---"
pgrep -af "wallet_api.py|server_sutda.py" || echo "실행 안 됨: wallet.log / sutda.log 를 확인하세요"
