import base64
import os
import zlib
from datetime import datetime, timezone

import pytest
from pydantic import SecretStr

from app.config import Settings
from app.services.history.codec import PayloadTooLarge, decode, encode
from app.services.history.crypto import HistoryCryptoError, HistoryNotConfigured, Keyring, aad_for


def key() -> bytes:
    return os.urandom(32)


def b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


AAD= aad_for("snap-1", "user-1", "dfd", 1)


def test_the_keyring_is_read_from_the_settings():
    first, second= key(), key()
    settings= Settings(_env_file=None, mongo_url=SecretStr("mongodb://x"), history_active_key_id="k2",
                       history_master_keys=SecretStr(f"k1:{b64(first)}, k2:{b64(second)}"))

    keyring= Keyring.from_settings(settings)

    assert keyring.active_id== "k2"
    assert keyring.has("k1") and keyring.has("k2")


def test_without_the_settings_there_is_no_keyring():
    with pytest.raises(HistoryNotConfigured):
        Keyring.from_settings(Settings(_env_file=None))


@pytest.mark.parametrize("keys, active", [
    ("k1:not base64!!", "k1"),
    (f"k1:{base64.b64encode(b'too short').decode()}", "k1"),
    (f"k1:{base64.b64encode(os.urandom(32)).decode()}", "other"),
    (f"k1:{base64.b64encode(os.urandom(32)).decode()},k1:{base64.b64encode(os.urandom(32)).decode()}", "k1"),
    ("no-separator", "no-separator"),
    ("", "k1"),
])
def test_a_malformed_keyring_is_refused(keys, active):
    settings= Settings(_env_file=None, mongo_url=SecretStr("mongodb://x"), history_master_keys=SecretStr(keys), history_active_key_id=active)

    with pytest.raises(HistoryNotConfigured):
        Keyring.from_settings(settings)


def test_a_sealed_payload_opens_to_the_same_bytes():
    keyring= Keyring({"k1": key()}, "k1")

    sealed= keyring.seal(b"the dfd", AAD)

    assert keyring.open(sealed, AAD)== b"the dfd"
    assert sealed["key_id"]== "k1"


def test_the_plaintext_is_not_in_what_is_stored():
    keyring= Keyring({"k1": key()}, "k1")

    sealed= keyring.seal(b"super secret endpoint /admin", AAD)

    assert all(b"super secret" not in value for value in sealed.values() if isinstance(value, bytes))


def test_sealing_twice_gives_different_ciphertext_and_keys():
    keyring= Keyring({"k1": key()}, "k1")

    one, two= keyring.seal(b"same", AAD), keyring.seal(b"same", AAD)

    assert one["ciphertext"] != two["ciphertext"]
    assert one["wrapped_key"] != two["wrapped_key"]
    assert one["nonce"] != two["nonce"]


def test_another_master_key_cannot_open_it():
    sealed= Keyring({"k1": key()}, "k1").seal(b"x", AAD)

    with pytest.raises(HistoryCryptoError):
        Keyring({"k1": key()}, "k1").open(sealed, AAD)


def test_an_unknown_key_id_cannot_be_opened():
    sealed= Keyring({"k1": key()}, "k1").seal(b"x", AAD)

    with pytest.raises(HistoryCryptoError):
        Keyring({"k2": key()}, "k2").open(sealed, AAD)


@pytest.mark.parametrize("field", ["ciphertext", "wrapped_key", "nonce", "wrap_nonce"])
def test_tampering_with_any_part_is_detected(field):
    keyring= Keyring({"k1": key()}, "k1")
    sealed= keyring.seal(b"x" * 50, AAD)
    sealed[field]= bytes([sealed[field][0] ^ 1]) + sealed[field][1:]

    with pytest.raises(HistoryCryptoError):
        keyring.open(sealed, AAD)


@pytest.mark.parametrize("other", [
    aad_for("snap-2", "user-1", "dfd", 1),
    aad_for("snap-1", "user-2", "dfd", 1),
    aad_for("snap-1", "user-1", "git", 1),
    aad_for("snap-1", "user-1", "dfd", 2),
])
def test_a_payload_cannot_be_moved_to_another_record_user_kind_or_version(other):
    keyring= Keyring({"k1": key()}, "k1")
    sealed= keyring.seal(b"x", AAD)

    with pytest.raises(HistoryCryptoError):
        keyring.open(sealed, other)


def test_the_context_fields_cannot_be_confused_with_each_other():
    assert aad_for("a|b", "c", "dfd", 1) != aad_for("a", "b|c", "dfd", 1)


def test_after_rotating_the_active_key_old_records_still_open_and_new_ones_use_the_new_key():
    old, new= key(), key()
    sealed= Keyring({"k1": old}, "k1").seal(b"old data", AAD)
    keyring= Keyring({"k1": old, "k2": new}, "k2")

    assert keyring.open(sealed, AAD)== b"old data"
    assert keyring.seal(b"new", AAD)["key_id"]== "k2"


def test_rewrapping_moves_a_record_to_the_active_key_without_touching_the_payload():
    old, new= key(), key()
    sealed= Keyring({"k1": old}, "k1").seal(b"old data", AAD)
    keyring= Keyring({"k1": old, "k2": new}, "k2")

    rewrapped= keyring.rewrap(sealed, AAD)

    assert rewrapped["key_id"]== "k2"
    assert rewrapped["ciphertext"]== sealed["ciphertext"] and rewrapped["nonce"]== sealed["nonce"]
    assert rewrapped["wrapped_key"] != sealed["wrapped_key"]
    assert Keyring({"k2": new}, "k2").open(rewrapped, AAD)== b"old data"


def test_rewrapping_to_the_same_key_is_a_no_op():
    keyring= Keyring({"k1": key()}, "k1")
    sealed= keyring.seal(b"x", AAD)

    assert keyring.rewrap(sealed, AAD)== sealed


def test_errors_never_contain_key_material():
    raw= key()
    sealed= Keyring({"k1": raw}, "k1").seal(b"x", AAD)
    sealed["ciphertext"]= b"\x00" * len(sealed["ciphertext"])

    with pytest.raises(HistoryCryptoError) as error:
        Keyring({"k1": raw}, "k1").open(sealed, AAD)

    assert b64(raw) not in str(error.value) and raw.hex() not in str(error.value)


def test_the_keyring_representation_hides_the_keys():
    raw= key()

    assert b64(raw) not in repr(Keyring({"k1": raw}, "k1")) and raw.hex() not in repr(Keyring({"k1": raw}, "k1"))


# --- o formato (BSON comprimido) -----------------------------------------------------------------------------------------


def test_a_document_round_trips_through_the_codec_with_dates_intact():
    document= {"nodes": [{"id": "process:a", "tags": ["x"]}], "generated_at": datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc), "n": 3}

    assert decode(encode(document, 1_000_000), 1_000_000)== document


def test_the_encoded_form_is_not_readable_json():
    encoded= encode({"secret": "needle-in-the-haystack"}, 1_000_000)

    assert b"needle-in-the-haystack" not in encoded and not encoded.startswith(b"{")


def test_a_document_over_the_limit_is_refused_before_it_is_stored():
    with pytest.raises(PayloadTooLarge):
        encode({"blob": "x" * 5000}, 1000)


def test_a_decompression_bomb_is_refused():
    bomb= zlib.compress(b"\x00" * 50_000_000)

    with pytest.raises(PayloadTooLarge):
        decode(bomb, 1_000_000)


def test_garbage_is_not_decoded():
    with pytest.raises(HistoryCryptoError):
        decode(b"definitely not a payload", 1_000_000)
