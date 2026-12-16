"""Stream ``geom.iterator`` shapes in bounded product chunks.

One iterator over a whole large model holds its kernel caches until it is done. On the
563 MB Nobel M1 model that OOM-killed SpaceInteractions at both 6 and 12 GiB. Same remedy
and same knob (``IFCTOPOLOGY_ITERATOR_CHUNK``) as ``tasks._geometry_from_iterator``, kept
separate because ingest scripts must not import the worker's ``tasks`` module.
"""

from __future__ import annotations

import ctypes
import gc
import os
from typing import Any, Iterable, Iterator, List

import ifcopenshell.geom

DEFAULT_CHUNK = 1000


def chunk_size() -> int:
    """Products per iterator run; 0 (or negative) = one run over all products."""
    try:
        value = int(os.environ.get("IFCTOPOLOGY_ITERATOR_CHUNK", str(DEFAULT_CHUNK)))
    except ValueError:
        value = DEFAULT_CHUNK
    return max(value, 0)


def _release_native_memory() -> None:
    """Hand freed heap back to the OS (glibc only)."""
    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass


def _shapes_one_by_one(products: List[Any], settings: Any, log: Any, label: str) -> Iterator[Any]:
    failed = 0
    for product in products:
        try:
            shape = ifcopenshell.geom.create_shape(settings, product)
        except Exception:
            failed += 1
            continue
        yield shape
        del shape
    if failed:
        log.warning("%s: no geometry for %d of %d products", label, failed, len(products))


def iter_shapes(ifc: Any, products: Iterable[Any], settings: Any, num_threads: int, log: Any, label: str) -> Iterator[Any]:
    """Yield the triangulated shape of every product that has one.

    Consumers must not keep a yielded shape past the next iteration. A chunk whose iterator
    cannot start is redone one product at a time, so only products that fail by themselves
    are left out, as the iterator would do.
    """
    # Products without a representation never yield a shape; they would only pad the chunks.
    todo: List[Any] = [p for p in products if getattr(p, "Representation", None) is not None]
    size = chunk_size() or max(len(todo), 1)
    for start in range(0, len(todo), size):
        chunk = todo[start : start + size]
        iterator = None
        try:
            iterator = ifcopenshell.geom.iterator(settings, ifc, num_threads, include=chunk)
            # False also means "nothing in this chunk has a body", which is not an error.
            ready = iterator.initialize()
        except Exception:
            log.warning(
                "%s: geometry iterator unavailable for products %d-%d of %d, taking them one by one",
                label, start, start + len(chunk), len(todo), exc_info=True,
            )
            ready = False
            yield from _shapes_one_by_one(chunk, settings, log, label)
        while ready:
            shape = iterator.get()
            yield shape
            del shape
            ready = iterator.next()
        del iterator
        if len(todo) > size:
            _release_native_memory()
