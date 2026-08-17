# exchanges/bybit.py

import asyncio
import json
import aiohttp
from typing import Dict, Optional, List
from datetime import datetime
import websockets

from exchanges.base import BaseExchange


class BybitExchange(BaseExchange):
    """Bybit WebSocket реализация"""
    
    def __init__(self, api_key: str = "", api_secret: str = ""):
        super().__init__("Bybit")
        
        self.api_key = api_key
        self.api_secret = api_secret
        
        self.ws_url = "wss://stream.bybit.com/v5/public/linear"
        self.rest_url = "https://api.bybit.com"
        
        self.orderbooks: Dict[str, Dict] = {}
        self.funding_rates: Dict[str, float] = {}
        self._funding_info: Dict[str, Dict] = {}
        self.tickers: Dict[str, Dict] = {}
        
        self.ws = None
        self.ws_running = False
        self._is_listening = False
        self._ping_task = None
        self.session = None
        
        self.subscribed_symbols: set = set()
        self.listeners: set = set()
        
        self._rate_limit_semaphore = asyncio.Semaphore(5)
    
    def _normalize_symbol(self, symbol: str) -> str:
        return symbol.upper().replace("_", "")
    
    def _exchange_format_symbol(self, symbol: str) -> str:
        return symbol.upper().replace("_", "")
    
    def add_listener(self, callback):
        self.listeners.add(callback)
    
    def remove_listener(self, callback):
        self.listeners.discard(callback)
    
    def _notify(self, symbol: str):
        for callback in list(self.listeners):
            try:
                callback("bybit", symbol)
            except Exception:
                pass
    
    async def get_funding_rate_rest(self, symbol: str) -> float:
        try:
            exchange_symbol = self._exchange_format_symbol(symbol)
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    f"{self.rest_url}/v5/market/tickers",
                    params={"category": "linear", "symbol": exchange_symbol}
                ) as resp:
                    data = await resp.json()
                    if data.get("retCode") == 0:
                        ticker = data["result"]["list"][0]
                        return float(ticker.get("fundingRate", 0.0))
        except Exception:
            pass
        return 0.0
    
    async def get_funding_info_rest(self, symbol: str) -> dict:
        try:
            exchange_symbol = self._exchange_format_symbol(symbol)
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    f"{self.rest_url}/v5/market/tickers",
                    params={"category": "linear", "symbol": exchange_symbol}
                ) as resp:
                    data = await resp.json()
                    if data.get("retCode") == 0:
                        ticker = data["result"]["list"][0]
                        return {
                            'period': int(ticker.get('fundingIntervalHour', 8)),
                            'next_time': int(ticker.get('nextFundingTime', 0)) if ticker.get('nextFundingTime') else None
                        }
        except Exception:
            pass
        return {'period': 8, 'next_time': None}
    
    async def connect(self):
        try:
            if not self.session:
                self.session = aiohttp.ClientSession()
            
            self.ws = await self.session.ws_connect(self.ws_url)
            self.ws_running = True
            self._is_listening = True
            
            self._ping_task = asyncio.create_task(self._ping_loop())
            asyncio.create_task(self._message_handler())
            
            for symbol in list(self.subscribed_symbols):
                await self.subscribe(symbol)
            
            return True
        except Exception as e:
            print(f"❌ Bybit connection error: {e}")
            return False
    
    async def disconnect(self):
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
    
    async def subscribe(self, symbol: str):
        symbol = self._normalize_symbol(symbol)
        
        if symbol in self.subscribed_symbols:
            return
        
        self.subscribed_symbols.add(symbol)
        
        if self.ws is None:
            return
        
        exchange_symbol = self._exchange_format_symbol(symbol)
        
        try:
            await self.ws.send_json({
                "op": "subscribe",
                "args": [
                    f"orderbook.1.{exchange_symbol}",
                    f"tickers.{exchange_symbol}"
                ]
            })
        except Exception as e:
            print(f"❌ Bybit subscribe error: {e}")
    
    async def unsubscribe(self, symbol: str):
        symbol = self._normalize_symbol(symbol)
        
        if symbol not in self.subscribed_symbols:
            return
        
        self.subscribed_symbols.remove(symbol)
        
        if self.ws is None:
            return
        
        exchange_symbol = self._exchange_format_symbol(symbol)
        
        try:
            await self.ws.send_json({
                "op": "unsubscribe",
                "args": [
                    f"orderbook.1.{exchange_symbol}",
                    f"tickers.{exchange_symbol}"
                ]
            })
        except Exception as e:
            print(f"❌ Bybit unsubscribe error: {e}")
    
    async def _ping_loop(self):
        while self.ws_running:
            await asyncio.sleep(20)
            if self.ws:
                try:
                    await self.ws.send_json({"op": "ping"})
                except Exception:
                    break
    
    async def _message_handler(self):
        while self.ws_running and self.ws:
            try:
                msg = await self.ws.receive()
                
                if msg.type == aiohttp.WSMsgType.TEXT:
                    data = json.loads(msg.data)
                    await self._handle_message(data)
                elif msg.type == aiohttp.WSMsgType.CLOSED:
                    await self._reconnect()
                    break
                elif msg.type == aiohttp.WSMsgType.ERROR:
                    await self._reconnect()
                    break
                    
            except Exception:
                await asyncio.sleep(1)
        
        self._is_listening = False
    
    async def _handle_message(self, data: dict):
        try:
            if data.get("op") in ["pong", "subscribe", "unsubscribe"]:
                return
            
            topic = data.get("topic", "")
            
            if topic.startswith("orderbook.1."):
                result = data.get("data", {})
                sym = result.get("s")
                bids = result.get("b", [])
                asks = result.get("a", [])
                
                if sym and bids and asks:
                    symbol = self._normalize_symbol(sym)
                    self.orderbooks[symbol] = {
                        "bid": float(bids[0][0]),
                        "ask": float(asks[0][0]),
                        "timestamp": data.get("ts", 0)
                    }
                    self._notify(symbol)
            
            elif topic.startswith("tickers."):
                result = data.get("data", {})
                sym = result.get("symbol")
                funding_rate = result.get("fundingRate")
                
                if sym:
                    symbol = self._normalize_symbol(sym)
                    
                    if funding_rate is not None:
                        self.funding_rates[symbol] = float(funding_rate)
                    
                    if symbol not in self._funding_info:
                        self._funding_info[symbol] = {'period': 8, 'next_time': None}
                    
        except Exception:
            pass
    
    async def _reconnect(self):
        await asyncio.sleep(2)
        await self.connect()
    
    def get_orderbook(self, symbol: str) -> Optional[Dict]:
        symbol = self._normalize_symbol(symbol)
        return self.orderbooks.get(symbol)
    
    def get_funding_rate(self, symbol: str) -> Optional[float]:
        symbol = self._normalize_symbol(symbol)
        return self.funding_rates.get(symbol)
    
    def get_funding_info(self, symbol: str) -> Optional[Dict]:
        symbol = self._normalize_symbol(symbol)
        return self._funding_info.get(symbol)
    
    async def _rate_limited_request(self, coro):
        async with self._rate_limit_semaphore:
            return await coro()
    
    def _generate_signature(self, timestamp: int, recv_window: str, body: str) -> str:
        import hmac
        import hashlib
        
        sign_string = f"{timestamp}{self.api_key}{recv_window}{body}"
        signature = hmac.new(
            self.api_secret.encode('utf-8'),
            sign_string.encode('utf-8'),
            hashlib.sha256
        ).hexdigest()
        return signature
    
    async def place_order(self, symbol: str, side: str, size: float, order_type: str = 'market') -> Dict:
        if not self.api_key or not self.api_secret:
            raise ValueError("API credentials required for trading")
        
        exchange_symbol = self._exchange_format_symbol(symbol)
        
        if side.lower() in ["buy", "long"]:
            side_api = "Buy"
        else:
            side_api = "Sell"
        
        async def _make_request():
            try:
                timestamp = int(datetime.now().timestamp() * 1000)
                recv_window = "5000"
                
                body = {
                    "category": "linear",
                    "symbol": exchange_symbol,
                    "side": side_api,
                    "orderType": order_type.capitalize(),
                    "qty": str(size)
                }
                
                body_json = json.dumps(body)
                signature = self._generate_signature(timestamp, recv_window, body_json)
                
                headers = {
                    "X-BAPI-API-KEY": self.api_key,
                    "X-BAPI-SIGN": signature,
                    "X-BAPI-TIMESTAMP": str(timestamp),
                    "X-BAPI-RECV-WINDOW": recv_window,
                    "Content-Type": "application/json"
                }
                
                async with aiohttp.ClientSession() as session:
                    async with session.post(
                        f"{self.rest_url}/v5/order/create",
                        data=body_json,
                        headers=headers
                    ) as resp:
                        if resp.status == 429:
                            raise Exception("429 Rate limit exceeded")
                        data = await resp.json()
                        if data.get("retCode") == 0:
                            return data.get("result", {})
                        else:
                            raise Exception(f"Bybit order error: {data.get('retMsg')}")
            except Exception as e:
                print(f"Bybit place_order error: {e}")
                raise
        
        return await self._rate_limited_request(_make_request)
    
    async def close_position(self, symbol: str) -> Dict:
        if not self.api_key or not self.api_secret:
            raise ValueError("API credentials required for trading")
        
        exchange_symbol = self._exchange_format_symbol(symbol)
        
        async def _make_request():
            try:
                timestamp = int(datetime.now().timestamp() * 1000)
                recv_window = "5000"
                
                body = {
                    "category": "linear",
                    "symbol": exchange_symbol,
                }
                
                body_json = json.dumps(body)
                signature = self._generate_signature(timestamp, recv_window, body_json)
                
                headers = {
                    "X-BAPI-API-KEY": self.api_key,
                    "X-BAPI-SIGN": signature,
                    "X-BAPI-TIMESTAMP": str(timestamp),
                    "X-BAPI-RECV-WINDOW": recv_window,
                    "Content-Type": "application/json"
                }
                
                async with aiohttp.ClientSession() as session:
                    async with session.post(
                        f"{self.rest_url}/v5/position/close",
                        data=body_json,
                        headers=headers
                    ) as resp:
                        if resp.status == 429:
                            raise Exception("429 Rate limit exceeded")
                        return await resp.json()
            except Exception as e:
                print(f"Bybit close_position error: {e}")
                raise
        
        return await self._rate_limited_request(_make_request)
    
    async def get_balance(self) -> Dict:
        if not self.api_key or not self.api_secret:
            return {'error': 'API credentials required'}
        
        async def _make_request():
            try:
                timestamp = int(datetime.now().timestamp() * 1000)
                recv_window = "5000"
                
                params = {
                    "accountType": "UNIFIED",
                    "timestamp": timestamp,
                    "recv_window": recv_window
                }
                
                query_string = '&'.join([f"{k}={v}" for k, v in sorted(params.items())])
                signature = self._generate_signature(timestamp, recv_window, query_string)
                
                headers = {
                    "X-BAPI-API-KEY": self.api_key,
                    "X-BAPI-SIGN": signature,
                    "X-BAPI-TIMESTAMP": str(timestamp),
                    "X-BAPI-RECV-WINDOW": recv_window
                }
                
                async with aiohttp.ClientSession() as session:
                    async with session.get(
                        f"{self.rest_url}/v5/account/wallet-balance",
                        params=params,
                        headers=headers
                    ) as resp:
                        if resp.status == 429:
                            raise Exception("429 Rate limit exceeded")
                        data = await resp.json()
                        if data.get("retCode") == 0:
                            return data.get("result", {})
                        return {'error': data.get('retMsg', 'Unknown error')}
            except Exception as e:
                print(f"Bybit get_balance error: {e}")
                return {'error': str(e)}
        
        return await self._rate_limited_request(_make_request)