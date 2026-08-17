# core/trade_executor.py

import time
import threading
import math
from dataclasses import dataclass
from enum import Enum
from typing import Dict, Optional


class TradeState(Enum):
    OPENING = "OPENING"
    OPEN = "OPEN"
    CLOSING = "CLOSING"
    CLOSED = "CLOSED"
    ERROR = "ERROR"


class TradeResult(Enum):
    OK = "OK"
    ACTIVE_TRADE = "ACTIVE_TRADE"
    BUY_FAILED = "BUY_FAILED"
    SELL_FAILED = "SELL_FAILED"
    BUY_EXCHANGE_NOT_FOUND = "BUY_EXCHANGE_NOT_FOUND"
    SELL_EXCHANGE_NOT_FOUND = "SELL_EXCHANGE_NOT_FOUND"
    PRICE_OUT_OF_RANGE = "PRICE_OUT_OF_RANGE"
    TIMEOUT = "TIMEOUT"


@dataclass
class Trade:
    card_id: str
    symbol: str
    long_exchange: str
    short_exchange: str
    long_price: float
    short_price: float
    spread: float
    coin_amount: float          # ← КОЛИЧЕСТВО МОНЕТ
    leverage: int               # ← ПЛЕЧО
    long_qty: float = 0         # ← КОНТРАКТЫ LONG
    short_qty: float = 0        # ← КОНТРАКТЫ SHORT
    long_order_id: str = ""
    short_order_id: str = ""
    state: TradeState = TradeState.OPENING
    open_time: float = 0
    close_time: float = 0
    profit: float = 0.0


class TradeExecutor:
    """
    Исполнитель сделок с одинаковым количеством МОНЕТ
    """
    
    def __init__(self, bybit_api, mexc_api):
        self.bybit_api = bybit_api
        self.mexc_api = mexc_api
        self._contracts_cache = {}
        self.open_timeout = 10
        self._order_results = {}
        self._order_lock = threading.Lock()
        self.current_trade: Optional[Trade] = None
        self.last_result = TradeResult.OK
        self.failed_symbol = None
    
    def is_active(self) -> bool:
        return self.current_trade is not None
    
    def get_trade(self) -> Optional[Trade]:
        return self.current_trade
    
    def _get_contract_info(self, exchange: str, symbol: str) -> Dict:
        cache_key = f"{exchange}:{symbol}"
        if cache_key in self._contracts_cache:
            return self._contracts_cache[cache_key]
        
        info = {}
        if exchange.lower() == "bybit":
            info = self.bybit_api.get_contract_info(symbol) or {}
        else:
            info = self.mexc_api.get_contract_info(symbol) or {}
        
        self._contracts_cache[cache_key] = info
        return info
    
    # ==========================================================
    # 🔥 РАСЧЕТ КОНТРАКТОВ ИЗ МОНЕТ
    # ==========================================================
    
    def _calculate_qty_from_coins(
        self,
        exchange: str,
        symbol: str,
        price: float,
        coin_amount: float,
        leverage: int
    ) -> tuple:
        """
        РАССЧИТЫВАЕТ КОНТРАКТЫ ИЗ КОЛИЧЕСТВА МОНЕТ
        
        Args:
            exchange: "bybit" или "mexc"
            symbol: "BTCUSDT"
            price: текущая цена
            coin_amount: количество монет (0.001)
            leverage: плечо (5)
        
        Returns:
            (qty: количество контрактов, actual_coin: фактическое количество монет)
        """
        
        info = self._get_contract_info(exchange, symbol)
        
        if exchange.lower() == "bybit":
            # ==========================================================
            # BYBIT: линейные фьючерсы
            # 1 контракт = 1 USDT
            # Контракты = монеты × цена
            # ==========================================================
            
            qty_step = info.get("qtyStep", 1)
            min_notional = info.get("minNotionalValue", 5)
            
            # Считаем USDT
            usdt_amount = coin_amount * price
            
            # Количество контрактов = USDT
            raw_qty = usdt_amount
            
            # Округляем до шага
            qty = math.ceil(raw_qty / qty_step) * qty_step
            
            # Проверяем минимальную сумму
            if qty * price < min_notional:
                qty = math.ceil(min_notional / price / qty_step) * qty_step
            
            # Фактическое количество монет
            actual_coin = qty / price
            
            print(f"   Bybit: {coin_amount:.6f} {symbol} → {qty} контрактов ({actual_coin:.6f} {symbol})")
            
            return qty, actual_coin
            
        else:  # MEXC
            # ==========================================================
            # MEXC: фьючерсы с contractSize
            # Контракты = монеты / contractSize
            # ==========================================================
            
            contract_size = info.get("contractSize", 1)
            vol_unit = info.get("volUnit", 1)
            min_vol = info.get("minVol", 1)
            
            # Считаем контракты
            raw_contracts = coin_amount / contract_size
            
            # Округляем до шага
            qty = math.ceil(raw_contracts / vol_unit) * vol_unit
            
            # Проверяем минимальный объем
            if qty < min_vol:
                qty = min_vol
            
            # Фактическое количество монет
            actual_coin = qty * contract_size
            
            print(f"   MEXC: {coin_amount:.6f} {symbol} → {qty} контрактов ({actual_coin:.6f} {symbol})")
            
            return qty, actual_coin
    
    # ==========================================================
    # ПАРАЛЛЕЛЬНАЯ ОТПРАВКА
    # ==========================================================
    
    def _send_orders_parallel(
        self,
        card_id: str,
        symbol: str,
        long_exchange: str,
        short_exchange: str,
        long_qty: float,
        short_qty: float,
        leverage: int,
        start_time: float
    ) -> tuple:
        """Отправляет ордера ПАРАЛЛЕЛЬНО"""
        results = {}
        
        def send_long():
            try:
                print(f"⏱ [{time.perf_counter() - start_time:.3f}с] LONG отправка на {long_exchange}...")
                
                if long_exchange.lower() == "bybit":
                    result = self.bybit_api.place_order(
                        symbol=symbol,
                        side="Buy",
                        order_type="Market",
                        qty=long_qty,
                        leverage=leverage
                    )
                else:
                    result = self.mexc_api.place_order(
                        symbol=symbol,
                        side=1,  # BUY
                        quantity=long_qty,
                        leverage=leverage
                    )
                
                with self._order_lock:
                    results['long'] = result
                    
                print(f"⏱ [{time.perf_counter() - start_time:.3f}с] LONG ответ получен")
                
            except Exception as e:
                print(f"❌ LONG error: {e}")
                with self._order_lock:
                    results['long'] = {'error': str(e)}
        
        def send_short():
            try:
                print(f"⏱ [{time.perf_counter() - start_time:.3f}с] SHORT отправка на {short_exchange}...")
                
                if short_exchange.lower() == "bybit":
                    result = self.bybit_api.place_order(
                        symbol=symbol,
                        side="Sell",
                        order_type="Market",
                        qty=short_qty,
                        leverage=leverage
                    )
                else:
                    result = self.mexc_api.place_order(
                        symbol=symbol,
                        side=2,  # SELL
                        quantity=short_qty,
                        leverage=leverage
                    )
                
                with self._order_lock:
                    results['short'] = result
                    
                print(f"⏱ [{time.perf_counter() - start_time:.3f}с] SHORT ответ получен")
                
            except Exception as e:
                print(f"❌ SHORT error: {e}")
                with self._order_lock:
                    results['short'] = {'error': str(e)}
        
        # ЗАПУСКАЕМ ПАРАЛЛЕЛЬНО
        thread_long = threading.Thread(target=send_long)
        thread_short = threading.Thread(target=send_short)
        
        thread_long.start()
        thread_short.start()
        
        thread_long.join(timeout=10)
        thread_short.join(timeout=10)
        
        return results.get('long'), results.get('short')
    
    def _cancel_order(self, exchange: str, symbol: str, order_id: str):
        """Отмена ордера при ошибке"""
        try:
            print(f"⚠️ Отмена ордера на {exchange}: {order_id}")
            
            if exchange.lower() == "bybit":
                self.bybit_api.cancel_order(order_id)
            else:
                self.mexc_api.cancel_order(order_id)
                
            print(f"✅ Ордер отменен на {exchange}")
            
        except Exception as e:
            print(f"❌ Ошибка отмены ордера: {e}")
    
    # ==========================================================
    # 🔥 ОТКРЫТИЕ СДЕЛКИ В МОНЕТАХ
    # ==========================================================
    
    def open_trade(
        self,
        card_id: str,
        symbol: str,
        long_exchange: str,
        short_exchange: str,
        long_price: float,
        short_price: float,
        spread: float,
        coin_amount: float,
        leverage: int = 5
    ) -> TradeResult:
        """
        ОТКРЫТИЕ СДЕЛКИ С ОДИНАКОВЫМ КОЛИЧЕСТВОМ МОНЕТ
        
        Args:
            coin_amount: 0.001 (BTC)
            leverage: 5 (плечо)
        """
        
        if self.is_active():
            print("⚠️ Уже есть активная сделка")
            return TradeResult.ACTIVE_TRADE
        
        if long_price <= 0 or short_price <= 0:
            print(f"❌ Некорректные цены: L={long_price}, S={short_price}")
            return TradeResult.PRICE_OUT_OF_RANGE
        
        start_time = time.perf_counter()
        
        usdt_amount = coin_amount * long_price
        total_position = usdt_amount * leverage
        
        print(f"\n{'='*60}")
        print(f"⏱ [0.000с] ОТКРЫТИЕ СДЕЛКИ: {symbol}")
        print(f"   LONG: {long_exchange} @ {long_price:.8f}")
        print(f"   SHORT: {short_exchange} @ {short_price:.8f}")
        print(f"   Монет: {coin_amount:.6f} {symbol.replace('USDT', '')}")
        print(f"   USDT: ${usdt_amount:.2f} × {leverage}x = ${total_position:.2f}")
        print(f"   SPREAD: {spread:.2f}%")
        print("="*60)
        
        # ==========================================================
        # 🔥 РАССЧИТЫВАЕМ КОНТРАКТЫ ДЛЯ ОБЕИХ БИРЖ
        # ==========================================================
        
        long_qty, long_actual_coin = self._calculate_qty_from_coins(
            long_exchange, symbol, long_price,
            coin_amount, leverage
        )
        
        short_qty, short_actual_coin = self._calculate_qty_from_coins(
            short_exchange, symbol, short_price,
            coin_amount, leverage
        )
        
        print(f"\n📊 ИТОГО К ОТПРАВКЕ:")
        print(f"   LONG {long_exchange}: {long_qty} контрактов ({long_actual_coin:.6f} {symbol.replace('USDT', '')})")
        print(f"   SHORT {short_exchange}: {short_qty} контрактов ({short_actual_coin:.6f} {symbol.replace('USDT', '')})")
        print("="*60)
        
        # Создаем запись о сделке
        self.current_trade = Trade(
            card_id=card_id,
            symbol=symbol,
            long_exchange=long_exchange,
            short_exchange=short_exchange,
            long_price=long_price,
            short_price=short_price,
            spread=spread,
            coin_amount=coin_amount,
            leverage=leverage,
            long_qty=long_qty,
            short_qty=short_qty,
            state=TradeState.OPENING,
            open_time=time.time()
        )
        
        # ==========================================================
        # ОТПРАВЛЯЕМ ПАРАЛЛЕЛЬНО
        # ==========================================================
        
        long_result, short_result = self._send_orders_parallel(
            card_id, symbol,
            long_exchange, short_exchange,
            long_qty, short_qty,
            leverage,
            start_time
        )
        
        # Проверка LONG
        long_ok = False
        long_order_id = None
        
        if long_result and not long_result.get('error'):
            if long_exchange.lower() == "bybit":
                if long_result.get('retCode') == 0:
                    long_ok = True
                    long_order_id = long_result.get('result', {}).get('orderId')
            else:
                if long_result.get('success'):
                    long_ok = True
                    long_order_id = long_result.get('data', {}).get('orderId')
        
        if not long_ok:
            print(f"❌ LONG не открылся: {long_result}")
            
            # Если SHORT открылся - отменяем
            short_ok = False
            short_order_id = None
            if short_result and not short_result.get('error'):
                if short_exchange.lower() == "bybit":
                    if short_result.get('retCode') == 0:
                        short_ok = True
                        short_order_id = short_result.get('result', {}).get('orderId')
                else:
                    if short_result.get('success'):
                        short_ok = True
                        short_order_id = short_result.get('data', {}).get('orderId')
            
            if short_ok:
                print("⚠️ Откатываем SHORT...")
                self._cancel_order(short_exchange, symbol, short_order_id)
            
            self.current_trade = None
            self.last_result = TradeResult.BUY_FAILED
            return TradeResult.BUY_FAILED
        
        # Проверка SHORT
        short_ok = False
        short_order_id = None
        
        if short_result and not short_result.get('error'):
            if short_exchange.lower() == "bybit":
                if short_result.get('retCode') == 0:
                    short_ok = True
                    short_order_id = short_result.get('result', {}).get('orderId')
            else:
                if short_result.get('success'):
                    short_ok = True
                    short_order_id = short_result.get('data', {}).get('orderId')
        
        if not short_ok:
            print(f"❌ SHORT не открылся: {short_result}")
            print("⚠️ Откатываем LONG...")
            self._cancel_order(long_exchange, symbol, long_order_id)
            
            self.current_trade = None
            self.last_result = TradeResult.SELL_FAILED
            return TradeResult.SELL_FAILED
        
        # ВСЕ УСПЕШНО!
        self.current_trade.long_order_id = long_order_id
        self.current_trade.short_order_id = short_order_id
        self.current_trade.state = TradeState.OPEN
        
        print(f"\n✅ LONG ордер: {long_order_id} (qty: {long_qty})")
        print(f"✅ SHORT ордер: {short_order_id} (qty: {short_qty})")
        print(f"⏱ [{time.perf_counter() - start_time:.3f}с] СДЕЛКА ОТКРЫТА!")
        
        self.last_result = TradeResult.OK
        return TradeResult.OK
    
    def close_trade(self) -> bool:
        """Закрытие сделки"""
        if not self.is_active():
            return False
        
        trade = self.current_trade
        
        print(f"\n🔴 ЗАКРЫТИЕ СДЕЛКИ: {trade.symbol}")
        print(f"   LONG: {trade.long_exchange} (qty: {trade.long_qty})")
        print(f"   SHORT: {trade.short_exchange} (qty: {trade.short_qty})")
        print("=" * 60)
        
        # Закрываем LONG
        if trade.long_exchange.lower() == "bybit":
            self.bybit_api.close_position(trade.symbol)
        else:
            self.mexc_api.place_order(
                symbol=trade.symbol,
                side=3,
                quantity=trade.long_qty,
                leverage=trade.leverage
            )
        
        # Закрываем SHORT
        if trade.short_exchange.lower() == "bybit":
            self.bybit_api.close_position(trade.symbol)
        else:
            self.mexc_api.place_order(
                symbol=trade.symbol,
                side=4,
                quantity=trade.short_qty,
                leverage=trade.leverage
            )
        
        trade.state = TradeState.CLOSED
        trade.close_time = time.time()
        
        self.current_trade = None
        return True
    
    def get_failed_symbol(self) -> Optional[str]:
        symbol = self.failed_symbol
        self.failed_symbol = None
        return symbol