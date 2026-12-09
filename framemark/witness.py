"""
framemark.witness — reference witness for the trust registry (registry longevity).

A witness is an independent party that keeps its own record of the log's history and cosigns
each tree head only if it extends that history.  If the operator ever shows two different
histories (a fork / split view), at most one of them gets the witness's cosignature, and a
client that requires ``k`` cosignatures (``RegistryClient(witness_keys=..., min_witnesses=k)``)
can't be shown the other.

    witness_once("https://registry.example", key, PINNED_LOG_KEY, "witness-state.json")

Each run: fetch the latest signed head, check the log's signature (pinned key), check that it is
consistent with the last head this witness verified (same root at the same size; a consistency
proof for a larger one; never a smaller one), save it as the new state, then sign the head body
with the witness key and submit it to ``POST /v1/registry/cosign``.  A head that fails a check is
refused, never cosigned, and the state is left alone, so every later run keeps refusing that
fork.  ``framemark witness run`` wraps this for cron / a loop.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

from .keys import CreatorKey, CreatorPublicKey
from .translog import Checkpoint, ProofError, b64d, b64e, key_id_for, verify_consistency

HttpGet = Callable[[str], "tuple[int, bytes]"]
HttpPost = Callable[[str, dict], "tuple[int, bytes]"]

# A head timestamped further than this in the future is refused (the log's clock is broken,
# or it is pre-dating heads it means to show later).
MAX_FUTURE_SKEW = 300


class WitnessRefused(Exception):
    """The head is inconsistent with this witness's state (a fork or rollback) or not validly
    signed by the pinned log key.  Never cosigned; investigate before doing anything else."""


class WitnessFailed(Exception):
    """The run could not complete (registry unreachable, cosignature rejected): try again later."""


@dataclass
class WitnessState:
    log_public_key_b64: str
    origin: str
    tree_size: int
    root_hash: str          # base64
    timestamp: int
    verified_at: float

    @classmethod
    def load(cls, path: Path) -> "WitnessState | None":
        if not path.exists():
            return None
        return cls(**json.loads(path.read_text()))

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2))
        os.replace(tmp, path)


def _json(status_body: tuple[int, bytes], what: str) -> dict:
    status, body = status_body
    try:
        data = json.loads(body) if body else None
    except json.JSONDecodeError:
        data = None
    if status != 200 or not isinstance(data, dict):
        raise WitnessFailed(f"{what}: HTTP {status}")
    return data


def _record_evidence(state_path: Path, cp: Checkpoint, reason: str, clock: Callable[[], float]) -> None:
    """Keep the refused head: signed by the log key, it is proof of the fork."""
    path = state_path.with_name(state_path.name + ".evidence.jsonl")
    with path.open("a") as f:
        f.write(json.dumps({"refused_at": clock(), "reason": reason, "checkpoint": cp.to_dict()}) + "\n")


def witness_once(registry_url: str, key: CreatorKey, log_public_key_b64: str, state_path: str | Path, *,
                 origin: str | None = None, http_get: HttpGet | None = None,
                 http_post: HttpPost | None = None, clock: Callable[[], float] = time.time) -> dict:
    """One witness run.  Returns ``{"tree_size", "root_hash", "cosigned", "previous_size"}``.
    Raises WitnessRefused (fork, rollback, bad log signature) or WitnessFailed."""
    from .registry_client import _urllib_get, _urllib_post

    get, post = http_get or _urllib_get, http_post or _urllib_post
    base = registry_url.rstrip("/")
    state_path = Path(state_path)
    state = WitnessState.load(state_path)
    if state is not None and state.log_public_key_b64 != log_public_key_b64:
        raise WitnessRefused("state file belongs to another log key; use a separate --state per log")
    log_key = CreatorPublicKey.from_base64(log_public_key_b64)

    try:
        cp = Checkpoint.from_dict(_json(get(base + "/v1/registry/checkpoint"), "checkpoint"))
    except OSError as exc:
        raise WitnessFailed(f"registry unreachable: {exc}") from exc
    except (KeyError, TypeError, ValueError) as exc:
        raise WitnessFailed(f"malformed checkpoint: {exc}") from exc
    # Only the log's own signature matters here; strip cosignatures before checking.
    lkid = key_id_for(log_public_key_b64)
    cp = Checkpoint(cp.origin, cp.tree_size, cp.root_hash, cp.timestamp,
                    [s for s in cp.signatures if s.get("key_id") == lkid][:1])
    try:
        cp.verify(log_key, origin=origin or (state.origin if state else None))
    except ProofError as exc:
        raise WitnessRefused(str(exc)) from exc
    if cp.timestamp > clock() + MAX_FUTURE_SKEW:
        raise WitnessRefused(f"tree head is timestamped in the future ({cp.timestamp})")

    previous = state.tree_size if state else None
    if state is not None:
        old_root = b64d(state.root_hash)
        reason = None
        if cp.tree_size < state.tree_size:
            reason = f"rollback: tree size {cp.tree_size} < {state.tree_size} already witnessed"
        elif cp.tree_size == state.tree_size and cp.root_hash != old_root:
            reason = f"fork: a second root for tree size {cp.tree_size}"
        elif cp.tree_size > state.tree_size:
            try:
                data = _json(get(f"{base}/v1/registry/consistency?first={state.tree_size}&second={cp.tree_size}"),
                             "consistency proof")
                verify_consistency(state.tree_size, cp.tree_size, [b64d(h) for h in data["proof"]],
                                   old_root, cp.root_hash)
            except OSError as exc:
                raise WitnessFailed(f"registry unreachable: {exc}") from exc
            except (ProofError, KeyError, TypeError, ValueError) as exc:
                reason = f"fork: tree head {cp.tree_size} is not consistent with witnessed {state.tree_size}: {exc}"
        if reason:
            _record_evidence(state_path, cp, reason, clock)
            raise WitnessRefused(reason)

    # Verified: this head extends our history.  Record it before cosigning, so the state never
    # lags behind a head we have signed.
    if state is None or cp.tree_size > state.tree_size or cp.timestamp > state.timestamp:
        WitnessState(log_public_key_b64, cp.origin, cp.tree_size, b64e(cp.root_hash), cp.timestamp,
                     clock()).save(state_path)

    cosignature = {"key_id": key_id_for(key.public_key.to_base64()), "sig": b64e(key.sign(cp.body()))}
    try:
        status, body = post(base + "/v1/registry/cosign", {"checkpoint": cp.to_dict(), "cosignature": cosignature})
    except OSError as exc:
        raise WitnessFailed(f"registry unreachable: {exc}") from exc
    if status != 200:
        try:
            detail = json.loads(body).get("detail")
        except Exception:
            detail = body[:200]
        raise WitnessFailed(f"cosignature rejected (HTTP {status}): {detail}")
    return {"tree_size": cp.tree_size, "root_hash": b64e(cp.root_hash), "timestamp": cp.timestamp,
            "cosigned": True, "previous_size": previous}
