import json, time, hmac, hashlib, math
from typing import Dict, Optional
import requests

class BybitAPIClient:
    BASE_URL="https://api.bybit.com"
    def __init__(self, api_key:str, api_secret:str, testnet:bool=False):
        self.api_key=api_key; self.api_secret=api_secret
        self.base_url="https://api-testnet.bybit.com" if testnet else self.BASE_URL
        self.session=requests.Session(); self.session.headers.update({"Accept":"application/json","User-Agent":"ArbitrageTerminal/1.0"})
        self.contracts={}
        print(f"📡 Bybit API: {'TESTNET' if testnet else 'REAL'} | key={'SET' if api_key else 'MISSING'}")
        self.load_contracts()
    def _headers(self, body:dict):
        ts=str(int(time.time()*1000)); recv="5000"; body_json=json.dumps(body,separators=(",",":"))
        sign=hmac.new(self.api_secret.encode(),(ts+self.api_key+recv+body_json).encode(),hashlib.sha256).hexdigest()
        return {"X-BAPI-API-KEY":self.api_key,"X-BAPI-TIMESTAMP":ts,"X-BAPI-RECV-WINDOW":recv,"X-BAPI-SIGN":sign,"Content-Type":"application/json"}
    def _headers_get(self, params:dict):
        ts=str(int(time.time()*1000)); recv="5000"; query="&".join(f"{k}={v}" for k,v in sorted(params.items()))
        sign=hmac.new(self.api_secret.encode(),(ts+self.api_key+recv+query).encode(),hashlib.sha256).hexdigest()
        return {"X-BAPI-API-KEY":self.api_key,"X-BAPI-TIMESTAMP":ts,"X-BAPI-RECV-WINDOW":recv,"X-BAPI-SIGN":sign}
    def load_contracts(self):
        try:
            r=self.session.get(self.base_url+"/v5/market/instruments-info",params={"category":"linear"},timeout=10); data=r.json()
            if data.get("retCode")!=0: print("❌ Bybit contracts:",data.get("retMsg")); return False
            for item in data.get("result",{}).get("list",[]):
                if item.get("status")!="Trading": continue
                lot=item.get("lotSizeFilter",{}); price=item.get("priceFilter",{}); lev=item.get("leverageFilter",{})
                self.contracts[item["symbol"]]={"qtyStep":float(lot.get("qtyStep",1)),"minOrderQty":float(lot.get("minOrderQty",1)),"maxOrderQty":float(lot.get("maxOrderQty",1e9)),"minNotionalValue":float(lot.get("minNotionalValue",5)),"tickSize":float(price.get("tickSize",1e-6)),"maxLeverage":float(lev.get("maxLeverage",20))}
            print(f"✅ Bybit contracts: {len(self.contracts)}")
            return True
        except Exception as e: print("❌ Bybit contracts exception:",e); return False
    def get_contract_info(self,symbol): return self.contracts.get(symbol)
    def calculate_quantity(self,symbol,price,position_usd):
        info=self.get_contract_info(symbol)
        if not info or price<=0: return None
        step=info["qtyStep"]; qty=max(info["minOrderQty"],math.ceil((position_usd/price)/step)*step)
        qty=min(qty,info["maxOrderQty"])
        if qty*price<info["minNotionalValue"]: qty=math.ceil(info["minNotionalValue"]/price/step)*step
        return int(qty) if step>=1 else qty
    def set_leverage(self, symbol, leverage):
        """Set Bybit linear leverage before opening a position."""
        if not self.api_key or not self.api_secret:
            return {"retCode": -1, "retMsg": "apiKey is missing"}
        body = {"category":"linear","symbol":symbol,"buyLeverage":str(leverage),"sellLeverage":str(leverage)}
        try:
            body_json=json.dumps(body,separators=(",",":"))
            r = self.session.post(self.base_url+"/v5/position/set-leverage", headers=self._headers(body), data=body_json, timeout=10)
            data = r.json()
            # 110043 = leverage is already set to the requested value.
            # This is a successful preflight condition, not an order-blocking error.
            if data.get("retCode") in (0, 110043):
                if data.get("retCode") == 110043:
                    print(f"ℹ️ Bybit leverage already {leverage}x: {symbol}")
                else:
                    print(f"✅ Bybit leverage {leverage}x set: {symbol}")
            else:
                print(f"❌ Bybit set leverage ERROR: {data.get('retMsg')}")
            return data
        except Exception as e:
            return {"retCode":-1,"retMsg":str(e)}

    def create_order(self,symbol,side,position_usd,leverage=5,price=None,reduce_only=False):
        if not self.api_key or not self.api_secret: return {"retCode":-1,"retMsg":"apiKey is missing"}
        if price is None or price<=0: price=self.get_current_price(symbol)
        qty=self.calculate_quantity(symbol,price,position_usd)
        if qty is None: return {"retCode":-1,"retMsg":"quantity calculation failed"}
        body={"category":"linear","symbol":symbol,"side":side,"orderType":"Market","qty":str(qty),"timeInForce":"IOC","reduceOnly":reduce_only,"positionIdx":0}
        headers=self._headers(body)
        try:
            body_json=json.dumps(body,separators=(",",":"))
            r=self.session.post(self.base_url+"/v5/order/create",headers=headers,data=body_json,timeout=10); data=r.json()
            if data.get("retCode")==0: print(f"✅ Bybit ордер создан: {data.get('result',{}).get('orderId')}")
            else: print(f"❌ Bybit ERROR: {data.get('retMsg')}")
            return data
        except Exception as e: return {"retCode":-1,"retMsg":str(e)}
    def place_order(self,symbol,side,order_type="Market",qty=None,leverage=5,position_usd=None,price=None,reduce_only=False):
        if position_usd is None:
            # qty is interpreted as coin amount; convert to USDT notional using price.
            px=price or self.get_current_price(symbol); position_usd=float(qty or 0)*px
        return self.create_order(symbol,side,position_usd,leverage,price,reduce_only)
    def get_current_price(self,symbol):
        try:
            d=self.session.get(self.base_url+"/v5/market/tickers",params={"category":"linear","symbol":symbol},timeout=10).json()
            return float(d.get("result",{}).get("list",[{}])[0].get("lastPrice",0))
        except Exception: return 0
    def cancel_order(self,order_id,symbol=None):
        if not symbol: return True
        body={"category":"linear","symbol":symbol,"orderId":order_id}
        try:
            body_json=json.dumps(body,separators=(",",":"))
            return self.session.post(self.base_url+"/v5/order/cancel",headers=self._headers(body),data=body_json,timeout=10).json()
        except Exception as e: return {"retCode":-1,"retMsg":str(e)}
    def close_position(self,symbol,side=None,quantity=None,leverage=5):
        """Close the requested Bybit leg with an explicit reduce-only market order.

        side=1 means LONG, side=3 means SHORT.  When quantity is supplied we do
        not guess from the opening order or use a generic close endpoint: we send
        exactly the stored contract quantity, matching the old working bot.
        """
        if quantity is None or float(quantity) <= 0:
            pos=self.positions(symbol)
            if not pos or pos.get("retCode")!=0:
                return pos or {"retCode":-1,"retMsg":"position query failed"}
            items=pos.get("result",{}).get("list",[])
            wanted = "Buy" if side == 1 else "Sell" if side == 3 else None
            for item in items:
                if item.get("symbol")!=symbol: continue
                size=float(item.get("size",0)); pside=item.get("side")
                if size<=0 or (wanted and pside != wanted): continue
                quantity=size
                if side is None:
                    side = 1 if pside == "Buy" else 3
                break
            if quantity is None or float(quantity)<=0:
                return {"retCode":0,"retMsg":"No position"}

        close_side="Sell" if side == 1 else "Buy"
        body={"category":"linear","symbol":symbol,"side":close_side,"orderType":"Market","qty":str(quantity),"timeInForce":"IOC","reduceOnly":True,"positionIdx":0}
        try:
            body_json=json.dumps(body,separators=(",",":"))
            data=self.session.post(self.base_url+"/v5/order/create",headers=self._headers(body),data=body_json,timeout=10).json()
            if data.get("retCode")==0:
                print(f"✅ Bybit close order sent: {symbol} {close_side} qty={quantity}")
            else:
                print(f"❌ Bybit close ERROR: {data.get('retMsg')}")
            return data
        except Exception as e: return {"retCode":-1,"retMsg":str(e)}
    def positions(self,symbol=None):
        params={"category":"linear","settleCoin":"USDT"}
        if symbol: params["symbol"]=symbol
        try: return self.session.get(self.base_url+"/v5/position/list",params=params,headers=self._headers_get(params),timeout=10).json()
        except Exception as e: return {"retCode":-1,"retMsg":str(e)}
    def get_wallet_balance(self):
        """Compatibility alias used by the terminal balance panel."""
        return self.get_balance()

    def get_balance(self):
        if not self.api_key or not self.api_secret:
            return {"error": "apiKey is missing"}
        params = {"accountType": "UNIFIED", "timestamp": int(time.time() * 1000)}
        try:
            data = self.session.get(
                self.base_url + "/v5/account/wallet-balance",
                params=params,
                headers=self._headers_get(params),
                timeout=10,
            ).json()
            return data
        except Exception as e:
            return {"error": str(e)}

    def close(self): self.session.close()

class MEXCAPIClient:
    BASE_URL="https://contract.mexc.com"
    def __init__(self,api_key:str,api_secret:str,testnet:bool=False):
        self.api_key=api_key; self.api_secret=api_secret; self.session=requests.Session(); self.contracts={}
        self.session.headers.update({
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Accept-Language": "en-US,en;q=0.9",
            "Connection": "keep-alive",
            "Cache-Control": "no-cache"
        })
        print(f"📡 MEXC Futures API: REAL | key={'SET' if api_key else 'MISSING'}")
        self.load_contracts()
    def _signature(self,timestamp,body): return hmac.new(self.api_secret.encode(),(self.api_key+str(timestamp)+body).encode(),hashlib.sha256).hexdigest()
    def _headers(self,body=""):
        ts=int(time.time()*1000); return {"ApiKey":self.api_key,"Request-Time":str(ts),"Signature":self._signature(ts,body),"Content-Type":"application/json"}
    def _post(self,endpoint,params):
        body=json.dumps(params,separators=(",",":"));
        try:
            r=self.session.post(self.BASE_URL+endpoint,data=body,headers=self._headers(body),timeout=10)
            try: return r.json()
            except Exception: return {"success":False,"http_status":r.status_code,"text":r.text}
        except Exception as e: return {"success":False,"error":str(e)}
    def _get(self,endpoint,params=None):
        params=params or {}
        try:
            r=self.session.get(self.BASE_URL+endpoint,params=params,headers=self._headers(""),timeout=10)
            try:return r.json()
            except Exception:return {"success":False,"http_status":r.status_code,"text":r.text}
        except Exception as e:return {"success":False,"error":str(e)}
    def load_contracts(self):
        try:
            d=self.session.get(self.BASE_URL+"/api/v1/contract/detail",timeout=10).json()
            if not d.get("success"): print("❌ MEXC contracts:",d); return False
            for c in d.get("data",[]):
                if c.get("symbol"):
                    self.contracts[c["symbol"]]={"contractSize":float(c.get("contractSize",1)),"minVol":float(c.get("minVol",1)),"maxVol":float(c.get("maxVol",1e9)),"volUnit":float(c.get("volUnit",1)),"maxLeverage":float(c.get("maxLeverage",20))}
            print(f"✅ MEXC contracts: {len(self.contracts)}"); return True
        except Exception as e: print("❌ MEXC contracts exception:",e); return False
    def _mexc_symbol(self,s): return s if "_USDT" in s else s.replace("USDT","_USDT")
    def get_contract_info(self,symbol): return self.contracts.get(symbol)
    def calculate_quantity(self,symbol,price,position_usd):
        info=self.get_contract_info(symbol)
        if not info or price<=0:return None
        raw=position_usd/(price*info["contractSize"]); q=math.ceil(raw/info["volUnit"])*info["volUnit"]; q=max(info["minVol"],q); q=min(info["maxVol"],q); return int(q)
    def set_leverage(self, symbol, leverage):
        """MEXC Futures sets leverage as part of every order in the working API.
        There is no separate leverage call in the supplied working module.
        This method is a preflight marker so the executor can enforce the configured value.
        """
        if not self.api_key or not self.api_secret:
            return {"success":False,"message":"API credentials missing"}
        info = self.get_contract_info(self._mexc_symbol(symbol))
        max_lev = info.get("maxLeverage") if info else None
        if max_lev is not None and leverage > max_lev:
            return {"success":False,"message":f"Requested leverage {leverage}x exceeds MEXC max {max_lev}x"}
        return {"success":True,"leverage":int(leverage),"symbol":self._mexc_symbol(symbol)}

    def create_order(self,symbol,side,position_usd=None,quantity=None,leverage=5,price=None):
        mexc=self._mexc_symbol(symbol); info=self.get_contract_info(mexc)
        if quantity is None:
            px=price or 0
            if position_usd is None:return {"success":False,"message":"position_usd required"}
            quantity=self.calculate_quantity(mexc,px,position_usd)
        if quantity is None:return {"success":False,"message":"quantity calculation failed"}
        params={"symbol":mexc,"price":0,"vol":int(quantity),"leverage":leverage,"side":side,"type":5,"openType":1}
        d=self._post("/api/v1/private/order/create",params)
        if d.get("success"): print(f"✅ MEXC ордер создан: {d.get('data',{}).get('orderId')}")
        else: print(f"❌ MEXC ошибка: {d}")
        return d
    def place_order(self,symbol,side,quantity=None,leverage=5,position_usd=None,price=None,**kwargs):
        return self.create_order(symbol,side,position_usd,quantity,leverage,price)
    def close_position(self,symbol,side=None,quantity=None,leverage=5):
        """Close one MEXC leg using the exact side/quantity from the trade.

        MEXC close side follows the old working bot: LONG -> 4, SHORT -> 2.
        If quantity is omitted we fall back to the live position query.
        """
        mexc=self._mexc_symbol(symbol)
        if quantity is None or float(quantity) <= 0:
            d=self._get("/api/v1/private/position/open_positions")
            if not d.get("success"): return d
            wanted = 1 if side == 1 else 2 if side == 3 else None
            for item in d.get("data",[]):
                if item.get("symbol")!=mexc: continue
                hold=float(item.get("holdVol",0)); pside=int(item.get("positionType",0) or item.get("side",0) or 0)
                if hold<=0 or (wanted and pside != wanted): continue
                quantity=int(hold)
                if side is None:
                    side = 1 if pside == 1 else 3
                break
            if quantity is None or float(quantity)<=0:
                return {"success":True,"data":None,"message":"No position"}

        close_side=4 if side == 1 else 2
        result=self.create_order(mexc,close_side,quantity=int(quantity),leverage=leverage)
        if result.get("success"):
            print(f"✅ MEXC close order sent: {mexc} side={close_side} qty={int(quantity)}")
        return result
    def cancel_order(self,order_id,symbol=None): return self._post("/api/v1/private/order/cancel",{"orderIds":[order_id]})
    def positions(self,symbol=None): return self._get("/api/v1/private/position/open_positions")

    def get_wallet_balance(self):
        """Compatibility alias used by the terminal balance panel."""
        if not self.api_key or not self.api_secret:
            return {"error": "API credentials missing"}
        return self._get("/api/v1/private/account/assets")

    def get_balance(self):
        return self.get_wallet_balance()

    def close(self): self.session.close()


class BinanceAPIClient:
    """Binance USDⓈ-M Futures signed REST trading client."""

    BASE_URL = "https://fapi.binance.com"

    def __init__(self, api_key: str, api_secret: str, testnet: bool = False):
        self.api_key = api_key
        self.api_secret = api_secret
        self.base_url = "https://testnet.binancefuture.com" if testnet else self.BASE_URL
        self.session = requests.Session()
        self.session.headers.update({
            "Accept": "application/json",
            "User-Agent": "ArbitrageTerminal/1.0",
            "X-MBX-APIKEY": self.api_key,
        })
        self.contracts = {}
        print(f"📡 Binance Futures API: {'TESTNET' if testnet else 'REAL'} | key={'SET' if api_key else 'MISSING'}")
        self.load_contracts()

    def _request(self, method: str, endpoint: str, params=None, signed: bool = False):
        params = dict(params or {})
        if signed:
            params.setdefault("timestamp", int(time.time() * 1000))
            params.setdefault("recvWindow", 5000)
            query = "&".join(f"{k}={requests.utils.quote(str(v), safe='')}" for k, v in params.items())
            params["signature"] = hmac.new(
                self.api_secret.encode(), query.encode(), hashlib.sha256
            ).hexdigest()
        try:
            response = self.session.request(
                method, self.base_url + endpoint,
                params=params, timeout=10
            )
            try:
                return response.json()
            except Exception:
                return {"code": response.status_code, "msg": response.text}
        except Exception as exc:
            return {"code": -1, "msg": str(exc)}

    def load_contracts(self):
        try:
            data = self._request("GET", "/fapi/v1/exchangeInfo")
            if data.get("code") is not None and data.get("symbols") is None:
                print(f"❌ Binance contracts: {data.get('msg')}")
                return False

            for item in data.get("symbols", []):
                if item.get("status") != "TRADING":
                    continue
                if item.get("quoteAsset") != "USDT":
                    continue

                filters = {f.get("filterType"): f for f in item.get("filters", [])}
                lot = filters.get("LOT_SIZE", {})
                market_lot = filters.get("MARKET_LOT_SIZE", lot)
                min_notional_filter = filters.get("MIN_NOTIONAL", {})
                step = float(market_lot.get("stepSize") or lot.get("stepSize") or 1)
                min_qty = float(market_lot.get("minQty") or lot.get("minQty") or 0)
                max_qty = float(market_lot.get("maxQty") or lot.get("maxQty") or 1e18)
                min_notional = float(
                    min_notional_filter.get("notional")
                    or min_notional_filter.get("minNotional")
                    or 5
                )
                self.contracts[item["symbol"]] = {
                    "qtyStep": step,
                    "minOrderQty": min_qty,
                    "maxOrderQty": max_qty,
                    "minNotionalValue": min_notional,
                    "pricePrecision": int(item.get("pricePrecision", 8)),
                    "quantityPrecision": int(item.get("quantityPrecision", 8)),
                }

            print(f"✅ Binance contracts: {len(self.contracts)}")
            return True
        except Exception as exc:
            print(f"❌ Binance contracts exception: {exc}")
            return False

    def get_contract_info(self, symbol):
        return self.contracts.get(str(symbol).upper())

    def calculate_quantity(self, symbol, price, position_usd):
        info = self.get_contract_info(symbol)
        if not info or price <= 0:
            return None

        step = info["qtyStep"]
        qty = math.ceil((float(position_usd) / float(price)) / step) * step
        qty = max(info["minOrderQty"], qty)
        if qty * float(price) < info["minNotionalValue"]:
            qty = math.ceil(
                info["minNotionalValue"] / float(price) / step
            ) * step
        qty = min(info["maxOrderQty"], qty)

        # Avoid binary floating-point artifacts in the query.
        precision = info.get("quantityPrecision", 8)
        return float(f"{qty:.{precision}f}")

    def get_current_price(self, symbol):
        data = self._request(
            "GET", "/fapi/v1/ticker/price",
            {"symbol": str(symbol).upper()},
        )
        try:
            return float(data.get("price", 0))
        except Exception:
            return 0.0

    def set_leverage(self, symbol, leverage):
        if not self.api_key or not self.api_secret:
            return {"code": -1, "msg": "API credentials missing"}
        data = self._request(
            "POST", "/fapi/v1/leverage",
            {"symbol": str(symbol).upper(), "leverage": int(leverage)},
            signed=True,
        )
        if "leverage" in data:
            print(f"✅ Binance leverage {leverage}x set: {symbol}")
        else:
            print(f"❌ Binance leverage ERROR: {data.get('msg')}")
        return data

    def create_order(
        self, symbol, side, position_usd=None, leverage=5,
        price=None, reduce_only=False, quantity=None
    ):
        if not self.api_key or not self.api_secret:
            return {"code": -1, "msg": "API credentials missing"}

        symbol = str(symbol).upper()
        if quantity is None:
            px = float(price or self.get_current_price(symbol))
            if px <= 0 or position_usd is None:
                return {"code": -1, "msg": "quantity calculation failed"}
            quantity = self.calculate_quantity(symbol, px, position_usd)

        if quantity is None or float(quantity) <= 0:
            return {"code": -1, "msg": "quantity calculation failed"}

        params = {
            "symbol": symbol,
            "side": str(side).upper(),
            "type": "MARKET",
            "quantity": f"{float(quantity):.12f}".rstrip("0").rstrip("."),
            "newOrderRespType": "RESULT",
        }
        if reduce_only:
            params["reduceOnly"] = "true"

        data = self._request("POST", "/fapi/v1/order", params, signed=True)
        if data.get("orderId"):
            action = "close" if reduce_only else "order"
            print(f"✅ Binance {action} created: {data.get('orderId')}")
        else:
            print(f"❌ Binance ERROR: {data.get('msg')}")
        return data

    def place_order(
        self, symbol, side, order_type="Market", qty=None,
        leverage=5, position_usd=None, price=None, reduce_only=False
    ):
        return self.create_order(
            symbol, side, position_usd=position_usd,
            leverage=leverage, price=price,
            reduce_only=reduce_only, quantity=qty,
        )

    def positions(self, symbol=None):
        params = {}
        if symbol:
            params["symbol"] = str(symbol).upper()
        return self._request("GET", "/fapi/v2/positionRisk", params, signed=True)

    def close_position(self, symbol, side=None, quantity=None, leverage=5):
        symbol = str(symbol).upper()

        if quantity is None or float(quantity) <= 0:
            data = self.positions(symbol)
            if data.get("code") is not None and not isinstance(data, list):
                return data
            items = data if isinstance(data, list) else data.get("data", [])
            wanted = "LONG" if side == 1 else "SHORT" if side == 3 else None
            for item in items:
                if item.get("symbol") != symbol:
                    continue
                amt = float(item.get("positionAmt", 0) or 0)
                position_side = str(item.get("positionSide", "BOTH")).upper()
                if abs(amt) <= 0:
                    continue
                actual_side = "LONG" if amt > 0 else "SHORT"
                if wanted and actual_side != wanted:
                    continue
                quantity = abs(amt)
                if side is None:
                    side = 1 if amt > 0 else 3
                break

            if quantity is None or float(quantity) <= 0:
                return {"code": 0, "msg": "No position"}

        close_side = "SELL" if side == 1 else "BUY"
        return self.create_order(
            symbol,
            close_side,
            quantity=float(quantity),
            leverage=leverage,
            reduce_only=True,
        )

    def get_wallet_balance(self):
        if not self.api_key or not self.api_secret:
            return {"error": "API credentials missing"}
        return self._request("GET", "/fapi/v2/balance", signed=True)

    def get_balance(self):
        return self.get_wallet_balance()

    def close(self):
        self.session.close()

class BingXAPIClient:
    """BingX USDⓈ-M perpetual futures REST client.

    Uses the official HMAC-SHA256 authentication scheme. The terminal uses
    hedge-mode LONG/SHORT legs, so leverage is prepared for both sides.
    """

    LIVE_URL = "https://open-api.bingx.com"
    VST_URL = "https://open-api-vst.bingx.com"

    def __init__(self, api_key: str, api_secret: str, testnet: bool = False):
        self.api_key = api_key or ""
        self.api_secret = api_secret or ""
        self.testnet = bool(testnet)
        self.base_url = self.VST_URL if self.testnet else self.LIVE_URL
        self.session = requests.Session()
        self.session.headers.update({
            "Accept": "application/json",
            "User-Agent": "ArbitrageTerminal/1.0",
            "X-SOURCE-KEY": "BX-AI-SKILL",
        })
        self.contracts = {}
        print(
            f"📡 BingX Futures API: {'VST' if self.testnet else 'REAL'} | "
            f"key={'SET' if self.api_key else 'MISSING'}"
        )
        self.load_contracts()

    @staticmethod
    def _normalize_symbol(symbol):
        symbol = str(symbol).upper().replace("_", "").replace("-", "")
        if symbol.endswith("USDT"):
            return f"{symbol[:-4]}-USDT"
        return symbol

    @staticmethod
    def _canonical(params):
        # BingX signs the exact sorted query string.  Build it once and use
        # the same string for the actual HTTP request so the server verifies
        # exactly what we signed.
        from urllib.parse import urlencode

        return urlencode(
            sorted(params.items()),
            doseq=True,
            safe="-_.~",
        )

    def _signed_request(self, method, endpoint, params=None):
        """Send a BingX authenticated request using the official query-string flow.

        Important: BingX verifies the HMAC against the exact sorted query
        string.  Previously POST requests were signed from one representation
        but sent as form data, which can produce code 100001 (signature
        mismatch).  We now put the signed parameters, including signature,
        in the URL for both GET and POST requests.
        """
        if not self.api_key or not self.api_secret:
            return {"code": -1, "msg": "API credentials missing"}

        params = dict(params or {})
        params.setdefault("timestamp", int(time.time() * 1000))
        params.setdefault("recvWindow", 5000)

        canonical = self._canonical(params)
        signature = hmac.new(
            self.api_secret.encode("utf-8"),
            canonical.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

        signed_query = f"{canonical}&signature={signature}"
        url = f"{self.base_url}{endpoint}?{signed_query}"

        try:
            response = self.session.request(
                method.upper(),
                url,
                timeout=10,
                headers={
                    "X-BX-APIKEY": self.api_key,
                    "X-SOURCE-KEY": "BX-AI-SKILL",
                },
            )
            try:
                return response.json()
            except Exception:
                return {
                    "code": response.status_code,
                    "msg": response.text,
                }
        except Exception as exc:
            return {"code": -1, "msg": str(exc)}

    def _public_request(self, endpoint, params=None):
        try:
            response = self.session.get(
                self.base_url + endpoint,
                params=params or {},
                timeout=10,
                headers={"X-SOURCE-KEY": "BX-AI-SKILL"},
            )
            try:
                return response.json()
            except Exception:
                return {"code": response.status_code, "msg": response.text}
        except Exception as exc:
            return {"code": -1, "msg": str(exc)}

    def load_contracts(self):
        try:
            data = self._public_request("/openApi/swap/v2/quote/contracts")
            if data.get("code") not in (None, 0):
                print(f"❌ BingX contracts: {data}")
                return False

            for item in data.get("data", []) or []:
                symbol = self._normalize_symbol(item.get("symbol", ""))
                if not symbol:
                    continue

                precision = int(item.get("quantityPrecision", 8) or 8)
                min_qty = float(
                    item.get("tradeMinQuantity")
                    or item.get("minQty")
                    or item.get("minOrderQty")
                    or 0
                )
                max_qty = float(item.get("maxQty") or 1e18)
                min_usdt = float(
                    item.get("tradeMinUSDT")
                    or item.get("minNotional")
                    or 0
                )

                self.contracts[symbol] = {
                    "quantityPrecision": precision,
                    "minQty": min_qty,
                    "maxQty": max_qty,
                    "minUSDT": min_usdt,
                    "size": float(item.get("size") or 1),
                    "maxLeverage": int(item.get("maxLeverage") or 125),
                    "status": item.get("status"),
                    "apiStateOpen": item.get("apiStateOpen"),
                    "apiStateClose": item.get("apiStateClose"),
                }

            print(f"✅ BingX contracts: {len(self.contracts)}")
            return True
        except Exception as exc:
            print(f"❌ BingX contracts exception: {exc}")
            return False

    def get_contract_info(self, symbol):
        return self.contracts.get(self._normalize_symbol(symbol))

    def get_current_price(self, symbol):
        data = self._public_request(
            "/openApi/swap/v2/quote/ticker",
            {"symbol": self._normalize_symbol(symbol)},
        )
        payload = data.get("data") or {}
        if isinstance(payload, list):
            payload = payload[0] if payload else {}
        try:
            return float(
                payload.get("lastPrice")
                or payload.get("price")
                or 0
            )
        except Exception:
            return 0.0

    def calculate_quantity(self, symbol, price, position_usd):
        info = self.get_contract_info(symbol)
        if not info or float(price or 0) <= 0:
            return None

        qty = float(position_usd) / float(price)

        min_usdt = info.get("minUSDT", 0)
        if min_usdt > 0:
            qty = max(qty, min_usdt / float(price))

        qty = max(qty, info.get("minQty", 0))
        qty = min(qty, info.get("maxQty", 1e18))

        precision = max(0, min(12, int(info.get("quantityPrecision", 8))))
        factor = 10 ** precision
        qty = math.ceil(qty * factor - 1e-12) / factor
        return float(f"{qty:.{precision}f}")

    def set_leverage(self, symbol, leverage):
        """Set both LONG and SHORT leverage for hedge-mode cards."""
        symbol_local = self._normalize_symbol(symbol)
        info = self.get_contract_info(symbol_local)
        if info:
            leverage = min(int(leverage), int(info.get("maxLeverage", leverage) or leverage))

        results = []
        for side in ("LONG", "SHORT"):
            result = self._signed_request(
                "POST",
                "/openApi/swap/v2/trade/leverage",
                {
                    "symbol": symbol_local,
                    "side": side,
                    "leverage": int(leverage),
                },
            )
            results.append(result)

        good = all(r and r.get("code") == 0 for r in results)
        if good:
            print(f"✅ BingX leverage {leverage}x set: {symbol_local} LONG/SHORT")
            return {
                "code": 0,
                "symbol": symbol_local,
                "leverage": int(leverage),
                "side": "BOTH",
                "results": results,
            }

        first_error = next(
            (r for r in results if not r or r.get("code") != 0),
            {"code": -1, "msg": "leverage failed"},
        )
        print(f"❌ BingX leverage ERROR: {first_error}")
        return first_error

    def create_order(
        self,
        symbol,
        side,
        position_usd=None,
        leverage=5,
        price=None,
        reduce_only=False,
        quantity=None,
    ):
        if not self.api_key or not self.api_secret:
            return {"code": -1, "msg": "API credentials missing"}

        symbol_local = self._normalize_symbol(symbol)
        side = str(side).upper()

        if quantity is None:
            px = float(price or self.get_current_price(symbol_local))
            if px <= 0 or position_usd is None:
                return {"code": -1, "msg": "quantity calculation failed"}
            quantity = self.calculate_quantity(symbol_local, px, position_usd)

        if quantity is None or float(quantity) <= 0:
            return {"code": -1, "msg": "quantity calculation failed"}

        if reduce_only:
            position_side = "LONG" if side == "SELL" else "SHORT"
        else:
            position_side = "LONG" if side == "BUY" else "SHORT"

        params = {
            "symbol": symbol_local,
            "side": side,
            "positionSide": position_side,
            "type": "MARKET",
            "quantity": quantity,
        }
        # BingX Hedge Mode does NOT accept reduceOnly together with
        # positionSide=LONG/SHORT. The position side itself determines
        # which hedge leg is being reduced.
        #
        # In this client every order explicitly uses positionSide LONG/SHORT,
        # so close orders must NOT contain reduceOnly.
        if reduce_only:
            print(
                f"ℹ️ BingX Hedge Mode close: reduceOnly omitted "
                f"(positionSide={position_side})"
            )

        data = self._signed_request(
            "POST",
            "/openApi/swap/v2/trade/order",
            params,
        )

        if data.get("code") == 0:
            order = (data.get("data") or {}).get("order") or data.get("data") or {}
            order_id = order.get("orderId") or order.get("orderID")
            print(
                f"✅ BingX {'close' if reduce_only else 'order'} created: "
                f"{order_id}"
            )
        else:
            print(f"❌ BingX ORDER ERROR: {data.get('msg')}")
        return data

    def place_order(
        self, symbol, side, order_type="Market", qty=None,
        leverage=5, position_usd=None, price=None, reduce_only=False
    ):
        return self.create_order(
            symbol, side,
            position_usd=position_usd,
            leverage=leverage,
            price=price,
            reduce_only=reduce_only,
            quantity=qty,
        )

    def positions(self, symbol=None):
        params = {}
        if symbol:
            params["symbol"] = self._normalize_symbol(symbol)
        return self._signed_request(
            "GET",
            "/openApi/swap/v2/user/positions",
            params,
        )

    def close_position(self, symbol, side=None, quantity=None, leverage=5):
        symbol_local = self._normalize_symbol(symbol)

        if quantity is None or float(quantity) <= 0:
            data = self.positions(symbol_local)
            if data.get("code") != 0:
                return data

            wanted = "LONG" if side == 1 else "SHORT" if side == 3 else None
            for item in data.get("data", []) or []:
                if item.get("symbol") != symbol_local:
                    continue
                pside = str(item.get("positionSide", "")).upper()
                amount = float(
                    item.get("availableAmt")
                    or item.get("positionAmt")
                    or 0
                )
                if amount <= 0 or (wanted and pside != wanted):
                    continue
                quantity = amount
                if side is None:
                    side = 1 if pside == "LONG" else 3
                break

            if quantity is None or float(quantity) <= 0:
                return {"code": 0, "msg": "No position"}

        close_side = "SELL" if side == 1 else "BUY"
        return self.create_order(
            symbol_local,
            close_side,
            quantity=float(quantity),
            leverage=leverage,
            reduce_only=True,
        )

    def get_wallet_balance(self):
        return self.get_balance()

    def get_balance(self):
        data = self._signed_request(
            "GET",
            "/openApi/swap/v3/user/balance",
            {},
        )
        return data

    def close(self):
        try:
            self.session.close()
        except Exception:
            pass

