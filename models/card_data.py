# models/card_data.py

from dataclasses import dataclass, field
from typing import Optional
from datetime import datetime
from enum import Enum


class CardStatus(Enum):
    WAITING = "Waiting"
    CONFIRM = "Confirm"
    OPENING = "Opening"
    OPENED = "Opened"
    CLOSED = "Closed"
    TRAILING = "Trailing"
    CLOSING = "Closing"
    COOLDOWN = "Cooldown"
    STOPPED = "Stopped"


class CardSide(Enum):
    AUTO = "Auto"
    LONG = "Long"
    SHORT = "Short"


@dataclass
class CardSettings:
    """Персональные настройки карточки"""
    # Вход
    open_spread: float = 0.7
    open_confirm_ticks: int = 3
    
    # Выход
    close_spread: float = 0.2
    close_confirm_ticks: int = 3
    
    # Дополнительно
    trailing_drawdown: float = 0.3
    stop_loss: float = 0.5
    cooldown_seconds: int = 10
    max_hold_seconds: int = 300
    
    # 🔥 ТОРГОВЛЯ: маржа на одну ногу + плечо
    trade_margin_usd: float = 1.0       # ← СВОИ СРЕДСТВА НА ОДНУ НОГУ
    order_size_coin: float = 0.001      # ← legacy, для совместимости со старыми карточками
    leverage: int = 5                   # ← ПЛЕЧО
    max_orders: int = 7


@dataclass
class CardPosition:
    """Данные позиции карточки"""
    entry_spread: float = 0.0
    entry_price_long: float = 0.0
    entry_price_short: float = 0.0
    entry_time: Optional[datetime] = None
    
    max_spread: float = 0.0
    min_spread: float = 0.0
    
    current_spread: float = 0.0
    current_pnl: float = 0.0
    
    open_time: Optional[datetime] = None
    close_time: Optional[datetime] = None
    close_spread: float = 0.0
    profit: float = 0.0
    long_order_id: Optional[str] = None
    short_order_id: Optional[str] = None
    # Actual exchange contract quantities used for closing the two legs.
    long_qty: float = 0.0
    short_qty: float = 0.0
    # Actual exchanges used for the opened legs (Auto can reverse them).
    long_exchange: Optional[str] = None
    short_exchange: Optional[str] = None


@dataclass
class CardData:
    """Полные данные карточки"""
    card_id: str
    symbol: str
    long_exchange: str
    short_exchange: str
    side: CardSide = CardSide.AUTO
    
    settings: CardSettings = field(default_factory=CardSettings)
    position: CardPosition = field(default_factory=CardPosition)
    
    status: CardStatus = CardStatus.WAITING
    is_active: bool = False
    # True only after both hedge legs are confirmed as opened.
    # Kept on CardData because terminal/GUI use it during OPENING/STOP.
    position_open: bool = False
    
    total_trades: int = 0
    winning_trades: int = 0
    losing_trades: int = 0
    total_profit: float = 0.0
    
    spread_history: list = field(default_factory=list)
    history_collecting: bool = False
    history_started_at: Optional[datetime] = None
    
    long_bid: float = 0.0
    long_ask: float = 0.0
    short_bid: float = 0.0
    short_ask: float = 0.0
    current_spread_percent: float = 0.0

    # Funding data for both legs. next_time is Unix timestamp (seconds).
    long_funding_rate: float = 0.0
    long_funding_period: int = 0
    long_funding_next_time: Optional[float] = None
    short_funding_rate: float = 0.0
    short_funding_period: int = 0
    short_funding_next_time: Optional[float] = None

    long_timestamp: float = 0.0
    short_timestamp: float = 0.0
    
    def reset(self):
        self.position = CardPosition()
        self.position_open = False
        self.spread_history = []
        self.current_spread_percent = 0.0
    
    def get_win_rate(self) -> float:
        if self.total_trades == 0:
            return 0.0
        return (self.winning_trades / self.total_trades) * 100