"""Cifra dos registos do histórico: cifra de envelope.

Cada registo tem uma chave de dados própria (32 bytes aleatórios) que cifra o conteúdo com AES-256-GCM. Essa chave é, por sua vez,
cifrada ("embrulhada") com a chave mestra ativa, que vem do ambiente e nunca vai para a base de dados. Assim:

- uma cópia da base de dados (ou do mongodump) só tem texto cifrado;
- rodar a chave mestra é só voltar a embrulhar as chaves de dados (`rewrap`), sem tocar nos conteúdos;
- o AAD (registo, utilizador, tipo e versão) liga o texto cifrado ao seu registo: copiá-lo para outro registo ou outro utilizador falha.
"""

import base64
import binascii
import os
from typing import TypedDict

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.config import Settings

KEY_BYTES= 32
NONCE_BYTES= 12
OPEN_FAILED= "Não foi possível abrir o registo"


class HistoryNotConfigured(Exception):
    """O histórico não tem a configuração (ou as chaves) de que precisa: os pedidos falham em vez de guardar sem cifra."""


class HistoryCryptoError(Exception):
    """Não se conseguiu abrir um registo: chave errada, conteúdo alterado ou registo trocado. A mensagem nunca leva chaves nem dados."""


class Sealed(TypedDict):
    key_id: str
    wrapped_key: bytes
    wrap_nonce: bytes
    nonce: bytes
    ciphertext: bytes


def aad_for(snapshot_id: str, user_id: str, kind: str, schema_version: int) -> bytes:
    """O contexto que o texto cifrado tem de repetir ao abrir. Cada campo leva o seu tamanho à frente, por isso dois contextos diferentes
    nunca dão os mesmos bytes (`"a|b","c"` e `"a","b|c"` não se confundem)."""
    parts= [str(snapshot_id).encode(), str(user_id).encode(), kind.encode(), str(schema_version).encode()]
    return b"".join(len(part).to_bytes(4, "big") + part for part in parts)


def _parse_keys(raw: str) -> dict[str, bytes]:
    keys: dict[str, bytes]= {}
    for entry in raw.split(","):
        key_id, separator, encoded= entry.strip().partition(":")
        key_id= key_id.strip()
        if not separator or not key_id or key_id in keys:
            raise HistoryNotConfigured("HISTORY_MASTER_KEYS inválido")
        try:
            decoded= base64.b64decode(encoded.strip(), validate=True)
        except (binascii.Error, ValueError):
            raise HistoryNotConfigured("HISTORY_MASTER_KEYS inválido")
        if len(decoded) != KEY_BYTES:
            raise HistoryNotConfigured("HISTORY_MASTER_KEYS inválido")
        keys[key_id]= decoded
    return keys


class Keyring:
    def __init__(self, keys: dict[str, bytes], active_id: str):
        if active_id not in keys:
            raise HistoryNotConfigured("A chave ativa não está em HISTORY_MASTER_KEYS")
        self._keys= dict(keys)
        self.active_id= active_id

    @classmethod
    def from_settings(cls, settings: Settings) -> "Keyring":
        if not settings.history_configured:
            raise HistoryNotConfigured("O histórico não está configurado")
        return cls(_parse_keys(settings.history_master_keys.get_secret_value()), settings.history_active_key_id)

    def __repr__(self) -> str:
        return f"Keyring(active_id={self.active_id!r}, key_ids={sorted(self._keys)!r})"

    def has(self, key_id: str) -> bool:
        return key_id in self._keys

    def seal(self, payload: bytes, aad: bytes) -> Sealed:
        data_key= AESGCM.generate_key(bit_length=KEY_BYTES * 8)
        nonce, wrap_nonce= os.urandom(NONCE_BYTES), os.urandom(NONCE_BYTES)
        return {
            "key_id": self.active_id,
            "wrapped_key": AESGCM(self._keys[self.active_id]).encrypt(wrap_nonce, data_key, aad),
            "wrap_nonce": wrap_nonce,
            "nonce": nonce,
            "ciphertext": AESGCM(data_key).encrypt(nonce, payload, aad),
        }

    def _data_key(self, sealed: Sealed, aad: bytes) -> bytes:
        master= self._keys.get(sealed["key_id"])
        if master is None:
            raise HistoryCryptoError(OPEN_FAILED)
        try:
            return AESGCM(master).decrypt(sealed["wrap_nonce"], sealed["wrapped_key"], aad)
        except (InvalidTag, ValueError, KeyError, TypeError):
            raise HistoryCryptoError(OPEN_FAILED)

    def open(self, sealed: Sealed, aad: bytes) -> bytes:
        data_key= self._data_key(sealed, aad)
        try:
            return AESGCM(data_key).decrypt(sealed["nonce"], sealed["ciphertext"], aad)
        except (InvalidTag, ValueError, KeyError, TypeError):
            raise HistoryCryptoError(OPEN_FAILED)

    def verify(self, sealed: Sealed, aad: bytes) -> None:
        """Confirma que a chave de dados se abre (com o AAD certo) sem tocar no conteúdo."""
        self._data_key(sealed, aad)

    def rewrap(self, sealed: Sealed, aad: bytes) -> Sealed:
        """Passa a chave de dados para a chave mestra ativa. O conteúdo cifrado fica exatamente igual."""
        if sealed["key_id"]== self.active_id:
            return dict(sealed)
        data_key= self._data_key(sealed, aad)
        wrap_nonce= os.urandom(NONCE_BYTES)
        return {
            **sealed,
            "key_id": self.active_id,
            "wrapped_key": AESGCM(self._keys[self.active_id]).encrypt(wrap_nonce, data_key, aad),
            "wrap_nonce": wrap_nonce,
        }
