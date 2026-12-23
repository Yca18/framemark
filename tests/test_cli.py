"""
CLI tests use Click's test runner (no subprocess needed).
Video I/O tests generate a tiny synthetic MP4 via OpenCV so tests are
self-contained and don't require sample media.
"""
import json
from pathlib import Path

import click.testing
import cv2
import numpy as np
import pytest

from framemark.cli import cli
from framemark.keys import CreatorKey


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

runner = click.testing.CliRunner()


def _make_test_video(path: Path, width: int = 320, height: int = 240, frames: int = 10, fps: float = 10.0) -> None:
    """Write a short synthetic MP4 with solid-color frames."""
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(path), fourcc, fps, (width, height))
    rng = np.random.default_rng(42)
    for _ in range(frames):
        color = rng.integers(50, 200, 3, dtype=np.uint8).tolist()
        frame = np.full((height, width, 3), color, dtype=np.uint8)
        writer.write(frame)
    writer.release()


@pytest.fixture
def key_files(tmp_path) -> tuple[Path, Path]:
    key = CreatorKey.generate()
    priv = tmp_path / "creator.pem"
    pub = tmp_path / "creator.pub.pem"
    key.save(priv)
    key.public_key.save(pub)
    return priv, pub


@pytest.fixture
def test_video(tmp_path) -> Path:
    path = tmp_path / "test.mp4"
    _make_test_video(path)
    return path


# ---------------------------------------------------------------------------
# keygen
# ---------------------------------------------------------------------------

def test_keygen_creates_key_files(tmp_path):
    priv = tmp_path / "mykey.pem"
    result = runner.invoke(cli, ["keygen", "--no-password", "--output", str(priv)])
    assert result.exit_code == 0, result.output
    assert priv.exists()
    assert priv.with_suffix(".pub.pem").exists()


def test_keygen_output_contains_public_key(tmp_path):
    priv = tmp_path / "key.pem"
    result = runner.invoke(cli, ["keygen", "--no-password", "--output", str(priv)])
    assert "Public key" in result.output
    assert len(result.output.split("base64):")[1].strip()) == 44  # Ed25519 base64 is always 44 chars


# ---------------------------------------------------------------------------
# sign
# ---------------------------------------------------------------------------

def test_sign_produces_output_video_and_manifest(tmp_path, key_files, test_video):
    priv, _ = key_files
    out_video = tmp_path / "signed.mp4"
    out_manifest = tmp_path / "signed.manifest.json"

    result = runner.invoke(cli, [
        "sign", str(test_video),
        "--style", "qr",
        "--key", str(priv),
        "--creator-id", "alice",
        "--video-id", "vid-test",
        "--output", str(out_video),
        "--manifest", str(out_manifest),
    ])

    assert result.exit_code == 0, result.output
    assert out_video.exists()
    assert out_manifest.exists()


def test_sign_defaults_to_edgestrip():
    style = next(p for p in cli.commands["sign"].params if p.name == "style")
    assert style.default == "edgestrip"


def test_sign_manifest_contains_correct_metadata(tmp_path, key_files, test_video):
    priv, _ = key_files
    manifest_path = tmp_path / "m.json"

    runner.invoke(cli, [
        "sign", str(test_video),
        "--style", "qr",
        "--key", str(priv),
        "--creator-id", "bob",
        "--video-id", "vid-bob-001",
        "--output", str(tmp_path / "out.mp4"),
        "--manifest", str(manifest_path),
    ])

    data = json.loads(manifest_path.read_text())
    assert data["creator_id"] == "bob"
    assert data["video_id"] == "vid-bob-001"
    assert data["frame_count"] == 10
    assert len(data["frames"]) == 10


def test_sign_no_overlay_skips_video_output(tmp_path, key_files, test_video):
    priv, _ = key_files
    out_video = tmp_path / "should_not_exist.mp4"
    manifest_path = tmp_path / "m.json"

    result = runner.invoke(cli, [
        "sign", str(test_video),
        "--style", "qr",
        "--key", str(priv),
        "--creator-id", "alice",
        "--output", str(out_video),
        "--manifest", str(manifest_path),
        "--no-overlay",
    ])

    assert result.exit_code == 0, result.output
    assert not out_video.exists()
    assert manifest_path.exists()


@pytest.mark.parametrize("style,warns", [("chromawave", True), ("qr", False), ("dctmark", False)])
def test_sign_warns_only_for_deprecated_chromawave(tmp_path, key_files, test_video, style, warns):
    priv, _ = key_files
    result = runner.invoke(cli, [
        "sign", str(test_video),
        "--key", str(priv),
        "--creator-id", "alice",
        "--output", str(tmp_path / "out.mp4"),
        "--manifest", str(tmp_path / "m.json"),
        "--style", style,
        "--no-overlay",
    ])

    assert result.exit_code == 0, result.output
    assert ("--style chromawave is deprecated" in result.output) is warns


def test_sign_default_video_id_uses_filename(tmp_path, key_files, test_video):
    priv, _ = key_files
    manifest_path = tmp_path / "m.json"

    runner.invoke(cli, [
        "sign", str(test_video),
        "--style", "qr",
        "--key", str(priv),
        "--creator-id", "alice",
        "--output", str(tmp_path / "out.mp4"),
        "--manifest", str(manifest_path),
    ])

    data = json.loads(manifest_path.read_text())
    assert data["video_id"] == test_video.stem


# ---------------------------------------------------------------------------
# verify (manifest path)
# ---------------------------------------------------------------------------

def test_verify_manifest_passes_for_valid_content(tmp_path, key_files, test_video):
    priv, pub = key_files
    manifest_path = tmp_path / "m.json"

    runner.invoke(cli, [
        "sign", str(test_video),
        "--style", "qr",
        "--key", str(priv),
        "--creator-id", "alice",
        "--output", str(tmp_path / "out.mp4"),
        "--manifest", str(manifest_path),
    ])

    result = runner.invoke(cli, [
        "verify", str(test_video),
        "--key", str(pub),
        "--manifest", str(manifest_path),
    ])

    assert result.exit_code == 0, result.output
    assert "PASS" in result.output
    assert "seal valid" in result.output


def test_verify_manifest_fails_for_wrong_key(tmp_path, key_files, test_video):
    priv, _ = key_files
    manifest_path = tmp_path / "m.json"

    runner.invoke(cli, [
        "sign", str(test_video),
        "--style", "qr",
        "--key", str(priv),
        "--creator-id", "alice",
        "--output", str(tmp_path / "out.mp4"),
        "--manifest", str(manifest_path),
    ])

    wrong_key = CreatorKey.generate()
    wrong_pub = tmp_path / "wrong.pub.pem"
    wrong_key.public_key.save(wrong_pub)

    result = runner.invoke(cli, [
        "verify", str(test_video),
        "--key", str(wrong_pub),
        "--manifest", str(manifest_path),
    ])

    assert result.exit_code == 1
    assert "FAIL" in result.output


def test_verify_manifest_fails_for_mid_removal(tmp_path, key_files, test_video):
    priv, pub = key_files
    manifest_path = tmp_path / "m.json"

    runner.invoke(cli, [
        "sign", str(test_video),
        "--style", "qr",
        "--key", str(priv),
        "--creator-id", "alice",
        "--output", str(tmp_path / "out.mp4"),
        "--manifest", str(manifest_path),
    ])

    # Remove a frame mid-video — breaks both the chain and the seal.
    data = json.loads(manifest_path.read_text())
    data["frames"].pop(3)
    manifest_path.write_text(json.dumps(data))

    result = runner.invoke(cli, [
        "verify", str(test_video),
        "--key", str(pub),
        "--manifest", str(manifest_path),
    ])

    assert result.exit_code == 1
    assert "FAIL" in result.output


def test_verify_manifest_fails_for_end_trimming(tmp_path, key_files, test_video):
    priv, pub = key_files
    manifest_path = tmp_path / "m.json"

    runner.invoke(cli, [
        "sign", str(test_video),
        "--style", "qr",
        "--key", str(priv),
        "--creator-id", "alice",
        "--output", str(tmp_path / "out.mp4"),
        "--manifest", str(manifest_path),
    ])

    # Trim the last 3 frames — chain stays intact but seal must catch this.
    data = json.loads(manifest_path.read_text())
    data["frames"] = data["frames"][:-3]
    manifest_path.write_text(json.dumps(data))

    result = runner.invoke(cli, [
        "verify", str(test_video),
        "--key", str(pub),
        "--manifest", str(manifest_path),
    ])

    assert result.exit_code == 1
    assert "seal" in result.output.lower()
