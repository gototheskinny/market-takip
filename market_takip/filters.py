from __future__ import annotations

import re
from typing import Any

from .normalizer import ascii_fold, tr_lower


def _contains_token_or_phrase(haystack_tr: str, haystack_ascii: str, pattern: str) -> bool:
    p_tr = tr_lower(pattern).strip()
    p_asc = ascii_fold(pattern).strip()
    if not p_asc:
        return False
    for hay, pat in ((haystack_tr, p_tr), (haystack_ascii, p_asc)):
        if re.search(rf"(?<![a-z0-9çğıöşü]){re.escape(pat)}(?![a-z0-9çğıöşü])", hay):
            return True
    return False


class SnackFilter:
    def __init__(self, cfg: dict[str, Any]):
        f = cfg.get("filters", {})
        self.boycott_brands: list[str] = f.get("boycott_brands", [])
        self.excluded_brands: list[str] = f.get("excluded_brands", [])
        self.excluded_category_items: list[str] = f.get("excluded_category_brands_and_keywords", [])
        self.excluded_nut_seeds: list[str] = f.get("excluded_nut_seed_keywords", [])
        self.excluded_junk: list[str] = f.get("excluded_junk_private_labels", [])
        self.plain_biscuit_phrases: list[str] = f.get("excluded_plain_biscuit_phrases", [])
        self.snack_keywords: list[str] = f.get("snack_keywords", [])
        self.non_snack_keywords: list[str] = f.get("non_snack_keywords", [])

    def evaluate(self, product_name: str, brand: str = "", require_snack_keyword: bool = False) -> tuple[bool, str]:
        full = f"{brand} {product_name}".strip()
        h_tr = tr_lower(full)
        h_asc = ascii_fold(full)

        # 1. Boycott: Ülker & Yıldız Holding / pladis
        for pat in self.boycott_brands:
            if _contains_token_or_phrase(h_tr, h_asc, pat):
                return False, "boycott_ulker_yildiz"

        # 2. User excluded brands (Torku, Nestlé, Daphne)
        for pat in self.excluded_brands:
            if _contains_token_or_phrase(h_tr, h_asc, pat):
                if pat in ("torku", "banada", "premia"):
                    return False, "excluded_torku"
                return False, "excluded_brand"
        # Nestlé Damak (avoid blocking "Osmanoğlu Damak Tadı")
        if _contains_token_or_phrase(h_tr, h_asc, "damak") and "damak tadi" not in h_asc:
            return False, "excluded_brand"

        # 3. Cheap private-label junk (Centro, Xroll, Peki, etc.)
        for pat in self.excluded_junk:
            if _contains_token_or_phrase(h_tr, h_asc, pat):
                return False, "excluded_junk_pl"

        # 4. Excluded categories: protein/fruit/nut bars, dried fruit/pestil, chickpea/protein chips, gums, cookies
        for pat in self.excluded_category_items:
            if _contains_token_or_phrase(h_tr, h_asc, pat):
                return False, "excluded_category"

        # 5. Eti chocolate tablets ONLY (keep Eti gofret, Browni, kek, Canga, Paykek, Alaska Frigo, Fıstık İşi)
        is_eti = _contains_token_or_phrase(h_tr, h_asc, "eti")
        if is_eti and any(w in h_asc for w in ("cikolata", "tablet")):
            eti_keep_markers = (
                "gofret",
                "browni",
                "kek",
                "paykek",
                "canga",
                "alaska",
                "frigo",
                "dondurma",
                "fistik isi",
                "popkek",
                "puf",
                "benimo",
                "cin",
                "tutku",
                "karam gurme",
                "biskuvi",
            )
            if not any(m in h_asc for m in eti_keep_markers):
                return False, "excluded_eti_tablet"

        # 6. Tambol rule: ONLY plain "bol sütlü" / "sütlü" Tambol is allowed
        if "tambol" in h_asc:
            tambol_disallowed = (
                "seker ilavesiz",
                "seker ilavsiz",
                "ilavesiz",
                "bitter",
                "kakao nibli",
                "findik",
                "fistik",
                "karamel",
                "badem",
                "beyaz",
                "dolgulu",
                "portakal",
                "naneli",
            )
            if "sutlu" not in h_asc or any(w in h_asc for w in tambol_disallowed):
                return False, "excluded_tambol_variant"

        # 7. Draje rule: ONLY Kahve Dünyası Bonte, Antep Fıstıklı Draje, or Fındıklı Draje
        if any(w in h_asc for w in ("draje", "cakiltasi", "bonte")):
            is_bonte = "bonte" in h_asc and "kahve dunyasi" in h_asc
            is_antep_draje = "draje" in h_asc and "antep" in h_asc
            is_findik_draje = "draje" in h_asc and "findik" in h_asc
            if not (is_bonte or is_antep_draje or is_findik_draje):
                return False, "excluded_draje_variant"

        # 8. Plain biscuits, crackers, galeta, grissini
        # Exception: chocolate bars/dragees containing biscuit/cracker bits (e.g., Milka Lu/Tuc, Bonte)
        is_chocolate_treat = (
            any(w in h_asc for w in ("biskuvili cikolata", "krakerli cikolata", "draje", "bonte"))
            and not any(w in h_asc for w in ("kapli biskuvi", "dolgulu biskuvi"))
        )
        for pat in self.plain_biscuit_phrases:
            if _contains_token_or_phrase(h_tr, h_asc, pat):
                if is_chocolate_treat and pat in ("kraker", "kremalı bisküvi"):
                    continue
                return False, "excluded_plain_biscuit"
        if not is_chocolate_treat and re.search(r"\bbiskuv[iı](?:si)?\b", h_asc):
            return False, "excluded_plain_biscuit"

        # 9. Non-snack guard
        for pat in self.non_snack_keywords:
            if _contains_token_or_phrase(h_tr, h_asc, pat):
                if "findik kremasi" in h_asc or "fındık kreması" in h_tr:
                    continue
                if pat in ("yoğurt", "yogurt") and any(
                    w in h_asc for w in ("cips", "lay", "ruffles", "doritos", "patito", "cipso")
                ):
                    continue
                return False, "not_snack"

        # 10. Kuruyemiş & seeds rule:
        #     - Confectionery containing nuts (gofret, çikolata, krema, kek, draje, dondurma) is NOT raw kuruyemiş.
        #     - Raw/packaged Antep Fıstığı -> ok_extreme_only (shown ONLY on Extreme+ deals).
        #     - All other kuruyemiş / seeds -> excluded_nut_seed.
        is_confectionery = any(
            w in h_asc
            for w in (
                "cikolata",
                "gofret",
                "draje",
                "kek",
                "browni",
                "findik kremasi",
                "findik dolgulu",
                "dondurma",
                "canga",
                "nutymax",
                "tadelle",
                "luppo",
                "kinder",
                "ferrero",
                "raffaello",
                "nutella",
                "milka",
                "schogetten",
                "bonte",
                "baklava",
            )
        )
        if not is_confectionery:
            if any(p in h_asc for p in ("antep fistigi", "antep fistik")):
                return True, "ok_extreme_only"
            for pat in self.excluded_nut_seeds:
                if _contains_token_or_phrase(h_tr, h_asc, pat):
                    return False, "excluded_nut_seed"
            if _contains_token_or_phrase(h_tr, h_asc, "master nut"):
                return False, "excluded_nut_seed"

        # 11. Positive snack keyword check when scanning mixed catalogs (BIM/Panda)
        if require_snack_keyword:
            if not any(_contains_token_or_phrase(h_tr, h_asc, kw) for kw in self.snack_keywords):
                return False, "not_snack"

        return True, "ok"
