from app.services.history.store import WRAPPING, SnapshotRecord, _exported, _text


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
