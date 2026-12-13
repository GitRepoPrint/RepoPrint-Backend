"""Roda a chave mestra do histórico (ver app/services/history/rotation.py).

    1. acrescentar a chave nova a HISTORY_MASTER_KEYS (mantendo a antiga) e pôr o id da nova em HISTORY_ACTIVE_KEY_ID
    2. python -m scripts.rotate_history_key --check     (só verifica, não altera nada)
    3. python -m scripts.rotate_history_key
    4. sem falhas: retirar a chave antiga de HISTORY_MASTER_KEYS
"""

import asyncio
import sys

from app.config import settings
from app.routers.history import optional_history_store
from app.services.history.crypto import HistoryNotConfigured, Keyring
from app.services.history.rotation import rotate_history_keys


async def main(dry_run: bool) -> int:
    try:
        keyring= Keyring.from_settings(settings)
    except HistoryNotConfigured as error:
        print(error)
        return 2
    store= await optional_history_store()
    if store is None:
        print("MONGO_URL não está definido")
        return 2
    report= await rotate_history_keys(store, keyring, dry_run=dry_run)
    verb= "verificados (nada alterado)" if dry_run else "verificados"
    print(f"{report.total} registos {verb}: {report.rewrapped} {'a passar' if dry_run else 'passados'} para a chave {keyring.active_id!r}, "
          f"{report.current} já estavam nela, {report.failed} falharam")
    if report.failed:
        print("Há registos que as chaves configuradas não abrem: não retires nenhuma chave antiga")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main("--check" in sys.argv)))
