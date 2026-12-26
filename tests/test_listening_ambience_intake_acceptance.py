"""Independent local fixture acceptance for externally author-generated ambience intake."""

import contextlib
from decimal import Decimal
import hashlib
import io
import json
import os
from pathlib import Path
import random
import runpy
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import wave

ROOT = Path(os.environ.get("LISTENING_INTAKE_ACCEPTANCE_ROOT", Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(ROOT))
from src import ambience_intake as intake

PROMPT = "Heavy rain from a fixed indoor viewpoint through thick glass.\r\nMaintain the same perspective — no music or speech.\r\n"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def wav_fixture(path, *, seconds=1, seed=13):
    rng = random.Random(seed)
    frames = b"".join(struct.pack("<h", rng.randint(-6000, 6000)) for _ in range(16000 * seconds))
    with wave.open(str(path), "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(16000)
        writer.writeframes(frames)
    return path.read_bytes()


class Acceptance(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.candidate = self.root / "operator exported candidate.wav"
        self.reference = self.root / "authored reference.wav"
        self.output = self.root / "fresh intake"
        self.source_bytes = wav_fixture(self.candidate)
        self.reference_bytes = wav_fixture(self.reference, seed=52)
        self.attempted_network = []
        self.addCleanup(lambda: self.assertEqual(self.attempted_network, []))
        def forbidden(*args, **kwargs):
            self.attempted_network.append(True)
            raise AssertionError("offline intake cannot use sockets")
        for name in ("http.client.HTTPSConnection", "socket.socket.connect", "socket.create_connection"):
            patcher = mock.patch(name, side_effect=forbidden)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_intake(self, **kwargs):
        return intake.intake(self.candidate, self.reference, self.output,
                             catalogue_id=kwargs.pop("catalogue_id", "rain-glass"),
                             source_surface=kwargs.pop("source_surface", "pika-mcp"),
                             **kwargs)

    def preserved(self):
        self.assertEqual(self.candidate.read_bytes(), self.source_bytes)
        self.assertEqual(self.reference.read_bytes(), self.reference_bytes)

    def test_normal_cli_retains_raw_exact_prompt_metrics_and_unpublished_receipt(self):
        prompt_file = self.root / "prompt original.txt"
        raw_prompt = PROMPT.encode("utf-8")
        prompt_file.write_bytes(raw_prompt)
        paid_manifest = self.root / "existing hosted manifest.json"
        paid_manifest.write_bytes(b'{"schema":"listening-room.hosted-ambience/v1","untouched":"sentinel"}\n')
        old_paid = paid_manifest.read_bytes()
        source_stat = self.candidate.stat()
        ref_stat = self.reference.stat()
        args = [str(ROOT / "scripts/ambience-intake.py"), str(self.candidate), "--reference", str(self.reference),
                "--catalogue-id", "rain-glass", "--source", "pika-mcp", "--prompt-file", str(prompt_file), "--out", str(self.output)]
        with mock.patch.object(sys, "argv", args), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            try:
                runpy.run_path(args[0], run_name="__main__")
            except SystemExit as exc:
                self.assertIn(exc.code, (None, 0))
        manifest_path = self.output / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        self.assertEqual(manifest["schema"], "listening-room.ambience-intake/v1")
        self.assertEqual(manifest["catalogue_id"], "rain-glass")
        self.assertEqual(manifest["source"]["surface"], "pika-mcp")
        self.assertEqual(manifest["source"]["provider"], "pika")
        self.assertFalse(any(manifest["source"].get(k) is not None for k in ("model", "seed", "provider_artifact_id", "license", "actual_credits")))
        self.assertEqual(manifest["prompt"]["source"], "file")
        self.assertEqual(manifest["prompt"]["original_filename"], prompt_file.name)
        self.assertEqual(manifest["prompt"]["text"], PROMPT)
        self.assertEqual(manifest["prompt"]["sha256"], digest(raw_prompt))
        self.assertEqual(manifest["candidate"]["original_filename"], self.candidate.name)
        self.assertEqual(manifest["candidate"]["sha256"], digest(self.source_bytes))
        self.assertEqual(manifest["candidate"]["bytes"], len(self.source_bytes))
        self.assertEqual(manifest["candidate"]["codec"], "wav")
        raw = self.output / manifest["candidate"]["file"]
        self.assertEqual(raw.read_bytes(), self.source_bytes)
        self.assertNotEqual(raw.stat().st_ino, source_stat.st_ino, "copy must not alias user source through hard link")
        self.assertEqual(manifest["reference"]["sha256"], digest(self.reference_bytes))
        self.assertEqual(manifest["reference"]["bytes"], len(self.reference_bytes))
        self.assertEqual(manifest["reference"]["original_filename"], self.reference.name)
        comparison_path = self.output / manifest["metrics"]["file"]
        comparison = json.loads(comparison_path.read_text())
        self.assertEqual(manifest["metrics"]["sha256"], digest(comparison_path.read_bytes()))
        self.assertEqual(comparison["schema_version"], 1)
        self.assertEqual(comparison["reference"]["sha256"], digest(self.reference_bytes))
        self.assertEqual(comparison["reference"]["sample_rate_hz"], 16000)
        self.assertEqual(len(comparison["candidates"]), 1)
        measured = comparison["candidates"][0]["artifact"]
        self.assertEqual(measured["sha256"], digest(self.source_bytes))
        self.assertEqual(measured["frames"], 16000)
        self.assertEqual(measured["sample_rate_hz"], 16000)
        self.assertEqual(measured["channels"], 1)
        self.assertEqual(measured["duration_seconds"], 1.0)
        self.assertIsInstance(measured["integrated_lufs"], float)
        self.assertIn("seam_step_over_interior_rms", measured["channel_metrics"][0])
        self.assertEqual(comparison["listening_review"], "pending")
        self.assertEqual(manifest["listening_review"], "pending")
        self.assertEqual(manifest["publication"], "unpublished")
        claimed = manifest.pop("manifest_sha256")
        canonical = json.dumps(manifest, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
        self.assertEqual(claimed, digest(canonical))
        self.assertEqual({p.name for p in self.output.iterdir()}, {raw.name, comparison_path.name, manifest_path.name})
        self.assertEqual(paid_manifest.read_bytes(), old_paid)
        self.assertEqual(prompt_file.read_bytes(), raw_prompt)
        self.assertEqual(self.candidate.stat().st_mtime_ns, source_stat.st_mtime_ns)
        self.assertEqual(self.reference.stat().st_mtime_ns, ref_stat.st_mtime_ns)
        self.preserved()

    def test_actual_codec_and_optional_operator_metadata_are_preserved(self):
        # MP3 must retain the original compressed bytes. A misleading extension
        # should be rejected rather than silently relabeling or recoding.
        converted = self.root / "converted-fixture.mp3"
        subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(self.candidate),
                        "-ar", "44100", "-c:a", "libmp3lame", "-f", "mp3", str(converted)], check=True, capture_output=True)
        audio = converted.read_bytes()
        self.candidate.write_bytes(audio)
        self.source_bytes = audio
        with self.assertRaises((ValueError, RuntimeError, OSError)):
            self.run_intake(prompt=PROMPT)
        self.assertFalse(self.output.exists())
        self.preserved()
        renamed = self.candidate.with_suffix(".mp3")
        self.candidate.rename(renamed)
        self.candidate = renamed
        manifest = self.run_intake(prompt=PROMPT, source_surface="stable-audio-daw", model="operator-supplied-model", seed=0,
                                   provider_artifact_id="operator-artifact-123", license="Operator-supplied plan terms, pending verification", actual_credits="0.25")
        self.assertEqual(manifest["source"]["provider"], "stable-audio")
        self.assertEqual(manifest["source"]["surface"], "stable-audio-daw")
        self.assertEqual(manifest["source"]["metadata_basis"], "intake caller supplied; unverified")
        self.assertEqual(manifest["source"]["model"], "operator-supplied-model")
        self.assertEqual(manifest["source"]["seed"], 0)
        self.assertEqual(manifest["source"]["provider_artifact_id"], "operator-artifact-123")
        self.assertEqual(manifest["source"]["license"], "Operator-supplied plan terms, pending verification")
        self.assertEqual(Decimal(manifest["source"]["actual_credits"]), Decimal("0.25"))
        raw = self.output / manifest["candidate"]["file"]
        self.assertEqual(raw.suffix, ".mp3")
        self.assertEqual(manifest["candidate"]["codec"], "mp3")
        self.assertEqual(raw.read_bytes(), audio)
        self.assertEqual(manifest["prompt"]["sha256"], digest(PROMPT.encode()))
        self.assertEqual(manifest["publication"], "unpublished")
        self.preserved()

    def test_existing_destination_file_directory_and_symlink_are_untouched(self):
        self.output.mkdir()
        sentinel = self.output / "manifest.json"
        sentinel.write_bytes(b"operator pre-existing destination")
        with self.assertRaises((ValueError, RuntimeError, OSError)):
            self.run_intake(prompt=PROMPT)
        self.assertEqual(sentinel.read_bytes(), b"operator pre-existing destination")
        self.assertEqual(list(self.output.iterdir()), [sentinel])
        existing_file = self.root / "existing-file"
        existing_file.write_bytes(b"existing file")
        self.output = existing_file
        with self.assertRaises((ValueError, RuntimeError, OSError)):
            self.run_intake(prompt=PROMPT)
        self.assertEqual(existing_file.read_bytes(), b"existing file")
        target = self.root / "symlink-target"
        target.mkdir()
        (target / "sentinel").write_bytes(b"symlink target")
        self.output = self.root / "symlink-output"
        self.output.symlink_to(target, target_is_directory=True)
        with self.assertRaises((ValueError, RuntimeError, OSError)):
            self.run_intake(prompt=PROMPT)
        self.assertTrue(self.output.is_symlink())
        self.assertEqual(list(target.iterdir()), [target / "sentinel"])
        self.assertEqual((target / "sentinel").read_bytes(), b"symlink target")
        self.preserved()

    def test_destination_created_during_comparison_wins_exclusively(self):
        compare = intake.audio_review.compare
        def competing_writer(reference, candidates):
            report = compare(reference, candidates)
            self.output.mkdir()
            (self.output / "other-writer.txt").write_bytes(b"other writer")
            return report
        with mock.patch.object(intake.audio_review, "compare", side_effect=competing_writer), self.assertRaises((ValueError, RuntimeError, OSError)):
            self.run_intake(prompt=PROMPT)
        self.assertEqual(list(self.output.iterdir()), [self.output / "other-writer.txt"])
        self.assertEqual((self.output / "other-writer.txt").read_bytes(), b"other writer")
        self.preserved()

    def test_source_change_after_snapshot_refuses_completed_receipt(self):
        compare = intake.audio_review.compare
        changed = self.source_bytes + b"concurrent source writer"
        def change_during_review(reference, candidates):
            report = compare(reference, candidates)
            self.candidate.write_bytes(changed)
            return report
        with mock.patch.object(intake.audio_review, "compare", side_effect=change_during_review), self.assertRaises((ValueError, RuntimeError, OSError)):
            self.run_intake(prompt=PROMPT)
        self.assertFalse(self.output.exists())
        self.assertEqual(self.candidate.read_bytes(), changed, "intake must not overwrite concurrent writer")
        self.assertEqual(self.reference.read_bytes(), self.reference_bytes)

    def test_invalid_audio_candidate_and_reference_have_no_completed_intake(self):
        self.candidate.write_bytes(b"not an audio file\n")
        self.source_bytes = self.candidate.read_bytes()
        with self.assertRaises((ValueError, RuntimeError, OSError)):
            self.run_intake(prompt=PROMPT)
        self.assertFalse(self.output.exists(), "invalid candidate leaves no staged final directory")
        self.preserved()
        self.source_bytes = wav_fixture(self.candidate)
        self.reference.write_bytes(b"not a reference audio file\n")
        self.reference_bytes = self.reference.read_bytes()
        with self.assertRaises((ValueError, RuntimeError, OSError)):
            self.run_intake(prompt=PROMPT)
        self.assertFalse(self.output.exists(), "invalid reference leaves no completed directory")
        self.preserved()

    def test_shipped_asset_directory_is_not_an_intake_destination(self):
        asset_parent = self.root / "assets"
        atmosphere = asset_parent / "atmospheres"
        atmosphere.mkdir(parents=True)
        self.output = atmosphere / "raw-candidate"
        with mock.patch.object(intake.atmosphere_catalogue, "asset_directory", return_value=atmosphere), self.assertRaises((ValueError, RuntimeError, OSError)):
            self.run_intake(prompt=PROMPT)
        self.assertFalse(self.output.exists())
        self.assertEqual(list(atmosphere.iterdir()), [])
        self.preserved()

    def test_invalid_provenance_rejected_without_writing(self):
        cases = [dict(prompt=PROMPT, catalogue_id="unknown-bed"), dict(prompt=PROMPT, source_surface="provider-api-unrecognized"),
                 dict(prompt=""), dict(prompt="x" * (64 * 1024 + 1)), dict(prompt=PROMPT, actual_credits="-1"),
                 dict(prompt=PROMPT, actual_credits="NaN"), dict(prompt=PROMPT, provider_artifact_id="https://provider.test/download?token=never-record"),
                 dict(), dict(prompt=PROMPT, prompt_file=self.reference)]
        for info in cases:
            with self.subTest(info={k: v for k, v in info.items() if k != "prompt"}):
                with self.assertRaises((ValueError, RuntimeError, OSError)):
                    self.run_intake(**info)
                self.assertFalse(self.output.exists())
                self.preserved()
        prompt_file = self.root / "invalid-prompt.txt"
        prompt_file.write_bytes(b"\xff invalid UTF-8")
        with self.assertRaises((ValueError, RuntimeError, OSError)):
            self.run_intake(prompt_file=prompt_file)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
