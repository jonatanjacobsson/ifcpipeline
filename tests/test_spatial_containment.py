"""SpatialContainment: only what can sit in a room is ``contained_in`` it.

The graph path used to make the room the object of every edge touching an
IfcSpace, so ``storey IfcRelAggregates room`` came out as
``storey contained_in room``.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ifcopenshell = pytest.importorskip("ifcopenshell")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "topologicpy-worker"))

import ingest_scripts.SpatialContainment as sc  # noqa: E402

log = logging.getLogger("test_spatial_containment")


def _extract(path: Path, **kwargs):
    ingester = sc.Ingester([path], log, **kwargs)
    ingester.extract()
    edges = {
        (r.subject_global_id, r.relationship_type, r.object_global_id)
        for r in ingester._relationships
    }
    return edges, ingester._summary


# --- one edge at a time, on a stubbed graph ---------------------------------


@pytest.fixture
def edge(monkeypatch):
    """Edges emitted for a graph holding the single edge ``A -> B``."""

    def run(a_class: str, b_class: str):
        pair = (SimpleNamespace(gid="A", ifc_type=a_class), SimpleNamespace(gid="B", ifc_type=b_class))
        monkeypatch.setattr(sc, "HAS_TOPOLOGICPY", True)
        monkeypatch.setattr(sc, "topograph", SimpleNamespace(
            build_graph=lambda *a, **k: object(), edge_nodes=lambda g: [pair], order=lambda g: 2,
        ), raising=False)
        return _extract(Path("model.ifc"))[0]

    return run


@pytest.mark.parametrize("container", [
    "IfcBuildingStorey", "IfcBuilding", "IfcSite", "IfcProject", "IfcFacilityPart",
    "IfcSpatialZone", "IfcZone", "IfcSpaceType", "IfcPropertySet",
])
def test_nothing_that_cannot_be_in_a_room_is_put_there(edge, container):
    assert edge(container, "IfcSpace") == set()
    assert edge("IfcSpace", container) == set()


@pytest.mark.parametrize("element", [
    "IfcFurniture", "IfcFurnishingElement", "IfcCovering", "IfcBuildingElementProxy", "IfcSpaceHeater",
])
def test_element_is_contained_in_its_room(edge, element):
    assert edge("IfcSpace", element) == {("B", "contained_in", "A")}
    assert edge(element, "IfcSpace") == {("A", "contained_in", "B")}


def test_space_heater_is_not_a_room(edge):
    assert edge("IfcBuildingStorey", "IfcSpaceHeater") == {("A", "adjacent_to", "B")}


def test_room_to_room_stays_adjacent(edge):
    assert edge("IfcSpace", "IfcSpace") == {("A", "adjacent_to", "B")}


# --- a real file through the real graph -------------------------------------


@pytest.mark.parametrize("schema", ["IFC2X3", "IFC4"])
def test_storey_is_not_contained_in_its_rooms(schema, tmp_path, monkeypatch):
    pytest.importorskip("topologicpy")
    monkeypatch.setenv("INGEST_TGRAPH_CACHE", "0")
    f = ifcopenshell.file(schema=schema)

    def make(cls, **attrs):
        return f.create_entity(cls, GlobalId=ifcopenshell.guid.new(), **attrs)

    storey, room, chair = make("IfcBuildingStorey"), make("IfcSpace"), make("IfcFurnishingElement")
    make("IfcRelAggregates", RelatingObject=storey, RelatedObjects=[room])
    make("IfcRelContainedInSpatialStructure", RelatingStructure=room, RelatedElements=[chair])
    path = tmp_path / "model.ifc"
    f.write(str(path))

    edges, summary = _extract(path)

    assert summary["method"] == "topologicpy_graph"
    assert edges == {(chair.GlobalId, "contained_in", room.GlobalId)}
    assert summary["skipped_not_room_content"] == 1
    # The IFC-native fallback already had the direction right.
    native, _ = _extract(path, use_topologic=False)
    assert native == edges | {(room.GlobalId, "aggregated_in", storey.GlobalId)}
