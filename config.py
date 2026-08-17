"""Configuration for Arbitrage Terminal."""
import os
from pathlib import Path


def _load_local_env():
    """Load .env next to config.py without requiring python-dotenv.

    Existing process environment variables always win over values from .env.
    This is important because the terminal is often launched from another
    working directory on Windows.
    """
    env_path = Path(__file__).resolve().parent / ".env"
    if not env_path.is_file():
        return

    try:
        for raw_line in env_path.read_text(encoding="utf-8-sig").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip()
            if not key:
                continue
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            os.environ.setdefault(key, value)
        print(f"🔐 .env loaded: {env_path}")
    except Exception as exc:
        print(f"⚠️ Could not read .env: {exc}")


_load_local_env()

API_CONFIG = {
    "bybit": {
        "api_key": os.getenv("BYBIT_API_KEY", ""),
        "api_secret": os.getenv("BYBIT_API_SECRET", ""),
        "testnet": os.getenv("BYBIT_TESTNET", "false").lower() == "true",
    },
    "mexc": {
        "api_key": os.getenv("MEXC_API_KEY", ""),
        "api_secret": os.getenv("MEXC_API_SECRET", ""),
        "testnet": False,
    },
    "binance": {
        "api_key": os.getenv("BINANCE_API_KEY", ""),
        "api_secret": os.getenv("BINANCE_API_SECRET", ""),
        "testnet": os.getenv("BINANCE_TESTNET", "false").lower() == "true",
    },
    "bingx": {
        "api_key": os.getenv("BINGX_API_KEY", ""),
        "api_secret": os.getenv("BINGX_SECRET_KEY", os.getenv("BINGX_API_SECRET", "")),
        "testnet": os.getenv("BINGX_TESTNET", "false").lower() == "true",
    },
}

TRADING_CONFIG = {
    "max_position_usd": 100.0,
    "min_position_usd": 5.0,
    "trade_margin_usd": 1.0,
    "leverage": 5,
    "max_slippage": 0.5,
    "order_timeout": 10,
    "retry_count": 3,
    "retry_delay": 1,
}

DEFAULT_CARD_SETTINGS = {
    "open_spread": 0.7,
    "open_confirm_ticks": 1,
    "close_spread": 0.2,
    "close_confirm_ticks": 1,
    "trailing_drawdown": 0.0,
    "stop_loss": 0.0,
    "cooldown_seconds": 10,
    "max_hold_seconds": 300,
    "order_size": 0.001,
}

GUI_CONFIG = {"theme":"dark", "update_interval":500, "max_cards_per_row":4, "chart_max_points":100, "show_funding":True}
LOG_CONFIG = {"level":"INFO", "file":"arbitrage.log", "max_size_mb":10, "backup_count":3, "console":True}
SIGNAL_MIN_SPREAD=0.30
SIGNAL_MIN_NET_SPREAD=0.20
SIGNAL_COOLDOWN_SECONDS=5
SIGNAL_SYMBOL_LIMIT=30
SIGNAL_REFRESH_SECONDS=300
SIGNAL_POPUP_SECONDS=0

# Binance USDⓈ-M Futures VIP0 taker fee is 0.05%.
# Existing terminal defaults: Bybit 0.055%, MEXC 0.06%.
SIGNAL_TAKER_FEES = {
    "bybit": 0.055,
    "mexc": 0.060,
    "binance": 0.050,
}

def check_config():
    errors=[]
    for exchange,cfg in API_CONFIG.items():
        if not cfg["api_key"] or not cfg["api_secret"]:
            errors.append(f"❌ {exchange.upper()}: API credentials not configured")
    if errors:
        print("="*60)
        print("⚠️ CREDENTIALS NOT CONFIGURED")
        for e in errors: print("  "+e)
        print("Set BYBIT_API_KEY/BYBIT_API_SECRET, MEXC_API_KEY/MEXC_API_SECRET, BINANCE_API_KEY/BINANCE_API_SECRET, and BINGX_API_KEY/BINGX_SECRET_KEY in the environment/.env")
        print("="*60)
        return False
    for exchange,cfg in API_CONFIG.items():
        if not cfg["testnet"]: print(f"⚠️ {exchange.upper()} in REAL mode")
    return True


# Market-data/history server used by Pair Finder. The GUI never scans local history.
HISTORY_SERVER_URL = os.getenv("HISTORY_SERVER_URL", "http://127.0.0.1:8000").rstrip("/")
