"""Offline regression tests. All market inputs below are artificial test cases."""
import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from src import execution_engine as e, wallet_connector as w
from src.common import Blocked, ROOT
from src.risk_manager import assess, fill, size, signal


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "paper.sqlite3"
        self.j = e.Journal(self.path, 1000)
        self.addCleanup(self.j.db.close)
        self.r = json.loads((ROOT / "config/trading_rules.json").read_text())
        self.c = {"ALLOWED_PAIRS": "SOL/USDC", "MAX_TRADE_USDC": "10", "DRY_RUN": "true"}
        self.m = dict(pair="SOL/USDC", time=time.time(), price=100, liquidity=2e6, volume=1e6,
                      momentum=1, news=[dict(title="Bitcoin gains", time=time.time())],
                      macro=[dict(title="Statement", time=time.time()-86400)])

    def test_paper_cycle_and_restart(self):
        with patch.object(e, "snapshot", return_value=self.m), patch.object(w, "connect", side_effect=AssertionError):
            asyncio.run(e.cycle(self.j, self.c, self.r, "once", False))
            self.assertEqual(self.j.state["cash"], 990_000_000)
            self.assertGreater(self.j.state["qty"], 0)
            again = e.Journal(self.path, 9999)
            self.assertEqual(again.state, self.j.state)
            again.db.close()
            self.m["price"] = 95
            asyncio.run(e.cycle(self.j, self.c, self.r, "once", False))
            self.assertEqual(self.j.state["qty"], 0)
            self.assertEqual(self.j.state["losses"], 1)

    def test_take_profit(self):
        fill(self.j.state, "BUY", 10_000_000, 100_000_000, 3)
        self.m["price"] = 105
        self.assertEqual(signal(self.m, self.j.state, self.r), ("SELL", "Take-profit"))

    def test_risk_filters(self):
        for k, v in [("pair", "SOL/other"), ("volume", 0), ("liquidity", float("nan")),
                     ("time", time.time()-1000), ("price", 0)]:
            with self.subTest(k=k), self.assertRaises(Blocked):
                assess(dict(self.m, **{k:v}), self.c, self.r)
        self.assertEqual(size("BUY", self.m, self.j.state, 20_000_000, 0, self.c, self.r), 200000)
        self.j.state["pending"] = {"signature": None}
        with self.assertRaises(Blocked):
            size("BUY", self.m, self.j.state, 20_000_000, 0, self.c, self.r)

    def test_loss_halt(self):
        for _ in range(3):
            fill(self.j.state, "BUY", 100, 200, 3)
            fill(self.j.state, "SELL", 200, 90, 3)
        self.assertTrue(self.j.state["halt"])

    def test_no_news_no_entry(self):
        self.m["news"] = []
        self.assertEqual(signal(self.m, self.j.state, self.r)[0], "HOLD")

    def test_identity_pin(self):
        answers = [{"connected":True,"walletId":"a","organizationId":"b"},
                   {"walletId":"a","addresses":[{"addressType":"Solana","address":"other"}]}]
        with patch.object(w,"call", AsyncMock(side_effect=answers)), self.assertRaises(w.IdentityChanged):
            asyncio.run(w.identity(None, {"PHANTOM_PUBLIC_KEY":"expected"}, None))

    def test_unknown_submission_survives_restart(self):
        self.j.state["pending"] = {"signature":None}
        self.j.record("INTENT", "test")
        again = e.Journal(self.path, 1000)
        with patch.object(w,"call",side_effect=AssertionError), self.assertRaises(Blocked):
            e.reconcile(again, self.c, self.r)
        again.db.close()

    def test_dry_run_rejects_live_function(self):
        with patch.object(w,"preview",side_effect=AssertionError), self.assertRaises(Blocked):
            asyncio.run(e.live_order(self.j,None,self.c,self.r,"BUY",1,self.m,"test"))

    def test_unexpected_simulated_debit(self):
        with self.assertRaises(Blocked):
            e.validate_preview([{"type":"AssetChange","changeType":"approval"}], "BUY", 1, 1)

    def test_live_intent_precedes_submission(self):
        self.c.update(DRY_RUN="false", MANUAL_CONFIRMATION="false")
        self.j.state["pin"] = {"address":"fixture","walletId":"fixture"}
        changes = [
            {"type":"AssetChange","changeType":"transfer","changeSign":sign,
             "asset":{"symbol":sym,"type":kind,"decimals":dec,"amount":n}}
            for sign,sym,kind,dec,n in [("MINUS","USDC","fungible",6,"1000000"),
                                        ("PLUS","SOL","native",9,"10000000")]]
        args = {"transaction":"AA=="}
        async def interrupted(*args, **kwargs):
            self.assertTrue(self.j.state["pending"])
            raise TimeoutError()
        with (patch.object(w, "preview", AsyncMock(return_value=(args,10000000,changes))),
              patch.object(w, "identity", AsyncMock()), patch.object(w, "balances", return_value=(1000_000_000,100_000_000)),
              patch.object(w, "call", side_effect=interrupted), self.assertRaises(TimeoutError)):
            asyncio.run(e.live_order(self.j,None,self.c,self.r,"BUY",1000000,self.m,"test"))
        again=e.Journal(self.path,0)
        self.assertIsNone(again.state["pending"]["signature"])
        again.db.close()

    def test_finalized_fill_once(self):
        self.j.state["pending"] = dict(signature="fixture", side="BUY", amount=1000000)
        with patch.object(w, "settled", return_value=(1000000,10000000)):
            e.reconcile(self.j,self.c,self.r)
        self.assertIsNone(self.j.state["pending"])
        self.assertEqual(self.j.state["qty"],10000000)
        again=e.Journal(self.path,0)
        self.assertEqual(again.state,self.j.state)
        again.db.close()

    def test_connection_errors_persist_across_invocations(self):
        with (patch.object(e,"ROOT",Path(self.temp.name)), patch.object(e,"load",return_value=(
                dict(self.c, PAPER_CAPITAL_USDC="1000"),self.r)), patch.object(e.sys,"argv",["agent","once"]),
              patch.object(e,"snapshot",side_effect=OSError)):
            for _ in range(3):
                with self.assertRaises(SystemExit):
                    e.main()
        ledger=e.Journal(Path(self.temp.name)/"logs/paper.sqlite3",0)
        self.assertEqual(ledger.state["errors"],3)
        self.assertTrue(ledger.state["halt"])
        ledger.db.close()

    def test_manual_mode_blocks_without_terminal(self):
        self.c.update(DRY_RUN="false", MANUAL_CONFIRMATION="true")
        self.j.state["pin"]={"address":"fixture"}
        with (patch.object(w,"preview",AsyncMock(return_value=({"transaction":"AA=="},10000000,[]))),
              patch.object(e,"validate_preview"), patch.object(e.sys.stdin,"isatty",return_value=False),
              patch.object(w,"call",side_effect=AssertionError), self.assertRaises(Blocked)):
            asyncio.run(e.live_order(self.j,None,self.c,self.r,"BUY",1000000,self.m,"test"))
        self.assertIsNone(self.j.state["pending"])

    def test_research_veto(self):
        self.c["analysis_path"] = Path(self.temp.name) / "missing"
        self.assertIsNone(e.decide(self.j, self.c, self.r, self.m, 1000000000, 0))


if __name__ == "__main__":
    unittest.main()
