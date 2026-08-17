# strategies/card_strategy.py

from typing import Dict, Tuple
from datetime import datetime
import time

from strategies.base import BaseStrategy
from models.card_data import CardData, CardStatus, CardSide


class CardStrategy(BaseStrategy):
    """Стратегия для одной карточки арбитража с торговлей"""
    
    def __init__(self, card_data: CardData):
        super().__init__(card_data)
        self.card = card_data
        self.tick_count = 0
        self._open_attempted = False
    
    def should_open(self, current_spread: float, long_ob: Dict, short_ob: Dict) -> Tuple[bool, str]:
        """Проверка входа по ЕДИНОМУ signed spread.

        Auto: торгуем обе стороны: +open и -open.
        Long/Short оставлены для ручного принудительного направления.
        """
        if not self.card.is_active:
            return False, "Card not active"
        if self.card.status == CardStatus.COOLDOWN:
            if self.position.close_time:
                cooldown_end = self.position.close_time.timestamp() + float(self.settings.cooldown_seconds)
                if time.time() < cooldown_end:
                    return False, f"Cooldown: {int(cooldown_end - time.time())}s left"
            self.card.status = CardStatus.WAITING
        if self.card.status not in [CardStatus.WAITING, CardStatus.CONFIRM]:
            return False, f"Wrong status: {self.card.status.value}"

        now_ms = time.time() * 1000
        long_age = now_ms - long_ob.get('timestamp', 0)
        short_age = now_ms - short_ob.get('timestamp', 0)
        if long_age > 2000 or short_age > 2000:
            return False, f"Stale data: L={long_age:.0f}ms, S={short_age:.0f}ms"
        if not self._check_liquidity(long_ob, short_ob):
            return False, "Low liquidity"

        threshold = abs(float(self.settings.open_spread))
        side = getattr(self.card, 'side', CardSide.AUTO)
        if side == CardSide.AUTO:
            condition = lambda s, t: abs(s) >= t
            label = f"|spread| {abs(current_spread):.3f}% >= {threshold:.3f}%"
        elif side == CardSide.LONG:
            condition = lambda s, t: s >= t
            label = f"LONG spread {current_spread:.3f}% >= {threshold:.3f}%"
        else:
            condition = lambda s, t: s <= -t
            label = f"SHORT spread {current_spread:.3f}% <= -{threshold:.3f}%"

        if self.get_confirmation(current_spread, threshold, self.settings.open_confirm_ticks, condition):
            return True, f"Open confirmed ({label})"
        return False, "Waiting for confirmation"

    def should_close(self, current_spread: float, long_ob: Dict, short_ob: Dict) -> Tuple[bool, str]:
        """Выход: для Auto закрываем при |spread| <= Close Spread."""
        if not self.position.entry_time:
            return False, "No position"

        self.position.current_spread = current_spread
        self.position.max_spread = max(self.position.max_spread, current_spread)
        self.position.min_spread = min(self.position.min_spread, current_spread)

        threshold = abs(float(self.settings.close_spread))
        side = getattr(self.card, 'side', CardSide.AUTO)
        if side == CardSide.AUTO:
            condition = lambda s, t: abs(s) <= t
        elif side == CardSide.LONG:
            condition = lambda s, t: s <= t
        else:
            condition = lambda s, t: s >= -t

        if self.get_confirmation(current_spread, threshold, self.settings.close_confirm_ticks, condition):
            return True, f"Close spread: {current_spread:.3f}%"

        if self.settings.stop_loss > 0 and self.position.entry_spread != 0:
            if side == CardSide.AUTO:
                loss = (abs(self.position.entry_spread) - abs(current_spread)) / abs(self.position.entry_spread)
            elif side == CardSide.LONG:
                loss = (self.position.entry_spread - current_spread) / abs(self.position.entry_spread)
            else:
                loss = (current_spread - self.position.entry_spread) / abs(self.position.entry_spread)
            if loss * 100 >= self.settings.stop_loss:
                return True, f"Stop loss: {loss*100:.1f}%"

        if self.position.open_time:
            hold_time = (datetime.now() - self.position.open_time).total_seconds()
            if hold_time >= self.settings.max_hold_seconds:
                return True, f"Max hold: {hold_time:.0f}s"
        return False, "Holding"

    def _check_liquidity(self, long_ob: Dict, short_ob: Dict) -> bool:
        """Проверка ликвидности"""
        min_size = float(getattr(self.settings, "trade_margin_usd", 1.0)) * int(self.settings.leverage) / 2.0
        
        # Проверяем объем в стаканах
        long_bid = long_ob.get('bid', 0)
        long_ask = long_ob.get('ask', 0)
        short_bid = short_ob.get('bid', 0)
        short_ask = short_ob.get('ask', 0)
        
        # Базовая проверка - цены должны быть > 0
        return long_bid > 0 and long_ask > 0 and short_bid > 0 and short_ask > 0
    
    def open_position(self, spread: float, long_ob: Dict, short_ob: Dict):
        """Открытие позиции"""
        self.position.entry_spread = spread
        self.position.entry_price_long = long_ob.get('ask', 0)
        self.position.entry_price_short = short_ob.get('bid', 0)
        self.position.entry_time = datetime.now()
        self.position.open_time = datetime.now()
        self.position.max_spread = spread
        self.position.min_spread = spread
        self.position.current_spread = spread
        
        self.card.status = CardStatus.OPENED
        self.card.position_open = True
        self._open_attempted = False
        
        print(f"🔓 POSITION OPENED: {self.card.symbol}")
        print(f"   Side: {self.card.side.value}")
        print(f"   Entry Spread: {spread:.4f}%")
        print(f"   Long: {self.position.entry_price_long:.6f}")
        print(f"   Short: {self.position.entry_price_short:.6f}")
        print(f"   Margin/leg: ${getattr(self.settings, 'trade_margin_usd', 1.0):.2f} | Leverage: {self.settings.leverage}x | Position/leg: ${getattr(self.settings, 'trade_margin_usd', 1.0)*self.settings.leverage:.2f}")
    
    def close_position(self, spread: float, reason: str):
        """Закрытие позиции"""
        self.position.close_time = datetime.now()
        self.position.close_spread = spread
        
        # Расчет PnL
        if getattr(self.card, 'side', CardSide.AUTO) == CardSide.AUTO:
            # For both directions profit is the compression of |spread|.
            self.position.profit = abs(self.position.entry_spread) - abs(spread)
        elif self.card.side == CardSide.LONG:
            self.position.profit = spread - self.position.entry_spread
        else:
            self.position.profit = self.position.entry_spread - spread
        
        self.position.current_pnl = self.position.profit
        
        # Обновляем статистику
        self.card.total_trades += 1
        if self.position.profit > 0:
            self.card.winning_trades += 1
        else:
            self.card.losing_trades += 1
        self.card.total_profit += self.position.profit
        
        # CLOSING means the trading layer still has to send and verify the
        # real reduce-only orders. Do not mark the position flat here.
        self.card.status = CardStatus.CLOSING
        
        print(f"🔒 CLOSE REQUESTED: {self.card.symbol}")
        print(f"   Reason: {reason}")
        print(f"   Close Spread: {spread:.4f}%")
        print(f"   Profit: {self.position.profit:.4f}%")
        
        self.position.close_time = datetime.now()