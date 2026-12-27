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
from market_takip.connectors.akakce import (
    _extract_akakce_history_table,
    _is_wholesale_box,
    search_akakce_for_queries,
)
from market_takip.connectors.base import BlockedError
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
from market_takip.filters import SnackFilter, load_user_blocklist
from market_takip.matcher import evaluate_offers
from market_takip.models import ConditionType, GetirCampaign, MarketRunResult, OfferStatus
from market_takip.normalizer import (
    extract_pack_count,
    finalize_offer,
    is_combo_bundle,
    parse_condition,
    parse_turkish_date_range,
    parse_weight,
    sanitize_public_address,
)
from market_takip.notifier import send_extreme_notifications
from market_takip.reporter import generate_markdown_report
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
            ("Milka Çikolata Rüyası 100 g", "Milka", "ok"),
            ("Milka Rüyası Çikolata 100 Gr", "Milka", "ok"),
            ("Şölen Nutymax Antep Fıstıklı 44 g", "Şölen", "ok"),
            ("Kahve Dünyası Tambol Bol Sütlü Çikolata 100 g", "Kahve Dünyası", "ok"),
            ("Kahve Dünyası Bonte Bisküvili Draje 160 g", "Kahve Dünyası", "ok"),
            ("Antep Fıstıklı Çikolata Draje 100 g", "Kahve Dünyası", "ok"),
            ("Fındıklı Sütlü Çikolata Draje 100 g", "Patiswiss", "ok"),
            ("By İzzet Antep Fıstığı 200 G", "By İzzet", "ok_extreme_only"),
            ("Master Nut Kabuklu Antep Fıstığı 70 G", "Master Nut", "ok_extreme_only"),
            ("Osmanoğlu Damak Tadı Fıstıklı Soğuk Baklava 400 g", "Osmanoğlu", "ok"),
            ("Lay's Yoğurt ve Mevsim Yeşillikli Patates Cipsi 125 g", "Lay's", "ok"),
            # Stick / cone / mini-pack ice creams MUST be kept
            ("Magnum Classic Dondurma 100 ml", "Magnum", "ok"),
            ("Magnum Mini 6'lı 337.5 ml", "Magnum", "ok"),
            ("Algida Cornetto Classico 2 Kaymak 2 Çilek 490 Ml", "Algida", "ok"),
            ("Eti Alaska Frigo 60 ml", "Eti", "ok"),
            ("Algida Nogger Sandwich 145 ml", "Algida", "ok"),
            ("Algida Max Buz Parmak 10 x 50 ml", "Algida", "ok"),
            ("Artmac Mini Kornet 150 g", "Artmac", "ok"),
            ("Algida Viennetta Stick 100 ml", "Algida", "ok"),
            # Word-boundary & non-ice-cream safety checks
            ("Kent Tofita Çilek 47 g", "Kent", "ok"),
            ("Haribo Chamallows Kutu 450 G", "Haribo", "ok"),
            ("Bebeto Dondurma Yumuşak Şeker 1 Kg", "Bebeto", "ok"),
        ]
        for name, brand, exp_reason in kept:
            keep, reason = self.f.evaluate(name, brand, require_snack_keyword=True)
            self.assertTrue(keep, f"Should keep {name} (got reason={reason})")
            self.assertEqual(reason, exp_reason)

    def test_new_strict_filter_rules(self) -> None:
        cases = [
            # Cereals, meyveli gevrek, Nesfit, granola, müsli, fit/diet/protein
            ("Nesfit Kırmızı Meyveli Gevrek 200 G", "Nesfit", "excluded_category"),
            ("Kellogg's Special K Sade 400 g", "Kellogg's", "excluded_category"),
            ("Kellogg's Coco Pops Çikolatalı Mısır Gevreği 700 Gr", "Kellogg's", "excluded_category"),
            ("Meyveli Müsli 350 g", "", "excluded_category"),
            ("Çikolatalı Granola 300 g", "", "excluded_category"),
            ("Kahvaltılık Meyveli Gevrek 400 g", "", "excluded_category"),
            ("Eti Lifalif Yulaf Ezmesi 500 g", "Eti", "excluded_category"),
            ("Eti Form Kepekli Bisküvi 45 g", "Eti", "excluded_category"),
            ("Diyet Çikolata 80 g", "", "excluded_category"),
            ("Şekersiz Sütlü Çikolata 80 g", "", "excluded_category"),
            ("Şeker İlavesiz Gofret 40 g", "", "excluded_category"),
            ("Light Çikolata 60 g", "", "excluded_category"),
            ("Yüksek Proteinli Çikolatalı Pankek 200 g", "", "excluded_category"),
            ("Aly Nachos Cips Glutensiz 425 G", "Aly", "excluded_category"),
            ("Migros Ekstra Kinoa Patlaklı Bitter Çikolata 40 Gr", "Migros", "excluded_category"),
            ("Chia Tohumlu Çikolata 60 g", "", "excluded_category"),
            ("Karabuğday Cipsi 50 g", "", "excluded_category"),
            ("Fit Kakaolu Gofret 40 g", "", "excluded_category"),
            # Dr. Oetker
            ("Dr. Oetker Creme Ole Muzlu 99 Gr", "Dr. Oetker", "excluded_brand"),
            ("Dr Oetker Sade Kek Karışımı 450 g", "Dr Oetker", "excluded_brand"),
            ("Oetker Pancake 134 g", "", "excluded_brand"),
            # Milka: ONLY Çikolata Rüyası allowed
            ("Milka Çilekli Çikolata 300 g", "Milka", "excluded_milka_variant"),
            ("Milka Bonbon Oreo 86 g", "Milka", "excluded_milka_variant"),
            ("Milka Lu Bisküvili Çikolata 87 g", "Milka", "excluded_milka_variant"),
            ("Milka Milkinis Sütlü Krema Dolgulu Çikolata 87.5 Gr", "Milka", "excluded_milka_variant"),
            ("Milka Lotus Biscoff Tablet Çikolata 90 g", "Milka", "excluded_milka_variant"),
            ("Milka Beyaz Çikolata 80 Gr", "Milka", "excluded_milka_variant"),
            ("Milka Snowballs 112 g", "Milka", "excluded_milka_variant"),
            ("Milka Kakaolu Fındık Kreması 350 g", "Milka", "excluded_milka_variant"),
            ("Algida Milka Stick Dondurma 82 Ml", "Algida", "excluded_milka_variant"),
            ("Milka Çikolata Rüyası Dondurma 100 ml", "Milka", "excluded_milka_variant"),
            # Large tub / container / family ice creams
            ("Carte d'Or Classic 850 ml", "Carte d'Or", "excluded_tub_ice_cream"),
            ("Carte d'Or Selection 750 ml", "Algida", "excluded_tub_ice_cream"),
            ("Algida Maraş Usulü Sade 500 ml", "Algida", "excluded_tub_ice_cream"),
            ("Algida Maraş Usulü 2 x 500 ml", "Algida", "excluded_tub_ice_cream"),
            ("Algida Keyif Kakao Vanilya Çilek 1400 ml", "Algida", "excluded_tub_ice_cream"),
            ("Golf Maraşım Sade 500 ml", "Golf", "excluded_tub_ice_cream"),
            ("Golf Royal Gurme 850 ml", "Golf", "excluded_tub_ice_cream"),
            ("Algida Viennetta Çikolata Vanilya 800 ml", "Algida", "excluded_tub_ice_cream"),
            ("Migros Vanilyalı Dondurma 500 ml", "Migros", "excluded_tub_ice_cream"),
            ("Dost Dondurma Aile Boyu 1 L", "Dost", "excluded_tub_ice_cream"),
            ("Magnum Pint Classic 440 ml", "Magnum", "excluded_tub_ice_cream"),
            ("Kutu Dondurma Çikolatalı 450 g", "", "excluded_tub_ice_cream"),
            # Marmarabirlik & breakfast / pantry leaks
            ("Marmarabirlik Gold Mega 1260 g", "Marmarabirlik", "not_snack"),
            ("Marmara Birlik Kuru Sele Siyah Zeytin 400 g", "Marmara Birlik", "not_snack"),
            ("Üstad Fındık Parçacıklı Süt Reçeli 270 g", "Üstad", "not_snack"),
            ("Koska Tahin Helvası 500 g", "Koska", "not_snack"),
            ("Tamek Çilek Reçeli 380 g", "Tamek", "not_snack"),
            ("Penguen Vişne Reçeli 380 g", "Penguen", "not_snack"),
            ("Serel Fıstıklı Helva 500 g", "Serel", "not_snack"),
            ("Uzungil Fıstıklı Lokum 750 g", "Uzungil", "not_snack"),
            ("İzmit Pişmaniye 250 g", "", "not_snack"),
            ("Taşkale Dondurma Külahı 10'lu 36 g", "Taşkale", "not_snack"),
        ]
        for name, brand, exp_reason in cases:
            keep, reason = self.f.evaluate(name, brand)
            self.assertFalse(keep, f"Should reject {name} (got keep={keep}, reason={reason})")
            self.assertEqual(reason, exp_reason, f"Wrong reason for {name}")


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
        self.assertEqual(len(res["yetersiz"]), 0)
        self.assertEqual(len(res["zayif"]), 0)
        self.assertEqual(len(res["featured"]), 1)
        self.assertTrue(res["featured"][0].is_featured)

    def test_thirty_percent_cutoff_featured_yetersiz_and_exporter(self) -> None:
        today = date(2026, 12, 23)
        offers = [
            # 1. Favorite snack >=30% cheaper than rival -> EXTREME + featured
            finalize_offer(
                market="BİM",
                source="bim.com.tr",
                product_name="Milka Çikolata Rüyası 100 g",
                brand="Milka",
                checkout_price=35.0,
                regular_price=60.0,
                today=today,
            ),
            finalize_offer(
                market="Migros",
                source="migros.com.tr",
                product_name="Milka Çikolata Rüyası 100 g",
                brand="Milka",
                checkout_price=60.0,
                today=today,
                is_snack_baseline=True,
            ),
            # 2. Generic/weak brand >=30% cheaper than rival -> EXTREME, NOT featured
            finalize_offer(
                market="A101",
                source="a101.com.tr",
                product_name="Cipso Patates Cipsi 125 g",
                brand="Cipso",
                checkout_price=28.0,
                today=today,
            ),
            finalize_offer(
                market="Migros",
                source="migros.com.tr",
                product_name="Cipso Patates Cipsi 125 g",
                brand="Cipso",
                checkout_price=50.0,
                today=today,
                is_snack_baseline=True,
            ),
            # 3. 20% discount vs rival (<30%) -> YETERSIZ, NOT EXTREME, normal=[]
            finalize_offer(
                market="ŞOK",
                source="sokmarket.com.tr",
                product_name="Tadelle Sütlü Çikolata 30 g",
                brand="Tadelle",
                checkout_price=24.0,
                today=today,
            ),
            finalize_offer(
                market="Migros",
                source="migros.com.tr",
                product_name="Tadelle Sütlü Çikolata 30 g",
                brand="Tadelle",
                checkout_price=30.0,
                today=today,
                is_snack_baseline=True,
            ),
            # 4. 2.si %50 (25% effective, no rival) -> YETERSIZ
            finalize_offer(
                market="Migros",
                source="migros.com.tr",
                product_name="Şölen Nutymax Antep Fıstıklı 44 g",
                brand="Şölen",
                checkout_price=40.0,
                condition_text="2.si %50",
                today=today,
            ),
            # 5. 3 Al 2 Öde (33.3% effective, no rival) on Magnum Mini -> EXTREME + featured
            finalize_offer(
                market="Yunus Online",
                source="yunusonline.com",
                product_name="Magnum Mini Classic 345 ml",
                brand="Magnum",
                checkout_price=269.0,
                condition_text="3 Al 2 Öde",
                today=today,
            ),
            # 6. POINTS_CASHBACK >=30% without rival -> EXTREME, NOT featured
            finalize_offer(
                market="Migros",
                source="migros.com.tr",
                product_name="Snickers Bar Çikolata 50 g",
                brand="Snickers",
                checkout_price=40.0,
                condition_text="2 Öde 1'i Money İade",
                today=today,
            ),
            # 7. <10% discount vs rival -> ZAYIF
            finalize_offer(
                market="BİM",
                source="bim.com.tr",
                product_name="Eti Canga 45 g",
                brand="Eti",
                checkout_price=19.0,
                today=today,
            ),
            finalize_offer(
                market="A101",
                source="a101.com.tr",
                product_name="Eti Canga 45 g",
                brand="Eti",
                checkout_price=20.0,
                today=today,
                is_snack_baseline=True,
            ),
        ]
        res = evaluate_offers(offers, self.cfg, db=self.db, today=today)
        self.assertEqual(res["normal"], [])
        extreme_names = {e.offer.product_name for e in res["extreme"]}
        featured_names = {e.offer.product_name for e in res["featured"]}
        yetersiz_names = {e.offer.product_name for e in res["yetersiz"]}
        zayif_names = {e.offer.product_name for e in res["zayif"]}

        self.assertEqual(
            extreme_names,
            {
                "Milka Çikolata Rüyası 100 g",
                "Cipso Patates Cipsi 125 g",
                "Magnum Mini Classic 345 ml",
                "Snickers Bar Çikolata 50 g",
            },
        )
        self.assertEqual(featured_names, {"Milka Çikolata Rüyası 100 g", "Magnum Mini Classic 345 ml"})
        self.assertTrue(all(e.is_featured and e.interest_tag for e in res["featured"]))
        self.assertEqual(yetersiz_names, {"Tadelle Sütlü Çikolata 30 g", "Şölen Nutymax Antep Fıstıklı 44 g"})
        self.assertTrue(all(e.tier == "YETERSIZ" for e in res["yetersiz"]))
        self.assertIn("Eti Canga 45 g", zayif_names)

        # Verify web_exporter schema & markdown reporter sections
        out_json = Path(self.tmp.name) / "docs" / "data.json"
        payload = export_web_data([], res, {"cache_hits": 0, "api_calls": 0, "errors": 0}, self.cfg, out_json)
        self.assertEqual(payload["counts"]["featured"], 2)
        self.assertEqual(payload["counts"]["extreme"], 4)
        self.assertEqual(payload["counts"]["yetersiz"], 2)
        self.assertEqual(payload["counts"]["normal"], 0)
        self.assertEqual(len(payload["deals"]["featured"]), 2)
        self.assertEqual(len(payload["deals"]["yetersiz"]), 2)
        self.assertTrue(payload["deals"]["featured"][0]["is_featured"])
        self.assertTrue(bool(payload["deals"]["featured"][0]["interest_tag"]))

        md_path = Path(self.tmp.name) / "reports" / "r.md"
        md = generate_markdown_report([], res, {}, self.cfg, md_path)
        self.assertIn("## 1. ⭐ Sana Özel", md)
        self.assertIn("## 5. Yetersiz İndirimler — <%30", md)
        self.assertIn("## 7. Tuzak / Zayıf Fırsatlar", md)
        self.assertLess(md.index("## 1. ⭐ Sana Özel"), md.index("## 5. Yetersiz İndirimler"))
        self.assertLess(md.index("## 5. Yetersiz İndirimler"), md.index("## 7. Tuzak / Zayıf"))

    def test_upcoming_non_overpriced_verdicts_and_ordering(self) -> None:
        today = date(2026, 12, 23)
        offers = [
            # Upcoming EXTREME (-40% vs rival)
            finalize_offer(
                market="A101",
                source="a101",
                product_name="Schogetten Marshmallowlu Sütlü Çikolata 100 g",
                brand="Schogetten",
                checkout_price=60.0,
                date_text="25-31 Aralık 2026",
                today=today,
            ),
            finalize_offer(
                market="Migros",
                source="migros",
                product_name="Schogetten Marshmallowlu Sütlü Çikolata 100 g",
                brand="Schogetten",
                checkout_price=100.0,
                today=today,
                is_snack_baseline=True,
            ),
            # Upcoming interesting snack with NO rival -> İLGİ ÇEKİCİ · TAKİP ET (must NOT be dropped!)
            finalize_offer(
                market="BİM",
                source="bim",
                product_name="Witor's Harry Potter Trüf Çikolata 150 g",
                brand="Witor's",
                checkout_price=169.0,
                date_text="25 Aralık Cuma",
                today=today,
            ),
            # Upcoming reasonable price (+5% vs rival, <= +15%) -> MAKUL · TAKİP ET (must NOT be dropped!)
            finalize_offer(
                market="A101",
                source="a101",
                product_name="Lay's Klasik Patates Cipsi 125 g",
                brand="Lay's",
                checkout_price=52.5,
                date_text="25-31 Aralık 2026",
                today=today,
            ),
            finalize_offer(
                market="Migros",
                source="migros",
                product_name="Lay's Klasik Patates Cipsi 125 g",
                brand="Lay's",
                checkout_price=50.0,
                today=today,
                is_snack_baseline=True,
            ),
            # Upcoming grossly overpriced (+35% vs rival) -> FAHİŞ / BEKLEME sorted LAST
            finalize_offer(
                market="A101",
                source="a101",
                product_name="Ferrero Rocher Fındıklı Çikolata 200 g",
                brand="Ferrero",
                checkout_price=270.0,
                date_text="25-31 Aralık 2026",
                today=today,
            ),
            finalize_offer(
                market="Migros",
                source="migros",
                product_name="Ferrero Rocher Fındıklı Çikolata 200 g",
                brand="Ferrero",
                checkout_price=200.0,
                today=today,
                is_snack_baseline=True,
            ),
        ]
        res = evaluate_offers(offers, self.cfg, db=self.db, today=today)
        verdicts = [(e.offer.product_name, e.upcoming_verdict) for e in res["upcoming"]]
        self.assertEqual(
            verdicts,
            [
                ("Schogetten Marshmallowlu Sütlü Çikolata 100 g", "BEKLE (EXTREME)"),
                ("Witor's Harry Potter Trüf Çikolata 150 g", "İLGİ ÇEKİCİ · TAKİP ET"),
                ("Lay's Klasik Patates Cipsi 125 g", "MAKUL · TAKİP ET"),
                ("Ferrero Rocher Fındıklı Çikolata 200 g", "FAHİŞ / BEKLEME"),
            ],
        )

    def test_scan_workflow_push_and_fallback_schedule_guard(self) -> None:
        import yaml

        wf_path = Path(self.cfg["_project_root"]) / ".github" / "workflows" / "scan.yml"
        wf = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
        self.assertIsInstance(wf, dict)
        # YAML 1.1 parses unquoted 'on' as boolean True
        on_cfg = wf.get("on") if "on" in wf else wf.get(True)
        self.assertIsInstance(on_cfg, dict)
        # Push trigger on data/yunus_snapshot.json
        self.assertIn("push", on_cfg)
        self.assertEqual(on_cfg["push"].get("branches"), ["main"])
        self.assertEqual(on_cfg["push"].get("paths"), ["data/yunus_snapshot.json"])
        # Fallback schedule (08:45 & 17:45 TRT = 05:45 & 14:45 UTC)
        self.assertIn("schedule", on_cfg)
        crons = [item.get("cron") for item in on_cfg["schedule"] if isinstance(item, dict)]
        self.assertIn("45 5 * * *", crons)
        self.assertIn("45 14 * * *", crons)
        # workflow_dispatch inputs preserved
        self.assertIn("workflow_dispatch", on_cfg)
        inputs = on_cfg["workflow_dispatch"].get("inputs", {})
        for inp in ("force_brochures", "a101_only", "getir_only"):
            self.assertIn(inp, inputs)
        steps = wf["jobs"]["scan"]["steps"]
        # Checkout has fetch-depth >= 10 for git log guard
        checkout_step = steps[0]
        self.assertGreaterEqual(int(checkout_step.get("with", {}).get("fetch-depth", 0)), 10)
        # Recent-scan skip guard exists before heavy setup steps
        guard_steps = [s for s in steps if s.get("id") == "scan_guard"]
        self.assertEqual(len(guard_steps), 1)
        guard_run = str(guard_steps[0].get("run") or "")
        self.assertIn("docs/data.json", guard_run)
        self.assertIn("SKIP_SCAN=true", guard_run)
        # All subsequent steps respect SKIP_SCAN != 'true'
        guard_idx = steps.index(guard_steps[0])
        for st in steps[guard_idx + 1 :]:
            self.assertIn("env.SKIP_SCAN != 'true'", str(st.get("if") or ""))
        step_text = json.dumps(steps, ensure_ascii=False)
        for token in (
            "tailscale/github-action",
            "TS_OAUTH_CLIENT_ID",
            "TS_OAUTH_SECRET",
            "GEMINI_API_KEY",
            "NTFY_TOPIC",
            "TELEGRAM_BOT_TOKEN",
            "TELEGRAM_CHAT_ID",
            "A101_REMOTE_URL",
            "A101_REMOTE_TOKEN",
            "GETIR_REMOTE_URL",
            "GETIR_REMOTE_TOKEN",
            "python -m market_takip.run",
            "docs/data.json",
        ):
            self.assertIn(token, step_text)
        # Publish step uses conflict-free fetch + reset retry loop (no fragile pull --rebase)
        pub_steps = [s for s in steps if s.get("name") == "Güncel JSON verisini yayınla"]
        self.assertEqual(len(pub_steps), 1)
        pub_run = str(pub_steps[0].get("run") or "")
        self.assertIn("git fetch origin main", pub_run)
        self.assertIn("git reset --hard origin/main", pub_run)
        self.assertNotIn("git pull --rebase", pub_run)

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

        # extract_queries_from_web_data prioritizes featured, skips Yunus Online, and deduplicates
        web_data = {
            "deals": {
                "featured": [
                    {"market": "BİM", "brand": "Tadelle", "product_name": "Tadelle Çikolatalı Gofret 28 g"},
                    {"market": "Yunus Online", "brand": "Twix", "product_name": "Twix 50 g"},
                ],
                "extreme": [
                    {"market": "Yunus Online", "brand": "Snickers", "product_name": "Snickers 50 g"},
                    {"market": "Migros", "brand": "Haribo", "product_name": "Haribo Altın Ayıcık 130 g"},
                    {"market": "BİM", "brand": "Haribo", "product_name": "Haribo Altın Ayıcık 160 g"},
                    {"market": "A101", "brand": "Tadelle", "product_name": "Tadelle Çikolatalı Gofret 30 g"},
                ],
                "normal": [
                    {"market": "ŞOK", "brand": "Milka", "product_name": "Milka Çilekli 300 g"},
                ],
                "upcoming": [
                    {"market": "BİM", "brand": "Oreo", "product_name": "Oreo Bisküvi 154 g"},
                ],
            }
        }
        self.assertEqual(
            extract_queries_from_web_data(web_data, max_queries=10),
            ["tadelle", "haribo altin", "milka cilekli", "oreo biskuvi"],
        )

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


class TestSanitizationAndPipeline(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = load_config()
        self.tmp = tempfile.TemporaryDirectory()
        self.proj_dir = Path(self.tmp.name)
        (self.proj_dir / "data").mkdir(parents=True, exist_ok=True)
        self.cfg["_project_root"] = str(self.proj_dir)
        self.db = MarketDB(self.proj_dir / "data" / "market_takip.db")

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def test_sanitize_public_address(self) -> None:
        bina_tok = "Bina " + "No: 12"
        daire_tok = "Daire " + "No: 4"
        synth_full = f"Ev, Örnek Mah., Örnek Bulvarı, {bina_tok}, Kat: 3, {daire_tok}, Çankırı Merkez, Çankırı, Türkiye  No: 12/4"
        forbidden = ("bulvar", "cadde", "sokak", "mahalle", "ornek", "bina", "kat", "daire", "no:", "ev,")
        cases = [
            ("", ""),
            ("   \t\n ", ""),
            (synth_full, "Çankırı Merkez"),
            (
                "Ev, Merkez Mah., Örnek Cad., No: 1, Çankırı Merkez, Çankırı, Türkiye",
                "Çankırı Merkez",
            ),
            (
                f"Ev, Örnek Mah., Örnek Sokak, {'Bina ' + 'No: 5'}, Kat: 2, {'Daire ' + 'No: 4'}, Çankaya, Ankara, Türkiye",
                "Çankaya, Ankara",
            ),
            ("Merkez, Çankırı, Türkiye", "Çankırı Merkez"),
            ("İş: Örnek Bulvarı, Çankırı Merkez", "Çankırı Merkez"),
            (f"Örnek Bulvarı, {bina_tok}, Kat: 3, {daire_tok}", "Çankırı Merkez"),
            ("Ev, Örnek Mah., Örnek Bulvarı", "Çankırı Merkez"),
            ("Kadıköy, İstanbul, Türkiye", "Kadıköy, İstanbul"),
            ("Çankırı Merkez", "Çankırı Merkez"),
        ]
        for raw, expected in cases:
            out = sanitize_public_address(raw)
            self.assertEqual(out, expected, f"Failed for raw={raw!r}")
            low = out.lower().replace("ü", "u").replace("ı", "i").replace("ç", "c").replace("ğ", "g").replace("ş", "s").replace("ö", "o")
            for tok in forbidden:
                self.assertNotIn(tok, low, f"Forbidden token {tok!r} leaked in {out!r} (from {raw!r})")

    def test_reporter_and_web_exporter_sanitize_addresses(self) -> None:
        bina_tok = "Bina " + "No: 12"
        daire_tok = "Daire " + "No: 4"
        raw_addr = f"Ev, Örnek Mah., Örnek Bulvarı, {bina_tok}, Kat: 3, {daire_tok}, Çankırı Merkez, Çankırı, Türkiye  No: 12/4"
        camps = [
            GetirCampaign(
                title="Ücretsiz Teslimat!",
                kind="delivery",
                free_delivery=True,
                address=raw_addr,
                delivery_eta="TVS: 45-60 dk",
                service="getirbuyuk",
            ),
            GetirCampaign(
                title="300 TL indirim!",
                kind="basket",
                discount_tl=300.0,
                address=raw_addr,
                delivery_eta="Sabah Getir: 09:00 - 10:00",
                service="getir",
            ),
        ]
        gt_stats = {
            "status": "OK",
            "queries_requested": 10,
            "queries_done": 10,
            "offers_found": 25,
            "duration_sec": 30.0,
            "address": raw_addr,
            "delivery_eta": "Sabah Getir: 09:00 - 10:00",
            "campaigns_count": 2,
            "note": "ok",
            "services": {
                "getir": {
                    "service": "getir",
                    "market": "Getir",
                    "status": "OK",
                    "queries_requested": 5,
                    "queries_done": 5,
                    "offers_found": 10,
                    "duration_sec": 15.0,
                    "address": raw_addr,
                    "delivery_eta": "Sabah Getir: 09:00 - 10:00",
                    "campaigns_count": 1,
                    "unavailable_reason": "",
                    "note": "ok",
                },
                "getirbuyuk": {
                    "service": "getirbuyuk",
                    "market": "GetirBüyük",
                    "status": "OK",
                    "queries_requested": 5,
                    "queries_done": 5,
                    "offers_found": 15,
                    "duration_sec": 15.0,
                    "address": raw_addr,
                    "delivery_eta": "TVS: 45-60 dk",
                    "campaigns_count": 1,
                    "unavailable_reason": "",
                    "note": "ok",
                },
            },
        }
        empty_eval = {k: [] for k in ("ending_today", "extreme", "normal", "upcoming", "karsilastirilamadi", "zayif")}

        md_path = self.proj_dir / "reports" / "r.md"
        md_text = generate_markdown_report(
            [], empty_eval, {}, self.cfg, md_path, getir_campaigns=camps, getir_app_stats=gt_stats
        )
        self.assertIn("Çankırı Merkez", md_text)
        for leak in ("Örnek", "Bulvarı", "Bina " + "No:", "Daire " + "No:", "Kat: 3", "No: 12/4"):
            self.assertNotIn(leak, md_text)

        out_json = self.proj_dir / "docs" / "data.json"
        payload = export_web_data(
            [], empty_eval, {}, self.cfg, out_json, getir_app_stats=gt_stats, getir_campaigns=camps
        )
        raw_json = out_json.read_text(encoding="utf-8")
        for leak in ("Örnek", "Bulvarı", "Bina " + "No:", "Daire " + "No:", "Kat: 3", "No: 12/4"):
            self.assertNotIn(leak, raw_json)
        self.assertEqual(payload["getir_app"]["address"], "Çankırı Merkez")
        self.assertEqual(payload["getir_app"]["services"]["getir"]["address"], "Çankırı Merkez")
        self.assertEqual(payload["getir_app"]["services"]["getirbuyuk"]["address"], "Çankırı Merkez")
        self.assertTrue(all(c["address"] == "Çankırı Merkez" for c in payload["getir_campaigns"]))
        # Must not mutate caller dict
        self.assertEqual(gt_stats["address"], raw_addr)

    def test_db_app_run_stats_persistence_and_expiry(self) -> None:
        self.assertIsNone(self.db.load_app_stats("a101_app"))
        sample_a1 = {
            "status": "OK",
            "queries_requested": 30,
            "queries_done": 30,
            "offers_found": 44,
            "duration_sec": 109.4,
            "note": "30/30 sorgu, 44 ürün",
        }
        self.db.save_app_stats("a101_app", sample_a1)
        loaded = self.db.load_app_stats("a101_app", max_age_hours=36)
        self.assertEqual(loaded, sample_a1)

        # Overwrite on conflict
        updated_a1 = {**sample_a1, "offers_found": 50}
        self.db.save_app_stats("a101_app", updated_a1)
        self.assertEqual(self.db.load_app_stats("a101_app", max_age_hours=36)["offers_found"], 50)

        # Stale row expires
        old_ts = (datetime.now() - timedelta(hours=40)).isoformat(timespec="seconds")
        self.db.conn.execute("UPDATE app_run_stats SET updated_at = ? WHERE app_key = ?", (old_ts, "a101_app"))
        self.db.conn.commit()
        self.assertIsNone(self.db.load_app_stats("a101_app", max_age_hours=36))

    def test_run_two_stage_order_and_re_evaluation(self) -> None:
        from market_takip import run as run_mod

        today = datetime.now().date()
        # Deal A (BİM): looks EXTREME initially (100 -> 50 TL), Stage 1 Akakçe finds cheaper rival (35 TL) -> demoted to ZAYIF
        deal_a = finalize_offer(
            market="BİM",
            source="bim.com.tr",
            product_name="Haribo Altın Ayıcık Yumuşak Şeker 130 g",
            brand="Haribo",
            checkout_price=50.0,
            regular_price=100.0,
            today=today,
        )
        # Deal B (Migros): no rival & no regular price initially -> karsilastirilamadi,
        # Stage 1 Akakçe finds expensive rival (120 TL) -> promoted to EXTREME!
        deal_b = finalize_offer(
            market="Migros",
            source="migros.com.tr",
            product_name="Snickers Bar Çikolata 50 g",
            brand="Snickers",
            checkout_price=30.0,
            today=today,
        )
        self.db.upsert_offers([deal_a, deal_b], obs_date=today)
        self.db.close()

        events: list[str] = []
        captured_a1_queries: list[str] = []
        captured_gt_queries: dict[str, list[str]] = {}
        raw_addr = f"Ev, Örnek Mah., Örnek Bulvarı, {'Bina ' + 'No: 12'}, Kat: 3, {'Daire ' + 'No: 4'}, Çankırı Merkez, Çankırı, Türkiye  No: 12/4"

        def fake_mf(qs, *a, **kw):
            events.append("stage1_mf")
            return [], [(q, 0) for q in qs]

        def fake_ak(qs, *a, **kw):
            events.append("stage1_ak")
            ak_a = finalize_offer(
                market="Akakçe (Web)",
                source="akakce.com",
                product_name="Haribo Altın Ayıcık Yumuşak Şeker 130 g",
                brand="Haribo",
                checkout_price=35.0,
                today=today,
                is_snack_baseline=True,
            )
            ak_b = finalize_offer(
                market="Akakçe (Web)",
                source="akakce.com",
                product_name="Snickers Bar Çikolata 50 g",
                brand="Snickers",
                checkout_price=120.0,
                today=today,
                is_snack_baseline=True,
            )
            return [ak_a, ak_b], [(q, 1) for q in qs]

        def fake_yn(qs, *a, **kw):
            events.append("stage1_yn")
            return [], [(q, 0) for q in qs]

        def fake_a1(qs, *a, **kw):
            events.append("stage2_a101")
            captured_a1_queries.extend(qs)
            return [], [(q, 1) for q in qs]

        def fake_gt(qs, *a, service="getir", **kw):
            events.append(f"stage2_{service}")
            captured_gt_queries[service] = list(qs)
            return {
                "service": service,
                "offers": [],
                "checked": [(q, 1) for q in qs],
                "oos_items": [],
                "campaigns": [
                    GetirCampaign(
                        title=f"{service} Kampanya",
                        kind="delivery",
                        free_delivery=True,
                        address=raw_addr,
                        delivery_eta="TVS: 45-60 dk" if service == "getirbuyuk" else "Sabah Getir: 09:00 - 10:00",
                        service=service,
                    )
                ],
                "campaign_offers": [],
                "banners": [],
                "address": raw_addr,
                "delivery_eta": "TVS: 45-60 dk" if service == "getirbuyuk" else "Sabah Getir: 09:00 - 10:00",
                "unavailable_reason": "",
            }

        test_cfg = {
            **self.cfg,
            "_project_root": str(self.proj_dir),
            "a101_app": {**self.cfg.get("a101_app", {}), "enabled": True, "max_queries": 10, "cache_hours": 12},
            "getir_app": {
                **self.cfg.get("getir_app", {}),
                "enabled": True,
                "max_queries": 10,
                "cache_hours": 12,
                "services": ["getir", "getirbuyuk"],
            },
        }
        with (
            patch.object(run_mod, "load_config", return_value=test_cfg),
            patch.object(run_mod, "search_marketfiyati_for_queries", side_effect=fake_mf),
            patch.object(run_mod, "search_akakce_for_queries", side_effect=fake_ak),
            patch.object(run_mod, "search_yunus_for_queries", side_effect=fake_yn),
            patch.object(run_mod, "search_a101_app_for_queries", side_effect=fake_a1),
            patch.object(run_mod, "search_getir_app_bundle", side_effect=fake_gt),
        ):
            rc = run_mod.main(["--markets", "none", "--no-vision", "--no-browser"])
        self.assertEqual(rc, 0)

        # Stage 1 MUST complete fully before Stage 2 starts; Stage 2 MUST be strictly A101 -> Getir -> GetirBüyük
        self.assertIn("stage2_a101", events)
        self.assertIn("stage2_getir", events)
        self.assertIn("stage2_getirbuyuk", events)
        s1_end = max(i for i, ev in enumerate(events) if ev.startswith("stage1_"))
        s2_start = min(i for i, ev in enumerate(events) if ev.startswith("stage2_"))
        self.assertLess(s1_end, s2_start, f"Expected Stage 1 before Stage 2, got events={events}")
        self.assertLess(events.index("stage2_a101"), events.index("stage2_getir"))
        self.assertLess(events.index("stage2_getir"), events.index("stage2_getirbuyuk"))

        # Post-Stage-1 re-evaluation: Snickers (promoted to EXTREME) MUST be queried,
        # Haribo (demoted to ZAYIF) MUST NOT be queried!
        self.assertIn("snickers", captured_a1_queries)
        self.assertNotIn("haribo altin", captured_a1_queries)
        self.assertIn("snickers", captured_gt_queries["getir"])
        self.assertNotIn("haribo altin", captured_gt_queries["getir"])
        self.assertIn("snickers", captured_gt_queries["getirbuyuk"])
        self.assertNotIn("haribo altin", captured_gt_queries["getirbuyuk"])

        # Persisted app_run_stats & sanitized docs/data.json
        self.db = MarketDB(self.proj_dir / "data" / "market_takip.db")
        saved_a1 = self.db.load_app_stats("a101_app")
        saved_gt = self.db.load_app_stats("getir_app")
        self.assertEqual(saved_a1["status"], "OK")
        self.assertEqual(saved_gt["status"], "OK")
        self.assertEqual(saved_gt["address"], "Çankırı Merkez")
        self.assertEqual(saved_gt["services"]["getir"]["address"], "Çankırı Merkez")
        self.assertEqual(saved_gt["services"]["getirbuyuk"]["address"], "Çankırı Merkez")

        data_json = json.loads((self.proj_dir / "docs" / "data.json").read_text(encoding="utf-8"))
        self.assertEqual(data_json["a101_app"]["status"], "OK")
        self.assertEqual(data_json["getir_app"]["status"], "OK")
        self.assertEqual(data_json["getir_app"]["address"], "Çankırı Merkez")
        raw_text = (self.proj_dir / "docs" / "data.json").read_text(encoding="utf-8")
        self.assertNotIn("Örnek Bulvarı", raw_text)
        self.assertNotIn("Daire " + "No:", raw_text)

    def test_report_only_restores_persisted_and_synthesizes_cached_stats(self) -> None:
        from market_takip import run as run_mod

        today = datetime.now().date()
        raw_addr = f"Ev, Örnek Mah., Örnek Bulvarı, {'Bina ' + 'No: 12'}, Kat: 3, {'Daire ' + 'No: 4'}, Çankırı Merkez, Çankırı, Türkiye  No: 12/4"
        self.db.upsert_offers(
            [
                finalize_offer(
                    market="A101",
                    source="A101 Uygulama (Android)",
                    product_name="Haribo Altın Ayıcık 130 g",
                    brand="Haribo",
                    checkout_price=45.0,
                    today=today,
                ),
                finalize_offer(
                    market="Getir",
                    source="Getir Uygulama (Android)",
                    product_name="Haribo Altın Ayıcık 130 g",
                    brand="Haribo",
                    checkout_price=55.0,
                    today=today,
                ),
                finalize_offer(
                    market="GetirBüyük",
                    source="GetirBüyük Uygulama (Android)",
                    product_name="Cipso Patates Cipsi 125 g",
                    brand="Cipso",
                    checkout_price=35.0,
                    today=today,
                ),
            ],
            obs_date=today,
        )
        self.db.save_getir_campaigns(
            [
                GetirCampaign(
                    title="Ücretsiz Teslimat!",
                    kind="delivery",
                    free_delivery=True,
                    address=raw_addr,
                    delivery_eta="Sabah Getir: 09:00 - 10:00",
                    service="getir",
                ),
                GetirCampaign(
                    title="300 TL indirim!",
                    kind="basket",
                    discount_tl=300.0,
                    address=raw_addr,
                    delivery_eta="TVS: 45-60 dk",
                    service="getirbuyuk",
                ),
            ]
        )
        test_cfg = {
            **self.cfg,
            "_project_root": str(self.proj_dir),
            "getir_app": {**self.cfg.get("getir_app", {}), "services": ["getir", "getirbuyuk"]},
        }

        # Subcase A: Before app_run_stats is ever populated -> synthesize clean CACHED metadata (NOT SKIPPED!)
        with patch.object(run_mod, "load_config", return_value=test_cfg):
            rc1 = run_mod.main(["--report-only"])
        self.assertEqual(rc1, 0)
        d1 = json.loads((self.proj_dir / "docs" / "data.json").read_text(encoding="utf-8"))
        self.assertEqual(d1["a101_app"]["status"], "CACHED")
        self.assertEqual(d1["a101_app"]["offers_found"], 1)
        self.assertEqual(d1["getir_app"]["status"], "CACHED")
        self.assertEqual(d1["getir_app"]["address"], "Çankırı Merkez")
        self.assertEqual(d1["getir_app"]["services"]["getir"]["campaigns_count"], 1)
        self.assertEqual(d1["getir_app"]["services"]["getirbuyuk"]["campaigns_count"], 1)
        self.assertEqual(d1["getir_app"]["services"]["getirbuyuk"]["delivery_eta"], "TVS: 45-60 dk")
        self.assertNotIn("Örnek Bulvarı", (self.proj_dir / "docs" / "data.json").read_text(encoding="utf-8"))

        # Subcase B: With persisted OK stats (even containing raw address) -> restored directly as OK & sanitized
        self.db.save_app_stats(
            "a101_app",
            {
                "status": "OK",
                "queries_requested": 30,
                "queries_done": 30,
                "offers_found": 44,
                "duration_sec": 109.4,
                "note": "30/30 sorgu, 44 ürün",
            },
        )
        self.db.save_app_stats(
            "getir_app",
            {
                "status": "OK",
                "queries_requested": 48,
                "queries_done": 48,
                "offers_found": 172,
                "duration_sec": 379.3,
                "address": raw_addr,
                "delivery_eta": "Sabah Getir: 09:00 - 10:00",
                "campaigns_count": 2,
                "note": "Getir: ok | GetirBüyük: ok",
                "services": {
                    "getir": {
                        "service": "getir",
                        "market": "Getir",
                        "status": "OK",
                        "queries_requested": 18,
                        "queries_done": 18,
                        "offers_found": 39,
                        "duration_sec": 161.6,
                        "address": raw_addr,
                        "delivery_eta": "Sabah Getir: 09:00 - 10:00",
                        "campaigns_count": 1,
                        "unavailable_reason": "",
                        "note": "ok",
                    },
                    "getirbuyuk": {
                        "service": "getirbuyuk",
                        "market": "GetirBüyük",
                        "status": "OK",
                        "queries_requested": 30,
                        "queries_done": 30,
                        "offers_found": 133,
                        "duration_sec": 217.7,
                        "address": raw_addr,
                        "delivery_eta": "TVS: 45-60 dk",
                        "campaigns_count": 1,
                        "unavailable_reason": "",
                        "note": "ok",
                    },
                },
            },
        )
        with patch.object(run_mod, "load_config", return_value=test_cfg):
            rc2 = run_mod.main(["--report-only"])
        self.assertEqual(rc2, 0)
        raw_d2 = (self.proj_dir / "docs" / "data.json").read_text(encoding="utf-8")
        d2 = json.loads(raw_d2)
        self.assertEqual(d2["a101_app"]["status"], "OK")
        self.assertEqual(d2["a101_app"]["offers_found"], 44)
        self.assertEqual(d2["getir_app"]["status"], "OK")
        self.assertEqual(d2["getir_app"]["offers_found"], 172)
        self.assertEqual(d2["getir_app"]["address"], "Çankırı Merkez")
        self.assertEqual(d2["getir_app"]["services"]["getir"]["address"], "Çankırı Merkez")
        self.assertEqual(d2["getir_app"]["services"]["getirbuyuk"]["address"], "Çankırı Merkez")
        self.assertNotIn("Örnek Bulvarı", raw_d2)
        self.assertNotIn("Daire " + "No:", raw_d2)

        # Subcase C: --a101-only restores persisted getir_app OK badge
        with (
            patch.object(run_mod, "load_config", return_value=test_cfg),
            patch.object(run_mod, "search_a101_app_for_queries", return_value=([], [("haribo altin", 1)])),
        ):
            rc3 = run_mod.main(["--a101-only", "--no-vision"])
        self.assertEqual(rc3, 0)
        d3 = json.loads((self.proj_dir / "docs" / "data.json").read_text(encoding="utf-8"))
        self.assertEqual(d3["a101_app"]["status"], "OK")
        self.assertEqual(d3["getir_app"]["status"], "OK")
        self.assertEqual(d3["getir_app"]["services"]["getirbuyuk"]["status"], "OK")
        self.assertEqual(d3["getir_app"]["address"], "Çankırı Merkez")

    def test_stage3_post_phone_web_verify_no_duplicates_and_updates_rivals(self) -> None:
        from market_takip import run as run_mod

        today = datetime.now().date()
        # Stage 1 seed offer
        deal_s1 = finalize_offer(
            market="BİM",
            source="bim.com.tr",
            product_name="Haribo Altın Ayıcık Yumuşak Şeker 130 g",
            brand="Haribo",
            checkout_price=50.0,
            regular_price=100.0,
            today=today,
        )
        self.db.upsert_offers([deal_s1], obs_date=today)
        self.db.close()

        events: list[str] = []
        mf_calls: list[list[str]] = []
        ak_calls: list[list[str]] = []
        yn_calls: list[list[str]] = []

        def fake_mf(qs, *a, **kw):
            mf_calls.append(list(qs))
            stage_tag = "stage1_mf" if len(mf_calls) == 1 else "stage3_mf"
            events.append(stage_tag)
            if len(mf_calls) == 2:
                rival = finalize_offer(
                    market="Tarım Kredi Koop",
                    source="marketfiyati.org.tr",
                    product_name="Milka Çilekli Çikolata 300 g",
                    brand="Milka",
                    checkout_price=55.0,
                    today=today,
                    is_snack_baseline=True,
                )
                return [rival], [(q, 1 if "milka" in q else 0) for q in qs]
            return [], [(q, 0) for q in qs]

        def fake_ak(qs, *a, **kw):
            ak_calls.append(list(qs))
            stage_tag = "stage1_ak" if len(ak_calls) == 1 else "stage3_ak"
            events.append(stage_tag)
            if len(ak_calls) == 2:
                rival = finalize_offer(
                    market="Akakçe (Web)",
                    source="akakce.com",
                    product_name="Snickers Bar Çikolata 50 g",
                    brand="Snickers",
                    checkout_price=100.0,
                    today=today,
                    is_snack_baseline=True,
                )
                return [rival], [(q, 1 if "snickers" in q else 0) for q in qs]
            return [], [(q, 0) for q in qs]

        def fake_yn(qs, *a, **kw):
            yn_calls.append(list(qs))
            stage_tag = "stage1_yn" if len(yn_calls) == 1 else "stage3_yn"
            events.append(stage_tag)
            if len(yn_calls) == 2:
                rival = finalize_offer(
                    market="Yunus Online",
                    source="yunusonline.com (arama)",
                    product_name="Milka Çilekli Çikolata 300 g",
                    brand="Milka",
                    checkout_price=110.0,
                    today=today,
                    is_snack_baseline=True,
                )
                return [rival], [(q, 1 if "milka" in q else 0) for q in qs]
            return [], [(q, 0) for q in qs]

        def fake_a1(qs, *a, **kw):
            events.append("stage2_a101")
            phone_milka = finalize_offer(
                market="A101",
                source="A101 Uygulama (Android)",
                product_name="Milka Çilekli Çikolata 300 g",
                brand="Milka",
                checkout_price=60.0,
                regular_price=120.0,
                today=today,
            )
            return [phone_milka], [(q, 1) for q in qs]

        def fake_gt(qs, *a, service="getir", **kw):
            events.append(f"stage2_{service}")
            offers = []
            if service == "getir":
                offers.append(
                    finalize_offer(
                        market="Getir",
                        source="Getir Uygulama (Android)",
                        product_name="Snickers Bar Çikolata 50 g",
                        brand="Snickers",
                        checkout_price=30.0,
                        today=today,
                    )
                )
            return {
                "service": service,
                "offers": offers,
                "checked": [(q, 1) for q in qs],
                "oos_items": [],
                "campaigns": [],
                "campaign_offers": [],
                "banners": [],
                "address": "Çankırı Merkez",
                "delivery_eta": "",
                "unavailable_reason": "",
            }

        test_cfg = {
            **self.cfg,
            "_project_root": str(self.proj_dir),
            "a101_app": {**self.cfg.get("a101_app", {}), "enabled": True, "max_queries": 10, "cache_hours": 12},
            "getir_app": {
                **self.cfg.get("getir_app", {}),
                "enabled": True,
                "max_queries": 10,
                "cache_hours": 12,
                "services": ["getir", "getirbuyuk"],
            },
        }
        with (
            patch.object(run_mod, "load_config", return_value=test_cfg),
            patch.object(run_mod, "search_marketfiyati_for_queries", side_effect=fake_mf),
            patch.object(run_mod, "search_akakce_for_queries", side_effect=fake_ak),
            patch.object(run_mod, "search_yunus_for_queries", side_effect=fake_yn),
            patch.object(run_mod, "search_a101_app_for_queries", side_effect=fake_a1),
            patch.object(run_mod, "search_getir_app_bundle", side_effect=fake_gt),
        ):
            rc = run_mod.main(["--markets", "none", "--no-vision", "--no-browser"])
        self.assertEqual(rc, 0)

        # Stage 1 -> Stage 2 -> Stage 3 strict ordering
        self.assertEqual(len(mf_calls), 2)
        self.assertEqual(len(ak_calls), 2)
        self.assertEqual(len(yn_calls), 2)
        s1_end = max(i for i, ev in enumerate(events) if ev.startswith("stage1_"))
        s2_start = min(i for i, ev in enumerate(events) if ev.startswith("stage2_"))
        s2_end = max(i for i, ev in enumerate(events) if ev.startswith("stage2_"))
        s3_start = min(i for i, ev in enumerate(events) if ev.startswith("stage3_"))
        self.assertLess(s1_end, s2_start)
        self.assertLess(s2_end, s3_start)

        # ZERO duplicate Stage 1 queries sent in Stage 3; ONLY newly surfaced phone deals queried
        self.assertEqual(mf_calls[0], ["haribo altin"])
        self.assertEqual(ak_calls[0], ["haribo altin"])
        self.assertEqual(yn_calls[0], ["haribo altin"])
        self.assertEqual(set(mf_calls[1]), {"milka cilekli", "snickers"})
        self.assertEqual(set(ak_calls[1]), {"milka cilekli", "snickers"})
        self.assertEqual(set(yn_calls[1]), {"milka cilekli", "snickers"})

        # Post-Stage-3 rivals merged into evaluated & exported data.json
        data_json = json.loads((self.proj_dir / "docs" / "data.json").read_text(encoding="utf-8"))
        extreme_items = data_json["deals"]["extreme"]
        zayif_items = data_json["deals"]["zayif"]
        snickers_ext = [d for d in extreme_items if d["market"] == "Getir" and "Snickers" in d["product_name"]]
        self.assertEqual(len(snickers_ext), 1)
        self.assertEqual(snickers_ext[0]["cheapest_rival_market"], "Akakçe (Web)")
        milka_ext = [d for d in extreme_items if d["market"] == "A101" and "Milka" in d["product_name"]]
        self.assertEqual(milka_ext, [])
        milka_zayif = [d for d in zayif_items if d["market"] == "A101" and "Milka" in d["product_name"]]
        self.assertEqual(len(milka_zayif), 1)
        self.assertEqual(milka_zayif[0]["cheapest_rival_market"], "Tarım Kredi Koop")

        # Searched queries persisted for both Stage 1 and Stage 3
        self.db = MarketDB(self.proj_dir / "data" / "market_takip.db")
        self.assertEqual(self.db.load_searched_queries("marketfiyati.org.tr"), {"haribo altin", "milka cilekli", "snickers"})
        self.assertEqual(self.db.load_searched_queries("Akakçe (Web)"), {"haribo altin", "milka cilekli", "snickers"})
        self.assertEqual(self.db.load_searched_queries("Yunus Online"), {"haribo altin", "milka cilekli", "snickers"})

    def test_stage3_attempts_yunus_even_when_yunus_ok_false_from_ci_snapshot(self) -> None:
        from market_takip import run as run_mod

        today = datetime.now().date()
        snap_offer = finalize_offer(
            market="Yunus Online",
            source="yunusonline.com",
            product_name="Haribo Altın Ayıcık Yumuşak Şeker 130 g",
            brand="Haribo",
            checkout_price=79.90,
            today=today,
            is_snack_baseline=True,
        )
        # Seed a deal so Stage 2 runs and returns a brand-new phone offer
        self.db.upsert_offers(
            [
                finalize_offer(
                    market="BİM",
                    source="bim.com.tr",
                    product_name="Haribo Altın Ayıcık Yumuşak Şeker 130 g",
                    brand="Haribo",
                    checkout_price=50.0,
                    regular_price=100.0,
                    today=today,
                )
            ],
            obs_date=today,
        )
        snap_res = MarketRunResult(
            market="Yunus Online",
            source="yunusonline.com",
            status="OK",
            offers=[snap_offer],
            raw_count=1,
            kept_count=1,
            note="snapshot",
        )
        snap_path = self.proj_dir / "data" / "yunus_snapshot.json"
        save_yunus_snapshot(snap_path, snap_res, verified_queries=[("haribo altin", 1)])
        self.db.close()

        yn_calls: list[list[str]] = []

        def fake_yn(qs, *a, **kw):
            yn_calls.append(list(qs))
            return [], [(q, 0) for q in qs]

        def fake_a1(qs, *a, **kw):
            return [
                finalize_offer(
                    market="A101",
                    source="A101 Uygulama (Android)",
                    product_name="Cipso Patates Cipsi 125 g",
                    brand="Cipso",
                    checkout_price=35.0,
                    regular_price=70.0,
                    today=today,
                )
            ], [(q, 1) for q in qs]

        test_cfg = {
            **self.cfg,
            "_project_root": str(self.proj_dir),
            "a101_app": {**self.cfg.get("a101_app", {}), "enabled": True, "max_queries": 10, "cache_hours": 12},
            "getir_app": {**self.cfg.get("getir_app", {}), "enabled": False},
        }
        with (
            patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}, clear=False),
            patch.object(run_mod, "load_config", return_value=test_cfg),
            patch.object(run_mod, "search_marketfiyati_for_queries", return_value=([], [])),
            patch.object(run_mod, "search_akakce_for_queries", return_value=([], [])),
            patch.object(run_mod, "search_yunus_for_queries", side_effect=fake_yn),
            patch.object(run_mod, "search_a101_app_for_queries", side_effect=fake_a1),
            patch.object(run_mod, "send_extreme_notifications", return_value={"sent": 0}),
        ):
            rc = run_mod.main(["--markets", "yunus", "--no-vision", "--no-browser"])
        self.assertEqual(rc, 0)
        # Stage 1 skipped Yunus because yunus_ok=False from CI snapshot,
        # Stage 3 still attempts Yunus ONLY for the new post-Stage-2 deal (NOT snapshot query)
        self.assertEqual(yn_calls, [["cipso"]])
        self.db = MarketDB(self.proj_dir / "data" / "market_takip.db")

    def test_stage2_getir_smart_campaign_cache_skip(self) -> None:
        from market_takip import run as run_mod

        today = datetime.now().date()
        self.db.upsert_offers(
            [
                finalize_offer(
                    market="BİM",
                    source="bim.com.tr",
                    product_name="Haribo Altın Ayıcık Yumuşak Şeker 130 g",
                    brand="Haribo",
                    checkout_price=50.0,
                    regular_price=100.0,
                    today=today,
                )
            ],
            obs_date=today,
        )
        # Fresh cached campaign ONLY for 'getir', NONE for 'getirbuyuk'
        self.db.save_getir_campaigns(
            [
                GetirCampaign(
                    title="Ücretsiz Teslimat!",
                    kind="delivery",
                    free_delivery=True,
                    address="Çankırı Merkez",
                    delivery_eta="10-20 dk",
                    service="getir",
                )
            ],
            service="getir",
        )
        self.db.close()

        captured_include: dict[str, bool] = {}

        def fake_gt(qs, *a, include_campaigns=True, service="getir", **kw):
            captured_include[service] = include_campaigns
            return {
                "service": service,
                "offers": [],
                "checked": [(q, 1) for q in qs],
                "oos_items": [],
                "campaigns": (
                    [
                        GetirCampaign(
                            title=f"{service} yeni kampanya",
                            kind="delivery",
                            free_delivery=True,
                            address="Çankırı Merkez",
                            delivery_eta="45-60 dk",
                            service=service,
                        )
                    ]
                    if include_campaigns
                    else []
                ),
                "campaign_offers": [],
                "banners": [],
                "address": "Çankırı Merkez",
                "delivery_eta": "45-60 dk",
                "unavailable_reason": "",
            }

        test_cfg = {
            **self.cfg,
            "_project_root": str(self.proj_dir),
            "getir_app": {
                **self.cfg.get("getir_app", {}),
                "enabled": True,
                "scan_campaigns": True,
                "max_queries": 10,
                "cache_hours": 6,
                "services": ["getir", "getirbuyuk"],
            },
        }
        # Subcase A: Normal run skips campaigns for 'getir' (cached), scans 'getirbuyuk' (no cache)
        with (
            patch.object(run_mod, "load_config", return_value=test_cfg),
            patch.object(run_mod, "search_marketfiyati_for_queries", return_value=([], [])),
            patch.object(run_mod, "search_akakce_for_queries", return_value=([], [])),
            patch.object(run_mod, "search_yunus_for_queries", return_value=([], [])),
            patch.object(run_mod, "search_getir_app_bundle", side_effect=fake_gt),
        ):
            rc1 = run_mod.main(["--markets", "none", "--no-a101-app", "--no-vision", "--no-browser"])
        self.assertEqual(rc1, 0)
        self.assertFalse(captured_include["getir"])
        self.assertTrue(captured_include["getirbuyuk"])
        d1 = json.loads((self.proj_dir / "docs" / "data.json").read_text(encoding="utf-8"))
        self.assertEqual(d1["getir_app"]["services"]["getir"]["campaigns_count"], 1)
        self.assertEqual(d1["getir_app"]["services"]["getirbuyuk"]["campaigns_count"], 1)

        # Subcase B: --getir-only ALWAYS passes include_campaigns=True even when fresh cache exists
        captured_include.clear()
        with (
            patch.object(run_mod, "load_config", return_value=test_cfg),
            patch.object(run_mod, "search_getir_app_bundle", side_effect=fake_gt),
        ):
            rc2 = run_mod.main(["--getir-only", "--no-vision"])
        self.assertEqual(rc2, 0)
        self.assertTrue(captured_include["getir"])
        self.assertTrue(captured_include["getirbuyuk"])
        self.db = MarketDB(self.proj_dir / "data" / "market_takip.db")

    def test_hybrid_price_history_and_historic_low_detection(self) -> None:
        today = date(2026, 12, 23)
        detail_html = """
        <html><body>
            <table class="graph_table">
                <tbody>
                    <tr><td>01.07.2026</td><td><span class="pt_v8">49<i>,95 TL</i></span></td></tr>
                    <tr><td>01.08.2026</td><td><span class="pt_v8">52<i>,00 TL</i></span></td></tr>
                    <tr><td>01.09.2026</td><td><span class="pt_v8">50<i>,00 TL</i></span></td></tr>
                    <tr><td>01.10.2026</td><td><span class="pt_v8">48<i>,05 TL</i></span></td></tr>
                    <tr><td>01.11.2026</td><td><span class="pt_v8">50<i>,00 TL</i></span></td></tr>
                    <tr><td>01.11.2026</td><td><span class="pt_v8">55<i>,00 TL</i></span></td></tr>
                    <tr><td>bad-date</td><td><span class="pt_v8">10<i>,00 TL</i></span></td></tr>
                </tbody>
            </table>
        </body></html>
        """
        rows = _extract_akakce_history_table(
            detail_html,
            normalized_key="snickers_50g",
            product_name="Snickers Sütlü Çikolata 50 gr",
            gram_or_ml=50.0,
            unit_kind="g",
        )
        # 5 valid unique dates (duplicate 01.11.2026 keeps lower 50.00 TL)
        self.assertEqual(len(rows), 5)
        by_d = {r["obs_date"]: r for r in rows}
        self.assertEqual(by_d["2026-07-01"]["market"], "Akakçe (Geçmiş)")
        self.assertEqual(by_d["2026-07-01"]["condition_type"], "CASH_SINGLE")
        self.assertAlmostEqual(by_d["2026-07-01"]["effective_unit_price"], 49.95, places=2)
        self.assertAlmostEqual(by_d["2026-07-01"]["tl_per_kg_or_l"], 999.0, places=2)
        self.assertAlmostEqual(by_d["2026-11-01"]["effective_unit_price"], 50.0, places=2)

        # Save to DB and verify get_history_stats ("6 Aylık Akakçe" -> "6 Aylık Akakçe + DB" -> "DB Geçmişi")
        saved = self.db.save_external_price_history(rows)
        self.assertEqual(saved, 5)
        stats_ak = self.db.get_history_stats("BİM", "snickers_50g", exclude_date=today, days=180)
        self.assertIsNotNone(stats_ak)
        assert stats_ak is not None
        self.assertEqual(stats_ak["source_label"], "6 Aylık Akakçe")
        self.assertEqual(stats_ak["days_count"], 5)
        self.assertGreaterEqual(stats_ak["span_days"], 120)
        self.assertAlmostEqual(stats_ak["avg_tl_per_kg"], 1000.0, places=1)
        self.assertAlmostEqual(stats_ak["min_tl_per_kg"], 961.0, places=1)

        # Add 1 own-market observation -> blends to "6 Aylık Akakçe + DB"
        self.db.save_external_price_history(
            [
                {
                    "obs_date": "2026-12-10",
                    "market": "BİM",
                    "normalized_key": "snickers_50g",
                    "product_name": "Snickers 50 g",
                    "effective_unit_price": 50.0,
                    "tl_per_kg_or_l": 1000.0,
                    "condition_type": "CASH_SINGLE",
                }
            ]
        )
        stats_blend = self.db.get_history_stats("BİM", "snickers_50g", exclude_date=today, days=180)
        assert stats_blend is not None
        self.assertEqual(stats_blend["source_label"], "6 Aylık Akakçe + DB")
        self.assertEqual(stats_blend["days_count"], 6)

        # Add 4 more own-market days (total 5) -> switches to own-market "DB Geçmişi"
        self.db.save_external_price_history(
            [
                {
                    "obs_date": f"2026-12-1{i}",
                    "market": "BİM",
                    "normalized_key": "snickers_50g",
                    "product_name": "Snickers 50 g",
                    "effective_unit_price": 45.0,
                    "tl_per_kg_or_l": 900.0,
                    "condition_type": "CASH_SINGLE",
                }
                for i in range(1, 5)
            ]
        )
        stats_own = self.db.get_history_stats("BİM", "snickers_50g", exclude_date=today, days=180)
        assert stats_own is not None
        self.assertEqual(stats_own["source_label"], "DB Geçmişi")
        self.assertEqual(stats_own["days_count"], 5)

        # Matcher is_historic_low checks on a fresh SKU with 6-month Akakçe history (avg=1000 TL/kg, min=900 TL/kg)
        o_dip = finalize_offer(
            market="BİM",
            source="bim.com.tr",
            product_name="Haribo Altın Ayıcık Yumuşak Şeker 100 g",
            brand="Haribo",
            checkout_price=70.0,  # 700 TL/kg (-30% vs 1000 avg -> historic low True)
            regular_price=105.0,
            today=today,
        )
        o_not_dip = finalize_offer(
            market="Migros",
            source="migros.com.tr",
            product_name="Haribo Altın Ayıcık Yumuşak Şeker 100 g",
            brand="Haribo",
            checkout_price=90.0,  # 900 TL/kg (-10% vs 1000 avg -> historic low False)
            today=today,
        )
        o_near_zero_diff = finalize_offer(
            market="ŞOK",
            source="sokmarket.com.tr",
            product_name="Haribo Altın Ayıcık Yumuşak Şeker 100 g",
            brand="Haribo",
            checkout_price=100.0,  # 1000 TL/kg (+0.0% -> note must NOT contain noise)
            today=today,
        )
        self.db.save_external_price_history(
            [
                {
                    "obs_date": "2026-08-01",
                    "market": "Akakçe (Geçmiş)",
                    "normalized_key": o_dip.normalized_key,
                    "product_name": o_dip.product_name,
                    "effective_unit_price": 110.0,
                    "tl_per_kg_or_l": 1100.0,
                    "condition_type": "CASH_SINGLE",
                },
                {
                    "obs_date": "2026-10-01",
                    "market": "Akakçe (Geçmiş)",
                    "normalized_key": o_dip.normalized_key,
                    "product_name": o_dip.product_name,
                    "effective_unit_price": 100.0,
                    "tl_per_kg_or_l": 1000.0,
                    "condition_type": "CASH_SINGLE",
                },
                {
                    "obs_date": "2026-11-15",
                    "market": "Akakçe (Geçmiş)",
                    "normalized_key": o_dip.normalized_key,
                    "product_name": o_dip.product_name,
                    "effective_unit_price": 90.0,
                    "tl_per_kg_or_l": 900.0,
                    "condition_type": "CASH_SINGLE",
                },
            ]
        )
        res = evaluate_offers([o_dip, o_not_dip, o_near_zero_diff], self.cfg, db=self.db, today=today)
        all_evs = res["extreme"] + res["yetersiz"] + res["zayif"] + res["karsilastirilamadi"]
        ev_bim = next(e for e in all_evs if e.offer.market == "BİM")
        ev_mig = next(e for e in all_evs if e.offer.market == "Migros")
        ev_sok = next(e for e in all_evs if e.offer.market == "ŞOK")

        self.assertTrue(ev_bim.is_historic_low)
        self.assertAlmostEqual(ev_bim.history_avg_tl_per_kg, 1000.0, places=1)
        self.assertAlmostEqual(ev_bim.history_min_tl_per_kg, 900.0, places=1)
        self.assertAlmostEqual(ev_bim.history_diff_pct, -30.0, places=1)
        self.assertEqual(ev_bim.history_source, "6 Aylık Akakçe")

        self.assertFalse(ev_mig.is_historic_low)
        self.assertAlmostEqual(ev_mig.history_diff_pct, -10.0, places=1)

        self.assertFalse(ev_sok.is_historic_low)
        self.assertNotIn("Geçmiş ort. farkı", ev_sok.note)

        # Also verify search_akakce_for_queries(..., history_out=..., max_history_pages=1)
        search_html = """
        <html><body><ul class="pl_v9">
            <li>
                <a href="/cikolata/en-ucuz-snickers-50-gr-fiyati,5103996.html"><h3>Snickers Sütlü Çikolata 50 gr</h3></a>
                <span class="pt_v9">44 , 50 TL</span>
            </li>
            <li>
                <a href="/cikolata/en-ucuz-snickers-other-50-gr-fiyati,5103997.html"><h3>Snickers Beyaz Çikolata 50 gr</h3></a>
                <span class="pt_v9">49 , 50 TL</span>
            </li>
        </ul></body></html>
        """

        class DummyAkakceHistHttp:
            def __init__(self) -> None:
                self.urls: list[str] = []

            def get_text(self, url: str) -> str:
                self.urls.append(url)
                if "/arama/" in url:
                    return search_html
                if "fiyati,5103996" in url:
                    return detail_html
                raise BlockedError("should not exceed max_history_pages")

        ak_http = DummyAkakceHistHttp()
        hist_out: list[dict] = []
        ak_offers, _ = search_akakce_for_queries(
            ["snickers 50 gr", "snickers beyaz 50 gr"],
            ak_http,
            SnackFilter(self.cfg),
            today=today,
            history_out=hist_out,
            max_history_pages=1,
        )
        self.assertGreaterEqual(len(ak_offers), 1)
        self.assertEqual(len(hist_out), 5)
        self.assertEqual(sum(1 for u in ak_http.urls if "fiyati," in u), 1)

        # Verify web_exporter & reporter serialize new history fields + Tarihi Dip badge
        out_json = self.proj_dir / "docs" / "data.json"
        payload = export_web_data([], res, {}, self.cfg, out_json)
        self.assertIn("user_blocklist", payload)
        bim_ser = next(
            d
            for bucket in ("featured", "extreme", "yetersiz", "zayif")
            for d in payload["deals"][bucket]
            if d["market"] == "BİM"
        )
        self.assertTrue(bim_ser["is_historic_low"])
        self.assertAlmostEqual(bim_ser["history_avg_tl_per_kg"], 1000.0, places=1)
        self.assertAlmostEqual(bim_ser["history_min_tl_per_kg"], 900.0, places=1)
        self.assertAlmostEqual(bim_ser["history_diff_pct"], -30.0, places=1)
        self.assertEqual(bim_ser["history_source"], "6 Aylık Akakçe")

        md = generate_markdown_report([], res, {}, self.cfg, self.proj_dir / "reports" / "hist.md")
        self.assertIn("📉 Tarihi Dip", md)

    def test_focused_notifications_only_featured_and_upcoming_extreme(self) -> None:
        today = date(2026, 12, 23)
        offers = [
            # 1. Featured active deal (Milka Çikolata Rüyası >= 30% cheaper) -> MUST alert
            finalize_offer(
                market="BİM",
                source="bim.com.tr",
                product_name="Milka Çikolata Rüyası 100 g",
                brand="Milka",
                checkout_price=35.0,
                regular_price=60.0,
                today=today,
            ),
            finalize_offer(
                market="Migros",
                source="migros.com.tr",
                product_name="Milka Çikolata Rüyası 100 g",
                brand="Milka",
                checkout_price=60.0,
                today=today,
                is_snack_baseline=True,
            ),
            # 2. Non-featured EXTREME deal (Cipso >= 30% cheaper) -> MUST NOT alert
            finalize_offer(
                market="A101",
                source="a101.com.tr",
                product_name="Cipso Patates Cipsi 125 g",
                brand="Cipso",
                checkout_price=28.0,
                today=today,
            ),
            finalize_offer(
                market="Migros",
                source="migros.com.tr",
                product_name="Cipso Patates Cipsi 125 g",
                brand="Cipso",
                checkout_price=50.0,
                today=today,
                is_snack_baseline=True,
            ),
            # 3. Upcoming BEKLE (EXTREME) -> MUST alert
            finalize_offer(
                market="ŞOK",
                source="sokmarket.com.tr",
                product_name="Haribo Altın Ayıcık 130 g",
                brand="Haribo",
                checkout_price=32.5,
                date_text="25-31 Aralık 2026",
                today=today,
            ),
            finalize_offer(
                market="Migros",
                source="migros.com.tr",
                product_name="Haribo Altın Ayıcık 130 g",
                brand="Haribo",
                checkout_price=65.0,
                today=today,
                is_snack_baseline=True,
            ),
            # 4. Upcoming BEKLE (İNDİRİMLİ) (-20% vs rival) -> MUST NOT alert
            finalize_offer(
                market="A101",
                source="a101.com.tr",
                product_name="Tadelle Sütlü Çikolata 30 g",
                brand="Tadelle",
                checkout_price=24.0,
                date_text="25-31 Aralık 2026",
                today=today,
            ),
            finalize_offer(
                market="Migros",
                source="migros.com.tr",
                product_name="Tadelle Sütlü Çikolata 30 g",
                brand="Tadelle",
                checkout_price=30.0,
                today=today,
                is_snack_baseline=True,
            ),
        ]
        res = evaluate_offers(offers, self.cfg, db=self.db, today=today)
        self.assertEqual(len(res["featured"]), 1)
        self.assertEqual(len(res["extreme"]), 2)  # Milka + Cipso
        self.assertEqual(
            [e.upcoming_verdict for e in res["upcoming"]],
            ["BEKLE (EXTREME)", "BEKLE (İNDİRİMLİ)"],
        )
        res["featured"][0].is_historic_low = True

        class DummyNotifyClient:
            def __init__(self) -> None:
                self.posts: list[tuple[str, dict]] = []

            def post(self, url: str, json: dict, timeout: float = 10.0):
                self.posts.append((url, json))
                return SimpleNamespace(status_code=200)

        http = SimpleNamespace(_client=DummyNotifyClient())
        with patch.dict(os.environ, {"NTFY_TOPIC": "focus-topic-123"}, clear=True):
            out = send_extreme_notifications(res, self.db, http)

        self.assertEqual(out["sent"], 2)
        self.assertEqual(out["errors"], 0)
        self.assertEqual(len(http._client.posts), 1)
        payload = http._client.posts[0][1]
        self.assertEqual(payload["title"], "⭐ Sana Özel Fırsat (2)")
        msg = payload["message"]
        self.assertIn("⭐ BİM: Milka Çikolata Rüyası 100 g", msg)
        self.assertIn("📉 Tarihi Dip", msg)
        self.assertIn("📅 GELECEK: (25.12) ŞOK: Haribo Altın Ayıcık 130 g", msg)
        self.assertNotIn("Cipso", msg)
        self.assertNotIn("Tadelle", msg)

        # Upcoming-only extreme notification uses calendar title and skips non-featured extreme
        res_upcoming_only = {
            "featured": [],
            "extreme": [e for e in res["extreme"] if e.offer.brand == "Cipso"],
            "upcoming": [res["upcoming"][1]],  # Only BEKLE (İNDİRİMLİ)
        }
        with patch.dict(os.environ, {"NTFY_TOPIC": "focus-topic-123"}, clear=True):
            out_skip = send_extreme_notifications(res_upcoming_only, self.db, http)
        self.assertEqual(out_skip["sent"], 0)
        self.assertEqual(out_skip["skipped"], "no_new_deals")

    def test_user_blocklist_dynamic_loading_and_deploy_preservation(self) -> None:
        from scripts.deploy_github import collect_project_files, merge_user_blocklist_bytes

        # 1. Safe fallback on missing or corrupt user_blocklist.json
        self.assertEqual(load_user_blocklist(self.proj_dir), {"blocked_brands": [], "blocked_keywords": []})
        bl_path = self.proj_dir / "data" / "user_blocklist.json"
        bl_path.write_text("{corrupt-json", encoding="utf-8")
        self.assertEqual(load_user_blocklist(self.proj_dir), {"blocked_brands": [], "blocked_keywords": []})

        # 2. Dynamic loading from <project_root>/data/user_blocklist.json without touching config.yaml
        bl_path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "blocked_brands": ["Haribo", "  haribo  ", "Lay's"],
                    "blocked_keywords": ["vişneli", "karamel"],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        loaded_bl = load_user_blocklist(self.proj_dir)
        self.assertEqual(loaded_bl["blocked_brands"], ["Haribo", "Lay's"])
        self.assertEqual(loaded_bl["blocked_keywords"], ["vişneli", "karamel"])

        sf = SnackFilter(self.cfg)
        self.assertEqual(sf.evaluate("Haribo Altın Ayıcık 130 g", "Haribo"), (False, "user_blocked_brand"))
        self.assertEqual(sf.evaluate("Lays Klasik Patates Cipsi 125 g", "Lays"), (False, "user_blocked_brand"))
        self.assertEqual(sf.evaluate("Eti Browni Vişneli Kek 50 g", "Eti"), (False, "user_blocked_keyword"))
        self.assertEqual(sf.evaluate("Snickers Bar Çikolata 50 g", "Snickers"), (True, "ok"))

        # Test override via cfg["_user_blocklist"]
        sf_override = SnackFilter({**self.cfg, "_user_blocklist": {"blocked_brands": ["Şölen"], "blocked_keywords": []}})
        self.assertEqual(sf_override.evaluate("Şölen Nutymax 44 g", "Şölen"), (False, "user_blocked_brand"))
        self.assertEqual(sf_override.evaluate("Haribo Altın Ayıcık 130 g", "Haribo"), (True, "ok"))

        # 3. Real repo deploy_github collector includes data/user_blocklist.json & sw.js v8 + UI Migros Hemen & rival pack
        real_root = Path(load_config()["_project_root"])
        collected = {p for p, _ in collect_project_files(real_root)}
        self.assertIn("data/user_blocklist.json", collected)
        sw_text = (real_root / "docs" / "sw.js").read_text(encoding="utf-8")
        self.assertIn("cankiri-firsat-shell-v8", sw_text)
        html_text = (real_root / "docs" / "index.html").read_text(encoding="utf-8")
        self.assertIn('"Migros Hemen"', html_text)
        self.assertIn(".m-migroshemen", html_text)
        self.assertIn("#000000", html_text)
        self.assertIn("cheapest_rival_equiv_price", html_text)
        self.assertIn("cheapest_rival_pack_label", html_text)

        # 4. merge_user_blocklist_bytes preserves remote phone blocks on PC deploys
        empty_local = json.dumps({"version": 1, "blocked_brands": [], "blocked_keywords": []}).encode("utf-8")
        remote_phone = json.dumps(
            {"version": 1, "blocked_brands": ["Şölen"], "blocked_keywords": ["naneli"]},
            ensure_ascii=False,
        ).encode("utf-8")
        merged_bytes, action, b_cnt, k_cnt = merge_user_blocklist_bytes(empty_local, remote_phone)
        self.assertEqual(action, "keep_remote")
        self.assertIsNone(merged_bytes)
        self.assertEqual((b_cnt, k_cnt), (1, 1))

        local_extra = json.dumps(
            {"version": 1, "blocked_brands": ["şölen", "Haribo"], "blocked_keywords": ["vişneli"]},
            ensure_ascii=False,
        ).encode("utf-8")
        merged_bytes2, action2, b_cnt2, k_cnt2 = merge_user_blocklist_bytes(local_extra, remote_phone)
        self.assertEqual(action2, "merged")
        self.assertIsNotNone(merged_bytes2)
        assert merged_bytes2 is not None
        merged_doc = json.loads(merged_bytes2.decode("utf-8"))
        self.assertEqual(merged_doc["blocked_brands"], ["Şölen", "Haribo"])
        self.assertEqual(merged_doc["blocked_keywords"], ["naneli", "vişneli"])
        self.assertEqual((b_cnt2, k_cnt2), (2, 2))

        merged_bytes3, action3, _, _ = merge_user_blocklist_bytes(local_extra, empty_local)
        self.assertEqual(action3, "keep_local")
        self.assertIsNone(merged_bytes3)


class TestMigrosRestAndNonFoodFilters(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = load_config()
        self.tmp = tempfile.TemporaryDirectory()
        self.proj_dir = Path(self.tmp.name)
        (self.proj_dir / "data").mkdir(parents=True, exist_ok=True)
        (self.proj_dir / "docs").mkdir(parents=True, exist_ok=True)
        (self.proj_dir / "reports").mkdir(parents=True, exist_ok=True)
        self.cfg = {**self.cfg, "_project_root": str(self.proj_dir), "_user_blocklist": {"blocked_brands": [], "blocked_keywords": []}}
        self.sf = SnackFilter(self.cfg)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_non_food_kolonya_and_hygiene_rejected_while_elit_chocolate_kept(self) -> None:
        import yaml

        # _parse_simple_yaml must match yaml.safe_load on real config.yaml
        real_cfg_text = (Path(load_config()["_project_root"]) / "config.yaml").read_text(encoding="utf-8")
        self.assertEqual(_parse_simple_yaml(real_cfg_text), yaml.safe_load(real_cfg_text))

        # Non-food / personal care / hygiene / cleaning MUST be rejected even on snack brands like Elit
        rejected = [
            ("Elit Limon Kolonyası 1 Lt", "Elit", ""),
            ("Elit Limon Kolonyası 400 ml", "Elit", ""),
            ("Eyüp Sabri Tuncer Klasik Limon Kolonyası 400 ml", "Eyüp Sabri Tuncer", ""),
            ("Dove Nemlendirici Duş Jeli 500 ml", "Dove", ""),
            ("Head & Shoulders Şampuanı 400 ml", "Head & Shoulders", ""),
            ("Fairy Bulaşık Deterjanı 1 L", "Fairy", ""),
            ("Domestos Çamaşır Suyu 750 ml", "Domestos", ""),
            ("Yumoş Extra Yumuşatıcı 1440 ml", "Yumoş", ""),
            ("Selpak Tuvalet Kağıdı 16'lı", "Selpak", ""),
            ("Papia Kağıt Havlu 6'lı", "Papia", ""),
            ("Colgate Diş Macunu 75 ml", "Colgate", ""),
            ("Sleepy Islak Mendil 90'lı", "Sleepy", ""),
            ("Prima Bebek Bezi 4 Beden", "Prima", ""),
            ("Koroplast Çöp Poşeti Orta Boy", "Koroplast", ""),
            ("Elit Özel Seri 100 ml", "Elit", "Kişisel Bakım · Parfüm & Deodorant"),
        ]
        for name, brand, cat in rejected:
            keep, reason = self.sf.evaluate(name, brand, cat)
            self.assertFalse(keep, f"Should reject non-food item: {name} (cat={cat})")
            self.assertEqual(reason, "excluded_category", f"Unexpected reason for {name}: {reason}")

        # Real Elit chocolate MUST be allowed (when not in user blocklist)
        for name in (
            "Elit Bitter Çikolata 80 g",
            "Elit Sütlü Çikolata 100 g",
            "Elit Gourmet Antep Fıstıklı Çikolata 90 g",
        ):
            keep1, reason1 = self.sf.evaluate(name, "Elit", "Atıştırmalık · Çikolata")
            keep2, reason2 = self.sf.evaluate(name, "Elit", "Atıştırmalık · Çikolata", require_snack_keyword=True)
            self.assertTrue(keep1, f"Should keep {name}, got {reason1}")
            self.assertTrue(keep2, f"Should keep {name} (req_snack), got {reason2}")

    def test_migros_sanal_and_hemen_rest_parsing_and_robots_compliance(self) -> None:
        from market_takip.connectors.migros import (
            MIGROS_HEMEN_FEEDS,
            MIGROS_SANAL_FEEDS,
            MIGROS_SANAL_SEARCH_URL,
            MIGROS_HEMEN_SEARCH_URL,
            run_migros,
            run_migros_hemen,
            search_migros_for_queries,
        )

        # Robots.txt compliance: no /arama paths anywhere
        all_urls = [u for _, u, _, _, _ in (MIGROS_SANAL_FEEDS + MIGROS_HEMEN_FEEDS)] + [
            MIGROS_SANAL_SEARCH_URL,
            MIGROS_HEMEN_SEARCH_URL,
        ]
        for u in all_urls:
            self.assertNotIn("/arama", u)
            self.assertIn("/rest/", u)

        sanal_items = [
            {
                "status": "IN_SALE",
                "name": "Snickers Sütlü Çikolata 50 G",
                "brand": {"name": "Snickers"},
                "prettyName": "snickers-sutlu-cikolata-50-g-p-101",
                "regularPrice": 4990,
                "shownPrice": 3490,
                "discountRate": 30,
                "loyaltyPromotionId": 12345,
                "category": {"name": "Çikolata"},
                "crmDiscountTags": [],
                "badges": [{"name": "PRICE_PROMOTED", "value": "İndirim"}],
            },
            {
                "status": "IN_SALE",
                "name": "Haribo Altın Ayıcık Yumuşak Şeker 130 G",
                "brand": {"name": "Haribo"},
                "prettyName": "haribo-altin-ayicik-130-g-p-102",
                "regularPrice": 11990,
                "shownPrice": 11990,
                "crmDiscountTags": [{"tag": "50 TL SEPETTE 69,9 TL"}],
                "badges": [],
            },
            {
                "status": "IN_SALE",
                "name": "Eti Browni Intense Çikolata Kaplı Kek 50 G",
                "brand": {"name": "Eti"},
                "prettyName": "eti-browni-intense-50-g-p-103",
                "regularPrice": 3000,
                "shownPrice": 3000,
                "crmDiscountTags": [{"tag": "Sepette 1 adet hediye"}],
                "badges": [{"name": "CROSS_PROMOTED", "value": "Birlikte Al"}],
            },
            {
                "status": "OUT_OF_STOCK",
                "name": "Twix Xtra Çikolata 75 G",
                "brand": {"name": "Twix"},
                "prettyName": "twix-xtra-75-g-p-104",
                "regularPrice": 5000,
                "shownPrice": 3000,
            },
            {
                "status": "IN_SALE",
                "name": "Elit Limon Kolonyası 400 ml",
                "brand": {"name": "Elit"},
                "prettyName": "elit-limon-kolonyasi-400-ml-p-105",
                "regularPrice": 9990,
                "shownPrice": 6990,
                "category": {"name": "Kolonya"},
            },
        ]

        hemen_items = [
            {
                "status": "IN_SALE",
                "name": "Magnum Classic Dondurma 100 ml",
                "brand": {"name": "Magnum"},
                "prettyName": "magnum-classic-100-ml-p-201",
                "regularPrice": 8000,
                "shownPrice": 8000,
                "crmDiscountTags": [{"tag": "3 Al 2 Öde"}],
                "badges": [{"name": "CROSS_PROMOTED", "value": "3 Al 2 Öde"}],
            },
            {
                "status": "IN_SALE",
                "name": "Şölen Nutymax Antep Fıstıklı 44 g",
                "brand": {"name": "Şölen"},
                "prettyName": "solen-nutymax-44-g-p-202",
                "regularPrice": 4000,
                "shownPrice": 4000,
                "badges": [{"name": "CROSS_PROMOTED", "value": "2.si %50"}],
            },
        ]

        class DummyMigrosHttp:
            def __init__(self) -> None:
                self.urls: list[str] = []

            def get_text(self, url: str, **kwargs) -> str:
                self.urls.append(url)
                if "/rest/hemen/search/screens/products" in url:
                    items = [hemen_items[0]]
                elif "/rest/search/screens/products" in url:
                    items = [sanal_items[0]]
                elif "/rest/hemen/" in url:
                    items = hemen_items if "sayfa=1" in url else []
                else:
                    items = sanal_items if "sayfa=1" in url else []
                return json.dumps(
                    {
                        "successful": True,
                        "data": {
                            "searchInfo": {
                                "pageCount": 1,
                                "hitCount": len(items),
                                "storeProductInfos": items,
                            }
                        },
                    }
                )

        http = DummyMigrosHttp()
        today = date(2026, 12, 26)
        sanal_res = run_migros(self.cfg, self.sf, today=today, http_client=http)
        hemen_res = run_migros_hemen(self.cfg, self.sf, today=today, http_client=http)

        self.assertEqual(sanal_res.status, "OK")
        self.assertEqual(sanal_res.market, "Migros")
        self.assertEqual(len(sanal_res.offers), 3)
        by_brand = {o.brand: o for o in sanal_res.offers}
        self.assertNotIn("Twix", by_brand)  # OUT_OF_STOCK skipped
        self.assertNotIn("Elit", by_brand)  # Kolonya rejected

        snk = by_brand["Snickers"]
        self.assertAlmostEqual(snk.checkout_price, 34.90, places=2)
        self.assertAlmostEqual(snk.regular_price or 0.0, 49.90, places=2)
        self.assertEqual(snk.condition_type, ConditionType.CARD_REQUIRED)
        self.assertEqual(snk.url, "https://www.migros.com.tr/snickers-sutlu-cikolata-50-g-p-101")

        har = by_brand["Haribo"]
        self.assertAlmostEqual(har.checkout_price, 69.90, places=2)
        self.assertAlmostEqual(har.regular_price or 0.0, 119.90, places=2)
        self.assertEqual(har.condition_type, ConditionType.BASKET_THRESHOLD)

        brw = by_brand["Eti"]
        self.assertEqual(brw.condition_type, ConditionType.MULTI_BUY)
        self.assertAlmostEqual(brw.effective_unit_price, 15.00, places=2)

        self.assertEqual(hemen_res.status, "OK")
        self.assertEqual(hemen_res.market, "Migros Hemen")
        self.assertEqual(len(hemen_res.offers), 2)
        h_by_brand = {o.brand: o for o in hemen_res.offers}
        self.assertEqual(h_by_brand["Magnum"].condition_type, ConditionType.MULTI_BUY)
        self.assertAlmostEqual(h_by_brand["Magnum"].effective_unit_price, 53.33, places=2)
        self.assertEqual(h_by_brand["Magnum"].url, "https://www.migros.com.tr/hemen/magnum-classic-100-ml-p-201")
        self.assertEqual(h_by_brand["Şölen"].condition_type, ConditionType.MULTI_BUY)
        self.assertAlmostEqual(h_by_brand["Şölen"].effective_unit_price, 30.00, places=2)

        # Targeted search queries both Sanal and Hemen
        found, checked = search_migros_for_queries(["snickers"], http, self.sf, today=today)
        self.assertEqual(checked, [("snickers", 2)])
        self.assertEqual({o.market for o in found}, {"Migros", "Migros Hemen"})
        self.assertTrue(all("/arama" not in u for u in http.urls))

    def test_migros_snapshot_roundtrip_staleness_and_run_fallback(self) -> None:
        from market_takip import run as run_mod
        from market_takip.connectors.migros import load_migros_snapshot, save_migros_snapshot

        today = datetime.now().date()
        o_sanal = finalize_offer(
            market="Migros",
            source="migros.com.tr",
            product_name="Snickers Bar Çikolata 50 g",
            brand="Snickers",
            checkout_price=34.90,
            regular_price=49.90,
            condition_text="Money ile",
            today=today,
        )
        o_hemen = finalize_offer(
            market="Migros Hemen",
            source="migros.com.tr/hemen",
            product_name="Magnum Classic Dondurma 100 ml",
            brand="Magnum",
            checkout_price=65.00,
            regular_price=95.00,
            today=today,
        )
        o_extra = finalize_offer(
            market="Migros Hemen",
            source="migros.com.tr/hemen (arama)",
            product_name="Haribo Altın Ayıcık Yumuşak Şeker 130 g",
            brand="Haribo",
            checkout_price=45.00,
            regular_price=75.00,
            today=today,
        )
        sanal_res = MarketRunResult(market="Migros", source="migros.com.tr", status="OK", offers=[o_sanal], raw_count=1, kept_count=1, note="sanal")
        hemen_res = MarketRunResult(market="Migros Hemen", source="migros.com.tr/hemen", status="OK", offers=[o_hemen], raw_count=1, kept_count=1, note="hemen")

        snap_path = self.proj_dir / "data" / "migros_snapshot.json"
        save_migros_snapshot(snap_path, sanal_res, hemen_res, extra_offers=[o_extra], verified_queries=[("haribo altin", 1)])

        loaded = load_migros_snapshot(snap_path, max_age_hours=36.0, today=today)
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertEqual(loaded["sanal"].market, "Migros")
        self.assertEqual(len(loaded["sanal"].offers), 1)
        self.assertEqual(loaded["hemen"].market, "Migros Hemen")
        self.assertEqual(len(loaded["hemen"].offers), 1)
        self.assertEqual(len(loaded["extra_offers"]), 1)
        self.assertEqual(loaded["verified_queries"], [("haribo altin", 1)])

        # Stale snapshot returns None
        stale_path = self.proj_dir / "data" / "migros_stale.json"
        raw_doc = json.loads(snap_path.read_text(encoding="utf-8"))
        raw_doc["generated_at_utc"] = (datetime.now(timezone.utc) - timedelta(hours=40)).isoformat(timespec="seconds")
        stale_path.write_text(json.dumps(raw_doc), encoding="utf-8")
        self.assertIsNone(load_migros_snapshot(stale_path, max_age_hours=36.0, today=today))

        # Corrupt / missing snapshot returns None
        corrupt_path = self.proj_dir / "data" / "migros_corrupt.json"
        corrupt_path.write_text("{not-json", encoding="utf-8")
        self.assertIsNone(load_migros_snapshot(corrupt_path))
        self.assertIsNone(load_migros_snapshot(self.proj_dir / "data" / "missing.json"))

        # run.py falls back to data/migros_snapshot.json when live Migros & Migros Hemen are BLOCKED
        blocked_sanal = MarketRunResult(market="Migros", source="migros.com.tr", status="BLOCKED", offers=[], note="HTTP 403")
        blocked_hemen = MarketRunResult(market="Migros Hemen", source="migros.com.tr/hemen", status="BLOCKED", offers=[], note="HTTP 403")
        test_cfg = {
            **self.cfg,
            "a101_app": {**self.cfg.get("a101_app", {}), "enabled": False},
            "getir_app": {**self.cfg.get("getir_app", {}), "enabled": False},
        }
        with (
            patch.object(run_mod, "load_config", return_value=test_cfg),
            patch.object(run_mod, "run_migros", return_value=blocked_sanal),
            patch.object(run_mod, "run_migros_hemen", return_value=blocked_hemen),
            patch.object(run_mod, "search_migros_for_queries") as mock_search_mg,
        ):
            rc = run_mod.main(["--markets", "migros,migros_hemen", "--no-browser", "--no-vision", "--no-verify"])
        self.assertEqual(rc, 0)
        mock_search_mg.assert_not_called()
        out_data = json.loads((self.proj_dir / "docs" / "data.json").read_text(encoding="utf-8"))
        markets_by_name = {m["market"]: m for m in out_data["markets"]}
        self.assertEqual(markets_by_name["Migros"]["status"], "OK")
        self.assertIn("TR snapshot", markets_by_name["Migros"]["source"])
        self.assertEqual(markets_by_name["Migros Hemen"]["status"], "OK")
        self.assertIn("TR snapshot", markets_by_name["Migros Hemen"]["source"])

    def test_sync_yunus_migros_hook_fault_isolation_and_push_ordering(self) -> None:
        from scripts import sync_yunus

        today = date(2026, 12, 26)
        o_yn = finalize_offer(
            market="Yunus Online",
            source="yunusonline.com",
            product_name="Haribo Altın Ayıcık Yumuşak Şeker 130 g",
            brand="Haribo",
            checkout_price=59.90,
            today=today,
        )
        o_mg = finalize_offer(
            market="Migros",
            source="migros.com.tr",
            product_name="Snickers Bar Çikolata 50 g",
            brand="Snickers",
            checkout_price=34.90,
            regular_price=49.90,
            today=today,
        )
        yn_res = MarketRunResult(market="Yunus Online", source="yunusonline.com", status="OK", offers=[o_yn], raw_count=1, kept_count=1)
        mg_res = MarketRunResult(market="Migros", source="migros.com.tr", status="OK", offers=[o_mg], raw_count=1, kept_count=1)

        # 1. Fault isolation: Migros failure never raises or aborts collect_migros_snapshot
        with (
            patch.object(sync_yunus, "run_migros", side_effect=RuntimeError("boom sanal")),
            patch.object(sync_yunus, "run_migros_hemen", side_effect=RuntimeError("boom hemen")),
        ):
            res_none = sync_yunus.collect_migros_snapshot(
                self.cfg,
                SimpleNamespace(),  # type: ignore[arg-type]
                self.sf,
                self.proj_dir / "data" / "migros_fail.json",
                no_verify=True,
            )
        self.assertIsNone(res_none)
        self.assertFalse((self.proj_dir / "data" / "migros_fail.json").exists())

        # 2. Push ordering: data/migros_snapshot.json (trigger_scan=False) pushed BEFORE data/yunus_snapshot.json
        pushed: list[tuple[str, bool]] = []

        def fake_push(*, remote_path, trigger_scan, **kwargs):
            pushed.append((remote_path, bool(trigger_scan)))
            return {"commit_sha": "abc12345", "scan_triggered": bool(trigger_scan)}

        yn_out = self.proj_dir / "data" / "yunus_snapshot.json"
        mg_out = self.proj_dir / "data" / "migros_snapshot.json"
        with (
            patch.dict(os.environ, {"GITHUB_TOKEN": "dummy-token"}, clear=False),
            patch.object(sync_yunus, "load_config", return_value=self.cfg),
            patch.object(sync_yunus, "run_yunus", return_value=yn_res),
            patch.object(sync_yunus, "run_migros", return_value=mg_res),
            patch.object(sync_yunus, "run_migros_hemen", return_value=MarketRunResult(market="Migros Hemen", source="migros.com.tr/hemen", status="OK", offers=[])),
            patch.object(sync_yunus, "push_snapshot_to_github", side_effect=fake_push),
        ):
            rc = sync_yunus.main(
                [
                    "--push",
                    "--trigger-scan",
                    "--no-verify",
                    "--output",
                    str(yn_out),
                    "--migros-output",
                    str(mg_out),
                    "--env-file",
                    str(self.proj_dir / "no_env"),
                ]
            )
        self.assertEqual(rc, 0)
        self.assertTrue(yn_out.exists())
        self.assertTrue(mg_out.exists())
        self.assertEqual(
            pushed,
            [
                ("data/migros_snapshot.json", False),
                ("data/yunus_snapshot.json", True),
            ],
        )

    def test_deploy_github_preserves_newer_remote_migros_snapshot(self) -> None:
        import base64
        from scripts import deploy_github

        # Create a minimal fake project with an older local migros_snapshot.json and one regular file
        (self.proj_dir / "README.md").write_text("hello", encoding="utf-8")
        local_snap = {"version": 1, "generated_at_utc": "2026-12-25T10:00:00+00:00", "sanal": None, "hemen": None, "extra_offers": []}
        remote_snap = {"version": 1, "generated_at_utc": "2026-12-26T12:00:00+00:00", "sanal": {"offers": []}, "hemen": None, "extra_offers": []}
        (self.proj_dir / "data" / "migros_snapshot.json").write_text(json.dumps(local_snap), encoding="utf-8")

        remote_b64 = base64.b64encode(json.dumps(remote_snap).encode("utf-8")).decode("ascii")
        captured_tree: list[dict[str, str]] = []
        uploaded_blobs: list[str] = []

        class FakeResp:
            def __init__(self, status_code: int, payload: Any = None) -> None:
                self.status_code = status_code
                self._payload = payload or {}
                self.text = json.dumps(self._payload)

            def json(self) -> Any:
                return self._payload

        class FakeGhClient:
            def __init__(self, *a, **kw) -> None:
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def get(self, url: str):
                if url.endswith("/user"):
                    return FakeResp(200, {"login": "tester"})
                if url.endswith("/repos/tester/market-takip"):
                    return FakeResp(200, {"default_branch": "main"})
                if url.endswith("/git/ref/heads/main"):
                    return FakeResp(200, {"object": {"sha": "parentsha123"}})
                if "/contents/data/migros_snapshot.json" in url:
                    return FakeResp(200, {"sha": "remote_migros_sha_999", "content": remote_b64})
                return FakeResp(404)

            def post(self, url: str, json: Any = None):
                if url.endswith("/git/blobs"):
                    raw = base64.b64decode(json["content"].encode("ascii")).decode("utf-8", errors="ignore")
                    uploaded_blobs.append(raw)
                    return FakeResp(201, {"sha": f"blob_{len(uploaded_blobs)}"})
                if url.endswith("/git/trees"):
                    captured_tree.extend(json["tree"])
                    return FakeResp(201, {"sha": "treesha123"})
                if url.endswith("/git/commits"):
                    return FakeResp(201, {"sha": "commitsha123"})
                if url.endswith("/pages"):
                    return FakeResp(409)
                if "/dispatches" in url:
                    return FakeResp(204)
                return FakeResp(200)

            def patch(self, url: str, json: Any = None):
                return FakeResp(200)

        with patch.object(deploy_github.httpx, "Client", FakeGhClient):
            rc = deploy_github.deploy("market-takip", "fake-token", self.proj_dir)
        self.assertEqual(rc, 0)
        by_path = {e["path"]: e["sha"] for e in captured_tree}
        self.assertEqual(by_path.get("data/migros_snapshot.json"), "remote_migros_sha_999")
        # Older local migros_snapshot.json must NOT have been uploaded as a blob
        self.assertFalse(any("2026-12-25T10:00:00" in b for b in uploaded_blobs))


class TestMultiPackBimAktuelAndLeakRegressions(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = load_config()
        self.tmp = tempfile.TemporaryDirectory()
        self.proj_dir = Path(self.tmp.name)
        (self.proj_dir / "data").mkdir(parents=True, exist_ok=True)
        (self.proj_dir / "docs").mkdir(parents=True, exist_ok=True)
        (self.proj_dir / "reports").mkdir(parents=True, exist_ok=True)
        self.cfg = {
            **self.cfg,
            "_project_root": str(self.proj_dir),
            "_user_blocklist": {"blocked_brands": [], "blocked_keywords": []},
        }
        self.db = MarketDB(self.proj_dir / "test.db")
        self.sf = SnackFilter(self.cfg)

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def test_extract_pack_count_is_combo_bundle_and_non_adjacent_weights(self) -> None:
        # extract_pack_count positive & false-positive checks
        self.assertEqual(extract_pack_count("Tadelle Fındıklı 2 x 62 g"), 2)
        self.assertEqual(extract_pack_count("Tadelle Fındıklı 62 g x 2"), 2)
        self.assertEqual(extract_pack_count("Eti Karam Gurme x 3"), 3)
        self.assertEqual(extract_pack_count("Eti Karam Gurme (x2)"), 2)
        self.assertEqual(extract_pack_count("Patos Acılı Paketi 2 Adet"), 2)
        self.assertEqual(extract_pack_count("La Lorraine Berliner Paketi 4 Ürün"), 4)
        self.assertEqual(extract_pack_count("Snickers 3'lü Paket"), 3)
        self.assertEqual(extract_pack_count("7Days Kruvasan 60 g"), 1)
        self.assertEqual(extract_pack_count("Cheetos 3D Mısır Çerezi 80 g"), 1)
        self.assertEqual(extract_pack_count("Haribo Altın Ayıcık 100 g"), 1)
        self.assertEqual(extract_pack_count("Eti Browni 1 Adet"), 1)

        # is_combo_bundle positive checks
        self.assertTrue(is_combo_bundle("Doritos Taco 114 G + Jalapeno Dip Sos 50 G"))
        self.assertTrue(is_combo_bundle("Lays Klasik & Ruffles Ketçap 2 Adet"))
        self.assertTrue(is_combo_bundle("Doritos & Çerezza & Ruffles Paketi 4 Adet"))
        self.assertTrue(is_combo_bundle("Kinder Joy & Kinder Pingui 4 Adet"))
        self.assertTrue(is_combo_bundle("Lay's Ruffles Doritos 2'li Avantaj Paketi 176 G"))

        # is_combo_bundle single-SKU flavor preservation
        self.assertFalse(is_combo_bundle("Pringles Orijinal & Ekşi Krema 165 g"))
        self.assertFalse(is_combo_bundle("Algida Magnum Double Karadut & Böğürtlen 85 ml"))
        self.assertFalse(is_combo_bundle("Eti Tutku Fındık & Kakao 100 g"))
        self.assertFalse(is_combo_bundle("Milka Cookies & Cream 100 g"))
        self.assertFalse(is_combo_bundle("Haribo Friends & Party 160 g"))
        self.assertFalse(is_combo_bundle("Eti Browni Intense 50 g"))

        # Non-adjacent & parenthesized weight multiplier parsing
        self.assertEqual(parse_weight("Patos Acılı 50 g Özel Paket x 2"), (100.0, "g"))
        self.assertEqual(parse_weight("Tadelle Sütlü 70 g (x2)"), (140.0, "g"))
        self.assertEqual(parse_weight("Tadelle Sütlü 70 gr (2'li)"), (140.0, "g"))
        self.assertEqual(parse_weight("Eti Canga 45 g Klasik x 3"), (135.0, "g"))
        # Cheetos Shots 3'lü Paket 42 G stays 42g total (3x14g)
        self.assertEqual(parse_weight("Cheetos Shots 3'lü Paket 42 G"), (42.0, "g"))

    def test_multipack_weightless_comparison_combo_rejection_and_equiv_export(self) -> None:
        today = date(2026, 12, 27)
        offers = [
            # 1. Weightless 2 Adet vs 1 Adet: per-unit 145.99/2 = 72.995 vs 75.0 -> -2.7% (ZAYIF), NOT +94.7% or fake EXTREME
            finalize_offer(
                market="GetirBüyük",
                source="GetirBüyük Uygulama (Android)",
                product_name="Patos Acılı Paketi 2 Adet",
                brand="Patos",
                checkout_price=145.99,
                today=today,
            ),
            finalize_offer(
                market="Migros",
                source="migros.com.tr",
                product_name="Patos Acılı Paketi",
                brand="Patos",
                checkout_price=75.00,
                today=today,
            ),
            # 2. Combo bundle must NOT match plain single SKU
            finalize_offer(
                market="Migros",
                source="migros.com.tr",
                product_name="Doritos Taco 114 G + Jalapeno Dip Sos 50 G",
                brand="Doritos",
                checkout_price=119.90,
                today=today,
            ),
            finalize_offer(
                market="ŞOK",
                source="sokmarket.com.tr",
                product_name="Doritos Taco Mısır Cipsi 114 G",
                brand="Doritos",
                checkout_price=49.90,
                today=today,
            ),
            # 3. Single-pack target vs 2x70g multi-pack rival -> exports cheapest_rival_equiv_price & pack_label
            finalize_offer(
                market="Migros",
                source="migros.com.tr",
                product_name="Tadelle King Fındıklı Çikolata 70 g",
                brand="Tadelle",
                checkout_price=30.00,
                today=today,
            ),
            finalize_offer(
                market="Getir",
                source="Getir Uygulama (Android)",
                product_name="Tadelle King Fındıklı Çikolata 2 x 70 g",
                brand="Tadelle",
                checkout_price=98.99,
                today=today,
                is_snack_baseline=True,
            ),
            # 4. Pukka Kurutulmuş Domatesli must NOT match Pukka Trüf Mantarlı
            finalize_offer(
                market="Migros",
                source="migros.com.tr",
                product_name="Pukka Kurutulmuş Domatesli Patates Cipsi 70 G",
                brand="Pukka",
                checkout_price=59.90,
                today=today,
            ),
            finalize_offer(
                market="Migros Hemen",
                source="migros.com.tr/hemen",
                product_name="Pukka Trüf Mantarlı Patates Cipsi 70 G",
                brand="Pukka",
                checkout_price=134.90,
                today=today,
            ),
        ]
        res = evaluate_offers(offers, self.cfg, db=self.db, today=today)
        all_evs = [
            ev
            for k in ("extreme", "yetersiz", "zayif", "karsilastirilamadi")
            for ev in res[k]
        ]
        by_name_mkt = {(ev.offer.market, ev.offer.product_name): ev for ev in all_evs}

        # Weightless 2 Adet vs 1 Adet
        gb_patos = by_name_mkt[("GetirBüyük", "Patos Acılı Paketi 2 Adet")]
        self.assertEqual(gb_patos.cheapest_rival_market, "Migros")
        self.assertAlmostEqual(gb_patos.diff_pct or 0.0, -2.7, places=1)
        mig_patos = by_name_mkt[("Migros", "Patos Acılı Paketi")]
        self.assertEqual(mig_patos.cheapest_rival_market, "GetirBüyük")
        self.assertEqual(mig_patos.cheapest_rival_pack_count, 2)
        self.assertEqual(mig_patos.cheapest_rival_pack_label, "2'li")
        self.assertAlmostEqual(mig_patos.cheapest_rival_equiv_price or 0.0, 73.00, places=2)

        # Combo bundle rejected against single SKU
        combo_ev = by_name_mkt[("Migros", "Doritos Taco 114 G + Jalapeno Dip Sos 50 G")]
        self.assertIsNone(combo_ev.cheapest_rival_market)
        plain_ev = by_name_mkt[("ŞOK", "Doritos Taco Mısır Cipsi 114 G")]
        self.assertIsNone(plain_ev.cheapest_rival_market)

        # Pukka Domatesli vs Pukka Trüf rejected
        pukka_dom = by_name_mkt[("Migros", "Pukka Kurutulmuş Domatesli Patates Cipsi 70 G")]
        self.assertIsNone(pukka_dom.cheapest_rival_market)

        # Single-pack vs 2x70g rival exports equiv_price & pack_label in web_exporter + reporter
        tad_ev = by_name_mkt[("Migros", "Tadelle King Fındıklı Çikolata 70 g")]
        self.assertEqual(tad_ev.tier, "EXTREME")
        self.assertEqual(tad_ev.cheapest_rival_market, "Getir")
        self.assertEqual(tad_ev.cheapest_rival_pack_count, 2)
        self.assertEqual(tad_ev.cheapest_rival_pack_label, "2x70g")
        self.assertAlmostEqual(tad_ev.cheapest_rival_equiv_price or 0.0, 49.49, places=2)

        out_json = self.proj_dir / "docs" / "data.json"
        payload = export_web_data([], res, {"cache_hits": 0, "api_calls": 0, "errors": 0}, self.cfg, out_json)
        tad_json = [d for d in payload["deals"]["extreme"] if d["product_name"] == "Tadelle King Fındıklı Çikolata 70 g"][0]
        self.assertEqual(tad_json["cheapest_rival_pack_count"], 2)
        self.assertEqual(tad_json["cheapest_rival_pack_label"], "2x70g")
        self.assertAlmostEqual(tad_json["cheapest_rival_equiv_price"], 49.49, places=2)

        md = generate_markdown_report([], res, {}, self.cfg, self.proj_dir / "reports" / "r.md")
        self.assertIn("49.49 TL/eşdeğer (2x70g: 98.99 TL", md)

    def test_bim_ultra_mainstream_rival_restriction_and_antique_bim_guard(self) -> None:
        today = date(2026, 12, 27)
        offers = [
            # 1. Realistic mainstream BİM staple (Eti Canga) MUST be allowed as rival
            finalize_offer(
                market="Migros",
                source="migros.com.tr",
                product_name="Eti Canga 45 g",
                brand="Eti",
                checkout_price=24.00,
                today=today,
            ),
            finalize_offer(
                market="BİM",
                source="marketfiyati.org.tr",
                product_name="Eti Canga 45 g",
                brand="Eti",
                checkout_price=21.00,  # 87.5% of Migros -> realistic!
                today=today,
                is_snack_baseline=True,
            ),
            # 2. Non-mainstream BİM items (Chamallows Piknik, Lay's Trüf, Master Potato) REJECTED as rival & demoted
            finalize_offer(
                market="Migros",
                source="migros.com.tr",
                product_name="Haribo Chamallows Piknik 300 g",
                brand="Haribo",
                checkout_price=95.00,
                today=today,
            ),
            finalize_offer(
                market="BİM",
                source="marketfiyati.org.tr",
                product_name="Haribo Chamallows Piknik 300 g",
                brand="Haribo",
                checkout_price=39.00,
                today=today,
            ),
            finalize_offer(
                market="A101",
                source="a101.com.tr",
                product_name="Lay's Trüf Aromalı Patates Cipsi 125 g",
                brand="Lay's",
                checkout_price=65.00,
                today=today,
            ),
            finalize_offer(
                market="BİM",
                source="marketfiyati.org.tr",
                product_name="Lay's Trüf Aromalı Patates Cipsi 125 g",
                brand="Lay's",
                checkout_price=41.50,
                today=today,
            ),
            finalize_offer(
                market="ŞOK",
                source="sokmarket.com.tr",
                product_name="Master Potato Orijinal 220 g",
                brand="Master Potato",
                checkout_price=149.00,
                today=today,
            ),
            finalize_offer(
                market="BİM",
                source="marketfiyati.org.tr",
                product_name="Master Potato Orijinal 220 g",
                brand="Master Potato",
                checkout_price=99.00,
                today=today,
            ),
            # 3. Antique BİM outlier guard (Tadelle 8 TL, Browni Intense 12 TL, Haribo 130 TL/kg)
            finalize_offer(
                market="A101",
                source="a101.com.tr",
                product_name="Tadelle Gofret 28 g",
                brand="Tadelle",
                checkout_price=18.00,
                regular_price=28.00,
                today=today,
            ),
            finalize_offer(
                market="Migros",
                source="migros.com.tr",
                product_name="Tadelle Gofret 28 g",
                brand="Tadelle",
                checkout_price=28.00,
                today=today,
                is_snack_baseline=True,
            ),
            finalize_offer(
                market="BİM",
                source="marketfiyati.org.tr",
                product_name="Tadelle Gofret 28 g",
                brand="Tadelle",
                checkout_price=8.00,  # Antique ghost price!
                today=today,
            ),
            finalize_offer(
                market="Migros",
                source="migros.com.tr",
                product_name="Eti Browni Intense 50 g",
                brand="Eti",
                checkout_price=26.00,
                today=today,
            ),
            finalize_offer(
                market="BİM",
                source="marketfiyati.org.tr",
                product_name="Eti Browni Intense 50 g",
                brand="Eti",
                checkout_price=12.00,  # Antique ghost price (<0.65 * 26)!
                today=today,
            ),
            finalize_offer(
                market="ŞOK",
                source="sokmarket.com.tr",
                product_name="Haribo Altın Ayıcık 130 g",
                brand="Haribo",
                checkout_price=48.00,
                regular_price=72.00,
                today=today,
            ),
            finalize_offer(
                market="Migros",
                source="migros.com.tr",
                product_name="Haribo Altın Ayıcık 130 g",
                brand="Haribo",
                checkout_price=72.00,
                today=today,
                is_snack_baseline=True,
            ),
            finalize_offer(
                market="BİM",
                source="marketfiyati.org.tr",
                product_name="Haribo Altın Ayıcık 130 g",
                brand="Haribo",
                checkout_price=16.90,  # 130 TL/kg antique ghost price!
                today=today,
            ),
        ]
        res = evaluate_offers(offers, self.cfg, db=self.db, today=today)
        all_evs = [
            ev
            for k in ("extreme", "yetersiz", "zayif", "karsilastirilamadi")
            for ev in res[k]
        ]
        by_key = {(ev.offer.market, ev.offer.product_name): ev for ev in all_evs}

        # Realistic mainstream BİM Canga allowed as rival
        self.assertEqual(by_key[("Migros", "Eti Canga 45 g")].cheapest_rival_market, "BİM")

        # Non-mainstream BİM blocked as rivals
        self.assertIsNone(by_key[("Migros", "Haribo Chamallows Piknik 300 g")].cheapest_rival_market)
        self.assertIsNone(by_key[("A101", "Lay's Trüf Aromalı Patates Cipsi 125 g")].cheapest_rival_market)
        self.assertIsNone(by_key[("ŞOK", "Master Potato Orijinal 220 g")].cheapest_rival_market)

        # Antique BİM blocked as rivals so real deals survive against real retail peers
        a101_tad = by_key[("A101", "Tadelle Gofret 28 g")]
        self.assertEqual(a101_tad.cheapest_rival_market, "Migros")
        self.assertEqual(a101_tad.tier, "EXTREME")
        self.assertIsNone(by_key[("Migros", "Eti Browni Intense 50 g")].cheapest_rival_market)
        sok_har = by_key[("ŞOK", "Haribo Altın Ayıcık 130 g")]
        self.assertEqual(sok_har.cheapest_rival_market, "Migros")
        self.assertEqual(sok_har.tier, "EXTREME")

        # Antique & non-mainstream BİM targets demoted to OTHER (not in featured/extreme)
        for prod in (
            "Haribo Chamallows Piknik 300 g",
            "Lay's Trüf Aromalı Patates Cipsi 125 g",
            "Master Potato Orijinal 220 g",
            "Tadelle Gofret 28 g",
            "Eti Browni Intense 50 g",
            "Haribo Altın Ayıcık 130 g",
        ):
            ev_bim = by_key[("BİM", prod)]
            self.assertEqual(ev_bim.tier, "OTHER", f"Expected BİM {prod} demoted to OTHER")
            self.assertFalse(ev_bim.is_featured)
            self.assertIn("eski/stoksuz", ev_bim.note)
        self.assertFalse(any(e.offer.market == "BİM" for e in res["featured"]))
        self.assertFalse(any(e.offer.market == "BİM" for e in res["extreme"]))

    def test_hot_aktuel_launch_day_sellout_rule(self) -> None:
        today = date(2026, 12, 27)
        offers = [
            # 1. Past launch-day BİM aktüel (valid_from < today) -> demoted & excluded from rivals
            finalize_offer(
                market="BİM",
                source="bim.com.tr",
                product_name="Snickers Bar Çikolata 50 g",
                brand="Snickers",
                checkout_price=20.00,
                regular_price=40.00,
                date_text="25 Aralık Cuma",
                today=today,
            ),
            finalize_offer(
                market="Migros",
                source="migros.com.tr",
                product_name="Snickers Bar Çikolata 50 g",
                brand="Snickers",
                checkout_price=38.00,
                today=today,
            ),
            # 2. Launch-day aktüel (valid_from == today) -> PRESERVED as EXTREME + featured!
            finalize_offer(
                market="BİM",
                source="bim.com.tr",
                product_name="Twix Xtra Çikolata 75 g",
                brand="Twix",
                checkout_price=25.00,
                regular_price=50.00,
                date_text="27 Aralık 2026",
                today=today,
            ),
            finalize_offer(
                market="Migros",
                source="migros.com.tr",
                product_name="Twix Xtra Çikolata 75 g",
                brand="Twix",
                checkout_price=50.00,
                today=today,
                is_snack_baseline=True,
            ),
            # 3. Future aktüel (valid_from > today) -> PRESERVED in upcoming!
            finalize_offer(
                market="A101",
                source="indirimcipanda.com (Vision)",
                product_name="Toblerone Sütlü Çikolata 100 g",
                brand="Toblerone",
                checkout_price=55.00,
                regular_price=99.00,
                date_text="30 Aralık 2026 - 5 Ocak 2027",
                today=today,
            ),
            finalize_offer(
                market="Migros",
                source="migros.com.tr",
                product_name="Toblerone Sütlü Çikolata 100 g",
                brand="Toblerone",
                checkout_price=99.00,
                today=today,
                is_snack_baseline=True,
            ),
            # 4. Past launch-day A101 indirimcipanda hot deal -> demoted & excluded from rivals
            finalize_offer(
                market="A101",
                source="indirimcipanda.com (Vision)",
                product_name="Bounty Sütlü Çikolata 57 g",
                brand="Bounty",
                checkout_price=22.00,
                regular_price=45.00,
                date_text="24-30 Aralık 2026",
                today=today,
            ),
            finalize_offer(
                market="ŞOK",
                source="sokmarket.com.tr",
                product_name="Bounty Sütlü Çikolata 57 g",
                brand="Bounty",
                checkout_price=44.00,
                today=today,
            ),
        ]
        res = evaluate_offers(offers, self.cfg, db=self.db, today=today)
        all_active = [
            ev
            for k in ("extreme", "yetersiz", "zayif", "karsilastirilamadi")
            for ev in res[k]
        ]
        by_key = {(ev.offer.market, ev.offer.product_name): ev for ev in all_active}

        # Past launch-day BİM Snickers & A101 Bounty demoted and excluded as rivals
        bim_snk = by_key[("BİM", "Snickers Bar Çikolata 50 g")]
        self.assertEqual(bim_snk.tier, "OTHER")
        self.assertFalse(bim_snk.is_featured)
        self.assertIn("satış günü geçti (25.12)", bim_snk.note)
        self.assertIsNone(by_key[("Migros", "Snickers Bar Çikolata 50 g")].cheapest_rival_market)

        a101_bnt = by_key[("A101", "Bounty Sütlü Çikolata 57 g")]
        self.assertEqual(a101_bnt.tier, "OTHER")
        self.assertFalse(a101_bnt.is_featured)
        self.assertIn("satış günü geçti (24.12)", a101_bnt.note)
        self.assertIsNone(by_key[("ŞOK", "Bounty Sütlü Çikolata 57 g")].cheapest_rival_market)

        # Launch-day BİM Twix (valid_from == today) preserved in extreme & featured
        bim_twix = by_key[("BİM", "Twix Xtra Çikolata 75 g")]
        self.assertEqual(bim_twix.tier, "EXTREME")
        self.assertTrue(bim_twix.is_featured)
        self.assertIn("Twix Xtra Çikolata 75 g", {e.offer.product_name for e in res["featured"]})

        # Future aktüel Toblerone (valid_from > today) preserved in upcoming
        self.assertEqual(len(res["upcoming"]), 1)
        self.assertEqual(res["upcoming"][0].offer.product_name, "Toblerone Sütlü Çikolata 100 g")
        self.assertEqual(res["upcoming"][0].upcoming_verdict, "BEKLE (EXTREME)")

    def test_non_snack_leaks_rejected_and_yaml_parser_parity(self) -> None:
        import yaml

        real_cfg_text = (Path(load_config()["_project_root"]) / "config.yaml").read_text(encoding="utf-8")
        self.assertEqual(_parse_simple_yaml(real_cfg_text), yaml.safe_load(real_cfg_text))

        leaks = [
            ("Huub Ahşap Desenli Askı 3'lü", "Huub"),
            ("Kent Boringer Kahve Şurubu 3x300 Ml", "Kent Boringer"),
            ("Kent Boringer Ananas Mango Aromalı Şurup 355 Ml", "Kent Boringer"),
            ("Kent Boringer Stevia Toz Tatlandırıcı 250 G", "Kent Boringer"),
            ("Patatesli Rulo Börek 75 G", ""),
            ("Ispanaklı Peynirli Rulo Börek 75 G", ""),
            ("La Lorraine Simit 3'lü", "La Lorraine"),
            ("La Lorraine Simit 2 x 90 g", "La Lorraine"),
            ("Balkhoorma Kurutulmuş Hurması 100 G", "Balkhoorma"),
            ("Sade Poğaça 80 G", ""),
            ("Zeytinli Açma 90 G", ""),
        ]
        for name, brand in leaks:
            keep, reason = self.sf.evaluate(name, brand)
            self.assertFalse(keep, f"Should reject non-snack leak: {name}")
            self.assertEqual(reason, "excluded_category", f"Unexpected reason for {name}: {reason}")

        # Legitimate snacks still pass
        kept = [
            ("Uno Kruvasan Çikolatalı 60 g", "Uno"),
            ("Eti Browni Intense 50 g", "Eti"),
            ("Pukka Kurutulmuş Domatesli Patates Cipsi 70 G", "Pukka"),
            ("Haribo Altın Ayıcık 130 g", "Haribo"),
            ("Magnum Classic Dondurma 100 ml", "Magnum"),
        ]
        for name, brand in kept:
            keep, reason = self.sf.evaluate(name, brand)
            self.assertTrue(keep, f"Should keep legitimate snack: {name} (got {reason})")


if __name__ == "__main__":
    unittest.main()
