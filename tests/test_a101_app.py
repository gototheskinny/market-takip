from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
import urllib.error
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from market_takip.a101_check import compare_deal_to_a101
from market_takip.config import load_config
from market_takip.connectors.a101_app import (
    A101_APP_MARKET,
    A101_APP_SOURCE,
    app_items_to_offers,
    search_a101_app_for_queries,
)
from market_takip.filters import SnackFilter
from market_takip.models import ConditionType
from market_takip.normalizer import finalize_offer


class TestA101AppConnector(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cfg = load_config(None)
        cls.snack_filter = SnackFilter(cls.cfg)
        cls.today = date(2026, 12, 16)

    def test_anchor_filter_drops_unrelated_items(self) -> None:
        items = [
            {"name": "Beyoğlu Togo Fındık Aromalı Gofret 30 G", "price": 8.5, "old_price": None, "raw_texts": []},
            {"name": "Eti Çikolatalı Gofret 29 G", "price": 15.0, "old_price": None, "raw_texts": []},
        ]
        offers = app_items_to_offers("beyoglu", items, self.snack_filter, today=self.today)
        self.assertEqual(len(offers), 1)
        self.assertEqual(offers[0].product_name, "Beyoğlu Togo Fındık Aromalı Gofret 30 G")
        self.assertEqual(offers[0].market, A101_APP_MARKET)
        self.assertEqual(offers[0].source, A101_APP_SOURCE)

    def test_boycott_filter_drops_ulker(self) -> None:
        items = [
            {"name": "Ülker Çikolatalı Gofret 36 G", "price": 17.5, "old_price": None, "raw_texts": []},
        ]
        offers = app_items_to_offers("ulker", items, self.snack_filter, today=self.today)
        self.assertEqual(offers, [])

    def test_sepette_promo_and_baseline_flags(self) -> None:
        items = [
            {
                "name": "Haribo Chamallows Piknik Yumuşak Şeker 300 G",
                "price": 59.5,
                "old_price": 85.0,
                "raw_texts": ["₺59,50", "10 TL Sepette", "85,00 TL"],
            },
            {
                "name": "Haribo Goldbears Altın Ayıcık Yumuşak Şeker 130 G",
                "price": 45.0,
                "old_price": None,
                "raw_texts": ["45,00 TL"],
            },
        ]
        offers = app_items_to_offers("haribo", items, self.snack_filter, today=self.today)
        self.assertEqual(len(offers), 2)

        promo_offer = offers[0]
        self.assertEqual(promo_offer.market, "A101")
        self.assertEqual(promo_offer.condition_text, "10 TL ve Üzeri")
        self.assertEqual(promo_offer.condition_type, ConditionType.BASKET_THRESHOLD)
        self.assertFalse(promo_offer.is_snack_baseline)

        baseline_offer = offers[1]
        self.assertEqual(baseline_offer.condition_text, "")
        self.assertTrue(baseline_offer.is_snack_baseline)

    def test_searcher_stops_after_three_consecutive_failures_and_skips_checked(self) -> None:
        calls: list[str] = []

        def failing_searcher(q: str) -> list[dict]:
            calls.append(q)
            raise RuntimeError("ADB timeout")

        offers, checked = search_a101_app_for_queries(
            ["haribo", "snickers", "twix", "nutella", "tadelle"],
            self.snack_filter,
            self.cfg,
            today=self.today,
            searcher=failing_searcher,
        )
        self.assertEqual(len(calls), 3)
        self.assertEqual(offers, [])
        self.assertEqual(checked, [])

    def test_searcher_records_checked_on_success(self) -> None:
        def ok_searcher(q: str) -> list[dict]:
            return [
                {"name": "Snickers Bar Çikolata 50 G", "price": 25.0, "old_price": None, "raw_texts": ["25,00 TL"]}
            ]

        offers, checked = search_a101_app_for_queries(
            ["snickers"],
            self.snack_filter,
            self.cfg,
            today=self.today,
            searcher=ok_searcher,
        )
        self.assertEqual(len(offers), 1)
        self.assertEqual(checked, [("snickers", 1)])

    def test_compare_deal_to_a101_verdicts(self) -> None:
        bim_deal = finalize_offer(
            market="BİM",
            source="bim.com.tr",
            product_name="Haribo Chamallows Piknik Yumuşak Şeker 300 Gr",
            brand="Haribo",
            checkout_price=39.0,
            today=self.today,
        )
        app_expensive = finalize_offer(
            market="A101",
            source=A101_APP_SOURCE,
            product_name="Haribo Chamallows Piknik 300 G",
            brand="Haribo",
            checkout_price=79.5,
            today=self.today,
            is_snack_baseline=True,
        )
        res_valid = compare_deal_to_a101(bim_deal, [app_expensive])
        self.assertTrue(res_valid["verdict"].startswith("✅"), res_valid)

        app_cheaper = finalize_offer(
            market="A101",
            source=A101_APP_SOURCE,
            product_name="Haribo Chamallows Piknik 300 G",
            brand="Haribo",
            checkout_price=30.0,
            today=self.today,
            is_snack_baseline=True,
        )
        res_cheaper = compare_deal_to_a101(bim_deal, [app_cheaper])
        self.assertTrue(res_cheaper["verdict"].startswith("❌"), res_cheaper)

        res_missing = compare_deal_to_a101(bim_deal, [])
        self.assertEqual(res_missing["verdict"], "A101'de bulunamadı")

    def test_remote_client_works_in_ci_skips_errors_and_handles_unreachable(self) -> None:
        captured: dict[str, object] = {}

        class _MockRemote(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def do_POST(self) -> None:
                captured["auth"] = self.headers.get("Authorization")
                length = int(self.headers.get("Content-Length", "0"))
                captured["body"] = json.loads(self.rfile.read(length).decode("utf-8"))
                resp = json.dumps(
                    {
                        "ok": True,
                        "elapsed_sec": 4.2,
                        "results": {
                            "snickers": [
                                {"name": "Snickers Bar Çikolata 50 G", "price": 25.0, "old_price": None, "raw_texts": ["25,00 TL"]}
                            ]
                        },
                        "errors": {"badq": "RuntimeError: failed"},
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

        srv = HTTPServer(("127.0.0.1", 0), _MockRemote)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            env = {
                "GITHUB_ACTIONS": "true",
                "A101_REMOTE_URL": f"http://127.0.0.1:{port}",
                "A101_REMOTE_TOKEN": "tok123",
            }
            with patch.dict(os.environ, env):
                offers, checked = search_a101_app_for_queries(
                    ["snickers", "badq"],
                    self.snack_filter,
                    self.cfg,
                    today=self.today,
                )
            self.assertEqual(captured["auth"], "Bearer tok123")
            self.assertEqual(len(offers), 1)
            self.assertEqual(checked, [("snickers", 1)])
        finally:
            srv.shutdown()
            srv.server_close()

        # Unreachable remote returns ([], []) cleanly without crashing
        with patch.dict(
            os.environ,
            {"A101_REMOTE_URL": "http://127.0.0.1:1", "A101_REMOTE_TOKEN": "tok123"},
        ):
            offers2, checked2 = search_a101_app_for_queries(
                ["snickers"],
                self.snack_filter,
                self.cfg,
                today=self.today,
            )
        self.assertEqual(offers2, [])
        self.assertEqual(checked2, [])

    def test_export_web_data_includes_a101_app_and_is_backward_compatible(self) -> None:
        from market_takip.web_exporter import export_web_data

        evaluated = {"extreme": [], "normal": [], "upcoming": [], "zayif": [], "ending_today": []}
        vision_stats = {"cache_hits": 2, "api_calls": 1, "errors": 0}
        with tempfile.TemporaryDirectory() as td:
            out_default = Path(td) / "default.json"
            payload_default = export_web_data([], evaluated, vision_stats, self.cfg, out_default)
            self.assertEqual(payload_default["a101_app"]["status"], "SKIPPED")
            self.assertEqual(payload_default["a101_app"]["queries_done"], 0)

            out_custom = Path(td) / "custom.json"
            stats = {
                "status": "OK",
                "queries_requested": 6,
                "queries_done": 5,
                "offers_found": 3,
                "duration_sec": 14.2,
                "note": "5/6 sorgu, 3 ürün",
            }
            payload_custom = export_web_data(
                [],
                evaluated,
                vision_stats,
                self.cfg,
                out_custom,
                a101_app_stats=stats,
            )
            self.assertEqual(payload_custom["a101_app"], stats)
            loaded = json.loads(out_custom.read_text(encoding="utf-8"))
            self.assertEqual(loaded["a101_app"]["status"], "OK")
            self.assertEqual(loaded["a101_app"]["offers_found"], 3)

    def test_run_a101_only_skips_market_scrapers_and_bypasses_cache(self) -> None:
        from market_takip import run as run_mod
        from market_takip.connectors.a101_app import A101_APP_QUERY_LABEL
        from market_takip.db import MarketDB

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            tmp_cfg = dict(self.cfg)
            tmp_cfg["_project_root"] = str(tmp)

            today = date.today()
            seed_offer = finalize_offer(
                market="BİM",
                source="BİM (bim.com.tr)",
                product_name="Haribo Altın Ayıcık 130 G",
                brand="Haribo",
                checkout_price=19.5,
                today=today,
            )
            ref_offer = finalize_offer(
                market="Migros",
                source="Migros (migros.com.tr)",
                product_name="Haribo Altın Ayıcık 130 G",
                brand="Haribo",
                checkout_price=49.5,
                today=today,
                is_snack_baseline=True,
            )
            db = MarketDB(tmp / "data" / "market_takip.db")
            try:
                db.upsert_offers([seed_offer, ref_offer], obs_date=today)
                db.save_searched_queries(A101_APP_QUERY_LABEL, [("Haribo Altın Ayıcık", 0)])
            finally:
                db.close()

            returned_offer = finalize_offer(
                market=A101_APP_MARKET,
                source=A101_APP_SOURCE,
                product_name="Haribo Altın Ayıcık 130 G",
                brand="Haribo",
                checkout_price=24.0,
                today=today,
                is_snack_baseline=True,
            )

            with (
                patch.object(run_mod, "load_config", return_value=tmp_cfg),
                patch.object(run_mod, "run_bim", side_effect=AssertionError("run_bim should not run")),
                patch.object(run_mod, "search_marketfiyati_for_queries", side_effect=AssertionError("MF should not run")),
                patch.object(run_mod, "search_a101_app_for_queries", return_value=([returned_offer], [("Haribo Altın Ayıcık", 1)])) as mock_a101,
            ):
                rc = run_mod.main(["--a101-only"])

            self.assertEqual(rc, 0)
            mock_a101.assert_called_once()
            web_data = json.loads((tmp / "docs" / "data.json").read_text(encoding="utf-8"))
            self.assertEqual(web_data["a101_app"]["status"], "OK")
            self.assertEqual(web_data["a101_app"]["queries_done"], 1)
            self.assertEqual(web_data["a101_app"]["offers_found"], 1)

    def test_missing_demo_path_and_empty_remote_graceful(self) -> None:
        ci_cfg = dict(self.cfg)
        ci_cfg["_project_root"] = "/nonexistent/project/root"
        ci_cfg["a101_app"] = dict(
            self.cfg.get("a101_app", {}),
            demo_path="../nonexistent-a101-demo",
            serial="",
            remote_url="",
            remote_token="",
        )
        with patch.dict(os.environ, {"A101_REMOTE_URL": "", "A101_DEMO_PATH": "", "A101_ADB_SERIAL": ""}):
            offers, checked = search_a101_app_for_queries(
                ["snickers"],
                self.snack_filter,
                ci_cfg,
                today=self.today,
            )
        self.assertEqual(offers, [])
        self.assertEqual(checked, [])


if __name__ == "__main__":
    unittest.main()
