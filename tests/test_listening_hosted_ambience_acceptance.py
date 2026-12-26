"""Independent, offline acceptance for Listening Room hosted ambience authoring."""

import contextlib
from decimal import Decimal
from email import policy
from email.parser import BytesParser
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import urllib.parse
import wave

ROOT = Path(os.environ.get("LISTENING_HOSTED_ACCEPTANCE_ROOT", Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))
import hosted_ambience as hosted

FAKE_KEYS = {"stability": "fake-stability-key-never-log", "elevenlabs": "fake-eleven-key-never-log"}
GENERATION_ID = "a" * 64
STABLE_POST = "https://api.stability.ai/v2beta/audio/stable-audio/text-to-audio"
STABLE_GET = "https://api.stability.ai/v2beta/audio/results/" + GENERATION_ID
ELEVEN_POST = "https://api.elevenlabs.io/v1/sound-generation"


def wav_fixture(seconds=1):
    out = io.BytesIO()
    with wave.open(out, "wb") as writer:
        writer.setnchannels(2)
        writer.setsampwidth(2)
        writer.setframerate(44_100)
        writer.writeframes(b"\x00" * (seconds * 44_100 * 4))
    return out.getvalue()


def mp3_fixture():
    return subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
                           "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "30",
                           "-c:a", "libmp3lame", "-b:a", "128k", "-f", "mp3", "pipe:1"],
                          check=True, capture_output=True).stdout


def multipart(headers, body):
    content_type = next(v for k, v in headers.items() if k.lower() == "content-type")
    msg = BytesParser(policy=policy.default).parsebytes(
        f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode() + body)
    if not msg.is_multipart():
        raise AssertionError("Stable POST must use multipart form data")
    fields = {}
    for part in msg.iter_parts():
        name = part.get_param("name", header="Content-Disposition")
        assert part.get_filename() is None, "no uploaded files in text-only requests"
        assert name not in fields, "duplicate form field"
        fields[name] = part.get_payload(decode=True).decode()
    return fields


def read_plan(path):
    return json.loads(path.read_text())


def statuses(path):
    return {key: value["status"] for key, value in read_plan(path)["state"].items()}


class Acceptance(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "batch.json"
        self.unexpected_calls = []
        self.addCleanup(lambda: self.assertEqual(self.unexpected_calls, []))
        self.secret_guard = mock.patch("socket.create_connection", side_effect=AssertionError("offline acceptance forbids sockets"))
        self.secret_guard.start()
        self.addCleanup(self.secret_guard.stop)
        connect_guard = mock.patch("socket.socket.connect", side_effect=AssertionError("offline acceptance forbids sockets"))
        connect_guard.start()
        self.addCleanup(connect_guard.stop)

    def forbid_transport(self, method, url, *_):
        self.unexpected_calls.append((method, url))
        raise AssertionError("unexpected outbound fixture call")

    def plan(self, **kwargs):
        hosted.create_plan(self.path, **kwargs)
        return read_plan(self.path)

    def invoke(self, transport, **kwargs):
        return hosted.run_batch(self.path, execute=True, transport=transport, credentials=FAKE_KEYS,
                                max_polls=kwargs.pop("max_polls", 1), sleep=lambda _: None, **kwargs)

    def test_normal_cli_default_is_dry_even_with_credentials(self):
        self.plan(scope="pilot")
        before = self.path.read_bytes()
        calls = []
        def no_transport(*args, **kwargs):
            calls.append(args)
            raise AssertionError("dry-run touched transport")
        result = hosted.run_batch(self.path, transport=no_transport, credentials={"stability": object(), "elevenlabs": object()})
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(calls, [])
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"STABILITY_API_KEY": FAKE_KEYS["stability"], "ELEVENLABS_API_KEY": FAKE_KEYS["elevenlabs"]}), \
             mock.patch.object(sys, "argv", [str(ROOT / "scripts/hosted-ambience.py"), "run", str(self.path)]), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
             mock.patch("http.client.HTTPSConnection", side_effect=AssertionError("dry-run attempted external transport")), \
             mock.patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("dry-run attempted external transport")):
            try:
                runpy.run_path(str(ROOT / "scripts/hosted-ambience.py"), run_name="__main__")
            except SystemExit as exc:
                self.assertIn(exc.code, (None, 0), err.getvalue())
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(set(statuses(self.path).values()), {"pending"})
        self.assertFalse(any(key in out.getvalue()+err.getvalue() for key in FAKE_KEYS.values()))
        self.assertEqual(list(self.path.parent.glob("*.wav")), [])
        self.assertEqual(list(self.path.parent.glob("*.mp3")), [])

    def test_cli_plan_requires_explicit_estimate_cap(self):
        output = io.StringIO()
        with mock.patch.object(sys, "argv", [str(ROOT / "scripts/hosted-ambience.py"), "plan", "--out", str(self.path)]), \
             contextlib.redirect_stdout(output), contextlib.redirect_stderr(output), self.assertRaises(SystemExit) as exit_info:
            runpy.run_path(str(ROOT / "scripts/hosted-ambience.py"), run_name="__main__")
        self.assertNotEqual(exit_info.exception.code, 0)
        self.assertFalse(self.path.exists())

    def test_catalogue_costs_and_scope_reject_under_cap(self):
        manifest = self.plan(scope="catalogue")
        jobs = manifest["plan"]["jobs"]
        eleven = [job for job in jobs if job["provider"] == "elevenlabs"]
        stable = [job for job in jobs if job["provider"] == "stability"]
        self.assertEqual(len(eleven), 36)
        self.assertEqual(len(stable), 24)
        self.assertEqual(sum(job["estimated_credits"] for job in eleven), 43_200)
        self.assertEqual(sum(job["estimated_credits"] for job in stable), 192)
        self.assertEqual({job["catalogue_id"] for job in jobs}, {"rain-glass", "fireplace", "distant-thunder", "forest-wind", "train-carriage", "cafe-murmur"})
        self.assertEqual(sum(Decimal(str(job["estimated_usd"])) for job in jobs), Decimal("10.56"))
        for caps in ({"max_estimated_usd": "10.55"}, {"max_eleven_credits": 43199}, {"max_stability_credits": 191}):
            candidate = self.path.with_name("over-cap.json")
            with self.assertRaises((ValueError, RuntimeError)):
                hosted.create_plan(candidate, scope="catalogue", **caps)
            self.assertFalse(candidate.exists())

    def test_provider_only_selection_and_credentials(self):
        selected = self.plan(scope="pilot", provider="elevenlabs", max_estimated_usd="0.24", max_eleven_credits=1200, max_stability_credits=0)
        self.assertEqual(len(selected["plan"]["jobs"]), 1)
        self.assertEqual(selected["plan"]["jobs"][0]["provider"], "elevenlabs")
        calls = []
        mp3 = mp3_fixture()
        def only_eleven(method, url, headers, body, timeout):
            calls.append((method, url))
            self.assertEqual(method, "POST")
            self.assertEqual(urllib.parse.urlsplit(url).netloc, "api.elevenlabs.io")
            self.assertEqual(headers.get("xi-api-key"), FAKE_KEYS["elevenlabs"])
            self.assertNotIn("Authorization", headers)
            return hosted.HttpResponse(200, {"Content-Type": "audio/mpeg", "character-cost": "1200"}, mp3)
        hosted.run_batch(self.path, execute=True, transport=only_eleven, credentials={"elevenlabs": FAKE_KEYS["elevenlabs"]})
        self.assertEqual(len(calls), 1)
        self.assertEqual(set(statuses(self.path).values()), {"complete"})
        other = self.path.with_name("stable-catalogue.json")
        hosted.create_plan(other, scope="catalogue", provider="stability", max_estimated_usd="1.92", max_eleven_credits=0, max_stability_credits=192)
        stable = read_plan(other)["plan"]["jobs"]
        self.assertEqual(len(stable), 24)
        self.assertEqual({job["provider"] for job in stable}, {"stability"})
        self.assertEqual(sum(Decimal(job["estimated_usd"]) for job in stable), Decimal("1.92"))
        hosted.run_batch(other, credentials={}, transport=self.forbid_transport)

    def test_provider_contract_resume_without_resubmission(self):
        manifest = self.plan(scope="pilot")
        jobs = manifest["plan"]["jobs"]
        stable_jobs = [job for job in jobs if job["provider"] == "stability"]
        eleven_jobs = [job for job in jobs if job["provider"] == "elevenlabs"]
        self.assertEqual(len(stable_jobs), 2)
        self.assertEqual(len(eleven_jobs), 1)
        posts, polls = [], []
        known_ids = {}
        phase = "interrupt"
        responses = {}
        mp3 = mp3_fixture()

        def transport(method, url, headers, body, timeout):
            nonlocal phase
            self.assertGreater(timeout, 0)
            lower = {k.lower(): v for k, v in headers.items()}
            if method == "POST" and url == STABLE_POST:
                fields = multipart(headers, body)
                self.assertEqual(set(fields), {"prompt", "model", "duration", "seed", "steps", "cfg_scale", "output_format"})
                self.assertEqual(fields["model"], "stable-audio-3")
                self.assertIn("TrackType: SFX", fields["prompt"])
                self.assertEqual(fields["output_format"], "wav")
                self.assertIn(int(fields["duration"]), (180, 360))
                self.assertGreaterEqual(int(fields["steps"]), 4)
                self.assertLessEqual(int(fields["steps"]), 8)
                self.assertGreaterEqual(float(fields["cfg_scale"]), 1)
                self.assertLessEqual(float(fields["cfg_scale"]), 25)
                self.assertEqual(lower["authorization"], "Bearer " + FAKE_KEYS["stability"])
                self.assertEqual(lower["accept"], "audio/*")
                current = read_plan(self.path)
                submitting = [key for key, state in current["state"].items() if state["status"] == "submitting"]
                self.assertEqual(len(submitting), 1, "durably reserve exact job before POST")
                job_id = submitting[0]
                self.assertNotIn(job_id, posts, "duplicate billable POST")
                posts.append(job_id)
                generation_id = hashlib.sha256(job_id.encode()).hexdigest()
                known_ids[generation_id] = (job_id, fields)
                return hosted.HttpResponse(202, {"Content-Type": "application/json"}, json.dumps({"id": generation_id}).encode())
            if method == "GET" and url.startswith("https://api.stability.ai/v2beta/audio/results/"):
                generation_id = url.rsplit("/", 1)[1]
                self.assertIn(generation_id, known_ids)
                job_id, fields = known_ids[generation_id]
                self.assertEqual(read_plan(self.path)["state"][job_id]["status"], "submitted")
                self.assertIn(generation_id, json.dumps(read_plan(self.path)["state"][job_id]), "persist exact ID before GET")
                self.assertEqual(lower["authorization"], "Bearer " + FAKE_KEYS["stability"])
                self.assertEqual(lower["accept"], "audio/*")
                self.assertIsNone(body)
                polls.append(generation_id)
                if phase == "interrupt":
                    return hosted.HttpResponse(202, {"Content-Type": "application/json"}, json.dumps({"id": generation_id, "status": "in-progress"}).encode())
                payload = wav_fixture(int(fields["duration"]))
                responses[job_id] = payload
                return hosted.HttpResponse(200, {"Content-Type": "audio/wav", "finish-reason": "SUCCESS", "seed": fields["seed"], "x-request-id": "safe-stable-id"}, payload)
            if method == "POST" and url.startswith(ELEVEN_POST):
                parsed = urllib.parse.urlsplit(url)
                self.assertEqual(parsed.scheme + "://" + parsed.netloc + parsed.path, ELEVEN_POST)
                self.assertEqual(urllib.parse.parse_qs(parsed.query), {"output_format": ["mp3_44100_128"]})
                self.assertEqual(lower["xi-api-key"], FAKE_KEYS["elevenlabs"])
                request = json.loads(body)
                self.assertEqual(set(request), {"text", "model_id", "duration_seconds", "prompt_influence", "loop"})
                self.assertEqual(request["model_id"], "eleven_text_to_sound_v3")
                self.assertEqual(request["duration_seconds"], 30)
                self.assertIs(request["loop"], True)
                self.assertGreaterEqual(request["prompt_influence"], 0)
                self.assertLessEqual(request["prompt_influence"], 1)
                submitting = [key for key, st in read_plan(self.path)["state"].items() if st["status"] == "submitting"]
                self.assertEqual(len(submitting), 1)
                job_id = submitting[0]
                self.assertNotIn(job_id, posts)
                posts.append(job_id)
                responses[job_id] = mp3
                return hosted.HttpResponse(200, {"Content-Type": "audio/mpeg", "character-cost": "1200", "request-id": "safe-eleven-id"}, mp3)
            self.fail(f"unexpected outbound fixture endpoint {method} {url}")

        self.invoke(transport)
        self.assertIn("submitted", statuses(self.path).values())
        first_poll = polls[0]
        phase = "finish"
        # Bounded batches can return while pending. Re-enter only the same durable plan.
        for _ in range(5):
            self.invoke(transport)
            if set(statuses(self.path).values()) == {"complete"}:
                break
        self.assertEqual(set(statuses(self.path).values()), {"complete"})
        self.assertEqual(len(posts), len(jobs))
        self.assertGreater(polls.count(first_poll), 1)
        final = read_plan(self.path)
        receipts = final["state"]
        files = [p for p in self.path.parent.rglob("*") if p.is_file() and p.suffix in (".wav", ".mp3")]
        self.assertEqual(len(files), len(jobs))
        for job in jobs:
            digest = hashlib.sha256(responses[job["id"]]).hexdigest()
            self.assertIn(digest, json.dumps(receipts[job["id"]]))
            self.assertTrue(any(hashlib.sha256(p.read_bytes()).hexdigest() == digest for p in files))
            receipt = receipts[job["id"]]
            self.assertEqual(receipt["artifact"]["sha256"], digest)
            self.assertEqual(receipt["artifact"]["bytes"], len(responses[job["id"]]))
            if job["provider"] == "elevenlabs":
                self.assertEqual(receipt["actual_credits"], 1200)
                self.assertEqual(receipt["billing_source"], "character-cost-header")
                self.assertEqual(receipt["artifact"]["codec"], "mp3")
            else:
                self.assertIsNone(receipt["actual_credits"])
                self.assertEqual(receipt["billing_source"], "published-flat-rate-estimate")
                self.assertEqual(receipt["seed"], job["parameters"]["seed"])
                self.assertEqual(receipt["finish_reason"], "SUCCESS")
                self.assertEqual(receipt["artifact"]["codec"], "wav")
        state_string = json.dumps(final)
        self.assertIn("1200", state_string)
        self.assertNotIn(FAKE_KEYS["stability"], state_string)
        self.assertNotIn(FAKE_KEYS["elevenlabs"], state_string)
        before = self.path.read_bytes()
        self.invoke(self.forbid_transport)
        self.assertEqual(self.path.read_bytes(), before)
        # A completed receipt does not authorize another submission or a changed raw artifact.
        files[0].write_bytes(b"corrupt")
        with self.assertRaises((ValueError, RuntimeError)):
            self.invoke(self.forbid_transport)

    def test_ambiguous_submission_is_not_replayed_and_errors_are_safe(self):
        self.plan(scope="pilot")
        calls = []
        def timeout(method, url, headers, body, seconds):
            calls.append(method)
            raise TimeoutError(FAKE_KEYS["stability"] + " " + FAKE_KEYS["elevenlabs"])
        try:
            self.invoke(timeout)
        except (ValueError, RuntimeError) as err:
            self.assertFalse(any(key in str(err) for key in FAKE_KEYS.values()))
        self.assertEqual(calls, ["POST"])
        self.assertTrue({"ambiguous", "submitting"} & set(statuses(self.path).values()))
        try:
            self.invoke(self.forbid_transport)
        except (ValueError, RuntimeError) as err:
            self.assertFalse(any(key in str(err) for key in FAKE_KEYS.values()))
        self.assertFalse(any(key in self.path.read_text() for key in FAKE_KEYS.values()))

    def test_reserved_state_survives_abrupt_interruption(self):
        self.plan(scope="pilot")
        class Interrupted(BaseException):
            pass
        def interrupted(method, url, headers, body, seconds):
            self.assertEqual(method, "POST")
            self.assertIn("submitting", statuses(self.path).values())
            raise Interrupted()
        with self.assertRaises(Interrupted):
            self.invoke(interrupted)
        self.assertIn("submitting", statuses(self.path).values())
        try:
            self.invoke(self.forbid_transport)
        except (ValueError, RuntimeError):
            pass

    def test_malformed_stability_id_never_becomes_poll_url(self):
        self.plan(scope="pilot")
        calls = []
        def invalid_id(method, url, headers, body, seconds):
            calls.append((method, url))
            return hosted.HttpResponse(202, {"Content-Type": "application/json"}, json.dumps({"id": "../../evil?token=" + FAKE_KEYS["stability"]}).encode())
        try:
            self.invoke(invalid_id)
        except (ValueError, RuntimeError) as err:
            self.assertNotIn(FAKE_KEYS["stability"], str(err))
        self.assertEqual(calls, [("POST", STABLE_POST)])
        self.assertTrue({"ambiguous", "submitting"} & set(statuses(self.path).values()))
        self.assertNotIn(FAKE_KEYS["stability"], self.path.read_text())

    def test_error_audio_response_keeps_generation_id_without_raw_artifact(self):
        plan = self.plan(scope="pilot")
        seed = str(plan["plan"]["jobs"][0]["parameters"]["seed"])
        calls = []
        def transport(method, url, headers, body, seconds):
            calls.append((method, url))
            if method == "POST":
                return hosted.HttpResponse(202, {"Content-Type": "application/json"}, json.dumps({"id": GENERATION_ID}).encode())
            self.assertEqual(url, STABLE_GET)
            # Transport succeeded but a bogus response must not be accepted as audio.
            return hosted.HttpResponse(200, {"Content-Type": "audio/wav", "finish-reason": "SUCCESS", "seed": seed}, FAKE_KEYS["stability"].encode())
        try:
            self.invoke(transport)
        except (ValueError, RuntimeError) as err:
            self.assertNotIn(FAKE_KEYS["stability"], str(err))
        self.assertEqual(calls, [("POST", STABLE_POST), ("GET", STABLE_GET)])
        state = read_plan(self.path)["state"]
        self.assertNotIn("complete", statuses(self.path).values())
        self.assertIn(GENERATION_ID, json.dumps(state))
        self.assertFalse(any(path.suffix in (".wav", ".mp3") for path in self.path.parent.rglob("*")))
        self.assertNotIn(FAKE_KEYS["stability"], self.path.read_text())
        resumed = []
        def resume(method, url, headers, body, seconds):
            resumed.append((method, url))
            self.assertEqual((method, url), ("GET", STABLE_GET))
            return hosted.HttpResponse(202, {"Content-Type": "application/json"}, json.dumps({"id": GENERATION_ID, "status": "in-progress"}).encode())
        try:
            self.invoke(resume)
        except (ValueError, RuntimeError):
            pass
        self.assertEqual(resumed, [("GET", STABLE_GET)])

    def test_stable_seed_mismatch_preserves_known_generation(self):
        manifest = self.plan(scope="pilot")
        seed = manifest["plan"]["jobs"][0]["parameters"]["seed"]
        calls = []
        def transport(method, url, headers, body, seconds):
            calls.append((method, url))
            if method == "POST":
                return hosted.HttpResponse(202, {"Content-Type": "application/json"}, json.dumps({"id": GENERATION_ID}).encode())
            return hosted.HttpResponse(200, {"Content-Type": "audio/wav", "finish-reason": "SUCCESS", "seed": str(seed + 1)}, wav_fixture())
        with self.assertRaises((ValueError, RuntimeError)):
            self.invoke(transport)
        self.assertEqual(calls, [("POST", STABLE_POST), ("GET", STABLE_GET)])
        self.assertIn("submitted", statuses(self.path).values())
        self.assertIn(GENERATION_ID, self.path.read_text())
        self.assertFalse(any(path.suffix == ".wav" for path in self.path.parent.rglob("*")))

    def test_unknown_eleven_billing_is_not_assumed_and_stops_catalogue(self):
        self.plan(scope="catalogue")
        posts = []
        wav = wav_fixture()
        mp3 = mp3_fixture()
        known = {}
        def transport(method, url, headers, body, seconds):
            if method == "POST" and url == STABLE_POST:
                fields = multipart(headers, body)
                generation_id = hashlib.sha256(str(len(posts)).encode()).hexdigest()
                known[generation_id] = fields
                posts.append("stability")
                return hosted.HttpResponse(202, {"Content-Type": "application/json"}, json.dumps({"id": generation_id}).encode())
            if method == "GET":
                info = known[url.rsplit("/", 1)[1]]
                return hosted.HttpResponse(200, {"Content-Type": "audio/wav", "finish-reason": "SUCCESS", "seed": info["seed"], "x-request-id": "safe-id"}, wav)
            if method == "POST" and url.startswith(ELEVEN_POST):
                posts.append("elevenlabs")
                self.assertEqual(posts.count("elevenlabs"), 1, "unknown charge must stop further paid calls")
                return hosted.HttpResponse(200, {"Content-Type": "audio/mpeg"}, mp3)
            self.fail("unexpected fixture request")
        try:
            self.invoke(transport)
        except (ValueError, RuntimeError):
            pass
        self.assertIn("elevenlabs", posts)
        manifest = read_plan(self.path)
        unknown_job = next(job for job in manifest["plan"]["jobs"] if job["provider"] == "elevenlabs" and manifest["state"][job["id"]]["status"] != "pending")
        receipt = manifest["state"][unknown_job["id"]]
        self.assertIsNone(receipt["actual_credits"])
        self.assertEqual(receipt["artifact"]["sha256"], hashlib.sha256(mp3).hexdigest())
        self.assertIn("pending", statuses(self.path).values())
        try:
            self.invoke(self.forbid_transport)
        except (RuntimeError, ValueError):
            pass

    def test_tampered_plan_rejected_before_transport(self):
        edited = self.plan(scope="pilot")
        edited["plan"]["jobs"][0]["estimated_credits"] = 0
        # Recompute the public hashes too: the plan still must match the canonical catalogue.
        canon = lambda obj: json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
        edited["plan_sha256"] = hashlib.sha256(canon(edited["plan"])).hexdigest()
        edited["state_sha256"] = hashlib.sha256(canon({"plan_sha256": edited["plan_sha256"], "state": edited["state"]})).hexdigest()
        self.path.write_text(json.dumps(edited))
        with self.assertRaises((ValueError, RuntimeError)):
            self.invoke(self.forbid_transport)


if __name__ == "__main__":
    unittest.main()
