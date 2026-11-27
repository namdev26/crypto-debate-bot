from cdbot.config import TriggerCfg
from cdbot.features import Features, TfFeatures


def should_debate(symbol: str, interval: str, f_now: Features, prev_1h: TfFeatures | None, cfg: TriggerCfg,
                  has_position: bool, debates_today: int, stale: bool) -> str | None:
    if has_position or stale or debates_today >= cfg.max_debates_per_day:
        return None
    if interval == "4h":
        return "4h"
    t = f_now.tf["1h"]
    if t.rsi14 is not None and (t.rsi14 < cfg.rsi_low or t.rsi14 > cfg.rsi_high):
        return f"1h:rsi={t.rsi14:.0f}"
    if t.vol_ratio is not None and t.vol_ratio > cfg.vol_mult:
        return f"1h:volume={t.vol_ratio:.1f}x"
    if prev_1h and None not in (t.ema20, t.ema50, prev_1h.ema20, prev_1h.ema50):
        if (prev_1h.ema20 - prev_1h.ema50) * (t.ema20 - t.ema50) < 0:
            return "1h:ema_cross"
    # price == latest close at candle-close time
    if t.swing_high is not None and f_now.price > t.swing_high:
        return "1h:swing_break_high"
    if t.swing_low is not None and f_now.price < t.swing_low:
        return "1h:swing_break_low"
    return None
