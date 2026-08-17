import json
import time
import sqlite3
import threading
import requests
from datetime import datetime, timedelta
from websocket import WebSocketApp

# ==================== НАСТРОЙКИ ====================
WS_URL = "wss://ws.bitget.com/v3/ws/public"
DB_FILE = 'spread_history.db'
KEEP_DAYS = 2  # Храним данные за 2 дня

# ==================== ПОЛУЧЕНИЕ ВСЕХ ФЬЮЧЕРСНЫХ ПАР ====================
def get_all_futures_symbols():
    """
    Получает список ВСЕХ USDT-фьючерсных пар с Bitget через REST API.
    """
    try:
        url = "https://api.bitget.com/api/v2/mix/market/tickers"
        params = {
            "productType": "USDT-FUTURES"
        }
        
        print("🔄 Загрузка списка ВСЕХ фьючерсных торговых пар...")
        response = requests.get(url, params=params, timeout=10)
        data = response.json()
        
        if data.get('code') == '00000':
            symbols = []
            for ticker in data.get('data', []):
                symbol = ticker.get('symbol')
                if symbol:
                    symbols.append(symbol)
            
            print(f"✅ Найдено ВСЕГО {len(symbols)} USDT-фьючерсных пар")
            return symbols
        else:
            print(f"❌ Ошибка API: {data.get('msg', 'Unknown error')}")
            return ['BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'XRPUSDT', 'ADAUSDT']
            
    except Exception as e:
        print(f"❌ Ошибка получения списка пар: {e}")
        return ['BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'XRPUSDT', 'ADAUSDT']

# ==================== БАЗА ДАННЫХ ====================
def init_db():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS spreads_bitget (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL,
            exchange TEXT NOT NULL,
            timestamp INTEGER NOT NULL,
            bid REAL,
            ask REAL,
            spread_percent REAL,
            bid_qty REAL,
            ask_qty REAL,
            datetime TEXT
        )
    ''')
    c.execute('CREATE INDEX IF NOT EXISTS idx_symbol_timestamp ON spreads_bitget (symbol, timestamp)')
    conn.commit()
    conn.close()
    print("✅ База данных инициализирована")

def save_spread(symbol, bid, ask, bid_qty, ask_qty):
    if bid is None or ask is None:
        return
    spread = ((ask - bid) / ((ask + bid) / 2)) * 100
    ts = int(time.time() * 1000)
    dt = datetime.now().isoformat()
    
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute('''
        INSERT INTO spreads_bitget 
        (symbol, exchange, timestamp, bid, ask, spread_percent, bid_qty, ask_qty, datetime)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    ''', ('bitget', symbol, ts, bid, ask, spread, bid_qty, ask_qty, dt))
    conn.commit()
    conn.close()

def clean_old_data():
    cutoff = int((datetime.now() - timedelta(days=KEEP_DAYS)).timestamp() * 1000)
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute('DELETE FROM spreads_bitget WHERE timestamp < ?', (cutoff,))
    deleted = c.rowcount
    conn.commit()
    conn.close()
    if deleted:
        print(f"🗑️ Удалено {deleted} записей старше {KEEP_DAYS} дней")

# ==================== WEBSOCKET ====================
def on_message(ws, message):
    try:
        data = json.loads(message)
        
        # Ошибки
        if data.get('event') == 'error':
            print(f"❌ Ошибка: {data.get('msg')} (code: {data.get('code')})")
            return
        
        # Подтверждение подписки
        if data.get('event') == 'subscribe':
            print(f"✅ Подписка подтверждена: {data.get('arg')}")
            return
        
        # Данные стакана
        if 'data' in data and data.get('data'):
            for item in data['data']:
                symbol = data.get('arg', {}).get('symbol', 'unknown')
                bids = item.get('b', [])
                asks = item.get('a', [])
                
                if bids and asks:
                    best_bid = float(bids[0][0])
                    best_ask = float(asks[0][0])
                    bid_qty = float(bids[0][1])
                    ask_qty = float(asks[0][1])
                    
                    save_spread(symbol, best_bid, best_ask, bid_qty, ask_qty)
                    
                    # Показываем только топ-3 пары для отладки (чтобы не спамить)
                    if symbol in ['BTCUSDT', 'ETHUSDT', 'SOLUSDT']:
                        spread = ((best_ask - best_bid) / ((best_bid + best_ask) / 2)) * 100
                        print(f"📊 {symbol}: Bid={best_bid}, Ask={best_ask}, Spread={spread:.4f}%")
                    
    except json.JSONDecodeError:
        pass
    except Exception as e:
        print(f"⚠️ Ошибка обработки: {e}")

def on_error(ws, error):
    print(f"❌ WebSocket ошибка: {error}")

def on_close(ws, close_status_code, close_msg):
    print(f"🔴 Соединение закрыто: {close_status_code} - {close_msg}")
    # Автоматическое переподключение
    time.sleep(5)
    print("🔄 Переподключение...")
    ws.run_forever()

def on_open(ws):
    print(f"🟢 Соединение открыто! Подписка на {len(selected_symbols)} пар...")
    
    # Подписываемся на все пары (пакетами по 10, чтобы не превысить лимиты)
    batch_size = 10
    total_batches = (len(selected_symbols) + batch_size - 1) // batch_size
    
    for i in range(0, len(selected_symbols), batch_size):
        batch = selected_symbols[i:i+batch_size]
        
        for symbol in batch:
            subscribe_msg = {
                "op": "subscribe",
                "args": [{
                    "instType": "usdt-futures",
                    "topic": "books5",
                    "symbol": symbol
                }]
            }
            ws.send(json.dumps(subscribe_msg))
            time.sleep(0.1)  # Небольшая пауза между подписками
        
        batch_num = i // batch_size + 1
        print(f"📡 Отправлена подписка для {len(batch)} пар (batch {batch_num}/{total_batches})")
        time.sleep(0.5)  # Пауза между батчами

def send_ping(ws):
    while True:
        time.sleep(25)
        try:
            ws.send("ping")
        except:
            break

# ==================== СТАТИСТИКА ====================
def print_stats():
    while True:
        time.sleep(60)  # Каждую минуту
        try:
            conn = sqlite3.connect(DB_FILE)
            c = conn.cursor()
            
            hour_ago = int((datetime.now() - timedelta(hours=1)).timestamp() * 1000)
            c.execute('''
                SELECT COUNT(DISTINCT symbol), COUNT(*) 
                FROM spreads_bitget 
                WHERE timestamp > ?
            ''', (hour_ago,))
            symbols_count, total_count = c.fetchone()
            
            # Получаем последнюю запись
            c.execute('''
                SELECT symbol, bid, ask, spread_percent, datetime
                FROM spreads_bitget 
                ORDER BY timestamp DESC 
                LIMIT 1
            ''')
            last = c.fetchone()
            
            conn.close()
            
            print(f"📊 Статистика за час: {symbols_count} пар, {total_count} записей")
            if last:
                print(f"   Последняя запись: {last[0]} Bid={last[1]} Ask={last[2]} Spread={last[3]:.4f}% в {last[4]}")
            
        except Exception as e:
            print(f"⚠️ Ошибка статистики: {e}")

# ==================== ЗАПУСК ====================
if __name__ == "__main__":
    print("=" * 60)
    print("📈 МОНИТОРИНГ СПРЕДА BITGET (ВСЕ ФЬЮЧЕРСНЫЕ ПАРЫ)")
    print("=" * 60)
    
    # Получаем ВСЕ пары
    all_symbols = get_all_futures_symbols()
    
    if not all_symbols:
        print("❌ Не удалось получить список пар. Использую стандартные...")
        all_symbols = ['BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'XRPUSDT', 'ADAUSDT']
    
    # Используем ВСЕ пары
    selected_symbols = all_symbols
    print(f"💰 Выбрано ВСЕ {len(selected_symbols)} фьючерсных пар для мониторинга")
    
    # Проверяем, не слишком ли много пар
    if len(selected_symbols) > 100:
        print(f"⚠️ ВНИМАНИЕ: {len(selected_symbols)} пар может быть слишком много для одного соединения!")
        print("   Рекомендуется ограничить количество пар до 100 для стабильной работы.")
        print("   Если вы хотите продолжить, введите 'yes' или нажмите Ctrl+C для остановки:")
        
        user_input = input(">>> ").strip().lower()
        if user_input != 'yes':
            print("🛑 Остановка по запросу пользователя.")
            exit(0)
    
    # Инициализация БД
    init_db()
    clean_old_data()
    
    # WebSocket
    ws_app = WebSocketApp(WS_URL,
                          on_open=on_open,
                          on_message=on_message,
                          on_error=on_error,
                          on_close=on_close)
    
    # Поток для ping
    ping_thread = threading.Thread(target=send_ping, args=(ws_app,), daemon=True)
    ping_thread.start()
    
    # Поток для статистики
    stats_thread = threading.Thread(target=print_stats, daemon=True)
    stats_thread.start()
    
    print(f"🔄 Подключение к Bitget... (всего {len(selected_symbols)} пар)")
    
    # Автоматическое переподключение при обрыве
    while True:
        try:
            ws_app.run_forever()
        except Exception as e:
            print(f"❌ Ошибка соединения: {e}")
            print("🔄 Переподключение через 5 секунд...")
            time.sleep(5)