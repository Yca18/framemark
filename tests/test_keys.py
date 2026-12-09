import pytest
from framemark import CreatorKey, CreatorPublicKey, InvalidSignatureError


def test_generate_produces_distinct_keys():
    k1 = CreatorKey.generate()
    k2 = CreatorKey.generate()
    assert k1.public_key.to_base64() != k2.public_key.to_base64()


def test_pem_roundtrip():
    key = CreatorKey.generate()
    loaded = CreatorKey.from_pem(key.to_pem())
    assert loaded.public_key.to_base64() == key.public_key.to_base64()


def test_pem_roundtrip_with_password():
    key = CreatorKey.generate()
    pem = key.to_pem(password=b"secret")
    loaded = CreatorKey.from_pem(pem, password=b"secret")
    assert loaded.public_key.to_base64() == key.public_key.to_base64()


def test_public_key_base64_roundtrip():
    key = CreatorKey.generate()
    b64 = key.public_key.to_base64()
    loaded = CreatorPublicKey.from_base64(b64)
    assert loaded.to_base64() == b64


def test_public_key_pem_roundtrip():
    key = CreatorKey.generate()
    pem = key.public_key.to_pem()
    loaded = CreatorPublicKey.from_pem(pem)
    assert loaded.to_base64() == key.public_key.to_base64()


def test_sign_and_verify():
    key = CreatorKey.generate()
    data = b"hello world"
    sig = key.sign(data)
    key.public_key.verify(sig, data)  # must not raise


def test_verify_wrong_data_raises():
    key = CreatorKey.generate()
    sig = key.sign(b"original")
    with pytest.raises(InvalidSignatureError):
        key.public_key.verify(sig, b"tampered")


def test_verify_wrong_key_raises():
    k1 = CreatorKey.generate()
    k2 = CreatorKey.generate()
    sig = k1.sign(b"data")
    with pytest.raises(InvalidSignatureError):
        k2.public_key.verify(sig, b"data")


def test_save_and_load(tmp_path):
    key = CreatorKey.generate()
    priv_path = tmp_path / "private.pem"
    pub_path = tmp_path / "public.pem"

    key.save(priv_path)
    key.public_key.save(pub_path)

    loaded_priv = CreatorKey.load(priv_path)
    loaded_pub = CreatorPublicKey.load(pub_path)

    assert loaded_priv.public_key.to_base64() == key.public_key.to_base64()
    assert loaded_pub.to_base64() == key.public_key.to_base64()
