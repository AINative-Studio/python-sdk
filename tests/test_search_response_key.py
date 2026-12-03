"""Search methods must read the key the API actually returns — Refs #6.

`vectors.search()` and `memory.search()` both ended with::

    return response.get("results", [])

Neither endpoint returns a ``results`` key, so both methods returned ``[]`` on
every call — no exception, no warning. Writes succeeded, reads came back empty,
and nothing in the SDK surfaced a problem.

The envelopes, from the live OpenAPI schema (authoritative for response shape):

    POST .../database/vectors/search
      -> app__zerodb__schemas__database__VectorSearchResult
         properties: vectors, total_count, search_time_ms

    POST .../database/memory/search
      -> app__zerodb__schemas__database__MemorySearchResult
         properties: memories, total_count, search_time_ms

So the correct keys are ``vectors`` and ``memories`` respectively. Note the two
differ from each other, which is why a single shared constant would be wrong.

What makes this worth a dedicated guard: the defect was *inconsistent inside
the same files*. ``vectors.py:146`` already read ``vectors`` correctly and
``memory.py:274`` already read ``memories`` correctly — only the two ``search``
methods read ``results``. A reader skimming either file would see the correct
pattern nearby and assume the whole file was fine.

This shipped to PyPI as ``ainative-python==3.1.2``; the defect was confirmed
present in the published wheel, not only in the repo.

These tests drive the real methods with a stubbed transport that returns the
documented envelope, so they fail if the key is wrong rather than merely
checking source text.

The fix keeps ``results`` as a trailing fallback, so that a caller pointed at a
different search surface still works. That means "returns rows" alone does not
prove the fix — a stub returning ``results`` would satisfy it either way. The
discriminating assertion is the ordering one: with BOTH keys present, the
correct key's row must be the one returned.
"""
from __future__ import annotations

import pytest

from ainative.zerodb.memory import MemoryClient
from ainative.zerodb.vectors import VectorsClient


class StubClient:
    """Minimal transport double that records the path and returns a fixed body."""

    def __init__(self, body):
        self._body = body
        self.last_path = None
        self.last_data = None

    def post(self, path, data=None, **kwargs):
        self.last_path = path
        self.last_data = data
        return self._body

    # Some SDK paths call these; present so construction never fails.
    def get(self, path, **kwargs):
        self.last_path = path
        return self._body

    def delete(self, path, **kwargs):
        self.last_path = path
        return self._body


PROJECT = "11111111-2222-4333-8444-555555555555"

# A marker string, so a passing assertion cannot be satisfied by an empty or
# default-constructed row.
MARKER = "marker-7f3a-unique"


class TestVectorSearchReadsVectorsKey:
    def test_returns_rows_from_the_vectors_key(self):
        client = StubClient(
            {
                "vectors": [{"id": "v1", "document": MARKER, "score": 0.91}],
                "total_count": 1,
                "search_time_ms": 12.3,
            }
        )
        result = VectorsClient(client).search(PROJECT, vector=[0.1, 0.2, 0.3])

        assert len(result) == 1, (
            "vectors.search() dropped the rows — it is reading a key the "
            "endpoint does not return (the bug was response.get('results'))"
        )
        assert result[0]["document"] == MARKER

    def test_vectors_wins_when_both_keys_are_present(self):
        # The discriminating check. The fallback means a 'results' envelope is
        # still accepted, so simply returning rows does not prove the fix. What
        # proves it is that 'vectors' is read FIRST: with both keys present,
        # the vectors row must be the one returned.
        client = StubClient(
            {
                "vectors": [{"id": "right", "document": MARKER}],
                "results": [{"id": "wrong", "document": "should-not-surface"}],
            }
        )
        result = VectorsClient(client).search(PROJECT, vector=[0.1])
        assert len(result) == 1
        assert result[0]["id"] == "right", (
            "'results' was read before 'vectors' — the live endpoint has no "
            "'results' key, so that ordering is the bug"
        )

    def test_empty_envelope_stays_empty(self):
        client = StubClient({"vectors": [], "total_count": 0})
        assert VectorsClient(client).search(PROJECT, vector=[0.1]) == []

    def test_missing_key_does_not_raise(self):
        client = StubClient({"total_count": 0})
        assert VectorsClient(client).search(PROJECT, vector=[0.1]) == []

    def test_hits_the_database_vectors_search_path(self):
        # Guards the path alongside the key: reading the right key off the
        # wrong endpoint is still an empty result.
        client = StubClient({"vectors": []})
        VectorsClient(client).search(PROJECT, vector=[0.1])
        assert client.last_path.endswith(f"/{PROJECT}/database/vectors/search")


class TestMemorySearchReadsMemoriesKey:
    def test_returns_rows_from_the_memories_key(self):
        client = StubClient(
            {
                "memories": [{"id": "m1", "content": MARKER}],
                "total_count": 1,
                "search_time_ms": 8.1,
            }
        )
        result = MemoryClient(client).search(PROJECT, query="anything")

        assert len(result) == 1, (
            "memory.search() dropped the rows — it is reading a key the "
            "endpoint does not return (the bug was response.get('results'))"
        )
        assert result[0]["content"] == MARKER

    def test_memories_wins_when_both_keys_are_present(self):
        client = StubClient(
            {
                "memories": [{"id": "right", "content": MARKER}],
                "results": [{"id": "wrong", "content": "should-not-surface"}],
            }
        )
        result = MemoryClient(client).search(PROJECT, query="anything")
        assert len(result) == 1
        assert result[0]["id"] == "right", (
            "'results' was read before 'memories' — the live endpoint has no "
            "'results' key, so that ordering is the bug"
        )

    def test_empty_envelope_stays_empty(self):
        client = StubClient({"memories": [], "total_count": 0})
        assert MemoryClient(client).search(PROJECT, query="anything") == []

    def test_missing_key_does_not_raise(self):
        client = StubClient({"total_count": 0})
        assert MemoryClient(client).search(PROJECT, query="anything") == []

    def test_hits_the_database_memory_search_path(self):
        client = StubClient({"memories": []})
        MemoryClient(client).search(PROJECT, query="anything")
        assert client.last_path.endswith(f"/{PROJECT}/database/memory/search")


class TestTheTwoEndpointsUseDifferentKeys:
    """The keys are not interchangeable, so no shared constant is correct."""

    @pytest.mark.parametrize(
        "cls, envelope, query_kwargs",
        [
            (VectorsClient, {"vectors": [{"id": "x", "document": MARKER}]}, {"vector": [0.1]}),
            (MemoryClient, {"memories": [{"id": "x", "content": MARKER}]}, {"query": "q"}),
        ],
    )
    def test_each_reads_its_own_key(self, cls, envelope, query_kwargs):
        client = StubClient(envelope)
        assert len(cls(client).search(PROJECT, **query_kwargs)) == 1
