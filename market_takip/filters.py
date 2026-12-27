from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
import re
from typing import Any

from .normalizer import ascii_fold, tr_lower


def _normalize_blocklist_entries(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            continue
        cleaned = item.strip()
        if not cleaned:
            continue
        key = tr_lower(cleaned)
        if key not in seen:
            seen.add(key)
            out.append(cleaned)
    return out


def load_user_blocklist(project_root: Path | str | None) -> dict[str, list[str]]:
    """Safely load <project_root>/data/user_blocklist.json, returning empty lists on missing/corrupt files."""
    empty: dict[str, list[str]] = {"blocked_brands": [], "blocked_keywords": []}
    if not project_root:
        return empty
    path = Path(project_root) / "data" / "user_blocklist.json"
    if not path.is_file():
        return empty
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return empty
    if not isinstance(raw, dict):
        return empty
    return {
        "blocked_brands": _normalize_blocklist_entries(raw.get("blocked_brands")),
        "blocked_keywords": _normalize_blocklist_entries(raw.get("blocked_keywords")),
    }


def _expand_user_blocklist_variants(entries: list[str]) -> list[str]:
    """Include minor punctuation variants (e.g. Lay's -> Lays, Dr. Oetker -> Dr Oetker) for robust matching."""
    out: list[str] = []
    for entry in entries:
        out.append(entry)
        no_apos = re.sub(r"['’`]", "", entry).strip()
        if no_apos and no_apos != entry:
            out.append(no_apos)
        no_dots = re.sub(r"\s+", " ", entry.replace(".", " ")).strip()
        if no_dots and no_dots != entry:
            out.append(no_dots)
    return out

_BOUND_L = r"(?<![a-z0-9çğıöşü])"
_BOUND_R = r"(?![a-z0-9çğıöşü])"

NON_FOOD_HYGIENE_KEYWORDS: tuple[str, ...] = (
    "kolonya",
    "kolonyası",
    "parfüm",
    "deodorant",
    "şampuan",
    "duş jeli",
    "sıvı sabun",
    "sabun",
    "deterjan",
    "yumuşatıcı",
    "çamaşır suyu",
    "bulaşık",
    "diş macunu",
    "diş fırçası",
    "ıslak mendil",
    "peçete",
    "tuvalet kağıdı",
    "havlu kağıt",
    "kağıt havlu",
    "oda kokusu",
    "temizlik",
    "temizleyici",
    "bebek bezi",
    "hijyenik ped",
    "çöp poşeti",
    "askı",
    "ahşap askı",
    "elbise askısı",
)

EXTRA_EXCLUDED_CATEGORY_KEYWORDS: tuple[str, ...] = (
    "kahve şurubu",
    "aromalı şurup",
    "şurup",
    "şurubu",
    "stevia",
    "tatlandırıcı",
    "börek",
    "rulo börek",
    "böreği",
    "poğaça",
    "açma",
    "simit",
    "hurma",
    "hurması",
    "kurutulmuş hurma",
    "kurutulmuş hurması",
    "balkhoorma",
)

# Stem matcher catches Turkish possessive/plural inflections (e.g. kolonyası, sabunu, deterjanı, şampuanı)
_RX_NON_FOOD_STEMS_ASC = re.compile(
    rf"{_BOUND_L}(?:"
    r"kolonya[a-z0-9]*|"
    r"parfum[a-z0-9]*|"
    r"deodorant[a-z0-9]*|"
    r"sampuan[a-z0-9]*|"
    r"dus\s+jel[a-z0-9]*|"
    r"sivi\s+sabun[a-z0-9]*|"
    r"sabun[a-z0-9]*|"
    r"deterjan[a-z0-9]*|"
    r"yumusatici[a-z0-9]*|"
    r"camasir\s+suy[a-z0-9]*|"
    r"bulasik[a-z0-9]*|"
    r"dis\s+macun[a-z0-9]*|"
    r"dis\s+firca[a-z0-9]*|"
    r"islak\s+mendil[a-z0-9]*|"
    r"pecete[a-z0-9]*|"
    r"tuvalet\s+kagi[a-z0-9]*|"
    r"havlu\s+kagi[a-z0-9]*|"
    r"kagit\s+havlu[a-z0-9]*|"
    r"oda\s+koku[a-z0-9]*|"
    r"temizlik[a-z0-9]*|"
    r"temizleyici[a-z0-9]*|"
    r"bebek\s+bez[a-z0-9]*|"
    r"hijyenik\s+ped[a-z0-9]*|"
    r"cop\s+poset[a-z0-9]*|"
    r"aski(?:si|lar|lari)?|"
    r"elbise\s+aski[a-z0-9]*|"
    r"ahsap\s+aski[a-z0-9]*"
    rf"){_BOUND_R}"
)

_RX_EXTRA_EXCLUDED_STEMS_ASC = re.compile(
    rf"{_BOUND_L}(?:"
    r"surup(?:lar|lari)?|"
    r"surub[a-z0-9]*|"
    r"stevia[a-z0-9]*|"
    r"tatlandirici[a-z0-9]*|"
    r"borek(?:ler|leri|lik)?|"
    r"boreg[a-z0-9]*|"
    r"pogaca(?:si|lar|lari)?|"
    r"acma(?:si|lar|lari)?|"
    r"simit(?:ler|leri|i)?|"
    r"simid[a-z0-9]*|"
    r"hurma(?:si|lar|lari|li)?|"
    r"balkhoorma"
    rf"){_BOUND_R}"
)

_RX_NON_FOOD_CATEGORY_ASC = re.compile(
    rf"{_BOUND_L}(?:"
    r"kisisel\s+bakim|"
    r"ev\s+bakim|"
    r"temizlik|"
    r"kozmetik|"
    r"kagit\s+urunleri|"
    r"bebek\s+bakim|"
    r"evcil\s+hayvan|"
    r"petshop"
    rf"){_BOUND_R}"
)


@lru_cache(maxsize=4096)
def _compile_token_regex(pat: str) -> re.Pattern[str]:
    return re.compile(rf"{_BOUND_L}{re.escape(pat)}{_BOUND_R}")


def _compile_union_regex(patterns: list[str]) -> tuple[re.Pattern[str] | None, re.Pattern[str] | None]:
    tr_pats = sorted({tr_lower(p).strip() for p in patterns if tr_lower(p).strip()}, key=len, reverse=True)
    asc_pats = sorted({ascii_fold(p).strip() for p in patterns if ascii_fold(p).strip()}, key=len, reverse=True)
    rx_tr = re.compile(rf"{_BOUND_L}(?:{'|'.join(re.escape(p) for p in tr_pats)}){_BOUND_R}") if tr_pats else None
    rx_asc = re.compile(rf"{_BOUND_L}(?:{'|'.join(re.escape(p) for p in asc_pats)}){_BOUND_R}") if asc_pats else None
    return rx_tr, rx_asc


def _matches_union(rx_pair: tuple[re.Pattern[str] | None, re.Pattern[str] | None], h_tr: str, h_asc: str) -> bool:
    rx_tr, rx_asc = rx_pair
    if rx_tr is not None and rx_tr.search(h_tr):
        return True
    if rx_asc is not None and rx_asc.search(h_asc):
        return True
    return False


def _contains_token_or_phrase(haystack_tr: str, haystack_ascii: str, pattern: str) -> bool:
    p_tr = tr_lower(pattern).strip()
    p_asc = ascii_fold(pattern).strip()
    if not p_asc:
        return False
    if _compile_token_regex(p_tr).search(haystack_tr):
        return True
    if _compile_token_regex(p_asc).search(haystack_ascii):
        return True
    return False


def _unit_to_base(val: float, unit: str) -> float:
    u = unit.lower()
    if u in ("kg", "lt", "l"):
        return val * 1000.0
    return val


def _is_excluded_tub_ice_cream(h_tr: str, h_asc: str) -> bool:
    """Reject large tub/container/family ice creams while preserving stick, cone, and mini-pack ice creams."""
    # Never misclassify ice-cream-shaped gummy candies or empty ice-cream cones as tub ice cream.
    if any(w in h_asc for w in ("yumusak seker", "sekerleme", "jelibon", "haribo", "bebeto")):
        return False
    if "dondurma kulahi" in h_asc:
        return False

    ice_cream_markers = (
        "dondurma",
        "ice cream",
        "carte d'or",
        "carte dor",
        "cartedor",
        "algida",
        "magnum",
        "cornetto",
        "viennetta",
        "alaska frigo",
        "nogger",
        "frigola",
        "alpedo",
        "golf marasim",
        "golf royal",
        "maras usulu",
        "marasim",
    )
    is_ice_cream = bool(re.search(r"\bdond\.", h_asc)) or any(
        _contains_token_or_phrase(h_tr, h_asc, m) for m in ice_cream_markers
    )
    if not is_ice_cream:
        return False

    # 1. Explicit tub / family-pack ice cream lines (always rejected).
    explicit_tub_lines = (
        "carte d'or",
        "carte dor",
        "cartedor",
        "algida keyif",
        "maras usulu",
        "marasim",
        "golf royal",
        "maras dovme",
        "maras kesme",
        "dilimli maras",
        "crackables",
        "choconetto",
    )
    if any(_contains_token_or_phrase(h_tr, h_asc, m) for m in explicit_tub_lines):
        return True
    if _contains_token_or_phrase(h_tr, h_asc, "algida") and _contains_token_or_phrase(h_tr, h_asc, "keyif"):
        return True
    if _contains_token_or_phrase(h_tr, h_asc, "golf") and _contains_token_or_phrase(h_tr, h_asc, "royal"):
        return True

    # 2. Explicit container keywords on ice creams.
    hard_container_words = (
        "kap",
        "kase",
        "kova",
        "pint",
        "aile boyu",
        "aile paketi",
        "baton",
        "kesme",
        "tepsi",
    )
    if any(_contains_token_or_phrase(h_tr, h_asc, w) for w in hard_container_words):
        return True

    single_or_mini_markers = (
        "stick",
        "cubuk",
        "cornetto",
        "kornet",
        "kulah",
        "nogger",
        "alaska frigo",
        "frigo",
        "frigola",
        "twister",
        "buz parmak",
        "calippo",
        "after dinner",
        "magnum mini",
        "magnum classic",
        "magnum double",
        "magnum badem",
        "magnum bademli",
        "magnum beyaz",
        "magnum core",
        "mini",
    )
    is_stick_cone_mini = any(_contains_token_or_phrase(h_tr, h_asc, m) for m in single_or_mini_markers)
    if _contains_token_or_phrase(h_tr, h_asc, "maras") and not is_stick_cone_mini:
        return True

    # Reject "kutu" ice creams unless it is clearly a stick/cone/mini multipack with < 450 per piece.
    has_kutu = _contains_token_or_phrase(h_tr, h_asc, "kutu")

    # 3. Inspect explicit N x M unit / M unit x N multipacks first (distinguish 10x50 ml vs 2x500 ml / 2x800 ml).
    m_mul = re.search(r"(\d+)\s*[x×\*]\s*(\d+(?:[.,]\d+)?)\s*(kg|gr|g|ml|cc|lt|l)\b", h_asc)
    if not m_mul:
        m_mul_rev = re.search(r"(\d+(?:[.,]\d+)?)\s*(kg|gr|g|ml|cc|lt|l)\s*[x×\*]\s*(\d+)\b", h_asc)
        if m_mul_rev:
            each_base = _unit_to_base(float(m_mul_rev.group(1).replace(",", ".")), m_mul_rev.group(2))
            if each_base >= 450.0:
                return True
            if has_kutu and not is_stick_cone_mini:
                return True
            return False
    else:
        each_base = _unit_to_base(float(m_mul.group(2).replace(",", ".")), m_mul.group(3))
        if each_base >= 450.0:
            return True
        if has_kutu and not is_stick_cone_mini:
            return True
        return False

    if has_kutu and not is_stick_cone_mini:
        return True

    # 4. Non-multipack / non-stick / non-cone ice creams with volume >= 450 ml or weight >= 450 g.
    m_tot = re.search(r"(\d+(?:[.,]\d+)?)\s*(kg|gr|g|ml|cc|lt|l)\b", h_asc)
    if m_tot:
        total_base = _unit_to_base(float(m_tot.group(1).replace(",", ".")), m_tot.group(2))
        if total_base >= 450.0:
            if is_stick_cone_mini:
                return False
            m_pack = re.search(r"\b(\d+)\s*['’]?(?:lu|li|adet)\b", h_asc)
            if m_pack:
                pack_n = int(m_pack.group(1))
                if pack_n >= 2 and (total_base / pack_n) < 450.0:
                    return False
            return True
    elif _contains_token_or_phrase(h_tr, h_asc, "alpedo"):
        # Yunus Online sometimes truncates "GR" on Alpedo tubs (e.g. "ALPEDO DOND.CIKL.FISTIKLI SADE 460").
        m_bare = re.search(r"\b(\d{3,4})\s*$", h_asc)
        if m_bare and float(m_bare.group(1)) >= 450.0:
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

        override_bl = cfg.get("_user_blocklist")
        if isinstance(override_bl, dict):
            user_bl = {
                "blocked_brands": _normalize_blocklist_entries(override_bl.get("blocked_brands")),
                "blocked_keywords": _normalize_blocklist_entries(override_bl.get("blocked_keywords")),
            }
        else:
            user_bl = load_user_blocklist(cfg.get("_project_root"))
        self.user_blocked_brands: list[str] = user_bl["blocked_brands"]
        self.user_blocked_keywords: list[str] = user_bl["blocked_keywords"]

        # Precompile union regexes once so scanning thousands of offers never thrashes re._cache.
        self._rx_user_brands = _compile_union_regex(_expand_user_blocklist_variants(self.user_blocked_brands))
        self._rx_user_keywords = _compile_union_regex(_expand_user_blocklist_variants(self.user_blocked_keywords))
        self._rx_boycott = _compile_union_regex(self.boycott_brands)
        self._rx_torku = _compile_union_regex([p for p in self.excluded_brands if p in ("torku", "banada", "premia")])
        self._rx_other_excluded_brands = _compile_union_regex(
            [p for p in self.excluded_brands if p not in ("torku", "banada", "premia")]
        )
        self._rx_junk = _compile_union_regex(self.excluded_junk)
        self._rx_category = _compile_union_regex(
            list(self.excluded_category_items)
            + list(NON_FOOD_HYGIENE_KEYWORDS)
            + list(EXTRA_EXCLUDED_CATEGORY_KEYWORDS)
        )
        self._rx_nut_seeds = _compile_union_regex(self.excluded_nut_seeds)
        self._rx_snack = _compile_union_regex(self.snack_keywords)

    def evaluate(
        self,
        product_name: str,
        brand: str = "",
        category: str | bool = "",
        *,
        require_snack_keyword: bool = False,
    ) -> tuple[bool, str]:
        if isinstance(category, bool):
            require_snack_keyword = category
            category = ""
        full = f"{brand} {product_name}".strip()
        h_tr = tr_lower(full)
        h_asc = ascii_fold(full)
        cat_asc = ascii_fold(category) if category else ""

        # 0. Self-managed user blocklist (data/user_blocklist.json)
        if _matches_union(self._rx_user_brands, h_tr, h_asc):
            return False, "user_blocked_brand"
        if _matches_union(self._rx_user_keywords, h_tr, h_asc):
            return False, "user_blocked_keyword"

        # 1. Boycott: Ülker & Yıldız Holding / pladis
        if _matches_union(self._rx_boycott, h_tr, h_asc):
            return False, "boycott_ulker_yildiz"

        # 2. User excluded brands (Torku, Nestlé, Daphne, Dr. Oetker)
        if _matches_union(self._rx_torku, h_tr, h_asc):
            return False, "excluded_torku"
        if _matches_union(self._rx_other_excluded_brands, h_tr, h_asc):
            return False, "excluded_brand"
        # Nestlé Damak (avoid blocking "Osmanoğlu Damak Tadı")
        if _contains_token_or_phrase(h_tr, h_asc, "damak") and "damak tadi" not in h_asc:
            return False, "excluded_brand"

        # 3. Cheap private-label junk (Centro, Xroll, Peki, etc.)
        if _matches_union(self._rx_junk, h_tr, h_asc):
            return False, "excluded_junk_pl"

        # 4. Tambol rule: ONLY plain "bol sütlü" / "sütlü" Tambol is allowed
        #    (checked before excluded_category so "Tambol Şeker İlavesiz" keeps reason excluded_tambol_variant)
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

        # 5. Milka rule: ONLY allow "Milka Çikolata Rüyası" (including marketfiyati's "Milka Rüyası Çikolata")
        if _contains_token_or_phrase(h_tr, h_asc, "milka"):
            is_cikolata_ruyasi = (
                "cikolata ruyasi" in h_asc
                or ("milka ruyasi" in h_asc and "cikolata" in h_asc)
            ) and not any(w in h_asc for w in ("dondurma", "kremasi", "spread"))
            if not is_cikolata_ruyasi:
                return False, "excluded_milka_variant"

        # 6. Excluded categories: cereals/Nesfit/Kellogg's/granola/fit/diet/protein/fruit/nut bars,
        #    dried fruit/pestil, chickpea/protein chips, gums, cookies, quark/yogurt/puding/sütlü tatlı,
        #    plus non-food / personal care / hygiene / cleaning items (ALWAYS rejected even for snack brands)
        if (
            _matches_union(self._rx_category, h_tr, h_asc)
            or bool(_RX_NON_FOOD_STEMS_ASC.search(h_asc))
            or bool(_RX_EXTRA_EXCLUDED_STEMS_ASC.search(h_asc))
            or (
                bool(cat_asc)
                and (
                    bool(_RX_NON_FOOD_STEMS_ASC.search(cat_asc))
                    or bool(_RX_NON_FOOD_CATEGORY_ASC.search(cat_asc))
                )
            )
        ):
            return False, "excluded_category"

        # 7. Eti chocolate tablets ONLY (keep Eti gofret, Browni, kek, Canga, Paykek, Alaska Frigo, Fıstık İşi)
        is_eti = _contains_token_or_phrase(h_tr, h_asc, "eti")
        is_eti_choc_signal = (
            any(w in h_asc for w in ("cikolata", "tablet"))
            or bool(re.search(r"\bcik\.", h_asc))
            or ("karam" in h_asc and "bitter" in h_asc)
        )
        if is_eti and is_eti_choc_signal:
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

        # 8. Large tub / container / family-pack ice creams (keep stick, cone, and mini-pack ice creams)
        if _is_excluded_tub_ice_cream(h_tr, h_asc):
            return False, "excluded_tub_ice_cream"

        # 9. Draje rule: ONLY Kahve Dünyası Bonte, Antep Fıstıklı Draje, or Fındıklı Draje
        if any(w in h_asc for w in ("draje", "cakiltasi", "bonte")):
            is_bonte = "bonte" in h_asc and "kahve dunyasi" in h_asc
            is_antep_draje = "draje" in h_asc and "antep" in h_asc
            is_findik_draje = "draje" in h_asc and "findik" in h_asc
            if not (is_bonte or is_antep_draje or is_findik_draje):
                return False, "excluded_draje_variant"

        # 10. Plain biscuits, crackers, galeta, grissini
        #     Exception: chocolate bars/dragees containing biscuit/cracker bits (e.g., Bonte)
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

        # 11. Non-snack guard (pantry, breakfast spreads, olives/Marmarabirlik, helva/lokum/pişmaniye, etc.)
        for pat in self.non_snack_keywords:
            if _contains_token_or_phrase(h_tr, h_asc, pat):
                if (
                    ("findik kremasi" in h_asc or "fındık kreması" in h_tr)
                    and pat in ("fındık ezmesi", "fıstık ezmesi", "bal", "bal ")
                ):
                    continue
                if pat in ("yoğurt", "yogurt") and any(
                    w in h_asc for w in ("cips", "lay", "ruffles", "doritos", "patito", "cipso")
                ):
                    continue
                return False, "not_snack"

        # 12. Kuruyemiş & seeds rule:
        #     - Confectionery containing nuts (gofret, çikolata, krema, kek, draje, dondurma) is NOT raw kuruyemiş
        #       (except chocolate-coated leblebi, which is still kuruyemiş).
        #     - Raw/packaged Antep Fıstığı -> ok_extreme_only (shown ONLY on Extreme+ deals).
        #     - All other kuruyemiş / seeds -> excluded_nut_seed.
        is_confectionery = (
            not _contains_token_or_phrase(h_tr, h_asc, "leblebi")
            and any(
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
        )
        if not is_confectionery:
            if any(p in h_asc for p in ("antep fistigi", "antep fistik")):
                return True, "ok_extreme_only"
            if _matches_union(self._rx_nut_seeds, h_tr, h_asc):
                return False, "excluded_nut_seed"
            if _contains_token_or_phrase(h_tr, h_asc, "master nut"):
                return False, "excluded_nut_seed"

        # 13. Positive snack keyword check when scanning mixed catalogs (BIM/Panda/Getir campaigns)
        if require_snack_keyword:
            if not _matches_union(self._rx_snack, h_tr, h_asc):
                return False, "not_snack"

        return True, "ok"
