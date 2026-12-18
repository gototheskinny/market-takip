from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from market_takip.config import _parse_simple_yaml, load_config
from market_takip.connectors.akakce import _is_wholesale_box, search_akakce_for_queries
from market_takip.connectors.indirimcipanda import PANDA_BRANDS, _brochure_priority, _date_text_from_slug, _extract_brochure_posters
from market_takip.connectors.marketfiyati import _canon_market
from market_takip.connectors.yunus import (
    _condition_from_campaign_slug,
    build_yunus_query,
    load_yunus_snapshot,
    run_yunus,
    save_yunus_snapshot,
    search_yunus_for_queries,
)
from market_takip.db import MarketDB
from market_takip.filters import SnackFilter
from market_takip.matcher import evaluate_offers
from market_takip.models import ConditionType, MarketRunResult, OfferStatus
from market_takip.normalizer import finalize_offer, parse_condition, parse_turkish_date_range, parse_weight
from market_takip.notifier import send_extreme_notifications
from market_takip.vision import PosterVisionExtractor
from market_takip.web_exporter import export_web_data


class TestFilters(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cfg = load_config()
        cls.f = SnackFilter(cls.cfg)

    def test_boycott_ulker_yildiz_rejected(self) -> None:
        rejected = [
            ("Ülker Çikolatalı Gofret 4 x 36 g", "Ülker"),
            ("ÜLKER NAPOLİTEN SÜTLÜ ÇİKOLATA 33 G", "Ülker"),
            ("Godiva Masterpieces Tablet 83 G", "Godiva"),
            ("McVitie's Hobnobs Bitter 262 g", "McVitie's"),
            ("Halley Sütlü 8x30 g", ""),
            ("Dido Sütlü Gofret 35 g", ""),
            ("Albeni 52 g", "Ülker"),
            ("Çokonat 33 g", ""),
            ("Biskrem Extra 230 g", ""),
            ("Saklıköy 3x100 g", ""),
            ("9 Kat Tat Rulokat 170 g", ""),
        ]
        for name, brand in rejected:
            keep, reason = self.f.evaluate(name, brand)
            self.assertFalse(keep, f"Should reject boycott item: {name}")
            self.assertEqual(reason, "boycott_ulker_yildiz")

    def test_torku_nestle_daphne_and_categories_rejected(self) -> None:
        cases = [
            ("Torku Fındıklı Çikolata 60 g", "Torku", "excluded_torku"),
            ("Nestlé Damak Klasik 60 g", "Nestlé", "excluded_brand"),
            ("Nestle Classic Çikolata Keyif Paketi 9x30 g", "Nestle", "excluded_brand"),
            ("Kitkat Chunky Sütlü Çikolata Kaplı Gofret 38 g x3", "Kitkat", "excluded_brand"),
            ("Daphne Sütlü Pul Çikolata 200 g", "Daphne", "excluded_brand"),
            ("Centro Gofret Fındık Kremalı 142 g", "Centro", "excluded_junk_pl"),
            ("Xroll Sütlü Çikolatalı Gofret 36 g", "Xroll", "excluded_junk_pl"),
            ("Eti Burçak Sütlü Çikolatalı Bisküvi 114 g", "Eti", "excluded_plain_biscuit"),
            ("Eti Crax Patlamış Mısırlı 50 G", "Eti", "excluded_plain_biscuit"),
            ("Witor's Harry Potter Çikolata Kaplı Bisküvi 126 g", "Witor's", "excluded_plain_biscuit"),
            ("Hellema Take Away Sütlü Çikolata Dolgulu Bisküvi 140 g", "Hellema", "excluded_plain_biscuit"),
            ("Pacha Natural Collagen Çikolata Badem Kraker 50 G", "Pacha", "excluded_junk_pl"),
            ("Aktürk Vanilya Aromalı Gofret 1 kg", "Aktürk", "excluded_junk_pl"),
            # Eti chocolate tablets rejected
            ("Eti Karam %70 Bitter Çikolata 60 g", "Eti", "excluded_eti_tablet"),
            ("Eti Mini Tablet Bol Sütlü Çikolata 32 G", "Eti", "excluded_eti_tablet"),
            ("Eti Çikolata Tuzlu Karamelli 78 g", "Eti", "excluded_eti_tablet"),
            # Protein/nut/fruit bars, dried fruit, pestil, chickpea chips, gums, cookies
            ("Züber Çilekli Hi Protein Bar 3 x 45 G", "Züber", "excluded_category"),
            ("Servet Bademli Bar 6 x 20 G", "Servet", "excluded_category"),
            ("Delly Karamel Protein Bar 3 x 40 G", "Delly", "excluded_category"),
            ("Mixmey Meyve Pestili 80 g", "Mixmey", "excluded_category"),
            ("Mandalina Kurusu Kg", "", "excluded_category"),
            ("Potamya Baharatlı Baklagil Cipsi 50 G", "Potamya", "excluded_category"),
            ("Wefood Karabuğday Patlağı 100 G", "Wefood", "excluded_category"),
            ("Vivident Şerit Sakız 45 Dakika 33 G", "Vivident", "excluded_category"),
            ("New Yorkers Bitter Çikolatalı Kurabiye 175 g", "New Yorkers", "excluded_category"),
            # Quark, fruit yogurt & chilled/spoonable dairy desserts + minor stray non-snacks
            ("Sek Çilekli Quark 140 g", "Sek", "excluded_category"),
            ("Danette Çikolatalı Puding 100 g", "Danette", "excluded_category"),
            ("Eker Sütlaç 150 g", "Eker", "excluded_category"),
            ("Activia Meyveli Yoğurt 120 g", "Activia", "excluded_category"),
            ("Eti Lifalif Yulaf Bar 35 g", "Eti", "excluded_category"),
            # Stray non-snacks / dried fig / raw nut leaks caught on 16.12
            ("Otto Dried Fruıts Kuru İncir Büyük 150G", "Otto", "excluded_category"),
            ("Tarım Kredi İç Fındık Naturel 180 g", "Tarım Kredi", "excluded_nut_seed"),
            ("Chupa Chups Duş Jeli Çeşitleri 300 ml", "Chupa Chups", "excluded_category"),
            ("Chupa Chups Lip Balm Çeşitleri", "Chupa Chups", "excluded_category"),
            ("Ahşap Tabanlı Kek Fanusu", "BİM", "excluded_category"),
            # Tambol only plain bol sütlü allowed
            ("Kahve Dünyası Tambol Şeker İlavesiz Bol Sütlü Çikolata 77 G", "Kahve Dünyası", "excluded_tambol_variant"),
            ("Kahve Dünyası Tambol Kakao Nibli Bitter Dolgulu Çikolata 100 G", "Kahve Dünyası", "excluded_tambol_variant"),
            ("Kahve Dünyası Tambol Fındıklı Sütlü Çikolata 100 G", "Kahve Dünyası", "excluded_tambol_variant"),
            # Draje only Bonte, Antep, Fındık allowed
            ("Patiswiss Sütlü Çikolatalı Çilek Draje 80 G", "Patiswiss", "excluded_draje_variant"),
            ("Melodi Peanuts Collection Snoopy Çikolata Çakıltaşı 20 G", "Melodi", "excluded_draje_variant"),
            ("Bademli Çikolata Draje 100 G", "", "excluded_draje_variant"),
            # Non-Antep nuts & seeds rejected
            ("Simbat Kırık Ceviz İçi 400 g", "Simbat", "excluded_nut_seed"),
            ("Tadım Kavrulmuş Siyah Ayçekirdeği 180 G", "Tadım", "excluded_nut_seed"),
            ("Master Nut Kavrulmuş İç Fındık 130 G", "Master Nut", "excluded_nut_seed"),
            ("Master Crunch Soğan Sumak Kaju 140G", "Master Crunch", "excluded_nut_seed"),
            ("Emsal Kavrulmuş Siyah Çekirdek 250 G", "Emsal", "excluded_nut_seed"),
        ]
        for name, brand, exp_reason in cases:
            keep, reason = self.f.evaluate(name, brand)
            self.assertFalse(keep, f"Should reject {name} (got keep={keep}, reason={reason})")
            self.assertEqual(reason, exp_reason, f"Wrong reason for {name}")

    def test_quality_snacks_and_exceptions_kept(self) -> None:
        kept = [
            ("Eti Browni Intense Çikolata Kaplı Kek 50 g", "Eti", "ok"),
            ("Eti Karam Gurme Bitter Çikolatalı Gofret 50 g", "Eti", "ok"),
            ("Eti Canga 45 g", "Eti", "ok"),
            ("Eti Paykek Meyveli 200 g", "Eti", "ok"),
            ("Eti Fıstık İşi Antep Fıstıklı Bar Çikolata 50 g", "Eti", "ok"),
            ("Haribo Altın Ayıcık Yumuşak Şeker 130 g", "Haribo", "ok"),
            ("Milka Çilekli Çikolata 300 g", "Milka", "ok"),
            ("Milka Bonbon Oreo 86 g", "Milka", "ok"),
            ("Milka Lu Bisküvili Çikolata 87 g", "Milka", "ok"),
            ("Şölen Nutymax Antep Fıstıklı 44 g", "Şölen", "ok"),
            ("Kahve Dünyası Tambol Bol Sütlü Çikolata 100 g", "Kahve Dünyası", "ok"),
            ("Kahve Dünyası Bonte Bisküvili Draje 160 g", "Kahve Dünyası", "ok"),
            ("Antep Fıstıklı Çikolata Draje 100 g", "Kahve Dünyası", "ok"),
            ("Fındıklı Sütlü Çikolata Draje 100 g", "Patiswiss", "ok"),
            ("By İzzet Antep Fıstığı 200 G", "By İzzet", "ok_extreme_only"),
            ("Master Nut Kabuklu Antep Fıstığı 70 G", "Master Nut", "ok_extreme_only"),
            ("Osmanoğlu Damak Tadı Fıstıklı Soğuk Baklava 400 g", "Osmanoğlu", "ok"),
            ("Lay's Yoğurt ve Mevsim Yeşillikli Patates Cipsi 125 g", "Lay's", "ok"),
        ]
        for name, brand, exp_reason in kept:
            keep, reason = self.f.evaluate(name, brand, require_snack_keyword=True)
            self.assertTrue(keep, f"Should keep {name} (got reason={reason})")
            self.assertEqual(reason, exp_reason)


class TestNormalizer(unittest.TestCase):
    def test_parse_weight(self) -> None:
        self.assertEqual(parse_weight("Züber Noutos 3 x 55 G"), (165.0, "g"))
        self.assertEqual(parse_weight("Wafer Master 108x6 g"), (648.0, "g"))
        self.assertEqual(parse_weight("Mixmey Meyve Barı 4 Lezzet Paketi 4'lü 20 G"), (80.0, "g"))
        self.assertEqual(parse_weight("Kitkat Chunky 38 g x3"), (114.0, "g"))
        self.assertEqual(parse_weight("Snickers Sütlü Çikolata 50 gr 3'lü"), (150.0, "g"))
        self.assertEqual(parse_weight("Snickers 50 G x24"), (1200.0, "g"))
        self.assertEqual(parse_weight("Mandalina Kurusu Kg"), (1000.0, "g"))
        self.assertEqual(parse_weight("Carte d'Or 850 ml"), (850.0, "ml"))

    def test_parse_condition(self) -> None:
        ct, eff, qty = parse_condition("2 Öde 1'i Money İade", 29.95)
        self.assertEqual(ct, ConditionType.POINTS_CASHBACK)
        self.assertAlmostEqual(eff, 14.98, places=2)
        self.assertEqual(qty, 2)

        ct, eff, qty = parse_condition("3 AL 2 ÖDE", 30.0)
        self.assertEqual(ct, ConditionType.MULTI_BUY)
        self.assertAlmostEqual(eff, 20.0, places=2)
        self.assertEqual(qty, 3)

        ct, eff, qty = parse_condition("4 AL 2 ÖDE", 72.0)
        self.assertEqual(ct, ConditionType.MULTI_BUY)
        self.assertAlmostEqual(eff, 36.0, places=2)
        self.assertEqual(qty, 4)

        ct, eff, qty = parse_condition("2.si %50", 100.0)
        self.assertEqual(ct, ConditionType.MULTI_BUY)
        self.assertAlmostEqual(eff, 75.0, places=2)

        ct, eff, qty = parse_condition("10 TL ve Üzeri", 39.50)
        self.assertEqual(ct, ConditionType.BASKET_THRESHOLD)
        self.assertEqual(eff, 39.50)

        ct, eff, qty = parse_condition("Money ile", 64.90)
        self.assertEqual(ct, ConditionType.CARD_REQUIRED)
        self.assertEqual(eff, 64.90)

    def test_parse_dates(self) -> None:
        today = date(2026, 12, 14)
        vf, vt, st = parse_turkish_date_range("15 Aralık Salı", today=today)
        self.assertEqual(vf, date(2026, 12, 15))
        self.assertEqual(st, OfferStatus.UPCOMING)

        vf, vt, st = parse_turkish_date_range("12-14 Aralık", today=today)
        self.assertEqual(vf, date(2026, 12, 12))
        self.assertEqual(vt, date(2026, 12, 14))
        self.assertEqual(st, OfferStatus.ENDING_TODAY)

        vf, vt, st = parse_turkish_date_range("16-22 Aralık 2026", today=today)
        self.assertEqual(vf, date(2026, 12, 16))
        self.assertEqual(vt, date(2026, 12, 22))
        self.assertEqual(st, OfferStatus.UPCOMING)

        vf, vt, st = parse_turkish_date_range("ŞOK Aktüel 16 Aralık 2026 - 5 Ocak 2027", today=date(2026, 12, 16))
        self.assertEqual(vf, date(2026, 12, 16))
        self.assertEqual(vt, date(2027, 1, 5))
        self.assertEqual(st, OfferStatus.ACTIVE)

        slug_txt = _date_text_from_slug("/brosur/sok-haftanin-firsatlari-16-aralik-2026-05-ocak-2027")
        vf2, vt2, st2 = parse_turkish_date_range(slug_txt, today=date(2026, 12, 16))
        self.assertEqual((vf2, vt2, st2), (date(2026, 12, 16), date(2027, 1, 5), OfferStatus.ACTIVE))


class TestMatcherAndVision(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = load_config()
        self.tmp = tempfile.TemporaryDirectory()
        self.db = MarketDB(Path(self.tmp.name) / "test.db")

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def test_cash_vs_points_and_upcoming_verdicts(self) -> None:
        today = date(2026, 12, 14)
        offers = [
            finalize_offer(
                market="Migros",
                source="migros",
                product_name="Eti Browni Intense 50 g",
                brand="Eti",
                checkout_price=24.95,
                condition_text="2 Öde 1'i Money İade",
                today=today,
            ),
            finalize_offer(
                market="BİM",
                source="bim",
                product_name="Eti Browni Intense 50 g",
                brand="Eti",
                checkout_price=12.25,
                regular_price=24.50,
                condition_text="",
                today=today,
            ),
            finalize_offer(
                market="A101",
                source="a101",
                product_name="Eti Browni Intense 50 g",
                brand="Eti",
                checkout_price=24.50,
                condition_text="",
                today=today,
                is_snack_baseline=True,
            ),
            finalize_offer(
                market="ŞOK",
                source="sok",
                product_name="Haribo Altın Ayıcık 130 g",
                brand="Haribo",
                checkout_price=32.50,
                regular_price=65.00,
                date_text="16-22 Aralık 2026",
                today=today,
            ),
            finalize_offer(
                market="Tarım Kredi Koop",
                source="mf",
                product_name="Haribo Altın Ayıcık 130 g",
                brand="Haribo",
                checkout_price=65.00,
                today=today,
                is_snack_baseline=True,
            ),
        ]
        res = evaluate_offers(offers, self.cfg, db=self.db, today=today)
        mig_browni = [e for e in res["zayif"] if e.offer.market == "Migros"][0]
        self.assertEqual(mig_browni.tier, "ZAYIF")
        bim_browni = [e for e in res["extreme"] if e.offer.market == "BİM"][0]
        self.assertEqual(bim_browni.tier, "EXTREME")
        upcoming_haribo = res["upcoming"][0]
        self.assertTrue(upcoming_haribo.upcoming_verdict.startswith("BEKLE (EXTREME)"))

    def test_antep_pistachio_extreme_only_rule(self) -> None:
        today = date(2026, 12, 14)
        offers = [
            finalize_offer(
                market="Migros",
                source="migros",
                product_name="By İzzet Antep Fıstığı 200 G",
                brand="By İzzet",
                checkout_price=269.90,
                regular_price=399.95,
                condition_text="Money ile",
                today=today,
                extreme_only=True,
            ),
            finalize_offer(
                market="Migros",
                source="migros",
                product_name="Master Nut Antep Fıstığı 150 G",
                brand="Master Nut",
                checkout_price=250.00,
                regular_price=300.00,
                condition_text="Money ile",
                today=today,
                extreme_only=True,
            ),
        ]
        res = evaluate_offers(offers, self.cfg, db=self.db, today=today)
        self.assertEqual(len(res["extreme"]), 1)
        self.assertEqual(res["extreme"][0].offer.product_name, "By İzzet Antep Fıstığı 200 G")
        self.assertEqual(len(res["normal"]), 0)
        self.assertEqual(len(res["zayif"]), 0)

    def test_vision_no_key_and_cache_dedup(self) -> None:
        class DummyHttp:
            def __init__(self) -> None:
                self.downloads = 0

            def get_bytes(self, url: str) -> tuple[bytes, str]:
                self.downloads += 1
                return b"fake-webp-bytes", "image/webp"

        class DummyInteractions:
            def __init__(self) -> None:
                self.calls = 0
                self.last_kwargs = None

            def create(self, **kwargs):
                self.calls += 1
                self.last_kwargs = kwargs
                payload = {
                    "items": [
                        {
                            "product_name": "Haribo Altın Ayıcık 130 g",
                            "brand": "Haribo",
                            "gram_text": "130 g",
                            "regular_price": 65.0,
                            "campaign_price": 32.5,
                            "condition_text": "",
                        },
                        {
                            "product_name": "Ülker Dido 35 g",
                            "brand": "Ülker",
                            "gram_text": "35 g",
                            "regular_price": 29.5,
                            "campaign_price": 14.75,
                            "condition_text": "",
                        },
                    ]
                }
                return SimpleNamespace(output_text=json.dumps(payload))

        dummy_interactions = DummyInteractions()
        dummy_client = SimpleNamespace(interactions=dummy_interactions)
        http = DummyHttp()
        sf = SnackFilter(self.cfg)
        posters = [
            {
                "market": "ŞOK",
                "source": "indirimcipanda.com (Vision)",
                "poster_url": "https://cdn.example/poster1.webp",
                "date_text": "16-22 Aralık 2026",
                "valid_from": date(2026, 12, 16),
                "valid_to": date(2026, 12, 22),
                "url": "https://indirimcipanda.com/brosur/sok-16-22",
            }
        ]

        # 1. Without API key -> clean skip, 0 API calls
        with patch.dict(os.environ, {}, clear=True), patch("market_takip.vision._read_windows_user_env", return_value=None):
            ex = PosterVisionExtractor(self.cfg, self.db, sf, http)
            out1 = ex.process_pending(posters, today=date(2026, 12, 14), enable_vision=True)
            self.assertEqual(out1["skipped_no_key"], 1)
            self.assertEqual(out1["api_calls"], 0)

        # 2. With API key -> 1 call using gemini-4-hydrogen, filters out Ülker, keeps Haribo
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}, clear=False):
            ex = PosterVisionExtractor(self.cfg, self.db, sf, http, client_factory=lambda _k: dummy_client)
            out2 = ex.process_pending(posters, today=date(2026, 12, 14), enable_vision=True)
            self.assertEqual(out2["api_calls"], 1)
            self.assertEqual(dummy_interactions.last_kwargs["model"], self.cfg["gemini"]["model"])
            self.assertEqual(dummy_interactions.last_kwargs["timeout"], self.cfg["gemini"]["timeout_ms"] / 1000.0)
            self.assertEqual(dummy_interactions.last_kwargs["generation_config"], {"thinking_level": "minimal"})
            self.assertEqual(dummy_interactions.last_kwargs["response_format"]["mime_type"], "application/json")
            self.assertEqual(len(out2["offers"]), 1)
            self.assertEqual(out2["offers"][0].brand, "Haribo")
            self.assertEqual(out2["filtered_counts"].get("boycott_ulker_yildiz"), 1)

            # 3. Second run -> hits SQLite cache, 0 new API calls
            out3 = ex.process_pending(posters, today=date(2026, 12, 14), enable_vision=True)
            self.assertEqual(out3["cache_hits"], 1)
            self.assertEqual(out3["api_calls"], 0)
            self.assertEqual(len(out3["offers"]), 1)

    def test_extract_brochure_posters_scoped_and_ordered(self) -> None:
        html = """
        <img src="https://d32aaotujjatu1.cloudfront.net/brochures/tarim-kredi-kooperatif/10-12-16-12-2026-abc-order03.webp" />
        <img src="https://d32aaotujjatu1.cloudfront.net/brochures/tarim-kredi-kooperatif/10-12-16-12-2026-abc-order01.webp" />
        <img src="https://d32aaotujjatu1.cloudfront.net/brochures/tarim-kredi-kooperatif/10-12-16-12-2026-abc-order02.webp" />
        <!-- Sidebar different brochure & different brand -->
        <img src="https://d32aaotujjatu1.cloudfront.net/brochures/tarim-kredi-kooperatif/12-12-14-12-2026-def-order01.webp" />
        <img src="https://d32aaotujjatu1.cloudfront.net/brochures/sok/16-12-22-12-2026-xyz-order01.webp" />
        """
        urls = _extract_brochure_posters(html, "tarim-kredi-kooperatif", max_pages=8)
        self.assertEqual(
            [u.split("-")[-1] for u in urls],
            ["order01.webp", "order02.webp", "order03.webp"],
        )
        self.assertTrue(all("/tarim-kredi-kooperatif/10-12-16-12-2026-abc-" in u for u in urls))

    def test_vision_interleaves_markets_fairly(self) -> None:
        class DummyHttp:
            def get_bytes(self, url: str) -> tuple[bytes, str]:
                return url.encode("utf-8"), "image/webp"

        processed_markets: list[str] = []

        class DummyInteractions:
            def create(self, **kwargs):
                return SimpleNamespace(output_text='{"items": []}')

        dummy_client = SimpleNamespace(interactions=DummyInteractions())
        sf = SnackFilter(self.cfg)
        cfg_copy = {**self.cfg, "gemini": {**self.cfg["gemini"], "max_posters_per_run": 3, "batch_size": 1}}
        posters = [
            {"market": "A101", "poster_url": "https://cdn/a1.webp", "date_text": "12-18 Aralık"},
            {"market": "A101", "poster_url": "https://cdn/a2.webp", "date_text": "12-18 Aralık"},
            {"market": "ŞOK", "poster_url": "https://cdn/s1.webp", "date_text": "16-22 Aralık"},
            {"market": "ŞOK", "poster_url": "https://cdn/s2.webp", "date_text": "16-22 Aralık"},
            {"market": "Tarım Kredi Koop", "poster_url": "https://cdn/tk1.webp", "date_text": "10-16 Aralık"},
            {"market": "Tarım Kredi Koop", "poster_url": "https://cdn/tk2.webp", "date_text": "10-16 Aralık"},
        ]
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}, clear=False):
            ex = PosterVisionExtractor(cfg_copy, self.db, sf, DummyHttp(), client_factory=lambda _k: dummy_client)
            out = ex.process_pending(posters, today=date(2026, 12, 14), enable_vision=True)
            self.assertEqual(out["api_calls"], 3)
            for m in ("Tarım Kredi Koop", "ŞOK", "A101"):
                self.assertEqual(out["per_market"][m]["posters_read"], 1, f"Expected 1 poster read for {m}")
                processed_markets.append(m)
            self.assertEqual(len(processed_markets), 3)

    def test_vision_parallel_workers(self) -> None:
        class DummyHttp:
            def get_bytes(self, url: str) -> tuple[bytes, str]:
                return url.encode("utf-8"), "image/webp"

        class DummyInteractions:
            def create(self, **kwargs):
                time.sleep(0.25)
                return SimpleNamespace(output_text='{"items": []}')

        sf = SnackFilter(self.cfg)
        cfg_copy = {**self.cfg, "gemini": {**self.cfg["gemini"], "max_posters_per_run": 6, "max_workers": 6, "batch_size": 1}}
        posters = [
            {"market": "ŞOK", "poster_url": f"https://cdn/p{i}.webp", "date_text": "16-22 Aralık"}
            for i in range(6)
        ]
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}, clear=False):
            ex = PosterVisionExtractor(
                cfg_copy,
                self.db,
                sf,
                DummyHttp(),
                client_factory=lambda _k: SimpleNamespace(interactions=DummyInteractions()),
            )
            t0 = time.monotonic()
            out = ex.process_pending(posters, today=date(2026, 12, 16), enable_vision=True)
            elapsed = time.monotonic() - t0
            self.assertEqual(out["api_calls"], 6)
            self.assertEqual(out["errors"], 0)
            self.assertLess(elapsed, 1.0, f"Expected parallel execution < 1.0s, got {elapsed:.2f}s")

    def test_yunus_campaigns_and_targeted_search(self) -> None:
        self.assertEqual(_condition_from_campaign_slug("/magnum-mini-345-ml-cesitlerinde-3-al-2-ode-c-1265"), "3 Al 2 Öde")
        self.assertEqual(_condition_from_campaign_slug("/x-2-al-1-ode-c-12"), "2 Al 1 Öde")
        self.assertEqual(_condition_from_campaign_slug("/y-1-alana-1-bedava-c-13"), "1 Alana 1 Bedava")

        self.assertEqual(build_yunus_query("Snickers", "Snickers Bar Çikolata 3x50 G"), "snickers")
        self.assertEqual(build_yunus_query("Haribo", "Haribo Chamallows Damla 200 g"), "haribo chamallows")

        empty_page = "<html><body></body></html>"
        campaigns_html = """
        <html><body>
            <a href="/filiz-makarna-500gr-cesitlerinde-3-al-2-ode-c-1269">Filiz</a>
            <a href="/ulker-napoliten-cikolata-cesitlerinde-3-al-2-ode-c-1267">Ulker</a>
            <a href="/magnum-mini-345-ml-cesitlerinde-3-al-2-ode-c-1265">Magnum Mini</a>
        </body></html>
        """
        magnum_html = """
        <html><body>
            <div class="item product-cart-wrap">
                <div class="product-img"><a href="/magnum-mini-345-ml-p-1"></a></div>
                <div class="product-content-wrap"><a href="/magnum-mini-345-ml-p-1">MAGNUM MINI CLS 345 ML.</a></div>
                <div class="product-price"><span>269.00 ₺</span></div>
            </div>
        </body></html>
        """
        snickers_search_html = """
        <html><body>
            <div class="item product-cart-wrap">
                <div class="product-img"><a href="/snickers-50-gr-p-2"></a></div>
                <div class="product-content-wrap"><a href="/snickers-50-gr-p-2">SNICKERS 50 GR.</a></div>
                <div class="product-price"><span>32.50 ₺</span></div>
            </div>
        </body></html>
        """

        class DummyYunusHttp:
            def __init__(self) -> None:
                self.fetched: list[str] = []
                self.posts: list[tuple[str, dict]] = []

            def get_text(self, url: str) -> str:
                self.fetched.append(url)
                if url.endswith("/campaigns"):
                    return campaigns_html
                if url.endswith("-c-1265"):
                    return magnum_html
                return empty_page

            def post_form(self, url: str, data: dict, headers=None) -> str:
                self.posts.append((url, data))
                return snickers_search_html

        http = DummyYunusHttp()
        sf = SnackFilter(self.cfg)
        res = run_yunus(self.cfg, http, sf, today=date(2026, 12, 16))
        self.assertEqual(res.status, "OK")
        self.assertFalse(any("ulker-napoliten" in u or "filiz-makarna" in u for u in http.fetched))
        self.assertTrue(any(u.endswith("-c-1265") for u in http.fetched))
        self.assertEqual(len(res.offers), 1)
        self.assertEqual(res.offers[0].condition_type, ConditionType.MULTI_BUY)
        self.assertAlmostEqual(res.offers[0].effective_unit_price, 179.33, places=2)

        extra, checked = search_yunus_for_queries(["snickers"], http, sf, today=date(2026, 12, 16))
        self.assertEqual(http.posts, [("https://www.yunusonline.com/search-query", {"query": "snickers"})])
        self.assertEqual(checked, [("snickers", 1)])
        self.assertEqual(len(extra), 1)
        self.assertEqual(extra[0].product_name, "SNICKERS 50 GR.")

        class FailingYunusHttp:
            def __init__(self) -> None:
                self.calls = 0

            def post_form(self, url: str, data: dict, headers=None) -> str:
                self.calls += 1
                raise RuntimeError("timed out")

        fail_http = FailingYunusHttp()
        ex_fail, chk_fail = search_yunus_for_queries(["q1", "q2", "q3", "q4", "q5"], fail_http, sf)
        self.assertEqual(fail_http.calls, 2)
        self.assertEqual(ex_fail, [])
        self.assertEqual(chk_fail, [])

    def test_distinctive_one_token_match_and_akakce_verifier(self) -> None:
        self.assertEqual(build_yunus_query("Lay's", "Lay's Klasik Mega Boy 193 g"), "lays")
        self.assertEqual(build_yunus_query("By İzzet", "By İzzet Antep Fıstığı 200 G"), "by izzet antep")

        ak_html = """
        <html><body>
            <ul class="pl_v9">
                <li>
                    <a href="/cikolata/en-ucuz-snickers-50-gr-fiyati,5103996.html">
                        <h3>Snickers Sütlü Çikolata 50 gr</h3>
                    </a>
                    <span class="pt_v9">44 , 50 TL +7 FİYAT</span>
                </li>
                <li>
                    <a href="/cikolata/en-ucuz-snickers-24-lu-fiyati,999.html">
                        <h3>Snickers Yer Fıstıklı Çikolata 50 G x24</h3>
                    </a>
                    <span class="pt_v9">1.078 , 80 TL</span>
                </li>
                <li>
                    <a href="/biskuvi/alakasiz.html">
                        <h3>Alakasız Başka Ürün 100 g</h3>
                    </a>
                    <span class="pt_v9">19 , 90 TL</span>
                </li>
            </ul>
        </body></html>
        """

        class DummyAkakceHttp:
            def get_text(self, url: str) -> str:
                return ak_html

        sf = SnackFilter(self.cfg)
        ak_offers, checked = search_akakce_for_queries(["snickers"], DummyAkakceHttp(), sf, today=date(2026, 12, 16))
        self.assertEqual(checked, [("snickers", 1)])
        self.assertEqual(len(ak_offers), 1)
        self.assertEqual(ak_offers[0].market, "Akakçe (Web)")
        self.assertEqual(ak_offers[0].effective_unit_price, 44.50)

        mig_snickers = finalize_offer(
            market="Migros",
            source="migros.com.tr",
            product_name="Snickers Bar Çikolata 3x50 G",
            brand="Snickers",
            checkout_price=50.00,
            regular_price=109.90,
            condition_text="50 TL SEPETTE",
            today=date(2026, 12, 16),
        )
        yn_snickers = finalize_offer(
            market="Yunus Online",
            source="yunusonline.com (arama)",
            product_name="SNICKERS 50 GR.",
            brand="Snickers",
            checkout_price=49.90,
            today=date(2026, 12, 16),
            is_snack_baseline=True,
        )
        res = evaluate_offers([mig_snickers, yn_snickers, *ak_offers], self.cfg, db=self.db, today=date(2026, 12, 16))
        self.assertEqual(len(res["extreme"]), 1)
        ev = res["extreme"][0]
        self.assertEqual(ev.offer.market, "Migros")
        self.assertEqual(ev.cheapest_rival_market, "Akakçe (Web)")
        self.assertLess(ev.diff_pct, -60.0)
        self.assertFalse(any(e.offer.market == "Akakçe (Web)" for e in res["extreme"] + res["normal"]))
        self.assertFalse(_is_wholesale_box("snickers 3x50 g", ""))
        self.assertTrue(_is_wholesale_box("snickers 50 g x24", ""))

    def test_web_exporter_notifier_and_deploy_collector(self) -> None:
        from scripts.deploy_github import collect_project_files

        today = date(2026, 12, 16)
        o_ext = finalize_offer(
            market="Migros",
            source="migros.com.tr",
            product_name="Snickers Bar Çikolata 3x50 G",
            brand="Snickers",
            checkout_price=50.0,
            regular_price=109.90,
            condition_text="50 TL SEPETTE",
            today=today,
        )
        evaluated = evaluate_offers([o_ext], self.cfg, db=self.db, today=today)
        run_res = [MarketRunResult(market="Migros", source="migros.com.tr", status="OK", raw_count=1, kept_count=1, duration_sec=2.5)]
        out_json = Path(self.tmp.name) / "docs" / "data.json"
        payload = export_web_data(run_res, evaluated, {"cache_hits": 1, "api_calls": 0, "errors": 0}, self.cfg, out_json)
        self.assertTrue(out_json.exists())
        parsed = json.loads(out_json.read_text(encoding="utf-8"))
        self.assertEqual(parsed["counts"]["extreme"], 1)
        self.assertEqual(parsed["vision"]["last_error"], "")
        payload2 = export_web_data(run_res, evaluated, {"cache_hits": 0, "api_calls": 1, "errors": 1, "last_error": "e" * 250}, self.cfg, out_json)
        self.assertEqual(len(payload2["vision"]["last_error"]), 200)
        self.assertEqual(parsed["deals"]["extreme"][0]["product_name"], "Snickers Bar Çikolata 3x50 G")
        self.assertIn("market", parsed["markets"][0])
        self.assertNotIn("GEMINI_API_KEY", out_json.read_text(encoding="utf-8"))
        self.assertEqual(payload["location"], "Çankırı Merkez")

        class DummyPostClient:
            def __init__(self) -> None:
                self.calls: list[tuple[str, dict]] = []

            def post(self, url: str, json: dict, timeout: float = 10.0):
                self.calls.append((url, json))
                return SimpleNamespace(status_code=200)

        dummy_http = SimpleNamespace(_client=DummyPostClient())
        with patch.dict(os.environ, {}, clear=True):
            skip_res = send_extreme_notifications(evaluated, self.db, dummy_http)
            self.assertEqual(skip_res["skipped"], "no_config")

        with patch.dict(os.environ, {"NTFY_TOPIC": "test-topic-xyz", "PUBLIC_APP_URL": "https://u.github.io/market-takip/"}, clear=False):
            r1 = send_extreme_notifications(evaluated, self.db, dummy_http)
            self.assertEqual(r1["sent"], 1)
            self.assertEqual(dummy_http._client.calls[0][1]["topic"], "test-topic-xyz")
            # Duplicate should not re-send
            r2 = send_extreme_notifications(evaluated, self.db, dummy_http)
            self.assertEqual(r2["sent"], 0)
            self.assertEqual(r2["skipped"], "no_new_deals")
            # >=5% further price drop triggers a re-alert
            evaluated["extreme"][0].offer.effective_unit_price = 45.0
            r3 = send_extreme_notifications(evaluated, self.db, dummy_http)
            self.assertEqual(r3["sent"], 1)

        proj_root = Path(self.cfg["_project_root"])
        collected_paths = {p for p, _ in collect_project_files(proj_root)}
        self.assertIn("docs/index.html", collected_paths)
        self.assertIn(".github/workflows/scan.yml", collected_paths)
        self.assertIn(".github/workflows/build-apk.yml", collected_paths)
        self.assertFalse(any(p.startswith(".venv/") or p.endswith(".db") or p.endswith(".pyc") for p in collected_paths))

    def test_vision_native_batch_and_failover(self) -> None:
        class DummyHttp:
            def get_bytes(self, url: str) -> tuple[bytes, str]:
                return url.encode("utf-8"), "image/webp"

        sf = SnackFilter(self.cfg)
        cfg_batch = {
            **self.cfg,
            "gemini": {
                "model": "m-primary",
                "fallback_models": ["m-backup"],
                "max_posters_per_run": 20,
                "batch_size": 4,
                "max_workers": 2,
            },
        }
        posters = [
            {"market": "ŞOK", "poster_url": f"https://cdn/b{i}.webp", "date_text": "16-22 Aralık"}
            for i in range(10)
        ]

        class DummyBatchInteractions:
            def __init__(self) -> None:
                self.models_seen: list[str] = []

            def create(self, **kwargs):
                self.models_seen.append(kwargs["model"])
                img_count = sum(1 for x in kwargs["input"] if x.get("type") == "image")
                pages = []
                for idx in range(img_count):
                    items = (
                        [{"product_name": f"Haribo Batch {img_count}", "brand": "Haribo", "gram_text": "130 g", "campaign_price": 32.5}]
                        if idx == 0
                        else []
                    )
                    pages.append({"page_index": idx, "items": items})
                return SimpleNamespace(output_text=json.dumps({"pages": pages}))

        dummy_int = DummyBatchInteractions()
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}, clear=False):
            ex = PosterVisionExtractor(cfg_batch, self.db, sf, DummyHttp(), client_factory=lambda _k: SimpleNamespace(interactions=dummy_int))
            out1 = ex.process_pending(posters, today=date(2026, 12, 16), enable_vision=True)
            self.assertEqual(out1["api_calls"], 3)
            self.assertEqual(out1["errors"], 0)
            self.assertEqual(len(out1["offers"]), 3)
            self.assertEqual(out1["per_market"]["ŞOK"]["posters_read"], 10)

            out2 = ex.process_pending(posters, today=date(2026, 12, 16), enable_vision=True)
            self.assertEqual(out2["api_calls"], 0)
            self.assertEqual(out2["cache_hits"], 10)

        # Failover + split recovery test on a fresh DB
        with tempfile.TemporaryDirectory() as tmp2:
            db2 = MarketDB(Path(tmp2) / "t2.db")
            try:
                class FailoverInteractions:
                    def __init__(self) -> None:
                        self.calls = 0

                    def create(self, **kwargs):
                        self.calls += 1
                        if kwargs["model"] == "m-primary":
                            raise RuntimeError("503 service_unavailable high demand")
                        img_count = sum(1 for x in kwargs["input"] if x.get("type") == "image")
                        if img_count > 1:
                            return SimpleNamespace(output_text="not-json-at-all")
                        return SimpleNamespace(output_text='{"items": []}')

                with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}, clear=False), patch("market_takip.vision.time.sleep", return_value=None):
                    ex2 = PosterVisionExtractor(
                        {**cfg_batch, "gemini": {**cfg_batch["gemini"], "batch_size": 2, "max_workers": 1}},
                        db2,
                        sf,
                        DummyHttp(),
                        client_factory=lambda _k: SimpleNamespace(interactions=FailoverInteractions()),
                    )
                    out_fo = ex2.process_pending(posters[:2], today=date(2026, 12, 16), enable_vision=True)
                    self.assertEqual(out_fo["errors"], 0)
                    self.assertEqual(out_fo["per_market"]["ŞOK"]["posters_read"], 2)
            finally:
                db2.close()

    def test_vision_retry_rounds_and_split_on_exhausted_retryable(self) -> None:
        class DummyHttp:
            def get_bytes(self, url: str) -> tuple[bytes, str]:
                return url.encode("utf-8"), "image/webp"

        sf = SnackFilter(self.cfg)
        posters = [
            {"market": "ŞOK", "poster_url": f"https://cdn/r{i}.webp", "date_text": "16-22 Aralık"}
            for i in range(2)
        ]

        # Case A: retry_rounds=2 recovers after httpx.ReadTimeout("") and 503 high demand
        with tempfile.TemporaryDirectory() as tmp_a:
            db_a = MarketDB(Path(tmp_a) / "a.db")
            try:
                cfg_a = {
                    **self.cfg,
                    "gemini": {
                        "model": "gemini-3.1-flash-lite",
                        "fallback_models": ["gemini-3.5-flash-lite"],
                        "max_posters_per_run": 10,
                        "batch_size": 2,
                        "max_workers": 1,
                        "timeout_ms": 25000,
                        "retry_rounds": 2,
                    },
                }

                class RetryRoundsInteractions:
                    def __init__(self) -> None:
                        self.calls = 0
                        self.kwargs_seen: list[dict] = []

                    def create(self, **kwargs):
                        self.calls += 1
                        self.kwargs_seen.append(kwargs)
                        if self.calls == 1:
                            raise httpx.ReadTimeout("")
                        if self.calls == 2:
                            raise RuntimeError("503 high demand")
                        return SimpleNamespace(
                            output_text=json.dumps(
                                {
                                    "pages": [
                                        {
                                            "page_index": 0,
                                            "items": [
                                                {
                                                    "product_name": "Haribo Altın Ayıcık 130 g",
                                                    "brand": "Haribo",
                                                    "gram_text": "130 g",
                                                    "campaign_price": 32.5,
                                                }
                                            ],
                                        },
                                        {"page_index": 1, "items": []},
                                    ]
                                }
                            )
                        )

                dummy_a = RetryRoundsInteractions()
                with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}, clear=False), patch(
                    "market_takip.vision.time.sleep", return_value=None
                ):
                    ex_a = PosterVisionExtractor(
                        cfg_a, db_a, sf, DummyHttp(), client_factory=lambda _k: SimpleNamespace(interactions=dummy_a)
                    )
                    out_a = ex_a.process_pending(posters, today=date(2026, 12, 16), enable_vision=True)
                    self.assertEqual(out_a["errors"], 0)
                    self.assertEqual(out_a["api_calls"], 1)
                    self.assertEqual(out_a["per_market"]["ŞOK"]["posters_read"], 2)
                    self.assertEqual(dummy_a.calls, 3)
                    self.assertEqual(dummy_a.kwargs_seen[-1]["generation_config"], {"thinking_level": "minimal"})
                    self.assertEqual(dummy_a.kwargs_seen[-1]["timeout"], 25.0)
            finally:
                db_a.close()

        # Case B: retry_rounds=1 exhausts retryable 503 on 2-image batch -> splits into 1-image calls
        with tempfile.TemporaryDirectory() as tmp_b:
            db_b = MarketDB(Path(tmp_b) / "b.db")
            try:
                cfg_b = {
                    **self.cfg,
                    "gemini": {
                        "model": "m-primary",
                        "fallback_models": [],
                        "max_posters_per_run": 10,
                        "batch_size": 2,
                        "max_workers": 1,
                        "timeout_ms": 25000,
                        "retry_rounds": 1,
                    },
                }

                class SplitRetryableInteractions:
                    def __init__(self) -> None:
                        self.kwargs_seen: list[dict] = []

                    def create(self, **kwargs):
                        self.kwargs_seen.append(kwargs)
                        img_count = sum(1 for x in kwargs["input"] if x.get("type") == "image")
                        if img_count > 1:
                            raise RuntimeError("503 high demand")
                        return SimpleNamespace(output_text='{"items": []}')

                dummy_b = SplitRetryableInteractions()
                with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}, clear=False), patch(
                    "market_takip.vision.time.sleep", return_value=None
                ):
                    ex_b = PosterVisionExtractor(
                        cfg_b, db_b, sf, DummyHttp(), client_factory=lambda _k: SimpleNamespace(interactions=dummy_b)
                    )
                    out_b = ex_b.process_pending(posters, today=date(2026, 12, 16), enable_vision=True)
                    self.assertEqual(out_b["errors"], 0)
                    self.assertEqual(out_b["api_calls"], 2)
                    self.assertEqual(out_b["per_market"]["ŞOK"]["posters_read"], 2)
                    self.assertTrue(all("generation_config" not in kw for kw in dummy_b.kwargs_seen))
            finally:
                db_b.close()

    def test_brochure_priority_and_canon_market(self) -> None:
        links = [
            "/brosur/a-101-facebook-paylasimi-16-18-aralik-2026",
            "/brosur/a-101-instagram-postu-16-22-aralik-2026",
            "/brosur/a-101-haftanin-yildizlari-12-18-aralik-2026",
            "/brosur/a-101-aldin-aldin-17-23-aralik-2026",
        ]
        ordered = sorted(links, key=_brochure_priority)
        self.assertEqual(
            ordered,
            [
                "/brosur/a-101-haftanin-yildizlari-12-18-aralik-2026",
                "/brosur/a-101-aldin-aldin-17-23-aralik-2026",
                "/brosur/a-101-facebook-paylasimi-16-18-aralik-2026",
                "/brosur/a-101-instagram-postu-16-22-aralik-2026",
            ],
        )
        self.assertEqual(_canon_market("tarim_kredi"), "Tarım Kredi Koop")
        self.assertEqual(_canon_market("tarım_kredi"), "Tarım Kredi Koop")

    def test_yunus_panda_brand_and_yunus_snapshot_sync(self) -> None:
        from scripts.sync_yunus import extract_queries_from_web_data, push_snapshot_to_github

        self.assertIn(("Yunus Online", "yunus-market"), PANDA_BRANDS)
        self.assertFalse(any("getir" in slug for _, slug in PANDA_BRANDS))

        today = date(2026, 12, 18)
        o_active = finalize_offer(
            market="Yunus Online",
            source="yunusonline.com",
            product_name="Haribo Altın Ayıcık 130 g",
            brand="Haribo",
            checkout_price=49.90,
            today=today,
            is_snack_baseline=True,
        )
        o_cheaper_dup = finalize_offer(
            market="Yunus Online",
            source="yunusonline.com (arama)",
            product_name="Haribo Altın Ayıcık 130 g",
            brand="Haribo",
            checkout_price=39.90,
            today=today,
        )
        o_expired = finalize_offer(
            market="Yunus Online",
            source="yunusonline.com (kampanya)",
            product_name="Snickers 50 g",
            brand="Snickers",
            checkout_price=19.90,
            date_text="10-15 Aralık 2026",
            today=today,
        )
        run_res = MarketRunResult(
            market="Yunus Online",
            source="yunusonline.com",
            status="OK",
            offers=[o_active, o_expired],
            raw_count=10,
            kept_count=2,
            note="8 kategori tarandı",
        )
        snap_path = Path(self.tmp.name) / "yunus_snapshot.json"
        save_yunus_snapshot(
            snap_path,
            run_res,
            extra_offers=[o_cheaper_dup],
            verified_queries=[("haribo", 1)],
        )
        loaded = load_yunus_snapshot(snap_path, max_age_hours=30, today=today)
        self.assertIsNotNone(loaded)
        loaded_res, loaded_qs = loaded  # type: ignore[misc]
        self.assertEqual(loaded_res.source, "yunusonline.com (TR snapshot)")
        self.assertEqual(len(loaded_res.offers), 1)
        self.assertAlmostEqual(loaded_res.offers[0].checkout_price, 39.90, places=2)
        self.assertEqual(loaded_qs, [("haribo", 1)])

        # Stale snapshot (> 30h) is rejected
        stale_payload = json.loads(snap_path.read_text(encoding="utf-8"))
        stale_payload["generated_at_utc"] = (datetime.now(timezone.utc) - timedelta(hours=35)).isoformat(timespec="seconds")
        snap_path.write_text(json.dumps(stale_payload), encoding="utf-8")
        self.assertIsNone(load_yunus_snapshot(snap_path, max_age_hours=30, today=today))

        # extract_queries_from_web_data skips Yunus Online and deduplicates
        web_data = {
            "deals": {
                "extreme": [
                    {"market": "Yunus Online", "brand": "Snickers", "product_name": "Snickers 50 g"},
                    {"market": "Migros", "brand": "Haribo", "product_name": "Haribo Altın Ayıcık 130 g"},
                    {"market": "BİM", "brand": "Haribo", "product_name": "Haribo Altın Ayıcık 160 g"},
                ],
                "normal": [
                    {"market": "ŞOK", "brand": "Milka", "product_name": "Milka Çilekli 300 g"},
                ],
                "upcoming": [],
            }
        }
        self.assertEqual(extract_queries_from_web_data(web_data, max_queries=10), ["haribo altin", "milka cilekli"])

        # push_snapshot_to_github handles 409 Conflict retry once
        class DummyGitHubClient:
            def __init__(self) -> None:
                self.shas = ["sha-old", "sha-new"]
                self.put_calls = 0
                self.post_calls = 0

            def get(self, url: str):
                sha_val = self.shas[min(self.put_calls, len(self.shas) - 1)]
                return SimpleNamespace(status_code=200, json=lambda s=sha_val: {"sha": s})

            def put(self, url: str, json: dict):
                self.put_calls += 1
                if self.put_calls == 1:
                    return SimpleNamespace(status_code=409, json=lambda: {})
                self.last_put_json = json
                return SimpleNamespace(status_code=200, json=lambda: {"commit": {"sha": "abc12345"}})

            def post(self, url: str, json: dict):
                self.post_calls += 1
                return SimpleNamespace(status_code=204)

        gh_dummy = DummyGitHubClient()
        push_res = push_snapshot_to_github(
            repo="gototheskinny/market-takip",
            branch="main",
            token="dummy",
            snapshot_bytes=b'{"version":1}',
            trigger_scan=True,
            http_client_override=gh_dummy,
        )
        self.assertEqual(gh_dummy.put_calls, 2)
        self.assertEqual(gh_dummy.last_put_json["sha"], "sha-new")
        self.assertEqual(push_res["commit_sha"], "abc12345")
        self.assertTrue(push_res["scan_triggered"])

    def test_pure_python_yaml_fallback_matches_pyyaml_exactly(self) -> None:
        import yaml

        cfg_text = (Path(self.cfg["_project_root"]) / "config.yaml").read_text(encoding="utf-8")
        self.assertEqual(_parse_simple_yaml(cfg_text), yaml.safe_load(cfg_text))

    def test_ssl_fallback_bundle_and_deploy_inclusion(self) -> None:
        import ssl
        from market_takip.connectors.base import _build_fallback_ssl_context
        from scripts.deploy_github import collect_project_files

        proj_root = Path(self.cfg["_project_root"])
        cert_path = proj_root / "market_takip" / "certs" / "sectigo_r36.pem"
        self.assertTrue(cert_path.exists())
        collected_paths = {p for p, _ in collect_project_files(proj_root)}
        self.assertIn("market_takip/certs/sectigo_r36.pem", collected_paths)

        ctx = _build_fallback_ssl_context()
        self.assertIsInstance(ctx, ssl.SSLContext)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)


if __name__ == "__main__":
    unittest.main()
