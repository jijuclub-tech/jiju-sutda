# ─────────────────────────────────────────────────────────────────────
# 지주 섯다 게임 서버 — 검수 반영본
# 주석 [수정 ①~⑫] 및 [수정 기타-…] 는 검토 보고서의 항목 번호와 같습니다.
# ─────────────────────────────────────────────────────────────────────
import asyncio
import json
import logging
import os
import random
import secrets
import sqlite3
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from itertools import combinations
from typing import Any, Dict, List, Optional

import websockets

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
WALLET_API = os.environ.get("WALLET_API", "http://127.0.0.1:8770/api/wallet")
WALLET_KEY = os.environ.get("WALLET_API_KEY", "")  # [수정 ④] 지갑 열쇠(설정했을 때만 전송)
WS_HOST = os.environ.get("SUTDA_HOST", "0.0.0.0")
WS_PORT = int(os.environ.get("SUTDA_PORT", "8766"))

BOT_ID = "bot_tazza"
BOT_START_POINTS = 5000.0
BACK_CARD = {"id": "back", "month": 0, "type": "back", "name": "뒷면"}


# ─── 지갑 통신 ───────────────────────────────────────────────────────
class AuthRejected(Exception):
    """[수정 ⑤] 아이디와 비밀값이 맞지 않을 때"""


def _wallet_http(method: str, path: str, payload: Optional[dict] = None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"}
    if WALLET_KEY:
        headers["X-Wallet-Key"] = WALLET_KEY
    req = urllib.request.Request(f"{WALLET_API}{path}", data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=1.5) as res:
        return json.loads(res.read().decode("utf-8"))


# [수정 기타-멈춤] 지갑 호출을 asyncio.to_thread 로 다른 일꾼(스레드)에게 넘김.
#   예전에는 호출할 때마다 서버 전체가 최대 1.5초 멈췄음.
async def wallet_auth(user_id: str, secret: str, nickname: str) -> dict:
    try:
        return await asyncio.to_thread(_wallet_http, "POST", "/auth",
                                       {"user_id": user_id, "secret": secret, "nickname": nickname})
    except urllib.error.HTTPError as e:
        if e.code in (400, 403):
            raise AuthRejected() from e
        raise


async def wallet_ranking(limit: int = 10) -> list:
    try:
        return await asyncio.to_thread(_wallet_http, "GET", f"/ranking/top?limit={int(limit)}")
    except Exception as e:
        logging.error(f"wallet_ranking failed: {e}")
        return []


class WalletBook:
    """Persist each transaction before sending it to the wallet."""

    def __init__(self, path=None):
        self.db = sqlite3.connect(path or os.environ.get("SUTDA_OUTBOX_DB", "sutda_outbox.db"))
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS pending (
                id INTEGER PRIMARY KEY, user_id TEXT NOT NULL, payload TEXT NOT NULL
            )
        """)
        self.db.commit()
        self.lock = asyncio.Lock()

    async def _flush(self, user_id):
        rows = self.db.execute(
            "SELECT id, payload FROM pending WHERE user_id = ? ORDER BY id", (user_id,)
        ).fetchall()
        result = None
        for row_id, payload in rows:
            result = await asyncio.to_thread(_wallet_http, "POST", "/tx", json.loads(payload))
            with self.db:
                self.db.execute("DELETE FROM pending WHERE id = ?", (row_id,))
        return result

    async def balance(self, user_id, secret, nickname):
        async with self.lock:
            await self._flush(user_id)
            return await wallet_auth(user_id, secret, nickname)

    async def tx(self, user_id: str, nickname: str, delta: float, reason: str,
                 win_delta: int = 0, loss_delta: int = 0, current_points: float = 0.0) -> float:
        item = {"user_id": user_id, "nickname": nickname, "game": "sutda", "delta": round(delta, 1),
                "reason": reason, "win_delta": win_delta, "loss_delta": loss_delta, "tx_id": uuid.uuid4().hex}
        async with self.lock:
            with self.db:
                self.db.execute("INSERT INTO pending (user_id, payload) VALUES (?, ?)",
                                (user_id, json.dumps(item)))
            try:
                return float((await self._flush(user_id))["points"])
            except Exception:
                logging.exception("Wallet transaction remains queued (%s)", item["tx_id"])
                return round(max(0.0, current_points + delta), 1)

    async def flush_forever(self, interval: float = 5.0):
        while True:
            await asyncio.sleep(interval)
            users = self.db.execute("SELECT DISTINCT user_id FROM pending").fetchall()
            for (user_id,) in users:
                async with self.lock:
                    try:
                        await self._flush(user_id)
                    except Exception as error:
                        logging.warning("Wallet retry deferred: %s", error)


WALLET = WalletBook()


# ─── 패와 족보 ───────────────────────────────────────────────────────
DECK_TEMPLATE = [
    {"id": "1k", "month": 1, "type": "kwang", "name": "1광(송학)"},
    {"id": "1t", "month": 1, "type": "tti",   "name": "1홍단"},
    {"id": "2y", "month": 2, "type": "yul",   "name": "2열끗(매조)"},
    {"id": "2t", "month": 2, "type": "tti",   "name": "2홍단"},
    {"id": "3k", "month": 3, "type": "kwang", "name": "3광(벚꽃)"},
    {"id": "3t", "month": 3, "type": "tti",   "name": "3홍단"},
    {"id": "4y", "month": 4, "type": "yul",   "name": "4열끗(흑싸리)"},
    {"id": "4t", "month": 4, "type": "tti",   "name": "4초단"},
    {"id": "5y", "month": 5, "type": "yul",   "name": "5열끗(난초)"},
    {"id": "5t", "month": 5, "type": "tti",   "name": "5초단"},
    {"id": "6y", "month": 6, "type": "yul",   "name": "6열끗(모란)"},
    {"id": "6t", "month": 6, "type": "tti",   "name": "6청단"},
    {"id": "7y", "month": 7, "type": "yul",   "name": "7열끗(홍싸리)"},
    {"id": "7t", "month": 7, "type": "tti",   "name": "7초단"},
    {"id": "8k", "month": 8, "type": "kwang", "name": "8광(공산)"},
    {"id": "8y", "month": 8, "type": "yul",   "name": "8열끗(기러기)"},
    {"id": "9y", "month": 9, "type": "yul",   "name": "9열끗(국진)"},
    {"id": "9t", "month": 9, "type": "tti",   "name": "9청단"},
    {"id": "10y", "month": 10, "type": "yul", "name": "10열끗(단풍)"},
    {"id": "10t", "month": 10, "type": "tti", "name": "10청단"},
]


def evaluate_hand(c1: dict, c2: dict) -> dict:
    m1, m2 = sorted([c1["month"], c2["month"]])
    t1, t2 = c1["type"], c2["type"]
    both_kwang = (t1 == "kwang" and t2 == "kwang")
    both_yul = (t1 == "yul" and t2 == "yul")

    if both_kwang:
        if (m1, m2) == (3, 8): return {"rank": 1000, "name": "삼팔광땡", "tier": "god"}
        if (m1, m2) == (1, 8): return {"rank": 950, "name": "일팔광땡", "tier": "god"}
        if (m1, m2) == (1, 3): return {"rank": 940, "name": "일삼광땡", "tier": "god"}

    if m1 == m2:
        names = {10:"장땡",9:"구땡",8:"팔땡",7:"칠땡",6:"육땡",5:"오땡",4:"사땡",3:"삼땡",2:"이땡",1:"삥땡"}
        return {"rank": 800 + m1 * 10, "name": names[m1], "tier": "high"}

    special = {(1,2):(760,"알리"),(1,4):(750,"독사"),(1,9):(740,"구삥"),(1,10):(730,"장삥"),(4,10):(720,"장사"),(4,6):(710,"세륙")}
    if (m1, m2) in special:
        r, n = special[(m1, m2)]
        return {"rank": r, "name": n, "tier": "mid"}

    if (m1, m2) == (4, 7) and both_yul: return {"rank": 101, "name": "암행어사(1끗)", "tier": "special", "special": "amhaeng"}
    # [수정 ①] 땡잡이 = 3광 + 7열끗. 예전 코드는 "둘 다 열끗"을 요구했는데,
    #          이 패 묶음의 3월에는 열끗이 없어서(3광·3홍단뿐) 땡잡이가 절대 나오지 않았음.
    if (m1, m2) == (3, 7):
        by_month = {c1["month"]: c1, c2["month"]: c2}
        if by_month[3]["type"] == "kwang" and by_month[7]["type"] == "yul":
            return {"rank": 100, "name": "땡잡이(0끗)", "tier": "special", "special": "ddaeng_killer"}
    if (m1, m2) == (4, 9):
        return {"rank": 200, "name": "멍텅구리 구사", "tier": "special", "special": "mung_gusa"} if both_yul else {"rank": 150, "name": "구사(재경기)", "tier": "special", "special": "gusa"}

    kkut = (m1 + m2) % 10
    kkut_names = {9:"갑오(9끗)",8:"여덟끗",7:"일곱끗",6:"여섯끗",5:"다섯끗",4:"넉끗",3:"세끗",2:"두끗",1:"한끗",0:"망통(0끗)"}
    return {"rank": 100 + kkut, "name": kkut_names[kkut], "tier": "low"}


def pick_score(ev: dict) -> int:
    # [수정 기타-3장구사] 3장에서 2장을 고를 때 구사(150·200)를 갑오(109)보다 높게 보던 문제.
    #   구사는 "재경기 신호"일 뿐 센 패가 아니므로, 고를 때는 원래 끗수(4+9=13 → 세끗=103)로 비교.
    #   실제 승부 판정(resolve_winner)은 그대로 구사 규칙을 씀.
    if ev.get("special") in ("gusa", "mung_gusa"):
        return 103
    return ev["rank"]


def best_two_from_three(cards: List[dict]) -> tuple:
    best_pair = (0, 1)
    best_ev = evaluate_hand(cards[0], cards[1])
    for i, j in combinations(range(len(cards)), 2):
        ev = evaluate_hand(cards[i], cards[j])
        if pick_score(ev) > pick_score(best_ev):  # [수정 기타-3장구사]
            best_ev = ev
            best_pair = (i, j)
    discard_idx = [k for k in range(len(cards)) if k not in best_pair][0]
    return best_pair, discard_idx, best_ev


def resolve_winner(players_hands: Dict[str, dict]) -> dict:
    active = list(players_hands.items())
    if len(active) == 1:
        return {"type": "win", "winner": active[0][0], "reason": "상대 다이"}
    ranks = [h["rank"] for _, h in active]
    specials = {pid: h.get("special") for pid, h in active}

    if "mung_gusa" in specials.values() and max(ranks) < 940:
        return {"type": "rematch", "reason": "멍텅구리 구사! 판돈 유지 재경기!"}
    if "gusa" in specials.values() and max(ranks) < 800:
        return {"type": "rematch", "reason": "구사(4·9)! 판돈 유지 재경기!"}
    if "amhaeng" in specials.values() and any(h["rank"] in (940, 950) for _, h in active):
        for pid, h in active:
            if h.get("special") == "amhaeng":
                return {"type": "win", "winner": pid, "reason": "암행어사 출두요! 광땡 제압!"}
    if "ddaeng_killer" in specials.values() and any(810 <= h["rank"] <= 900 for _, h in active):
        for pid, h in active:
            if h.get("special") == "ddaeng_killer":
                return {"type": "win", "winner": pid, "reason": "땡잡이 적중! 땡 제압!"}

    top = max(ranks)
    leaders = [pid for pid, h in active if h["rank"] == top]
    # [수정 ⑩] 같은 끗이면 예전엔 목록에서 먼저 나온 사람(대개 먼저 들어온 사람)이 다 가져갔음 → 판돈 유지 재경기
    if len(leaders) > 1:
        return {"type": "rematch", "reason": "동점! 판돈 유지 재경기!"}
    best_pid = leaders[0]
    return {"type": "win", "winner": best_pid, "reason": f"{players_hands[best_pid]['name']} 승리!"}


# ─── 방(게임 진행) ───────────────────────────────────────────────────
@dataclass
class PlayerState:
    pid: str
    user_id: str
    name: str
    points: float = 1000.0
    cards: List[dict] = field(default_factory=list)
    folded: bool = False
    is_bot: bool = False
    ws: Any = None            # [수정 기타-호환] websockets 신판에서 사라지는 형식 이름 대신 Any 사용
    ready: bool = False       # [수정 ⑨] 계정 확인(SET_PROFILE)이 끝난 사람만 게임에 참여
    spectator: bool = False   # [수정 ⑧] 판 도중 들어온 사람은 관전자(이번 판 계산에서 제외)
    round_bet: float = 0.0    # [수정 ⑪] 이번 베팅 라운드에 낸 금액
    total_in: float = 0.0     # [수정 ⑪] 이번 판 전체에 낸 금액(올인 상한 계산용)


class SutdaRoom:
    def __init__(self, ante: float = 1.0):
        self.mode = "2CARD"
        self.ante = ante
        self.pot = 0.0
        self.last_raise = ante
        self.max_bet = 0.0        # [수정 ⑪] 이번 라운드 최고 베팅액
        self.phase = "WAITING"
        self.deck: List[dict] = []
        self.players: Dict[str, PlayerState] = {}
        self.turn_order: List[str] = []
        self.current_turn_idx = 0
        self.actions_in_phase = 0
        self.acted: set = set()   # [수정 ⑪] 마지막 레이즈 이후 행동한 사람
        self.hand_players: Dict[str, PlayerState] = {}  # [수정 ⑦⑪] 이번 판 참가자(중간에 나간 사람 포함) 정산 장부
        # [수정 기타-동시처리] 여러 사람 명령이 섞여 처리되지 않게 하는 자물쇠. main()에서 만듦.
        self.lock: Optional[asyncio.Lock] = None

    # ── 조회용 도우미 ──
    def humans(self) -> List[PlayerState]:
        return [p for p in self.players.values() if not p.is_bot and p.ready]

    def game_running(self) -> bool:
        return self.phase in ("ROUND1", "ROUND2", "SELECT_2")

    def participants(self) -> List[PlayerState]:
        return [self.players[pid] for pid in self.turn_order
                if pid in self.players and not self.players[pid].spectator]

    def active(self) -> List[PlayerState]:
        return [p for p in self.participants() if not p.folded]

    def can_act(self, pid: str) -> bool:
        p = self.players.get(pid)
        return (p is not None and pid in self.turn_order and not p.spectator
                and not p.folded and p.points > 0)

    def current_pid(self) -> Optional[str]:
        if self.phase in ("ROUND1", "ROUND2") and self.turn_order and 0 <= self.current_turn_idx < len(self.turn_order):
            return self.turn_order[self.current_turn_idx]
        return None

    def advance_turn(self) -> bool:
        # [수정 ⑦] 나간 사람·다이한 사람·올인한 사람은 건너뛰고 다음 차례를 찾음
        n = len(self.turn_order)
        for step in range(1, n + 1):
            idx = (self.current_turn_idx + step) % n
            if self.can_act(self.turn_order[idx]):
                self.current_turn_idx = idx
                return True
        return False

    def sync_bot(self):
        # [수정 ⑧] 봇 추가·삭제는 판이 시작될 때만 함(예전엔 판 도중에 봇을 지워 게임이 멈췄음)
        n = len(self.humans())
        if n == 1 and BOT_ID not in self.players:
            self.players[BOT_ID] = PlayerState(pid=BOT_ID, user_id="bot_agwi", name="아귀(AI)",
                                               points=BOT_START_POINTS, is_bot=True, ready=True)
        elif n != 1 and BOT_ID in self.players:
            del self.players[BOT_ID]

    def reset_room(self):
        if BOT_ID in self.players:
            del self.players[BOT_ID]
        self.phase = "WAITING"
        self.pot = 0.0
        self.turn_order = []
        self.hand_players = {}
        self.current_turn_idx = 0

    def add_player(self, player: PlayerState):
        # [수정 ⑧⑨] 접속만 해서는 게임에 넣지 않음. 계정 확인 뒤 set_profile 에서 참여/관전 결정.
        self.players[player.pid] = player

    # ── 베팅 계산 ──
    def bet_plan(self, p: PlayerState):
        # [수정 ⑪] 콜 = "남들이 낸 만큼 맞추는 차액". 레이즈는 콜 차액 + 올리는 금액.
        #   (to_call 이 0 일 때 콜은 예전처럼 삥과 같게 처리)
        to_call = max(0.0, round(self.max_bet - p.round_bet, 1))
        plan = {
            "CALL": to_call if to_call > 0 else self.ante,
            "BBING": to_call + self.ante,
            "DDADANG": 2 * to_call if to_call > 0 else self.last_raise * 2,
            "HALF": to_call + max(self.ante, round((self.pot + to_call) * 0.5, 1)),
            "FULL": to_call + max(self.ante, round(self.pot + to_call, 1)),
        }
        return {k: round(min(v, p.points), 1) for k, v in plan.items()}, to_call

    async def pay(self, p: PlayerState, amount: float, reason: str, count_round: bool = True) -> float:
        actual = round(min(amount, p.points), 1)
        if actual <= 0:
            return 0.0
        if p.is_bot:
            p.points = round(p.points - actual, 1)
        else:
            p.points = await WALLET.tx(p.user_id, p.name, -actual, reason, current_points=p.points)
        if count_round:
            p.round_bet = round(p.round_bet + actual, 1)
        p.total_in = round(p.total_in + actual, 1)
        self.pot = round(self.pot + actual, 1)
        return actual

    # ── 상태 전송 ──
    def serialize_state(self, event_msg: str = "", last_action: dict = None) -> dict:
        p_dict = {}
        for pid, p in self.players.items():
            if not (p.is_bot or p.ready):  # [수정 ⑨] 계정 확인 전인 사람은 표시하지 않음
                continue
            if len(p.cards) == 2:
                hand_info = evaluate_hand(p.cards[0], p.cards[1])
            elif len(p.cards) == 3:
                hand_info = best_two_from_three(p.cards)[2]
            else:
                hand_info = None
            p_dict[pid] = {"pid": p.pid, "name": p.name, "points": p.points, "cards": p.cards,
                           "folded": p.folded, "is_bot": p.is_bot, "hand": hand_info,
                           "spectator": p.spectator, "round_bet": p.round_bet}
        return {
            "type": "STATE_UPDATE", "mode": self.mode, "phase": self.phase,
            "pot": self.pot, "ante": self.ante, "last_raise": self.last_raise, "max_bet": self.max_bet,
            "current_turn": self.current_pid(), "players": p_dict, "message": event_msg, "last_action": last_action
        }

    def view_for(self, viewer: PlayerState, state: dict) -> dict:
        # [수정 ②⑥] 받는 사람별로 상대 패를 가림. 카드뿐 아니라 족보 이름(hand)도 지움.
        #   모든 전송(방송·개인 전송)이 반드시 이 함수를 거치도록 함.
        custom = json.loads(json.dumps(state))
        if state.get("phase") != "SHOWDOWN":
            for pid, pdata in custom["players"].items():
                if pid != viewer.pid:
                    pdata["cards"] = [dict(BACK_CARD) for _ in pdata["cards"]]
                    pdata["hand"] = None
        # [수정 ⑪] 버튼에 표시할 금액을 서버가 계산해 본인에게만 보냄(화면과 실제 금액 일치)
        if self.phase in ("ROUND1", "ROUND2") and viewer.pid in self.turn_order and not viewer.spectator:
            custom["bet_preview"], _ = self.bet_plan(viewer)
        return custom

    async def send_state(self, p: PlayerState, state: dict):
        if p.ws is None or p.is_bot:
            return
        try:
            await p.ws.send(json.dumps(self.view_for(p, state), ensure_ascii=False))
        except Exception:
            pass

    async def broadcast(self, state: dict):
        for p in list(self.players.values()):
            await self.send_state(p, state)

    # ── 판 진행 ──
    def begin_round(self):
        for p in self.participants():
            p.round_bet = 0.0
        self.max_bet = 0.0
        self.last_raise = self.ante
        self.acted = set()
        self.actions_in_phase = 0
        self.current_turn_idx = -1
        if not self.advance_turn():
            self.current_turn_idx = 0

    def round_complete(self) -> bool:
        # [수정 ⑪] "행동 4번이면 끝" 규칙 삭제. 살아 있는 사람이 모두
        #   마지막 레이즈 이후 행동했고 금액을 맞췄으면(또는 올인이면) 라운드 종료.
        act = self.active()
        if len(act) <= 1:
            return True
        for p in act:
            if p.points <= 0:
                continue
            if p.pid not in self.acted or p.round_bet < self.max_bet - 1e-9:
                return False
        return True

    async def start_game(self, keep_pot: bool = False, mode: Optional[str] = None):
        if mode in ("2CARD", "3CARD"):
            self.mode = mode
        if keep_pot:
            # [수정 ⑧] 재경기는 이전 판 참가자끼리만(도중에 들어온 관전자가 공짜로 끼지 않게)
            order = [pid for pid in self.turn_order if pid in self.players]
        else:
            self.sync_bot()
            order = [pid for pid, p in self.players.items() if p.is_bot or p.ready]
        if not self.humans():
            self.reset_room()
            return
        if keep_pot and len(order) < 2:
            if order:
                await self.settle(order[0], "상대 퇴장", "low")
            else:
                await self.refund_all()
            return

        init_cards = 2 if self.mode == "3CARD" else 1
        per_player = 3 if self.mode == "3CARD" else 2
        order = order[: len(DECK_TEMPLATE) // per_player]  # [수정 기타-인원] 패가 모자라 서버가 죽지 않게

        self.deck = [dict(c) for c in DECK_TEMPLATE]
        random.shuffle(self.deck)
        if not keep_pot:
            self.pot = 0.0
            self.hand_players = {pid: self.players[pid] for pid in order}
            for p in self.hand_players.values():
                p.total_in = 0.0

        self.turn_order = order
        random.shuffle(self.turn_order)

        for pid in self.turn_order:
            p = self.players[pid]
            p.spectator = False
            p.folded = False
            p.round_bet = 0.0
            p.cards = [self.deck.pop() for _ in range(init_cards)]
            if not keep_pot:
                if p.points < self.ante:
                    if p.is_bot:
                        # [수정 ⑪] 올인 상한이 생기면서, 봇 잔액이 0이면 판돈이 0이 되어 게임이 무의미해짐 → 봇도 리필
                        p.points = BOT_START_POINTS
                    else:
                        p.points = await WALLET.tx(p.user_id, p.name, 500.0, "무료 리필 충전", current_points=p.points)
                await self.pay(p, self.ante, "기본 판돈", count_round=False)
        for pid, p in self.players.items():
            if pid not in self.turn_order:
                p.spectator = True
                p.cards = []

        self.phase = "ROUND1"
        self.begin_round()
        mode_kr = "전략 3장 섯다" if self.mode == "3CARD" else "정통 2장 섯다"
        await self.broadcast(self.serialize_state(f"[{mode_kr}] 판이 열렸습니다!"))
        await self.continue_play()

    async def continue_play(self):
        # [수정 ⑦⑧] 사람이 나가거나 다이해도 게임이 멈추지 않도록, 매 행동 뒤 "다음에 무엇을 할지"를 한곳에서 판단
        guard = 0
        while self.phase in ("ROUND1", "ROUND2"):
            guard += 1
            if guard > 500:
                logging.error("continue_play: 반복 한도 초과, 중단")
                return
            if len(self.active()) <= 1:
                await self.finish_showdown()
                return
            if self.round_complete():
                if not await self.next_phase():
                    return
                continue
            cur = self.current_pid()
            if cur is None or not self.can_act(cur):
                if not self.advance_turn():
                    if not await self.next_phase():
                        return
                continue
            p = self.players[cur]
            if not p.is_bot:
                return  # 사람 차례 → 버튼 입력을 기다림
            await asyncio.sleep(1.0)
            if self.phase not in ("ROUND1", "ROUND2") or self.current_pid() != cur or cur not in self.players:
                continue
            await self.apply_action(p, self.bot_choice(p))

    async def next_phase(self) -> bool:
        if self.phase == "ROUND1":
            for p in self.active():
                if self.deck:
                    p.cards.append(self.deck.pop())
            self.phase = "ROUND2"
            self.begin_round()
            await asyncio.sleep(0.5)
            msg = "3번째 히든카드 지급! 베팅 후 1장을 버립니다." if self.mode == "3CARD" else "2구 지급! 패를 쪼이고 승부하십시오."
            await self.broadcast(self.serialize_state(msg))
            return True
        if self.phase == "ROUND2":
            await asyncio.sleep(0.4)
            if self.mode == "3CARD":
                self.phase = "SELECT_2"
                for p in self.active():
                    if p.is_bot and len(p.cards) == 3:
                        _, d_idx, _ = best_two_from_three(p.cards)
                        p.cards.pop(d_idx)
                await self.broadcast(self.serialize_state("승부할 2장을 남기고 버릴 패 1장을 터치하세요!"))
                await self.check_select_done()
                return False
            await self.finish_showdown()
            return False
        return False

    def bot_choice(self, bot: PlayerState) -> str:
        if len(bot.cards) == 1:
            choice = random.choice(["HALF", "DDADANG", "BBING"]) if bot.cards[0]["month"] in (3, 8, 1, 10, 9) else random.choice(["CALL", "BBING"])
        elif len(bot.cards) == 2:
            r = evaluate_hand(bot.cards[0], bot.cards[1])["rank"]
            choice = "HALF" if r >= 750 else ("CALL" if r >= 105 else random.choice(["CALL", "DIE"]))
        else:
            r = best_two_from_three(bot.cards)[2]["rank"]
            choice = "FULL" if r >= 800 else ("HALF" if r >= 710 else ("CALL" if r >= 106 else random.choice(["HALF", "CALL", "DIE"])))
        return choice

    async def apply_action(self, p: PlayerState, action: str):
        if action == "DIE":
            p.folded = True
            self.acted.add(p.pid)
            self.advance_turn()
            await self.broadcast(self.serialize_state(f"{p.name} 다이!", {"pid": p.pid, "action": "DIE", "action_kr": "다이"}))
            # [수정 기타-3인] 예전엔 한 명만 다이해도 판 전체가 끝났음 → 남은 사람이 둘 이상이면 계속 진행
            return

        plan, to_call = self.bet_plan(p)
        if action not in plan:
            action = "BBING"
        if action == "CALL" and to_call <= 0:
            action = "BBING"
        paid = await self.pay(p, plan[action], f"섯다 {action}")
        if p.round_bet > self.max_bet + 1e-9:
            self.last_raise = round(p.round_bet - self.max_bet, 1)
            self.max_bet = p.round_bet
            self.acted = {p.pid}  # [수정 ⑪] 누가 올리면 나머지는 다시 대응해야 함
        else:
            self.acted.add(p.pid)
        self.actions_in_phase += 1
        self.advance_turn()

        action_kr = {"BBING": "삥", "CALL": "콜", "DDADANG": "따당", "HALF": "하프", "FULL": "풀"}.get(action, action)
        await self.broadcast(self.serialize_state(f"{p.name} [{action_kr}] (+{paid}p)",
                                                  {"pid": p.pid, "action": action, "action_kr": action_kr}))

    async def handle_action(self, pid: str, action: str):
        if self.phase not in ("ROUND1", "ROUND2"):
            return
        if self.current_pid() != pid or not self.can_act(pid):
            return
        p = self.players[pid]
        if p.is_bot:
            return
        await self.apply_action(p, action)
        await self.continue_play()

    async def handle_discard(self, pid: str, idx: int):
        if self.phase != "SELECT_2":
            return
        p = self.players.get(pid)
        # [수정 ⑧] 관전자·다이한 사람은 고르기 대상이 아님
        if p is None or p.spectator or p.folded or pid not in self.turn_order:
            return
        if len(p.cards) == 3 and 0 <= idx < 3:
            p.cards.pop(idx)
            await self.broadcast(self.serialize_state(f"{p.name} 님이 승부패를 골랐습니다."))
            await self.check_select_done()

    async def check_select_done(self):
        # [수정 ⑧] 예전엔 카드 0장인 관전자 때문에 "모두 2장" 조건이 영원히 안 채워졌음 → 살아 있는 참가자만 확인
        if self.phase == "SELECT_2" and all(len(p.cards) == 2 for p in self.active()):
            await self.finish_showdown()

    async def finish_showdown(self):
        self.phase = "SHOWDOWN"
        alive = {}
        for p in self.active():  # [수정 ⑧] 관전자 제외
            if len(p.cards) == 2:
                alive[p.pid] = evaluate_hand(p.cards[0], p.cards[1])
            elif len(p.cards) == 3:
                alive[p.pid] = best_two_from_three(p.cards)[2]
            else:
                alive[p.pid] = {"rank": 0, "name": "단패", "tier": "low"}
        if not alive:
            await self.refund_all()
            return
        res = resolve_winner(alive)
        if res["type"] == "rematch":
            await self.broadcast(self.serialize_state(res["reason"], {"action": "REMATCH", "reason": res["reason"]}))
            await asyncio.sleep(2.4)
            await self.start_game(keep_pot=True)
            return
        winner_id = res["winner"]
        await self.settle(winner_id, res["reason"], alive.get(winner_id, {}).get("tier", "low"))

    async def settle(self, winner_id: str, reason: str, tier: str):
        # [수정 ⑪] 올인 상한: 승자는 각 사람에게서 "자기가 낸 만큼까지만" 가져감.
        #   예) 2p 낸 사람이 이기면 100p 낸 상대에게서 2p 만 받고, 나머지 98p 는 상대에게 돌려줌.
        #   (셋 이상일 때 초과분은 2등에게 주지 않고 각자에게 환급 — 돈이 새로 생기거나 사라지지는 않음)
        self.phase = "SHOWDOWN"
        w = self.hand_players.get(winner_id) or self.players.get(winner_id)
        cap = w.total_in
        win_amt = 0.0
        for pid, p in self.hand_players.items():
            take = round(min(p.total_in, cap), 1)
            win_amt = round(win_amt + take, 1)
            if pid == winner_id:
                continue
            refund = max(0.0, round(p.total_in - take, 1))
            if p.is_bot:
                p.points = round(p.points + refund, 1)
            else:
                note = f" (초과 베팅 {refund}p 환급)" if refund > 0 else ""
                # [수정 ⑧] 패배 기록은 이번 판 참가자에게만(예전엔 관전자에게도 패배가 기록됨)
                p.points = await WALLET.tx(p.user_id, p.name, refund, f"섯다 패배{note}", loss_delta=1, current_points=p.points)
        if w.is_bot:
            w.points = round(w.points + win_amt, 1)
        else:
            w.points = await WALLET.tx(w.user_id, w.name, win_amt, f"섯다 승리 ({reason})", win_delta=1, current_points=w.points)

        self.pot = 0.0
        for p in self.hand_players.values():
            p.total_in = 0.0
        await self.broadcast(self.serialize_state(
            f"🏆 {w.name} {reason} (+{win_amt}p)",
            {"action": "SHOWDOWN_WIN", "winner": winner_id, "reason": reason, "win_pot": win_amt, "tier": tier}
        ))

    async def refund_all(self):
        for p in self.hand_players.values():
            if p.total_in > 0:
                if p.is_bot:
                    p.points = round(p.points + p.total_in, 1)
                else:
                    p.points = await WALLET.tx(p.user_id, p.name, p.total_in, "섯다 판 무효 환급", current_points=p.points)
                p.total_in = 0.0
        self.pot = 0.0
        self.phase = "SHOWDOWN"

    async def remove_player(self, pid: str):
        # [수정 ⑦] 나간 사람은 "다이"로 처리하고 게임을 이어 감.
        #   예전엔 players 에서만 지우고 차례 목록에 남겨, 그 사람 차례에서 게임이 영원히 멈췄음.
        p = self.players.get(pid)
        if p is None:
            return
        in_hand = self.game_running() and pid in self.turn_order and not p.spectator
        if in_hand and not p.folded:
            p.folded = True
        p.ws = None
        del self.players[pid]
        if in_hand:
            if self.phase in ("ROUND1", "ROUND2"):
                await self.broadcast(self.serialize_state(f"{p.name} 님이 나가서 다이 처리되었습니다."))
                await self.continue_play()
            elif self.phase == "SELECT_2":
                await self.check_select_done()
        if not self.humans():
            self.reset_room()


ROOM = SutdaRoom(ante=1.0)


# ─── 접속 처리 ───────────────────────────────────────────────────────
async def send_json(ws, obj: dict):
    try:
        await ws.send(json.dumps(obj, ensure_ascii=False))
    except Exception:
        pass


async def set_profile(player: PlayerState, data: dict):
    uid = str(data.get("user_id") or "").strip()[:64]
    secret = str(data.get("secret") or "")[:128]
    nick = (str(data.get("nickname") or "지주회원").strip() or "지주회원")[:12]

    if player.ready and uid != player.user_id:
        await send_json(player.ws, {"type": "NOTICE", "message": "접속 중에는 계정을 바꿀 수 없습니다."})
        return
    if not uid or len(secret) < 16:
        await send_json(player.ws, {"type": "AUTH_FAIL", "message": "계정 정보가 올바르지 않습니다."})
        return

    # [수정 ⑤] 아이디만 믿지 않고 비밀값까지 지갑에서 확인
    # [수정 ⑫] 지갑이 꺼져 있으면 1000p 로 시작시키지 않고, 켜질 때까지 3초마다 다시 시도
    rec = None
    while rec is None:
        try:
            rec = await WALLET.balance(uid, secret, nick)
        except AuthRejected:
            await send_json(player.ws, {"type": "AUTH_FAIL", "message": "이 아이디는 다른 기기에서 등록되어 있습니다."})
            return
        except Exception as e:
            logging.error(f"wallet_auth failed ({uid}): {e}")
            await send_json(player.ws, {"type": "NOTICE", "message": "지갑 서버 연결을 기다리는 중입니다… 3초 뒤 다시 시도합니다."})
            await asyncio.sleep(3)
            if player.pid not in ROOM.players:
                return

    async with ROOM.lock:
        if player.pid not in ROOM.players:
            return
        # [수정 ⑤] 같은 아이디로 이미 열려 있는 이전 창은 정리(한 계정이 두 자리에 앉지 못하게)
        for other in list(ROOM.players.values()):
            if other is not player and not other.is_bot and other.ready and other.user_id == uid:
                old_ws = other.ws
                await ROOM.remove_player(other.pid)
                rec["points"] = other.points
                if old_ws is not None:
                    await send_json(old_ws, {"type": "NOTICE", "message": "다른 창에서 같은 계정으로 접속해 이 창은 종료됩니다."})
                    asyncio.create_task(old_ws.close())

        first = not player.ready
        player.user_id, player.name = uid, nick
        player.points = float(rec["points"])
        player.ready = True

        if first and ROOM.game_running():
            player.spectator = True  # [수정 ⑧] 판 도중 입장 → 관전
            await ROOM.broadcast(ROOM.serialize_state(f"'{nick}' 님이 관전 합류했습니다. 다음 판부터 참여합니다."))
        else:
            await ROOM.broadcast(ROOM.serialize_state(f"'{nick}' 님 입장 (보유 {player.points}p)"))
            # [수정 ⑨] 판 시작은 계정 확인이 끝난 뒤에만(예전엔 임시 계정으로 판돈이 먼저 빠졌음)
            if first and ROOM.phase in ("WAITING", "SHOWDOWN"):
                await ROOM.start_game()


async def dispatch(player: PlayerState, data: dict):
    cmd = data.get("cmd")
    if cmd == "SET_PROFILE":
        await set_profile(player, data)
        return
    if cmd == "GET_RANKING":
        await send_json(player.ws, {"type": "RANKING_DATA", "list": await wallet_ranking(10)})
        return
    if not player.ready:
        await send_json(player.ws, {"type": "NOTICE", "message": "계정 확인 중입니다. 잠시만 기다려 주세요."})
        return
    async with ROOM.lock:
        if player.pid not in ROOM.players:
            return
        if cmd == "ACTION":
            await ROOM.handle_action(player.pid, str(data.get("action", "")))
        elif cmd == "DISCARD":
            await ROOM.handle_discard(player.pid, int(data.get("index", -1)))
        elif cmd == "SET_MODE":
            if ROOM.phase in ("SHOWDOWN", "WAITING"):
                await ROOM.start_game(mode=data.get("mode"))
            else:
                # [수정 ②] 예전엔 가림 처리 없이 ws.send 로 바로 보내 상대 패가 노출됐음 → send_state(가림 처리) 사용
                await ROOM.send_state(player, ROOM.serialize_state("판이 끝난 뒤 모드를 바꿀 수 있습니다."))
        elif cmd == "NEXT_GAME" and ROOM.phase in ("SHOWDOWN", "WAITING"):
            await ROOM.start_game()


async def handler(ws):
    # [수정 ⑨] 접속 즉시 지갑에 임시 계정(user_1234)을 만들던 부분 삭제.
    #   pid 는 겹치지 않도록 4자리 숫자 대신 무작위 12자리로.
    pid = "user_" + secrets.token_hex(6)
    player = PlayerState(pid=pid, user_id="", name="지주회원", points=0.0, ws=ws)
    async with ROOM.lock:
        ROOM.add_player(player)
    await send_json(ws, {"type": "WELCOME", "pid": pid})

    try:
        async for raw in ws:
            # [수정 기타-잘못된메시지] 형식이 틀린 메시지 하나로 접속이 끊기지 않게, 메시지 단위로 오류를 잡음
            try:
                data = json.loads(raw)
                if isinstance(data, dict):
                    await dispatch(player, data)
            except websockets.exceptions.ConnectionClosed:
                raise
            except Exception as e:
                logging.warning(f"메시지 처리 오류 무시 ({pid}): {e!r}")
    except websockets.exceptions.ConnectionClosed:
        pass
    finally:
        async with ROOM.lock:
            await ROOM.remove_player(pid)


async def main():
    ROOM.lock = asyncio.Lock()
    flusher = asyncio.create_task(WALLET.flush_forever())  # [수정 ⑫] 밀린 지갑 거래 재전송
    logging.info(f"지주 섯다 통합 서버 시작: ws://{WS_HOST}:{WS_PORT}")
    async with websockets.serve(handler, WS_HOST, WS_PORT):
        await asyncio.Future()
    flusher.cancel()


if __name__ == "__main__":
    asyncio.run(main())
