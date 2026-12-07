"""Offline tests: python3 -m unittest discover -s tests

fixtures.json holds real mainnet accounts and trade events captured on 2026-12-07.
The gRPC tests run against a local server and are skipped when grpcio is not installed.
"""
import json
import os
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import pumpfun_chain as chain  # noqa: E402
import server  # noqa: E402

FIX = json.loads((ROOT / "tests/fixtures.json").read_text())
ON_CURVE = "5kBWcpagrF5XVVBghcduM9AaqRdCx1cLj1twxTMwKTB2"
GRADUATED = "DnfNRX2zzuqJRfUdRVYofw1Bneppkvkx6V8PGiQ4pump"
SAMPLE = ROOT / "examples/sample-events.jsonl"


class FakeRpc(chain.Rpc):
    """Answers from the fixtures."""

    def __init__(self):
        self.calls = []

    def call(self, method, params):
        self.calls.append(method)
        if method == "getMultipleAccounts":
            return {"value": [{"data": [FIX["accounts"][k], "base64"]} if k in FIX["accounts"] else None
                              for k in params[0]]}
        if method == "getAccountInfo":
            return {"value": {"data": {"parsed": {"info": {"extensions": [
                {"extension": "tokenMetadata", "state": {"name": "Test", "symbol": "TST", "uri": "u"}}]}}}}}
        if method == "getSignaturesForAddress":
            return [{"signature": "bad", "slot": 3, "err": {"x": 1}}, {"signature": "ok", "slot": 2, "err": None}]
        if method == "getTransaction":
            assert params[0] == "ok", "failed transactions must not be fetched"
            return {"transaction": {"message": {"accountKeys": ["x"]}},
                    "meta": {"loadedAddresses": {"writable": [], "readonly": [chain.PUMP]},
                             "innerInstructions": [{"instructions": [
                                 {"programIdIndex": 1, "data": FIX["events"]["sol_sell"]}]}]}}
        raise AssertionError(method)


def get(app, path):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{app.server_port}{path}", timeout=10) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


class ChainTest(unittest.TestCase):
    def test_addresses(self):
        self.assertEqual(chain.curve_address(ON_CURVE), "EK4NG5AfnaaaCEocRWVXDhB6c1CuvGKtpeXPqEcz6HGA")
        self.assertEqual(chain.pool_address(GRADUATED), "F4uKZKd1cJ4GQ3iMDKdWXgUAAomfjHRRQKNQdz3GwcK5")
        self.assertFalse(chain.is_pubkey("0OIl"))

    def test_token_on_curve(self):
        t = chain.get_token(FakeRpc(), ON_CURVE)
        self.assertEqual((t["status"], t["symbol"], t["quote"]["symbol"]), ("bonding_curve", "TST", "SOL"))
        self.assertAlmostEqual(t["market_cap"], 30.843, places=2)
        self.assertEqual(t["progress_pct"], 6.48)

    def test_graduated_token_is_priced_from_the_pool(self):
        t = chain.get_token(FakeRpc(), GRADUATED)
        self.assertEqual((t["status"], t["progress_pct"]), ("graduated", 100.0))
        self.assertAlmostEqual(t["price"], 0.000546, delta=0.00002)

    def test_unknown_token(self):
        with self.assertRaises(chain.NotFound):
            chain.get_token(FakeRpc(), chain.USDC)

    def test_old_short_curve_account(self):
        raw = chain.CURVE_DISC + b"\1" * 40 + b"\0"
        c = chain.decode_curve(raw)
        self.assertEqual((c["creator"], c["quote_mint"], c["complete"]), (None, chain.WSOL, False))

    def test_trades_skip_failed_transactions(self):
        trades = chain.get_trades(FakeRpc(), ON_CURVE, 5)
        self.assertEqual(len(trades), 1)
        self.assertEqual((trades[0]["side"], trades[0]["quote_amount"]), ("sell", 0.048550578))

    def test_trade_paired_with_another_token(self):
        t = chain.decode_trade(chain.b58decode(FIX["events"]["zec_buy"])[16:])
        self.assertEqual(t["quote_mint"], "A7bdiYdS5GjqGFtxf17ppRHtDKPkkRqbKtR27dxvQXaS")
        self.assertEqual((t["is_buy"], t["quote_amount"]), (True, 378716))

    def test_rpc_retries_429(self):
        hits = []

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                hits.append(1)
                self.rfile.read(int(self.headers["Content-Length"]))
                body = b'{"result": 7}'
                self.send_response(429 if len(hits) == 1 else 200)
                self.send_header("Retry-After", "0")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.assertEqual(chain.Rpc(f"http://127.0.0.1:{srv.server_port}").call("x", []), 7)
        self.assertEqual(len(hits), 2)

    def test_key_is_only_sent_to_the_nln_endpoint(self):
        with mock.patch.dict(os.environ, {"NLN_API_KEY": "k"}):
            self.assertEqual(chain.Rpc().headers["x-api-key"], "k")
            self.assertNotIn("x-api-key", chain.Rpc("http://other").headers)


class ServerTest(unittest.TestCase):
    def start(self, kinds=tuple(server.TOPICS)):
        app = server.App(("127.0.0.1", 0), FakeRpc(), server.Hub(kinds))
        threading.Thread(target=app.serve_forever, daemon=True).start()
        self.addCleanup(app.server_close)
        self.addCleanup(app.shutdown)
        return app

    def test_token_endpoint_and_cache(self):
        app = self.start()
        self.assertEqual(get(app, f"/tokens/{ON_CURVE}")[0], 200)
        n = len(app.rpc.calls)
        self.assertEqual(get(app, f"/tokens/{ON_CURVE}")[1]["mint"], ON_CURVE)
        self.assertEqual(len(app.rpc.calls), n)

    def test_errors(self):
        app = self.start(["launches"])
        self.assertEqual(get(app, "/tokens/nope")[0], 400)
        self.assertEqual(get(app, f"/tokens/{chain.USDC}")[0], 404)
        self.assertEqual(get(app, "/launches?limit=0")[0], 400)
        self.assertEqual(get(app, "/trades")[0], 503)
        self.assertEqual(get(app, "/stream?types=bogus")[0], 400)
        self.assertEqual(get(app, "/what")[0], 404)

    def test_replay(self):
        app = self.start()
        server.run_replay(app.hub, str(SAMPLE), 0)
        launches = get(app, "/launches")[1]["launches"]
        self.assertEqual(len(launches), 2)
        self.assertEqual(launches[-1]["symbol"], "CAT")
        self.assertAlmostEqual(launches[-1]["market_cap_sol"], 27.96, places=2)
        self.assertEqual(len(get(app, "/trades")[1]["trades"]), 5)
        self.assertEqual(len(get(app, "/trades?mint=" + launches[-1]["mint"])[1]["trades"]), 4)
        self.assertEqual(get(app, "/graduations")[1]["graduations"][0]["type"], "graduation")

    def test_sides_and_non_sol_pairs(self):
        base = {"mint": "m", "virtual_sol_reserves": "30000000000", "virtual_token_reserves": "1073000000000000"}
        side = lambda **e: server.normalize("trades", {**base, **e})["side"]  # noqa: E731
        self.assertEqual(side(ix_name="buy_exact_sol_in"), "buy")
        self.assertEqual(side(ix_name="sell_v3"), "sell")
        self.assertIsNone(side(ix_name="multi_hop_swap"))
        self.assertEqual(side(ix_name="multi_hop_swap", is_buy=False), "sell")
        other = server.normalize("trades", {"mint": "m", "virtual_sol_reserves": "0", "sol_amount": "0",
                                            "virtual_token_reserves": "1"})
        self.assertIsNone(other["sol_amount"])
        self.assertIsNone(other["price_sol"])

    def test_sse_stream_filters_by_type(self):
        app = self.start()
        with urllib.request.urlopen(f"http://127.0.0.1:{app.server_port}/stream?types=graduations", timeout=10) as r:
            self.assertEqual(r.readline(), b": connected\n")
            r.readline()
            server.run_replay(app.hub, str(SAMPLE), 0)
            self.assertEqual(r.readline(), b"event: graduation\n")
            self.assertEqual(json.loads(r.readline()[6:])["type"], "graduation")

    def test_openapi_lists_every_route(self):
        paths = get(self.start(), "/openapi.json")[1]["paths"]
        self.assertEqual(set(paths), {"/health", "/tokens/{mint}", "/tokens/{mint}/trades", "/launches",
                                      "/graduations", "/trades", "/stream"})


try:
    import grpc
    import grpc_tools  # noqa: F401
except ImportError:
    grpc = None


@unittest.skipUnless(grpc, "grpcio is not installed")
class LiveTest(unittest.TestCase):
    def serve(self, key="good"):
        from concurrent import futures
        import nln_stream
        pb, pb_grpc = nln_stream.load_stubs()
        events = [json.loads(x) for x in SAMPLE.read_text().splitlines() if x.startswith("{")]

        class Fake(pb_grpc.StreamServiceServicer):
            def Subscribe(self, request, context):
                if dict(context.invocation_metadata()).get("x-api-key") != key:
                    context.abort(grpc.StatusCode.UNAUTHENTICATED, "bad key")
                for e in events:
                    if e["topic"] == request.topic:
                        yield pb.SubscribeResponse(topic=request.topic, payload=json.dumps(e["event"]).encode())
                while context.is_active():
                    time.sleep(0.05)

        srv = grpc.server(futures.ThreadPoolExecutor(8))
        pb_grpc.add_StreamServiceServicer_to_server(Fake(), srv)
        port = srv.add_insecure_port("127.0.0.1:0")
        srv.start()
        self.addCleanup(lambda: srv.stop(0).wait())
        return {"NLN_STREAM_ENDPOINT": f"127.0.0.1:{port}", "NLN_STREAM_INSECURE": "1"}

    def run_live(self, key):
        hub = server.Hub(["launches", "graduations"])
        env = mock.patch.dict(os.environ, self.serve())
        env.start()
        self.addCleanup(env.stop)
        threading.Thread(target=server.run_live, args=(hub, list(hub.recent), key), daemon=True).start()
        return hub

    def wait(self, check):
        end = time.time() + 10
        while not check() and time.time() < end:
            time.sleep(0.05)
        self.assertTrue(check())

    def test_events_arrive(self):
        hub = self.run_live("good")
        self.wait(lambda: len(hub.recent["launches"]) == 2 and len(hub.recent["graduations"]) == 1)

    def test_rejected_key_is_reported(self):
        hub = self.run_live("wrong")
        self.wait(lambda: hub.error)
        self.assertIn("UNAUTHENTICATED", hub.error)


if __name__ == "__main__":
    unittest.main()
