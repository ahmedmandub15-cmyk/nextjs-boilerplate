"""The official Phantom stdio server holds credentials. Only explicit enrollment pins identity."""
import base64
import json
import os
import stat
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

from .common import Blocked, ROOT, USDC, MAINNET, rpc


class IdentityChanged(Blocked):
    pass


@asynccontextmanager
async def connect():
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    session_file = Path.home() / ".phantom-mcp/session.json"
    if not session_file.is_file() or stat.S_IMODE(session_file.stat().st_mode) & 0o077:
        raise Blocked("Sesión Phantom ausente o permisos distintos de privados")
    binary = ROOT / "node_modules/.bin/phantom"
    if not binary.is_file():
        raise Blocked("Falta la CLI oficial local")
    server = StdioServerParameters(command=str(binary), args=["--mcp"])
    with open(os.devnull, "w") as quiet:
        async with stdio_client(server, errlog=quiet) as (reader, writer):
            async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=25)) as session:
                await session.initialize()
                yield session


async def call(session, name, **params):
    result = await session.call_tool(name, params)
    if result.isError:
        raise Blocked("Phantom rechazó " + name)
    value = result.structuredContent
    if value is None:
        value = json.loads(result.content[0].text)
    if not isinstance(value, dict):
        raise Blocked("Formato MCP desconocido")
    return value


async def identity(session, cfg, pin):
    local = await call(session, "wallet_status")
    if local.get("connected") is not True:
        raise Blocked("La sesión local requiere autenticación")
    info = await call(session, "wallet_addresses", derivationIndex=0)
    addresses = [x["address"] for x in info["addresses"] if x["addressType"].lower() == "solana"]
    result = {"address": cfg["PHANTOM_PUBLIC_KEY"], "walletId": info["walletId"],
              "organizationId": local["organizationId"]}
    if (not all(result.values()) or addresses != [result["address"]]
            or local.get("walletId") != result["walletId"] or (pin and pin != result)):
        raise IdentityChanged("Dirección o identidad Phantom distinta de la autorizada")
    return result


def balances(cfg):
    if rpc(cfg, "getGenesisHash", []) != MAINNET:
        raise Blocked("Red incorrecta")
    address = cfg["PHANTOM_PUBLIC_KEY"]
    sol = rpc(cfg, "getBalance", [address, {"commitment": "finalized"}])["value"]
    accounts = rpc(cfg, "getTokenAccountsByOwner", [address, {"mint": USDC},
                   {"encoding": "jsonParsed", "commitment": "finalized"}])["value"]
    cash = sum(int(a["account"]["data"]["parsed"]["info"]["tokenAmount"]["amount"]) for a in accounts)
    return cash, sol


async def preview(session, pin, side, amount, bps):
    params = {"amount": str(amount), "amountUnit": "base", "walletId": pin["walletId"],
              "taker": pin["address"], "sellChainId": "solana:mainnet", "buyChainId": "solana:mainnet",
              "autoSlippage": False, "slippageTolerance": bps / 100, "execute": False,
              "exactOut": False, "base64EncodedTx": True, "derivationIndex": 0}
    if side == "BUY":
        params.update(sellTokenMint=USDC, sellTokenIsNative=False, buyTokenIsNative=True)
    else:
        params.update(sellTokenIsNative=True, buyTokenMint=USDC)
    result = await call(session, "buy", **params)
    quote = result["quoteResponse"]["quotes"][0]
    if int(quote["sellAmount"]) != amount or "steps" in quote:
        raise Blocked("Ruta o importe distintos de la orden")
    tx = quote["transactionData"]
    if isinstance(tx, list) and len(tx) == 1:
        tx = tx[0]
    if not isinstance(tx, str) or not 0 < len(base64.b64decode(tx, validate=True)) <= 1232:
        raise Blocked("Transacción Solana no válida")
    args = {"transaction": tx, "networkId": "solana:mainnet", "walletId": pin["walletId"], "derivationIndex": 0}
    result = await call(session, "solana_send", **args, confirmed=False)
    sim = result.get("simulation") or {}
    if (result.get("status") != "pending_confirmation" or sim.get("warnings") != []
            or any(sim.get(k) for k in ("block", "error", "simulationError"))
            or not sim.get("expectedChanges")):
        raise Blocked("Simulación ausente, con avisos o bloqueada")
    return args, int(quote["buyAmount"]), sim["expectedChanges"]


def settled(cfg, sig, side, amount):
    tx = rpc(cfg, "getTransaction", [sig, {"encoding": "jsonParsed", "commitment": "finalized",
                                          "maxSupportedTransactionVersion": 0}])
    if tx is None:
        raise Blocked("Pendiente de finalidad en Solana")
    meta = tx["meta"]
    if meta["err"] is not None:
        raise Blocked("Transacción fallida en cadena. Revisar comisión y reconciliar")
    addr = cfg["PHANTOM_PUBLIC_KEY"]
    keys = tx["transaction"]["message"]["accountKeys"]
    if keys[0]["pubkey"] != addr or not keys[0]["signer"]:
        raise Blocked("Pagador inesperado al reconciliar")
    def token_total(rows):
        return sum(int(x["uiTokenAmount"]["amount"]) for x in rows
                   if x.get("owner") == addr and x["mint"] == USDC)
    usdc = token_total(meta["postTokenBalances"]) - token_total(meta["preTokenBalances"])
    sol = meta["postBalances"][0] - meta["preBalances"][0]
    if side == "BUY" and -usdc == amount and sol > 0:
        return -usdc, sol
    # Native fees/rent affect SOL delta. Refuse ambiguous asset movements.
    if side == "SELL" and -sol == amount + meta["fee"] and usdc > 0:
        return amount, usdc
    raise Blocked("Movimientos inesperados. Reconciliación manual necesaria")
