"""C2PA (Content Credentials) record in signed MP4s, beside the framemark ``udta`` manifest.

Why: C2PA tools (Adobe's inspect page, ``c2patool``, platform readers) can then see who signed
an untouched file and which framemark manifest it belongs to.  It covers untouched files only:
a re-encode or even an ffmpeg remux drops it (see docs/verification-markers.md, "C2PA"); the
in-picture tag and the manifest lookup (``manifest_lookup``) cover re-encoded copies.

What it says, and how strongly:

* ``c2pa.opened`` (the unsigned source, as a ``parentOf`` ingredient) then ``c2pa.edited``
  (framemark embedded its marker).  C2PA requires the first action to be created or opened,
  and ``c2pa.created`` requires a ``digitalSourceType``; framemark has no provenance claim yet
  (docs/TODO.md P5), so it makes none.
* ``stds.schema-org.CreativeWork`` with the creator id as author.
* ``org.framemark.manifest`` (``ASSERTION_LABEL``): the framemark manifest's seal hash
  (``registry.seal_hash``), ``video_tag``, key id and registry URL.

It is signed with the creator's own Ed25519 key, which C2PA allows, under an X.509 chain
framemark makes at signing time: an end-entity certificate for the creator's key, issued by a
throwaway CA key that is discarded.  No certificate on the C2PA trust list is involved, so
every C2PA validator reports ``signingCredential.untrusted``.  That is accurate: the record is
the creator's claim.  framemark never treats it as more; trust comes from the framemark
checks (manifest signatures and the registry).  A later version could sign with a
certificate from a C2PA-trust-list CA issued to the creator or to framemark as a hosted
signer; docs/verification-markers.md says how.

``c2pa-python`` is an optional extra (``framemark[c2pa]``); without it signing skips the record
and verification doesn't report one.
"""

from __future__ import annotations

import base64
import datetime
import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from .keys import CreatorKey

ASSERTION_LABEL = "org.framemark.manifest"
ASSERTION_FORMAT = "framemark-c2pa/1"
UNTRUSTED_CODE = "signingCredential.untrusted"


def available() -> bool:
    try:
        import c2pa  # noqa: F401
    except ImportError:
        return False
    return True


def _cert_chain(key: CreatorKey, creator_id: str, key_id: str) -> str:
    """PEM chain [end-entity for the creator's key, throwaway CA].  The CA key is discarded."""
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    now = datetime.datetime.now(datetime.timezone.utc)
    ca_key = Ed25519PrivateKey.generate()
    creator_pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(key.public_key.to_base64()))
    org = x509.NameAttribute(NameOID.ORGANIZATION_NAME, "framemark creator key (not C2PA trust list)")
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "framemark self-issued"), org])
    ee_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, creator_id[:64]), org,
                         x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, f"framemark key {key_id}"[:64])])

    def usage(**on):
        names = ("digital_signature", "content_commitment", "key_encipherment", "data_encipherment",
                 "key_agreement", "key_cert_sign", "crl_sign", "encipher_only", "decipher_only")
        return x509.KeyUsage(**{n: on.get(n, False) for n in names})

    def base(subject, issuer, pub):
        return (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer).public_key(pub)
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - datetime.timedelta(minutes=5))
                .not_valid_after(now + datetime.timedelta(days=3650)))

    ca = (base(ca_name, ca_name, ca_key.public_key())
          .add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
          .add_extension(usage(key_cert_sign=True, crl_sign=True), True)
          .sign(ca_key, None))
    ee = (base(ee_name, ca_name, creator_pub)
          .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
          .add_extension(usage(digital_signature=True), True)
          .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.EMAIL_PROTECTION]), False)
          .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), False)
          .add_extension(x509.SubjectKeyIdentifier.from_public_key(creator_pub), False)
          .sign(ca_key, None))
    pem = serialization.Encoding.PEM
    return (ee.public_bytes(pem) + ca.public_bytes(pem)).decode()


def framemark_reference(seal: object, creator_id: str, public_key_b64: str,
                        registry: str | None) -> dict:
    """The ``org.framemark.manifest`` assertion for a VideoSeal or SegmentManifest."""
    from .registry import seal_hash
    from .segments import SegmentManifest
    from .translog import key_id_for

    seg = isinstance(seal, SegmentManifest)
    return {"format": ASSERTION_FORMAT, "seal_hash": seal_hash(seal).hex(),  # type: ignore[arg-type]
            "video_tag": f"{seal.video_tag:04x}" if seg else None,  # type: ignore[attr-defined]
            "creator_id": creator_id, "key_id": key_id_for(public_key_b64), "registry": registry,
            "manifest_format": seal.format if seg else "framemark-seal"}  # type: ignore[attr-defined]


def embed_c2pa(video: str | Path, *, key: CreatorKey, creator_id: str, seal: object,
               source: str | Path | None = None, registry: str | None = None) -> None:
    """Add a C2PA manifest to the MP4 ``video`` in place.  Call it last: any later ffmpeg
    pass over the file drops the record (and C2PA's hash binding would no longer match)."""
    import c2pa

    from .translog import key_id_for

    pub = key.public_key.to_base64()
    ref = framemark_reference(seal, creator_id, pub, registry)
    actions: list[dict] = []
    if source is not None:
        actions.append({"action": "c2pa.opened", "parameters": {"ingredientIds": ["source"]}})
    actions.append({"action": "c2pa.edited", "softwareAgent": {"name": "framemark"},
                    "description": "framemark embedded its verification marker and signed every frame"})
    definition = {
        "claim_generator_info": [{"name": "framemark"}],
        "title": Path(video).name,
        "assertions": [
            {"label": "c2pa.actions", "data": {"actions": actions}},
            {"label": "stds.schema-org.CreativeWork",
             "data": {"@context": "https://schema.org", "@type": "CreativeWork",
                      "author": [{"@type": "Organization", "name": creator_id}]}},
            {"label": ASSERTION_LABEL, "data": ref},
        ],
    }
    signer = c2pa.Signer.from_callback(key.sign, c2pa.C2paSigningAlg.ED25519,
                                       _cert_chain(key, creator_id, key_id_for(pub)), None)
    builder = c2pa.Builder(json.dumps(definition))
    if source is not None:
        with open(source, "rb") as ing:
            builder.add_ingredient_from_stream(
                json.dumps({"title": Path(source).name, "relationship": "parentOf",
                            "instance_id": "source", "label": "source"}), "video/mp4", ing)
    video = Path(video)
    fd, tmp = tempfile.mkstemp(suffix=".mp4", dir=video.parent)
    os.close(fd)
    try:
        with open(video, "rb") as src, open(tmp, "w+b") as dst:
            builder.sign(signer, "video/mp4", src, dst)
        os.replace(tmp, video)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


@dataclass
class C2paInfo:
    """What a C2PA reader found.  Informational only: never part of framemark's verdict."""
    present: bool
    state: str                       # c2pa-rs validation state: "Invalid", "Valid", "Trusted"
    signer: str | None               # signing certificate common name (self-asserted here)
    issuer: str | None
    alg: str | None
    failure_codes: list[str] = field(default_factory=list)
    actions: list[dict] = field(default_factory=list)
    framemark: dict | None = None    # the org.framemark.manifest assertion, if any

    @property
    def trusted(self) -> bool:
        """True only if a C2PA validator chained the signer to its trust list."""
        return self.state == "Trusted" and UNTRUSTED_CODE not in self.failure_codes

    @property
    def only_untrusted_signer(self) -> bool:
        """Structurally intact; the only failure is the unknown signer."""
        return self.state in ("Valid", "Trusted") and set(self.failure_codes) <= {UNTRUSTED_CODE}

    def matches(self, seal: object) -> bool | None:
        """Does the record name this framemark manifest (seal hash, video tag)?  None if it
        names none.  A claim inside the record: framemark's own checks decide trust."""
        if not self.framemark:
            return None
        from .registry import seal_hash
        from .segments import SegmentManifest
        tag = f"{seal.video_tag:04x}" if isinstance(seal, SegmentManifest) else None  # type: ignore[attr-defined]
        return (self.framemark.get("seal_hash") == seal_hash(seal).hex()  # type: ignore[arg-type]
                and self.framemark.get("video_tag") == tag)


def read_c2pa(video: str | Path) -> C2paInfo | None:
    """The C2PA record in ``video``, or None (no record, not readable, or no c2pa library)."""
    try:
        import c2pa
    except ImportError:
        return None
    try:
        reader = c2pa.Reader(str(video))
        data = json.loads(reader.json())
        state = str(reader.get_validation_state())
    except Exception:          # no JUMBF, unsupported or damaged container: nothing to report
        return None
    active = (data.get("manifests") or {}).get(data.get("active_manifest") or "", {})
    sig = active.get("signature_info") or {}
    results = (data.get("validation_results") or {}).get("activeManifest") or {}
    failures = [f.get("code", "") for f in results.get("failure", [])] or \
        [s.get("code", "") for s in data.get("validation_status") or []]
    actions: list[dict] = []
    ref = None
    for a in active.get("assertions") or []:
        label = a.get("label", "")
        if label.startswith("c2pa.actions"):
            actions += (a.get("data") or {}).get("actions") or []
        elif label == ASSERTION_LABEL and isinstance(a.get("data"), dict):
            ref = a["data"]
    return C2paInfo(True, state.rsplit(".", 1)[-1], sig.get("common_name"), sig.get("issuer"),
                    sig.get("alg"), failures, actions, ref)
