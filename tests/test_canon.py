"""Unit and boundary tests for URL validation and canonicalization."""

from __future__ import annotations

import pytest

from sieve.canon import MAX_URL_LENGTH, validate_and_canonicalize


@pytest.mark.parametrize(
    ("raw_url", "expected_key"),
    [
        ("https://www.ExampleShop.org/", "exampleshop.org"),
        ("exampleshop.org", "exampleshop.org"),
        ("http://EXAMPLESHOP.org/?utm=social#promo", "exampleshop.org"),
        ("exampleshop.org/catalog", "exampleshop.org/catalog"),
        ("exampleshop.org/Catalog", "exampleshop.org/Catalog"),
        ("blog.exampleshop.org", "blog.exampleshop.org"),
    ],
)
def test_canonical_reference_vectors(raw_url: str, expected_key: str) -> None:
    res = validate_and_canonicalize(raw_url)
    assert res is not None
    assert res.canonical_key == expected_key


def test_case_sensitive_path_produces_distinct_keys() -> None:
    lower = validate_and_canonicalize("https://exampleshop.org/catalog")
    upper = validate_and_canonicalize("https://exampleshop.org/Catalog")
    assert lower is not None and upper is not None
    assert lower.canonical_key != upper.canonical_key
    assert lower.canonical_hash != upper.canonical_hash


def test_only_leading_www_is_stripped() -> None:
    sub = validate_and_canonicalize("https://www.blog.exampleshop.org/Promo/")
    assert sub is not None
    assert sub.canonical_key == "blog.exampleshop.org/Promo"

    mid = validate_and_canonicalize("https://sub.www.exampleshop.org/")
    assert mid is not None
    assert mid.canonical_key == "sub.www.exampleshop.org"


@pytest.mark.parametrize(
    "invalid_url",
    [
        "",
        "   ",
        "ftp://exampleshop.org",
        "javascript:alert(1)",
        "//exampleshop.org",
        "https://exampleshop.org:8080/app",
        "exampleshop.org:8443",
        "https://user:pass@exampleshop.org/",
        "user:pass@exampleshop.org",
        "http://127.0.0.1/admin",
        "https://192.168.1.1",
        "103.10.10.10",
        "http://[::1]/test",
        "http://localhost/test",
        "localhost",
        "https://sub.localhost/test",
        "https://exampleshop.org/with space",
        "https://example.com/" + ("a" * MAX_URL_LENGTH),
    ],
)
def test_invalid_urls_rejected(invalid_url: str) -> None:
    assert validate_and_canonicalize(invalid_url) is None


def test_max_length_boundary() -> None:
    prefix = "https://example.com/"
    exact = prefix + ("a" * (MAX_URL_LENGTH - len(prefix)))
    over = prefix + ("a" * (MAX_URL_LENGTH + 1 - len(prefix)))
    assert validate_and_canonicalize(exact) is not None
    assert validate_and_canonicalize(over) is None

    custom_300 = prefix + ("a" * (300 - len(prefix)))
    custom_301 = prefix + ("a" * (301 - len(prefix)))
    assert validate_and_canonicalize(custom_300, max_length=300) is not None
    assert validate_and_canonicalize(custom_301, max_length=300) is None
