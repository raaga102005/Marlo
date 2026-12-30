"""Match a customer's words to the shop's names, despite spelling and filler words.

Names are compared by how they sound, so "chinni", "chini" and "चीनी" are one word. After that only
vowels, and the h of a dh or bh, may differ ("mggi", "arhr", "daniya"). A different consonant is a different word: "dalia"
is not "dalda". When a name could still be several things, all of them come back, and nobody picks.
"""

import re
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from itertools import product as combinations

from marlo.records import ShopRecords
from marlo.records.lookups import _words

VOWELS = set("aeiou")
SHORTEST_GUESS = 4       # letters a word needs before one slip is allowed
LONG_WORD = 8            # from here, two slips
SHORTEST_ALONE = 6       # a misspelt word that is only part of a name must be at least this long

FILLER = set("wala wali wale vala vali vale ka ke ki the of "
             "वाला वाली वाले का के की rs rupay rupaye rupee rupees rupya रुपये रुपए रुपया".split())
MEASURES = {word: measure for measure, words in {
    "gram": "g gm gms gram grams ग्राम", "litre": "l lt ltr litre litres liter liters लीटर",
    "ml": "ml", "kg": "kg",
}.items() for word in words.split()}
# Words that say what a thing is like, not what it is. Alone they never identify a product.
DESCRIBING = "safed kala kali black red lal laal sada khula khuli loose chota choti bada badi small large " \
             "sabut desi powder seeds gold सफेद काला काली लाल खुला खुली छोटा बड़ा साबुत देसी पाउडर".split()
HONORIFICS = set("ji bhai bhaiya sahab saab madam जी भाई भैया साहब मैडम".split())

_CONSONANTS = dict(zip(
    "कखगघङचछजझञटठडढणतथदधनपफबभमयरलवशषसहळ",
    "k kh g gh n ch ch j jh n t th d dh n t th d dh n p f b bh m y r l v s s s h l".split()))
_VOWEL_LETTERS = dict(zip("अआइईउऊऋएऐओऔऑ", "a a i i u u ri e e o o o".split()))
_VOWEL_SIGNS = dict(zip("ािीुूृेैोौॉ", "a i i u u ri e e o o o".split()))
_VIRAMA, _NUKTA = "्", "़"


def _from_hindi(word: str) -> str:
    out, letters = [], [c for c in word if c != _NUKTA]
    for here, after in zip(letters, [*letters[1:], ""]):
        if here in _CONSONANTS:
            out.append(_CONSONANTS[here])
            if after in _CONSONANTS or after and after in "ंँ":
                out.append("a")  # the vowel that is spoken but not written
        elif here in "ंँ":
            out.append("n")
        elif here != _VIRAMA:
            out.append(_VOWEL_LETTERS.get(here) or _VOWEL_SIGNS.get(here) or here)
    return "".join(out)


def sound(word: str) -> str:
    """One spelling for every way of writing the same sound: चीनी, cheeni and chinni are "Cini"."""
    word = _from_hindi(word)
    for written, heard in [
            ("chh", "C"), ("ch", "C"), ("sh", "s"), ("ph", "f"), ("ck", "k"), ("c", "k"), ("q", "k"),
            ("w", "v"), ("z", "j"), ("x", "ks"), ("aa", "a"), ("ee", "i"), ("oo", "u"), ("ai", "e"),
            ("au", "o"), ("iya", "ia")]:
        word = word.replace(written, heard)
    word = re.sub("ay$", "e", word)  # चाय and chai
    return re.sub(r"(\D)\1+", r"\1", word)


def _slips(a: str, b: str) -> int | None:
    """How many vowels to add, drop or change, or h to add or drop, to turn a into b.
    None if another consonant differs."""
    far = 99

    def skip(letter: str) -> int:
        return 1 if letter in VOWELS or letter == "h" else far

    row = [0]
    for y in b:
        row.append(row[-1] + skip(y))
    for x in a:
        above, row = row, [row[0] + skip(x)]
        for j, y in enumerate(b, start=1):
            change = 0 if x == y else 1 if x in VOWELS and y in VOWELS else far
            row.append(min(above[j - 1] + change, above[j] + skip(x), row[-1] + skip(y)))
    return row[-1] if row[-1] < far else None


def _corrections(word: str, known: Iterable[str]) -> list[str]:
    """The known words this may be a misspelling of."""
    found = []
    for other in known:
        longest = max(len(word), len(other))
        if longest < SHORTEST_GUESS or word[:1] != other[:1] or any(c.isdigit() for c in word + other):
            continue
        slips = _slips(word, other)
        if slips is not None and slips <= (2 if longest >= LONG_WORD else 1):
            found.append(other)
    return found


@dataclass(frozen=True)
class Match:
    ids: tuple[str, ...] = ()  # none, one, or several to choose from
    guessed: bool = False      # True when a slip had to be corrected


class Names:
    """What each thing is called, ready for matching. `split` turns text into comparable words."""

    def __init__(self, names: dict[str, tuple[str, ...]], split: Callable[[str], tuple[str, ...]],
                 describing: frozenset[str] = frozenset()):
        self._split, self._describing = split, describing
        self.names = {id_: [split(name) for name in known_as] for id_, known_as in names.items()}
        self._all = {id_: {w for words in known_as for w in words} for id_, known_as in self.names.items()}
        self._vocabulary = sorted(set().union(*self._all.values()))

    def _whole(self, words: tuple[str, ...]) -> list[str]:
        """Things with a name of exactly these words, in any order, or run together."""
        return [id_ for id_, names in self.names.items()
                if any(set(words) == set(name) or "".join(words) == "".join(name) for name in names)]

    def _part(self, words: tuple[str, ...]) -> list[str]:
        """Things whose names, taken together, hold all these words."""
        if all(w in self._describing or w.isdigit() for w in words):
            return []
        return [id_ for id_, known in self._all.items() if set(words) <= known]

    def find(self, text: str) -> Match:
        words = self._split(text)
        if not words:
            return Match()
        found = self._whole(words) or self._part(words)
        if found:
            return Match(tuple(found))
        options = [[w] if w in self._vocabulary else _corrections(w, self._vocabulary) for w in words]
        ids: dict[str, None] = {}
        doubtful: dict[str, None] = {}
        for corrected in combinations(*options):
            short = any(new != old and len(new) < SHORTEST_ALONE for new, old in zip(corrected, words))
            whole = self._whole(corrected)
            (doubtful if short and not whole else ids).update(dict.fromkeys(whole or self._part(corrected)))
        # A doubtful match never decides, but it does show that another reading is possible.
        ids |= doubtful if len(ids | doubtful) > 1 else {}
        return Match(tuple(ids), bool(ids))


class Matcher:
    """The names of one shop."""

    def __init__(self, shop: ShopRecords):
        self._shop = shop
        self._products = Names(
            shop.product_names(), self._product_words,
            frozenset({sound(w) for w in DESCRIBING} | set(MEASURES.values())
                      | {u.unit for p in shop.list_products() for u in p.units}))
        self._customers = Names(shop.customer_names(), lambda text: tuple(sound(w) for w in _words(text)))

    def _product_words(self, text: str) -> tuple[str, ...]:
        words = []
        for word in _words(text):
            for piece in re.findall(r"\d+|\D+", word):  # "10kg" is "10" and "kg"
                if piece in FILLER:
                    continue
                if piece.isdigit():
                    words.append("".join(str(unicodedata.digit(d)) for d in piece))  # ५ is 5
                else:
                    words.append(MEASURES.get(piece) or self._shop.find_unit(piece) or sound(piece))
        return tuple(words)

    def product(self, text: str, unit: str | None = None) -> Match:
        """Products this may mean. The unit helps only when the shop has a name for that very pack:
        "soyabean oil", 2 tins, is "Soyabean Oil 15 kg Tin"."""
        match = self._products.find(text)
        if len(match.ids) > 1 and unit and not match.guessed:
            words = set(self._product_words(text))
            packs = set(MEASURES.values()) | {unit}
            this_pack = tuple(
                id_ for id_ in match.ids
                if any(unit in name and words == {w for w in name if w not in packs and not w.isdigit()}
                       for name in self._products.names[id_]))
            if len(this_pack) == 1:
                return Match(this_pack)
        return match

    def customer(self, text: str) -> Match:
        """Customers this may mean."""
        found = self._shop.find_customer(text)
        if found:
            return Match(tuple(c.customer_id for c in found))
        match = self._customers.find(text)
        bare = " ".join(w for w in _words(text) if w not in HONORIFICS)
        if not match.ids and bare:  # "Gupta bhai" for "Gupta ji"
            match = self._customers.find(bare)
        return Match(match.ids, bool(match.ids))
