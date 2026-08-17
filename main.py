#!/usr/bin/env python3

import sys
import asyncio
import threading
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer

from gui.main_window import MainWindow
from config import API_CONFIG, check_config


class QtAsyncApplication:
    """Асинхронное приложение Qt с loop в отдельном потоке"""
    
    def __init__(self):
        self.app = QApplication(sys.argv)
        
        try:
            check_config()
        except:
            pass
        
        # Создаем event loop
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        
        # Инициализация терминала
        bybit_config = API_CONFIG["bybit"]
        mexc_config = API_CONFIG["mexc"]
        binance_config = API_CONFIG["binance"]
        bingx_config = API_CONFIG["bingx"]
        self.window = MainWindow(
            bybit_api_key=bybit_config["api_key"],
            bybit_api_secret=bybit_config["api_secret"],
            bybit_testnet=bybit_config["testnet"],
            mexc_api_key=mexc_config["api_key"],
            mexc_api_secret=mexc_config["api_secret"],
            binance_api_key=binance_config["api_key"],
            binance_api_secret=binance_config["api_secret"],
            binance_testnet=binance_config["testnet"],
            bingx_api_key=bingx_config["api_key"],
            bingx_api_secret=bingx_config["api_secret"],
            bingx_testnet=bingx_config["testnet"],
        )
        
        # Передаем event loop в терминал
        self.window.terminal.set_loop(self.loop)
        
        # Запускаем loop в отдельном потоке
        self.thread = threading.Thread(target=self._run_loop, daemon=True)
        self.thread.start()
        
        # Ждем запуска loop
        self._wait_for_loop()
        
        # Запускаем терминал в loop
        self._run_async(self.window.terminal.start())
        
        # Разблокируем UI
        self.window.set_ready(True)
        
        # Таймер для обработки сигналов из asyncio
        self.timer = QTimer()
        self.timer.timeout.connect(self._process_async)
        self.timer.start(10)
    
    def _run_loop(self):
        """Запуск event loop в отдельном потоке"""
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()
    
    def _wait_for_loop(self, timeout=5):
        """Ожидание запуска loop"""
        import time
        start = time.time()
        while not self.loop.is_running():
            if time.time() - start > timeout:
                raise RuntimeError("Event loop did not start")
            time.sleep(0.01)
        print("✅ Event loop is running")
    
    def _run_async(self, coro):
        """Запуск корутины в loop из любого потока"""
        return asyncio.run_coroutine_threadsafe(coro, self.loop)
    
    def _process_async(self):
        """Обработка asyncio событий из GUI"""
        pass
    
    def run(self):
        self.window.show()
        return self.app.exec()


def main():
    app = QtAsyncApplication()
    sys.exit(app.run())


if __name__ == "__main__":
    main()