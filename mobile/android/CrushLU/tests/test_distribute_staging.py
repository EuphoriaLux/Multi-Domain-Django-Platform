"""Verify the Firebase HTTP exchange offline, including its audience and logs."""

import importlib.util
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

SCRIPT = Path(__file__).resolve().parents[1] / "distribute_staging.py"
spec = importlib.util.spec_from_file_location("distribute_staging", SCRIPT)
uploader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(uploader)

APP = "projects/297130634516/apps/1:297130634516:android:82e4a162a68a458a9ca601"
OP = f"{APP}/releases/-/operations/upload_123"
RELEASE = f"{APP}/releases/abc987"
TOKEN = "temporary-test-token"
PRIVATE = "https://example.invalid/signed-download"


def completed(**changes):
    release = {
        "name": RELEASE,
        "buildVersion": "123",
        "displayVersion": "1.0.6-staging",
        "binaryDownloadUri": PRIVATE,
        **changes,
    }
    return {"name": OP, "done": True, "response": {"release": release}}


class StagingDistributionTests(unittest.TestCase):
    def test_signed_build_is_main_only_and_has_no_public_download(self):
        workflows = SCRIPT.parents[3] / ".github/workflows"
        signed = (workflows / "android-staging.yml").read_text(encoding="utf-8")
        for required in (
            "workflow_dispatch:",
            "github.ref == 'refs/heads/main'",
            "environment: android-staging",
            "-PCRUSH_ENV=staging",
            "STAGING_SIGNING_STORE_BASE64",
            "STAGING_GOOGLE_SERVICES_JSON",
            "workload_identity_provider:",
            "service_account: crush-staging-apk@",
            "token_format: access_token",
            "steps.google.outputs.access_token",
        ):
            self.assertIn(required, signed)
        self.assertLess(
            signed.index("python3 verify_staging.py"),
            signed.index("python3 distribute_staging.py"),
        )
        for forbidden in (
            # A merge must not replace the app the testers have.
            "push:",
            "pull_request",
            "upload-artifact",
            "ANDROID_KEYSTORE",
            "ANDROID_SERVICE_ACCOUNT",
            "upload-google-play",
            "gh release",
            "steps.google.outputs.auth_token",
            "credentials_json:",
        ):
            self.assertNotIn(forbidden, signed)

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.apk = Path(work.name) / "app-release.apk"
        self.apk.write_bytes(b"synthetic APK")
        self.calls = []
        self.replies = []
        self.enterContext(patch.dict(os.environ, FIREBASE_TOKEN=TOKEN))
        self.enterContext(patch.object(uploader.time, "sleep"))
        self.enterContext(patch.object(uploader, "HTTPSConnection", self.connect))

    def connect(self, host, timeout):
        self.assertEqual(host, "firebaseappdistribution.googleapis.com")
        self.assertGreater(timeout, 0)

        def capture(method, path, body, headers):
            payload = body.read() if hasattr(body, "read") else body
            self.calls.append((method, path, payload, headers))

        status, data = self.replies.pop(0)
        response = Mock(status=status)
        response.read.return_value = json.dumps(data).encode() if data else b""
        connection = Mock()
        connection.request.side_effect = capture
        connection.getresponse.return_value = response
        return connection

    def run_upload(self, *, ok=False, version="123"):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            if ok:
                uploader.main([str(self.apk), "--version-code", version])
            else:
                with self.assertRaises(SystemExit) as failure:
                    uploader.main([str(self.apk), "--version-code", version])
                self.assertNotEqual(failure.exception.code, 0)
                print(failure.exception)
        for secret in (TOKEN, PRIVATE, OP, RELEASE):
            self.assertNotIn(secret, output.getvalue())

    def test_raw_upload_poll_and_only_the_staging_group(self):
        self.replies = [
            (200, {"name": OP}),
            (200, {"name": OP, "done": False}),
            (200, completed()),
            (200, None),
        ]
        self.run_upload(ok=True)
        upload, first, second, share = self.calls
        self.assertEqual(upload[:2], ("POST", f"/upload/v1/{APP}/releases:upload"))
        self.assertEqual(upload[2], self.apk.read_bytes())
        self.assertEqual(upload[3]["X-Goog-Upload-Protocol"], "raw")
        self.assertEqual(upload[3]["X-Goog-Upload-File-Name"], self.apk.name)
        self.assertEqual(first[:3], ("GET", f"/v1/{OP}", None))
        self.assertEqual(first, second)
        self.assertEqual(share[:2], ("POST", f"/v1/{RELEASE}:distribute"))
        self.assertEqual(
            json.loads(share[2]), {"groupAliases": ["crush-android-staging"]}
        )
        for *_, headers in self.calls:
            self.assertEqual(headers["Authorization"], f"Bearer {TOKEN}")

    def test_wrong_version_app_or_operation_never_distributes(self):
        for result in (
            completed(displayVersion="1.0.6"),
            completed(buildVersion="124"),
            completed(name=RELEASE.replace(APP, "projects/other/apps/another")),
            completed(name=RELEASE + "?redirect=1"),
            dict(completed(), name=OP.replace("/-/", "/wrong-id/")),
            dict(completed(), name=PRIVATE),
            {"name": OP, "done": True, "error": {"message": PRIVATE}},
            {"name": OP, "done": True},
        ):
            self.calls.clear()
            self.replies = [(200, result), (200, None)]
            self.run_upload()
            self.assertEqual(len(self.calls), 1)

    def test_http_failure_and_redirect_are_never_retried(self):
        for status in (302, 401, 403, 503):
            self.calls.clear()
            self.replies = [(200, completed()), (status, {"error": PRIVATE})]
            self.run_upload()
            self.assertEqual(len(self.calls), 2)

    def test_stalled_operation_stops_without_distribution(self):
        self.replies = [(200, {"name": OP})] * 65
        self.run_upload()
        self.assertEqual(len(self.calls), 61)
        self.assertTrue(all(call[0] == "GET" for call in self.calls[1:]))

    def test_invalid_inputs_are_rejected_before_upload(self):
        self.replies = [(200, completed())]
        self.run_upload(version="0")
        self.run_upload(version="abc")
        with patch.dict(os.environ, FIREBASE_TOKEN=""):
            self.run_upload()
        self.apk.write_bytes(b"")
        self.run_upload()
        self.assertFalse(self.calls)
