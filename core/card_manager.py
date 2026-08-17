# core/card_manager.py

from typing import Dict, Optional, List
import asyncio
from datetime import datetime
import time

from models.card_data import CardData, CardSettings, CardSide, CardStatus
from strategies.card_strategy import CardStrategy


class CardManager:
    """Менеджер всех карточек арбитража"""
    
    def __init__(self):
        self.cards: Dict[str, CardData] = {}
        self.strategies: Dict[str, CardStrategy] = {}
        self.card_counter = 0
    
    def create_card(
        self,
        symbol: str,
        long_exchange: str,
        short_exchange: str,
        side = "Long",
        settings: Optional[CardSettings] = None
    ) -> CardData:
        
        self.card_counter += 1
        card_id = f"{symbol}_{self.card_counter}"
        
        if isinstance(side, CardSide):
            side_enum = side
        elif isinstance(side, str):
            if side.lower() == "long":
                side_enum = CardSide.LONG
            elif side.lower() == "short":
                side_enum = CardSide.SHORT
            else:
                side_enum = CardSide.AUTO
        else:
            side_enum = CardSide.AUTO
        
        if settings is None:
            settings = CardSettings()
        
        card = CardData(
            card_id=card_id,
            symbol=symbol.upper(),
            long_exchange=long_exchange,
            short_exchange=short_exchange,
            side=side_enum,
            settings=settings,
            status=CardStatus.WAITING,
            is_active=False
        )
        
        strategy = CardStrategy(card)
        
        self.cards[card_id] = card
        self.strategies[card_id] = strategy

        return card
    
    def remove_card(self, card_id: str):
        if card_id in self.cards:
            self.stop_card(card_id)
            del self.cards[card_id]
            del self.strategies[card_id]

    def start_card(self, card_id: str):
        if card_id in self.cards:
            card = self.cards[card_id]
            if card.is_active:
                print(f"ℹ️ Card already started: {card_id}")
                return
            card.is_active = True
            card.status = CardStatus.WAITING

    def stop_card(self, card_id: str):
        if card_id in self.cards:
            card = self.cards[card_id]
            card.is_active = False
            card.status = CardStatus.STOPPED

    def restart_card(self, card_id: str):
        if card_id in self.cards:
            self.stop_card(card_id)
            card = self.cards[card_id]
            card.reset()
            card.status = CardStatus.WAITING
            self.strategies[card_id].reset()
            self.start_card(card_id)

    def update_card_settings(self, card_id: str, **kwargs):
        if card_id in self.cards:
            card = self.cards[card_id]
            settings = card.settings
            
            for key, value in kwargs.items():
                if hasattr(settings, key):
                    setattr(settings, key, value)
            
            print(f"📊 Card settings updated: {card_id}")
            return True
        return False
    
    def get_card(self, card_id: str) -> Optional[CardData]:
        return self.cards.get(card_id)
    
    def get_all_cards(self) -> List[CardData]:
        return list(self.cards.values())
    
    def get_active_cards(self) -> List[CardData]:
        return [c for c in self.cards.values() if c.is_active]
    
    def process_orderbook_update(self, exchange: str, symbol: str, orderbook: Dict):
        for card_id, card in self.cards.items():
            if card.symbol != symbol:
                continue
            
            if card.long_exchange.lower() == exchange.lower():
                card.long_bid = orderbook.get('bid', 0)
                card.long_ask = orderbook.get('ask', 0)
                card.long_timestamp = orderbook.get('timestamp', 0)
            
            if card.short_exchange.lower() == exchange.lower():
                card.short_bid = orderbook.get('bid', 0)
                card.short_ask = orderbook.get('ask', 0)
                card.short_timestamp = orderbook.get('timestamp', 0)
            
            if card.long_ask > 0 and card.short_bid > 0:
                spread_abs = card.short_bid - card.long_ask
                card.current_spread_percent = (spread_abs / card.long_ask) * 100
                
                # ❌ УБРАТЬ СПАМ - закомментировать или удалить:
                # print(f"📊 {card_id} SPREAD: {card.current_spread_percent:.4f}% (abs: {spread_abs:.6f})")
                
                self._process_card_strategy(card_id)
    
    def _process_card_strategy(self, card_id: str):
        if card_id not in self.strategies:
            return
        
        card = self.cards[card_id]
        strategy = self.strategies[card_id]
        
        if not card.is_active:
            return
        
        long_ob = {
            'bid': card.long_bid,
            'ask': card.long_ask,
            'timestamp': card.long_timestamp
        }
        short_ob = {
            'bid': card.short_bid,
            'ask': card.short_ask,
            'timestamp': card.short_timestamp
        }
        
        current_spread = card.current_spread_percent
        
        # ❌ УБРАТЬ СПАМ - закомментировать или удалить:
        # print(f"🔄 Processing {card_id}: status={card.status.value}, spread={current_spread:.4f}%")
        
        if card.status in [CardStatus.WAITING, CardStatus.CONFIRM, CardStatus.COOLDOWN]:
            should_open, reason = strategy.should_open(current_spread, long_ob, short_ob)
            if should_open:
                # ✅ ЭТО ОСТАВИТЬ (важно)
                print(f"   ✅ SHOULD OPEN! {reason}")
                card.status = CardStatus.OPENING
                # Store only the signal snapshot. Do NOT mark position_open/entry_time yet.
                card.position.entry_spread = current_spread
                card.position.entry_price_long = long_ob.get('ask', 0)
                card.position.entry_price_short = short_ob.get('bid', 0)
                card.position.current_spread = current_spread
            # ❌ УБРАТЬ СПАМ:
            # else:
            #     print(f"   ❌ {reason}")
        
        elif card.status == CardStatus.OPENED:
            should_close, reason = strategy.should_close(current_spread, long_ob, short_ob)
            if should_close:
                print(f"   ✅ SHOULD CLOSE! {reason}")
                strategy.close_position(current_spread, reason)
    
    def get_statistics(self) -> Dict:
        stats = {
            'total_cards': len(self.cards),
            'active_cards': len(self.get_active_cards()),
            'status_counts': {},
            'total_trades': 0,
            'total_profit': 0.0,
            'win_rate': 0.0
        }
        
        for card in self.cards.values():
            status = card.status.value
            stats['status_counts'][status] = stats['status_counts'].get(status, 0) + 1
            stats['total_trades'] += card.total_trades
            stats['total_profit'] += card.total_profit
        
        if stats['total_trades'] > 0:
            total_wins = sum(c.winning_trades for c in self.cards.values())
            stats['win_rate'] = (total_wins / stats['total_trades']) * 100
        
        return stats