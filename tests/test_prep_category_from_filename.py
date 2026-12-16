# ruff: noqa: S101
"""Regression tests for Prep.get_cat() preserving category_from_filename."""

from __future__ import annotations

import asyncio

from src.meta import Meta
from src.prep import Prep


def test_prep_get_cat_sets_category_from_filename_for_tv(monkeypatch) -> None:
    prep = Prep.__new__(Prep)
    monkeypatch.setattr("src.prep.prep_helpers.is_music_release_name", lambda _path: False)
    monkeypatch.setattr("src.prep.prep_helpers.is_xxx_video_release", lambda _path: False)
    meta = Meta(path="C:/media/Example.Show.S01.1080p.WEB-DL.H.264-GRP", uuid="Example.Show.S01.1080p.WEB-DL.H.264-GRP")

    category = asyncio.run(prep.get_cat(meta.path, meta))

    assert category == "TV"
    assert meta.category_from_filename is True


def test_prep_get_cat_leaves_category_from_filename_false_for_movie(monkeypatch) -> None:
    prep = Prep.__new__(Prep)
    monkeypatch.setattr("src.prep.prep_helpers.is_music_release_name", lambda _path: False)
    monkeypatch.setattr("src.prep.prep_helpers.is_xxx_video_release", lambda _path: False)
    meta = Meta(path="C:/media/Example.Movie.2024.1080p.WEB-DL.H.264-GRP.mkv", uuid="Example.Movie.2024.1080p.WEB-DL.H.264-GRP.mkv")

    category = asyncio.run(prep.get_cat(meta.path, meta))

    assert category == "MOVIE"
    assert meta.category_from_filename is False
