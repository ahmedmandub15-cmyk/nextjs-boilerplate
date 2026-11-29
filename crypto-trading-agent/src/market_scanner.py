"""Public market and macro inputs. No wallet or signer."""
import json
import time
from email.utils import parsedate_to_datetime
from xml.etree import ElementTree

from .common import Blocked, SOL, USDC, TOKEN, MAINNET, PAIR, number, read_url, rpc


def feed(url, max_age):
    tree = ElementTree.fromstring(read_url(url))
    items = []
    for node in tree.findall(".//item"):
        try:
            stamp = parsedate_to_datetime(node.findtext("pubDate")).timestamp()
        except (TypeError, ValueError, OverflowError):
            continue
        title = (node.findtext("title") or "").strip()
        if title and 0 <= time.time() - stamp <= max_age:
            items.append({"title": title[:250], "time": stamp})
    return sorted(items, key=lambda x: x["time"], reverse=True)[:12]


def snapshot(cfg, rules):
    start = time.time()
    if rpc(cfg, "getGenesisHash", []) != MAINNET:
        raise Blocked("El RPC no es Solana mainnet")
    accounts = rpc(cfg, "getMultipleAccounts", [[SOL, USDC], {"encoding": "jsonParsed",
                                                             "commitment": "finalized"}])["value"]
    if len(accounts) != 2:
        raise Blocked("Faltan mints")
    for acc, decimals in zip(accounts, [9, 6]):
        parsed = (acc or {}).get("data", {}).get("parsed", {})
        info = parsed.get("info", {})
        if (not acc or acc["owner"] != TOKEN or parsed.get("type") != "mint"
                or not info.get("isInitialized") or info.get("decimals") != decimals):
            raise Blocked("Mint o programa SPL inesperado")
        if decimals == 9 and (info.get("mintAuthority") or info.get("freezeAuthority")):
            raise Blocked("Autoridad inesperada en WSOL")
    pools = json.loads(read_url(cfg["MARKET_API"].rstrip("/") + "/token-pairs/v1/solana/" + SOL))
    matches = [p for p in pools if p.get("chainId") == "solana" and
               p["baseToken"]["address"] == SOL and p["quoteToken"]["address"] == USDC and
               p.get("pairAddress") and (p.get("liquidity") or {}).get("usd") is not None]
    if not matches:
        raise Blocked("Sin pool SOL/USDC identificado")
    p = max(matches, key=lambda row: number(row["liquidity"]["usd"]))
    market = {"pair": PAIR, "pool": p["pairAddress"], "time": start,
              "price": number(p["priceNative"]), "liquidity": number(p["liquidity"]["usd"]),
              "volume": number(p["volume"]["h24"]), "momentum": p.get("priceChange", {}).get("h1"),
              "news": [], "macro": []}
    for field, var, age in [("news", "NEWS_RSS", rules["max_news_age_hours"] * 3600),
                            ("macro", "MACRO_RSS", rules["max_macro_age_days"] * 86400)]:
        try:
            market[field] = feed(cfg[var], age)
        except (OSError, ValueError, ElementTree.ParseError, Blocked):
            pass  # Empty feed blocks entries. Protective exits can still be evaluated.
    return market
