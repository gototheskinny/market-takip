from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
import xml.etree.ElementTree as ET
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from market_takip.config import load_config
from market_takip.connectors.getir_app import (
    GETIRBUYUK_SERVICE,
    GETIR_APP_MARKET,
    GETIR_APP_SOURCE,
    configured_getir_services,
    enrich_banners_with_vision,
    filter_getir_campaigns,
    getir_items_to_offers,
    getir_items_to_offers_with_stock,
    getir_service_meta,
    is_relevant_getir_campaign,
    search_getir_app_bundle,
    search_getir_app_for_queries,
)
from market_takip.db import MarketDB
from market_takip.filters import SnackFilter
from market_takip.getir_check import _oos_items_to_probe_offers, compare_deal_to_getir
from market_takip.models import ConditionType, GetirCampaign
from market_takip.normalizer import finalize_offer, parse_condition

_REPO_ROOT = Path(__file__).resolve().parent.parent
_GETIR_DEMO_DIR = _REPO_ROOT / "phone_worker"
_A101_DEMO_DIR = _REPO_ROOT / "phone_worker"
for _p in (_A101_DEMO_DIR, _GETIR_DEMO_DIR):
    if _p.exists() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from getir_demo.flow import (  # type: ignore[import-not-found]
    GetirServiceUnavailableError,
    _find_exact_id,
    _is_keyboard_visible,
    resolve_service_selectors,
)
from getir_demo.parser import (  # type: ignore[import-not-found]
    parse_campaign_text,
    parse_coupons,
    parse_delivery_info,
    parse_dynamic_cards,
    parse_multi_buy,
    parse_products,
    parse_results_header,
)

_FIXTURES = Path(__file__).resolve().parent / "fixtures"
_SELECTORS_PATH = _GETIR_DEMO_DIR / "getir_selectors.json"
if not _SELECTORS_PATH.exists():
    _SELECTORS_PATH = _GETIR_DEMO_DIR / "selectors.json"
_SELECTORS = json.loads(_SELECTORS_PATH.read_text(encoding="utf-8"))


def _load_xml(name: str) -> ET.Element:
    return ET.fromstring((_FIXTURES / name).read_text(encoding="utf-8"))


class TestGetirParserFixtures(unittest.TestCase):
    def test_nutella_search_fixture(self) -> None:
        root = _load_xml("getir_12_search_nutella.xml")
        hdr, q, count = parse_results_header(root, _SELECTORS)
        self.assertEqual(q, "nutella")
        self.assertEqual(count, 19)
        self.assertIn("nutella", hdr or "")

        items = parse_products(root, _SELECTORS)
        self.assertGreaterEqual(len(items), 6)
        first = items[0]
        self.assertEqual(first["base_name"], "Nutella Kakaolu Fındık Kreması")
        self.assertEqual(first["price"], 169.99)
        self.assertEqual(first["old_price"], 212.99)
        self.assertTrue(first["in_stock"])
        self.assertEqual(first["unit_text"], "400 g")

    def test_su_multipack_and_badge_fixture(self) -> None:
        root = _load_xml("getir_15_search_su.xml")
        items = parse_products(root, _SELECTORS)
        erikli_6 = next(i for i in items if "6 x 1,5 L" in i["name"])
        self.assertEqual(erikli_6["price"], 239.99)
        self.assertEqual(erikli_6["unit_price"], 40.0)
        self.assertTrue(erikli_6["in_stock"])

        erikli_5l = next(i for i in items if i["badge"] == "74,99 TL'ye al")
        self.assertEqual(erikli_5l["price"], 74.99)
        self.assertEqual(erikli_5l["old_price"], 83.99)

    def test_empty_search_fixture(self) -> None:
        root = _load_xml("getir_20_search_empty.xml")
        hdr, _, _ = parse_results_header(root, _SELECTORS)
        self.assertIsNone(hdr)
        self.assertEqual(parse_products(root, _SELECTORS), [])

    def test_out_of_stock_heuristic(self) -> None:
        xml_str = """<hierarchy rotation="0">
          <node resource-id="com.getir:id/gridproduct_rootConstraintLayout" bounds="[0,0][300,400]">
            <node resource-id="com.getir:id/gridproduct_nameTextView" text="Tadelle Fındıklı Bar" bounds="[10,200][280,240]" />
            <node resource-id="com.getir:id/gridproduct_priceTextView" text="35,00 TL" bounds="[10,150][150,190]" />
            <node resource-id="com.getir:id/gridproduct_infoTextView" text="30 g" bounds="[10,250][100,280]" />
            <node text="Tükendi" bounds="[10,20][120,60]" />
          </node>
        </hierarchy>"""
        items = parse_products(ET.fromstring(xml_str), _SELECTORS)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0]["in_stock"])

    def test_coupons_fixture_and_campaign_regex(self) -> None:
        root = _load_xml("getir_16_campaigns_expanded.xml")
        coupons = parse_coupons(root)
        self.assertEqual(len(coupons), 4)
        self.assertEqual(coupons[0]["discount_pct"], 50)
        self.assertEqual(coupons[0]["min_basket"], 150.0)
        self.assertTrue(coupons[1]["free_delivery"])
        self.assertEqual(coupons[1]["discount_tl"], 250.0)
        self.assertEqual(coupons[1]["min_basket"], 750.0)
        self.assertIn("TROY", coupons[2]["condition"])

        c_thresh = parse_campaign_text("250 TL ve üzeri sepete 50 TL indirim")
        self.assertEqual(c_thresh["kind"], "BASKET_DISCOUNT")
        self.assertEqual(c_thresh["min_basket"], 250.0)
        self.assertEqual(c_thresh["discount_tl"], 50.0)

        c_free = parse_campaign_text("Getirme ücreti yok")
        self.assertEqual(c_free["kind"], "FREE_DELIVERY")
        self.assertTrue(c_free["free_delivery"])

        c_1500 = parse_campaign_text("500 TL hediye", subtitle="Minimum sepet: 1.500 TL", value_text="500 TL")
        self.assertEqual(c_1500["min_basket"], 1500.0)
        self.assertEqual(c_1500["discount_tl"], 500.0)

    def test_compose_campaign_products_fixture(self) -> None:
        root = _load_xml("getir_17_campaigns_atistirmalik.xml")
        items = parse_products(root, _SELECTORS)
        self.assertEqual(len(items), 6)
        special_k = next(i for i in items if "Special K" in i["name"])
        self.assertEqual(special_k["badge"], "2 al 20% az öde")
        self.assertIsNotNone(special_k["multi_buy"])
        self.assertEqual(special_k["multi_buy"]["qty"], 2)
        self.assertEqual(special_k["multi_buy"]["discount_pct"], 20)

    def test_multi_buy_patterns(self) -> None:
        mb1 = parse_multi_buy("2 al 1 öde", item_price=24.0)
        self.assertEqual(mb1["qty"], 2)
        self.assertEqual(mb1["unit_price"], 12.0)

        mb2 = parse_multi_buy("6'lı 120 TL")
        self.assertEqual(mb2["qty"], 6)
        self.assertEqual(mb2["total_price"], 120.0)
        self.assertEqual(mb2["unit_price"], 20.0)

    def test_home_delivery_info_dynamic_cards_and_keyboard_detection(self) -> None:
        home_root = _load_xml("getir_07_market_main.xml")
        info = parse_delivery_info(home_root, _SELECTORS)
        self.assertIn("Çankırı Merkez", info["address"])
        self.assertIn("50 dk", info["delivery_eta"])

        cards = parse_dynamic_cards(home_root, _SELECTORS)
        titles = [c["title"] for c in cards]
        self.assertIn("Siparişine getirmesi yok!", titles)
        free_card = next(c for c in cards if "getirmesi yok" in c["title"].lower())
        self.assertEqual(free_card["kind"], "FREE_DELIVERY")
        self.assertTrue(free_card["free_delivery"])

        self.assertFalse(_is_keyboard_visible(home_root))
        kb_xml = ET.fromstring(
            '<hierarchy rotation="0"><node package="com.google.android.inputmethod.latin" /></hierarchy>'
        )
        self.assertTrue(_is_keyboard_visible(kb_xml))

        # ComposeView fallback (empty resource-ids)
        compose_xml = ET.fromstring(
            """<hierarchy rotation="0">
              <node text="Ev," bounds="[33,268][88,321]" />
              <node text="Merkez Mah., Örnek Cad., No: 1, Çankırı Merkez, Çankırı, Türkiye" bounds="[88,272][796,321]" />
              <node text="TVS" bounds="[900,245][960,285]" />
              <node text="15-20" bounds="[900,290][970,330]" />
              <node text="dk" bounds="[975,290][1020,330]" />
              <node text="Siparişine getirmesi yok!" bounds="[254,1136][430,1212]" />
              <node text="Kategoriler" bounds="[44,1289][253,1342]" />
            </hierarchy>"""
        )
        c_info = parse_delivery_info(compose_xml, _SELECTORS)
        self.assertIn("Çankırı Merkez", c_info["address"])
        self.assertEqual(c_info["delivery_eta"], "TVS: 15-20 dk")
        c_cards = parse_dynamic_cards(compose_xml, _SELECTORS)
        self.assertEqual([c["title"] for c in c_cards], ["Siparişine getirmesi yok!"])

    def test_getirbuyuk_live_fixtures(self) -> None:
        picker = _load_xml("getirbuyuk_05_picker_sheet.xml")
        picker_ids = {n.attrib.get("resource-id", "") for n in picker.iter("node")}
        self.assertIn("com.getir:id/getir", picker_ids)
        self.assertIn("com.getir:id/getir_more", picker_ids)

        home = _load_xml("getirbuyuk_06_home.xml")
        h_info = parse_delivery_info(home, _SELECTORS)
        self.assertIn("Çankırı Merkez", h_info["address"])
        self.assertEqual(h_info["delivery_eta"], "TVS: 45-60 dk")
        h_cards = [c["title"] for c in parse_dynamic_cards(home, _SELECTORS)]
        self.assertEqual(h_cards, ["Ücretsiz Teslimat!", "500 TL indirim!", "Beklenen Yıl Sonu Fırsatları!🎄"])
        h_prods = parse_products(home, _SELECTORS)
        self.assertEqual(len(h_prods), 3)
        magnum = next(p for p in h_prods if "Magnum Double" in p["name"])
        self.assertEqual(magnum["price"], 248.5)
        self.assertEqual(magnum["old_price"], 269.97)
        self.assertTrue(magnum["in_stock"])

        camps = _load_xml("getirbuyuk_07_campaigns_expanded.xml")
        parsed_c = parse_coupons(camps)
        titles = [c["title"] for c in parsed_c]
        self.assertIn("Sipariş verdikçe kazan!", titles)
        self.assertIn("Sana Özel 500 TL'ye Varan İndirim!", titles)
        self.assertIn("Siparişine getirme ücreti yok!", titles)
        self.assertIn("TROY kartla ödemene 500 TL hediye!", titles)

        # Connector filter must drop personal-care coupon even from Kuponlar tab
        snack_filter = SnackFilter(load_config(None))
        filtered = filter_getir_campaigns(
            [
                GetirCampaign(
                    title=c["title"],
                    kind=c["kind"],
                    free_delivery=bool(c["free_delivery"]),
                    min_basket=c["min_basket"],
                    discount_tl=c["discount_tl"],
                    discount_pct=c["discount_pct"],
                    condition=c["condition"],
                    raw_text=c["raw_text"],
                    source="coupon",
                    service="getirbuyuk",
                )
                for c in parsed_c
            ],
            snack_filter,
        )
        f_titles = [c.title for c in filtered]
        self.assertNotIn("Seçili kişisel bakım ürünlerinde 300 TL indirim!", f_titles)
        self.assertEqual(len(f_titles), 4)

        search_g = _load_xml("getirbuyuk_09_search_gofret.xml")
        g_items = parse_products(search_g, _SELECTORS)
        hosbes = next(i for i in g_items if "Hoşbeş" in i["name"])
        self.assertEqual(hosbes["price"], 100.5)
        self.assertEqual(hosbes["old_price"], 117.98)
        self.assertEqual(hosbes["unit_text"], "2 x 142 g")
        self.assertTrue(hosbes["in_stock"])

        # Regression: exact resource-id lookup must NOT match com.getir:id/getirhome_shadowView for com.getir:id/getir
        shadow_xml = ET.fromstring(
            '<hierarchy><node resource-id="com.getir:id/getirhome_shadowView" bounds="[0,251][1080,273]" /></hierarchy>'
        )
        self.assertIsNone(_find_exact_id(shadow_xml, "com.getir:id/getir"))
        self.assertIsNotNone(_find_exact_id(picker, "com.getir:id/getir"))
        self.assertIsNotNone(_find_exact_id(picker, "com.getir:id/getir_more"))


class TestGetirNormalizerAndConnector(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cfg = load_config(None)
        cls.snack_filter = SnackFilter(cls.cfg)
        cls.today = date(2026, 12, 18)

    def test_normalizer_preserves_a101_sepette_and_supports_getir_badges(self) -> None:
        # Existing A101 rule must remain BASKET_THRESHOLD
        ct_a101, eff_a101, qty_a101 = parse_condition("10 TL Sepette", 59.5)
        self.assertEqual(ct_a101, ConditionType.BASKET_THRESHOLD)
        self.assertEqual(eff_a101, 59.5)
        self.assertEqual(qty_a101, 1)

        # Getir "Sepette %75" -> CASH_SINGLE with 25% of price
        ct_pct, eff_pct, qty_pct = parse_condition("Sepette %75", 100.0)
        self.assertEqual(ct_pct, ConditionType.CASH_SINGLE)
        self.assertEqual(eff_pct, 25.0)
        self.assertEqual(qty_pct, 1)

        # Getir "2 al 20% az öde" -> MULTI_BUY min_qty=2
        ct_az, eff_az, qty_az = parse_condition("2 al 20% az öde", 100.0)
        self.assertEqual(ct_az, ConditionType.MULTI_BUY)
        self.assertEqual(eff_az, 80.0)
        self.assertEqual(qty_az, 2)

        # Getir "6'lı 120 TL" -> MULTI_BUY min_qty=6, unit=20.0
        ct_bnd, eff_bnd, qty_bnd = parse_condition("6'lı 120 TL", 120.0)
        self.assertEqual(ct_bnd, ConditionType.MULTI_BUY)
        self.assertEqual(eff_bnd, 20.0)
        self.assertEqual(qty_bnd, 6)

    def test_items_to_offers_boycott_anchor_and_oos(self) -> None:
        items = [
            {"name": "Ülker Çikolatalı Gofret 5 x 36 g", "price": 85.5, "old_price": 94.95, "in_stock": True, "badge": ""},
            {"name": "Eti Hoşbeş Fındık Kremalı Gofret 142 g", "price": 67.5, "old_price": None, "in_stock": True, "badge": ""},
            {"name": "Eti Karam Gofret 50 g", "price": 30.0, "old_price": None, "in_stock": False, "badge": ""},
            {"name": "Sarelle Fındık Ezmesi 350 g", "price": 239.0, "old_price": None, "in_stock": True, "badge": ""},
        ]
        offers, oos = getir_items_to_offers_with_stock("gofret", items, self.snack_filter, today=self.today)
        self.assertEqual(len(offers), 1)
        self.assertEqual(offers[0].market, GETIR_APP_MARKET)
        self.assertEqual(offers[0].source, GETIR_APP_SOURCE)
        self.assertIn("Hoşbeş", offers[0].product_name)
        self.assertEqual(len(oos), 1)
        self.assertIn("Karam", oos[0]["name"])

    def test_items_to_offers_multi_buy_effective_price(self) -> None:
        items = [
            {
                "name": "Lay's Klasik Patates Cipsi 107 g",
                "price": 24.0,
                "old_price": None,
                "in_stock": True,
                "badge": "2 al 1 öde",
                "multi_buy": {"qty": 2, "unit_price": 12.0, "text": "2 al 1 öde"},
            }
        ]
        offers = getir_items_to_offers("lays", items, self.snack_filter, today=self.today)
        self.assertEqual(len(offers), 1)
        self.assertEqual(offers[0].condition_type, ConditionType.MULTI_BUY)
        self.assertEqual(offers[0].min_qty, 2)
        self.assertEqual(offers[0].effective_unit_price, 12.0)

    def test_compare_deal_to_getir_verdicts(self) -> None:
        bim_deal = finalize_offer(
            market="BİM",
            source="bim.com.tr",
            product_name="Eti Hoşbeş Fındık Kremalı Gofret 142 g",
            brand="Eti",
            checkout_price=39.0,
            today=self.today,
        )
        gt_pricy = finalize_offer(
            market="Getir",
            source=GETIR_APP_SOURCE,
            product_name="Eti Hoşbeş Fındık Kremalı Gofret 142 g",
            brand="Eti",
            checkout_price=67.5,
            today=self.today,
        )
        v_ok = compare_deal_to_getir(bim_deal, [gt_pricy])
        self.assertTrue(v_ok["verdict"].startswith("✅"), v_ok)

        gt_cheap = finalize_offer(
            market="Getir",
            source=GETIR_APP_SOURCE,
            product_name="Eti Hoşbeş Fındık Kremalı Gofret 142 g",
            brand="Eti",
            checkout_price=30.0,
            today=self.today,
        )
        v_cheap = compare_deal_to_getir(bim_deal, [gt_cheap])
        self.assertTrue(v_cheap["verdict"].startswith("⬇️"), v_cheap)

        oos_probe = _oos_items_to_probe_offers(
            [{"name": "Eti Hoşbeş Fındık Kremalı Gofret 142 g", "price": 55.0}],
            today=self.today,
        )
        v_oos = compare_deal_to_getir(bim_deal, [], oos_offers=oos_probe)
        self.assertEqual(v_oos["verdict"], "⛔ Stokta yok")

        v_missing = compare_deal_to_getir(bim_deal, [])
        self.assertEqual(v_missing["verdict"], "❌ Getir'de bu konumda yok")

    def test_searcher_three_failures_and_success(self) -> None:
        calls: list[str] = []

        def failing(q: str) -> list[dict]:
            calls.append(q)
            raise RuntimeError("u2 error")

        offers, checked = search_getir_app_for_queries(
            ["haribo", "snickers", "twix", "nutella"],
            self.snack_filter,
            self.cfg,
            today=self.today,
            searcher=failing,
        )
        self.assertEqual(len(calls), 3)
        self.assertEqual(offers, [])
        self.assertEqual(checked, [])

        def ok_searcher(q: str) -> list[dict]:
            return [{"name": "Snickers Bar Çikolata 50 g", "price": 25.0, "old_price": None, "in_stock": True, "badge": ""}]

        offers2, checked2 = search_getir_app_for_queries(
            ["snickers"],
            self.snack_filter,
            self.cfg,
            today=self.today,
            searcher=ok_searcher,
        )
        self.assertEqual(len(offers2), 1)
        self.assertEqual(checked2, [("snickers", 1)])

    def test_remote_worker_bundle_returns_offers_and_campaigns(self) -> None:
        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def do_POST(self) -> None:
                assert self.headers.get("Authorization") == "Bearer test-gt-token"
                body = json.dumps(
                    {
                        "ok": True,
                        "elapsed_sec": 1.2,
                        "address": "Ev, Merkez Mah., Örnek Cad., No: 1, Çankırı Merkez, Çankırı, Türkiye",
                        "delivery_eta": "TVS: 30+ dk",
                        "results": {
                            "nutella": [
                                {
                                    "name": "Nutella Kakaolu Fındık Kreması 400 g",
                                    "price": 169.99,
                                    "old_price": 212.99,
                                    "in_stock": True,
                                    "badge": "",
                                }
                            ]
                        },
                        "errors": {},
                        "campaigns": [
                            {
                                "title": "250 TL üzeri 50 TL indirim",
                                "kind": "BASKET_DISCOUNT",
                                "free_delivery": True,
                                "min_basket": 250.0,
                                "discount_tl": 50.0,
                                "discount_pct": None,
                                "condition": "",
                                "source": "coupon",
                            }
                        ],
                        "campaign_items": [
                            {
                                "name": "Eti Canga 45 g",
                                "price": 30.0,
                                "old_price": None,
                                "in_stock": True,
                                "badge": "2 al 1 öde",
                                "source": "campaign",
                            }
                        ],
                    },
                    ensure_ascii=False,
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        srv = HTTPServer(("127.0.0.1", 0), _Handler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            url = f"http://127.0.0.1:{srv.server_address[1]}"
            with patch.dict(os.environ, {"GETIR_REMOTE_URL": url, "GETIR_REMOTE_TOKEN": "test-gt-token"}):
                bundle = search_getir_app_bundle(["nutella"], self.snack_filter, self.cfg, today=self.today)
            self.assertEqual(bundle["address"], "Çankırı Merkez")
            self.assertNotIn("Örnek Cad", bundle["address"])
            self.assertEqual(len(bundle["offers"]), 1)
            self.assertEqual(len(bundle["campaigns"]), 1)
            self.assertEqual(bundle["campaigns"][0].address, "Çankırı Merkez")
            self.assertTrue(bundle["campaigns"][0].free_delivery)
            self.assertEqual(len(bundle["campaign_offers"]), 1)
            self.assertEqual(bundle["campaign_offers"][0].effective_unit_price, 15.0)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_enrich_banners_with_vision_cache_hit_and_no_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = MarketDB(Path(tmp) / "test.db")
            try:
                db.save_poster(
                    "getir-banner://deadbeef1234",
                    "deadbeef1234",
                    "Getir",
                    None,
                    None,
                    [
                        {
                            "title": "500 TL indirim ve getirmesi ücretsiz!",
                            "kind": "BASKET_DISCOUNT",
                            "free_delivery": True,
                            "min_basket": 1500.0,
                            "discount_tl": 500.0,
                            "discount_pct": None,
                            "condition": "",
                            "source": "banner_vision",
                        }
                    ],
                    "gemini-3.1-flash-lite",
                )
                banners = [
                    {"index": 0, "hash": "deadbeef1234", "screenshot": ""},
                    {"index": 1, "hash": "missingno0000", "screenshot": str(Path(tmp) / "nonexistent.png")},
                ]
                with patch("market_takip.connectors.getir_app._get_gemini_api_key", return_value=None):
                    camps = enrich_banners_with_vision(
                        banners,
                        self.cfg,
                        db=db,
                        address="Ev, Merkez Mah., Örnek Cad., No: 1, Çankırı Merkez, Çankırı, Türkiye",
                        delivery_eta="30+ dk",
                    )
                self.assertEqual(len(camps), 1)
                self.assertEqual(camps[0].title, "500 TL indirim ve getirmesi ücretsiz!")
                self.assertTrue(camps[0].free_delivery)
                self.assertEqual(camps[0].discount_tl, 500.0)
                self.assertEqual(camps[0].address, "Çankırı Merkez")
            finally:
                db.close()

    def test_campaign_noise_filter_all_22_real_rows(self) -> None:
        # All 22 real campaign rows observed in data/market_takip.db (2026-12-19)
        rows = [
            # (title, kind, free_delivery, min_basket, discount_tl, discount_pct, condition, source, expected_keep)
            ("Pestisit Analizli", "OTHER", False, None, None, None, "", "dynamic_card", False),
            ("Ücretsiz Teslimat!", "FREE_DELIVERY", True, None, None, None, "", "dynamic_card", True),
            ("Yayla", "OTHER", False, None, None, None, "", "dynamic_card", False),
            ("300 TL indirim!", "BASKET_DISCOUNT", False, None, 300.0, None, "", "dynamic_card", True),
            ("Taraftarın Taraftarı", "OTHER", False, None, None, None, "", "dynamic_card", False),
            ("Beklenen Yıl Sonu Fırsatları!🎄", "OTHER", False, None, None, None, "", "dynamic_card", True),
            ("Tümü (135)", "OTHER", False, None, None, None, "", "dynamic_card", False),
            ("Sana Özel 300 TL'ye Varan İndirim!", "BASKET_DISCOUNT", False, 275.0, None, None, "", "coupon", True),
            ("Sipariş verdikçe kazan!", "BASKET_DISCOUNT", False, 300.0, 50.0, None, "", "coupon", True),
            ("Siparişine getirme ücreti yok!", "BASKET_DISCOUNT", True, 300.0, None, None, "", "coupon", True),
            ("Siparişini ver maç keyfini katla!", "PRODUCT", False, None, None, None, "", "banner_vision", False),
            ("Whiskas Pedigree Dreamies çeşitlerinde indirimler!", "PRODUCT", False, None, None, None, "", "banner_vision", False),
            ("Seçili kişisel bakım ürünlerinde indirimler!", "BASKET_DISCOUNT", False, None, None, None, "2 al 1 öde, 2.'si %70, 2.'si %80", "banner_vision", False),
            ("Cipso ve Patos cipslerinde 3 al 2 öde", "BASKET_DISCOUNT", False, None, None, None, "3 al 2 öde", "banner_vision", True),
            ("Yeni yıl sofrandan Coca-Cola eksik olmasın!", "PRODUCT", False, None, None, None, "", "banner_vision", False),
            ("SMA Devam Sütleri ve Gerber Organic'te Kaçırılmayacak Fırsatlar!", "PRODUCT", False, None, None, None, "", "banner_vision", False),
            ("Sütaş ürünlerini getirelim!", "PRODUCT", False, None, None, None, "", "banner_vision", False),
            ("Eker ürünleri kapına gelsin!", "PRODUCT", False, None, None, None, "", "banner_vision", False),
            ("Yılbaşı sofrana lezzet katacak içecekler kapında!", "PRODUCT", False, None, None, None, "", "banner_vision", False),
            ("Bizim ve Terem ürünleriyle sofrana lezzet kat!", "PRODUCT", False, None, None, None, "", "banner_vision", False),
            ("Teakina çayları denedin mi?", "PRODUCT", False, None, None, None, "", "banner_vision", False),
            ("Seçili Eti Lifalif ürünlerinin 2.'si %80 indirimli!", "BASKET_DISCOUNT", False, None, None, 80, "2.'si %80 indirimli", "banner_vision", False),
        ]
        self.assertEqual(len(rows), 22)
        for title, kind, free_d, min_b, d_tl, d_pct, cond, src, expected in rows:
            c = GetirCampaign(
                title=title,
                kind=kind,
                free_delivery=free_d,
                min_basket=min_b,
                discount_tl=d_tl,
                discount_pct=d_pct,
                condition=cond,
                raw_text=title,
                source=src,
            )
            got = is_relevant_getir_campaign(c, self.snack_filter)
            self.assertEqual(got, expected, f"Unexpected filter decision for {title!r} (source={src}): got {got}, expected {expected}")

        # Also check boycott snack promo is filtered out
        ulker_promo = GetirCampaign(
            title="Ülker çikolatalarda 2 al 1 öde",
            kind="PRODUCT",
            condition="2 al 1 öde",
            source="banner_vision",
        )
        self.assertFalse(is_relevant_getir_campaign(ulker_promo, self.snack_filter))

        # Check Lifalif is excluded by SnackFilter directly
        keep_lif, reason_lif = self.snack_filter.evaluate("Eti Lifalif Yulaf Bar 35 g", "Eti")
        self.assertFalse(keep_lif)
        self.assertEqual(reason_lif, "excluded_category")

    def test_dynamic_cards_parser_excludes_ui_chips_and_brand_tiles(self) -> None:
        xml_str = """<hierarchy rotation="0">
          <node resource-id="com.getir:id/dynamicCardItem_TextView" text="Pestisit Analizli" bounds="[10,900][150,1000]" />
          <node resource-id="com.getir:id/dynamicCardItem_TextView" text="Yayla" bounds="[160,900][300,1000]" />
          <node resource-id="com.getir:id/dynamicCardItem_TextView" text="Taraftarın Taraftarı" bounds="[310,900][450,1000]" />
          <node resource-id="com.getir:id/dynamicCardItem_TextView" text="Tümü (135)" bounds="[460,900][600,1000]" />
          <node resource-id="com.getir:id/dynamicCardItem_TextView" text="Ücretsiz Teslimat!" bounds="[610,900][750,1000]" />
          <node resource-id="com.getir:id/dynamicCardItem_TextView" text="300 TL indirim!" bounds="[760,900][900,1000]" />
          <node resource-id="com.getir:id/dynamicCardItem_TextView" text="Beklenen Yıl Sonu Fırsatları!🎄" bounds="[910,900][1050,1000]" />
        </hierarchy>"""
        cards = parse_dynamic_cards(ET.fromstring(xml_str), _SELECTORS)
        self.assertEqual(
            [c["title"] for c in cards],
            ["Ücretsiz Teslimat!", "300 TL indirim!", "Beklenen Yıl Sonu Fırsatları!🎄"],
        )

        # Compose fallback must also exclude 'Tümü (135)' and 'Atıştırmalık (12)'
        compose_xml = """<hierarchy rotation="0">
          <node text="Tümü (135)" bounds="[40,1000][220,1060]" />
          <node text="Atıştırmalık (12)" bounds="[240,1000][480,1060]" />
          <node text="Yayla" bounds="[500,1000][600,1060]" />
          <node text="Ücretsiz Teslimat!" bounds="[620,1000][850,1060]" />
          <node text="Kategoriler" bounds="[40,1280][250,1340]" />
        </hierarchy>"""
        c_cards = parse_dynamic_cards(ET.fromstring(compose_xml), _SELECTORS)
        self.assertEqual([c["title"] for c in c_cards], ["Ücretsiz Teslimat!"])

    def test_getirbuyuk_support_distinct_labels_and_db_migration(self) -> None:
        self.assertEqual(configured_getir_services(self.cfg), ["getir", "getirbuyuk"])
        self.assertEqual(getir_service_meta("getir")["market"], "Getir")
        self.assertEqual(getir_service_meta("getirbuyuk")["market"], "GetirBüyük")
        self.assertEqual(getir_service_meta("getirbuyuk")["query_label"], "GetirBüyük Uygulama")

        gb_sel = resolve_service_selectors(_SELECTORS, "getirbuyuk")
        self.assertIn("getirbüyük", gb_sel["landing_service_descs"])

        gb_offers = getir_items_to_offers(
            "gofret",
            [{"name": "Eti Hoşbeş Fındık Kremalı Gofret 142 g", "price": 59.9, "old_price": None, "in_stock": True, "badge": ""}],
            self.snack_filter,
            today=self.today,
            service=GETIRBUYUK_SERVICE,
        )
        self.assertEqual(len(gb_offers), 1)
        self.assertEqual(gb_offers[0].market, "GetirBüyük")
        self.assertEqual(gb_offers[0].source, "GetirBüyük Uygulama (Android)")
        self.assertTrue(gb_offers[0].url.startswith("getirbuyuk-app://"))

        # Test legacy SQLite table auto-migration (missing `service` column, PK=(title))
        import sqlite3

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "legacy.db"
            raw = sqlite3.connect(str(db_path))
            raw.execute(
                """
                CREATE TABLE getir_campaigns (
                    title TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    free_delivery INTEGER NOT NULL DEFAULT 0,
                    min_basket REAL,
                    discount_tl REAL,
                    discount_pct INTEGER,
                    condition TEXT NOT NULL DEFAULT '',
                    valid_text TEXT NOT NULL DEFAULT '',
                    raw_text TEXT NOT NULL DEFAULT '',
                    address TEXT NOT NULL DEFAULT '',
                    delivery_eta TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                )
                """
            )
            now_iso = "2026-12-19T12:00:00"
            raw.execute(
                "INSERT INTO getir_campaigns VALUES (?, 'FREE_DELIVERY', 1, NULL, NULL, NULL, '', '', '', '', '', 'dynamic_card', ?)",
                ("Ücretsiz Teslimat!", now_iso),
            )
            raw.commit()
            raw.close()

            db = MarketDB(db_path)
            try:
                loaded_before = db.load_getir_campaigns(max_age_hours=2400)
                self.assertEqual(len(loaded_before), 1)
                self.assertEqual(loaded_before[0].service, "getir")

                # Saving GetirBüyük campaign with SAME title must NOT overwrite Getir row
                db.save_getir_campaigns(
                    [
                        GetirCampaign(
                            title="Ücretsiz Teslimat!",
                            kind="FREE_DELIVERY",
                            free_delivery=True,
                            min_basket=400.0,
                            source="coupon",
                            service="getirbuyuk",
                        )
                    ],
                    service="getirbuyuk",
                )
                both = db.load_getir_campaigns(max_age_hours=2400)
                self.assertEqual(len(both), 2)
                by_svc = {c.service: c for c in both}
                self.assertIn("getir", by_svc)
                self.assertIn("getirbuyuk", by_svc)
                self.assertEqual(by_svc["getirbuyuk"].min_basket, 400.0)
                self.assertIsNone(by_svc["getir"].min_basket)
            finally:
                db.close()

    def test_getirbuyuk_unavailable_error_is_non_fatal(self) -> None:
        class _UnavailSearcher:
            def __call__(self, q: str) -> list[dict]:
                raise GetirServiceUnavailableError("getirbuyuk", "GetirBüyük şu an bölgenizde hizmet vermiyor")

            def scan_campaigns(self, include_banner_taps: bool = False) -> dict:
                raise GetirServiceUnavailableError("getirbuyuk", "GetirBüyük şu an bölgenizde hizmet vermiyor")

        bundle = search_getir_app_bundle(
            ["gofret"],
            self.snack_filter,
            self.cfg,
            today=self.today,
            searcher=_UnavailSearcher(),
            service="getirbuyuk",
        )
        self.assertEqual(bundle["service"], "getirbuyuk")
        self.assertEqual(bundle["offers"], [])
        self.assertEqual(bundle["campaigns"], [])
        self.assertIn("bölgenizde hizmet vermiyor", bundle["unavailable_reason"])

        # Deduplication keeps same title across distinct services
        deduped = filter_getir_campaigns(
            [
                GetirCampaign(title="Ücretsiz Teslimat!", kind="FREE_DELIVERY", free_delivery=True, service="getir"),
                GetirCampaign(title="Ücretsiz Teslimat!", kind="FREE_DELIVERY", free_delivery=True, service="getirbuyuk"),
            ],
            self.snack_filter,
        )
        self.assertEqual(len(deduped), 2)

    def test_campaign_products_require_snack_keyword(self) -> None:
        leaked_non_snacks = [
            {"name": "Colgate Total Diş Eti Sağlığı 50 ml", "price": 79.9, "in_stock": True, "source": "campaign"},
            {"name": "Sesu Ağda Bezi 10'lu", "price": 39.9, "in_stock": True, "source": "campaign"},
            {"name": "Sütaş %18 Yağlı Krema 200 ml", "price": 45.0, "in_stock": True, "source": "campaign"},
            {"name": "Sütaş %2,5 Yağlı Süt 500 ml", "price": 25.0, "in_stock": True, "source": "campaign"},
            {"name": "Asperox Sparx Diamond Plus 30'lu", "price": 199.0, "in_stock": True, "source": "campaign"},
            {"name": "Dardanel Füme Ton Poşet 80g", "price": 89.0, "in_stock": True, "source": "campaign"},
            {"name": "Fersan Elma Sirkesi 1 L", "price": 59.0, "in_stock": True, "source": "campaign"},
            {"name": "Kemal Kükrer Elma Sirkesi 1 L", "price": 79.0, "in_stock": True, "source": "campaign"},
        ]
        allowed_snacks = [
            {"name": "Eti Canga 45 g", "price": 30.0, "in_stock": True, "source": "campaign"},
            {"name": "Cipso Patates Cipsi 125 g", "price": 49.0, "in_stock": True, "source": "campaign"},
            {"name": "Patos Rolls 109 g", "price": 45.0, "in_stock": True, "source": "campaign"},
            {"name": "Haribo Altın Ayıcık 130 g", "price": 59.0, "in_stock": True, "source": "campaign"},
        ]
        for svc in ("getir", "getirbuyuk"):
            offers, _ = getir_items_to_offers_with_stock(
                query="",
                items=leaked_non_snacks + allowed_snacks,
                snack_filter=self.snack_filter,
                today=self.today,
                max_per_query=20,
                service=svc,
            )
            names = [o.product_name for o in offers]
            self.assertEqual(
                names,
                [x["name"] for x in allowed_snacks],
                f"Unexpected campaign offers kept for {svc}: {names}",
            )

    def test_public_address_sanitization_and_missing_demo_graceful(self) -> None:
        raw_addr = "Ev, Merkez Mah., Örnek Cad., No: 1, Çankırı Merkez, Çankırı, Türkiye"

        class _AddrSearcher:
            address = raw_addr
            delivery_eta = "TVS: 25-35 dk"

            def __call__(self, q: str) -> list[dict]:
                return [{"name": "Snickers Bar Çikolata 50 g", "price": 25.0, "in_stock": True}]

            def scan_campaigns(self, include_banner_taps: bool = False) -> dict:
                return {
                    "address": raw_addr,
                    "delivery_eta": "TVS: 25-35 dk",
                    "campaigns": [
                        {
                            "title": "Ücretsiz Teslimat!",
                            "kind": "FREE_DELIVERY",
                            "free_delivery": True,
                            "source": "dynamic_card",
                        }
                    ],
                    "banners": [],
                    "campaign_items": [],
                }

        bundle = search_getir_app_bundle(
            ["snickers"],
            self.snack_filter,
            self.cfg,
            today=self.today,
            searcher=_AddrSearcher(),
            include_campaigns=True,
            enable_vision=False,
        )
        self.assertEqual(bundle["address"], "Çankırı Merkez")
        self.assertEqual(bundle["campaigns"][0].address, "Çankırı Merkez")
        for forbidden in ("Örnek Cad", "Merkez Mah", "No: 1"):
            self.assertNotIn(forbidden, bundle["address"])
            self.assertNotIn(forbidden, bundle["campaigns"][0].address)

        # Simulate Linux/CI with missing sibling demo dirs and empty remote_url
        ci_cfg = dict(self.cfg)
        ci_cfg["_project_root"] = "/nonexistent/project/root"
        ci_cfg["getir_app"] = dict(
            self.cfg.get("getir_app", {}),
            demo_path="../nonexistent-getir-android",
            a101_demo_path="../nonexistent-a101-demo",
            remote_url="",
            remote_token="",
        )
        with patch.dict(os.environ, {"GETIR_REMOTE_URL": "", "GETIR_DEMO_PATH": "", "A101_DEMO_PATH": ""}):
            empty_bundle = search_getir_app_bundle(
                ["snickers"],
                self.snack_filter,
                ci_cfg,
                today=self.today,
                include_campaigns=True,
            )
        self.assertEqual(empty_bundle["offers"], [])
        self.assertEqual(empty_bundle["checked"], [])
        self.assertEqual(empty_bundle["campaigns"], [])


if __name__ == "__main__":
    unittest.main()
