from __future__ import annotations

import json
import os
import threading
import unittest
import urllib.error
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer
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


if __name__ == "__main__":
    unittest.main()
