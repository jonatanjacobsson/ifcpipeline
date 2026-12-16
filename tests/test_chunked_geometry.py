"""iter_shapes: chunking must not lose, repeat or reorder-away any product's shape."""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("ifcopenshell")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "topologicpy-worker"))

from ingest_scripts import _chunked_geometry as cg

LOG = logging.getLogger("test")


def _products(n, bodiless=()):
    return [SimpleNamespace(n=i, body=i not in bodiless, Representation=object()) for i in range(n)]


@pytest.fixture
def runs(monkeypatch):
    """Replace geom.iterator with one that yields the number of every product with a body."""
    seen = []

    class FakeIterator:
        def __init__(self, settings, ifc, threads, include):
            seen.append([p.n for p in include])
            if ifc == "raise" and len(seen) == 2:
                raise RuntimeError("boom")
            self.todo = [p.n for p in include if p.body]

        def initialize(self):
            return bool(self.todo)

        def get(self):
            return self.todo[0]

        def next(self):
            self.todo.pop(0)
            return bool(self.todo)

    def create_shape(settings, product):
        if not product.body:
            raise RuntimeError("no body")
        return product.n

    monkeypatch.setattr(cg.ifcopenshell.geom, "iterator", FakeIterator)
    monkeypatch.setattr(cg.ifcopenshell.geom, "create_shape", create_shape)
    return seen


def _run(products, ifc=None):
    return list(cg.iter_shapes(ifc, products, None, 1, LOG, "t"))


@pytest.mark.parametrize("size,expected_runs", [("3", 4), ("10", 1), ("0", 1), ("junk", 1)])
def test_every_shape_is_yielded_once(monkeypatch, runs, size, expected_runs):
    monkeypatch.setenv("IFCTOPOLOGY_ITERATOR_CHUNK", size)
    assert _run(_products(10)) == list(range(10))
    assert len(runs) == expected_runs


def test_a_chunk_without_bodies_does_not_end_the_model(monkeypatch, runs):
    monkeypatch.setenv("IFCTOPOLOGY_ITERATOR_CHUNK", "2")
    assert _run(_products(6, bodiless={2, 3})) == [0, 1, 4, 5]


def test_a_chunk_that_cannot_start_is_redone_one_by_one(monkeypatch, runs, caplog):
    monkeypatch.setenv("IFCTOPOLOGY_ITERATOR_CHUNK", "2")
    with caplog.at_level(logging.WARNING):
        assert _run(_products(6, bodiless={3}), ifc="raise") == [0, 1, 2, 4, 5]
    assert "products 2-4 of 6" in caplog.text
    assert "no geometry for 1 of 2 products" in caplog.text


def test_products_without_representation_are_left_out(runs):
    products = _products(3)
    products[1].Representation = None
    assert _run(products) == [0, 2]
    assert runs == [[0, 2]]


def test_no_products_starts_no_iterator(runs):
    assert _run([]) == []
    assert runs == []
