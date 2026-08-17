from abc import ABC, abstractmethod
from typing import Dict, Optional, Callable
import asyncio


class BaseExchange(ABC):
    """Базовый класс для бирж"""
    
    def __init__(self, name: str):
        self.name = name
        self.orderbooks: Dict[str, Dict] = {}
        self.listeners: list[Callable] = []
        self._running = False
        self._symbols: set = set()
    
    @abstractmethod
    async def connect(self):
        """Подключение к бирже"""
        pass
    
    @abstractmethod
    async def disconnect(self):
        """Отключение от биржи"""
        pass
    
    @abstractmethod
    async def subscribe(self, symbol: str):
        """Подписка на символ"""
        pass
    
    @abstractmethod
    async def unsubscribe(self, symbol: str):
        """Отписка от символа"""
        pass
    
    def add_listener(self, callback: Callable):
        """Добавление слушателя обновлений"""
        if callback not in self.listeners:
            self.listeners.append(callback)
    
    def remove_listener(self, callback: Callable):
        """Удаление слушателя"""
        if callback in self.listeners:
            self.listeners.remove(callback)
    
    def _notify_listeners(self, symbol: str):
        """Уведомление слушателей об обновлении"""
        for listener in self.listeners:
            try:
                listener(self.name, symbol)
            except Exception as e:
                import logging; logging.getLogger(__name__).debug("Error in listener: %s", e)
    
    def get_orderbook(self, symbol: str) -> Optional[Dict]:
        """Получение стакана"""
        return self.orderbooks.get(symbol)