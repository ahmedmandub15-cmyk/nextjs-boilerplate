"""One risk gate for entries, protective exits, paper and live."""
import re
import time
from decimal import Decimal, ROUND_DOWN

from .common import Blocked, PAIR, number

MICRO = 10**6
LAMPORT = 10**9


def floor_units(value):
    return int(Decimal(str(value)).to_integral_value(rounding=ROUND_DOWN))


def assess(m, cfg, rules):
    if PAIR != m["pair"] or PAIR not in rules["allowed_pairs"] or PAIR not in cfg["ALLOWED_PAIRS"].split(","):
        raise Blocked("Par fuera de la lista permitida")
    if not 0 <= time.time() - m["time"] <= rules["max_snapshot_age_s"]:
        raise Blocked("Lectura de mercado caducada")
    if number(m["price"]) <= 0 or number(m["liquidity"]) < rules["min_liquidity_usd"]:
        raise Blocked("Precio o liquidez insuficiente")
    if number(m["volume"]) < rules["min_volume_24h_usd"]:
        raise Blocked("Volumen de 24 horas insuficiente")


def signal(m, state, rules):
    if state["qty"]:
        entry = state["basis"] / MICRO / (state["qty"] / LAMPORT)
        change = (m["price"] / entry - 1) * 100
        if state["exiting"]:
            return "SELL", state["exiting"]
        if change <= -rules["stop_loss_pct"]:
            return "SELL", "Stop-loss"
        if change >= rules["take_profit_pct"]:
            return "SELL", "Take-profit"
        return "HOLD", "Posición abierta dentro de sus umbrales"
    if not m["news"] or not m["macro"]:
        return "HOLD", "Faltan noticias o datos macro recientes"
    if time.time() - m["macro"][0]["time"] <= rules["macro_blackout_hours_after_release"] * 3600:
        return "HOLD", "Ventana posterior a un comunicado monetario"
    relevant = [v["title"].lower() for v in m["news"] if re.search(
        r"\b(solana|sol|bitcoin|btc|crypto)\b", v["title"], re.I)]
    if not relevant:
        return "HOLD", "Sin titulares cripto relevantes"
    if any(re.search(r"\b(hack|exploit|outage|crash|breach|depeg|hacked)\b", t) for t in relevant):
        return "HOLD", "Titular de riesgo"
    positive = any(re.search(r"\b(rally|rises|gains|surges|inflows|approval)\b", t) for t in relevant)
    if positive and m["momentum"] is not None and 0 < float(m["momentum"]) <= 3:
        return "BUY", "Titular favorable y variación de 1 h entre 0 y 3 %"
    return "HOLD", "Sin coincidencia entre sentimiento y precio"


def size(side, m, state, cash, sol, cfg, rules):
    assess(m, cfg, rules)
    if state["halt"] or state["pending"] or side not in ("BUY", "SELL"):
        raise Blocked("Orden bloqueada por estado")
    price = Decimal(str(m["price"]))
    equity = Decimal(cash) / MICRO + Decimal(sol) / LAMPORT * price
    cap = min(Decimal(cfg["MAX_TRADE_USDC"]), Decimal(str(rules["max_trade_usdc"])),
              equity * Decimal(str(rules["max_trade_pct"])) / 100)
    if side == "BUY":
        if state["qty"]:
            raise Blocked("Ya existe una posición")
        amount = min(cash, floor_units(cap * MICRO))
    else:
        amount = min(sol, state["qty"], floor_units(cap / price * LAMPORT))
    if amount < 1:
        raise Blocked("Tamaño o saldo insuficiente")
    return amount


def expected_output(side, amount, price):
    px = Decimal(str(price))
    if side == "BUY":
        return Decimal(amount) / MICRO / px * LAMPORT
    return Decimal(amount) / LAMPORT * px * MICRO


def fill(state, side, spent, received, limit):
    if min(spent, received) <= 0:
        raise Blocked("Importes de liquidación inválidos")
    if side == "BUY":
        if state["qty"]:
            raise Blocked("Entrada duplicada")
        state.update(qty=received, basis=spent, partial_pnl=0)
        return None
    if spent > state["qty"]:
        raise Blocked("Salida superior a la posición")
    cost = state["basis"] * spent // state["qty"]
    pnl = received - cost
    state["qty"] -= spent
    state["basis"] -= cost
    state["partial_pnl"] += pnl
    if not state["qty"]:
        state["losses"] = state["losses"] + 1 if state["partial_pnl"] < 0 else 0
        state["exiting"] = ""
        if state["losses"] >= limit:
            state["halt"] = "Racha máxima de pérdidas"
    return pnl
