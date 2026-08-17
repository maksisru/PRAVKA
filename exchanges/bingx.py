"""
BingX USDT-M Perpetual Futures connector.

Архитектура:

1. @bookTicker
   ----------------
   Используется ТОЛЬКО ДЛЯ ДИАГНОСТИКИ.
   НЕ используется для карточки!

2. @depth20@500ms
   ----------------
   Используется ДЛЯ ВСЕГО:
       - best BID (максимальная цена)
       - best ASK (минимальная цена)
       - полный TOP-20 стакан
       - карточка терминала

3. КРИТИЧЕСКИ ВАЖНО:
   BingX присылает bids НЕ в порядке убывания!
   Поэтому мы всегда ищем МАКСИМАЛЬНЫЙ BID и МИНИМАЛЬНЫЙ ASK.

4. Если depth отсутствует:
       get_best_bid_ask() -> None

   Никаких:
       BID = 0
       ASK = 0
   и никакой подмены depth bookTicker.

5. При reconnect:
       depth subscriptions восстанавливаются.
       orderbooks очищаются.
"""

import asyncio
import gzip
import json
import logging
import time
import uuid

from datetime import datetime
from typing import (
    Any,
    Callable,
    Dict,
    List,
    Optional,
    Set,
    Tuple,
)

import aiohttp

from .base import BaseExchange


logger = logging.getLogger(__name__)


# ------------------------------------------------------------------
# Local market-data model
# ------------------------------------------------------------------
from dataclasses import dataclass


@dataclass
class MarketData:
    exchange: str
    symbol: str
    bid: float
    ask: float
    funding_rate: float = 0.0
    timestamp: Optional[datetime] = None


class BingXExchange(BaseExchange):
    """
    BingX USDT-M perpetual futures.

    ВАЖНО:

    Для BID/ASK используем ТОЛЬКО depth.
    bookTicker НЕ ИСПОЛЬЗУЕТСЯ для карточки.
    """

    # ==========================================================
    # URL
    # ==========================================================

    WS_URL = "wss://open-api-swap.bingx.com/swap-market"

    REST_URL = "https://open-api.bingx.com"

    # ==========================================================
    # DEPTH
    # ==========================================================

    DEPTH_LEVELS = 20

    DEPTH_INTERVAL = "500ms"

    # ==========================================================
    # TIMINGS
    # ==========================================================

    PING_INTERVAL = 15

    RECONNECT_DELAY = 3

    REQUEST_TIMEOUT = 10

    # ==========================================================
    # INIT
    # ==========================================================

    def __init__(
        self,
        api_key: str = "",
        api_secret: str = "",
    ):
        super().__init__("BingX")

        self.api_key = api_key
        self.api_secret = api_secret

        # ======================================================
        # WEBSOCKET
        # ======================================================

        self.ws: Optional[
            aiohttp.ClientWebSocketResponse
        ] = None

        self.session: Optional[
            aiohttp.ClientSession
        ] = None

        self.ws_running = False

        self._is_listening = False

        self._message_task: Optional[
            asyncio.Task
        ] = None

        self._reconnect_lock = asyncio.Lock()

        # ======================================================
        # SUBSCRIPTIONS
        # ======================================================

        self.subscribed_symbols: Set[str] = set()

        self._depth_subscriptions: Set[str] = set()

        self._subscription_counter = 0

        # ======================================================
        # ORDER BOOK
        #
        # ИСТОЧНИК:
        # @depth20@500ms
        # ======================================================

        self.full_orderbooks: Dict[
            str,
            Dict[str, Dict[float, float]],
        ] = {}

        self.orderbooks: Dict[
            str,
            Dict[str, Any],
        ] = {}

        # ======================================================
        # TICKERS
        # ======================================================

        self.tickers: Dict[
            str,
            Dict[str, Any],
        ] = {}

        # ======================================================
        # FUNDING
        # ======================================================

        self.funding_rates: Dict[
            str,
            float,
        ] = {}

        self._funding_info: Dict[
            str,
            Dict[str, Any],
        ] = {}

        # ======================================================
        # INSTRUMENTS
        # ======================================================

        self.instruments: List[str] = []

        # ======================================================
        # LISTENERS
        # ======================================================

        self.listeners: Set[
            Callable
        ] = set()

        # ======================================================
        # DEBUG / STATS
        # ======================================================

        self._last_message_time: Optional[
            float
        ] = None

        # ======================================================
        # HARD WEBSOCKET DIAGNOSTICS
        # ======================================================

        self._ws_rx_messages = 0
        self._ws_rx_text = 0
        self._ws_rx_binary = 0
        self._ws_rx_ping = 0
        self._ws_rx_pong = 0
        self._ws_rx_json = 0
        self._ws_rx_gzip = 0
        self._ws_rx_decode_errors = 0
        self._ws_rx_empty = 0
        self._ws_rx_last_type = None
        self._ws_rx_last_size = 0
        self._ws_rx_last_preview = ''
        self._ws_tx_messages = 0
        self._ws_sub_ok = 0
        self._ws_sub_errors = 0

        self._depth_messages = 0

        self._ticker_messages = 0

        self._parse_errors: Dict[
            str,
            int,
        ] = {}

        self._crossed_books: Dict[
            str,
            int,
        ] = {}

        self._last_book_signature: Dict[
            str,
            Tuple,
        ] = {}

    # ==========================================================
    # SYMBOL CONVERSION
    # ==========================================================

    @staticmethod
    def _normalize_symbol(
        symbol: str,
    ) -> str:
        """
        BingX/local -> canonical.

        BTC-USDT
        BTC_USDT
        BTC/USDT
        BTCUSDT

        -> BTCUSDT
        """

        if not symbol:
            return ""

        return (
            str(symbol)
            .upper()
            .replace("-", "")
            .replace("_", "")
            .replace("/", "")
            .replace(" ", "")
            .strip()
        )

    @staticmethod
    def _exchange_format_symbol(
        symbol: str,
    ) -> str:
        """
        Canonical -> BingX.

        BTCUSDT -> BTC-USDT
        """

        symbol = (
            str(symbol)
            .upper()
            .replace("-", "")
            .replace("_", "")
            .replace("/", "")
            .replace(" ", "")
            .strip()
        )

        quote_assets = (
            "USDT",
            "USDC",
            "BUSD",
        )

        for quote in quote_assets:

            if symbol.endswith(quote):

                base = symbol[
                    :-len(quote)
                ]

                if base:
                    return (
                        f"{base}-{quote}"
                    )

        return symbol

    def to_canonical(
        self,
        symbol: str,
    ) -> str:

        return self._normalize_symbol(
            symbol
        )

    def to_local(
        self,
        symbol: str,
    ) -> str:

        return self._exchange_format_symbol(
            symbol
        )

    # ==========================================================
    # SUBSCRIPTION SYMBOL
    # ==========================================================

    def _depth_channel(
        self,
        symbol: str,
    ) -> str:
        """
        Example:

            XRPUSDT
            ->
            XRP-USDT@depth20@500ms
        """

        local_symbol = (
            self._exchange_format_symbol(
                symbol
            )
        )

        interval = (
            self._depth_interval_for_symbol(
                symbol
            )
        )

        return (
            f"{local_symbol}"
            f"@depth{self.DEPTH_LEVELS}"
            f"@{interval}"
        )

    def _depth_interval_for_symbol(
        self,
        symbol: str,
    ) -> str:
        """
        BingX:

        BTC-USDT / ETH-USDT:
            200ms

        Остальные:
            500ms
        """

        symbol = self._normalize_symbol(
            symbol
        )

        if symbol in {
            "BTCUSDT",
            "ETHUSDT",
        }:
            return "200ms"

        return "500ms"

    # ==========================================================
    # LISTENERS
    # ==========================================================

    def add_listener(
        self,
        callback: Callable,
    ):
        if callback:
            self.listeners.add(
                callback
            )

    def remove_listener(
        self,
        callback: Callable,
    ):
        self.listeners.discard(
            callback
        )

    def _notify(
        self,
        symbol: str,
    ):
        """
        Ошибка listener не должна
        остановить WebSocket.
        """

        for callback in list(
            self.listeners
        ):

            try:

                callback(
                    "bingx",
                    symbol,
                )

            except Exception:

                logger.exception(
                    "BingX listener error: %s",
                    symbol,
                )

    # ==========================================================
    # CONNECTION
    # ==========================================================

    async def connect_ws(
        self,
    ):
        """
        BaseExchange compatibility.

        Создаёт WS-соединение.
        """

        return await self.connect()

    async def connect(
        self,
    ) -> bool:
        """
        Connect to BingX WebSocket.
        """

        async with self._reconnect_lock:

            if (
                self.ws is not None
                and not self.ws.closed
                and self.ws_running
            ):
                return True

            try:

                # ------------------------------------------------
                # SESSION
                # ------------------------------------------------

                if (
                    self.session is None
                    or self.session.closed
                ):

                    timeout = (
                        aiohttp.ClientTimeout(
                            total=None,
                            connect=(
                                self.REQUEST_TIMEOUT
                            ),
                            sock_connect=(
                                self.REQUEST_TIMEOUT
                            ),
                            sock_read=None,
                        )
                    )

                    self.session = (
                        aiohttp.ClientSession(
                            timeout=timeout,
                        )
                    )

                # ------------------------------------------------
                # CLOSE OLD WS
                # ------------------------------------------------

                if self.ws:

                    try:
                        await self.ws.close()
                    except Exception:
                        pass

                    self.ws = None

                # ------------------------------------------------
                # CONNECT
                # ------------------------------------------------

                logger.info(
                    "BingX connecting: %s",
                    self.WS_URL,
                )

                print(
                    "🔌 BingX connecting: "
                    f"{self.WS_URL}"
                )

                self.ws = (
                    await self.session.ws_connect(
                        self.WS_URL,
                        heartbeat=None,
                        autoping=False,
                        compress=0,
                    )
                )

                self.ws_running = True

                self._is_listening = True

                self._last_message_time = (
                    time.monotonic()
                )

                print(
                    "✅ BingX WebSocket connected"
                )

                print(
                    "🧪 BingX WS SOCKET DIAG: "
                    f"closed={self.ws.closed} "
                    f"compress={getattr(self.ws, 'compress', None)} "
                    f"protocol={getattr(self.ws, 'protocol', None)} "
                    f"close_code={getattr(self.ws, 'close_code', None)}"
                )

                logger.info(
                    "BingX WebSocket connected"
                )

                # ------------------------------------------------
                # MESSAGE HANDLER
                # ------------------------------------------------

                self._message_task = (
                    asyncio.create_task(
                        self._message_handler()
                    )
                )

                # ------------------------------------------------
                # RESTORE SUBSCRIPTIONS
                # ------------------------------------------------

                symbols = list(
                    self.subscribed_symbols
                )

                for symbol in symbols:

                    try:

                        await (
                            self._send_depth_subscription(
                                symbol
                            )
                        )

                    except Exception:

                        logger.exception(
                            "BingX restore subscription error: %s",
                            symbol,
                        )

                return True

            except Exception as e:

                logger.exception(
                    "BingX connection error"
                )

                print(
                    f"❌ BingX connection error: {e}"
                )

                self.ws_running = False

                self._is_listening = False

                return False

    # ==========================================================
    # DISCONNECT
    # ==========================================================

    async def disconnect(
        self,
    ):
        """
        Full disconnect.
        """

        self.ws_running = False

        self._is_listening = False

        # ------------------------------------------------------
        # MESSAGE TASK
        # ------------------------------------------------------

        current_task = (
            asyncio.current_task()
        )

        if (
            self._message_task
            and self._message_task
            is not current_task
        ):

            self._message_task.cancel()

            try:

                await self._message_task

            except asyncio.CancelledError:
                pass

            except Exception:
                pass

        self._message_task = None

        # ------------------------------------------------------
        # WEBSOCKET
        # ------------------------------------------------------

        if self.ws:

            try:

                await self.ws.close()

            except Exception:
                pass

            self.ws = None

        # ------------------------------------------------------
        # SESSION
        # ------------------------------------------------------

        if self.session:

            try:

                await self.session.close()

            except Exception:
                pass

            self.session = None

        print(
            "🔌 BingX disconnected"
        )

    # ==========================================================
    # SUBSCRIPTION ID
    # ==========================================================

    def _next_subscription_id(
        self,
    ) -> str:
        """
        UUID используется для совместимости
        с актуальной документацией BingX.
        """

        self._subscription_counter += 1

        return str(
            uuid.uuid4()
        )

    # ==========================================================
    # DEPTH SUBSCRIPTION
    # ==========================================================

    async def _send_depth_subscription(
        self,
        symbol: str,
    ):
        """
        Подписка на TOP-20 depth.

        XRP:

            XRP-USDT@depth20@500ms

        BTC:

            BTC-USDT@depth20@200ms
        """

        if (
            not self.ws
            or self.ws.closed
        ):
            return

        symbol = self._normalize_symbol(
            symbol
        )

        data_type = (
            self._depth_channel(
                symbol
            )
        )

        message = {
            "id": self._next_subscription_id(),
            "reqType": "sub",
            "dataType": data_type,
        }

        await self.ws.send_json(
            message
        )

        self._ws_tx_messages += 1

        print(
            "📤 BingX WS TX SUB DEPTH: "
            f"{json.dumps(message, ensure_ascii=False)}"
        )

        self._depth_subscriptions.add(
            symbol
        )

        print(
            f"📡 BingX SUB DEPTH -> "
            f"{data_type}"
        )

    # ==========================================================
    # SUBSCRIBE
    # ==========================================================

    async def subscribe(
        self,
        symbol: str,
    ):
        """
        Подписать один символ на depth.
        """

        symbol = self._normalize_symbol(
            symbol
        )

        if not symbol:
            return

        # Сохраняем даже если WS отключён.
        self.subscribed_symbols.add(
            symbol
        )

        if (
            not self.ws
            or self.ws.closed
        ):
            return

        try:

            await (
                self._send_depth_subscription(
                    symbol
                )
            )

        except Exception as e:

            logger.exception(
                "BingX subscribe error: %s",
                symbol,
            )

            print(
                "❌ BingX subscribe error "
                f"{symbol}: {e}"
            )

    # ==========================================================
    # BASE INTERFACE
    # ==========================================================

    async def subscribe_orderbook(
        self,
        symbols: List[str],
    ):
        """
        BaseExchange compatibility.
        """

        for symbol in symbols:

            await self.subscribe(
                symbol
            )

    # ==========================================================
    # UNSUBSCRIBE
    # ==========================================================

    async def unsubscribe(
        self,
        symbol: str,
    ):
        """

        Отписка от depth.
        """

        symbol = self._normalize_symbol(
            symbol
        )

        if not symbol:
            return

        self.subscribed_symbols.discard(
            symbol
        )

        self._depth_subscriptions.discard(
            symbol
        )

        if (
            not self.ws
            or self.ws.closed
        ):
            return

        try:

            # --------------------------------------------------
            # DEPTH
            # --------------------------------------------------

            depth_message = {
                "id": self._next_subscription_id(),
                "reqType": "unsub",
                "dataType": (
                    self._depth_channel(
                        symbol
                    )
                ),
            }

            await self.ws.send_json(
                depth_message
            )

            print(
                "📡 BingX UNSUB DEPTH -> "
                f"{depth_message['dataType']}"
            )

        except Exception as e:

            logger.exception(
                "BingX unsubscribe error: %s",
                symbol,
            )

    # ==========================================================
    # HEARTBEAT
    # ==========================================================

    async def _send_pong(
        self,
    ):
        """
        BingX Swap server sends exact string:

            Ping

        Client must answer:

            Pong
        """

        if (
            not self.ws
            or self.ws.closed
        ):
            return

        try:

            await self.ws.send_str(
                "Pong"
            )

        except Exception as e:

            logger.debug(
                "BingX pong error: %s",
                e,
            )

    # ==========================================================
    # MESSAGE HANDLER
    # ==========================================================

    async def _message_handler(
        self,
    ):
        """
        Единственный consumer WebSocket.

        ВАЖНО:
        BingX Swap WebSocket возвращает market-data сообщения
        в GZIP/BINARY формате. Поэтому здесь мы НЕ предполагаем,
        что входящий frame является TEXT.

        HARD DIAGNOSTICS:
        каждое входящее сообщение сначала печатается как raw frame,
        затем декодируется и передаётся в dispatcher.
        """


        while self.ws_running:

            try:

                if (
                    not self.ws
                    or self.ws.closed
                ):
                    break

                message = await self.ws.receive()

                self._last_message_time = (
                    time.monotonic()
                )

                self._ws_rx_messages += 1
                self._ws_rx_last_type = str(message.type)

                # ==================================================
                # HARD RAW DIAGNOSTIC
                # ==================================================


                # ==================================================
                # CLOSED
                # ==================================================

                if (
                    message.type
                    == aiohttp.WSMsgType.CLOSED
                ):


                    logger.warning(
                        "BingX WebSocket closed: code=%s",
                        getattr(
                            self.ws,
                            "close_code",
                            None,
                        ),
                    )

                    break

                # ==================================================
                # ERROR
                # ==================================================

                if (
                    message.type
                    == aiohttp.WSMsgType.ERROR
                ):


                    logger.warning(
                        "BingX WebSocket error: %s",
                        self.ws.exception()
                        if self.ws
                        else None,
                    )

                    break

                # ==================================================
                # TEXT FRAME
                # ==================================================

                if (
                    message.type
                    == aiohttp.WSMsgType.TEXT
                ):

                    self._ws_rx_text += 1

                    text = str(message.data)

                    self._ws_rx_last_size = len(text)
                    self._ws_rx_last_preview = text[:500]


                    # --------------------------------------------------
                    # HEARTBEAT
                    # --------------------------------------------------

                    if text in {
                        "Ping",
                        "ping",
                    }:

                        self._ws_rx_ping += 1


                        await self._send_pong()
                        continue

                    if text in {
                        "Pong",
                        "pong",
                    }:

                        self._ws_rx_pong += 1


                        continue

                    # --------------------------------------------------
                    # JSON TEXT
                    # --------------------------------------------------

                    try:
                        data = json.loads(text)

                        if isinstance(data, dict):
                            self._ws_rx_json += 1


                            await self._handle_message(data)

                    except Exception as e:

                        self._ws_rx_decode_errors += 1


                    continue

                # ==================================================
                # BINARY FRAME
                # ==================================================

                if (
                    message.type
                    == aiohttp.WSMsgType.BINARY
                ):

                    self._ws_rx_binary += 1

                    raw = bytes(message.data)

                    self._ws_rx_last_size = len(raw)

                    preview_hex = raw[:64].hex(" ")
                    preview_ascii = raw[:64].decode(
                        "utf-8",
                        errors="replace",
                    )

                    self._ws_rx_last_preview = preview_hex



                    # --------------------------------------------------
                    # GZIP DETECTION
                    # --------------------------------------------------

                    is_gzip = (
                        len(raw) >= 2
                        and raw[0] == 0x1F
                        and raw[1] == 0x8B
                    )


                    if is_gzip:
                        self._ws_rx_gzip += 1

                    # --------------------------------------------------
                    # DECODE
                    # --------------------------------------------------

                    data, decoded_text = (
                        self._decode_binary_diagnostic(raw)
                    )

                    if data is None:

                        self._ws_rx_decode_errors += 1


                        continue

                    # --------------------------------------------------
                    # HEARTBEAT
                    # --------------------------------------------------

                    if data.get("_ping"):

                        self._ws_rx_ping += 1


                        await self._send_pong()
                        continue

                    if data.get("_pong"):

                        self._ws_rx_pong += 1


                        continue

                    # --------------------------------------------------
                    # JSON MESSAGE
                    # --------------------------------------------------

                    self._ws_rx_json += 1



                    await self._handle_message(data)
                    continue

                # ==================================================
                # OTHER FRAME TYPES
                # ==================================================


            except asyncio.CancelledError:


                break

            except Exception as e:


                logger.exception(
                    "BingX receive error"
                )

                await asyncio.sleep(1)

        self._is_listening = False


        # ----------------------------------------------------------
        # RECONNECT
        # ----------------------------------------------------------

        if self.ws_running:


            await self._reconnect()

    # ==========================================================
    # TEXT DECODE
    # ==========================================================

    @staticmethod
    def _decode_text(
        text: str,
    ) -> Optional[dict]:
        """
        JSON text -> dict.
        """

        if not text:
            return None

        try:

            data = json.loads(
                text
            )

            if isinstance(
                data,
                dict,
            ):
                return data

        except Exception as e:

            logger.debug(
                "BingX JSON decode error: %s",
                e,
            )

        return None

    # ==========================================================
    # BINARY DECODE
    # ==========================================================

    @staticmethod
    def _decode_binary_diagnostic(
        data: bytes,
    ) -> Tuple[Optional[dict], Optional[str]]:
        """
        Hard decoder for BingX binary frames.

        Returns:
            (decoded_dict, decoded_text)

        Supports:
            - GZIP JSON
            - plain JSON bytes
            - GZIP/plain Ping
            - GZIP/plain Pong
        """

        try:

            raw = bytes(data)

            # --------------------------------------------------
            # GZIP
            # --------------------------------------------------

            if (
                len(raw) >= 2
                and raw[0] == 0x1F
                and raw[1] == 0x8B
            ):

                try:
                    raw = gzip.decompress(raw)

                except Exception as gzip_error:


                    # Some servers/proxies can expose a valid gzip
                    # stream that needs a zlib fallback.
                    try:
                        import zlib

                        raw = zlib.decompress(
                            data,
                            16 + zlib.MAX_WBITS,
                        )


                    except Exception as zlib_error:


                        return None, None

            # --------------------------------------------------
            # UTF-8
            # --------------------------------------------------

            text = raw.decode(
                "utf-8",
                errors="replace",
            )

            # --------------------------------------------------
            # HEARTBEAT
            # --------------------------------------------------

            if text in {
                "Ping",
                "ping",
            }:

                return {
                    "_ping": True,
                }, text

            if text in {
                "Pong",
                "pong",
            }:

                return {
                    "_pong": True,
                }, text

            # --------------------------------------------------
            # JSON
            # --------------------------------------------------

            result = json.loads(text)

            if isinstance(result, dict):
                return result, text


            return None, text

        except Exception as e:


            logger.debug(
                "BingX binary decode error: %s",
                e,
            )

            return None, None

    @staticmethod
    def _decode_binary(
        data: bytes,
    ) -> Optional[dict]:
        """
        Compatibility wrapper around the diagnostic decoder.
        """

        result, _ = (
            BingXExchange._decode_binary_diagnostic(
                data
            )
        )

        return result

    # ==========================================================
    # MESSAGE DISPATCH - ИСПРАВЛЕННЫЙ
    # ==========================================================

    async def _handle_message(
        self,
        data: dict,
    ):
        """
        BingX dispatcher.

        Порядок принципиально важен:

            dataType -> market data
            code     -> subscription/API response

        Нельзя отбрасывать market-data сообщение
        только потому, что внутри него присутствует code=0.
        """

        try:

            data_type = str(
                data.get("dataType", "")
            )

            # ==================================================
            # INTERNAL PING / PONG
            # ==================================================

            if data.get("_ping"):
                await self._send_pong()
                return

            if data.get("_pong"):
                return

            # ==================================================
            # MARKET DATA
            #
            # ЭТО ПРОВЕРЯЕМ ДО code.
            # ==================================================

            if "@depth" in data_type:

                await self._handle_depth(data)
                return

            if "@ticker" in data_type:

                self._handle_ticker(data)
                return

            # ==================================================
            # SUBSCRIPTION / API RESPONSE
            #
            # Только если это НЕ market-data сообщение.
            # ==================================================

            code = data.get("code")

            if code is not None:

                try:
                    code_int = int(code)
                except Exception:
                    code_int = -1

                if code_int == 0:

                    self._ws_sub_ok += 1

                    print(
                        "✅ BingX SUB RESPONSE OK: "
                        f"{json.dumps(data, ensure_ascii=False)}"
                    )

                else:

                    self._ws_sub_errors += 1

                    print(
                        "❌ BingX SUB RESPONSE ERROR: "
                        f"{json.dumps(data, ensure_ascii=False)}"
                    )

                    logger.warning(
                        "BingX subscription/API error: %s",
                        data,
                    )

                return

            # ==================================================
            # UNKNOWN
            # ==================================================

            logger.debug(
                "BingX unknown message: %s",
                data,
            )

        except Exception:

            logger.exception(
                "BingX message handling error"
            )

    # ==========================================================
    # DEPTH - ОСНОВНОЙ ИСТОЧНИК ДАННЫХ (С ДИАГНОСТИКОЙ)
    # ==========================================================

    async def _handle_depth(
        self,
        message: dict,
    ):
        """
        Обрабатывает полный depth20 snapshot.

        КРИТИЧЕСКИ ВАЖНО:
        BingX присылает bids НЕ в порядке убывания!
        Поэтому мы ищем МАКСИМАЛЬНЫЙ BID и МИНИМАЛЬНЫЙ ASK.

        Это ЕДИНСТВЕННЫЙ источник данных для карточки.
        """

        data_type = str(
            message.get(
                "dataType",
                "",
            )
        )

        payload = message.get(
            "data"
        )

        if not isinstance(
            payload,
            dict,
        ):
            return

        # ------------------------------------------------------
        # SYMBOL
        # ------------------------------------------------------

        raw_symbol = (
            payload.get(
                "s"
            )
            or payload.get(
                "symbol"
            )
        )

        if not raw_symbol:

            if "@depth" in data_type:

                raw_symbol = (
                    data_type.split(
                        "@depth",
                        1,
                    )[0]
                )

        symbol = (
            self._normalize_symbol(
                raw_symbol
            )
        )

        if not symbol:
            return

        # ------------------------------------------------------
        # RAW
        # ------------------------------------------------------

        raw_bids = payload.get(
            "bids",
            [],
        )

        raw_asks = payload.get(
            "asks",
            [],
        )

        if not isinstance(
            raw_bids,
            list,
        ):
            raw_bids = []

        if not isinstance(
            raw_asks,
            list,
        ):
            raw_asks = []

        # ------------------------------------------------------
        # ДИАГНОСТИКА (первые 5 уровней)
        # ------------------------------------------------------

        # ------------------------------------------------------
        # PARSE BIDS
        # ------------------------------------------------------

        bids: Dict[
            float,
            float,
        ] = {}

        for level in raw_bids:

            try:

                if (
                    isinstance(
                        level,
                        (
                            list,
                            tuple,
                        ),
                    )
                    and len(level) >= 2
                ):

                    price = float(
                        level[0]
                    )

                    quantity = float(
                        level[1]
                    )

                elif isinstance(
                    level,
                    dict,
                ):

                    price = float(
                        level.get(
                            "p",
                            level.get(
                                "price",
                                0,
                            ),
                        )
                    )

                    quantity = float(
                        level.get(
                            "v",
                            level.get(
                                "q",
                                level.get(
                                    "qty",
                                    0,
                                ),
                            ),
                        )
                    )

                else:

                    continue

                if (
                    price <= 0
                    or quantity < 0
                ):
                    continue

                bids[
                    price
                ] = quantity

            except (
                TypeError,
                ValueError,
            ):

                self._parse_errors[
                    symbol
                ] = (
                    self._parse_errors.get(
                        symbol,
                        0,
                    )
                    + 1
                )

        # ------------------------------------------------------
        # PARSE ASKS
        # ------------------------------------------------------

        asks: Dict[
            float,
            float,
        ] = {}

        for level in raw_asks:

            try:

                if (
                    isinstance(
                        level,
                        (
                            list,
                            tuple,
                        ),
                    )
                    and len(level) >= 2
                ):

                    price = float(
                        level[0]
                    )

                    quantity = float(
                        level[1]
                    )

                elif isinstance(
                    level,
                    dict,
                ):

                    price = float(
                        level.get(
                            "p",
                            level.get(
                                "price",
                                0,
                            ),
                        )
                    )

                    quantity = float(
                        level.get(
                            "v",
                            level.get(
                                "q",
                                level.get(
                                    "qty",
                                    0,
                                ),
                            ),
                        )
                    )

                else:

                    continue

                if (
                    price <= 0
                    or quantity < 0
                ):
                    continue

                asks[
                    price
                ] = quantity

            except (
                TypeError,
                ValueError,
            ):

                self._parse_errors[
                    symbol
                ] = (
                    self._parse_errors.get(
                        symbol,
                        0,
                    )
                    + 1
                )

        # ------------------------------------------------------
        # EMPTY
        # ------------------------------------------------------

        if not bids or not asks:

            logger.debug(
                "BingX depth empty: %s "
                "bids=%s asks=%s",
                symbol,
                len(bids),
                len(asks),
            )

            return

        # ======================================================
        # ✅ КРИТИЧЕСКОЕ ИСПРАВЛЕНИЕ:
        # ИЩЕМ МАКСИМАЛЬНЫЙ BID И МИНИМАЛЬНЫЙ ASK
        # ======================================================

        best_bid = max(bids.keys())
        best_bid_qty = bids[best_bid]

        best_ask = min(asks.keys())
        best_ask_qty = asks[best_ask]

        # ------------------------------------------------------
        # CROSSED
        # ------------------------------------------------------

        is_crossed = (
            best_bid >= best_ask
            and best_bid > 0
            and best_ask > 0
        )

        if is_crossed:

            logger.warning(
                "⚠️ BingX crossed depth "
                "%s: BID=%s ASK=%s",
                symbol,
                best_bid,
                best_ask,
            )

            self._crossed_books[
                symbol
            ] = (
                self._crossed_books.get(
                    symbol,
                    0,
                )
                + 1
            )

        # ------------------------------------------------------
        # TIMESTAMP
        # ------------------------------------------------------

        timestamp = (
            payload.get(
                "T"
            )
            or payload.get(
                "ts"
            )
            or payload.get(
                "timestamp"
            )
            or int(
                time.time() * 1000
            )
        )

        try:

            timestamp = int(
                timestamp
            )

        except Exception:

            timestamp = int(
                time.time() * 1000
            )

        # ------------------------------------------------------
        # СОРТИРУЕМ ДЛЯ ХРАНЕНИЯ
        # ------------------------------------------------------

        sorted_bids = sorted(
            bids.items(),
            key=lambda item: item[0],
            reverse=True,
        )[
            :self.DEPTH_LEVELS
        ]

        sorted_asks = sorted(
            asks.items(),
            key=lambda item: item[0],
        )[
            :self.DEPTH_LEVELS
        ]

        # ------------------------------------------------------
        # SAVE FULL ORDERBOOK
        # ------------------------------------------------------

        bids_dict = dict(
            sorted_bids
        )

        asks_dict = dict(
            sorted_asks
        )

        self.full_orderbooks[
            symbol
        ] = {
            "bids": bids_dict,
            "asks": asks_dict,
        }

        # ------------------------------------------------------
        # TOP-5
        # ------------------------------------------------------

        top5_bids = sorted(
            bids.items(),
            key=lambda x: x[0],
            reverse=True,
        )[:5]

        top5_asks = sorted(
            asks.items(),
            key=lambda x: x[0],
        )[:5]

        # ------------------------------------------------------
        # SAVE DEPTH DATA - ЭТО ОСНОВНОЙ ИСТОЧНИК ДЛЯ КАРТОЧКИ
        # ------------------------------------------------------

        self.orderbooks[
            symbol
        ] = {
            "bid": best_bid,
            "ask": best_ask,
            "bid_qty": best_bid_qty,
            "ask_qty": best_ask_qty,
            "timestamp": timestamp,

            # Полный TOP-20
            "bids": bids_dict,
            "asks": asks_dict,

            # Настоящий TOP-5
            "top5_bids": top5_bids,
            "top5_asks": top5_asks,

            # RAW оставляем только для диагностики
            "raw_bids": raw_bids[:5],
            "raw_asks": raw_asks[:5],

            "is_crossed": is_crossed,
            "source": "depth",
            "data_type": data_type,
        }

        self._depth_messages += 1

        # ------------------------------------------------------
        # DEBUG
        # ------------------------------------------------------

        signature = (
            best_bid,
            best_ask,
            best_bid_qty,
            best_ask_qty,
            len(bids_dict),
            len(asks_dict),
        )

        previous = (
            self._last_book_signature.get(
                symbol
            )
        )

        if signature != previous:
            self._last_book_signature[symbol] = signature

        # ------------------------------------------------------
        # NOTIFY GUI
        # ------------------------------------------------------

        self._notify(
            symbol
        )

    # ==========================================================
    # TICKER
    # ==========================================================

    def _handle_ticker(
        self,
        message: dict,
    ):
        """
        Обрабатывает @ticker.

        Funding rate может присутствовать
        в некоторых версиях ticker payload.
        """

        data_type = str(
            message.get(
                "dataType",
                "",
            )
        )

        payload = message.get(
            "data"
        )

        if not isinstance(
            payload,
            dict,
        ):
            return

        raw_symbol = (
            payload.get(
                "s"
            )
            or payload.get(
                "symbol"
            )
        )

        if not raw_symbol:

            if "@ticker" in data_type:

                raw_symbol = (
                    data_type.split(
                        "@ticker",
                        1,
                    )[0]
                )

        symbol = (
            self._normalize_symbol(
                raw_symbol
            )
        )

        if not symbol:
            return

        self.tickers[
            symbol
        ] = payload

        self._ticker_messages += 1

        # ------------------------------------------------------
        # FUNDING
        # ------------------------------------------------------

        funding = (
            payload.get(
                "r"
            )
            or payload.get(
                "fundingRate"
            )
            or payload.get(
                "lastFundingRate"
            )
        )

        if funding is not None:

            try:

                self.funding_rates[
                    symbol
                ] = float(
                    funding
                )

            except (
                TypeError,
                ValueError,
            ):
                pass

        self._notify(
            symbol
        )

    # ==========================================================
    # GET BEST BID / ASK - ОСНОВНОЙ МЕТОД ДЛЯ КАРТОЧКИ
    # ==========================================================

    def get_best_bid_ask(
        self,
        symbol: str,
    ) -> Optional[
        Dict[str, Any]
    ]:
        """
        КРИТИЧЕСКИЙ МЕТОД ДЛЯ КАРТОЧКИ.

        Использует ТОЛЬКО depth.

        Берёт МАКСИМАЛЬНЫЙ BID и МИНИМАЛЬНЫЙ ASK.

        Если depth отсутствует -> return None.
        """

        symbol = self._normalize_symbol(
            symbol
        )


        if not symbol:
            return None

        # --------------------------------------------------
        # ПОЛУЧАЕМ ИЗ DEPTH (ЕДИНСТВЕННЫЙ ИСТОЧНИК)
        # --------------------------------------------------

        depth_book = self.orderbooks.get(
            symbol
        )


        if not depth_book:
            return None

        bids = depth_book.get("bids", {})
        asks = depth_book.get("asks", {})


        if not bids or not asks:
            return None

        # ✅ Ищем МАКСИМАЛЬНУЮ цену BID
        best_bid = max(bids.keys())
        best_bid_qty = bids[best_bid]

        # ✅ Ищем МИНИМАЛЬНУЮ цену ASK
        best_ask = min(asks.keys())
        best_ask_qty = asks[best_ask]


        if best_bid <= 0 or best_ask <= 0:
            return None

        return {
            "bid": float(best_bid),
            "ask": float(best_ask),
            "bid_qty": float(best_bid_qty),
            "ask_qty": float(best_ask_qty),
            "timestamp": int(
                depth_book.get(
                    "timestamp",
                    0,
                )
            ),
            "source": "depth",
            "is_crossed": (
                float(best_bid)
                >= float(best_ask)
            ),
        }

    # ==========================================================
    # GET ORDERBOOK
    # ==========================================================

    def get_orderbook(
        self,
        symbol: str,
    ) -> Optional[Dict]:

        symbol = self._normalize_symbol(
            symbol
        )

        return self.orderbooks.get(
            symbol
        )

    # ==========================================================
    # CHECK CROSSED
    # ==========================================================

    def is_book_crossed(
        self,
        symbol: str,
    ) -> bool:
        """
        Проверяет depth.
        """

        data = (
            self.get_best_bid_ask(
                symbol
            )
        )

        if not data:
            return False

        return (
            data["bid"]
            >= data["ask"]
        )

    # ==========================================================
    # GET FULL ORDERBOOK
    # ==========================================================

    def get_full_orderbook(
        self,
        symbol: str,
    ) -> Optional[Dict]:

        symbol = self._normalize_symbol(
            symbol
        )

        return (
            self.full_orderbooks.get(
                symbol
            )
        )

    # ==========================================================
    # REST ORDERBOOK
    # ==========================================================

    async def get_orderbook_rest(
        self,
        symbol: str,
        limit: int = 20,
    ) -> Optional[Dict]:

        symbol = self._normalize_symbol(
            symbol
        )

        if not symbol:
            return None

        local_symbol = (
            self._exchange_format_symbol(
                symbol
            )
        )

        try:

            limit = max(
                5,
                min(
                    int(limit),
                    1000,
                ),
            )

        except Exception:

            limit = 20

        url = (
            f"{self.REST_URL}"
            "/openApi/swap/v2/quote/depth"
        )

        params = {
            "symbol": local_symbol,
            "limit": limit,
        }

        try:

            session_created = False

            if (
                self.session is None
                or self.session.closed
            ):

                timeout = (
                    aiohttp.ClientTimeout(
                        total=self.REQUEST_TIMEOUT
                    )
                )

                session = (
                    aiohttp.ClientSession(
                        timeout=timeout
                    )
                )

                session_created = True

            else:

                session = self.session

            try:

                async with session.get(
                    url,
                    params=params,
                ) as response:

                    if (
                        response.status
                        != 200
                    ):
                        return None

                    result = (
                        await response.json(
                            content_type=None
                        )
                    )

            finally:

                if session_created:

                    await session.close()

            if not isinstance(
                result,
                dict,
            ):
                return None

            if result.get(
                "code"
            ) != 0:

                return None

            data = result.get(
                "data"
            )

            if not isinstance(
                data,
                dict,
            ):
                return None

            bids = data.get(
                "bids",
                [],
            )

            asks = data.get(
                "asks",
                [],
            )

            if (
                not bids
                or not asks
            ):
                return None

            # ✅ ИЩЕМ МАКСИМАЛЬНЫЙ BID И МИНИМАЛЬНЫЙ ASK
            best_bid = max(float(level[0]) for level in bids)
            best_bid_qty = float(next(level[1] for level in bids if float(level[0]) == best_bid))

            best_ask = min(float(level[0]) for level in asks)
            best_ask_qty = float(next(level[1] for level in asks if float(level[0]) == best_ask))

            return {
                "bid": best_bid,
                "ask": best_ask,
                "bid_qty": best_bid_qty,
                "ask_qty": best_ask_qty,
                "timestamp": data.get(
                    "ts",
                    int(
                        time.time()
                        * 1000
                    ),
                ),
                "bids": bids[:limit],
                "asks": asks[:limit],
                "source": "rest_depth",
            }

        except Exception as e:

            logger.exception(
                "BingX REST orderbook error "
                "%s: %s",
                symbol,
                e,
            )

            return None

    # ==========================================================
    # FUNDING REST
    # ==========================================================

    async def get_funding_rate_rest(
        self,
        symbol: str,
    ) -> float:

        symbol = self._normalize_symbol(
            symbol
        )

        if not symbol:
            return 0.0

        local_symbol = (
            self._exchange_format_symbol(
                symbol
            )
        )

        url = (
            f"{self.REST_URL}"
            "/openApi/swap/v2/quote/premiumIndex"
        )

        params = {
            "symbol": local_symbol,
        }

        try:

            session_created = False

            if (
                self.session is None
                or self.session.closed
            ):

                timeout = (
                    aiohttp.ClientTimeout(
                        total=self.REQUEST_TIMEOUT
                    )
                )

                session = (
                    aiohttp.ClientSession(
                        timeout=timeout
                    )
                )

                session_created = True

            else:

                session = self.session

            try:

                async with session.get(
                    url,
                    params=params,
                ) as response:

                    if (
                        response.status
                        != 200
                    ):
                        return 0.0

                    result = (
                        await response.json(
                            content_type=None
                        )
                    )

            finally:

                if session_created:

                    await session.close()

            if (
                not isinstance(
                    result,
                    dict,
                )
            ):
                return 0.0

            if result.get(
                "code"
            ) != 0:

                return 0.0

            data = result.get(
                "data"
            )

            if not isinstance(
                data,
                dict,
            ):
                return 0.0

            value = (
                data.get(
                    "lastFundingRate"
                )
                or data.get(
                    "fundingRate"
                )
                or 0
            )

            value = float(
                value
            )

            self.funding_rates[
                symbol
            ] = value

            return value

        except Exception:

            return 0.0

    # ==========================================================
    # FUNDING INFO
    # ==========================================================

    def get_funding_rate(
        self,
        symbol: str,
    ) -> Optional[float]:

        symbol = self._normalize_symbol(
            symbol
        )

        return self.funding_rates.get(
            symbol
        )

    def get_funding_info(
        self,
        symbol: str,
    ) -> Optional[Dict]:

        symbol = self._normalize_symbol(
            symbol
        )

        return self._funding_info.get(
            symbol
        )

    async def get_funding_info_rest(
        self,
        symbol: str,
    ) -> dict:

        symbol = self._normalize_symbol(symbol)
        if not symbol:
            return {"period": 8, "next_time": None}

        local_symbol = self._exchange_format_symbol(symbol)
        url = f"{self.REST_URL}/openApi/swap/v2/quote/premiumIndex"

        try:
            async with self.session.get(url, params={"symbol": local_symbol}) as response:
                if response.status != 200:
                    return {"period": 8, "next_time": None}
                result = await response.json(content_type=None)

            data = result.get("data") if isinstance(result, dict) else None
            if not isinstance(data, dict):
                return {"period": 8, "next_time": None}

            rate = data.get("lastFundingRate") or data.get("fundingRate")
            if rate is not None:
                self.funding_rates[symbol] = float(rate)

            next_time = (
                data.get("nextFundingTime")
                or data.get("nextSettleTime")
                or data.get("nextFundingTimestamp")
            )
            period = int(
                data.get("fundingIntervalHours")
                or data.get("fundingIntervalHour")
                or data.get("period")
                or 8
            )
            info = {"period": period, "next_time": int(next_time) if next_time else None}
            self._funding_info[symbol] = info
            return info
        except Exception:
            return {"period": 8, "next_time": None}

    # ==========================================================
    # INSTRUMENTS
    # ==========================================================

    async def get_instruments(
        self,
    ) -> List[str]:
        """
        Получает USDT-M perpetual contracts.

        Возвращает canonical:

            BTCUSDT
            ETHUSDT
            XRPUSDT
        """

        url = (
            f"{self.REST_URL}"
            "/openApi/swap/v2/quote/contracts"
        )

        try:

            session_created = False

            if (
                self.session is None
                or self.session.closed
            ):

                timeout = (
                    aiohttp.ClientTimeout(
                        total=self.REQUEST_TIMEOUT
                    )
                )

                session = (
                    aiohttp.ClientSession(
                        timeout=timeout
                    )
                )

                session_created = True

            else:

                session = self.session

            try:

                async with session.get(
                    url
                ) as response:

                    if (
                        response.status
                        != 200
                    ):
                        return []

                    result = (
                        await response.json(
                            content_type=None
                        )
                    )

            finally:

                if session_created:

                    await session.close()

            if not isinstance(
                result,
                dict,
            ):
                return []

            if result.get(
                "code"
            ) != 0:

                return []

            data = result.get(
                "data"
            )

            if not isinstance(
                data,
                list,
            ):
                return []

            instruments = []

            for item in data:

                if not isinstance(
                    item,
                    dict,
                ):
                    continue

                status = item.get(
                    "status"
                )

                # BingX API может возвращать
                # статус как int или string.
                try:

                    status_int = int(
                        status
                    )

                except Exception:

                    status_int = 1

                if status_int != 1:
                    continue

                raw_symbol = (
                    item.get(
                        "symbol"
                    )
                )

                if not raw_symbol:
                    continue

                canonical = (
                    self._normalize_symbol(
                        raw_symbol
                    )
                )

                if canonical.endswith(
                    "USDT"
                ):

                    instruments.append(
                        canonical
                    )

            instruments = sorted(
                set(
                    instruments
                )
            )

            self.instruments = (
                instruments
            )

            return instruments

        except Exception as e:

            logger.exception(
                "BingX get instruments error: %s",
                e,
            )

            return []

    # ==========================================================
    # GET MARKET DATA
    # ==========================================================

    async def get_market_data(
        self,
        symbol: str,
    ) -> MarketData:
        """
        BaseExchange compatibility.

        ВАЖНО:

        BID/ASK берём ТОЛЬКО из depth.

        НИКАКОГО bookTicker.
        НИКАКОГО REST FALLBACK.
        """

        symbol = self._normalize_symbol(
            symbol
        )

        while True:

            try:

                # ------------------------------------------------
                # BEST BID / ASK - ТОЛЬКО WEBSOCKET depth
                # ------------------------------------------------

                best = self.get_best_bid_ask(
                    symbol
                )

                if best is not None:

                    # ------------------------------------------------
                    # FUNDING - можно из REST
                    # ------------------------------------------------

                    funding = self.funding_rates.get(
                        symbol
                    )

                    if funding is None:

                        funding = await (
                            self.get_funding_rate_rest(
                                symbol
                            )
                        )

                    return MarketData(
                        exchange=self.name,
                        symbol=symbol,
                        bid=float(
                            best["bid"]
                        ),
                        ask=float(
                            best["ask"]
                        ),
                        funding_rate=float(
                            funding or 0.0
                        ),
                        timestamp=datetime.now(),
                    )

                await asyncio.sleep(
                    0.05
                )

            except asyncio.CancelledError:

                raise

            except Exception as e:

                logger.exception(
                    "BingX get_market_data error "
                    "%s: %s",
                    symbol,
                    e,
                )

                await asyncio.sleep(
                    1
                )

    # ==========================================================
    # STATS
    # ==========================================================

    def get_stats(
        self,
        symbol: Optional[str] = None,
    ) -> Dict:

        if symbol:

            symbol = (
                self._normalize_symbol(
                    symbol
                )
            )

            book = (
                self.get_best_bid_ask(
                    symbol
                )
            )

            return {
                "symbol": symbol,
                "depth_messages": (
                    self._depth_messages
                ),
                "ticker_messages": (
                    self._ticker_messages
                ),
                "parse_errors": (
                    self._parse_errors.get(
                        symbol,
                        0,
                    )
                ),
                "crossed_books": (
                    self._crossed_books.get(
                        symbol,
                        0,
                    )
                ),
                "has_depth": (
                    symbol
                    in self.orderbooks
                ),
                "best_bid": (
                    book["bid"]
                    if book
                    else None
                ),
                "best_ask": (
                    book["ask"]
                    if book
                    else None
                ),
                "ws_rx_messages": self._ws_rx_messages,
                "ws_rx_text": self._ws_rx_text,
                "ws_rx_binary": self._ws_rx_binary,
                "ws_rx_gzip": self._ws_rx_gzip,
                "ws_rx_decode_errors": self._ws_rx_decode_errors,
                "ws_sub_ok": self._ws_sub_ok,
                "ws_sub_errors": self._ws_sub_errors,
            }

        return {
            "exchange": "BingX",
            "connected": (
                self.ws is not None
                and not self.ws.closed
                if self.ws
                else False
            ),
            "subscribed_symbols": list(
                self.subscribed_symbols
            ),
            "depth_messages": (
                self._depth_messages
            ),
            "ticker_messages": (
                self._ticker_messages
            ),
            "parse_errors": dict(
                self._parse_errors
            ),
            "crossed_books": dict(
                self._crossed_books
            ),
            "active_orderbooks": list(
                self.orderbooks.keys()
            ),
            "ws_rx_messages": self._ws_rx_messages,
            "ws_rx_text": self._ws_rx_text,
            "ws_rx_binary": self._ws_rx_binary,
            "ws_rx_gzip": self._ws_rx_gzip,
            "ws_rx_ping": self._ws_rx_ping,
            "ws_rx_pong": self._ws_rx_pong,
            "ws_rx_json": self._ws_rx_json,
            "ws_rx_decode_errors": self._ws_rx_decode_errors,
            "ws_rx_last_type": self._ws_rx_last_type,
            "ws_rx_last_size": self._ws_rx_last_size,
            "ws_rx_last_preview": self._ws_rx_last_preview,
            "ws_tx_messages": self._ws_tx_messages,
            "ws_sub_ok": self._ws_sub_ok,
            "ws_sub_errors": self._ws_sub_errors,
        }

    # ==========================================================
    # RECONNECT - ИСПРАВЛЕННЫЙ
    # ==========================================================

    async def _reconnect(
        self,
    ):
        """
        Reconnect with subscription restoration.

        ВАЖНО:
        При reconnect старые данные
        больше не считаются актуальными.
        """

        if not self.ws_running:
            return

        await asyncio.sleep(
            self.RECONNECT_DELAY
        )

        if not self.ws_running:
            return

        try:

            if self.ws:

                try:

                    await self.ws.close()

                except Exception:
                    pass

                self.ws = None

            # ✅ Старые данные после reconnect
            # больше не считаем актуальными.
            self.orderbooks.clear()
            self._last_book_signature.clear()

            self._message_task = None

            # connect() сам восстановит depth.
            await self.connect()

        except Exception as e:

            logger.exception(
                "BingX reconnect error: %s",
                e,
            )

            if self.ws_running:

                await asyncio.sleep(
                    self.RECONNECT_DELAY
                )

                asyncio.create_task(
                    self._reconnect()
                )

    # ==========================================================
    # START / STOP
    # ==========================================================

    async def start(
        self,
    ):
        return await self.connect()

    async def stop(
        self,
    ):
        await self.disconnect()

    # ==========================================================
    # CLOSE
    # ==========================================================

    async def close(
        self,
    ):
        await self.disconnect()

    # ==========================================================
    # TRADING PLACEHOLDERS
    # ==========================================================

    async def place_order(
        self,
        symbol: str,
        side: str,
        size: float,
        order_type: str = "market",
    ) -> Dict:

        raise NotImplementedError(
            "BingX trading not implemented yet"
        )

    async def close_position(
        self,
        symbol: str,
        side: str,
    ) -> Dict:

        raise NotImplementedError(
            "BingX trading not implemented yet"
        )

    async def get_balance(
        self,
    ) -> float:

        raise NotImplementedError(
            "BingX balance not implemented yet"
        )