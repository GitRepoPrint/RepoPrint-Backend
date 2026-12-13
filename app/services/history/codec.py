"""O formato do conteúdo de um registo: BSON comprimido (zlib). É o que depois se cifra (ver crypto.py)."""

import zlib
from datetime import timezone

import bson
from bson.codec_options import CodecOptions
from bson.errors import BSONError

from app.services.history.crypto import HistoryCryptoError


# O BSON guarda as datas em UTC mas devolve-as sem fuso por omissão; assim voltam com o fuso, como saíram
OPTIONS= CodecOptions(tz_aware=True, tzinfo=timezone.utc)


class PayloadTooLarge(Exception):
    pass


def encode(document: dict, max_bytes: int) -> bytes:
    raw= bson.encode(document)
    if len(raw) > max_bytes:
        raise PayloadTooLarge("A análise é demasiado grande para guardar")
    return zlib.compress(raw, 6)


def decode(data: bytes, max_bytes: int) -> dict:
    """O limite vale também ao descomprimir: um conteúdo pequeno que "explode" (zip bomb) é recusado em vez de gastar a memória toda."""
    decompressor= zlib.decompressobj()
    try:
        raw= decompressor.decompress(data, max_bytes + 1)
    except zlib.error:
        raise HistoryCryptoError("Conteúdo do registo inválido")
    if len(raw) > max_bytes or decompressor.unconsumed_tail:
        raise PayloadTooLarge("O registo é demasiado grande")
    if not decompressor.eof:
        raise HistoryCryptoError("Conteúdo do registo inválido")
    try:
        return bson.decode(raw, codec_options=OPTIONS)
    except (BSONError, ValueError):
        raise HistoryCryptoError("Conteúdo do registo inválido")
