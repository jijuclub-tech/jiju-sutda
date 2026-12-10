import hashlib
import hmac
import os
import sqlite3
import threading
from typing import Optional

from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
import uvicorn

app = FastAPI(title="지주클럽 공용 게임 포인트 지갑 API")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

DB_PATH = os.environ.get("WALLET_DB", "jiju_wallet.db")
# [수정 ④] 지갑은 게임 서버만 부르므로 기본값을 127.0.0.1(이 컴퓨터 안에서만 접속)로 바꿈.
#          다른 컴퓨터의 게임도 이 지갑을 써야 하면 WALLET_HOST=0.0.0.0 과 WALLET_API_KEY 를 함께 설정할 것.
WALLET_HOST = os.environ.get("WALLET_HOST", "127.0.0.1")
WALLET_PORT = int(os.environ.get("WALLET_PORT", "8770"))
# [수정 ④] 열쇠(API 키)가 설정되어 있으면, 포인트를 바꾸는 요청은 열쇠가 맞아야만 처리함.
API_KEY = os.environ.get("WALLET_API_KEY", "")
_db_lock = threading.Lock()


def _columns(conn, table: str) -> set:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def get_conn():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS wallet (
            user_id TEXT PRIMARY KEY,
            nickname TEXT DEFAULT '지주회원',
            points REAL DEFAULT 1000.0,
            wins INTEGER DEFAULT 0,
            losses INTEGER DEFAULT 0
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS tx_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT,
            game TEXT,
            delta REAL,
            reason TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    # [수정 ⑤] 계정 비밀값(해시) 칸 추가 — 기존 DB 에도 칸만 덧붙이고 기존 자료는 그대로 둠.
    if "secret_hash" not in _columns(conn, "wallet"):
        conn.execute("ALTER TABLE wallet ADD COLUMN secret_hash TEXT")
    # [수정 ⑫] 거래 번호 칸 추가 — 재전송 때 같은 거래가 두 번 반영되지 않게 막는 용도.
    if "tx_id" not in _columns(conn, "tx_log"):
        conn.execute("ALTER TABLE tx_log ADD COLUMN tx_id TEXT")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_tx_log_tx_id ON tx_log(tx_id)")
    conn.commit()
    return conn


CONN = get_conn()


def require_key(key: Optional[str]):
    # [수정 ④] 열쇠가 설정된 경우에만 검사(설정 안 하면 기존처럼 동작, 대신 127.0.0.1 에서만 받음).
    if API_KEY and not hmac.compare_digest((key or "").encode(), API_KEY.encode()):
        raise HTTPException(status_code=401, detail="wallet key required")


def _hash_secret(user_id: str, secret: str) -> str:
    return hashlib.sha256(f"{user_id}\n{secret}".encode("utf-8")).hexdigest()


def _row(user_id: str) -> Optional[dict]:
    r = CONN.execute("SELECT user_id, nickname, points, wins, losses FROM wallet WHERE user_id = ?", (user_id,)).fetchone()
    if not r:
        return None
    return {"user_id": r[0], "nickname": r[1], "points": r[2], "krw": int(r[2] * 10), "wins": r[3], "losses": r[4]}


class TxRequest(BaseModel):
    user_id: str
    nickname: str = "지주회원"
    game: str = "sutda"
    delta: float
    reason: str = ""
    win_delta: int = 0
    loss_delta: int = 0
    tx_id: Optional[str] = None  # [수정 ⑫] 거래 번호(중복 반영 방지)


class AuthRequest(BaseModel):
    # [수정 ⑤] 브라우저가 처음 만든 비밀값으로 "이 아이디의 주인"임을 확인
    user_id: str
    secret: str
    nickname: str = "지주회원"


@app.get("/api/wallet/{user_id}")
def get_balance(user_id: str, nickname: str = "지주회원"):
    with _db_lock:
        row = _row(user_id)
        if not row:
            CONN.execute("INSERT INTO wallet (user_id, nickname, points) VALUES (?, ?, 1000.0)", (user_id, nickname))
            CONN.commit()
            return {"user_id": user_id, "nickname": nickname, "points": 1000.0, "krw": 10000, "wins": 0, "losses": 0}
        return row


@app.post("/api/wallet/auth")
def authenticate(req: AuthRequest, x_wallet_key: Optional[str] = Header(default=None)):
    # [수정 ⑤] 새 엔드포인트.
    #  - 처음 보는 아이디: 1000p 로 만들고 비밀값을 등록
    #  - 비밀값이 아직 없는 기존 아이디: 처음 들어온 기기의 비밀값을 등록(기존 회원 이어받기)
    #  - 비밀값이 있는 아이디: 맞으면 통과, 틀리면 403 거절
    require_key(x_wallet_key)
    uid = req.user_id.strip()
    if not uid or len(uid) > 64 or len(req.secret) < 16:
        raise HTTPException(status_code=400, detail="invalid user_id or secret")
    nick = (req.nickname.strip() or "지주회원")[:12]
    h = _hash_secret(uid, req.secret)
    with _db_lock:
        row = CONN.execute("SELECT secret_hash FROM wallet WHERE user_id = ?", (uid,)).fetchone()
        if row is None:
            CONN.execute("INSERT INTO wallet (user_id, nickname, points, secret_hash) VALUES (?, ?, 1000.0, ?)", (uid, nick, h))
        elif row[0] is None:
            CONN.execute("UPDATE wallet SET secret_hash = ?, nickname = ? WHERE user_id = ?", (h, nick, uid))
        elif not hmac.compare_digest(row[0], h):
            raise HTTPException(status_code=403, detail="secret mismatch")
        else:
            CONN.execute("UPDATE wallet SET nickname = ? WHERE user_id = ?", (nick, uid))
        CONN.commit()
        return _row(uid)


@app.post("/api/wallet/tx")
def apply_transaction(req: TxRequest, x_wallet_key: Optional[str] = Header(default=None)):
    require_key(x_wallet_key)  # [수정 ④]
    with _db_lock:
        # [수정 ⑫] 이미 처리한 거래 번호면 다시 반영하지 않고 현재 잔액만 돌려줌
        if req.tx_id:
            if CONN.execute("SELECT 1 FROM tx_log WHERE tx_id = ?", (req.tx_id,)).fetchone():
                row = _row(req.user_id)
                if row:
                    return row
        if not _row(req.user_id):
            CONN.execute("INSERT INTO wallet (user_id, nickname, points) VALUES (?, ?, 1000.0)", (req.user_id, req.nickname))
        CONN.execute("""
            UPDATE wallet
            SET nickname = ?,
                points = MAX(0, ROUND(points + ?, 1)),
                wins = wins + ?,
                losses = losses + ?
            WHERE user_id = ?
        """, (req.nickname, req.delta, req.win_delta, req.loss_delta, req.user_id))
        CONN.execute("INSERT INTO tx_log (user_id, game, delta, reason, tx_id) VALUES (?, ?, ?, ?, ?)",
                     (req.user_id, req.game, req.delta, req.reason, req.tx_id))
        CONN.commit()
        return _row(req.user_id)


@app.get("/api/wallet/ranking/top")
def get_ranking(limit: int = 10):
    with _db_lock:
        cur = CONN.execute("SELECT nickname, points, wins, losses FROM wallet ORDER BY points DESC LIMIT ?", (limit,))
        return [
            {"rank": i + 1, "nickname": r[0], "points": r[1], "krw": int(r[1] * 10), "wins": r[2], "losses": r[3]}
            for i, r in enumerate(cur.fetchall())
        ]


if __name__ == "__main__":
    uvicorn.run(app, host=WALLET_HOST, port=WALLET_PORT)  # [수정 ④] 0.0.0.0 고정 → 환경변수(기본 127.0.0.1)
