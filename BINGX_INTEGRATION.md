# BingX integration

Added BingX USDⓈ-M perpetual futures to the terminal.

- Public market data: Swap WebSocket `wss://open-api-swap.bingx.com/swap-market`
- Market stream: `@bookTicker`
- Only symbols used by cards are subscribed.
- GZIP frames and BingX `Ping` -> `Pong` heartbeat are handled.
- Trading uses HMAC-SHA256 signed REST requests.
- Hedge-mode LONG/SHORT orders are supported by the terminal's existing two-leg executor.
- Balance, positions, leverage, market order, and reduce-only close are implemented.
- Live: `https://open-api.bingx.com`
- VST: `https://open-api-vst.bingx.com`

Environment:
- `BINGX_API_KEY`
- `BINGX_SECRET_KEY`
- `BINGX_TESTNET=false`

The terminal's existing Bybit/MEXC/Binance card logic, Pair Finder and history UI are not replaced by this integration.
