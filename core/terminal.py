# core/terminal.py

import asyncio
import threading
import time
from typing import Dict, Optional
from datetime import datetime
from PySide6.QtCore import QObject, Signal

from core.card_manager import CardManager
from exchanges.bybit import BybitExchange
from exchanges.mexc import MEXCExchange
from exchanges.binance import BinanceExchange
from exchanges.bingx import BingXExchange
from exchanges.api_clients import BybitAPIClient, MEXCAPIClient, BinanceAPIClient, BingXAPIClient
from models.card_data import CardData, CardSettings, CardStatus, CardSide
from core.history_store import HistoryStore


class ArbitrageTerminal(QObject):
    
    card_created = Signal(object)
    card_updated = Signal(object)
    card_removed = Signal(str)
    order_filled = Signal(str, dict)
    position_opened = Signal(str, dict)
    position_closed = Signal(str, dict)
    
    def __init__(self, bybit_api_key: str = "", bybit_api_secret: str = "", bybit_testnet: bool = True, mexc_api_key: str = "", mexc_api_secret: str = "", binance_api_key: str = "", binance_api_secret: str = "", binance_testnet: bool = False, bingx_api_key: str = "", bingx_api_secret: str = "", bingx_testnet: bool = False):
        super().__init__()
        
        self._loop = None
        
        # Public market-data clients are intentionally separate from trading credentials.
        self.bybit = BybitExchange(bybit_api_key, bybit_api_secret)
        self.mexc = MEXCExchange(mexc_api_key, mexc_api_secret)
        self.binance = BinanceExchange(binance_api_key, binance_api_secret)
        self.bingx = BingXExchange(bingx_api_key, bingx_api_secret)

        # Trading clients MUST receive the credentials of their own exchange.
        self.bybit_api = BybitAPIClient(bybit_api_key, bybit_api_secret, bybit_testnet)
        self.mexc_api = MEXCAPIClient(mexc_api_key, mexc_api_secret, False)
        self.binance_api = BinanceAPIClient(binance_api_key, binance_api_secret, binance_testnet)
        self.bingx_api = BingXAPIClient(bingx_api_key, bingx_api_secret, bingx_testnet)

        self.exchanges = {
            "bybit": self.bybit,
            "mexc": self.mexc,
            "binance": self.binance,
            "bingx": self.bingx,
        }
        self.exchange_apis = {
            "bybit": self.bybit_api,
            "mexc": self.mexc_api,
            "binance": self.binance_api,
            "bingx": self.bingx_api,
        }

        self.card_manager = CardManager()

        self.bybit.add_listener(self._on_exchange_update)
        self.mexc.add_listener(self._on_exchange_update)
        self.binance.add_listener(self._on_exchange_update)
        self.bingx.add_listener(self._on_exchange_update)
        
        self._tasks = []
        self._running = False
        self._order_timeout = 10
        self._update_counter = 0
        
        # Для параллельной отправки ордеров
        self._order_results = {}
        self._order_lock = threading.Lock()
        self._opening_cards = set()
        self._closing_cards = set()
        self.history_store = HistoryStore()
        self._history_task = None
        self._funding_task = None
    
    def set_loop(self, loop):
        self._loop = loop
    
    def _run_async(self, coro):
        if self._loop is None:
            raise RuntimeError("Event loop not set!")
        return asyncio.run_coroutine_threadsafe(coro, self._loop)
    
    async def start(self):
        print("🚀 Starting Arbitrage Terminal...")
        self._running = True
        self._loop = asyncio.get_running_loop()
        
        await self.bybit.connect()
        await self.mexc.connect()
        await self.binance.connect()
        await self.bingx.connect()

        self._history_task = asyncio.create_task(self._history_loop())
        self._funding_task = asyncio.create_task(self._funding_loop())
        print("✅ Terminal started")
    
    async def stop(self):
        print("🛑 Stopping Terminal...")
        self._running = False
        for task_name in ("_history_task", "_funding_task"):
            task = getattr(self, task_name, None)
            if task:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                setattr(self, task_name, None)
        
        # Останавливаем все карточки и закрываем позиции
        for card_id in list(self.card_manager.cards.keys()):
            await self._stop_card_and_close_positions(card_id)
        
        await self.bybit.disconnect()
        await self.mexc.disconnect()
        await self.binance.disconnect()
        await self.bingx.disconnect()

        await self.bybit_api.close()
        await self.mexc_api.close()
        await self.binance_api.close()
        await self.bingx_api.close()

        print("✅ Terminal stopped")
    

    async def _subscribe_symbol(self, exchange: str, symbol: str):
        symbol = symbol.upper()
        ex = self.exchanges.get(exchange.lower())
        if ex:
            await ex.subscribe(symbol)

    async def _unsubscribe_symbol(self, exchange: str, symbol: str):
        ex = self.exchanges.get(exchange.lower())
        if ex:
            await ex.unsubscribe(symbol)

    def create_card(
        self,
        symbol: str,
        long_exchange: str,
        short_exchange: str,
        side = "Long",
        settings: Optional[CardSettings] = None
    ) -> CardData:
        print(f"📝 Creating card: {symbol}")
        
        card = self.card_manager.create_card(
            symbol=symbol,
            long_exchange=long_exchange,
            short_exchange=short_exchange,
            side=side,
            settings=settings
        )
        
        self.card_created.emit(card)
        
        self._run_async(self._subscribe_symbol(long_exchange, symbol))
        if short_exchange.lower() != long_exchange.lower():
            self._run_async(self._subscribe_symbol(short_exchange, symbol))

        # Load Funding immediately for the new card instead of waiting for
        # the next 60-second synchronization cycle.
        self._run_async(self._load_card_funding_now(card))

        return card
    
    def remove_card(self, card_id: str):
        card = self.card_manager.get_card(card_id)
        if card:
            symbol = card.symbol
            long_exchange = card.long_exchange
            short_exchange = card.short_exchange
            
            if not any(c.symbol == symbol for c in self.card_manager.cards.values() if c.card_id != card_id):
                self._run_async(self._unsubscribe_symbol(long_exchange, symbol))
                if short_exchange.lower() != long_exchange.lower():
                    self._run_async(self._unsubscribe_symbol(short_exchange, symbol))

        self.card_manager.remove_card(card_id)
        self.card_removed.emit(card_id)
    
    # ==========================================================
    # 🔥 START / STOP / RESTART КАРТОЧКИ С ЗАКРЫТИЕМ ПОЗИЦИЙ
    # ==========================================================
    
    def start_card(self, card_id: str):
        """Запуск карточки с мгновенным обновлением GUI."""
        card = self.card_manager.get_card(card_id)
        if not card:
            return
        if card.is_active:
            print(f"ℹ️ Card already started: {card_id}")
            return
        self.card_manager.start_card(card_id)
        self._emit_card_update(card_id)

    def stop_card(self, card_id: str):
        """Немедленно выключает карточку, затем закрывает/отменяет сделки async."""
        card = self.card_manager.get_card(card_id)
        if not card:
            return
        if not card.is_active and card.status == CardStatus.STOPPED:
            print(f"ℹ️ Card already stopped: {card_id}")
            return

        print(f"\n⏹️ Stopping card: {card_id}")
        was_opening = card.status == CardStatus.OPENING
        # Состояние меняем ДО async-задачи: кнопка Stop отключается сразу.
        card.is_active = False
        card.status = CardStatus.STOPPED
        self._emit_card_update(card_id)

        fut = self._run_async(self._stop_card_and_close_positions(card_id, was_opening=was_opening))
        def _report_done(f):
            try:
                f.result()
            except Exception as exc:
                print(f"❌ STOP TASK ERROR [{card_id}]: {type(exc).__name__}: {exc}")
        fut.add_done_callback(_report_done)

    async def _stop_card_and_close_positions(self, card_id: str, was_opening: bool = False):
        """Stop a card and ALWAYS attempt to flatten any leg that was opened.

        Important: STOPPED is only a UI state. It must never be treated as proof
        that exchange positions are flat. We use the stored leg side + quantity,
        send reduce-only/close orders, and verify the live positions afterwards.
        """
        card = self.card_manager.get_card(card_id)
        if not card:
            return

        symbol = card.symbol
        print(f"\n{'='*60}")
        print(f"⏹️ STOP CARD: {card_id} ({symbol})")
        print(f"   LONG: {card.long_exchange}")
        print(f"   SHORT: {card.short_exchange}")
        print(f"   Position open: {card.position_open}")
        print(f"   Status: {card.status.value}")
        print("="*60)

        # Stop can race with OPENING.  If order ids/quantities exist, flatten
        # those legs immediately; do not rely only on position_open.
        if card.position_open or card.position.long_order_id or card.position.short_order_id:
            ok = await self._close_positions(card, reason='manual_stop')
            if not ok:
                print(f"🚨 POSITION NOT CONFIRMED CLOSED: {symbol}")
        else:
            card.position_open = False

        card.is_active = False
        card.status = CardStatus.STOPPED
        self._emit_card_update(card_id)
        print(f"✅ Card stopped: {card_id}\n")

    async def _close_positions(self, card: CardData, reason: str = 'close_spread'):
        """Close both exchange legs in parallel and verify they are actually flat."""
        symbol = card.symbol
        leverage = int(card.settings.leverage)
        long_qty = float(getattr(card.position, 'long_qty', 0) or 0)
        long_exchange = getattr(card.position, 'long_exchange', None) or card.long_exchange
        short_qty = float(getattr(card.position, 'short_qty', 0) or 0)
        short_exchange = getattr(card.position, 'short_exchange', None) or card.short_exchange

        print(f"\n{'='*60}")
        print(f"💼 CLOSE POSITIONS: {card.card_id} ({symbol})")
        print(f"   Reason: {reason}")
        print(f"   LONG: {long_exchange} qty={long_qty}")
        print(f"   SHORT: {short_exchange} qty={short_qty}")
        print(f"{'='*60}")

        async def close_leg(exchange, side, qty):
            api = self.exchange_apis.get(exchange.lower())
            if not api:
                return {"error": f"Unknown exchange: {exchange}"}
            return await asyncio.to_thread(
                api.close_position, symbol, side, qty if qty > 0 else None, leverage
            )


        # Both legs are closed simultaneously, like the old working bot.
        results = await asyncio.gather(
            close_leg(long_exchange, 1, long_qty),
            close_leg(short_exchange, 3, short_qty),
            return_exceptions=True,
        )
        print(f"🔒 Close results: {results}")

        # Verify actual exchange state.  Never print POSITION CLOSED merely
        # because an HTTP request returned 200/retCode=0.
        verified = False
        for attempt in range(1, 6):
            await asyncio.sleep(0.20)
            try:
                long_open = await asyncio.to_thread(self._exchange_has_position, long_exchange, symbol, 1)
                short_open = await asyncio.to_thread(self._exchange_has_position, short_exchange, symbol, 3)
                print(f"   🔎 CLOSE VERIFY {attempt}/5: LONG={long_open} SHORT={short_open}")
                if not long_open and not short_open:
                    verified = True
                    break
            except Exception as e:
                print(f"   ⚠️ Close verify error: {e}")

        if not verified:
            print("❌ CLOSE FAILED: one or both exchange positions are still open")
            return False

        card.position.long_order_id = None
        card.position.short_order_id = None
        card.position.long_qty = 0.0
        card.position.short_qty = 0.0
        card.position.long_exchange = None
        card.position.short_exchange = None
        card.position_open = False
        card.status = CardStatus.COOLDOWN if reason == 'close_spread' and card.is_active else CardStatus.CLOSED
        card.position.close_time = datetime.now()
        self.position_closed.emit(card.card_id, {
            'timestamp': datetime.now().isoformat(),
            'profit': card.position.profit,
            'reason': reason,
        })
        print(f"✅ POSITION CLOSED: {symbol}")
        return True

    def _exchange_has_position(self, exchange: str, symbol: str, side: int) -> bool:
        """Return True only when a live position for the requested leg exists."""
        ex = exchange.lower()
        api = self.exchange_apis.get(ex)
        if not api:
            raise RuntimeError(f"Unknown exchange: {exchange}")

        data = api.positions(symbol)

        if ex == "bybit":
            if not data or data.get("retCode") != 0:
                raise RuntimeError(f"Bybit positions error: {data}")
            wanted = "Buy" if side == 1 else "Sell"
            for p in data.get("result", {}).get("list", []):
                if p.get("symbol") == symbol and p.get("side") == wanted and float(p.get("size", 0) or 0) > 0:
                    return True
            return False

        if ex == "mexc":
            if not data or not data.get("success"):
                raise RuntimeError(f"MEXC positions error: {data}")
            wanted = 1 if side == 1 else 2
            mexc_symbol = symbol if "_USDT" in symbol else symbol.replace("USDT", "_USDT")
            for p in data.get("data", []):
                if p.get("symbol") == mexc_symbol:
                    pside = int(p.get("positionType", 0) or p.get("side", 0) or 0)
                    if pside == wanted and float(p.get("holdVol", 0) or 0) > 0:
                        return True
            return False

        if ex == "binance":
            if isinstance(data, dict) and data.get("code") not in (None, 0):
                raise RuntimeError(f"Binance positions error: {data}")
            items = data if isinstance(data, list) else data.get("data", [])
            wanted = "LONG" if side == 1 else "SHORT"
            for p in items:
                if p.get("symbol") != symbol:
                    continue
                amt = float(p.get("positionAmt", 0) or 0)
                actual = "LONG" if amt > 0 else "SHORT" if amt < 0 else ""
                if actual == wanted and abs(amt) > 0:
                    return True
            return False

        if ex == "bingx":
            if not data or data.get("code") != 0:
                raise RuntimeError(f"BingX positions error: {data}")
            wanted = "LONG" if side == 1 else "SHORT"
            local_symbol = self.bingx_api._normalize_symbol(symbol)
            for p in data.get("data", []) or []:
                if self.bingx_api._normalize_symbol(p.get("symbol", "")) != local_symbol:
                    continue
                if str(p.get("positionSide", "")).upper() != wanted:
                    continue
                amount = float(p.get("positionAmt", 0) or 0)
                if amount > 0:
                    return True
            return False

        return False

    def restart_card(self, card_id: str):
        """Перезапуск карточки"""
        print(f"🔄 Restarting card: {card_id}")
        
        # Останавливаем с закрытием позиции
        self._run_async(self._stop_card_and_close_positions(card_id))
        
        # Небольшая задержка перед перезапуском
        import asyncio
        # Ждем 2 секунды
        time.sleep(2)
        
        # Запускаем заново
        self.card_manager.restart_card(card_id)
        self._emit_card_update(card_id)
        print(f"✅ Card restarted: {card_id}")
    
    def update_card_settings(self, card_id: str, **kwargs):
        if self.card_manager.update_card_settings(card_id, **kwargs):
            self._emit_card_update(card_id)
    
    def _on_exchange_update(self, exchange: str, symbol: str):
        exchange_obj = self.exchanges.get(exchange.lower())
        orderbook = exchange_obj.get_orderbook(symbol) if exchange_obj else None
        
        if orderbook:
            self.card_manager.process_orderbook_update(exchange, symbol, orderbook)
            
            for card_id, card in self.card_manager.cards.items():
                if card.symbol == symbol:
                    self._emit_card_update(card_id)
                    
                    if card.is_active and card.status in (CardStatus.OPENING, CardStatus.CLOSING):
                        fut = self._run_async(self._handle_card_action(card_id))
                        def _report_action_done(f, cid=card_id):
                            try:
                                f.result()
                            except Exception as exc:
                                print(f"❌ CARD ACTION ERROR [{cid}]: {type(exc).__name__}: {exc}")
                        fut.add_done_callback(_report_action_done)
    
    def _resolve_trade_legs(self, card: CardData, spread: float):
        """Resolve real LONG/SHORT exchanges from the signed spread.

        Auto trades both directions: positive => configured A long/B short,
        negative => configured B long/A short. The card's displayed/reference
        exchanges are never mutated by this decision.
        """
        a = card.long_exchange
        b = card.short_exchange
        if getattr(card, 'side', CardSide.AUTO) == CardSide.AUTO:
            return (a, b) if spread >= 0 else (b, a)
        if card.side == CardSide.LONG:
            return a, b
        return b, a

    # ==========================================================
    # 🔥 ПАРАЛЛЕЛЬНАЯ ОТПРАВКА ОРДЕРОВ
    # ==========================================================
    
    def _send_orders_parallel(self, card: CardData, long_ob: Dict, short_ob: Dict, trade_long: str = None, trade_short: str = None):
        results = {}
        symbol = card.symbol
        trade_long = trade_long or card.long_exchange
        trade_short = trade_short or card.short_exchange
        long_price = float(long_ob.get('ask', 0) or 0)
        short_price = float(short_ob.get('bid', 0) or 0)
        leverage = int(card.settings.leverage)
        margin_usd = float(getattr(card.settings, 'trade_margin_usd', 1.0))
        position_usd = margin_usd * leverage

        print(f"⚡ Sending hedge orders: {symbol}")
        print(f"   Margin/leg: ${margin_usd:.2f} | Leverage: {leverage}x | Position/leg: ${position_usd:.2f}")

        # PRE-FLIGHT: leverage must be accepted before any order is sent.
        def prep(exchange):
            try:
                api = self.exchange_apis.get(exchange.lower())
                if not api:
                    return False
                r = api.set_leverage(symbol, leverage)
                if exchange.lower() == 'bybit':
                    return bool(r and r.get('retCode') in (0, 110043))
                if exchange.lower() == 'mexc':
                    return bool(r and r.get('success'))
                if exchange.lower() == 'binance':
                    return bool(r and r.get('leverage') is not None and r.get('symbol') == symbol)
                if exchange.lower() == 'bingx':
                    return bool(r and r.get('code') == 0)
                return False
            except Exception as e:
                print(f"❌ Leverage preflight {exchange}: {e}")
                return False

        needed = set([trade_long.lower(), trade_short.lower()])
        preflight = {}
        for ex in needed:
            preflight[ex] = prep(ex)
            print(f"   🔐 Leverage preflight {ex.upper()}: {'OK' if preflight[ex] else 'FAILED'}")
        if not all(preflight.values()):
            print("❌ LEVERAGE PREFLIGHT FAILED — no orders will be sent")
            return {"error":"leverage preflight failed"}, {"error":"leverage preflight failed"}

        def send_long():
            try:
                ex=trade_long.lower()
                if ex == 'bybit':
                    r = self.bybit_api.create_order(symbol, 'Buy', position_usd, leverage, long_price, False)
                elif ex == 'mexc':
                    r = self.mexc_api.create_order(symbol, 1, position_usd, None, leverage, long_price)
                elif ex == 'binance':
                    r = self.binance_api.create_order(symbol, 'BUY', position_usd, leverage, long_price, False)
                elif ex == 'bingx':
                    r = self.bingx_api.create_order(symbol, 'BUY', position_usd, leverage, long_price, False)
                else:
                    r = {'error': f'Unknown exchange: {trade_long}'}
                results['long']=r
            except Exception as e: results['long']={'error':str(e)}
        def send_short():
            try:
                ex=trade_short.lower()
                if ex == 'bybit':
                    r = self.bybit_api.create_order(symbol, 'Sell', position_usd, leverage, short_price, False)
                elif ex == 'mexc':
                    r = self.mexc_api.create_order(symbol, 3, position_usd, None, leverage, short_price)
                elif ex == 'binance':
                    r = self.binance_api.create_order(symbol, 'SELL', position_usd, leverage, short_price, False)
                elif ex == 'bingx':
                    r = self.bingx_api.create_order(symbol, 'SELL', position_usd, leverage, short_price, False)
                else:
                    r = {'error': f'Unknown exchange: {trade_short}'}
                results['short']=r
            except Exception as e: results['short']={'error':str(e)}
        t1=threading.Thread(target=send_long,daemon=True); t2=threading.Thread(target=send_short,daemon=True)
        t1.start(); t2.start(); t1.join(self._order_timeout); t2.join(self._order_timeout)
        return results.get('long'), results.get('short')

    # ==========================================================
    # 🔥 АВАРИЙНОЕ ЗАКРЫТИЕ УСПЕШНОЙ НОГИ
    # ==========================================================

    async def _rollback_successful_leg(self, card: CardData, side: str, order_id: str):
        """Рабочая схема из старого UniversalArbitragePlatform.

        Никаких дополнительных 5 секунд и нового cancel-механизма.
        Если одна нога не прошла, успешно отправленная нога сразу
        закрывается штатным close_position() соответствующей биржи.
        Для Market/IOC это правильнее, чем пытаться отменять уже
        исполненный ордер.
        """
        if not order_id:
            return None

        exchange = (getattr(card.position, "long_exchange", None) or card.long_exchange).lower() if side == "long" else (getattr(card.position, "short_exchange", None) or card.short_exchange).lower()
        leverage = int(card.settings.leverage)

        print(f"⚠️ Откатываем {side.upper()}...")
        print(f"🚨 Аварийное закрытие {side.upper()}: {card.symbol}")

        try:
            api = self.exchange_apis.get(exchange)
            if not api:
                return {"error": f"Unknown exchange: {exchange}"}
            result = await asyncio.to_thread(
                api.close_position,
                card.symbol,
                1 if side == "long" else 3,
                None,
                leverage,
            )


            print(f"↩️ {side.upper()} rollback result: {result}")
            return result
        except Exception as e:
            print(f"❌ Ошибка аварийного закрытия {side.upper()}: {e}")
            return {"error": str(e)}

    # ==========================================================
    # 🔥 РЕАЛЬНОЕ ОТКРЫТИЕ С ПАРАЛЛЕЛЬНОЙ ОТПРАВКОЙ
    # ==========================================================
    
    async def _place_orders(self, card: CardData, long_ob: Dict, short_ob: Dict, trade_long: str = None, trade_short: str = None):
        """
        РЕАЛЬНОЕ ОТКРЫТИЕ ПОЗИЦИИ с параллельной отправкой!
        """
        
        try:
            symbol = card.symbol
            size = float(getattr(card.settings, 'trade_margin_usd', 1.0))
            trade_long = trade_long or card.long_exchange
            trade_short = trade_short or card.short_exchange
            
            print(f"\n{'='*60}")
            print(f"💼 PLACE ORDERS: {card.card_id} ({symbol})")
            print(f"   Signed spread: {card.current_spread_percent:+.4f}%")
            print(f"   Long: {trade_long} (ASK: {long_ob.get('ask', 0)})")
            print(f"   Short: {trade_short} (BID: {short_ob.get('bid', 0)})")
            print(f"   Margin/leg: ${size:.2f} | Leverage: {card.settings.leverage}x | Position/leg: ${size*card.settings.leverage:.2f}")
            print(f"{'='*60}\n")
            
            # Получаем цены
            long_price = long_ob.get('ask', 0)
            short_price = short_ob.get('bid', 0)
            
            if long_price <= 0 or short_price <= 0:
                print(f"❌ Invalid prices: L={long_price}, S={short_price}")
                return False
            
            # Store actual leg exchanges before sending so rollback/STOP always
            # closes the same direction even when Auto reversed the pair.
            card.position.long_exchange = trade_long
            card.position.short_exchange = trade_short

            # 🔥 ОТПРАВЛЯЕМ ПАРАЛЛЕЛЬНО
            long_result, short_result = await asyncio.to_thread(self._send_orders_parallel, card, long_ob, short_ob, trade_long, trade_short)
            
            # ==========================================================
            # ПРОВЕРКА LONG
            # ==========================================================
            long_ok = False
            long_order_id = None
            
            if long_result and not long_result.get('error'):
                if trade_long.lower() == "bybit":
                    if long_result.get('retCode', 0) == 0:
                        long_ok = True
                        long_order_id = long_result.get('result', {}).get('orderId')
                elif trade_long.lower() == "mexc":
                    if long_result.get('success'):
                        long_ok = True
                        long_order_id = long_result.get('data', {}).get('orderId')
                elif trade_long.lower() == "binance":
                    if long_result.get('orderId'):
                        long_ok = True
                        long_order_id = str(long_result.get('orderId'))
                elif trade_long.lower() == "bingx":
                    if long_result.get('code') == 0:
                        long_ok = True
                        order = (long_result.get('data') or {}).get('order') or long_result.get('data') or {}
                        long_order_id = str(order.get('orderId') or order.get('orderID') or '')
            
            if not long_ok:
                print(f"❌ LONG order failed: {long_result}")
                
                # Если SHORT открылся - отменяем
                short_order_id = None
                if short_result and not short_result.get('error'):
                    if trade_short.lower() == "bybit":
                        if short_result.get('retCode', 0) == 0:
                            short_order_id = short_result.get('result', {}).get('orderId')
                    elif trade_short.lower() == "mexc":
                        if short_result.get('success'):
                            short_order_id = short_result.get('data', {}).get('orderId')
                    elif trade_short.lower() == "binance":
                        if short_result.get('orderId'):
                            short_order_id = str(short_result.get('orderId'))
                    elif trade_short.lower() == "bingx":
                        if short_result.get('code') == 0:
                            order = (short_result.get('data') or {}).get('order') or short_result.get('data') or {}
                            short_order_id = str(order.get('orderId') or order.get('orderID') or '')
                
                if short_order_id:
                    await self._rollback_successful_leg(card, "short", short_order_id)
                
                return False
            
            # ==========================================================
            # ПРОВЕРКА SHORT
            # ==========================================================
            short_ok = False
            short_order_id = None
            
            if short_result and not short_result.get('error'):
                if trade_short.lower() == "bybit":
                    if short_result.get('retCode', 0) == 0:
                        short_ok = True
                        short_order_id = short_result.get('result', {}).get('orderId')
                elif trade_short.lower() == "mexc":
                    if short_result.get('success'):
                        short_ok = True
                        short_order_id = short_result.get('data', {}).get('orderId')
                elif trade_short.lower() == "binance":
                    if short_result.get('orderId'):
                        short_ok = True
                        short_order_id = str(short_result.get('orderId'))
                elif trade_short.lower() == "bingx":
                    if short_result.get('code') == 0:
                        short_ok = True
                        order = (short_result.get('data') or {}).get('order') or short_result.get('data') or {}
                        short_order_id = str(order.get('orderId') or order.get('orderID') or '')
            
            if not short_ok:
                print(f"❌ SHORT order failed: {short_result}")
                
                # Если LONG открылся - отменяем
                if long_order_id:
                    await self._rollback_successful_leg(card, "long", long_order_id)
                
                return False
            
            # ==========================================================
            # ВСЕ УСПЕШНО!
            # ==========================================================
            print(f"✅ LONG order placed: {long_order_id}")
            print(f"✅ SHORT order placed: {short_order_id}")
            
            # Сохраняем order_id в карточке
            card.position.long_order_id = long_order_id
            card.position.short_order_id = short_order_id
            card.position.long_exchange = trade_long
            card.position.short_exchange = trade_short
            # Store the exact contract quantities used for the opening orders.
            position_usd = size * int(card.settings.leverage)
            long_api = self.exchange_apis.get(trade_long.lower())
            short_api = self.exchange_apis.get(trade_short.lower())
            card.position.long_qty = float(
                long_api.calculate_quantity(symbol, long_price, position_usd) or 0
            ) if long_api else 0.0
            card.position.short_qty = float(
                short_api.calculate_quantity(symbol, short_price, position_usd) or 0
            ) if short_api else 0.0
            print(f"   📦 Stored close qty: LONG={card.position.long_qty} SHORT={card.position.short_qty}")
            card.position.entry_price_long = long_price
            card.position.entry_price_short = short_price
            
            self.position_opened.emit(card.card_id, {
                'long_order_id': long_order_id,
                'short_order_id': short_order_id,
                'long_price': long_price,
                'short_price': short_price,
                'size': size,
                'timestamp': datetime.now().isoformat()
            })
            
            return True
            
        except Exception as e:
            print(f"❌ Error placing orders: {e}")
            return False
    
    async def _handle_card_action(self, card_id: str):
        card = self.card_manager.get_card(card_id)
        if not card:
            return
        if not card.is_active:
            return
        
        # OPENING = signal confirmed, but real position does not exist yet.
        if card.status == CardStatus.OPENING and not card.position_open:
            if card_id in self._opening_cards:
                return
            self._opening_cards.add(card_id)
            try:
                # Use the signed canonical spread to choose the real trade legs.
                trade_long, trade_short = self._resolve_trade_legs(card, card.current_spread_percent)
                long_ob = self._get_orderbook(trade_long, card.symbol)
                short_ob = self._get_orderbook(trade_short, card.symbol)
                if not (long_ob and short_ob):
                    card.status = CardStatus.WAITING
                    return
                ok = await self._place_orders(card, long_ob, short_ob, trade_long, trade_short)
                if ok and not card.is_active:
                    # STOP was pressed while OPEN was in flight. Flatten immediately
                    # and never resurrect the card as OPENED.
                    print(f"🚨 STOP raced with OPEN: flattening {card.symbol}")
                    await self._close_positions(card, reason='stop_during_open')
                    card.position_open = False
                    card.status = CardStatus.STOPPED
                    return
                if ok:
                    card.position_open = True
                    card.position.entry_time = datetime.now()
                    card.position.open_time = datetime.now()
                    card.status = CardStatus.OPENED
                    print(f"🔓 POSITION OPENED: {card.symbol} (both legs confirmed)")
                else:
                    card.position_open = False
                    card.position.entry_time = None
                    card.status = CardStatus.WAITING
                    print(f"↩️ OPEN failed: {card.symbol} returned to WAITING")
            finally:
                self._opening_cards.discard(card_id)
            return

        # CLOSING → закрываем. OPENED itself must NEVER place another entry order.
        if card.status == CardStatus.CLOSING:
            if card_id in self._closing_cards:
                return
            self._closing_cards.add(card_id)
            try:
                await self._close_positions(card)
            finally:
                self._closing_cards.discard(card_id)
    
    def _get_orderbook(self, exchange: str, symbol: str) -> Optional[Dict]:
        ex = self.exchanges.get(exchange.lower())
        return ex.get_orderbook(symbol) if ex else None


    def _emit_card_update(self, card_id: str):
        card = self.card_manager.get_card(card_id)
        if card:
            self.card_updated.emit(card)
    
    # ==========================================================
    # 📚 PER-SECOND HISTORY
    # ==========================================================
    async def _load_card_funding_now(self, card):
        """One-shot Funding bootstrap for a newly created card."""
        try:
            for attr_prefix, exchange_name in (
                ("long", card.long_exchange),
                ("short", card.short_exchange),
            ):
                ex = self.exchanges.get(exchange_name.lower())
                if not ex:
                    continue

                # Use WS data first. If it has not arrived yet, make one REST
                # request to fill the missing rate/metadata immediately.
                rate = ex.get_funding_rate(card.symbol)
                info = ex.get_funding_info(card.symbol) or {}

                if rate is None or not info.get("next_time") or not info.get("period"):
                    try:
                        rest_info = await ex.get_funding_info_rest(card.symbol)
                        if rest_info:
                            info = {**info, **rest_info}
                            if rate is None:
                                rate = rest_info.get("rate")
                    except Exception as exc:
                        print(
                            f"⚠️ FUNDING BOOTSTRAP "
                            f"[{exchange_name}:{card.symbol}]: {exc}"
                        )

                if rate is not None:
                    setattr(card, f"{attr_prefix}_funding_rate", float(rate))

                period = info.get("period")
                if period:
                    setattr(card, f"{attr_prefix}_funding_period", int(period))

                next_time = info.get("next_time")
                if next_time:
                    next_time = float(next_time)
                    if next_time > 10_000_000_000:
                        next_time /= 1000.0
                    setattr(card, f"{attr_prefix}_funding_next_time", next_time)

            self._emit_card_update(card.card_id)
        except Exception as exc:
            print(f"⚠️ FUNDING BOOTSTRAP [{card.card_id}]: {exc}")

    async def _funding_loop(self):
        """Update funding display every minute without per-card REST polling.

        Funding rates themselves are fed by exchange WebSockets. REST is used
        only when metadata (period/next funding time) is missing, so the loop
        does not generate one REST request per card every minute.
        """
        while self._running:
            for card in list(self.card_manager.cards.values()):
                try:
                    for attr_prefix, exchange_name in (
                        ("long", card.long_exchange),
                        ("short", card.short_exchange),
                    ):
                        ex = self.exchanges.get(exchange_name.lower())
                        if not ex:
                            continue

                        rate = ex.get_funding_rate(card.symbol)
                        info = ex.get_funding_info(card.symbol) or {}

                        # Only bootstrap missing metadata. Do NOT poll REST
                        # every minute for every card.
                        if rate is None or not info.get("next_time") or not info.get("period"):
                            try:
                                rest_info = await ex.get_funding_info_rest(card.symbol)
                                if rest_info:
                                    info = {**info, **rest_info}
                                    if rate is None:
                                        rate = rest_info.get("rate")
                            except Exception:
                                pass

                        if rate is not None:
                            setattr(card, f"{attr_prefix}_funding_rate", float(rate))

                        # Never overwrite a real exchange interval with a
                        # hard-coded 8h value when metadata is unavailable.
                        period = info.get("period")
                        if period:
                            setattr(card, f"{attr_prefix}_funding_period", int(period))

                        next_time = info.get("next_time")
                        if next_time:
                            next_time = float(next_time)
                            if next_time > 10_000_000_000:
                                next_time /= 1000.0
                        if next_time:
                            setattr(card, f"{attr_prefix}_funding_next_time", next_time)

                    self._emit_card_update(card.card_id)
                except Exception as exc:
                    print(f"⚠️ FUNDING UPDATE [{card.card_id}]: {exc}")

            # GUI refresh every minute. Countdown itself is calculated locally.
            await asyncio.sleep(60.0)

    async def _history_loop(self):
        while self._running:
            started = time.monotonic()
            for card in list(self.card_manager.cards.values()):
                if card.history_collecting:
                    try:
                        self.history_store.add_point(card)
                    except Exception as exc:
                        print(f"❌ HISTORY ERROR [{card.card_id}]: {exc}")
            await asyncio.sleep(max(0.05, 1.0 - (time.monotonic() - started)))

    def start_history(self, card_id: str):
        card = self.card_manager.get_card(card_id)
        if not card:
            return False
        card.history_collecting = True
        card.history_started_at = datetime.now()
        try:
            self.history_store.add_point(card)
        except Exception as exc:
            print(f"❌ HISTORY FIRST POINT ERROR [{card_id}]: {exc}")
        print(f"📚 History collection started: {card_id} (1 point/sec)")
        self._emit_card_update(card_id)
        return True

    def stop_history(self, card_id: str):
        card = self.card_manager.get_card(card_id)
        if not card:
            return False
        card.history_collecting = False
        print(f"⏹️ History collection stopped: {card_id}")
        self._emit_card_update(card_id)
        return True

    def get_history_points(self, card_id: str):
        card = self.card_manager.get_card(card_id)
        return self.history_store.get_points(card_id, symbol=card.symbol if card else None,
                                             long_exchange=card.long_exchange if card else None,
                                             short_exchange=card.short_exchange if card else None)

    def clear_history(self, card_id: str):
        card = self.card_manager.get_card(card_id)
        self.history_store.clear_card(card_id, symbol=card.symbol if card else None,
                                       long_exchange=card.long_exchange if card else None,
                                       short_exchange=card.short_exchange if card else None)
        if card:
            card.spread_history.clear()
        self._emit_card_update(card_id)

    def get_card(self, card_id: str) -> Optional[CardData]:
        return self.card_manager.get_card(card_id)
    
    def get_all_cards(self):
        return self.card_manager.get_all_cards()
    
    def get_statistics(self):
        return self.card_manager.get_statistics()
    
    async def get_balance(self) -> Dict:
        balances = {}
        for name, api in self.exchange_apis.items():
            try:
                balances[name] = await asyncio.to_thread(api.get_wallet_balance)
            except Exception as e:
                balances[name] = {"error": str(e)}
        return balances
