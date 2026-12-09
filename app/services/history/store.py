"""Onde ficam os registos do histórico.

Regras que valem para as duas implementações (os testes em tests/test_history_store.py correm as duas):
- todas as leituras e escritas levam o `user_id` do dono: não há nenhuma forma de ler ou apagar sem ele;
- os identificadores têm de ser `str`: um dict como {"$ne": null} nunca chega a ser um operador do MongoDB;
- a listagem não devolve o conteúdo cifrado (`crypto`), por isso listar nunca obriga a decifrar nada.
"""


from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Protocol

from pymongo import ASCENDING, DESCENDING
from pymongo.asynchronous.collection import AsyncCollection

from app.services.history.crypto import Sealed

COLLECTION= "analysis_snapshots"


@dataclass
class SnapshotRecord:
    id: str
    user_id: str
    repository_id: str
    kind: str
    schema_version: int
    created_at: datetime
    expires_at: datetime
    commit_sha: str | None
    branch: str | None
    summary: dict
    crypto: Sealed | None
    payload_bytes: int


def _text(*values: Any) -> None:
    for value in values:
        if not isinstance(value, str):
            raise TypeError("Os identificadores do histórico têm de ser texto")


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _record(document: dict) -> SnapshotRecord:
    values= {field.name: document.get(field.name) for field in fields(SnapshotRecord) if field.name != "id"}
    values["created_at"]= _aware(values["created_at"])
    values["expires_at"]= _aware(values["expires_at"])
    return SnapshotRecord(id=document["_id"], **values)


class SnapshotStore(Protocol):
    async def insert(self, record: SnapshotRecord) -> None: ...
    async def get(self, user_id: str, repository_id: str, snapshot_id: str) -> SnapshotRecord | None: ...
    async def list(self, user_id: str, repository_id: str, kind: str | None= None) -> list[SnapshotRecord]: ...
    async def count(self, user_id: str, repository_id: str) -> int: ...
    async def delete(self, user_id: str, repository_id: str, snapshot_id: str) -> bool: ...
    async def delete_for_repository(self, user_id: str, repository_id: str) -> int: ...
    async def delete_for_user(self, user_id: str) -> int: ...
    async def export_for_user(self, user_id: str) -> list[dict]: ...
    # Manutenção (rodar a chave mestra): a única operação que percorre os registos de todos os utilizadores. Só o script de rotação a usa
    def maintenance_iter_crypto(self) -> AsyncIterator[SnapshotRecord]: ...
    async def maintenance_update_crypto(self, snapshot_id: str, expected: Sealed, new: Sealed) -> bool: ...


# A rotação só muda a forma como a chave de dados está embrulhada; o conteúdo cifrado nunca é lido nem reescrito
WRAPPING= ("key_id", "wrapped_key", "wrap_nonce")


def _exported(record: SnapshotRecord) -> dict:
    return {
        "id": record.id, "repository_id": record.repository_id, "kind": record.kind, "schema_version": record.schema_version,
        "created_at": record.created_at, "expires_at": record.expires_at, "commit_sha": record.commit_sha, "branch": record.branch,
        "summary": record.summary,
    }


class InMemorySnapshotStore:
    def __init__(self):
        self._records: dict[str, SnapshotRecord]= {}

    async def insert(self, record: SnapshotRecord) -> None:
        self._records[record.id]= record

    async def get(self, user_id, repository_id, snapshot_id):
        _text(user_id, repository_id, snapshot_id)
        record= self._records.get(snapshot_id)
        return record if record and record.user_id== user_id and record.repository_id== repository_id else None

    async def list(self, user_id, repository_id, kind=None):
        _text(user_id, repository_id)
        if kind is not None:
            _text(kind)
        found= [r for r in self._records.values() if r.user_id== user_id and r.repository_id== repository_id and (kind is None or r.kind== kind)]
        found.sort(key=lambda r: r.created_at, reverse=True)
        return [SnapshotRecord(**{**r.__dict__, "crypto": None}) for r in found]

    async def count(self, user_id, repository_id):
        _text(user_id, repository_id)
        return sum(1 for r in self._records.values() if r.user_id== user_id and r.repository_id== repository_id)

    async def delete(self, user_id, repository_id, snapshot_id):
        _text(user_id, repository_id, snapshot_id)
        if await self.get(user_id, repository_id, snapshot_id) is None:
            return False
        del self._records[snapshot_id]
        return True

    async def delete_for_repository(self, user_id, repository_id):
        _text(user_id, repository_id)
        doomed= [r.id for r in self._records.values() if r.user_id== user_id and r.repository_id== repository_id]
        for snapshot_id in doomed:
            del self._records[snapshot_id]
        return len(doomed)

    async def delete_for_user(self, user_id):
        _text(user_id)
        doomed= [r.id for r in self._records.values() if r.user_id== user_id]
        for snapshot_id in doomed:
            del self._records[snapshot_id]
        return len(doomed)

    async def export_for_user(self, user_id):
        _text(user_id)
        return [_exported(r) for r in sorted(self._records.values(), key=lambda r: r.created_at) if r.user_id== user_id]

    async def maintenance_iter_crypto(self):
        for record in list(self._records.values()):
            yield record

    async def maintenance_update_crypto(self, snapshot_id, expected, new):
        record= self._records.get(snapshot_id)
        if record is None or any(record.crypto[field] != expected[field] for field in WRAPPING):
            return False
        record.crypto= {**record.crypto, **{field: new[field] for field in WRAPPING}}
        return True


class MongoSnapshotStore:
    def __init__(self, collection: AsyncCollection):
        self._collection= collection

    async def ensure_indexes(self) -> None:
        await self._collection.create_index([("user_id", ASCENDING), ("repository_id", ASCENDING), ("created_at", DESCENDING)])
        # o MongoDB apaga sozinho os registos cuja data de expiração já passou
        await self._collection.create_index([("expires_at", ASCENDING)], expireAfterSeconds=0)

    async def insert(self, record: SnapshotRecord) -> None:
        _text(record.id, record.user_id, record.repository_id, record.kind)
        document= {field.name: getattr(record, field.name) for field in fields(SnapshotRecord) if field.name != "id"}
        await self._collection.insert_one({"_id": record.id, **document})

    async def get(self, user_id, repository_id, snapshot_id):
        _text(user_id, repository_id, snapshot_id)
        document= await self._collection.find_one({"_id": snapshot_id, "user_id": user_id, "repository_id": repository_id})
        return _record(document) if document else None

    async def list(self, user_id, repository_id, kind=None):
        _text(user_id, repository_id)
        query: dict= {"user_id": user_id, "repository_id": repository_id}
        if kind is not None:
            _text(kind)
            query["kind"]= kind
        cursor= self._collection.find(query, projection={"crypto": 0}).sort("created_at", DESCENDING)
        return [_record(document) async for document in cursor]

    async def count(self, user_id, repository_id):
        _text(user_id, repository_id)
        return await self._collection.count_documents({"user_id": user_id, "repository_id": repository_id})

    async def delete(self, user_id, repository_id, snapshot_id):
        _text(user_id, repository_id, snapshot_id)
        result= await self._collection.delete_one({"_id": snapshot_id, "user_id": user_id, "repository_id": repository_id})
        return result.deleted_count== 1

    async def delete_for_repository(self, user_id, repository_id):
        _text(user_id, repository_id)
        return (await self._collection.delete_many({"user_id": user_id, "repository_id": repository_id})).deleted_count

    async def delete_for_user(self, user_id):
        _text(user_id)
        return (await self._collection.delete_many({"user_id": user_id})).deleted_count

    async def export_for_user(self, user_id):
        _text(user_id)
        cursor= self._collection.find({"user_id": user_id}, projection={"crypto": 0}).sort("created_at", ASCENDING)
        return [_exported(_record(document)) async for document in cursor]

    async def maintenance_iter_crypto(self):
        cursor= self._collection.find({}, projection={"crypto.ciphertext": 0, "summary": 0})
        async for document in cursor:
            yield _record(document)

    async def maintenance_update_crypto(self, snapshot_id, expected, new):
        # só se o registo continua como se leu: se entretanto mudou, não se mexe (a rotação repete-se sem problema)
        guard= {f"crypto.{field}": expected[field] for field in WRAPPING}
        result= await self._collection.update_one({"_id": snapshot_id, **guard}, {"$set": {f"crypto.{field}": new[field] for field in WRAPPING}})
        return result.modified_count== 1
