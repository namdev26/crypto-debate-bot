from datetime import datetime, timedelta
from decimal import Decimal, ROUND_FLOOR
from zoneinfo import ZoneInfo

from cdbot.config import RiskCfg


def day_floor(peak: float, cfg: RiskCfg) -> float:
    """Lowest day P&L the bot may fall back to; locks in a slice of the peak once profit passes the threshold."""
    if peak < cfg.lock_threshold:
        return cfg.loss_floor
    step = Decimal(str(cfg.lock_step))
    # Decimal(str()) keeps e.g. 0.10 * 30 exactly 3, not 2.9999...
    locked = step * (Decimal(str(cfg.lock_ratio)) * Decimal(str(peak)) / step).to_integral_value(ROUND_FLOOR)
    return float(max(Decimal(str(cfg.lock_threshold)), locked))


def day_bounds(now_ms: int, tz: str) -> tuple[int, int]:
    """Local-midnight to next-local-midnight window containing now_ms, as UTC epoch ms [start, end)."""
    z = ZoneInfo(tz)
    local = datetime.fromtimestamp(now_ms / 1000, z)
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    # wall-clock arithmetic on the local date, so DST days stay midnight-aligned
    end = (start.replace(tzinfo=None) + timedelta(days=1)).replace(tzinfo=z)
    return int(start.timestamp() * 1000), int(end.timestamp() * 1000)


class DayLedger:
    def __init__(self, cfg: RiskCfg, tz: str):
        self.cfg, self.tz = cfg, tz
        self.day_start_ms = 0
        self._day_end_ms = 0  # 0 until first rollover_if_needed/rebuild; first call then opens the day
        self.P = 0.0
        self.peak = 0.0

    def _open_day(self, now_ms: int) -> None:
        self.day_start_ms, self._day_end_ms = day_bounds(now_ms, self.tz)
        self.P = self.peak = 0.0

    def rollover_if_needed(self, now_ms: int) -> bool:
        if now_ms < self._day_end_ms:
            return False
        self._open_day(now_ms)
        return True

    def rebuild(self, db, now_ms: int) -> None:
        self._open_day(now_ms)
        for p in db.closed_positions_between(self.day_start_ms, self._day_end_ms):
            self._add(p.pnl)

    def on_close(self, pnl: float, now_ms: int) -> None:
        self.rollover_if_needed(now_ms)
        self._add(pnl)

    def _add(self, pnl: float) -> None:
        self.P = round(self.P + pnl, 8)  # float noise must not keep a 1.0 peak just under the lock threshold
        self.peak = max(self.peak, self.P)

    @property
    def floor(self) -> float:
        return day_floor(self.peak, self.cfg)

    def budget(self) -> float:
        return max(0.0, (self.P - self.floor) * self.cfg.safety_factor)
