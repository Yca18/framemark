"""Lookalike creator names: UTS #39 skeletons, mixed/whole-script checks, punycode (docs §6)."""
from __future__ import annotations

import itertools

import pytest

from framemark import confusables
from framemark.registry import RegistryError, normalize_creator_id, skeleton


def _same(a: str, b: str) -> bool:
    return skeleton(a) == skeleton(b)


@pytest.mark.parametrize("fake", [
    "аlice.test",           # Cyrillic а
    "alicе.test",           # Cyrillic е
    "nytіmes.com",          # Cyrillic і
    "gοogle.com",           # Greek omicron
    "αlice.test",           # Greek alpha
    "p\u0430ypal.com",          # Cyrillic а
])
def test_cyrillic_and_greek_homoglyphs_collide(fake):
    real = fake.translate({0x430: "a", 0x435: "e", 0x456: "i", 0x3bf: "o", 0x3b1: "a"})
    assert real.isascii()
    assert _same(fake, real)


def test_fullwidth_collides():
    assert _same("ａｌｉｃｅ.test", "alice.test")
    assert _same("ＮＹＴＩＭＥＳ.com", "nytimes.com")


def test_punycode_compared_decoded():
    puny = "аlice.test".encode("idna").decode()
    assert puny.startswith("xn--")
    assert _same(puny, "alice.test")
    assert _same("XN--" + puny[4:], "alice.test")


def test_bad_punycode_does_not_raise():
    assert skeleton("xn--zz-zzz!!.test")


@pytest.mark.parametrize("a,b", [
    ("nytimes.com", "nyt1mes.com"), ("nytimes.com", "nytirnes.com"), ("a1ice.test", "alice.test"),
    ("g00gle.com", "google.com"), ("vvikipedia.org", "wikipedia.org"), ("cnn-news.com", "cnnnews.com"),
])
def test_existing_cases(a, b):
    assert _same(a, b)


def test_platform_ids_untouched():
    assert skeleton("twitch:12345") == "twitch:12345"


SAMPLE_NAMES = """
google.com youtube.com facebook.com twitter.com instagram.com wikipedia.org amazon.com
yahoo.com reddit.com linkedin.com netflix.com microsoft.com apple.com twitch.tv tiktok.com
nytimes.com cnn.com bbc.co.uk bbc.com theguardian.com washingtonpost.com wsj.com reuters.com
apnews.com bloomberg.com forbes.com npr.org foxnews.com nbcnews.com cbsnews.com abcnews.go.com
latimes.com usatoday.com economist.com ft.com aljazeera.com vice.com vox.com wired.com
theverge.com techcrunch.com engadget.com arstechnica.com github.com gitlab.com stackoverflow.com
medium.com substack.com patreon.com vimeo.com dailymotion.com spotify.com soundcloud.com
paypal.com stripe.com shopify.com etsy.com ebay.com walmart.com target.com bestbuy.com
espn.com nba.com nfl.com mlb.com fifa.com olympics.com nasa.gov whitehouse.gov un.org who.int
alice.test bob.test carol.test dave.test erin.test frank.test grace.test heidi.test ivan.test
judy.test mallory.test oscar.test peggy.test trent.test victor.test walter.test
mail.com mall.com main.com maine.com cool.com coal.com
""".split()


def test_no_false_positives_on_sample_names():
    pairs = [(a, b) for a, b in itertools.combinations(SAMPLE_NAMES, 2) if _same(a, b)]
    # The legacy table maps i->l, so mail/mall collide; that predates TR39 and is accepted.
    assert pairs == [("mail.com", "mall.com")]


def test_mixed_script_detected():
    assert confusables.is_mixed_script("аlice")          # Cyrillic а in Latin
    assert not confusables.is_mixed_script("alice")
    assert not confusables.is_mixed_script("асе")  # all Cyrillic
    assert not confusables.is_mixed_script("alice-2")         # Common chars mix with anything
    assert not confusables.is_mixed_script("東京タワー")  # Han + Katakana = Jpan


def test_whole_script_confusable_detected():
    assert confusables.is_whole_script_confusable("асе")  # Cyrillic "асе" ~ "ace"
    assert not confusables.is_whole_script_confusable("ace")
    assert not confusables.is_whole_script_confusable("москва")  # москва


def test_lookalike_reasons():
    assert confusables.lookalike_reasons("аlice.test") == ["mixed_script"]
    puny = "\u0430\u0441\u0435.test".encode("idna").decode()
    assert confusables.lookalike_reasons(puny) == ["whole_script_confusable"]
    assert confusables.lookalike_reasons("alice.test") == []


def test_registration_still_rejects_punycode_with_reason():
    puny = "аlice.test".encode("idna").decode()
    with pytest.raises(RegistryError, match="mixed scripts"):
        normalize_creator_id(puny)
    with pytest.raises(RegistryError, match="punycode"):
        normalize_creator_id("xn--bcher-kva.test")  # bücher: still not accepted yet
