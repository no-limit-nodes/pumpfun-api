"""Read PumpFun tokens straight from Solana: price, bonding-curve progress, graduation, trades.

Standard library only (Python 3.9+). Account and event layouts follow the IDLs in
https://github.com/pump-fun/pump-public-docs
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import struct
import time
import urllib.error
import urllib.request

PUMP = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
PUMPSWAP = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
METAPLEX = "metaqbxxUerdq28cj1RbAWkYQm3ybzjb6a8bt518x1s"
WSOL = "So11111111111111111111111111111111111111112"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
NLN_RPC = "https://rpc.mainnet.solana.nolimitnodes.com"
PUBLIC_RPC = "https://api.mainnet.solana.com"

TOKEN_DECIMALS = 6                            # every PumpFun coin
INITIAL_REAL_TOKENS = 793_100_000_000_000     # tokens for sale on a new curve (raw units)
CURVE_DISC = bytes([23, 183, 248, 55, 96, 216, 172, 96])
POOL_DISC = bytes([241, 154, 109, 4, 17, 177, 109, 188])
EVENT_CPI = bytes.fromhex("e445a52e51cb9a1d")  # Anchor emit_cpi! prefix
TRADE_DISC = bytes([189, 219, 127, 211, 78, 230, 97, 238])
B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


# ---------------------------------------------------------------- base58 and PDAs

def b58encode(b: bytes) -> str:
    n, out = int.from_bytes(b, "big"), ""
    while n:
        n, r = divmod(n, 58)
        out = B58[r] + out
    return "1" * (len(b) - len(b.lstrip(b"\0"))) + out


def b58decode(s: str) -> bytes:
    n = 0
    for ch in s:
        n = n * 58 + B58.index(ch)
    body = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    return b"\0" * (len(s) - len(s.lstrip("1"))) + body


def is_pubkey(s: str) -> bool:
    try:
        return 32 <= len(s) <= 44 and len(b58decode(s)) == 32
    except ValueError:
        return False


_P = 2**255 - 19
_D = -121665 * pow(121666, -1, _P) % _P


def _on_curve(b: bytes) -> bool:
    """True if the 32 bytes decompress to an ed25519 point (so they can't be a PDA)."""
    y = (int.from_bytes(b, "little") & (2**255 - 1)) % _P
    u, v = (y * y - 1) % _P, (_D * y * y + 1) % _P
    x2 = u * pow(v, -1, _P) % _P
    return x2 == 0 or pow(x2, (_P - 1) // 2, _P) == 1


def pda(seeds: list, program: str) -> str:
    for bump in range(255, -1, -1):
        h = hashlib.sha256(b"".join(seeds) + bytes([bump]) + b58decode(program)
                           + b"ProgramDerivedAddress").digest()
        if not _on_curve(h):
            return b58encode(h)
    raise ValueError("no PDA found")


def curve_address(mint: str) -> str:
    return pda([b"bonding-curve", b58decode(mint)], PUMP)


def pool_address(mint: str, quote_mint: str = WSOL) -> str:
    """The canonical PumpSwap pool that a graduated coin migrates to."""
    authority = pda([b"pool-authority", b58decode(mint)], PUMP)
    return pda([b"pool", b"\0\0", b58decode(authority), b58decode(mint), b58decode(quote_mint)], PUMPSWAP)


# ---------------------------------------------------------------- RPC

class RpcError(Exception):
    pass


class NotFound(Exception):
    pass


class Rpc:
    def __init__(self, url: str | None = None, retries: int = 4):
        key = os.environ.get("NLN_API_KEY", "").strip()
        self.headers = {"Content-Type": "application/json", "User-Agent": "pumpfun-api/1.0"}
        if url:
            self.url = url
        elif key:
            self.url = os.environ.get("NLN_RPC_URL") or NLN_RPC
            self.headers["x-api-key"] = key
        else:
            self.url = PUBLIC_RPC
        self.retries = retries

    def call(self, method: str, params: list):
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
        for attempt in range(self.retries):
            last = attempt == self.retries - 1
            try:
                with urllib.request.urlopen(urllib.request.Request(self.url, body, self.headers), timeout=20) as r:
                    out = json.load(r)
            except urllib.error.HTTPError as e:
                if last or (e.code != 429 and e.code < 500):
                    raise RpcError(f"{method}: HTTP {e.code}") from None
                wait = e.headers.get("Retry-After") or ""
                time.sleep(min(float(wait), 10) if wait.isdigit() else 0.5 * 2**attempt)
                continue
            except (OSError, ValueError) as e:
                if last:
                    raise RpcError(f"{method}: {e}") from None
                time.sleep(0.5 * 2**attempt)
                continue
            if "error" in out:
                raise RpcError(f"{method}: {out['error'].get('message')}")
            return out["result"]

    def accounts(self, keys: list) -> list:
        """Raw bytes of each account, or None where it doesn't exist."""
        res = self.call("getMultipleAccounts", [keys, {"encoding": "base64", "commitment": "confirmed"}])
        return [base64.b64decode(a["data"][0]) if a else None for a in res["value"]]


# ---------------------------------------------------------------- decoding

def _key(b: bytes, off: int) -> str | None:
    """A pubkey field. Missing (older, shorter account) or all zero reads as None."""
    k = b[off:off + 32]
    return b58encode(k) if len(k) == 32 and any(k) else None


def decode_curve(b: bytes) -> dict:
    if b[:8] != CURVE_DISC or len(b) < 49:
        raise ValueError("not a PumpFun bonding curve")
    vt, vq, rt, rq, supply = struct.unpack_from("<5Q", b, 8)
    return {"virtual_token_reserves": vt, "virtual_quote_reserves": vq, "real_token_reserves": rt,
            "real_quote_reserves": rq, "token_total_supply": supply, "complete": bool(b[48]),
            "creator": _key(b, 49), "is_mayhem_mode": len(b) > 81 and bool(b[81]),
            "quote_mint": _key(b, 83) or WSOL}


def decode_pool(b: bytes) -> dict:
    if b[:8] != POOL_DISC or len(b) < 211:
        raise ValueError("not a PumpSwap pool")
    # virtual_quote_reserves is signed and can be negative
    virtual = int.from_bytes(b[245:261], "little", signed=True) if len(b) >= 261 else 0
    return {"base_account": _key(b, 139), "quote_account": _key(b, 171), "virtual_quote_reserves": virtual}


def decode_trade(b: bytes) -> dict:
    """A TradeEvent, after its 8-byte discriminator."""
    sol, tokens = struct.unpack_from("<2Q", b, 32)
    out = {"mint": b58encode(b[:32]), "is_buy": bool(b[48]), "user": b58encode(b[49:81]),
           "timestamp": struct.unpack_from("<q", b, 81)[0]}
    vs, vt = struct.unpack_from("<2Q", b, 89)
    out.update(quote_amount=sol, token_amount=tokens, virtual_quote_reserves=vs,
               virtual_token_reserves=vt, quote_mint=WSOL)
    # Walk the variable-length part to reach the quote fields, which newer events append.
    o = 105 + 16 + 32 + 16 + 32 + 16 + 1 + 24 + 8   # ends after last_update_timestamp
    if len(b) >= o + 4:
        o += 4 + struct.unpack_from("<I", b, o)[0]  # ix_name
        o += 1 + 32                                 # mayhem_mode, cashback x2, buyback x2
        if len(b) >= o + 4:
            o += 4 + 34 * struct.unpack_from("<I", b, o)[0]  # shareholders: pubkey + u16
            if len(b) >= o + 48 and _key(b, o) not in (None, WSOL):
                out["quote_mint"] = _key(b, o)
                out["quote_amount"], out["virtual_quote_reserves"] = struct.unpack_from("<2Q", b, o + 32)
    return out


def price(quote_reserves: int, token_reserves: int, quote_decimals: int | None) -> float | None:
    if not token_reserves or quote_decimals is None:
        return None
    return quote_reserves / 10**quote_decimals / (token_reserves / 10**TOKEN_DECIMALS)


# ---------------------------------------------------------------- lookups

def _metaplex_name(b: bytes | None) -> dict:
    """name, symbol and uri from a Metaplex metadata account."""
    if not b:
        return {}
    out, o = {}, 65
    for field in ("name", "symbol", "uri"):
        n = struct.unpack_from("<I", b, o)[0]
        out[field] = b[o + 4:o + 4 + n].rstrip(b"\0").decode("utf-8", "replace").strip()
        o += 4 + n
    return out


def quote_info(rpc: Rpc, mint: str) -> dict:
    known = {WSOL: ("SOL", 9), USDC: ("USDC", 6)}
    if mint in known:
        symbol, decimals = known[mint]
    else:  # a coin paired with another token
        symbol, decimals = None, rpc.call("getTokenSupply", [mint])["value"]["decimals"]
    return {"mint": mint, "symbol": symbol, "decimals": decimals}


def get_token(rpc: Rpc, mint: str) -> dict:
    curve_key = curve_address(mint)
    meta_key = pda([b"metadata", b58decode(METAPLEX), b58decode(mint)], METAPLEX)
    raw, meta_raw = rpc.accounts([curve_key, meta_key])
    if not raw:  # missing, or an empty account someone sent SOL to
        raise NotFound(f"{mint} has no PumpFun bonding curve")
    c = decode_curve(raw)
    quote = quote_info(rpc, c["quote_mint"])
    meta = _metaplex_name(meta_raw)
    if not meta:  # newer coins keep the metadata in the Token-2022 mint itself
        acc = rpc.call("getAccountInfo", [mint, {"encoding": "jsonParsed", "commitment": "confirmed"}])["value"]
        data = acc["data"] if acc else {}
        info = data["parsed"]["info"] if isinstance(data, dict) and data else {}
        for ext in info.get("extensions", []):
            if ext["extension"] == "tokenMetadata":
                meta = {k: ext["state"].get(k) for k in ("name", "symbol", "uri")}

    status, pool_key, p = "bonding_curve", None, None
    if c["complete"]:
        status, pool_key = "migrating", pool_address(mint, c["quote_mint"])
        pool_raw = rpc.accounts([pool_key])[0]
        if pool_raw:
            status = "graduated"
            pool = decode_pool(pool_raw)
            base, q = rpc.accounts([pool["base_account"], pool["quote_account"]])
            # offset 64: amount, in both SPL Token and Token-2022 accounts
            base_amount, quote_amount = (struct.unpack_from("<Q", a, 64)[0] for a in (base, q))
            p = price(quote_amount + pool["virtual_quote_reserves"], base_amount, quote["decimals"])
        else:
            pool_key = None
            if c["virtual_token_reserves"] == 0:  # emptied, but no PumpSwap pool: migrated before PumpSwap
                status = "graduated_raydium"
    else:
        p = price(c["virtual_quote_reserves"], c["virtual_token_reserves"], quote["decimals"])
    supply = c["token_total_supply"] / 10**TOKEN_DECIMALS
    progress = 100.0 if c["complete"] else \
        max(0.0, min(100.0, 100 * (1 - c["real_token_reserves"] / INITIAL_REAL_TOKENS)))
    return {"mint": mint, "name": meta.get("name"), "symbol": meta.get("symbol"), "uri": meta.get("uri"),
            "status": status, "price": p, "market_cap": None if p is None else p * supply, "quote": quote,
            "progress_pct": round(progress, 2), "total_supply": supply, "creator": c["creator"],
            "is_mayhem_mode": c["is_mayhem_mode"], "bonding_curve": curve_key, "pool": pool_key,
            "reserves": {k: str(c[k]) for k in ("virtual_token_reserves", "virtual_quote_reserves",
                                                "real_token_reserves", "real_quote_reserves")}}


def trades_in_transaction(tx: dict) -> list:
    """Every PumpFun TradeEvent in a getTransaction result (encoding json)."""
    meta = tx["meta"]
    loaded = meta.get("loadedAddresses") or {}
    keys = tx["transaction"]["message"]["accountKeys"] + loaded.get("writable", []) + loaded.get("readonly", [])
    out = []
    for group in meta.get("innerInstructions") or []:
        for ix in group["instructions"]:
            if keys[ix["programIdIndex"]] == PUMP:
                data = b58decode(ix["data"])
                if data[:8] == EVENT_CPI and data[8:16] == TRADE_DISC:
                    out.append(decode_trade(data[16:]))
    return out


def get_trades(rpc: Rpc, mint: str, limit: int = 10) -> list:
    """Latest bonding-curve trades of a coin, newest first.

    Costs one getTransaction per successful signature, at most limit * 3. Busy coins have many
    failed transactions, so it lists 200 signatures and skips the failed ones for free.
    """
    curve = curve_address(mint)
    sigs = rpc.call("getSignaturesForAddress", [curve, {"limit": 200, "commitment": "confirmed"}])
    if not sigs:
        raise NotFound(f"{mint} has no PumpFun bonding curve")
    out, decimals = [], {}
    for s in [s for s in sigs if not s["err"]][:limit * 3]:
        tx = rpc.call("getTransaction", [s["signature"], {"encoding": "json", "commitment": "confirmed",
                                                          "maxSupportedTransactionVersion": 1}])
        for t in reversed(trades_in_transaction(tx) if tx else []):
            if t["mint"] != mint:
                continue
            q = t["quote_mint"]
            if q not in decimals:
                decimals[q] = quote_info(rpc, q)["decimals"]
            out.append({"signature": s["signature"], "slot": s["slot"], "timestamp": t["timestamp"], "mint": mint,
                        "side": "buy" if t["is_buy"] else "sell", "user": t["user"],
                        "quote_mint": q, "quote_amount": t["quote_amount"] / 10**decimals[q],
                        "token_amount": t["token_amount"] / 10**TOKEN_DECIMALS,
                        "price": price(t["virtual_quote_reserves"], t["virtual_token_reserves"], decimals[q])})
        if len(out) >= limit:
            break
    return out[:limit]
