#!/usr/bin/env python3
"""PumpFun API server: token price, bonding-curve progress, trades, launches and graduations over HTTP.

  python3 server.py                                      # token endpoints, no key needed
  NLN_API_KEY=... python3 server.py                      # adds live launches and graduations
  NLN_API_KEY=... python3 server.py --live launches,trades
  python3 server.py --replay examples/sample-events.jsonl  # live endpoints from a file, offline

Token endpoints need only the standard library. Live endpoints need: pip install -r requirements.txt
"""
from __future__ import annotations

import argparse
import collections
import json
import logging
import os
import queue
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pumpfun_chain as chain

log = logging.getLogger("pumpfun_api")
TOPICS = {"launches": "prod.rpc.solana.pumpfun.create",
          "trades": "prod.rpc.solana.pumpfun.trade",
          "graduations": "prod.rpc.solana.pumpfun.graduate"}
KIND_OF = {topic: kind for kind, topic in TOPICS.items()}
OPENAPI = Path(__file__).with_name("openapi.json")


def _int(v) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def normalize(kind: str, e: dict) -> dict:
    """Turn a decoded stream event (numbers as strings, raw units) into the API's JSON shape."""
    out = {"type": kind[:-1] if kind != "launches" else "launch", "mint": e.get("mint"),
           "signature": e.get("signature"), "slot": _int(e.get("slot")), "timestamp": _int(e.get("timestamp"))}
    sol_price = chain.price(_int(e.get("virtual_sol_reserves")), _int(e.get("virtual_token_reserves")), 9) or None
    # Coins paired with another token have zeros in the SOL fields: report null, not "0 SOL".
    in_sol = e.get("quote_mint") in (None, "", chain.WSOL, "1" * 32)
    if kind == "launches":
        supply = _int(e.get("token_total_supply")) / 1e6
        out.update(name=e.get("name"), symbol=e.get("symbol"), uri=e.get("uri"),
                   creator=e.get("creator") or e.get("user"), bonding_curve=e.get("bonding_curve"),
                   price_sol=sol_price, market_cap_sol=sol_price and sol_price * supply)
    elif kind == "trades":
        name = (e.get("ix_name") or "").lower()
        side = "buy" if name.startswith("buy") else "sell" if name.startswith("sell") else None
        if isinstance(e.get("is_buy"), bool):
            side = "buy" if e["is_buy"] else "sell"
        out.update(side=side, user=e.get("user"),
                   sol_amount=_int(e.get("sol_amount")) / 1e9 if in_sol and sol_price else None,
                   token_amount=_int(e.get("token_amount")) / 1e6, price_sol=sol_price)
    else:
        out.update(pool=e.get("pool"), bonding_curve=e.get("bonding_curve"),
                   sol_amount=_int(e.get("sol_amount")) / 1e9 if in_sol else None,
                   token_amount=_int(e.get("mint_amount")) / 1e6)
    return out


class Hub:
    """Keeps the latest events of each kind and fans new ones out to /stream clients."""

    def __init__(self, kinds, keep: int = 1000):
        self.recent = {k: collections.deque(maxlen=keep) for k in kinds}
        self.clients: set = set()
        self.lock = threading.Lock()
        self.error: str | None = None

    def publish(self, kind: str, event: dict) -> None:
        item = normalize(kind, event)
        with self.lock:
            self.recent[kind].append(item)
            for q in self.clients:
                try:
                    q.put_nowait((kind, item))
                except queue.Full:
                    pass  # a slow client misses events; it never slows the others down

    def latest(self, kind: str, limit: int, mint: str | None) -> list:
        with self.lock:
            items = list(self.recent[kind])
        return [i for i in reversed(items) if not mint or i["mint"] == mint][:limit]

    def connect(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=1000)
        with self.lock:
            self.clients.add(q)
        return q

    def disconnect(self, q) -> None:
        with self.lock:
            self.clients.discard(q)


class Cache:
    """Short cache so a dashboard polling one token doesn't burn RPC requests."""

    def __init__(self, ttl: float):
        self.ttl, self.data, self.lock = ttl, {}, threading.Lock()

    def get(self, key, make):
        now = time.monotonic()
        with self.lock:
            hit = self.data.get(key)
            if hit and now - hit[0] < self.ttl:
                return hit[1]
        value = make()
        with self.lock:
            if len(self.data) > 5000:
                self.data.clear()
            self.data[key] = (time.monotonic(), value)
        return value


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class Handler(BaseHTTPRequestHandler):
    server_version = "pumpfun-api"

    def do_GET(self):
        url = urlsplit(self.path)
        query = {k: v[-1] for k, v in parse_qs(url.query).items()}
        parts = [p for p in url.path.split("/") if p]
        try:
            if parts == ["stream"]:
                return self.stream(query)
            self.reply(200, self.route(parts, query))
        except ApiError as e:
            self.reply(e.status, {"error": str(e)})
        except chain.NotFound as e:
            self.reply(404, {"error": str(e)})
        except chain.RpcError as e:
            self.reply(502, {"error": f"Solana RPC: {e}"})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            log.exception("GET %s", url.path)
            self.reply(500, {"error": "internal error"})

    def route(self, parts, query):
        app = self.server
        if parts == ["openapi.json"]:
            return json.loads(OPENAPI.read_text())
        if parts in ([], ["health"]):
            return {"ok": app.hub.error is None, "live": sorted(app.hub.recent), "live_error": app.hub.error,
                    "docs": "/openapi.json"}
        if parts[0] == "tokens" and len(parts) in (2, 3):
            mint = parts[1]
            if not chain.is_pubkey(mint):
                raise ApiError(400, f"{mint!r} is not a valid Solana address")
            if len(parts) == 2:
                return app.cache.get(("token", mint), lambda: chain.get_token(app.rpc, mint))
            if parts[2] == "trades":
                n = self.limit(query, 10, 50)
                return app.cache.get(("trades", mint, n),
                                     lambda: {"trades": chain.get_trades(app.rpc, mint, n)})
        if len(parts) == 1 and parts[0] in TOPICS:
            kind = parts[0]
            self.need_live([kind])
            return {kind: app.hub.latest(kind, self.limit(query, 50, 1000), query.get("mint"))}
        raise ApiError(404, "no such endpoint, see /openapi.json")

    @staticmethod
    def limit(query, default: int, most: int) -> int:
        try:
            n = int(query.get("limit", default))
        except ValueError:
            n = 0
        if not 1 <= n <= most:
            raise ApiError(400, f"limit must be a number from 1 to {most}")
        return n

    def need_live(self, kinds) -> None:
        hub = self.server.hub
        for k in kinds:
            if k not in TOPICS:
                raise ApiError(400, f"unknown type {k!r}, use {', '.join(TOPICS)}")
            if k not in hub.recent:
                raise ApiError(503, f"{k} is not on. Set NLN_API_KEY and start the server with --live {k}")
        if hub.error:
            raise ApiError(503, f"live stream stopped: {hub.error}")

    def stream(self, query) -> None:
        hub, mint = self.server.hub, query.get("mint")
        kinds = [k for k in query.get("types", "").split(",") if k] or sorted(hub.recent)
        if not kinds:
            raise ApiError(503, "live events are off. Set NLN_API_KEY, or use --replay")
        self.need_live(kinds)
        q = hub.connect()
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(b": connected\n\n")
            while not hub.error:
                try:
                    kind, item = q.get(timeout=15)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    continue
                if kind in kinds and (not mint or item["mint"] == mint):
                    self.wfile.write(f"event: {item['type']}\ndata: {json.dumps(item)}\n\n".encode())
        except OSError:
            pass  # client left
        finally:
            hub.disconnect(q)

    def reply(self, status: int, body) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        log.debug("%s %s", self.address_string(), fmt % args)


class App(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, rpc, hub, cache_seconds: float = 2):
        super().__init__(address, Handler)
        self.rpc, self.hub, self.cache = rpc, hub, Cache(cache_seconds)


def run_live(hub: Hub, kinds, api_key: str) -> None:
    import nln_stream
    try:
        for topic, event in nln_stream.merge([TOPICS[k] for k in kinds], api_key):
            hub.publish(KIND_OF[topic], event)
    except Exception as e:  # a rejected key: report it on /health and in every live endpoint
        hub.error = str(e)
        log.error("live stream stopped: %s", e)


def run_replay(hub: Hub, path: str, delay: float) -> None:
    for line in Path(path).read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            rec = json.loads(line)
            hub.publish(KIND_OF[rec["topic"]], rec["event"])
            time.sleep(delay)
    log.info("replay finished")


def main() -> None:
    ap = argparse.ArgumentParser(description="PumpFun API server")
    ap.add_argument("--host", default="127.0.0.1", help="0.0.0.0 to accept connections from other machines")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--rpc", help="Solana RPC URL (default: NoLimitNodes with NLN_API_KEY, else public)")
    ap.add_argument("--live", default="launches,graduations",
                    help="comma list of launches, graduations, trades; each uses one stream of your plan")
    ap.add_argument("--replay", metavar="FILE", help="serve live endpoints from a JSONL file, no key needed")
    ap.add_argument("--replay-delay", type=float, default=0.5, help="seconds between replayed events")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    kinds = [k.strip() for k in args.live.split(",") if k.strip()]
    if set(kinds) - set(TOPICS):
        ap.error(f"--live takes {', '.join(TOPICS)}")

    key = os.environ.get("NLN_API_KEY", "").strip()
    if args.replay:
        hub = Hub(TOPICS)
        worker = (run_replay, (hub, args.replay, args.replay_delay))
    elif key and kinds:
        try:
            import grpc_tools  # noqa: F401
        except ImportError:
            raise SystemExit("Live endpoints need gRPC: pip install -r requirements.txt")
        hub = Hub(kinds)
        worker = (run_live, (hub, kinds, key))
    else:
        hub, worker = Hub([]), None
        log.info("live endpoints are off (no NLN_API_KEY); token endpoints work")
    app = App((args.host, args.port), chain.Rpc(args.rpc), hub)
    if worker:
        threading.Thread(target=worker[0], args=worker[1], daemon=True).start()
    log.info("PumpFun API on http://%s:%d", args.host, app.server_port)
    try:
        app.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
