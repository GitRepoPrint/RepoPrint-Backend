"""Criar, listar, abrir e apagar registos do histórico. Só aqui se cifra e se decifra.

Os resultados chegam já feitos (o servidor é que os produz: o cliente nunca manda conteúdo para guardar). Listar usa só o resumo em claro,
por isso nunca decifra; decifrar só acontece em `open`, quando o dono abre um registo.
"""

import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Callable

from app.services.history import codec
from app.services.history.crypto import Keyring, aad_for
from app.services.history.kinds import spec_for
from app.services.history.store import SnapshotRecord, SnapshotStore


class LimitReached(Exception):
    pass


@dataclass
class Opened:
    record: SnapshotRecord
    payload: dict


class HistoryService:
    def __init__(
        self,
        store: SnapshotStore,
        keyring: Keyring,
        *,
        retention_days: int,
        max_per_repo: int,
        max_payload_bytes: int,
        clock: Callable[[], datetime]= lambda: datetime.now(timezone.utc),
    ):
        self._store= store
        self._keyring= keyring
        self._retention= timedelta(days=retention_days)
        self._max_per_repo= max_per_repo
        self._max_payload_bytes= max_payload_bytes
        self._clock= clock

    async def has_room(self, user_id: str, repository_id: str, new: int) -> bool:
        return await self._store.count(user_id, repository_id) + new <= self._max_per_repo

    async def create(self, user_id: str, repository_id: str, payloads: dict[str, dict]) -> list[SnapshotRecord]:
        specs= {kind: spec_for(kind) for kind in payloads}
        if not await self.has_room(user_id, repository_id, len(payloads)):
            raise LimitReached("Limite de registos atingido para este repositório")
        now= self._clock()
        records: list[SnapshotRecord]= []
        # Primeiro prepara-se tudo (arrumar, comprimir, cifrar) e só depois se guarda: se um conteúdo for grande demais não fica metade gravada
        for kind, payload in payloads.items():
            spec= specs[kind]
            document= spec.normalize(payload)
            packed= codec.encode(document, self._max_payload_bytes)
            snapshot_id= str(uuid.uuid4())
            sealed= self._keyring.seal(packed, aad_for(snapshot_id, user_id, kind, spec.schema_version))
            records.append(SnapshotRecord(
                id=snapshot_id, user_id=user_id, repository_id=repository_id, kind=kind, schema_version=spec.schema_version,
                created_at=now, expires_at=now + self._retention, commit_sha=spec.commit_sha(document), branch=spec.branch(document),
                summary=spec.summarize(document), crypto=sealed, payload_bytes=len(packed),
            ))
        for record in records:
            await self._store.insert(record)
        return [replace(record, crypto=None) for record in records]

    async def list(self, user_id: str, repository_id: str, kind: str | None= None) -> list[SnapshotRecord]:
        return await self._store.list(user_id, repository_id, kind)

    async def open(self, user_id: str, repository_id: str, snapshot_id: str) -> Opened | None:
        record= await self._store.get(user_id, repository_id, snapshot_id)
        if record is None:
            return None
        packed= self._keyring.open(record.crypto, aad_for(record.id, record.user_id, record.kind, record.schema_version))
        return Opened(replace(record, crypto=None), codec.decode(packed, self._max_payload_bytes))

    async def delete(self, user_id: str, repository_id: str, snapshot_id: str) -> bool:
        return await self._store.delete(user_id, repository_id, snapshot_id)
