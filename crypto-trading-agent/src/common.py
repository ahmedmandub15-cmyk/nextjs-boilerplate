"""Shared constants, strict configuration and bounded HTTPS reads."""
import json
import math
import os
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
SOL = "So11111111111111111111111111111111111111112"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
TOKEN = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
MAINNET = "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d"
PAIR = "SOL/USDC"


class Blocked(Exception):
    """Safe, operator-facing reason without provider payloads or secrets."""


def number(value, minimum=0):
    if isinstance(value, bool):
        raise Blocked("Valor numérico inválido")
    n = float(value)
    if not math.isfinite(n) or n < minimum:
        raise Blocked("Valor fuera de rango")
    return n


def load():
    cfg = {}
    for line in (ROOT / ".env").read_text().splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            cfg[key.strip()] = value.strip()
    for key in cfg:
        cfg[key] = os.environ.get(key, cfg[key])
    for key in ("DRY_RUN", "MANUAL_CONFIRMATION"):
        if cfg[key] not in ("true", "false"):
            raise Blocked(f"{key} debe ser true o false")
    rules = json.loads((ROOT / "config/trading_rules.json").read_text())
    for key, value in rules.items():
        if key != "allowed_pairs":
            if number(value) <= 0:
                raise Blocked("Las reglas deben ser positivas")
    if not (rules["max_trade_pct"] <= 100 and rules["max_slippage_bps"] < 10000
            and rules["paper_fee_bps"] < 10000 and rules["stop_loss_pct"] < 100):
        raise Blocked("Porcentaje de riesgo inválido")
    if number(cfg["PAPER_CAPITAL_USDC"]) <= 0 or number(cfg["MAX_TRADE_USDC"]) <= 0:
        raise Blocked("Presupuesto inválido")
    return cfg, rules


def read_url(url, payload=None):
    if urlsplit(url).scheme != "https":
        raise Blocked("Se requiere HTTPS")
    body = json.dumps(payload).encode() if payload is not None else None
    req = Request(url, data=body, headers={"User-Agent": "PhantomPaperResearch/1",
                                          "Content-Type": "application/json"})
    with urlopen(req, timeout=10) as resp:
        if urlsplit(resp.url).scheme != "https":
            raise Blocked("Redirección insegura")
        data = resp.read(4_000_001)
    if len(data) > 4_000_000:
        raise Blocked("Respuesta demasiado grande")
    return data


def rpc(cfg, method, params):
    result = json.loads(read_url(cfg["RPC_URL"], {"jsonrpc": "2.0", "id": 1,
                                                "method": method, "params": params}))
    if "result" not in result or "error" in result:
        raise Blocked("RPC rechazó " + method)
    return result["result"]
