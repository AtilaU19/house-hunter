"""Features read from a listing's text and from the site's feature list.

Nothing is inferred beyond what is written. Every feature is tri-state:
True when the text or the site states it, False only when the text says so
explicitly ("sem elevador", "não aceita animais"), None when nothing is said.
Texts are Portuguese (Brazil); matching ignores case and accents.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Features:
    # "2 dormitórios" in the text (the word dormitório/dormitórios, or "dorm."/
    # "dorms"), as a number; "quartos" alone does not count (sites call any
    # room a quarto). None when the text never states it, or states two
    # different numbers.
    bedrooms_stated: int | None = None
    # Words that make the bedroom count doubtful, in the order found, among:
    # "dependência" (dependência de empregada), "sótão", "reversível"
    # (quarto/dormitório reversível), "cômodo extra", "integrado" (a bedroom
    # joined to the living room: "integrado à sala", "eram 3"), "escritório"
    # (home office used as a room). Empty when none.
    bedroom_doubts: tuple[str, ...] = ()
    # Floor: 0 for "térreo", n for "3º andar"/"terceiro andar"/"andar 3"/
    # "3º pavimento"; None when not stated. "andar alto" alone -> None, with
    # floor_high True.
    floor: int | None = None
    floor_high: bool | None = None
    elevator: bool | None = None  # "elevador" / "sem elevador", site "elevador"
    furnished: str | None = (
        None  # "yes", "semi" (semimobiliado), "no" ("sem mobília"/"não mobiliado")
    )
    pets: bool | None = None  # "aceita pet/animais", "pet friendly"; False for "não aceita animais"
    doorman: bool | None = None  # "portaria", "porteiro" (not "porteiro eletrônico"), "zelador"
    guarantor: str | None = None  # "accepted" ("aceita fiador"), "not_needed" ("sem fiador")
    # "north", "south", "east", "west" for a direction in the same clause as "solar"/"sol"/
    # "orientação"/"face"/"frente"; "morning" for "sol da manhã", "afternoon" for "sol da tarde"
    # (time of day, no direction); empty when none.
    sun: tuple[str, ...] = ()
    renovated: bool | None = None  # True for "reformado"/"recém reformado"; never False
    # Extras found, as fixed English names, in this order when present:
    # "balcony" (sacada, varanda), "extra_bathroom" (banheiro auxiliar,
    # lavabo, banheiro de serviço), "service_room" (dependência), "air_conditioning"
    # (ar-condicionado, split), "kitchen_cabinets" (armários na cozinha),
    # "laundry" (área de serviço, lavanderia), "barbecue" (churrasqueira),
    # "pool" (piscina), "gym" (academia), "party_room" (salão de festas),
    # "playground".
    extras: tuple[str, ...] = field(default_factory=tuple)


_DELIMITERS = re.compile(r"[.;:,\n!?()]")
_NEGATION_BEFORE = re.compile(r"\b(?:nao|sem|nem|nunca|proibid[oa]s?)\s+(?:\w+\s+){0,2}$")
_NEGATION_AFTER = re.compile(r"\s*(?::\s*)?nao\b")
_NUM_WORDS = {"um": 1, "uma": 1, "dois": 2, "duas": 2, "tres": 3, "quatro": 4, "cinco": 5}
_NUM = r"(\d+|um|uma|dois|duas|tres|quatro|cinco)"

# Bedrooms: "2 dormitórios", "dorm.", "dorms", "Dormitórios: 2"; a range such as
# "2 a 3 dormitórios" is skipped.
_BEDROOM = re.compile(
    r"\b(?:" + _NUM + r"\s*(?:a|ate|e|ou|-|/)\s*)?" + _NUM + r"\s*(?:dormitorios?|dorms?\b)"
)
_BEDROOM_LABEL = re.compile(
    r"\bdorm(?:itorios?|s)?\s*:\s*" + _NUM + r"\b(?!\s*(?:a|ate|e|ou|-|/)\s*\d)"
)
_DOUBTS = (
    ("dependência", re.compile(r"\bdependencias?\b")),
    ("sótão", re.compile(r"\bsotao\b")),
    ("reversível", re.compile(r"\breversiv\w*")),
    ("cômodo extra", re.compile(r"\bcomodo\s+extra\b")),
    (
        "integrado",
        re.compile(
            r"\b(?:dormitorios?|dorms?|quartos?)\b[^.;,\n]{0,25}?\bintegrad[oa]s?\b"
            r"|\b(?:eram|era)\s+(?:de\s+)?" + _NUM + r"\s+(?:dormitorios?|dorms?\b|quartos?)"
        ),
    ),
    ("escritório", re.compile(r"\bescritorios?\b")),
)

# Floors: ordinal words and "andar"/"pavimento" with a number.
_ORDINALS = {
    "primeiro": 1,
    "segundo": 2,
    "terceiro": 3,
    "quarto": 4,
    "quinto": 5,
    "sexto": 6,
    "setimo": 7,
    "oitavo": 8,
    "nono": 9,
    "decimo": 10,
}
_FLOOR_DIGIT = re.compile(r"\b(\d{1,2})\s*[oa°]?\s*(?:andar|pavimento)\b")
_FLOOR_WORD = re.compile(r"\b(" + "|".join(_ORDINALS) + r")\s+(?:andar|pavimento)\b")
_FLOOR_AFTER_WORD = re.compile(r"\bandar\s+(\d{1,2})\b")
_FLOOR_HIGH = re.compile(r"\b(?:andar\s+alto|alto\s+andar)\b")
_GROUND = re.compile(r"\bterreo\b")
_GROUND_UNIT = re.compile(r"\b(?:apartamento|apto|ap|unidade|imovel|andar)\s*$")
_GROUND_IN = re.compile(r"\b(?:no|na|em)\s*$")
_GROUND_AMENITY_AFTER = re.compile(r"\s+(?:do|da|de)\s+(?:condominio|predio|edificio|bloco)\b")
_COMMON_AREA = re.compile(
    r"\b(?:salao|hall|portaria|garagem|vaga|area|academia|piscina|playground|churrasqueira|"
    r"quadra|lobby|recepcao|condominio|predio|edificio|bloco|lavanderia|espaco|"
    r"estacionamento|fachada|entrada|acesso|loja|sala)\b"
)
_OTHER_BUILDING = re.compile(r"\b(?:ao lado|vizinh\w*|em frente|do lado)\b")

_ELEVATOR = re.compile(r"\belevador(?:es)?\b")
_DOORMAN = re.compile(r"\bportaria\b|\bporteiro\b(?! eletronico)|\bzelad(?:or|oria)\w*")
_PET_POSITIVE = re.compile(
    r"\baceit\w*\s+(?:\w+\s+){0,3}?(?:pets?|animais|animal)\b"
    r"|\bpet[\s-]*friendly\b"
    r"|\bpermit\w*\s+(?:\w+\s+){0,2}?(?:pets?|animais|animal)\b"
)
_PET_NEGATIVE = re.compile(
    r"\b(?:nao|sem|proibid[oa]s?)\s+(?:\w+\s+){0,2}?"
    r"(?:animais|pets?|animal|caes|cachorros?|gatos?)\b"
)
# "de grande porte", "cães grandes": a size limit, not a general "no"
_PET_LARGE_AFTER = re.compile(r"\s*(?:de\s+)?(?:grande|grandes)\b")

_SEMI = re.compile(r"\bsemi[\s-]*mobili")
_MOBILIADO = re.compile(r"\bmobiliad[oa]s?\b")
_MOBILIA_DENIED = re.compile(r"\bsem\s+mobili\w*|\bnao\s+(?:\w+\s+){0,2}?mobilia\b")
_FURNISHED_UNSURE = re.compile(
    r"\bpode\s+ser\s+mobiliad\w*|\bmobilia\s+opcional"
    r"|\bmobiliad[oa]s?\s+(?:a\s+combinar|a\s+negociar|opcional)"
)
# "cozinha mobiliada", "armários e cozinha mobiliados": a part of the unit, not the unit
_FURNISHED_PART_BEFORE = re.compile(
    r"\b(?:cozinhas?|armarios?|banheiros?|quartos?|dormitorios?|lavanderia)\s+"
    r"(?:e\s+)?(?:\w+\s+)?$"
)

_FIADOR = re.compile(r"\bfiador(?:es)?\b")
_FIADOR_NOT_NEEDED_BEFORE = re.compile(
    r"\b(?:sem|dispensa\w*|dispensad[oa]s?)\s+(?:\w+\s+){0,2}$"
    r"|\bnecessidade\s+de\s+$"
    r"|\bnao\s+(?:\w+\s+)?(?:exige|precisa|necessita)\s+(?:de\s+)?$"
    r"|\bnao\s+e\s+(?:exigid|necessari|obrigatori)\w*\s+(?:o\s+)?$"
)
_FIADOR_NOT_NEEDED_AFTER = re.compile(r"\s*(?::\s*)?nao\s+(?:e\s+)?(?:exigid|necessari|obrigatori)")
_FIADOR_IGNORED_BEFORE = re.compile(r"\bnao\s+(?:\w+\s+){0,2}$")

_SUN_ANCHOR = re.compile(r"\b(?:solar|sol|orientacao|face|frente)\b")
_SUN_DIRECTION = re.compile(r"\b(norte|sul|leste|oeste)\b")
_SUN_NAMES = {"norte": "north", "sul": "south", "leste": "east", "oeste": "west"}
_SUN_ORDER = ("north", "south", "east", "west", "morning", "afternoon")
_SUN_MORNING = re.compile(r"\bsol\s+da\s+manha\b")
_SUN_AFTERNOON = re.compile(r"\bsol\s+da\s+tarde\b")

_RENOVATED = re.compile(r"\breformad[oa]s?\b|\brecem[\s-]+pintad[oa]s?\b")
_RENOVATED_NOT_YET = re.compile(
    r"\b(?:a ser|precisa ser|precisando ser|vai ser|sera|sendo|para|ser)\s*$"
)
_RENOVATED_NEEDS_WORK = re.compile(
    r"\b(?:precis\w*|necessit\w*)\b|\bpara\s+reformar\b|\ba\s+ser\s+reformad\w*"
)
_RENOVATED_DENIED = re.compile(r"\b(?:nao|nunca)\b")

# Extras in the order of the Features comment.
_EXTRA_PATTERNS = (
    ("balcony", re.compile(r"\b(?:sacadas?|varandas?)\b")),
    ("extra_bathroom", re.compile(r"\b(?:banheiros? (?:auxiliar|de servico)|lavabos?)\b")),
    ("service_room", re.compile(r"\bdependencias?\b")),
    ("air_conditioning", re.compile(r"\b(?:ar[\s-]*condicionado|split)\b")),
    (
        "kitchen_cabinets",
        re.compile(r"\barmarios?\s+(?:planejados?\s+|embutidos?\s+)?(?:na|de|da|em)\s+cozinha\b"),
    ),
    ("laundry", re.compile(r"\b(?:area[\s-]+de[\s-]+servico|lavanderia)\b")),
    ("barbecue", re.compile(r"\bchurrasqueiras?\b")),
    ("pool", re.compile(r"\bpiscinas?\b")),
    ("gym", re.compile(r"\bacademia\b")),
    ("party_room", re.compile(r"\bsalao[\s-]+de[\s-]+festas?\b")),
    ("playground", re.compile(r"\bplaygrounds?\b")),
)

# Site feature words (normalized with _slug) and what they mean.
_SITE_EXTRAS = {
    "sacada": "balcony",
    "varanda": "balcony",
    "banheiro auxiliar": "extra_bathroom",
    "lavabo": "extra_bathroom",
    "dependencia": "service_room",
    "dependencia de empregada": "service_room",
    "ar condicionado": "air_conditioning",
    "armarios na cozinha": "kitchen_cabinets",
    "area de servico": "laundry",
    "lavanderia": "laundry",
    "churrasqueira": "barbecue",
    "piscina": "pool",
    "academia": "gym",
    "salao de festas": "party_room",
    "playground": "playground",
}
_SITE_PET = {"pet", "pets", "aceita pet", "aceita pets", "aceita animais", "pet friendly"}
_SITE_DOORMAN = {"portaria", "portaria 24h", "porteiro", "zelador"}
_SITE_SEMI = {"semimobiliado", "semi mobiliado"}
_SITE_FURNISHED = {"mobiliado", "mobiliada"}


def _norm(text: str) -> str:
    """Lower case, no accents, single spaces."""
    decomposed = unicodedata.normalize("NFKD", text)
    plain = "".join(char for char in decomposed if not unicodedata.combining(char))
    return " ".join(plain.lower().split())


def _slug(name: str) -> str:
    return " ".join(_norm(name).replace("-", " ").replace("_", " ").split())


def _segment_before(text: str, pos: int, size: int = 40) -> str:
    """The text right before ``pos`` (at most ``size`` characters), from the last clause break."""
    return _DELIMITERS.split(text[max(0, pos - size) : pos])[-1]


def _segment_after(text: str, pos: int, size: int = 40) -> str:
    """The text right after ``pos`` (at most ``size`` characters), up to the next clause break."""
    return _DELIMITERS.split(text[pos : pos + size])[0]


def _clause(text: str, start: int, end: int) -> str:
    return f"{_segment_before(text, start, 80)} {text[start:end]} {_segment_after(text, end, 80)}"


def _sentence_around(text: str, start: int, end: int) -> str:
    """The whole sentence of a match (breaks at . ; ! ? and newline, not at commas)."""
    left = re.split(r"[.;!?\n]", text[:start])[-1]
    right = re.split(r"[.;!?\n]", text[end:])[0]
    return f"{left} {text[start:end]} {right}"


def _negated(text: str, start: int, end: int) -> bool:
    """A match is denied when a negation comes before it in its clause ("não possui X",
    "sem X") or right after it ("X: não", "X não há")."""
    return bool(_NEGATION_BEFORE.search(_segment_before(text, start))) or bool(
        _NEGATION_AFTER.match(text, end)
    )


def _presence(text: str, positive: re.Pattern[str]) -> bool | None:
    """True if a match is not negated, False if every match is negated, None if no match."""
    negated = False
    for match in positive.finditer(text):
        if _negated(text, match.start(), match.end()):
            negated = True
        else:
            return True
    return False if negated else None


def _to_int(token: str) -> int:
    return int(token) if token.isdigit() else _NUM_WORDS[token]


def _bedrooms(text: str) -> int | None:
    counts = set()
    for match in _BEDROOM.finditer(text):
        if match.group(1) is None:  # "2 a 3 dormitórios" is a range, not a count
            counts.add(_to_int(match.group(2)))
    counts.update(_to_int(match.group(1)) for match in _BEDROOM_LABEL.finditer(text))
    return counts.pop() if len(counts) == 1 else None


def _bedroom_doubts(text: str) -> tuple[str, ...]:
    found = []
    for label, pattern in _DOUBTS:
        for match in pattern.finditer(text):
            if not _negated(text, match.start(), match.end()):
                found.append((match.start(), label))
                break
    return tuple(label for _, label in sorted(found))


def _floor(text: str) -> tuple[int | None, bool | None]:
    values: set[int] = set()
    numbered = [(m, int(m.group(1))) for m in _FLOOR_DIGIT.finditer(text)]
    numbered += [(m, int(m.group(1))) for m in _FLOOR_AFTER_WORD.finditer(text)]
    numbered += [(m, _ORDINALS[m.group(1)]) for m in _FLOOR_WORD.finditer(text)]
    for match, number in numbered:
        if 1 <= number <= 60 and not _OTHER_BUILDING.search(
            _clause(text, match.start(), match.end())
        ):
            values.add(number)
    for match in _GROUND.finditer(text):
        if _OTHER_BUILDING.search(_clause(text, match.start(), match.end())):
            continue
        if _GROUND_AMENITY_AFTER.match(text, match.end()):  # "andar térreo do condomínio"
            continue
        before = _segment_before(text, match.start())
        if _GROUND_UNIT.search(before):
            values.add(0)
        elif _GROUND_IN.search(before):
            # "salão de festas no térreo" and "1 vaga no térreo" are not the unit
            head = _GROUND_IN.sub("", before).split()[-3:]
            if not _COMMON_AREA.search(" ".join(head)):
                values.add(0)
    floor = values.pop() if len(values) == 1 else None
    high = any(not _negated(text, m.start(), m.end()) for m in _FLOOR_HIGH.finditer(text))
    return floor, True if high else None


def _with_site(site_says: bool, text_says: bool | None) -> bool | None:
    """The site's list states a feature; the text may deny it. When they
    disagree nothing is assumed: the feature stays unknown."""
    if site_says:
        return None if text_says is False else True
    return text_says


def _pets(text: str, slugs: set[str]) -> bool | None:
    yes = no = False
    for match in _PET_POSITIVE.finditer(text):
        if not _negated(text, match.start(), match.end()):
            yes = True
        elif not _PET_LARGE_AFTER.match(text, match.end()):
            no = True
    for match in _PET_NEGATIVE.finditer(text):
        if not _PET_LARGE_AFTER.match(text, match.end()):
            no = True
    text_says = True if yes else (False if no else None)
    return _with_site(bool(slugs & _SITE_PET), text_says)


def _furnished(text: str, slugs: set[str]) -> str | None:
    if _SEMI.search(text) or slugs & _SITE_SEMI:
        return "semi"
    if _FURNISHED_UNSURE.search(text):
        return None
    stated = False
    denied = bool(_MOBILIA_DENIED.search(text))
    for match in _MOBILIADO.finditer(text):
        if _FURNISHED_PART_BEFORE.search(_segment_before(text, match.start())):
            continue  # only the kitchen or the cabinets
        if _negated(text, match.start(), match.end()):
            denied = True
        else:
            stated = True
    if slugs & _SITE_FURNISHED:
        return None if denied else "yes"
    if stated and denied:
        return None
    if stated:
        return "yes"
    return "no" if denied else None


def _guarantor(text: str) -> str | None:
    kinds = set()
    for match in _FIADOR.finditer(text):
        before = _segment_before(text, match.start(), 45)
        if _FIADOR_NOT_NEEDED_BEFORE.search(before) or _FIADOR_NOT_NEEDED_AFTER.match(
            text, match.end()
        ):
            kinds.add("not_needed")
        elif not _FIADOR_IGNORED_BEFORE.search(before):  # "não aceita fiador" says neither
            kinds.add("accepted")
    return kinds.pop() if len(kinds) == 1 else None


def _sun(text: str) -> tuple[str, ...]:
    found = set()
    for anchor in _SUN_ANCHOR.finditer(text):
        window = _segment_after(text, anchor.end())  # same clause only
        found.update(_SUN_NAMES[m.group(1)] for m in _SUN_DIRECTION.finditer(window))
    if not found:  # the time of day is stated, not a direction
        if _SUN_MORNING.search(text):
            found.add("morning")
        if _SUN_AFTERNOON.search(text):
            found.add("afternoon")
    return tuple(name for name in _SUN_ORDER if name in found)


def _renovated(text: str) -> bool | None:
    for match in _RENOVATED.finditer(text):
        if _negated(text, match.start(), match.end()):
            continue
        sentence = _sentence_around(text, match.start(), match.end())
        if _RENOVATED_NEEDS_WORK.search(sentence) or _RENOVATED_DENIED.search(sentence):
            continue
        if _RENOVATED_NOT_YET.search(_segment_before(text, match.start(), 30)):
            continue
        return True
    return None


def _extras(text: str, slugs: set[str]) -> tuple[str, ...]:
    site = {_SITE_EXTRAS[slug] for slug in slugs if slug in _SITE_EXTRAS}
    return tuple(
        name
        for name, pattern in _EXTRA_PATTERNS
        if name in site or _presence(text, pattern) is True
    )


def extract(description: str | None, site_features: Iterable[str] = ()) -> Features:
    """Read the features of one listing. ``site_features`` are the site's own
    feature words (e.g. "elevador", "pet", "sacada", "mobiliado"); a site
    feature counts as stated (True), unless the text denies it explicitly:
    then the two disagree and the feature stays unknown (None)."""
    slugs = {_slug(feature) for feature in site_features if feature}
    text = _norm(description) if description else ""
    floor, floor_high = _floor(text)
    return Features(
        bedrooms_stated=_bedrooms(text),
        bedroom_doubts=_bedroom_doubts(text),
        floor=floor,
        floor_high=floor_high,
        elevator=_with_site("elevador" in slugs, _presence(text, _ELEVATOR)),
        furnished=_furnished(text, slugs),
        pets=_pets(text, slugs),
        doorman=_with_site(bool(slugs & _SITE_DOORMAN), _presence(text, _DOORMAN)),
        guarantor=_guarantor(text),
        sun=_sun(text),
        renovated=_renovated(text),
        extras=_extras(text, slugs),
    )
