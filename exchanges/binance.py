# exchanges/binance.py
import asyncio
import json
from datetime import datetime
from typing import Dict, Optional, List

import aiohttp

from exchanges.base import BaseExchange


class BinanceExchange(BaseExchange):
    """Binance USDⓈ-M Futures public market-data client."""

    WS_URL = "wss://fstream.binance.com/ws"
    REST_URL = "https://fapi.binance.com"

    def __init__(self, api_key: str = "", api_secret: str = ""):
        super().__init__("Binance")
        self.api_key = api_key
        self.api_secret = api_secret

        self.orderbooks: Dict[str, Dict] = {}
        self.funding_rates: Dict[str, float] = {}
        self._funding_info: Dict[str, Dict] = {}
        self.subscribed_symbols: set = set()
        self.instruments: List[str] = []

        self.ws = None
        self.session = None
        self.ws_running = False
        self._message_task = None
        self._ping_task = None
        self._subscribe_id = 1

        self._rate_limit_semaphore = asyncio.Semaphore(5)

    def _normalize_symbol(self, symbol: str) -> str:
        return str(symbol).upper().replace("_", "").replace("-", "")

    def _exchange_format_symbol(self, symbol: str) -> str:
        return self._normalize_symbol(symbol)

    def add_listener(self, callback):
        if callback not in self.listeners:
            self.listeners.append(callback)

    def remove_listener(self, callback):
        try:
            self.listeners.remove(callback)
        except ValueError:
            pass

    def _notify(self, symbol: str):
        for callback in list(self.listeners):
            try:
                callback("binance", symbol)
            except Exception:
                pass

    async def get_trading_symbols(self) -> set:
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    f"{self.REST_URL}/fapi/v1/exchangeInfo", timeout=15
                ) as resp:
                    data = await resp.json()
            symbols = {
                str(x.get("symbol", "")).upper()
                for x in data.get("symbols", [])
                if x.get("status") == "TRADING"
                and x.get("quoteAsset") == "USDT"
                and x.get("contractType") in ("PERPETUAL", "CURRENT_QUARTER", "NEXT_QUARTER")
            }
            self.instruments = sorted(symbols)
            return symbols
        except Exception as exc:
            print(f"⚠️ Binance symbols: {exc}")
            return set()

    async def get_funding_rate_rest(self, symbol: str) -> float:
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    f"{self.REST_URL}/fapi/v1/premiumIndex",
                    params={"symbol": self._normalize_symbol(symbol)},
                    timeout=10,
                ) as resp:
                    data = await resp.json()
            return float(data.get("lastFundingRate", 0.0) or 0.0)
        except Exception:
            return 0.0

    async def get_funding_info_rest(self, symbol: str) -> dict:
        try:
            normalized = self._normalize_symbol(symbol)

            # IMPORTANT: keep both REST requests inside the same live session.
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    f"{self.REST_URL}/fapi/v1/premiumIndex",
                    params={"symbol": normalized},
                    timeout=10,
                ) as resp:
                    data = await resp.json()

                rate = float(data.get("lastFundingRate", 0.0) or 0.0)
                next_time = data.get("nextFundingTime")

                # /fapi/v1/fundingInfo returns ONLY symbols with a non-default
                # funding interval. Missing symbol = standard 8h.
                period = 8
                try:
                    async with session.get(
                        f"{self.REST_URL}/fapi/v1/fundingInfo",
                        timeout=10,
                    ) as info_resp:
                        funding_info = await info_resp.json()

                    if isinstance(funding_info, list):
                        for item in funding_info:
                            if item.get("symbol") == normalized:
                                period = int(item.get("fundingIntervalHours") or 8)
                                break
                except Exception:
                    # Keep the safe Binance default.
                    period = 8

            self.funding_rates[normalized] = rate
            self._funding_info[normalized] = {
                "period": period,
                "next_time": int(next_time) if next_time else None,
                "rate": rate,
            }
            return self._funding_info[normalized]
        except Exception:
            rate = await self.get_funding_rate_rest(symbol)
            return {"period": 8, "next_time": None, "rate": rate}

    async def connect(self):
        try:
            if self.session is None:
                self.session = aiohttp.ClientSession()
            self.ws = await self.session.ws_connect(
                self.WS_URL,
                heartbeat=20,
                autoping=True,
                receive_timeout=60,
            )
            self.ws_running = True
            self._message_task = asyncio.create_task(self._message_handler())
            self._ping_task = asyncio.create_task(self._ping_loop())

            # Binance limits client->server WebSocket messages to 5/sec.
            # Do NOT send one SUBSCRIBE frame per symbol on reconnect.
            # Batch all bookTicker streams into a single SUBSCRIBE request.
            await self._send_subscribe_batch(list(self.subscribed_symbols))

            print("✅ Binance Futures WebSocket connected")
            return True
        except Exception as exc:
            print(f"❌ Binance connection error: {exc}")
            return False

    async def disconnect(self):
        self.ws_running = False
        for task_name in ("_message_task", "_ping_task"):
            task = getattr(self, task_name, None)
            if task:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                setattr(self, task_name, None)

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

        print("🔌 Binance disconnected")

    async def _send_subscribe_batch(self, symbols):
        if not self.ws:
            return

        params = [
            f"{self._normalize_symbol(symbol).lower()}@bookTicker"
            for symbol in symbols
            if self._normalize_symbol(symbol)
        ]
        if not params:
            return

        # One frame for all streams. Binance allows up to 1024 streams
        # per connection, while incoming client messages are rate-limited.
        payload = {
            "method": "SUBSCRIBE",
            "params": params,
            "id": self._subscribe_id,
        }
        self._subscribe_id += 1
        await self.ws.send_json(payload)
        print(f"📡 Binance subscribe -> {len(params)} bookTicker streams")

    async def _send_subscribe(self, symbol: str):
        # Used only for a newly added symbol after the connection is live.
        if not self.ws:
            return
        local = self._normalize_symbol(symbol).lower()
        payload = {
            "method": "SUBSCRIBE",
            "params": [f"{local}@bookTicker"],
            "id": self._subscribe_id,
        }
        self._subscribe_id += 1
        await self.ws.send_json(payload)
        print(f"📡 Binance subscribe -> {symbol} ({local}@bookTicker)")

    async def subscribe(self, symbol: str):
        symbol = self._normalize_symbol(symbol)
        if not symbol:
            return
        if symbol in self.subscribed_symbols:
            return
        self.subscribed_symbols.add(symbol)
        if self.ws:
            try:
                await self._send_subscribe(symbol)
            except Exception as exc:
                print(f"❌ Binance subscribe error: {exc}")

    async def unsubscribe(self, symbol: str):
        symbol = self._normalize_symbol(symbol)
        if symbol not in self.subscribed_symbols:
            return
        self.subscribed_symbols.remove(symbol)
        if not self.ws:
            return

        local = symbol.lower()
        try:
            await self.ws.send_json({
                "method": "UNSUBSCRIBE",
                "params": [f"{local}@bookTicker"],
                "id": self._subscribe_id,
            })
            self._subscribe_id += 1
            self.orderbooks.pop(symbol, None)
            print(f"📡 Binance unsubscribe -> {symbol}")
        except Exception as exc:
            print(f"❌ Binance unsubscribe error: {exc}")

    async def _ping_loop(self):
        while self.ws_running:
            try:
                await asyncio.sleep(30)
                if self.ws:
                    await self.ws.ping()
            except asyncio.CancelledError:
                raise
            except Exception:
                return

    async def _message_handler(self):
        while self.ws_running and self.ws:
            try:
                msg = await self.ws.receive()
                if msg.type == aiohttp.WSMsgType.TEXT:
                    data = json.loads(msg.data)
                    await self._handle_message(data)
                elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                    print("⚠️ Binance WebSocket closed/error, reconnecting...")
                    break
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print(f"⚠️ Binance receive error: {exc}")
                break

        if self.ws_running:
            await self._reconnect()

    async def _handle_message(self, data: dict):
        if "result" in data and "id" in data:
            if data.get("result") is not None:
                print(f"⚠️ Binance subscription response: {data}")
            return

        payload = data.get("data", data)
        if payload.get("e") != "bookTicker":
            return

        symbol = self._normalize_symbol(payload.get("s", ""))
        try:
            bid = float(payload.get("b", 0))
            ask = float(payload.get("a", 0))
        except (TypeError, ValueError):
            return

        if not symbol or bid <= 0 or ask <= 0:
            return

        self.orderbooks[symbol] = {
            "bid": bid,
            "ask": ask,
            "timestamp": int(payload.get("E", 0) or datetime.now().timestamp() * 1000),
        }
        self._notify(symbol)

    async def _reconnect(self):
        if not self.ws_running:
            return
        await asyncio.sleep(2)
        try:
            if self.ws:
                await self.ws.close()
        except Exception:
            pass
        self.ws = None
        await self.connect()

    def get_orderbook(self, symbol: str) -> Optional[Dict]:
        return self.orderbooks.get(self._normalize_symbol(symbol))

    def get_funding_rate(self, symbol: str) -> Optional[float]:
        return self.funding_rates.get(self._normalize_symbol(symbol))

    def get_funding_info(self, symbol: str) -> Optional[Dict]:
        return self._funding_info.get(self._normalize_symbol(symbol))
