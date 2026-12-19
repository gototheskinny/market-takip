from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path

from bs4 import BeautifulSoup

from market_takip.config import load_config
from market_takip.connectors.akakce import (
    _is_combo_bundle,
    _is_reseller_multipack,
    _is_wholesale_box,
    is_valid_akakce_offer,
    search_akakce_for_queries,
)
from market_takip.connectors.bim import _extract_prices_from_card
from market_takip.connectors.yunus import build_yunus_query
from market_takip.db import MarketDB
from market_takip.filters import SnackFilter
from market_takip.matcher import _find_rivals, _has_product_conflict, evaluate_offers
from market_takip.models import OfferStatus
from market_takip.normalizer import finalize_offer, parse_weight


class TestPriceAnomalies(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cfg = load_config(None)
        cls.sf = SnackFilter(cls.cfg)
        cls.today = date(2026, 12, 19)

    def test_bim_discounted_and_regular_card_prices(self) -> None:
        discounted_html = """
        <div class="product">
          <div class="priceArea">
            <div class="row">
              <div class="buttonArea col-12 aktuelfiyatIndirimli">
                <div class="CountButton strikethrough"><div class="text quantify">110,00</div><span class="curr">₺</span></div>
                <a class="gButton triangle"><div class="text quantify">79,</div><div class="kusurArea"><span class="number">50</span></div><span class="curr">₺</span></a>
                <div class="DiscountButton text quantify triangleDark">% 27</div>
              </div>
            </div>
          </div>
        </div>
        """
        curr, old_p = _extract_prices_from_card(BeautifulSoup(discounted_html, "html.parser").select_one("div.product"))
        self.assertEqual(curr, 79.50)
        self.assertEqual(old_p, 110.00)

        regular_html = """
        <div class="product">
          <div class="priceArea">
            <a class="gButton triangle"><div class="text quantify">55,</div><div class="kusurArea"><span class="number">00</span></div><span class="curr">₺</span></a>
          </div>
        </div>
        """
        curr2, old2 = _extract_prices_from_card(BeautifulSoup(regular_html, "html.parser").select_one("div.product"))
        self.assertEqual(curr2, 55.00)
        self.assertIsNone(old2)

    def test_parse_weight_multi_adet_and_paket(self) -> None:
        self.assertEqual(parse_weight("4 Adet La Bottega Della Torta Al Kakaolu Kek 400 G"), (1600.0, "g"))
        self.assertEqual(parse_weight("Chocolitaly La Bottega Della Torta Cocoa Cake 400 G - 4 Adet"), (1600.0, "g"))
        self.assertEqual(parse_weight("Polo Naneli Şeker Original 34 G (3 Adet)"), (102.0, "g"))
        self.assertEqual(parse_weight("Haribo Jelly Altın Ayıcık 160 Gr 2 Paket"), (320.0, "g"))
        self.assertEqual(parse_weight("Zayka Werthers Original Soft Caramel Şekerleme 100 G - 1 Adet"), (100.0, "g"))
        # Preserve existing behaviors
        self.assertEqual(parse_weight("Ferrero Rocher 3 Adet 37.5 Gr"), (37.5, "g"))
        self.assertEqual(parse_weight("Eti Cin Lokmalık 3'lü 342 Gr"), (342.0, "g"))

    def test_akakce_filters_non_food_wholesale_and_outliers(self) -> None:
        self.assertTrue(_is_wholesale_box("haribo jelly altin ayicik 160 gr 12 paket", ""))
        self.assertTrue(_is_wholesale_box("snickers cikolata", "", "/cikolata/en-ucuz-snickers-50-gr-24-lu-fiyati,1.html"))

        html = """
        <html><body>
          <ul class="pl_v9">
            <li><a href="/yapay-cicek/en-ucuz-cipso-demeti.html"><h3>Yapay Çiçek Cipso Demeti 100 g</h3></a><span class="pt_v9">194,92 TL</span></li>
            <li><a href="/cips/en-ucuz-cipso-tirtikli-160-gr.html"><h3>Cipso Tırtıklı Orjinal Patates Cipsi 160 gr</h3></a><span class="pt_v9">15,99 TL</span></li>
            <li><a href="/cikolata/en-ucuz-eti-canga-45g.html"><h3>Eti Canga Çikolata 45G</h3></a><span class="pt_v9">1.201,44 TL</span></li>
            <li><a href="/icecek/en-ucuz-kahve-dunyasi-salep.html"><h3>Kahve Dünyası Salep 400 gr</h3></a><span class="pt_v9">189,90 TL</span></li>
            <li><a href="/cikolata/en-ucuz-haribo-friends-650-g.html"><h3>Haribo Friends &amp; Party (650 g)</h3></a><span class="pt_v9">245,00 TL</span></li>
            <li><a href="/sekerleme/en-ucuz-haribo-12-paket.html"><h3>Haribo Jelly Altın Ayıcık 160 Gr 12 Paket</h3></a><span class="pt_v9">1.489,12 TL</span></li>
            <li><a href="/cikolata/en-ucuz-eti-cin-no-gram.html"><h3>Eti Cin Lokmalık 3Lü Paket</h3></a><span class="pt_v9">275,00 TL</span></li>
          </ul>
        </body></html>
        """

        class _Http:
            def get_text(self, url: str) -> str:
                return html

        offers, _ = search_akakce_for_queries(["cipso"], _Http(), self.sf, today=self.today)
        self.assertEqual(offers, [])

        offers2, _ = search_akakce_for_queries(["haribo"], _Http(), self.sf, today=self.today)
        self.assertEqual(len(offers2), 1)
        self.assertIn("Friends & Party", offers2[0].product_name)
        self.assertTrue(is_valid_akakce_offer(offers2[0], self.sf))

        bad_outlier = finalize_offer(
            market="Akakçe (Web)",
            source="akakce.com",
            product_name="Eti Canga Çikolata 45G",
            brand="Eti",
            checkout_price=1201.44,
            url="https://www.akakce.com/cikolata/en-ucuz-eti-canga-45g.html",
            today=self.today,
        )
        self.assertFalse(is_valid_akakce_offer(bad_outlier, self.sf))

    def test_yunus_query_keeps_subline_for_two_word_brands(self) -> None:
        self.assertEqual(build_yunus_query("Kahve Dünyası", "Kahve Dünyası Tambol Sütlü Çikolata 77 g"), "kahve dunyasi tambol")
        self.assertEqual(build_yunus_query("Lay's", "Lay's Klasik Mega Boy 193 g"), "lays")
        self.assertEqual(build_yunus_query("By İzzet", "By İzzet Antep Fıstığı 200 G"), "by izzet antep")

    def test_matcher_rejects_cross_product_and_accepts_same_product(self) -> None:
        def mk(market: str, brand: str, name: str, price: float, unit: str = "g"):
            return finalize_offer(
                market=market,
                source="test",
                product_name=name,
                brand=brand,
                checkout_price=price,
                unit_kind=unit,
                today=self.today,
            )

        bad_pairs = [
            (mk("BİM", "Eti", "Eti Popkek Portakallı Kek 60 Gr", 9.75), mk("TKK", "Eti", "Eti Cin Portakallı 325 Gr", 64.90)),
            (mk("Getir", "Eti", "Eti Browni Gold Vişneli 4 x 45 g", 71.99), mk("A101", "Eti", "Eti Popkek Vişneli Kek 60 Gr", 17.50)),
            (mk("TKK", "Eti", "Eti Luppo Sandviç Kek Kakaolu 184 g", 65.0), mk("BİM", "Eti", "Eti Popkek Kakaolu 60 Gr", 17.75)),
            (mk("TKK", "Kahve Dünyası", "Kahve Dünyası Tambol Sütlü Çikolata 77 g", 64.9), mk("Akakçe", "Kahve Dünyası", "Kahve Dünyası Salep 400 gr", 189.9)),
            (mk("BİM", "Tadelle", "Tadelle Çikolatalı Gofret 28 Gr", 8.0), mk("Getir", "Tadelle", "Tadelle King Size Fındık Dolgulu 3 x 52 g", 190.5)),
            (mk("BİM", "Cipso", "Cipso Tube Patates Cipsi Sade 160 g", 79.5), mk("Akakçe", "Cipso", "Cipso Tırtıklı Orjinal Parti Boy Cipsi 160 gr", 82.99)),
            (mk("BİM", "Lay's", "Lay's Trüf Mantarı Aromalı Patates Cipsi 125 Gr", 41.5), mk("A101", "Lay's", "Lay's Original Patates Cipsi 193 Gr", 85.0)),
            (mk("A101", "Doritos", "Doritos Taco Mısır Cipsi 218 g", 85.0), mk("TKK", "Doritos", "Doritos Nacho Mısır Cipsi 218 g", 85.0)),
            (mk("A101", "Werther's", "Werther's Karamelli Yumuşak Şeker 100 g", 99.0), mk("BİM", "Werther's", "Werther's Original Karamelli Sert Şeker 150 Gr", 75.0)),
            (mk("Yunus", "Magnum", "MAGNUM MINI DOUBLE KARAD.BOG.345 ML", 179.33, "ml"), mk("Getir", "Magnum", "Magnum Mini Classic 337,5 ml", 243.74, "ml")),
            (mk("Migros", "Ferrero", "Ferrero Rocher 24'lü Çikolata 300 g", 499.9), mk("BİM", "Ferrero", "Ferrero Rocher 3 Adet 37.5 Gr", 49.0)),
        ]
        for a, b in bad_pairs:
            rival, _ = _find_rivals(a, [b])
            self.assertIsNone(rival, f"Should NOT match {a.product_name!r} with {b.product_name!r}")

        # Valid matches must still pass
        good_pairs = [
            (mk("BİM", "Haribo", "Haribo Friends & Party Yumuşak Şeker 650 Gr", 155.0), mk("Akakçe", "Haribo", "Haribo Friends & Party (650 g)", 245.0)),
            (mk("ŞOK", "La Bottega", "La Bottega Della Torta Al Kakaolu Kek 400 g", 159.0), mk("Akakçe", "Chocolitaly", "Chocolitaly La Bottega Della Torta Cocoa Cake - Kakaolu Kek 400 Gr", 330.1)),
            (mk("Getir", "Cipso", "Cipso Tube Sade 160 g", 89.0), mk("BİM", "Cipso", "Cipso Tube Patates Cipsi Sade 160 g", 79.5)),
            (mk("BİM", "Eti", "Eti Karam Gurme Bitter Çikolatalı Kremalı Gofret 50 Gr", 29.5), mk("Migros", "Eti", "Eti Karam Gurme Bitter Çikolata 50 g", 34.0)),
        ]
        for a, b in good_pairs:
            self.assertFalse(_has_product_conflict(a, b), f"Unexpected conflict: {a.product_name!r} vs {b.product_name!r}")
            rival, _ = _find_rivals(a, [b])
            self.assertIsNotNone(rival, f"Should match {a.product_name!r} with {b.product_name!r}")

    def test_db_clear_stale_offers_prunes_past_upcoming_and_duplicate_active(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = MarketDB(Path(tmp) / "test.db")
            try:
                past_up = finalize_offer(
                    market="BİM",
                    source="bim.com.tr",
                    product_name="Bebeto Ice Cream 120 g",
                    brand="Bebeto",
                    checkout_price=49.0,
                    date_text="15 Aralık Salı",
                    today=date(2026, 12, 10),
                )
                self.assertEqual(past_up.status, OfferStatus.UPCOMING)

                act_dup = finalize_offer(
                    market="BİM",
                    source="bim.com.tr",
                    product_name="Party Mısır Cipsi 300 g",
                    brand="Party",
                    checkout_price=72.5,
                    today=self.today,
                )
                end_dup = finalize_offer(
                    market="BİM",
                    source="bim.com.tr",
                    product_name="Party Mısır Cipsi 300 g",
                    brand="Party",
                    checkout_price=72.5,
                    date_text="12-19 Aralık",
                    today=self.today,
                )
                self.assertEqual(end_dup.status, OfferStatus.ENDING_TODAY)
                db.upsert_offers([past_up, act_dup, end_dup], obs_date=self.today)

                db.clear_stale_offers(self.today)
                remaining = db.load_all_offers(max_age_hours=72)
                self.assertEqual(len(remaining), 1)
                self.assertEqual(remaining[0].status, OfferStatus.ENDING_TODAY)
            finally:
                db.close()

    def test_akakce_filters_reseller_multipacks_and_keeps_factory_packs(self) -> None:
        reseller_cases = [
            ("Master Potato Original Cips 160 gr 3 Adet", 128.04, "https://www.akakce.com/cips/en-ucuz-master-potato-original-160-gr-3-adet-fiyati,1.html"),
            ("Master Potato Original Cips 160 Gr 4 Lü", 519.00, "https://www.akakce.com/cips/en-ucuz-master-potato-original-160-gr-4-lu-fiyati,2.html"),
            ("5 Adet Master Potato Original Patates Cipsi 160 G", 1431.30, "https://www.akakce.com/cips/en-ucuz-5-adet-master-potato-original-patates-i-160-g-fiyati,3.html"),
            ("4 Adet La Bottega Della Torta Al Kakaolu Kek 400 G", 1558.20, "https://www.akakce.com/arama/?q=la+bottega+della"),
            ("Cipso Tube Ekşi Krema&Soğan Aromalı Cips 160 Gr X 4 Adet", 529.00, "https://www.akakce.com/cips/en-ucuz-o-tube-eksi-krema-sogan-aromali-160-gr-x-4-adet-fiyati,4.html"),
            ("Eti Popkek Mini Çikolatalı 180 gr 10'lu Kek", 625.00, "https://www.akakce.com/kek/en-ucuz-eti-pop-mini-180-gr-10-lu-paket-cikolatali-fiyati,5.html"),
            ("Kent Jelibon Sour Patch Tropikal Meyve Aromalı Yumuşak Şekerleme 160 gr - 10 Adet - 80 gr", 1125.00, "https://www.akakce.com/arama/?q=jelibon+kent"),
            ("Tadelle Mini Fındık Dolgulu Sütlü Çikolata 200 gr 4'lü", 949.00, "https://www.akakce.com/cikolata/en-ucuz-tadelle-mini-findik-dolgulu-sutlu-200-gr-x-4-pk-fiyati,6.html"),
            # Slug-only reseller marker
            ("Master Potato Original Cips 160 gr", 128.04, "https://www.akakce.com/cips/en-ucuz-master-potato-original-160-gr-3-adet-fiyati,7.html"),
        ]
        for title, price, url in reseller_cases:
            offer = finalize_offer(
                market="Akakçe (Web)",
                source="akakce.com",
                product_name=title,
                brand=title.split()[0],
                checkout_price=price,
                url=url,
                today=self.today,
                is_snack_baseline=True,
            )
            self.assertFalse(is_valid_akakce_offer(offer, self.sf), f"Should reject reseller multipack: {title}")

        self.assertTrue(_is_reseller_multipack("master potato original cips 160 gr 3 adet"))
        self.assertTrue(_is_reseller_multipack("polo naneli seker original 34 g (3 adet)"))
        self.assertFalse(_is_reseller_multipack("zayka werthers original soft caramel sekerleme 100 g - 1 adet"))
        # Factory pack with count before total weight must not be flagged as reseller multipack
        self.assertFalse(_is_reseller_multipack("eti cin lokmalik 3'lu 342 gr"))
        self.assertFalse(_is_wholesale_box("eti cin lokmalik 3'lu 342 gr", ""))
        self.assertFalse(_is_reseller_multipack("ferrero rocher 3 adet 37.5 gr"))

        factory_and_single_cases = [
            ("Ferrero Rocher Çikolata 3 Adet 37.5 Gr", 49.00, "https://www.akakce.com/cikolata/en-ucuz-ferrero-rocher-3-adet-37-5-gr-fiyati,2.html"),
            ("Eti Topkek Portakallı Kek (5 x 40 g)", 53.99, "https://www.akakce.com/kek/en-ucuz-eti-top-portakalli-5-x-40-g-fiyati,3.html"),
            ("Doritos Taco Baharatlı Mısır Cipsi Parti Boy (2 x 185 g)", 135.50, "https://www.akakce.com/cips/en-ucuz-doritos-taco-baharatli-misir-i-parti-boy-2-x-185-g-fiyati,4.html"),
            ("Magnum Double Çikolata Paketi (3 x 95 ml)", 248.50, "https://www.akakce.com/dondurma/en-ucuz-magnum-double-3-x-95-ml-fiyati,5.html"),
            ("Ozmo Fun Meslekler Serisi Çikolata (3 x 23 g)", 78.50, "https://www.akakce.com/cikolata/en-ucuz-ozmo-fun-3-x-23-g-fiyati,6.html"),
            ("Haribo Friends & Party (650 g)", 245.00, "https://www.akakce.com/sekerleme/en-ucuz-haribo-friends-party-650-g-fiyati,7.html"),
            ("Chocolitaly La Bottega Della Torta Cocoa Cake - Kakaolu Kek 400 Gr", 330.10, "https://www.akakce.com/kek/en-ucuz-la-bottega-400-gr-fiyati,8.html"),
            ("Cipso Tırtıklı Yoğurt ve Mevsim Yeşillikleri Patates Cipsi 125 gr", 49.00, "https://www.akakce.com/cips/en-ucuz-cipso-125-gr-fiyati,9.html"),
            ("Tadelle King Size Sütlü Çikolata 52 gr", 44.95, "https://www.akakce.com/cikolata/en-ucuz-tadelle-king-size-52-gr-fiyati,10.html"),
            ("Zayka Werthers Original Soft Caramel Şekerleme 100 G - 1 Adet", 99.00, "https://www.akakce.com/sekerleme/en-ucuz-werthers-100-g-1-adet-fiyati,11.html"),
        ]
        for title, price, url in factory_and_single_cases:
            offer = finalize_offer(
                market="Akakçe (Web)",
                source="akakce.com",
                product_name=title,
                brand=title.split()[0],
                checkout_price=price,
                url=url,
                today=self.today,
                is_snack_baseline=True,
            )
            self.assertTrue(is_valid_akakce_offer(offer, self.sf), f"Should keep legitimate offer: {title}")

    def test_akakce_filters_leading_lu_joined_mult_and_combo_bundles(self) -> None:
        # 1. Leading N'Lü / N'Lı / N'Li / N'Lu / N Lü reseller packs
        for title_fold in (
            "3'lu ruffles originals parti boy 150 gr",
            "3'li ruffles originals parti boy 150 gr",
            "4'li eti popkek 60 gr",
            "2 lu doritos taco 135 gr",
            "3’lu cipso 160 gr",
            "3' lu ruffles 150 gr",
        ):
            self.assertTrue(_is_reseller_multipack(title_fold), f"Should reject leading pack: {title_fold}")
        self.assertFalse(_is_reseller_multipack("1'li ruffles originals parti boy 150 gr"))
        self.assertFalse(_is_reseller_multipack("eti cin lokmalik 3'lu 342 gr"))
        self.assertFalse(_is_wholesale_box("eti cin lokmalik 3'lu 342 gr", ""))
        self.assertFalse(_is_combo_bundle("eti cin lokmalik 3'lu 342 gr"))
        self.assertFalse(_is_reseller_multipack("eti nero daha kakaolu 4'lu 440 gr"))
        self.assertFalse(_is_wholesale_box("eti nero daha kakaolu 4'lu 440 gr", ""))
        self.assertFalse(_is_combo_bundle("eti nero daha kakaolu 4'lu 440 gr"))

        # 2. Joined and spaced weight+multiplier (e.g. 35GX48, 125 G x 6, 125 G x 2)
        self.assertTrue(_is_wholesale_box("bebeto sour blast rainbow eksi serit jelibon 35gx48", ""))
        self.assertFalse(_is_wholesale_box("bebeto sour blast 35gx48", "wafer master"))
        self.assertTrue(_is_reseller_multipack("bebeto sour blast rainbow eksi serit jelibon 35gx48"))
        self.assertTrue(_is_wholesale_box("snickers cikolata", "", "/cikolata/en-ucuz-snickers-35-g-x-48-fiyati,1.html"))
        self.assertTrue(_is_reseller_multipack("storck toffifee karamelli cikolata 125 g x 6 seker - 125 gr"))
        self.assertFalse(_is_wholesale_box("storck toffifee karamelli cikolata 125 g x 6 seker - 125 gr", ""))
        self.assertTrue(_is_reseller_multipack("storck toffifee karamelli cikolata 125 g x 2 seker - 125 gr"))
        self.assertTrue(_is_reseller_multipack("storck toffifee cikolata", "/cikolata/en-ucuz-storck-toffifee-125-g-x-6-fiyati,2.html"))
        self.assertFalse(_is_reseller_multipack("storck toffifee 125 g x 1"))
        self.assertFalse(_is_reseller_multipack("doritos taco (2 x 185 g)"))
        self.assertFalse(_is_wholesale_box("doritos taco (2 x 185 g)", ""))

        # 3. Combo / gift bundles with spaced "+" while preserving "&" and attached "+"
        self.assertTrue(_is_combo_bundle("ferrero rocher raffaello t15 + rocher t3 - 150 gr"))
        self.assertTrue(_is_combo_bundle("doritos nacho + lays klasik 250 gr"))
        self.assertFalse(_is_combo_bundle("haribo friends & party (650 g)"))
        self.assertFalse(_is_combo_bundle("lays tuz&sirke patates cipsi 92 gr"))
        self.assertFalse(_is_combo_bundle("magnum double karadut & bogurtlen 95 ml"))
        self.assertFalse(_is_combo_bundle("protein+ cikolatali bar 50 gr"))

        # 4. End-to-end is_valid_akakce_offer checks on real DB bad cases
        bad_offers = [
            ("3'Lü Ruffles Originals Parti Boy 150 Gr", 512.50, "https://www.akakce.com/arama/?q=ruffles+originals"),
            ("3'Lı Doritos Taco Mısır Cipsi 135 Gr", 150.00, "https://www.akakce.com/cips/en-ucuz-doritos-taco.html"),
            ("3'Li Cipso Sade 160 Gr", 180.00, "https://www.akakce.com/cips/en-ucuz-cipso-sade.html"),
            ("3 Lü Patos Rolls 135 Gr", 150.00, "https://www.akakce.com/cips/en-ucuz-patos-rolls.html"),
            ("Bebeto Sour Blast Rainbow Ekşi Şerit Jelibon 35GX48 - Gökkuşağı Aromalı Uzun Şeker, - 0,5 gr", 335.90, "https://www.akakce.com/arama/?q=jelibon+sour"),
            ("Storck Toffifee Karamelli Çikolata 125 G x 6 Şeker İçeren Lezzetli Atıştırmalık - 125 gr", 1599.89, "https://www.akakce.com/cikolata/en-ucuz-storck-toffifee-karamelli-125-g-x-6-seker-iceren-lezzetli-atistirmalik-125-gr-fiyati,1431797464.html"),
            ("Storck Toffifee Karamelli Çikolata 125 G x 2 Şeker İçeren Lezzetli Fındık Dolgulu - 125 gr", 499.90, "https://www.akakce.com/sekerleme/en-ucuz-storck-toffifee-karamelli-cikolata-125-g-x-2-seker-iceren-lezzetli-findik-dolgulu-125-gr-fiyati,1431789897.html"),
            ("Ferrero Rocher Raffaello T15 + Rocher T3 - 150 gr", 449.90, "https://www.akakce.com/cikolata/en-ucuz-ferrero-rocher-raffaello-t15-rocher-t3-150-gr-fiyati,1030655955.html"),
        ]
        for title, price, url in bad_offers:
            offer = finalize_offer(
                market="Akakçe (Web)",
                source="akakce.com",
                product_name=title,
                brand=title.split()[0],
                checkout_price=price,
                url=url,
                today=self.today,
                is_snack_baseline=True,
            )
            self.assertFalse(is_valid_akakce_offer(offer, self.sf), f"Should reject Akakçe offer: {title}")

        # 5. All legitimate factory packs and '&' single products must still pass
        good_offers = [
            ("Eti Cin Lokmalık 3'lü 342 Gr Kek", 109.90, "https://www.akakce.com/kek/en-ucuz-eti-cin-lokmalik-342-gr.html"),
            ("Eti Nero Daha Kakaolu 4'lü 440 Gr Kek", 99.90, "https://www.akakce.com/kek/en-ucuz-eti-nero-daha-kakaolu-440-gr.html"),
            ("Eti Topkek Portakallı Kek (5 x 40 g)", 53.99, "https://www.akakce.com/kek/en-ucuz-eti-top-portakalli-5-x-40-g-fiyati,1348000568.html"),
            ("Magnum Double Çikolata Paketi (3 x 95 ml)", 248.50, "https://www.akakce.com/dondurma/en-ucuz-magnum-double-3-x-95-ml-fiyati,5.html"),
            ("Ferrero Rocher 3 Adet 37.5 Gr", 49.00, "https://www.akakce.com/cikolata/en-ucuz-ferrero-rocher-3-adet-37-5-gr-fiyati,2.html"),
            ("Haribo Friends & Party 650 Gr", 245.00, "https://www.akakce.com/sekerleme/en-ucuz-haribo-friends-party-650-g-fiyati,1838729506.html"),
            ("Lay's Tuz&Sirke Patates Cipsi 92 Gr", 66.50, "https://www.akakce.com/cips/en-ucuz-lays-tuz-sirke-92-gr.html"),
            ("Cipso Bruschetta 125 Gr", 49.00, "https://www.akakce.com/cips/en-ucuz-cipso-bruschetta-125-gr.html"),
            ("Tadelle King Size 52 Gr", 44.95, "https://www.akakce.com/cikolata/en-ucuz-tadelle-king-size-52-gr.html"),
            ("La Bottega 400 Gr Kakaolu Kek", 330.10, "https://www.akakce.com/kek/en-ucuz-la-bottega-400-gr.html"),
        ]
        for title, price, url in good_offers:
            offer = finalize_offer(
                market="Akakçe (Web)",
                source="akakce.com",
                product_name=title,
                brand=title.split()[0],
                checkout_price=price,
                url=url,
                today=self.today,
                is_snack_baseline=True,
            )
            self.assertTrue(is_valid_akakce_offer(offer, self.sf), f"Should keep legitimate offer: {title}")

        # 6. Scraper path parity (search_akakce_for_queries)
        html = """
        <html><body>
          <ul class="pl_v9">
            <li><a href="/cikolata/en-ucuz-ferrero-rocher-raffaello-t15-rocher-t3-150-gr.html"><h3>Ferrero Rocher Raffaello T15 + Rocher T3 - 150 gr</h3></a><span class="pt_v9">449,90 TL</span></li>
            <li><a href="/cikolata/en-ucuz-ferrero-rocher-37-5-gr.html"><h3>Ferrero Rocher Fındıklı Çikolata 37.5 gr</h3></a><span class="pt_v9">55,00 TL</span></li>
            <li><a href="/arama/?q=ruffles+originals"><h3>3'Lü Ruffles Originals Parti Boy 150 Gr</h3></a><span class="pt_v9">512,50 TL</span></li>
            <li><a href="/arama/?q=jelibon+sour"><h3>Bebeto Sour Blast Rainbow Ekşi Şerit Jelibon 35GX48</h3></a><span class="pt_v9">335,90 TL</span></li>
          </ul>
        </body></html>
        """

        class _Http:
            def get_text(self, url: str) -> str:
                return html

        found, _ = search_akakce_for_queries(["ferrero"], _Http(), self.sf, today=self.today)
        self.assertEqual([o.product_name for o in found], ["Ferrero Rocher Fındıklı Çikolata 37.5 gr"])
        self.assertEqual(search_akakce_for_queries(["ruffles"], _Http(), self.sf, today=self.today)[0], [])
        self.assertEqual(search_akakce_for_queries(["bebeto"], _Http(), self.sf, today=self.today)[0], [])

    def test_matcher_ignores_akakce_low_outlier_vs_retail_peers(self) -> None:
        bim_mp = finalize_offer(
            market="BİM",
            source="bim.com.tr",
            product_name="Master Potato Patates Cips Original 160 g",
            brand="Master Potato",
            checkout_price=79.50,
            today=self.today,
        )
        tkk_mp = finalize_offer(
            market="Tarım Kredi Koop",
            source="indirimcipanda.com",
            product_name="Master Potato Original Patates Cipsi 160 Gr",
            brand="Master Potato",
            checkout_price=74.90,
            today=self.today,
        )
        getir_mp = finalize_offer(
            market="Getir",
            source="getir_app",
            product_name="Master Potato Patates Cipsi 160 g",
            brand="Master Potato",
            checkout_price=140.50,
            condition_text="2. %50 indirim",
            today=self.today,
        )
        migros_mp = finalize_offer(
            market="Migros",
            source="migros.com.tr",
            product_name="Master Potato Original Patates Cipsi 160 Gr",
            brand="Master Potato",
            checkout_price=125.00,
            today=self.today,
        )
        bogus_ak_3pack = finalize_offer(
            market="Akakçe (Web)",
            source="akakce.com",
            product_name="Master Potato Original Cips 160 gr 3 Adet",
            brand="Master",
            checkout_price=128.04,
            today=self.today,
            is_snack_baseline=True,
        )
        self.assertAlmostEqual(bogus_ak_3pack.gram_or_ml, 480.0)
        self.assertAlmostEqual(bogus_ak_3pack.tl_per_kg_or_l, 266.75)

        # Full peer set: bogus Akakçe (266.75 TL/kg < 0.70 * 468.12) is ignored; TKK wins (+6.1%)
        res = evaluate_offers([bim_mp, tkk_mp, getir_mp, migros_mp, bogus_ak_3pack], self.cfg, today=self.today)
        bim_ev = next(e for e in res["zayif"] if e.offer.market == "BİM")
        self.assertEqual(bim_ev.cheapest_rival_market, "Tarım Kredi Koop")
        self.assertAlmostEqual(bim_ev.diff_pct, 6.1, places=1)

        # Even if a bogus Akakçe offer uses "3 x 160 g" wording and only 1 retail peer exists
        bogus_ak_mul = finalize_offer(
            market="Akakçe (Web)",
            source="akakce.com",
            product_name="Master Potato Original Cips 3 x 160 g",
            brand="Master",
            checkout_price=128.04,
            today=self.today,
            is_snack_baseline=True,
        )
        rival_single_peer, _ = _find_rivals(bim_mp, [migros_mp, bogus_ak_mul])
        self.assertIsNotNone(rival_single_peer)
        self.assertEqual(rival_single_peer.market, "Migros")

        # Legitimate Akakçe benchmarks MUST still match cleanly
        # 1) Haribo Friends & Party 650g (BİM upcoming 238.46, Getir 592.29, Akakçe 376.92)
        bim_haribo = finalize_offer(
            market="BİM",
            source="bim.com.tr",
            product_name="Haribo Friends & Party Yumuşak Şeker 650 g",
            brand="Haribo",
            checkout_price=155.00,
            date_text="22 Aralık Salı",
            today=self.today,
        )
        getir_haribo = finalize_offer(
            market="Getir",
            source="getir_app",
            product_name="Haribo Friends & Party 650 g",
            brand="Haribo",
            checkout_price=384.99,
            today=self.today,
        )
        ak_haribo = finalize_offer(
            market="Akakçe (Web)",
            source="akakce.com",
            product_name="Haribo Friends & Party (650 g)",
            brand="Haribo",
            checkout_price=245.00,
            today=self.today,
            is_snack_baseline=True,
        )
        rival_h, _ = _find_rivals(bim_haribo, [getir_haribo, ak_haribo])
        self.assertIsNotNone(rival_h)
        self.assertEqual(rival_h.market, "Akakçe (Web)")

        # 2) La Bottega (no retail peer)
        sok_lb = finalize_offer(
            market="ŞOK",
            source="indirimcipanda.com",
            product_name="La Bottega Della Torta Al Kakaolu Kek 400 g",
            brand="La Bottega",
            checkout_price=159.00,
            today=self.today,
        )
        ak_lb = finalize_offer(
            market="Akakçe (Web)",
            source="akakce.com",
            product_name="Chocolitaly La Bottega Della Torta Cocoa Cake - Kakaolu Kek 400 Gr",
            brand="Chocolitaly",
            checkout_price=330.10,
            today=self.today,
            is_snack_baseline=True,
        )
        rival_lb, _ = _find_rivals(sok_lb, [ak_lb])
        self.assertIsNotNone(rival_lb)
        self.assertEqual(rival_lb.market, "Akakçe (Web)")

        # 3) Cipso Bruschetta 125g (no retail peer)
        a101_cipso = finalize_offer(
            market="A101",
            source="indirimcipanda.com",
            product_name="Cipso Bruschetta Aromalı İnce Patates Cipsi 125 Gr",
            brand="Cipso",
            checkout_price=42.50,
            today=self.today,
        )
        ak_cipso = finalize_offer(
            market="Akakçe (Web)",
            source="akakce.com",
            product_name="Cipso Tırtıklı Yoğurt ve Mevsim Yeşillikleri Patates Cipsi 125 gr",
            brand="Cipso",
            checkout_price=49.00,
            today=self.today,
            is_snack_baseline=True,
        )
        rival_c, _ = _find_rivals(a101_cipso, [ak_cipso])
        self.assertIsNotNone(rival_c)
        self.assertEqual(rival_c.market, "Akakçe (Web)")

        # 4) Tadelle King Size 52g (multiple retail peers, Akakçe 864.42 >= 0.70 * 1019.13)
        tkk_tadelle = finalize_offer(
            market="Tarım Kredi Koop",
            source="indirimcipanda.com",
            product_name="Tadelle King Size Bar Fındık Parçacıklı Çikolata 52 Gr",
            brand="Tadelle",
            checkout_price=39.90,
            today=self.today,
        )
        getir_tadelle = finalize_offer(
            market="Getir",
            source="getir_app",
            product_name="Tadelle King Size 2 x 52 g",
            brand="Tadelle",
            checkout_price=105.99,
            today=self.today,
        )
        getir_tadelle_1 = finalize_offer(
            market="Getir",
            source="getir_app",
            product_name="Tadelle King Size 52 g",
            brand="Tadelle",
            checkout_price=70.50,
            today=self.today,
        )
        ak_tadelle = finalize_offer(
            market="Akakçe (Web)",
            source="akakce.com",
            product_name="Tadelle King Size Sütlü Çikolata 52 gr",
            brand="Tadelle",
            checkout_price=44.95,
            today=self.today,
            is_snack_baseline=True,
        )
        rival_t, _ = _find_rivals(tkk_tadelle, [getir_tadelle, getir_tadelle_1, ak_tadelle])
        self.assertIsNotNone(rival_t)
        self.assertEqual(rival_t.market, "Akakçe (Web)")


if __name__ == "__main__":
    unittest.main()
