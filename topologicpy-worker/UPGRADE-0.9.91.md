# topologicpy 0.9.80 → 0.9.91 (topologicpy-worker)

Pins: `topologicpy==0.9.91` + `topologic_core==8.0.4` (kernel unchanged), backend still
forced with `ENV TOPOLOGICPY_CORE_BACKEND=topologic_core`. Gated 2026-12-21.
The 0.9.70+ handling in [UPGRADE-0.9.80.md](UPGRADE-0.9.80.md) (`_kg_compat.py`, the
`Vertex.Distance` guard, `_topologic_guards.py`) still applies unchanged.

## Why 0.9.91 and not the latest (0.9.97)

| Release | What changed for us |
|---|---|
| 0.9.87 | `topologicpy/Graph.py` renamed to `Graph_deprecated.py`. On topologic_core the class no longer works at all: `Graph.ByVerticesEdges` raises `AttributeError: type object 'Core' has no attribute 'Graph'` |
| 0.9.91 | last release with `TopologicCoreBackend` |
| 0.9.92 | `TopologicCoreBackend` removed. `Core.Backend()` raises `ImportError: TopologicPy requires PythonOCC (pythonocc-core)`. `kernel_smoke.py` fails on 0.9.97: backend `None` |

`pythonocc-core` is conda-only (the PyPI project has no files), and it is the backend the
Dockerfile pins away. Going past 0.9.91 is a kernel change: a conda-based image, a
`kernel_smoke.py` that accepts PythonOCC, and new baselines for every gate below.
`tests/test_topologic_guards.py` fails if the pin is raised past 0.9.91.

### PythonOCC spike (2026-12-21)

A throwaway image answered "what would 0.9.97 give us": `mambaorg/micromamba`, conda-forge
`python=3.12` + `pythonocc-core=8.0.1*`, then pip `topologicpy==0.9.97` and
`ifcopenshell==0.9.0`, no topologic_core. Compared with 0.9.91 on topologic_core, same
branch, same files. Nothing was deployed and the differences are **not diagnosed**: which
kernel is right is unknown.

| Check | topologic_core, 0.9.91 | PythonOCC, 0.9.97 |
|---|---|---|
| ingest_bench, 22 cases | baseline | 19 identical (every TGraph, MEP, egress, wall hosting and KG case); the 3 SpaceInteractions cases differ |
| `rooms_indexed` on A1 0003 | 243 | 238 |
| SpaceInteractions E1-640 × A1 (gate) | 397 | 367 |
| SpaceInteractions E1 × A1 | 915 | 780 |
| SpaceInteractions M1 × A1 | 7,685 | 7,223 |
| SpaceInteractions A1 arch × A1 | 3,177 (327 s) | 3,116 (169 s) |
| roomstamp cells on A1 | 237 mesh + 4 hull, `aae5349af340`, 53,316.696 m³ | 239 mesh + 2 hull, `2d4bee6bf109`, 53,309.026 m³ |
| KG TTL gates | baseline | identical |
| pytest `tests/` without `test_topologic_guards.py` | 244 passed | 242 passed, 7 skipped |

Packaging: pip ifcopenshell and conda PythonOCC only load in one process with
`LD_LIBRARY_PATH=/opt/conda/lib`. Without it, whenever ifcopenshell is imported first,
`import OCC.Core...` fails on `libstdc++.so.6: version CXXABI_1.3.15 not found`, and
topologicpy reports that as "requires PythonOCC". Image size 1.66 GB against 1.28 GB.

The same spike on cde's federation predicates is in cde#348.

A migration therefore starts with the five rooms that do not index and the two roomstamp
cells that change kind, not with the Dockerfile.

## What the worker had to change

`ingest_scripts/EgressCirculation.py` imported the legacy `Graph` inside its
`HAS_TOPOLOGICPY` probe. On 0.9.87+ that import fails, so the unchanged script ran with
`HAS_TOPOLOGICPY = False`: no error, topologicpy just off for the whole script.

- The import is gone from the probe.
- `_navmesh_astar_length` (only reached with `link_navmesh_passages=True`, off by default)
  now uses `TGraph.NavigationGraph` + `TGraph.ShortestPath` and sums the route length from
  the route's vertex coordinates. Same result on 0.9.80 and 0.9.91.
- The legacy route was wrong, so `path_length_m` changes for anyone who turns the option
  on: in a 10 × 6 m room with a block in the middle it reported 4.606 m between two
  points 8 m apart. The TGraph route gives 9.078 m.

## Gates

Old = `origin/main` on 0.9.80. New = this branch on 0.9.91. Both on topologic_core 8.0.4,
ifcopenshell 0.9.0, `INGEST_TGRAPH_CACHE=0` unless stated.

| Gate | Expected | 0.9.80 | 0.9.91 |
|---|---|---|---|
| Image build + kernel smoke (`ifcpipeline-topologicpy-worker:eval-0991`) | OK | OK | OK: TopologicCoreBackend, OCC not importable |
| ingest_bench, 22 cases, fingerprints | identical | baseline | 19/22 identical. The 3 SpaceInteractions cases have identical `rel_sha256`; `rel_evidence_sha256` and `summary.engine.topologicpy` differ (the embedded version) |
| SpaceInteractions E1-640 × A1, version masked | identical | 397 rels, `0ab2afdd9e03` | 397 rels, `0ab2afdd9e03` |
| `rooms_indexed` on A1 0003 | 243 | 243 | 243 |
| roomstamp cells on A1 (tol 0.01) | 237 mesh + 4 hull, `aae5349af340`, 53,316.696 m³ | not re-run (the recorded 0.9.80 baseline) | 237 + 4, `aae5349af340`, 53,316.696 m³ |
| KG TTL on A1, both `include_bot` values | identical counts | 93,086 triples, 15 prefixes, 0 corrupted literals | identical |
| TGraph disk cache, 9 TGraph cases | warm = cold = cache off | | identical. `TGraph.ToPython`/`FromPython` gained originator fields in 0.9.91; the round trip is unaffected |
| pytest `tests/` | no new failures | 251 passed | 254 passed (3 new tests) |

Timings were within noise (SpaceInteractions A1arch × A1: 313 s → 327 s on a busy host).

### Commands

`$S` is a scratch dir with `v80` and `v91` (uv venvs: the topologicpy pin, topologic_core
8.0.4, ifcopenshell 0.9.0, python-igraph, rdflib). `$OLD` is a checkout of `origin/main`.
`matrix_local.json` is `ingest_bench/matrix.json` with host paths.

```bash
docker build -f topologicpy-worker/Dockerfile -t ifcpipeline-topologicpy-worker:eval-0991 .   # runs kernel_smoke.py
export TOPOLOGICPY_CORE_BACKEND=topologic_core INGEST_TGRAPH_CACHE=0
cd $OLD/topologicpy-worker && PYTHONPATH=$OLD/topologicpy-worker:$OLD $S/v80/bin/python ingest_bench/bench.py --matrix matrix_local.json --out bench_080.json
cd topologicpy-worker && PYTHONPATH=$PWD:$PWD/.. $S/v91/bin/python ingest_bench/bench.py --matrix matrix_local.json --out bench_091.json
PYTHONPATH=.:topologicpy-worker $S/v91/bin/python topologicpy-worker/ingest_bench/upgrade_gates.py shared/uploads
$S/v91/bin/python -m pytest tests -q
```

## Deploy

1. Run `make rebuild-ifc SVC=topologicpy-worker`.
2. Check the container: `docker exec ifcpipeline-topologicpy-worker-1 python /app/kernel_smoke.py`
   prints `OK`, `topologicpy 0.9.91`, `TopologicCoreBackend`.
3. Run one A1 SpaceInteractions job and check `rooms_indexed=243`.
4. Run `make verify`.
5. For w1: the image goes out through `make remote-deploy`. Re-add
   `IFCPIPELINE_PULL_POLICY=never` to w1's `.env.remote` afterwards (see `apps/CLAUDE.md`).

The TGraph cache is keyed by version: expect one cold `ByIFCFile` per IFC file after the
deploy. **Rollback:** pin 0.9.80 again; no cache cleanup needed.
