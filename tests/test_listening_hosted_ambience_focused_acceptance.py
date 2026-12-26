"""Independent offline focused hosted-ambience plan acceptance."""

import contextlib
from decimal import Decimal
import hashlib
import io
import json
from pathlib import Path
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import wave

ROOT = Path(os.environ.get("LISTENING_FOCUSED_ACCEPTANCE_ROOT", Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(ROOT))
from src import hosted_ambience as hosted

LEGACY_PLAN_HASHES = {
    "both-pilot": "07e316d6f1626e84429bed7f2fead4af9cc75e29f8dc8dd6bd0e6f50ef85d657",
    "both-catalogue": "1366deb98e25f8c686c32e04080ad04e6be62bad9a4e7a60a2580ebda38fdc20",
    "extended-stability": "855380108fa679db08fbeca0bf1f3eb4167a85e9b2b43d9def577f6c1f686ddb",
    "eleven-pilot": "c4abcc0d2812a4962e2a80940ec23e7042afb7073bedf29f735c278c4e4d7987",
}
FAKE_KEY = "fake-eleven-acceptance-never-log"


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(value).hexdigest()


def mp3_fixture(seconds):
    return subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", str(seconds), "-c:a", "libmp3lame", "-b:a", "128k", "-f", "mp3", "pipe:1"], check=True, capture_output=True).stdout


class Acceptance(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "focused.json"
        self.unexpected_calls = []
        self.addCleanup(lambda: self.assertEqual(self.unexpected_calls, []))
        def forbidden(*args, **kwargs):
            self.unexpected_calls.append("socket")
            raise AssertionError("offline acceptance forbids sockets")
        for name in ("http.client.HTTPSConnection", "socket.socket.connect", "socket.create_connection"):
            patcher = mock.patch(name, side_effect=forbidden)
            patcher.start()
            self.addCleanup(patcher.stop)

    def no_transport(self, method, url, *_):
        self.unexpected_calls.append((method, url))
        raise AssertionError("unexpected outbound fixture call")

    def plan(self, **kwargs):
        options = dict(scope="focused", catalogue_ids=["fireplace"], provider="elevenlabs",
                       short_duration=20, max_estimated_usd="0.16", max_eleven_credits=800,
                       max_stability_credits=0)
        options.update(kwargs)
        return hosted.create_plan(self.path, **options)

    def test_legacy_plan_digests_are_exactly_unchanged(self):
        # Digests independently computed before the change with canonical
        # dbd7e6d source, frozen old manifest bytes read separately as acceptance.
        options = {
            "both-pilot": {},
            "both-catalogue": {"scope": "catalogue"},
            "extended-stability": {"scope": "catalogue", "provider": "stability", "long_variants": 12, "long_duration": 360, "max_estimated_usd": "5.76", "max_eleven_credits": 0, "max_stability_credits": 576},
            "eleven-pilot": {"provider": "elevenlabs", "max_estimated_usd": "0.24", "max_eleven_credits": 1200, "max_stability_credits": 0},
        }
        for name, kwargs in options.items():
            with self.subTest(name=name):
                path = self.root / (name + ".json")
                manifest = hosted.create_plan(path, **kwargs)
                self.assertEqual(manifest["schema"], "listening-room.hosted-ambience/v1")
                self.assertEqual(manifest["plan_sha256"], LEGACY_PLAN_HASHES[name])
                self.assertNotIn("catalogue_ids", manifest["plan"])
                self.assertNotIn("short_variants", manifest["plan"])
                self.assertNotIn("short_duration", manifest["plan"])
                before = path.read_bytes()
                hosted.run_batch(path, credentials={}, transport=self.no_transport)
                self.assertEqual(path.read_bytes(), before)

    def test_focused_exact_order_counts_seeds_prompts_and_budget(self):
        manifest = self.plan(catalogue_ids=["forest-wind", "fireplace"], provider="both", long_variants=1,
                             long_duration=180, short_variants=2, max_estimated_usd="0.80", max_eleven_credits=3200,
                             max_stability_credits=16)
        plan = manifest["plan"]
        jobs = plan["jobs"]
        self.assertEqual(manifest["schema"], "listening-room.hosted-ambience/v1")
        self.assertEqual(plan["scope"], "focused")
        self.assertEqual(plan["catalogue_ids"], ["forest-wind", "fireplace"])
        self.assertEqual(plan["short_variants"], 2)
        self.assertEqual(plan["short_duration"], 20)
        self.assertEqual([(j["catalogue_id"], j["role"]) for j in jobs],
                         [("forest-wind", "long"), ("forest-wind", "short"), ("forest-wind", "short"), ("fireplace", "long"), ("fireplace", "short"), ("fireplace", "short")])
        self.assertEqual(len({j["id"] for j in jobs}), 6)
        self.assertEqual(plan["totals"], {"stability": 16, "elevenlabs": 3200, "estimated_usd": "0.8000"})
        legacy = hosted.create_plan(self.root / "full-catalogue.json", scope="catalogue")["plan"]["jobs"]
        legacy_by_id = {j["id"]: j for j in legacy}
        long_jobs = [j for j in jobs if j["provider"] == "stability"]
        self.assertEqual([j["parameters"]["seed"] for j in long_jobs], [41301, 41101])
        for j in long_jobs:
            self.assertEqual(j["parameters"], legacy_by_id[j["id"]]["parameters"])
            self.assertEqual(j["model"], "stable-audio-3")
            self.assertEqual(j["estimated_credits"], 8)
        for j in [j for j in jobs if j["provider"] == "elevenlabs"]:
            old = legacy_by_id[j["id"]]["parameters"]
            self.assertEqual(j["parameters"]["text"], old["text"])
            self.assertEqual(j["parameters"]["model_id"], "eleven_text_to_sound_v3")
            self.assertEqual(j["parameters"]["duration_seconds"], 20)
            self.assertEqual(j["parameters"]["output_format"], "mp3_44100_128")
            self.assertIs(j["parameters"]["loop"], False)
            self.assertNotIn("seed", j["parameters"])
            self.assertEqual(j["estimated_credits"], 800)
        reverse = hosted.create_plan(self.root / "reverse.json", scope="focused", provider="stability",
                                     catalogue_ids=["fireplace", "forest-wind"], long_variants=1,
                                     max_estimated_usd="0.16", max_eleven_credits=0, max_stability_credits=16)["plan"]["jobs"]
        self.assertEqual({j["catalogue_id"]: j["parameters"]["seed"] for j in reverse},
                         {j["catalogue_id"]: j["parameters"]["seed"] for j in long_jobs})

    def test_invalid_focused_selection_and_caps_refused(self):
        defaults = dict(scope="focused", provider="elevenlabs", catalogue_ids=["fireplace"], short_variants=1,
                        short_duration=20, max_estimated_usd="0.16", max_eleven_credits=800, max_stability_credits=0)
        for change in ({"catalogue_ids": []}, {"catalogue_ids": ["fireplace", "fireplace"]}, {"catalogue_ids": ["unknown"]},
                       {"catalogue_ids": None}, {"short_variants": 0}, {"short_variants": 7}, {"short_duration": 0},
                       {"short_duration": 31}, {"short_duration": 0.5}, {"max_estimated_usd": "0.1599"},
                       {"max_eleven_credits": 799}, {"catalogue_ids": ["fireplace", "forest-wind"]}):
            with self.subTest(change=change), self.assertRaises((ValueError, RuntimeError)):
                hosted.create_plan(self.path, **(defaults | change))
            self.assertFalse(self.path.exists())
        for change in ({"catalogue_ids": ["fireplace"]}, {"short_variants": 1}, {"short_duration": 30}):
            for scope in ("pilot", "catalogue"):
                with self.subTest(scope=scope, change=change), self.assertRaises((ValueError, RuntimeError)):
                    hosted.create_plan(self.path, scope=scope, **change)
                self.assertFalse(self.path.exists())

    def test_cli_targeted_dry_plan_and_selected_provider_fixture(self):
        args = [str(ROOT / "scripts/hosted-ambience.py"), "plan", "--out", str(self.path),
                "--scope", "focused", "--catalogue-id", "fireplace", "--provider", "elevenlabs", "--short-duration", "20",
                "--short-variants", "1", "--max-estimated-usd", "0.16", "--max-eleven-credits", "800", "--max-stability-credits", "0"]
        with mock.patch.object(sys, "argv", args), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            try:
                runpy.run_path(args[0], run_name="__main__")
            except SystemExit as exc:
                self.assertIn(exc.code, (None, 0))
        manifest = json.loads(self.path.read_text())
        self.assertEqual(len(manifest["plan"]["jobs"]), 1)
        self.assertEqual(manifest["plan"]["jobs"][0]["catalogue_id"], "fireplace")
        self.assertEqual(manifest["plan"]["totals"], {"elevenlabs": 800, "stability": 0, "estimated_usd": "0.1600"})
        before = self.path.read_bytes()
        hosted.run_batch(self.path, transport=self.no_transport, credentials={"elevenlabs": object()})
        self.assertEqual(self.path.read_bytes(), before)
        calls = []
        payload = mp3_fixture(20)
        def fixture(method, url, headers, body, timeout):
            calls.append((method, url))
            self.assertEqual(method, "POST")
            self.assertEqual(url, "https://api.elevenlabs.io/v1/sound-generation?output_format=mp3_44100_128")
            self.assertEqual(headers.get("xi-api-key"), FAKE_KEY)
            pending = json.loads(self.path.read_text())["state"]
            self.assertEqual(next(iter(pending.values()))["status"], "submitting")
            request = json.loads(body)
            self.assertEqual(request["duration_seconds"], 20)
            self.assertIs(request["loop"], False)
            self.assertEqual(request["model_id"], "eleven_text_to_sound_v3")
            self.assertIn("crackles", request["text"])
            self.assertNotIn("seed", request)
            return hosted.HttpResponse(200, {"Content-Type": "audio/mpeg", "character-cost": "800"}, payload)
        result = hosted.run_batch(self.path, execute=True, transport=fixture, credentials={"elevenlabs": FAKE_KEY})
        self.assertEqual(len(calls), 1)
        self.assertEqual(result["plan_sha256"], manifest["plan_sha256"])
        state = next(iter(result["state"].values()))
        self.assertEqual(state["status"], "complete")
        self.assertEqual(state["reserved_credits"], 800)
        self.assertEqual(state["actual_credits"], 800)
        self.assertEqual(state["artifact"]["sha256"], digest(payload))
        self.assertEqual(state["artifact"]["codec"], "mp3")
        raw = self.path.parent / (self.path.stem + "-artifacts") / state["artifact"]["filename"]
        self.assertEqual(raw.read_bytes(), payload)
        self.assertNotIn(FAKE_KEY, self.path.read_text())
        complete = self.path.read_bytes()
        hosted.run_batch(self.path, execute=True, transport=self.no_transport, credentials={})
        self.assertEqual(self.path.read_bytes(), complete)

    def test_stability_explicit_failure_rejected_and_missing_finish_header_resumes_same_id(self):
        manifest = self.plan(provider="stability", long_variants=1, long_duration=180,
                             max_estimated_usd="0.08", max_stability_credits=8, max_eleven_credits=0)
        seed = manifest["plan"]["jobs"][0]["parameters"]["seed"]
        generation_id = "a" * 64
        post_url = "https://api.stability.ai/v2beta/audio/stable-audio/text-to-audio"
        poll_url = "https://api.stability.ai/v2beta/audio/results/" + generation_id
        audio = io.BytesIO()
        with wave.open(audio, "wb") as writer:
            writer.setnchannels(2)
            writer.setsampwidth(2)
            writer.setframerate(44100)
            writer.writeframes(b"\x00" * (44100*4))
        payload = audio.getvalue()
        phase = "explicit_failure"
        calls = []
        def fixture(method, url, headers, body, timeout):
            calls.append((method, url))
            self.assertEqual(headers.get("Authorization"), "Bearer fake-stability-key")
            if method == "POST":
                self.assertEqual(url, post_url)
                self.assertEqual(next(iter(json.loads(self.path.read_text())["state"].values()))["status"], "submitting")
                return hosted.HttpResponse(202, {"Content-Type": "application/json"}, json.dumps({"id": generation_id}).encode())
            self.assertEqual((method, url), ("GET", poll_url))
            current = next(iter(json.loads(self.path.read_text())["state"].values()))
            self.assertEqual(current["status"], "submitted")
            self.assertEqual(current["generation_id"], generation_id)
            fields = {"Content-Type": "audio/wav", "seed": str(seed), "x-request-id": "fixture-id"}
            if phase == "explicit_failure": fields["finish-reason"] = "CONTENT_FILTERED"
            elif phase == "empty_finish": fields["finish-reason"] = ""
            elif phase == "wrong_seed": fields["seed"] = str(seed + 1)
            return hosted.HttpResponse(200, fields, b"invalid audio" if phase == "invalid_codec" else payload)
        rejected_phases = ("explicit_failure", "empty_finish", "wrong_seed", "invalid_codec")
        for phase in rejected_phases:
            with self.assertRaises((ValueError, RuntimeError)):
                hosted.run_batch(self.path, execute=True, transport=fixture, credentials={"stability": "fake-stability-key"}, max_polls=1)
            state = next(iter(json.loads(self.path.read_text())["state"].values()))
            self.assertEqual(state["status"], "submitted")
            self.assertEqual(state["generation_id"], generation_id)
            self.assertFalse(list(self.root.rglob("*.wav")))
        phase = "missing_finish"
        result = hosted.run_batch(self.path, execute=True, transport=fixture, credentials={"stability": "fake-stability-key"}, max_polls=1)
        self.assertEqual(calls, [("POST", post_url)] + [("GET", poll_url)] * (len(rejected_phases) + 1))
        state = next(iter(result["state"].values()))
        self.assertEqual(state["status"], "complete")
        self.assertEqual(state["generation_id"], generation_id)
        self.assertEqual(state["seed"], seed)
        self.assertIn("finish_reason", state)
        self.assertIsNone(state["finish_reason"])
        self.assertEqual(state["artifact"]["sha256"], digest(payload))
        self.assertEqual(state["artifact"]["codec"], "wav")
        self.assertIsNone(state["actual_credits"])
        self.assertEqual(state["billing_source"], "published-flat-rate-estimate")
        self.assertEqual(state.get("completion_basis"), "http-200-exact-seed-decoded-codec")
        raw = self.path.parent / (self.path.stem + "-artifacts") / state["artifact"]["filename"]
        self.assertEqual(raw.read_bytes(), payload)
        before = self.path.read_bytes()
        hosted.run_batch(self.path, execute=True, transport=self.no_transport, credentials={})
        self.assertEqual(self.path.read_bytes(), before)
        for field in ("completion_basis", "finish_reason"):
            edited = json.loads(before)
            next(iter(edited["state"].values())).pop(field)
            edited["state_sha256"] = digest(canonical({"plan_sha256": edited["plan_sha256"], "state": edited["state"]}))
            self.path.write_bytes(canonical(edited))
            with self.assertRaises((ValueError, RuntimeError)):
                hosted.run_batch(self.path, execute=True, transport=self.no_transport, credentials={})

    def test_rehashed_focused_plan_tampering_refused_without_transport(self):
        original = self.plan()
        variants = [
            lambda plan: plan["jobs"][0]["parameters"].update(text="Altered prompt"),
            lambda plan: plan["jobs"][0]["parameters"].update(model_id="eleven_text_to_sound_v2"),
            lambda plan: plan["jobs"][0]["parameters"].update(duration_seconds=30),
            lambda plan: plan.update(catalogue_ids=["rain-glass"]),
            lambda plan: plan["jobs"][0].update(estimated_credits=0),
        ]
        for edit in variants:
            manifest = json.loads(json.dumps(original))
            edit(manifest["plan"])
            manifest["plan_sha256"] = digest(canonical(manifest["plan"]))
            manifest["state_sha256"] = digest(canonical({"plan_sha256": manifest["plan_sha256"], "state": manifest["state"]}))
            self.path.write_bytes(canonical(manifest))
            with self.assertRaises((ValueError, RuntimeError)):
                hosted.run_batch(self.path, execute=True, transport=self.no_transport, credentials={"elevenlabs": FAKE_KEY})


if __name__ == "__main__":
    unittest.main()
