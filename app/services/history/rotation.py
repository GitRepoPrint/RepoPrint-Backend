"""Rodar a chave mestra do histórico.

Quem roda a chave acrescenta a nova a HISTORY_MASTER_KEYS (ficando as duas), põe a nova em HISTORY_ACTIVE_KEY_ID e corre
`scripts/rotate_history_key.py`. Cada registo só tem de passar a chave de dados da chave antiga para a nova: o conteúdo cifrado não é
lido nem reescrito (e por isso nada é decifrado). Cada registo é uma escrita única e o processo repete-se sem problema. Quando o relatório
não tem falhas, a chave antiga já pode sair de HISTORY_MASTER_KEYS.
"""

from dataclasses import dataclass

from app.services.history.crypto import HistoryCryptoError, Keyring, aad_for
from app.services.history.store import SnapshotStore


@dataclass
class RotationReport:
    """Só contagens: nunca identifica registos, utilizadores nem chaves."""

    total: int= 0
    rewrapped: int= 0
    current: int= 0
    failed: int= 0


async def rotate_history_keys(store: SnapshotStore, keyring: Keyring, *, dry_run: bool= False) -> RotationReport:
    report= RotationReport()
    async for record in store.maintenance_iter_crypto():
        report.total+= 1
        aad= aad_for(record.id, record.user_id, record.kind, record.schema_version)
        try:
            if record.crypto["key_id"]== keyring.active_id:
                if dry_run:
                    keyring.verify(record.crypto, aad)
                report.current+= 1
                continue
            rewrapped= keyring.rewrap(record.crypto, aad)
        except HistoryCryptoError:
            report.failed+= 1
            continue
        if not dry_run and not await store.maintenance_update_crypto(record.id, record.crypto, rewrapped):
            report.failed+= 1  # mudou entretanto: volta-se a correr
            continue
        report.rewrapped+= 1
    return report
