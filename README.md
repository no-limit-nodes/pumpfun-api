<h1 align="center">PumpFun API: Token Price, Bonding Curve, Trades, Launches and Graduations</h1>

<p align="center">
  <b>A free, self-hosted pump.fun API. Start one Python file and query any PumpFun token over HTTP, no API key needed.</b><br>
  <sub>Token endpoints read price, market cap, bonding-curve progress and trades directly from Solana. Add a <a href="https://nolimitnodes.com">NoLimitNodes</a> key for live launches, graduations and trades over REST and Server-Sent Events.</sub>
</p>

<p align="center">
  <a href="./LICENSE"><img alt="MIT License" src="https://img.shields.io/badge/license-MIT-lightgrey?style=flat-square"></a>
  <a href="#quickstart"><img alt="Python" src="https://img.shields.io/badge/language-Python-3776AB?style=flat-square"></a>
  <a href="./openapi.json"><img alt="OpenAPI 3.1" src="https://img.shields.io/badge/OpenAPI-3.1-green?style=flat-square"></a>
  <a href="#run-the-tests"><img alt="17 tests" src="https://img.shields.io/badge/tests-17-green?style=flat-square"></a>
  <a href="https://nolimitnodes.com"><img alt="Powered by NoLimitNodes" src="https://img.shields.io/badge/powered%20by-NoLimitNodes-FBDE00?style=flat-square&labelColor=000000"></a>
  <a href="https://solana.com"><img alt="Solana Mainnet" src="https://img.shields.io/badge/solana-mainnet-9945FF?style=flat-square"></a>
</p>

<p align="center">
  <a href="#quickstart">Quickstart</a> ·
  <a href="#endpoints">Endpoints</a> ·
  <a href="#live-launches-graduations-and-trades">Live data</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#limits">Limits</a> ·
  <a href="#faq">FAQ</a>
</p>

---

> [!NOTE]
> This is an independent project, not affiliated with pump.fun. It is read-only: it never signs transactions or asks for a private key. Nothing here is financial advice.

## What this is

A small HTTP server that answers the questions people want a **PumpFun API** for: what is this token's price, how far along the bonding curve is it, has it graduated, who is trading it, and what just launched.

```
$ curl http://127.0.0.1:8080/tokens/5kBWcpagrF5XVVBghcduM9AaqRdCx1cLj1twxTMwKTB2

{
  "mint": "5kBWcpagrF5XVVBghcduM9AaqRdCx1cLj1twxTMwKTB2",
  "name": "Rubi",
  "symbol": "Rubi",
  "status": "bonding_curve",
  "price": 3.1569053129995685e-08,
  "market_cap": 31.569053129995684,
  "quote": { "mint": "So11111111111111111111111111111111111111112", "symbol": "SOL", "decimals": 9 },
  "progress_pct": 7.97,
  "creator": "ANimKSTVwKCT36WmYvsPnpB2b8uZnfEQSqap6mwNQAxK",
  "bonding_curve": "EK4NG5AfnaaaCEocRWVXDhB6c1CuvGKtpeXPqEcz6HGA",
  "pool": null,
  ...
}
```

*Real output from 2026-12-07 on the free public RPC, shortened. The token is an example, not a recommendation.*

**If you've been looking for any of these, you're in the right place:**

- A **free PumpFun API** that works without an API key
- A **pump.fun token price API** with market cap, before and after graduation
- **Bonding curve progress** for any pump.fun coin
- A **pump.fun trades API**: the latest buys and sells of a token
- A **pump.fun new token API**: launches as they happen
- **PumpFun graduation** events with the PumpSwap pool address
- **PumpFun API docs** as an [OpenAPI file](./openapi.json) you can import into Postman or a client generator

## Quickstart

Python 3.9+. The token endpoints use only the standard library.

```bash
git clone https://github.com/no-limit-nodes/pumpfun-api.git
cd pumpfun-api
python3 server.py
```

In another terminal:

```bash
curl http://127.0.0.1:8080/tokens/<MINT>
curl "http://127.0.0.1:8080/tokens/<MINT>/trades?limit=5"
```

From Python, see [`examples/client.py`](./examples/client.py). From JavaScript:

```js
const token = await fetch(`http://127.0.0.1:8080/tokens/${mint}`).then(r => r.json())
console.log(token.symbol, token.price, token.quote.symbol, token.progress_pct + '%')
```

## Endpoints

| Endpoint | Returns | API key |
|---|---|---|
| `GET /tokens/{mint}` | Name, price, market cap, curve progress, status, creator, pool | No |
| `GET /tokens/{mint}/trades?limit=10` | Latest bonding-curve trades of one token (up to 50) | No |
| `GET /launches?limit=50` | Latest token launches | Yes |
| `GET /graduations?limit=50` | Latest graduations, with the PumpSwap pool | Yes |
| `GET /trades?limit=50&mint=` | Latest trades across all tokens | Yes |
| `GET /stream?types=launches,graduations&mint=` | The same events live, as Server-Sent Events | Yes |
| `GET /health` | Which live feeds are on, and any stream error | No |
| `GET /openapi.json` | The full API description | No |

Errors are JSON too: `{"error": "..."}` with status 400, 404, 502 (the Solana RPC failed) or 503 (the feed is not on).

### Token status

| `status` | Meaning | Where `price` comes from |
|---|---|---|
| `bonding_curve` | Still trading on the curve | The curve's virtual reserves |
| `migrating` | Curve is full, the pool does not exist yet | `null` |
| `graduated` | Trading on PumpSwap | The canonical PumpSwap pool |
| `graduated_raydium` | Left the curve with no canonical PumpSwap pool, as coins did before PumpSwap existed | `null` |

`price` and `market_cap` are in the token's **quote** currency. That is usually SOL, but PumpFun coins can also be paired with USDC or another token, so always read `quote`.

## Live launches, graduations and trades

Live endpoints use the [NoLimitNodes](https://nolimitnodes.com/products/pumpfun-data) decoded PumpFun streams. Get a key at [app.nolimitnodes.com/register](https://app.nolimitnodes.com/register) (5-day free Pro trial), then:

```bash
pip install -r requirements.txt
export NLN_API_KEY=your-api-key
python3 server.py                              # launches and graduations
python3 server.py --live launches,trades       # choose the feeds
```

```bash
curl "http://127.0.0.1:8080/launches?limit=5"
curl -N http://127.0.0.1:8080/stream           # live events until you press Ctrl+C
```

Each feed uses one stream of your plan. Pro includes 2 streams, which is why trades are off by default. With 3 or more, use `--live launches,graduations,trades`.

With a key set, the token endpoints also move from the public RPC to your NoLimitNodes RPC.

### Try it without a key

```bash
python3 server.py --replay examples/sample-events.jsonl
```

This serves the live endpoints from a sample file. Open [`examples/stream.html`](./examples/stream.html) in a browser within a few seconds to watch the events arrive.

### Options

| Flag | Default | What it does |
|---|---|---|
| `--host` | `127.0.0.1` | Use `0.0.0.0` to accept other machines |
| `--port` | `8080` | Port |
| `--live` | `launches,graduations` | Feeds to open when `NLN_API_KEY` is set |
| `--rpc URL` | NoLimitNodes with a key, otherwise public | Any Solana RPC |
| `--replay FILE` | off | Serve live endpoints from a JSONL file |

The server has no login or rate limiting of its own. Put it behind a reverse proxy before you expose it to the internet.

## How it works

**Price on the curve.** Every PumpFun coin has a bonding-curve account at the PDA `["bonding-curve", mint]` of program `6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P`. Its reserves give the price:

```text
price        = virtual_quote_reserves / 10^quote_decimals ÷ (virtual_token_reserves / 10^6)
market_cap   = price × total_supply
progress_pct = 100 × (1 − real_token_reserves / 793,100,000,000,000)
```

**Price after graduation.** The server derives the canonical PumpSwap pool, reads its two token accounts, and adds the pool's signed `virtual_quote_reserves` to the quote side, as the [PumpSwap docs](https://github.com/pump-fun/pump-public-docs) require.

**Trades.** PumpFun emits a `TradeEvent` as an inner instruction. The server lists the curve's recent signatures, skips the failed ones, and decodes the event from each transaction. It reads version 1 transactions too.

**Live events.** One gRPC stream per feed, already decoded, with automatic reconnect. The server keeps the latest 1,000 events of each type in memory.

### Use it as a library

```python
from pumpfun_chain import Rpc, get_token, get_trades

rpc = Rpc()
print(get_token(rpc, MINT)["market_cap"])
print(get_trades(rpc, MINT, limit=5))
```

## Limits

- `/tokens/{mint}/trades` covers the **bonding curve only**, not PumpSwap trades after graduation. It costs one RPC request per transaction, so on the public RPC keep `limit` small or you will hit HTTP 429.
- Launches, graduations and `/trades` start when the server starts. There is no history and nothing is saved to disk. For history, see [PumpFun historical data](https://nolimitnodes.com/products/historic-pump-fun).
- Live events report SOL amounts. For trades in coins paired with another token, `sol_amount` and `price_sol` are `null`; use `/tokens/{mint}` for those.
- Prices are spot prices before fees and slippage.
- Token results are cached for 2 seconds.

## Run the tests

```bash
python3 -m unittest discover -s tests   # 17 tests, offline
```

They use real mainnet accounts and trade events saved in `tests/fixtures.json`. Two tests cover the gRPC stream with a local server and are skipped if `grpcio` is not installed.

## Repo layout

```
pumpfun-api/
├── server.py            HTTP server, live feeds, Server-Sent Events
├── pumpfun_chain.py     Reads curves, pools and trades from Solana
├── nln_stream.py        NoLimitNodes gRPC stream client
├── openapi.json         API description
├── examples/            Python client, browser page, sample events
└── tests/               Offline tests and fixtures
```

## FAQ

<details>
<summary><b>Is there a free PumpFun API?</b></summary>

Yes, this one. The token endpoints run on your machine against the free public Solana RPC and need no key. Live launches, graduations and trades need a NoLimitNodes key, which has a 5-day free trial.
</details>

<details>
<summary><b>Do I need a PumpFun API key?</b></summary>

Not for token price, curve progress or a token's trades. This project reads the blockchain and does not call pump.fun's website.
</details>

<details>
<summary><b>How do I get the price of a pump.fun token?</b></summary>

`curl http://127.0.0.1:8080/tokens/<MINT>` and read `price` and `quote`. It works while the coin is on the bonding curve and after it graduates to PumpSwap.
</details>

<details>
<summary><b>How do I get new pump.fun tokens in real time?</b></summary>

Start the server with `NLN_API_KEY` set and connect to `/stream?types=launches`. Any Server-Sent Events client works, including `EventSource` in a browser.
</details>

<details>
<summary><b>Can I create, buy or sell tokens with it?</b></summary>

No. It is read-only. For trading code, see [pumpfun-sniper-bot](https://github.com/no-limit-nodes/pumpfun-sniper-bot), which paper-trades by default.
</details>

<details>
<summary><b>Why is the price null?</b></summary>

Either the curve has just filled and the pool is not created yet (`migrating`), or the coin has no canonical PumpSwap pool (`graduated_raydium`).
</details>

## Learn more on NoLimitNodes Academy

- [PumpFun WebSocket vs gRPC vs decoded streams](https://nolimitnodes.com/academy/pumpfun-websocket-vs-grpc-vs-decoded-stream). Three ways to follow PumpFun, compared.
- [How Solana pool types work](https://nolimitnodes.com/academy/solana-amm-pool-types-raydium-orca-meteora-pumpswap). Bonding curves, PumpSwap, Raydium, Orca and Meteora.
- [Solana RPC 429 rate limits](https://nolimitnodes.com/academy/solana-rpc-429-rate-limits). What to do when the public RPC throttles you.
- [NoLimitNodes Academy](https://nolimitnodes.com/academy). All lessons.

## Related resources

- [PumpFun data streams](https://nolimitnodes.com/products/pumpfun-data) and the [Enhanced Streams docs](https://nolimitnodes.com/docs/api-reference/enhanced-streams/overview)
- [pumpfun-telegram-alert-bot](https://github.com/no-limit-nodes/pumpfun-telegram-alert-bot): launch, whale and graduation alerts
- [solana-token-holders](https://github.com/no-limit-nodes/solana-token-holders): every holder of a token
- [solana-token-risk-scanner](https://github.com/no-limit-nodes/solana-token-risk-scanner): check a token's authorities before you buy
- [pump-public-docs](https://github.com/pump-fun/pump-public-docs): the official program docs and IDLs

## Contributing

Issues and pull requests are welcome. Run the tests first, and update `openapi.json` when you change a response.

## License

Released under the [MIT License](./LICENSE).

## Related repositories

More open-source tools from NoLimitNodes:

- [pumpfun-historical-data](https://github.com/no-limit-nodes/pumpfun-historical-data): Pump.fun historical data sample with DuckDB backtesting recipes
- [pumpfun-sniper-bot](https://github.com/no-limit-nodes/pumpfun-sniper-bot): Open-source pump.fun sniper bot with paper trading by default
- [pumpfun-telegram-alert-bot](https://github.com/no-limit-nodes/pumpfun-telegram-alert-bot): Pump.fun launch, graduation and whale alerts to Telegram or Discord
- [dexscreener-api-alternative](https://github.com/no-limit-nodes/dexscreener-api-alternative): Self-hosted token price, liquidity and pool API for Solana
- [solana-token-risk-scanner](https://github.com/no-limit-nodes/solana-token-risk-scanner): Check mint authority, freeze authority and risky Token-2022 extensions

See [all NoLimitNodes repositories](https://github.com/no-limit-nodes).

---

<p align="center">
  <b>Live PumpFun launches, trades and graduations, already decoded.</b><br>
  <a href="https://app.nolimitnodes.com/register">Register, get a 5-day free Pro trial, grab your API key →</a>
</p>
