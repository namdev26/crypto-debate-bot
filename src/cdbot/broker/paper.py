from cdbot.config import PaperCfg
from cdbot.models import Candle, OrderIntent, Position, Quote


class PaperBroker:
    """Pessimistic paper fills: slippage against us, SL wins ties, TP needs a trade strictly through."""

    def __init__(self, cfg: PaperCfg, initial_balance: float):
        self.cfg = cfg
        self._initial = initial_balance
        self._open: list[Position] = []
        self._realized = 0.0

    async def open(self, intent: OrderIntent, quote: Quote, now_ms: int) -> Position:
        s = self.cfg.slippage
        long = intent.side == "long"
        entry = quote.ask * (1 + s) if long else quote.bid * (1 - s)
        pos = Position(
            id=0, symbol=intent.symbol, side=intent.side, qty=intent.qty, entry_price=entry,
            stop_loss=intent.stop_loss, take_profit=intent.take_profit, opened_at=now_ms,
            expires_at=now_ms + intent.horizon_hours * 3_600_000,
            fees=intent.qty * entry * self.cfg.taker_fee, debate_id=intent.debate_id,
        )
        self._open.append(pos)
        return pos

    def load(self, open_positions: list[Position]) -> None:
        self._open.extend(open_positions)

    def balance(self) -> float:
        return self._initial + self._realized

    def open_positions(self) -> list[Position]:
        return list(self._open)

    def _close(self, pos: Position, price: float, ts: int, reason: str, fee_rate: float) -> None:
        sign = 1 if pos.side == "long" else -1
        pos.fees += pos.qty * price * fee_rate
        pos.exit_price, pos.closed_at, pos.close_reason, pos.status = price, ts, reason, "closed"
        pos.pnl = sign * pos.qty * (price - pos.entry_price) + pos.funding - pos.fees
        self._open.remove(pos)
        self._realized += pos.pnl

    def _exit(self, pos: Position, o: float, hi: float, lo: float) -> tuple[float, str, float] | None:
        """(fill, reason, fee_rate) for a price range [lo, hi] whose first print is `o`, SL checked before TP."""
        s, taker, maker = self.cfg.slippage, self.cfg.taker_fee, self.cfg.maker_fee
        if pos.side == "long":
            if o <= pos.stop_loss:
                return o * (1 - s), "sl", taker
            if lo <= pos.stop_loss:
                return pos.stop_loss * (1 - s), "sl", taker
            if hi > pos.take_profit:
                return pos.take_profit, "tp", maker
        else:
            if o >= pos.stop_loss:
                return o * (1 + s), "sl", taker
            if hi >= pos.stop_loss:
                return pos.stop_loss * (1 + s), "sl", taker
            if lo < pos.take_profit:
                return pos.take_profit, "tp", maker
        return None

    async def on_trade(self, symbol: str, price: float, ts: int) -> list[Position]:
        closed = []
        for pos in [p for p in self._open if p.symbol == symbol and ts >= p.opened_at]:
            # one print is a degenerate candle: past-SL fills at the print itself (= min/max(SL, price) + slip)
            hit = self._exit(pos, price, price, price)
            if hit:
                self._close(pos, hit[0], ts, hit[1], hit[2])
                closed.append(pos)
        return closed

    async def on_funding(self, symbol: str, rate: float, mark: float, ts: int) -> None:
        for pos in self._open:
            if pos.symbol == symbol and pos.opened_at <= ts:
                amt = pos.qty * mark * rate
                pos.funding += -amt if pos.side == "long" else amt

    async def check_time_stops(self, now_ms: int, quotes: dict[str, Quote]) -> list[Position]:
        closed = []
        s = self.cfg.slippage
        for pos in [p for p in self._open if now_ms >= p.expires_at]:
            q = quotes.get(pos.symbol)
            if q is None:  # no price to close at; retry on next check
                continue
            fill = q.bid * (1 - s) if pos.side == "long" else q.ask * (1 + s)
            self._close(pos, fill, now_ms, "time", self.cfg.taker_fee)
            closed.append(pos)
        return closed

    async def reconcile_gap(self, symbol: str, candles_1m: list[Candle]) -> list[Position]:
        closed = []
        s = self.cfg.slippage
        for pos in [p for p in self._open if p.symbol == symbol]:
            for c in candles_1m:
                if c.open_time + 60_000 <= pos.opened_at:
                    continue
                if c.open_time >= pos.expires_at:  # expired inside the gap: time stop at the first print after
                    fill = c.open * (1 - s) if pos.side == "long" else c.open * (1 + s)
                    self._close(pos, fill, pos.expires_at, "time", self.cfg.taker_fee)
                    closed.append(pos)
                    break
                e = pos.entry_price
                if c.open_time < pos.opened_at:
                    # entry minute: its open and TP-side extreme may predate the entry, so only the SL range counts
                    hit = self._exit(pos, e, e, c.low) if pos.side == "long" else self._exit(pos, e, c.high, e)
                else:
                    hit = self._exit(pos, c.open, c.high, c.low)
                if hit:
                    self._close(pos, hit[0], c.close_time, hit[1], hit[2])
                    closed.append(pos)
                    break
        return closed
