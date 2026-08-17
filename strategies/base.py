from abc import ABC, abstractmethod
from typing import Dict, Optional, Tuple
from models.card_data import CardData, CardStatus, CardPosition


class BaseStrategy(ABC):
    """Базовый класс стратегии карточки"""
    
    def __init__(self, card_data: CardData):
        self.card = card_data
        self.settings = card_data.settings
        self.position = card_data.position
        
        # История спредов для подтверждений
        self.spread_history: list = []
    
    @abstractmethod
    def should_open(self, current_spread: float, long_ob: Dict, short_ob: Dict) -> Tuple[bool, str]:
        """Проверка условия входа"""
        pass
    
    @abstractmethod
    def should_close(self, current_spread: float, long_ob: Dict, short_ob: Dict) -> Tuple[bool, str]:
        """Проверка условия выхода"""
        pass
    
    def update_spread_history(self, spread: float):
        """Обновление истории спредов"""
        self.spread_history.append(spread)
        # Оставляем только нужное количество
        max_history = max(self.settings.open_confirm_ticks, self.settings.close_confirm_ticks) + 3
        if len(self.spread_history) > max_history:
            self.spread_history.pop(0)
    
    def get_confirmation(self, spread: float, threshold: float, ticks: int, condition) -> bool:
        """Проверка подтверждения"""
        self.update_spread_history(spread)
        
        if len(self.spread_history) < ticks:
            return False
        
        recent = self.spread_history[-ticks:]
        return all(condition(s, threshold) for s in recent)
    
    def reset(self):
        """Сброс стратегии"""
        self.spread_history = []
        self.card.reset()