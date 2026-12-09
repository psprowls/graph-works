"""Unit tests for tokens_io — local o200k_base token counting."""

from __future__ import annotations

import tokens_io


def test_count_tokens_empty_is_zero() -> None:
    assert tokens_io.count_tokens("") == 0


def test_count_tokens_single_common_word() -> None:
    # 'hello' is a single common BPE token in o200k_base.
    assert tokens_io.count_tokens("hello") == 1


def test_count_tokens_deterministic() -> None:
    snippet = "def foo() -> int:\n    return 1\n"
    assert tokens_io.count_tokens(snippet) == tokens_io.count_tokens(snippet)


def test_count_tokens_grows_with_text() -> None:
    assert tokens_io.count_tokens("a") < tokens_io.count_tokens("a b c d e f g")


def test_encoder_is_cached() -> None:
    assert tokens_io._encoder() is tokens_io._encoder()
