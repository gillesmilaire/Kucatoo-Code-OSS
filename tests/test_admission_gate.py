"""
Verification-gated admission (Argus-paper feature) — contract tests.

Covers the candidate -> check -> commit -> reuse lifecycle for memory and
skills:

- Memory: candidates are written but invisible to recall()/facade
  retrieve() and to ``GET /api/memory`` (unless ``include_candidates=1``),
  visible in ``GET /api/memory/candidates``, and become retrievable after
  ``POST /api/memory/commit``.
- Skills: candidates are registered but excluded from
  get/search/list_skills/execute until committed; the admission field
  round-trips through the YAML persistence and legacy YAMLs without the
  field load as committed.
- Backward compatibility: default remember()/register() behavior is
  unchanged (committed).

Everything is offline and uses throwaway tmp paths, following the fixture
patterns of test_phase4.py / test_phase6.py / test_skill_examples_api.py.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys

import pytest
from flask import Flask

# Make the project root importable (same pattern as test_workspaces.py).
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from model_harness.memory import (
    ADMISSION_CANDIDATE,
    ADMISSION_COMMITTED,
    LTMStore,
    MemoryItem,
    MemoryManager,
    MemorySystems,
    MTMStore,
    STMStore,
)
from model_harness.skills.dtos import SkillDefinition, SkillNotFoundError, SkillType
from model_harness.skills.registry import SkillRegistry
from model_harness.skills.system import SkillLibrary
from model_harness.web import routes as web_routes
from model_harness.web.routes import register_routes


# ------------------------------------------------------------------ #
# Fixtures (mirroring test_phase4.py patterns)
# ------------------------------------------------------------------ #

@pytest.fixture
def stm() -> STMStore:
    return STMStore(max_items=100, max_tokens=10000)


@pytest.fixture
def mtm(tmp_path):
    return MTMStore(db_path=str(tmp_path / "mtm.db"), embedding_provider=None)


@pytest.fixture
def ltm(tmp_path):
    return LTMStore(storage_path=str(tmp_path / "ltm"), harness=None)


@pytest.fixture
def manager(stm, mtm, ltm) -> MemoryManager:
    return MemoryManager(stm=stm, mtm=mtm, ltm=ltm)


@pytest.fixture
def memory_systems(manager) -> MemorySystems:
    return MemorySystems(manager=manager)


@pytest.fixture
def registry(tmp_path) -> SkillRegistry:
    return SkillRegistry(storage_path=str(tmp_path / "skills"))


class _FakeHarness:
    """Just enough harness for the memory/skills routes."""

    def __init__(self, memory_systems=None, skill_library=None):
        self.memory_systems = memory_systems
        self.skill_library = skill_library


@pytest.fixture
def client(monkeypatch, memory_systems, registry):
    """Flask test client wired to the real memory/skills subsystems."""
    skill_lib = SkillLibrary(
        storage_path=str(registry.storage_path),
        load_builtins=False,
    )
    # Reuse the fixture registry so tests can pre-register candidates.
    skill_lib.registry = registry
    skill_lib.executor.registry = registry
    harness = _FakeHarness(memory_systems=memory_systems, skill_library=skill_lib)
    monkeypatch.setattr(web_routes, "get_harness", lambda: harness)

    app = Flask("test_admission_gate")
    app.secret_key = "test"
    register_routes(app)
    return app.test_client()


# ================================================================== #
# Memory — manager-level lifecycle
# ================================================================== #

class TestMemoryAdmissionManager:
    async def test_default_remember_is_committed(self, manager):
        mem_id = await manager.remember("the sky is blue")
        results = await manager.recall("sky")
        assert any(r.id == mem_id for r in results)
        item = await manager.read(mem_id)
        assert item.admission == ADMISSION_COMMITTED

    async def test_candidate_invisible_to_recall(self, manager):
        mem_id = await manager.remember(
            "unverified claim about quokkas",
            admission=ADMISSION_CANDIDATE,
        )
        # Written to tiers but excluded from default recall
        assert await manager.read(mem_id) is not None
        results = await manager.recall("quokkas")
        assert all(r.id != mem_id for r in results)

        # Admin opt-in sees it
        results_admin = await manager.recall(
            "quokkas", include_candidates=True
        )
        assert any(r.id == mem_id for r in results_admin)

    async def test_candidate_excluded_from_context(self, manager, stm):
        await manager.remember(
            "candidate context fragment", admission=ADMISSION_CANDIDATE
        )
        context = await manager.summarize_context()
        assert "candidate context fragment" not in context

    async def test_commit_promotes_candidate(self, manager):
        mem_id = await manager.remember(
            "later verified fact", admission=ADMISSION_CANDIDATE
        )
        assert all(
            r.id != mem_id for r in await manager.recall("verified fact")
        )

        assert await manager.commit(mem_id) is True

        results = await manager.recall("verified fact")
        assert any(r.id == mem_id for r in results)
        item = await manager.read(mem_id)
        assert item.admission == ADMISSION_COMMITTED

    async def test_commit_unknown_id_returns_false(self, manager):
        assert await manager.commit("mem_does_not_exist") is False

    async def test_list_candidates(self, manager):
        committed_id = await manager.remember("a normal memory")
        cand_id = await manager.remember(
            "a shaky memory", admission=ADMISSION_CANDIDATE
        )
        candidates = await manager.list_candidates()
        cand_ids = {c.id for c in candidates}
        assert cand_id in cand_ids
        assert committed_id not in cand_ids

    async def test_candidate_persists_in_mtm(self, manager, tmp_path):
        """The admission field survives the SQLite round-trip."""
        mem_id = await manager.remember(
            "persisted candidate", admission=ADMISSION_CANDIDATE
        )
        # Fresh store over the same DB file
        mtm2 = MTMStore(
            db_path=str(tmp_path / "mtm.db"), embedding_provider=None
        )
        item = await mtm2.read(mem_id)
        assert item is not None
        assert item.admission == ADMISSION_CANDIDATE

    async def test_legacy_mtm_rows_deserialize_committed(self, tmp_path):
        """Rows in a pre-admission database (no column) load committed."""
        db = str(tmp_path / "legacy.db")
        conn = sqlite3.connect(db)
        conn.execute(
            """
            CREATE TABLE memories (
                id TEXT PRIMARY KEY, content TEXT NOT NULL,
                metadata TEXT DEFAULT '{}', timestamp TEXT NOT NULL,
                importance REAL DEFAULT 0.5, embedding TEXT,
                agent_id TEXT DEFAULT '', session_id TEXT DEFAULT '',
                user_id TEXT DEFAULT '', access_count INTEGER DEFAULT 0
            )
            """
        )
        conn.execute(
            "INSERT INTO memories (id, content, timestamp) VALUES (?, ?, ?)",
            ("legacy-1", "old committed memory", "2024-01-01T00:00:00"),
        )
        conn.commit()
        conn.close()

        store = MTMStore(db_path=db, embedding_provider=None)
        item = await store.read("legacy-1")
        assert item is not None
        assert item.admission == ADMISSION_COMMITTED

    async def test_legacy_ltm_json_deserializes_committed(self, tmp_path):
        """LTM JSON files without the admission field load committed."""
        ltm_dir = tmp_path / "ltm_legacy"
        ltm_dir.mkdir()
        (ltm_dir / "legacy-1.json").write_text(
            json.dumps(
                {
                    "id": "legacy-1",
                    "content": "old ltm memory",
                    "timestamp": "2024-01-01T00:00:00",
                    "importance": 0.5,
                }
            ),
            encoding="utf-8",
        )
        store = LTMStore(storage_path=str(ltm_dir), harness=None)
        item = await store.read("legacy-1")
        assert item is not None
        assert item.admission == ADMISSION_COMMITTED

    async def test_memory_item_dict_roundtrip(self):
        item = MemoryItem(content="x", admission=ADMISSION_CANDIDATE)
        assert MemoryItem.from_dict(item.to_dict()).admission == (
            ADMISSION_CANDIDATE
        )
        # Missing key -> committed
        d = item.to_dict()
        del d["admission"]
        assert MemoryItem.from_dict(d).admission == ADMISSION_COMMITTED


# ================================================================== #
# Memory — facade
# ================================================================== #

class TestMemoryAdmissionFacade:
    async def test_facade_store_candidate_hidden_then_committed(
        self, memory_systems
    ):
        mem_id = await memory_systems.store(
            "facade candidate fact", admission=ADMISSION_CANDIDATE
        )
        results = await memory_systems.retrieve("facade candidate")
        assert all(r.id != mem_id for r in results)

        assert await memory_systems.commit(mem_id) is True
        results = await memory_systems.retrieve("facade candidate")
        assert any(r.id == mem_id for r in results)

    async def test_facade_default_store_committed(self, memory_systems):
        mem_id = await memory_systems.store("facade normal fact")
        results = await memory_systems.retrieve("facade normal")
        assert any(r.id == mem_id for r in results)


# ================================================================== #
# Memory — HTTP routes
# ================================================================== #

class TestMemoryAdmissionRoutes:
    def test_candidate_hidden_from_list_visible_in_candidates(
        self, client, memory_systems
    ):
        async def _seed():
            return await memory_systems.store(
                "route-level candidate", admission=ADMISSION_CANDIDATE
            )

        from model_harness.web.runtime import run

        mem_id = run(_seed())

        # Default list: hidden
        data = client.get("/api/memory?query=candidate").get_json()
        assert all(i["id"] != mem_id for i in data["items"])

        # Admin param: visible, with admission field exposed
        data = client.get(
            "/api/memory?query=candidate&include_candidates=1"
        ).get_json()
        mine = [i for i in data["items"] if i["id"] == mem_id]
        assert mine and mine[0]["admission"] == ADMISSION_CANDIDATE

        # Candidates endpoint: visible
        data = client.get("/api/memory/candidates").get_json()
        assert any(i["id"] == mem_id for i in data["items"])

        # Commit: becomes normally retrievable
        resp = client.post("/api/memory/commit", json={"id": mem_id})
        assert resp.status_code == 200
        assert resp.get_json()["ok"] is True

        data = client.get("/api/memory?query=candidate").get_json()
        assert any(i["id"] == mem_id for i in data["items"])

        # No longer a candidate
        data = client.get("/api/memory/candidates").get_json()
        assert all(i["id"] != mem_id for i in data["items"])

    def test_commit_unknown_memory_404(self, client):
        resp = client.post("/api/memory/commit", json={"id": "mem_nope"})
        assert resp.status_code == 404

    def test_commit_missing_id_400(self, client):
        resp = client.post("/api/memory/commit", json={})
        assert resp.status_code == 400

    def test_user_remember_stays_committed(self, client):
        """Explicit user 'Remember' = authorized commit (no candidate)."""
        resp = client.post(
            "/api/memory/remember", json={"content": "user said remember me"}
        )
        assert resp.status_code == 200
        mem_id = resp.get_json()["id"]

        data = client.get("/api/memory?query=remember").get_json()
        assert any(i["id"] == mem_id for i in data["items"])

        data = client.get("/api/memory/candidates").get_json()
        assert all(i["id"] != mem_id for i in data["items"])


# ================================================================== #
# Skills — registry-level lifecycle
# ================================================================== #

def _skill(skill_id: str, version: str = "1.0.0") -> SkillDefinition:
    return SkillDefinition(
        id=skill_id,
        name=skill_id.replace("_", " ").title(),
        version=version,
        description=f"Test skill {skill_id}",
        skill_type=SkillType.TOOL,
        tool_name="some_tool",
    )


class TestSkillAdmissionRegistry:
    def test_default_register_is_committed(self, registry):
        registry.register(_skill("plain_skill"), persist=False)
        skill = registry.get("plain_skill")
        assert skill is not None
        assert skill.admission == ADMISSION_COMMITTED

    def test_candidate_excluded_from_lookup(self, registry):
        registry.register(
            _skill("mined_skill"), persist=False, admission=ADMISSION_CANDIDATE
        )
        assert registry.get("mined_skill") is None
        assert registry.search("mined") == []
        assert all(
            s.id != "mined_skill" for s in registry.list_skills()
        )
        # Explicit opt-in (admin views)
        assert (
            registry.get("mined_skill", include_candidates=True) is not None
        )
        assert any(
            s.id == "mined_skill"
            for s in registry.search("mined", include_candidates=True)
        )
        assert any(
            s.id == "mined_skill"
            for s in registry.list_skills(include_candidates=True)
        )
        assert any(
            s.id == "mined_skill" for s in registry.list_candidates()
        )

    def test_get_required_raises_for_candidate(self, registry):
        registry.register(
            _skill("gated_skill"), persist=False, admission=ADMISSION_CANDIDATE
        )
        with pytest.raises(SkillNotFoundError):
            registry.get_required("gated_skill")

    def test_commit_promotes_candidate(self, registry):
        registry.register(
            _skill("promotable"), persist=False, admission=ADMISSION_CANDIDATE
        )
        assert registry.get("promotable") is None

        assert registry.commit("promotable") is True

        skill = registry.get("promotable")
        assert skill is not None
        assert skill.admission == ADMISSION_COMMITTED
        assert registry.list_candidates() == []

    def test_commit_unknown_returns_false(self, registry):
        assert registry.commit("nope") is False

    def test_yaml_roundtrip_preserves_admission(self, registry):
        registry.register(
            _skill("yaml_candidate"),
            persist=True,
            admission=ADMISSION_CANDIDATE,
        )
        registry.register(_skill("yaml_committed"), persist=True)

        fresh = SkillRegistry(storage_path=str(registry.storage_path))
        assert fresh.load_catalog() == 2
        assert fresh.get("yaml_candidate") is None
        cand = fresh.get("yaml_candidate", include_candidates=True)
        assert cand is not None
        assert cand.admission == ADMISSION_CANDIDATE
        committed = fresh.get("yaml_committed")
        assert committed is not None
        assert committed.admission == ADMISSION_COMMITTED

    def test_legacy_yaml_loads_committed(self, registry, tmp_path):
        """YAML files written before the admission field load committed."""
        skill = _skill("legacy_skill")
        data = {"skill": skill.to_dict()}
        del data["skill"]["admission"]  # simulate pre-admission YAML
        import yaml

        (tmp_path / "skills" / "legacy_skill@v1.0.0.yaml").write_text(
            yaml.dump(data), encoding="utf-8"
        )

        fresh = SkillRegistry(storage_path=str(tmp_path / "skills"))
        assert fresh.load_catalog() == 1
        loaded = fresh.get("legacy_skill")
        assert loaded is not None
        assert loaded.admission == ADMISSION_COMMITTED

    def test_commit_repersist_yaml(self, registry, tmp_path):
        registry.register(
            _skill("repersist"), persist=True, admission=ADMISSION_CANDIDATE
        )
        assert registry.commit("repersist") is True

        fresh = SkillRegistry(storage_path=str(registry.storage_path))
        fresh.load_catalog()
        assert fresh.get("repersist") is not None

    async def test_candidate_excluded_from_execution(self, tmp_path):
        lib = SkillLibrary(
            storage_path=str(tmp_path / "skills_exec"), load_builtins=False
        )
        lib.register_skill(
            _skill("exec_candidate"), admission=ADMISSION_CANDIDATE
        )
        with pytest.raises(SkillNotFoundError):
            await lib.execute_skill("exec_candidate", {})


# ================================================================== #
# Skills — HTTP route
# ================================================================== #

class TestSkillAdmissionRoutes:
    def test_commit_route_promotes_candidate(self, client, registry):
        registry.register(
            _skill("route_candidate"),
            persist=False,
            admission=ADMISSION_CANDIDATE,
        )
        assert registry.get("route_candidate") is None

        resp = client.post(
            "/api/skills/commit", json={"skill_id": "route_candidate"}
        )
        assert resp.status_code == 200
        assert resp.get_json()["ok"] is True
        assert registry.get("route_candidate") is not None

    def test_commit_route_unknown_skill_404(self, client):
        resp = client.post("/api/skills/commit", json={"skill_id": "nope"})
        assert resp.status_code == 404

    def test_commit_route_missing_id_400(self, client):
        resp = client.post("/api/skills/commit", json={})
        assert resp.status_code == 400
