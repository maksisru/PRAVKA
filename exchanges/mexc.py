# exchanges/mexc.py

import asyncio
import json
import aiohttp
from typing import Dict, Optional, List
from datetime import datetime
from exchanges.base import BaseExchange


class MEXCExchange(BaseExchange):
    """MEXC WebSocket реализация (стабильная версия)"""
    
    WS_URL = "wss://contract.mexc.com/edge"
    REST_URL = "https://contract.mexc.com"
    
    def __init__(self, api_key: str = "", api_secret: str = ""):
        super().__init__("MEXC")
        
        self.api_key = api_key
        self.api_secret = api_secret
        
        # Полный стакан для каждого символа
        self.full_orderbooks: Dict[str, Dict] = {}
        
        # Только лучшие цены для GUI
        self.orderbooks: Dict[str, Dict] = {}
        self.funding_rates: Dict[str, float] = {}
        self._funding_info: Dict[str, Dict] = {}
        self.tickers: Dict[str, Dict] = {}
        
        self.instruments: List[str] = []
        
        # WebSocket
        self.ws = None
        self.ws_running = False
        self._is_listening = False
        self._ping_task = None
        self.session = None
        
        # Подписки
        self.subscribed_symbols: set = set()
        self.listeners: set = set()
        
        # Rate limiting
        self._rate_limit_semaphore = asyncio.Semaphore(5)
    
    # ==========================================================
    # ПРЕОБРАЗОВАНИЕ СИМВОЛОВ
    # ==========================================================
    
    def _normalize_symbol(self, symbol: str) -> str:
        """BTC_USDT -> BTCUSDT"""
        return symbol.upper().replace("_", "")
    
    def _exchange_format_symbol(self, symbol: str) -> str:
        """BTCUSDT -> BTC_USDT"""
        symbol = symbol.upper()
        quote_assets = ["USDT", "USDC", "BUSD", "DAI"]
        for quote in quote_assets:
            if symbol.endswith(quote):
                base = symbol[:-len(quote)]
                return f"{base}_{quote}"
        return symbol
    
    def to_canonical(self, symbol: str) -> str:
        """Приведение к каноническому формату"""
        return self._normalize_symbol(symbol)
    
    def to_local(self, symbol: str) -> str:
        """Приведение к формату биржи"""
        return self._exchange_format_symbol(symbol)
    
    # ==========================================================
    # GUI listeners
    # ==========================================================
    
    def add_listener(self, callback):
        self.listeners.add(callback)
    
    def remove_listener(self, callback):
        self.listeners.discard(callback)
    
    def _notify(self, symbol):
        for callback in list(self.listeners):
            try:
                callback("mexc", symbol)
            except Exception:
                pass
    
    # ==========================================================
    # REST API для funding
    # ==========================================================
    
    async def get_funding_rate_rest(self, symbol: str) -> float:
        try:
            exchange_symbol = self._exchange_format_symbol(symbol)
            url = f"{self.REST_URL}/api/v1/contract/funding_rate/{exchange_symbol}"
            
            async with aiohttp.ClientSession() as session:
                async with session.get(url) as resp:
                    data = await resp.json()
                    if data.get("success"):
                        return float(data.get("data", {}).get("fundingRate", 0.0))
        except Exception:
            pass
        return 0.0
    
    async def get_funding_info_rest(self, symbol: str) -> dict:
        try:
            exchange_symbol = self._exchange_format_symbol(symbol)
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    f"{self.REST_URL}/api/v1/contract/funding_rate/{exchange_symbol}"
                ) as resp:
                    data = await resp.json()
                    if data.get("success"):
                        funding_data = data.get("data", {}) or {}
                        # IMPORTANT: MEXC WS funding payload documents rate/nextSettleTime,
                        # but not collectCycle. Never manufacture 8h here.
                        # The real per-contract cycle comes from REST `collectCycle`.
                        raw_period = funding_data.get("collectCycle")
                        period = int(raw_period) if raw_period not in (None, "", 0) else None
                        return {
                            'period': period,
                            'next_time': funding_data.get("nextSettleTime"),
                            'rate': funding_data.get("fundingRate"),
                        }
        except Exception as exc:
            print(f"⚠️ MEXC funding REST error [{symbol}]: {exc}")
        return {'period': None, 'next_time': None}
    
    # ==========================================================
    # ПОДКЛЮЧЕНИЕ
    # ==========================================================
    
    async def connect(self):
        """Подключение к WebSocket"""
        try:
            if not self.session:
                self.session = aiohttp.ClientSession()
            
            self.ws = await self.session.ws_connect(self.WS_URL)
            self.ws_running = True
            self._is_listening = True
            
            # Запускаем пинг
            self._ping_task = asyncio.create_task(self._ping_loop())
            
            # Запускаем обработчик сообщений
            asyncio.create_task(self._message_handler())
            
            # Восстанавливаем подписки
            for symbol in list(self.subscribed_symbols):
                await self.subscribe(symbol)
            
            print("✅ MEXC WebSocket connected")
            return True
        except Exception as e:
            print(f"❌ MEXC connection error: {e}")
            return False
    
    async def disconnect(self):
        """Отключение от WebSocket"""
        self.ws_running = False
        self._is_listening = False
        
        if self._ping_task:
            self._ping_task.cancel()
            self._ping_task = None
        
        if self.ws:
            try:
                await self.ws.close()
            except Exception:
                pass
            self.ws = None
        
        if self.session:
            try:
                await self.session.close()
            except Exception:
                pass
            self.session = None
        
        print("🔌 MEXC disconnected")
    
    # ==========================================================
    # ПОДПИСКА/ОТПИСКА
    # ==========================================================
    
    async def subscribe(self, symbol: str):
        """Подписка на символ"""
        symbol = self._normalize_symbol(symbol)
        
        if symbol in self.subscribed_symbols:
            return
        
        self.subscribed_symbols.add(symbol)
        
        if self.ws is None:
            return
        
        exchange_symbol = self._exchange_format_symbol(symbol)
        
        try:
            # Подписка на depth
            await self.ws.send_json({
                "method": "sub.depth",
                "param": {"symbol": exchange_symbol}
            })
            
            # Подписка на funding rate
            await self.ws.send_json({
                "method": "sub.funding.rate",
                "param": {"symbol": exchange_symbol}
            })
            
            print(f"📡 MEXC subscribe -> {symbol} ({exchange_symbol})")
        except Exception as e:
            print(f"❌ MEXC subscribe error: {e}")
    
    async def unsubscribe(self, symbol: str):
        """Отписка от символа"""
        symbol = self._normalize_symbol(symbol)
        
        if symbol not in self.subscribed_symbols:
            return
        
        self.subscribed_symbols.remove(symbol)
        
        if self.ws is None:
            return
        
        exchange_symbol = self._exchange_format_symbol(symbol)
        
        try:
            await self.ws.send_json({
                "method": "unsub.depth",
                "param": {"symbol": exchange_symbol}
            })
            
            await self.ws.send_json({
                "method": "unsub.funding.rate",
                "param": {"symbol": exchange_symbol}
            })
            
            print(f"📡 MEXC unsubscribe -> {symbol}")
        except Exception as e:
            print(f"❌ MEXC unsubscribe error: {e}")
    
    # ==========================================================
    # ОБРАБОТЧИКИ
    # ==========================================================
    
    async def _ping_loop(self):
        """Отправка ping для поддержания соединения"""
        while self.ws_running:
            await asyncio.sleep(20)
            if self.ws:
                try:
                    await self.ws.send_json({"method": "ping"})
                except Exception:
                    break
    
    async def _message_handler(self):
        """Обработчик сообщений WebSocket"""
        while self.ws_running and self.ws:
            try:
                msg = await self.ws.receive()
                
                if msg.type == aiohttp.WSMsgType.TEXT:
                    data = json.loads(msg.data)
                    await self._handle_message(data)
                elif msg.type == aiohttp.WSMsgType.CLOSED:
                    print("⚠️ MEXC connection closed, reconnecting...")
                    await self._reconnect()
                    break
                elif msg.type == aiohttp.WSMsgType.ERROR:
                    print("⚠️ MEXC connection error, reconnecting...")
                    await self._reconnect()
                    break
                    
            except Exception as e:
                print(f"⚠️ MEXC receive error: {e}")
                await asyncio.sleep(1)
        
        self._is_listening = False
    
    async def _handle_message(self, data: dict):
        """Обработка входящего сообщения"""
        try:
            # Pong ответ
            if data.get("method") == "pong":
                return
            
            # Успешная подписка
            if data.get("code") == 0 and data.get("msg") == "success":
                return
            
            # Ошибка
            if data.get("code") and data.get("code") != 0:
                return
            
            channel = data.get("channel")
            
            # Обработка глубины стакана
            if channel == "push.depth":
                raw_symbol = data.get("symbol", "")
                symbol = self._normalize_symbol(raw_symbol)
                
                # Инициализируем полный стакан
                if symbol not in self.full_orderbooks:
                    self.full_orderbooks[symbol] = {"bids": {}, "asks": {}}
                
                book = self.full_orderbooks[symbol]
                
                # Применяем дельты для BID
                for bid in data["data"]["bids"]:
                    price = float(bid[0])
                    size = float(bid[1])
                    
                    if size == 0:
                        book["bids"].pop(price, None)
                    else:
                        book["bids"][price] = size
                
                # Применяем дельты для ASK
                for ask in data["data"]["asks"]:
                    price = float(ask[0])
                    size = float(ask[1])
                    
                    if size == 0:
                        book["asks"].pop(price, None)
                    else:
                        book["asks"][price] = size
                
                # Находим лучшие цены
                if book["bids"] and book["asks"]:
                    best_bid = max(book["bids"].keys())
                    best_ask = min(book["asks"].keys())
                    
                    self.orderbooks[symbol] = {
                        "bid": best_bid,
                        "ask": best_ask,
                        "timestamp": data.get("ts", 0)
                    }
                    self._notify(symbol)
                return
            
            # Обработка funding rate
            if channel == "push.funding.rate":
                raw_symbol = data.get("symbol", "")
                symbol = self._normalize_symbol(raw_symbol)
                funding_rate = float(data["data"]["rate"])
                self.funding_rates[symbol] = funding_rate
                
                funding_data = data.get("data", {}) or {}
                next_settle_time = funding_data.get("nextSettleTime")
                # MEXC WS normally sends rate + nextSettleTime, but not
                # collectCycle. NEVER replace a real REST interval with 8h.
                previous = self._funding_info.get(symbol, {})
                raw_period = funding_data.get("collectCycle")
                if raw_period not in (None, "", 0):
                    period = int(raw_period)
                else:
                    period = previous.get("period")

                self._funding_info[symbol] = {
                    'period': period,
                    'next_time': int(next_settle_time)
                    if next_settle_time is not None
                    else previous.get('next_time')
                }
                
                self._notify(symbol)
                return
            
            # Обработка тикера
            if channel == "push.ticker":
                raw_symbol = data.get("symbol", "")
                symbol = self._normalize_symbol(raw_symbol)
                self.tickers[symbol] = data["data"]
                self._notify(symbol)
                return
        
        except Exception as e:
            print(f"MEXC parse error: {e}")
    
    async def _reconnect(self):
        """Переподключение"""
        await asyncio.sleep(2)
        await self.connect()
    
    # ==========================================================
    # ПОЛУЧЕНИЕ ДАННЫХ
    # ==========================================================
    
    def get_orderbook(self, symbol: str) -> Optional[Dict]:
        symbol = self._normalize_symbol(symbol)
        return self.orderbooks.get(symbol)
    
    def get_funding_rate(self, symbol: str) -> Optional[float]:
        symbol = self._normalize_symbol(symbol)
        return self.funding_rates.get(symbol)
    
    def get_funding_info(self, symbol: str) -> Optional[Dict]:
        symbol = self._normalize_symbol(symbol)
        return self._funding_info.get(symbol)
    
    # ==========================================================
    # ТОРГОВЛЯ
    # ==========================================================
    
    async def _rate_limited_request(self, coro):
        async with self._rate_limit_semaphore:
            return await coro()
    
    async def place_order(self, symbol: str, side: str, size: float, order_type: str = 'market') -> Dict:
        if not self.api_key or not self.api_secret:
            raise ValueError("API credentials required for trading")
        
        exchange_symbol = self._exchange_format_symbol(symbol)
        
        if side.lower() in ["buy", "long"]:
            side_api = 1
        else:
            side_api = 2
        
        params = {
            "symbol": exchange_symbol,
            "side": side_api,
            "type": 5 if order_type == "market" else 1,
            "vol": str(size),
            "timestamp": int(datetime.now().timestamp() * 1000)
        }
        
        async def _make_request():
            async with aiohttp.ClientSession() as session:
                headers = {"ApiKey": self.api_key}
                async with session.post(f"{self.REST_URL}/api/v1/private/order/submit", json=params, headers=headers) as resp:
                    if resp.status == 429:
                        raise Exception("429 Rate limit exceeded")
                    return await resp.json()
        
        return await self._rate_limited_request(_make_request)
    
    async def close_position(self, symbol: str) -> Dict:
        if not self.api_key or not self.api_secret:
            raise ValueError("API credentials required for trading")
        
        exchange_symbol = self._exchange_format_symbol(symbol)
        
        params = {
            "symbol": exchange_symbol,
            "timestamp": int(datetime.now().timestamp() * 1000)
        }
        
        async def _make_request():
            async with aiohttp.ClientSession() as session:
                headers = {"ApiKey": self.api_key}
                async with session.post(f"{self.REST_URL}/api/v1/private/position/close_all", json=params, headers=headers) as resp:
                    if resp.status == 429:
                        raise Exception("429 Rate limit exceeded")
                    return await resp.json()
        
        return await self._rate_limited_request(_make_request)
    
    async def get_balance(self) -> Dict:
        if not self.api_key or not self.api_secret:
            return {'error': 'API credentials required'}
        
        params = {"timestamp": int(datetime.now().timestamp() * 1000)}
        
        async def _make_request():
            async with aiohttp.ClientSession() as session:
                headers = {"ApiKey": self.api_key}
                async with session.get(f"{self.REST_URL}/api/v1/private/account/assets", params=params, headers=headers) as resp:
                    if resp.status == 429:
                        raise Exception("429 Rate limit exceeded")
                    return await resp.json()
        
        return await self._rate_limited_request(_make_request)