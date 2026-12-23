"""Guardar, listar, abrir e apagar o histórico. Só aqui se cifra e se decifra.

Um registo é uma análise inteira (o diagrama e as estatísticas do Git, quando as há). Listar usa só o resumo em claro, por isso nunca
decifra; decifrar só acontece em `open`, quando o dono abre um registo.
"""

import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Callable

from app.services.history import codec
from app.services.history.crypto import HistoryCryptoError, Keyring, aad_for
from app.services.history.kinds import KIND, PARTS, SCHEMA_VERSION, InvalidPart, WrongRepository
from app.services.history.store import SnapshotRecord, SnapshotStore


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
        min_interval: timedelta= timedelta(hours=1),
        clock: Callable[[], datetime]= lambda: datetime.now(timezone.utc),
    ):
        self._store= store
        self._keyring= keyring
        self._retention= timedelta(days=retention_days)
        self._max_per_repo= max_per_repo
        self._max_payload_bytes= max_payload_bytes
        self._min_interval= min_interval
        self._clock= clock

    async def _covers(self, user_id: str, repository_id: str, commit_sha: str | None, parts: set[str], now: datetime) -> SnapshotRecord | None:
        """O registo recente do mesmo commit que já tem tudo o que se quer guardar (então não se guarda outra vez)."""
        if not commit_sha or self._min_interval <= timedelta(0):
            return None
        for record in await self.list(user_id, repository_id):
            if now - record.created_at >= self._min_interval:
                break  # vêm do mais recente para o mais antigo
            if record.commit_sha== commit_sha and parts <= set(record.summary.get("parts", [])):
                return record
        return None

    async def _make_room(self, user_id: str, repository_id: str) -> None:
        """Cheio, sai o mais antigo: um histórico automático que deixasse de guardar ao chegar ao limite falharia sem ninguém ver."""
        existing= await self._store.list(user_id, repository_id)
        for old in existing[self._max_per_repo - 1:] if self._max_per_repo > 0 else existing:
            await self._store.delete(user_id, repository_id, old.id)

    async def record(self, user_id: str, repository_id: str, repository_name: str, payloads: dict[str, dict]) -> tuple[SnapshotRecord, bool]:
        """Guarda a análise; devolve o registo e se foi criado (falso: já havia um recente, do mesmo commit, que tem tudo isto)."""
        if not payloads or any(name not in PARTS for name in payloads):
            raise InvalidPart("Nada para guardar, ou uma parte desconhecida")
        # Primeiro prepara-se tudo (validar, comprimir, cifrar) e só depois se guarda: se uma parte falhar não fica metade gravada
        names= [name for name in PARTS if name in payloads]
        documents= {name: PARTS[name].normalize(payloads[name]) for name in names}
        wanted= repository_name.lower()
        if any(PARTS[name].repository(documents[name]).lower() != wanted for name in names):
            raise WrongRepository("A análise é de outro repositório")

        commit_sha= next((sha for name in reversed(names) if (sha := PARTS[name].commit_sha(documents[name]))), None)
        branch= next((value for name in names if (value := PARTS[name].branch(documents[name]))), None)
        now= self._clock()
        recent= await self._covers(user_id, repository_id, commit_sha, set(names), now)
        if recent is not None:
            return recent, False

        packed= codec.encode(documents, self._max_payload_bytes)
        snapshot_id= str(uuid.uuid4())
        record= SnapshotRecord(
            id=snapshot_id, user_id=user_id, repository_id=repository_id, kind=KIND, schema_version=SCHEMA_VERSION,
            created_at=now, expires_at=now + self._retention, commit_sha=commit_sha, branch=branch,
            summary={"parts": names, **{name: PARTS[name].summarize(documents[name]) for name in names}},
            crypto=self._keyring.seal(packed, aad_for(snapshot_id, user_id, KIND, SCHEMA_VERSION)), payload_bytes=len(packed),
        )
        await self._make_room(user_id, repository_id)
        await self._store.insert(record)
        return replace(record, crypto=None), True

    async def copy(self, source: tuple[str, str], target: tuple[str, str], copied: list[tuple[str, str, str]]) -> None:
        """Copia o histórico para outro utilizador, cifrado de novo para ele. Junta a `copied` o que criou."""
        existing= await self._store.list(*target)
        moments= {(record.commit_sha, record.created_at) for record in existing}
        missing= [record for record in await self._store.list(*source) if (record.commit_sha, record.created_at) not in moments]
        for listed in missing[:max(self._max_per_repo - len(existing), 0)]:
            record= await self._store.get(*source, listed.id)
            if record is None:
                continue
            try:
                packed= self._keyring.open(record.crypto, aad_for(record.id, record.user_id, record.kind, record.schema_version))
            except HistoryCryptoError:
                continue
            user_id, repository_id= target
            snapshot_id= str(uuid.uuid4())
            sealed= self._keyring.seal(packed, aad_for(snapshot_id, user_id, record.kind, record.schema_version))
            await self._store.insert(replace(record, id=snapshot_id, user_id=user_id, repository_id=repository_id, crypto=sealed))
            copied.append((user_id, repository_id, snapshot_id))

    async def list(self, user_id: str, repository_id: str) -> list[SnapshotRecord]:
        # Só o formato de agora: os de antes (outro tipo ou outra versão do conteúdo) não se sabem mostrar
        return [record for record in await self._store.list(user_id, repository_id, KIND) if record.schema_version== SCHEMA_VERSION]

    async def open(self, user_id: str, repository_id: str, snapshot_id: str) -> Opened | None:
        record= await self._store.get(user_id, repository_id, snapshot_id)
        if record is None or record.kind != KIND or record.schema_version != SCHEMA_VERSION:
            return None
        packed= self._keyring.open(record.crypto, aad_for(record.id, record.user_id, record.kind, record.schema_version))
        return Opened(replace(record, crypto=None), codec.decode(packed, self._max_payload_bytes))

    async def delete(self, user_id: str, repository_id: str, snapshot_id: str) -> bool:
        return await self._store.delete(user_id, repository_id, snapshot_id)
