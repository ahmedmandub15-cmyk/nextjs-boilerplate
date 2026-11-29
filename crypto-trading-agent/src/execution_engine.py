"""Run from the project directory with python3 -m src.execution_engine once."""
import argparse
import asyncio
import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
from contextlib import ExitStack
from decimal import Decimal

from . import wallet_connector as wallet
from .common import Blocked, MAINNET, ROOT, load
from .market_scanner import snapshot
from .risk_manager import MICRO, LAMPORT, assess, expected_output, fill, floor_units, signal, size


class Journal:
    def __init__(self, path, capital):
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("CREATE TABLE IF NOT EXISTS journal (id INTEGER PRIMARY KEY, event TEXT, state TEXT)")
        row = self.db.execute("SELECT state FROM journal ORDER BY id DESC LIMIT 1").fetchone()
        self.state = json.loads(row[0]) if row else {
            "cash": floor_units(Decimal(str(capital)) * MICRO), "qty": 0, "basis": 0,
            "partial_pnl": 0, "losses": 0, "errors": 0, "halt": "", "pin": None, "pending": None,
            "exiting": ""}
        if not row:
            self.record("INIT", "Inicio del historial")

    def record(self, action, reason, **data):
        event = dict(time=int(time.time()), action=action, reason=reason, **data)
        encoded = json.dumps(event, ensure_ascii=False, allow_nan=False)
        with self.db:
            self.db.execute("INSERT INTO journal(event,state) VALUES (?,?)",
                            (encoded, json.dumps(self.state, allow_nan=False)))
        print(encoded, flush=True)


def simulated(j, side, amount, market, rules, reason):
    out = expected_output(side, amount, market["price"])
    for bps in (rules["max_slippage_bps"], rules["paper_fee_bps"]):
        out *= (10000 - Decimal(str(bps))) / 10000
    received = floor_units(out)
    pnl = fill(j.state, side, amount, received, rules["max_consecutive_losses"])
    j.state["cash"] += -amount if side == "BUY" else received
    j.record("PAPER_" + side, reason, spent_atomic=amount, received_atomic=received,
             pnl_micro_usdc=pnl, cash_micro_usdc=j.state["cash"], market=market)


def validate_preview(changes, side, amount, minimum):
    # Only a same-chain spot exchange of the two expected assets is acceptable.
    sold, bought = ("USDC", "SOL") if side == "BUY" else ("SOL", "USDC")
    totals = {sold: 0, bought: 0}
    for change in changes:
        asset = change.get("asset") or {}
        symbol = asset.get("symbol")
        if (symbol not in totals or change.get("type") != "AssetChange"
                or change.get("changeType") != "transfer"
                or change.get("changeSign") != ("MINUS" if symbol == sold else "PLUS")
                or asset.get("decimals") != (9 if symbol == "SOL" else 6)
                or asset.get("type") != ("native" if symbol == "SOL" else "fungible")):
            raise Blocked("Cambio de activos inesperado en la simulación")
        n = int(asset["amount"])
        if n <= 0:
            raise Blocked("Importe de simulación no positivo")
        totals[symbol] += n
    if totals[sold] != amount or totals[bought] < minimum:
        raise Blocked("La simulación supera el gasto o incumple la salida mínima")


async def live_order(j, session, cfg, rules, side, amount, market, reason):
    if cfg["DRY_RUN"] != "false":
        raise Blocked("Firma deshabilitada en paper")
    pin = j.state["pin"]
    quoted_at = time.monotonic()
    args, out, changes = await wallet.preview(session, pin, side, amount, rules["max_slippage_bps"])
    fair = expected_output(side, amount, market["price"])
    tolerance = Decimal(str(rules["max_slippage_bps"])) / 10000
    if out < fair * (1 - tolerance):
        raise Blocked("Precio de la cotización fuera de tolerancia")
    validate_preview(changes, side, amount, Decimal(out) * (1 - tolerance))
    digest = hashlib.sha256(base64.b64decode(args["transaction"])).hexdigest()
    print(json.dumps(dict(side=side, wallet=pin["address"], spent_atomic=amount, quote_out_atomic=out,
                          max_slippage_bps=rules["max_slippage_bps"], changes=changes, sha256=digest)))
    if cfg.get("preview_only"):
        j.record("PREVIEW", "Simulación Phantom verificada", hash=digest, amount=amount, output=out)
        return
    if cfg["MANUAL_CONFIRMATION"] == "true":
        if not sys.stdin.isatty() or input("Confirma escribiendo " + digest[:12] + " > ") != digest[:12]:
            raise Blocked("Sin confirmación manual para esta transacción")
    await wallet.identity(session, cfg, pin)
    cash, sol = wallet.balances(cfg)
    reserve = floor_units(Decimal(str(rules["fee_reserve_sol"])) * LAMPORT)
    if sol < reserve or size(side, market, j.state, cash, sol - reserve, cfg, rules) < amount:
        raise Blocked("Saldo disponible insuficiente al confirmar")
    if time.monotonic() - quoted_at > rules["max_quote_age_s"]:
        raise Blocked("Cotización caducada durante la revisión")
    j.state["pending"] = dict(side=side, amount=amount, digest=digest, signature=None)
    j.record("INTENT", reason, hash=digest, amount=amount, market=market)
    # Intent is durable before any submission. Never retry a send automatically.
    result = await wallet.call(session, "solana_send", **args, confirmed=True)
    if (not result.get("signature") or result.get("account") != pin["address"]
            or result.get("networkId") not in ("solana:mainnet", "solana:" + MAINNET[:32])):
        raise Blocked("Envío ambiguo. Reconciliar antes de continuar")
    j.state["pending"]["signature"] = result["signature"]
    j.record("SUBMITTED", "Esperando finalidad", signature=result["signature"])


def reconcile(j, cfg, rules):
    p = j.state["pending"]
    if not p["signature"]:
        raise Blocked("Envío indeterminado sin firma local. Revisión manual obligatoria")
    spent, received = wallet.settled(cfg, p["signature"], p["side"], p["amount"])
    pnl = fill(j.state, p["side"], spent, received, rules["max_consecutive_losses"])
    j.state["pending"] = None
    j.record("FINALIZED", "Movimientos reconciliados", signature=p["signature"],
             spent_atomic=spent, received_atomic=received, pnl_micro_usdc=pnl)


def research_veto(cfg, m):
    path = cfg.get("analysis_path")
    if path is None:
        return None
    try:
        if path.stat().st_size > 32000:
            raise ValueError()
        report = json.loads(path.read_text())
        if (report["pair"] != m["pair"] or report["decision"] not in ("ENTER", "HOLD")
                or not 0 <= time.time() - float(report["time"]) <= 300):
            raise ValueError()
        for field in ("news", "macro"):
            if report[field] not in [item["title"] for item in m[field]]:
                raise ValueError()
        if not isinstance(report["reason"], str) or not 1 <= len(report["reason"]) <= 300:
            raise ValueError()
        return report
    except (OSError, KeyError, TypeError, ValueError):
        return {"decision": "HOLD", "reason": "Informe externo ausente, caducado o sin evidencia"}


def decide(j, cfg, rules, m, cash, sol):
    assess(m, cfg, rules)
    side, reason = signal(m, j.state, rules)
    if side != "SELL":
        report = research_veto(cfg, m)
        if report:
            j.record("RESEARCH", report["reason"], decision=report["decision"])
            if report["decision"] == "HOLD":
                side, reason = "HOLD", report["reason"]
    if side == "HOLD":
        j.record("HOLD", reason, market=m)
        return None
    amount = size(side, m, j.state, cash, sol, cfg, rules)
    if side == "SELL" and not j.state["exiting"] and not cfg.get("preview_only"):
        j.state["exiting"] = reason
        j.record("EXIT_SIGNAL", reason)
    return side, amount, reason


async def cycle(j, cfg, rules, command, live):
    if j.state["halt"]:
        raise Blocked("Pausa persistente: " + j.state["halt"])
    if not live:
        m = snapshot(cfg, rules)
        order = decide(j, cfg, rules, m, j.state["cash"], j.state["qty"])
        if order:
            side, amount, reason = order
            simulated(j, side, amount, m, rules, reason)
        return
    if not j.state["pin"] and command != "enroll":
        raise Blocked("Primero se requiere inscripción manual de la cartera")
    async with wallet.connect() as session:
        pin = await wallet.identity(session, cfg, j.state["pin"])
        cash, sol = wallet.balances(cfg)
        if command == "enroll":
            if not sys.stdin.isatty() or input("Escribe la dirección SOL verificada > ") != pin["address"]:
                raise Blocked("Inscripción sin confirmar")
            j.state["pin"] = pin
        if command in ("enroll", "wallet-check"):
            j.state["errors"] = 0
            j.record("WALLET_OK", "Identidad y saldos verificados", usdc_atomic=cash, lamports=sol)
            return
        if j.state["pending"]:
            reconcile(j, cfg, rules)
            return
        m = snapshot(cfg, rules)
        reserve = floor_units(Decimal(str(rules["fee_reserve_sol"])) * LAMPORT)
        if sol < reserve:
            raise Blocked("Falta la reserva SOL para comisiones")
        order = decide(j, cfg, rules, m, cash, sol - reserve)
        if order:
            side, amount, reason = order
            await live_order(j, session, cfg, rules, side, amount, m, reason)


def causes(exc):
    if isinstance(exc, BaseExceptionGroup):
        return [leaf for child in exc.exceptions for leaf in causes(child)]
    return [exc]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("command", choices=["once", "run", "history", "enroll", "wallet-check", "resume", "scan", "preview"])
    p.add_argument("--live", action="store_true", help="Selecciona el historial real explícitamente")
    p.add_argument("--analysis", type=Path, help="Informe JSON del agente externo")
    args = p.parse_args()
    os.umask(0o077)
    cfg, rules = load()
    cfg["analysis_path"] = args.analysis
    if args.command == "scan":
        try:
            print(json.dumps(snapshot(cfg, rules), ensure_ascii=False, allow_nan=False))
        except Exception as error:
            raise Blocked("Escáner bloqueado: " + (str(error) if isinstance(error, Blocked)
                          else type(error).__name__)) from None
        return
    cfg["preview_only"] = args.command == "preview"
    live = args.live
    if args.command in ("enroll", "wallet-check", "preview") and not live:
        raise Blocked("Indica --live para acceder a la sesión")
    if args.command in ("once", "run", "preview") and live != (cfg["DRY_RUN"] == "false"):
        raise Blocked("DRY_RUN y la selección explícita --live no coinciden")
    folder = ROOT / "logs"
    folder.mkdir(exist_ok=True)
    mode = "live" if live else "paper"
    if args.command == "history":
        path = folder / (mode + ".sqlite3")
        if not path.exists():
            return
        reader = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        for (event,) in reader.execute("SELECT event FROM journal ORDER BY id"):
            print(event)
        reader.close()
        return
    with (folder / (mode + ".lock")).open("a") as lock, ExitStack() as resources:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Blocked("Ya hay otro proceso usando este historial") from None
        j = Journal(folder / (mode + ".sqlite3"), cfg["PAPER_CAPITAL_USDC"])
        resources.callback(j.db.close)
        if args.command == "resume":
            if j.state["pending"] or not sys.stdin.isatty() or input("Escribe REVISADO > ") != "REVISADO":
                raise Blocked("Reanudación bloqueada")
            j.state.update(halt="", losses=0, errors=0)
            j.record("RESUME", "Revisión manual")
            return
        while True:
            try:
                asyncio.run(cycle(j, cfg, rules, args.command, live))
                if j.state["errors"]:
                    j.state["errors"] = 0
                    j.record("RECOVERED", "Ciclo completado")
            except sqlite3.Error:
                raise SystemExit("Error de auditoría SQLite. Detén el proceso y revisa el historial.")
            except Exception as exc:
                leaves = causes(exc)
                reason = next((str(e) for e in leaves if isinstance(e, Blocked)),
                              "Error de proveedor o formato: " + type(leaves[0]).__name__)
                if any(isinstance(e, wallet.IdentityChanged) for e in leaves):
                    j.state["halt"] = "Identidad cambiada"
                # Pending is already an interlock. Poll finality without retrying the order.
                if not j.state["halt"] and not j.state["pending"]:
                    j.state["errors"] += 1
                    if j.state["errors"] >= rules["max_connection_errors"]:
                        j.state["halt"] = "Límite de errores de conexión o validación"
                j.record("BLOCK", reason, errors=j.state["errors"], halt=j.state["halt"])
                if args.command != "run" or j.state["halt"] or (
                        j.state["pending"] and not j.state["pending"]["signature"]):
                    raise SystemExit(2)
            if args.command != "run" or j.state["halt"]:
                return
            time.sleep(rules["poll_seconds"])


if __name__ == "__main__":
    try:
        main()
    except (Blocked, FileNotFoundError, KeyError, ValueError) as error:
        sys.exit(str(error) if isinstance(error, Blocked) else
                 "Comprueba .env y config/trading_rules.json")
