"""Exercise the release guard exactly as CI invokes it, using synthetic data."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

ANDROID = Path(__file__).resolve().parents[1]
PROJECT = "crush-fixture"
SENDER = "908172635401"
APP = f"1:{SENDER}:android:0123456789abcdef012345"
KEY = "AIza" + "k" * 35
VALUES = (PROJECT, SENDER, APP, KEY)


class FirebaseReleaseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.config = Path(temp.name) / "google-services.json"
        self.bundle = Path(temp.name) / "test.aab"
        self.write_config()

    def write_config(self, package="lu.crush.app", app=APP, sender=SENDER, key=KEY):
        client = {
            "client_info": {
                "android_client_info": {"package_name": package},
                "mobilesdk_app_id": app,
            },
            "api_key": [{"current_key": key}],
        }
        data = {
            "project_info": {"project_id": PROJECT, "project_number": sender},
            "client": [client],
        }
        self.config.write_text(json.dumps(data), encoding="utf-8")

    def write_bundle(self, values):
        with ZipFile(self.bundle, "w") as archive:
            archive.writestr(
                "base/resources.pb",
                b"".join(b"\x0a" + bytes([len(v)]) + v.encode() for v in values),
            )

    def verify(self, *, ok=False, config=None, project=PROJECT, bundle=False):
        args = [
            sys.executable,
            ANDROID / "verify_firebase.py",
            config or self.config,
            "--project-id",
            project,
        ]
        if bundle:
            args.extend(["--bundle", self.bundle])
        result = subprocess.run(args, capture_output=True, text=True)
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode == 0, ok, output)
        for value in (*VALUES, "Traceback"):
            self.assertNotIn(value, output)

    def test_valid_config_and_matching_bundle(self):
        self.verify(ok=True)
        self.write_bundle(VALUES)
        self.verify(ok=True, bundle=True)

    def test_rejects_checked_in_debug_config_even_if_project_matches(self):
        fixture = ANDROID / "app/src/debug/google-services.json"
        self.assertTrue(fixture.is_file())
        self.assertFalse((ANDROID / "app/google-services.json").exists())
        self.verify(config=fixture, project="dummy-project-id")

    def test_signed_workflow_checks_bundle_before_uploading(self):
        release = ANDROID.parents[2] / ".github/workflows/android-release.yml"
        workflow = release.read_text(encoding="utf-8")
        self.assertIn("secrets.ANDROID_GOOGLE_SERVICES_JSON", workflow)
        self.assertNotIn("src/debug/", workflow)
        config_check = workflow.index("verify_firebase.py app/src/release/")
        build = workflow.index("./gradlew bundleRelease")
        bundle_check = workflow.index("--bundle app/build/outputs/bundle/release/")
        self.assertLess(config_check, build)
        self.assertLess(build, bundle_check)
        self.assertLess(bundle_check, workflow.index("actions/upload-artifact"))
        self.assertLess(bundle_check, workflow.index("r0adkll/upload-google-play"))

    def test_the_flutter_bundle_is_checked_before_uploading_too(self):
        release = ANDROID.parents[2] / ".github/workflows/android-release.yml"
        workflow = release.read_text(encoding="utf-8")
        flutter = workflow[workflow.index("Build and verify the signed bundle") :]
        steps = [
            'python3 "$verify" "$firebase" --project-id "$FIREBASE_PROJECT_ID"\n',
            "flutter build appbundle --release --flavor production",
            '--bundle "$bundle"',
            "https://test.crush.lu",
            "jarsigner -verify",
            "r0adkll/upload-google-play",
        ]
        places = [flutter.index(step) for step in steps]
        self.assertEqual(places, sorted(places))
        # The members' notes, and no copy of the bundle on the public run.
        self.assertIn("whatsNewDirectory: mobile/app/distribution/whatsnew", flutter)
        self.assertNotIn("actions/upload-artifact", flutter)

    def test_the_notes_for_members_fit_into_the_store(self):
        notes = ANDROID.parents[1] / "app/distribution/whatsnew"
        names = {path.name for path in notes.iterdir()}
        self.assertEqual(names, {"whatsnew-en-US", "whatsnew-de-DE", "whatsnew-fr-FR"})
        for path in notes.iterdir():
            self.assertLessEqual(len(path.read_text(encoding="utf-8")), 500)

    def test_rejects_wrong_project_package_and_invalid_identifiers(self):
        self.verify(project="other-project")
        for changes in (
            {"package": "lu.crush.app.staging"},
            {"sender": "1234567890"},
            {"app": APP.replace(SENDER, "5474362789")},
            {"app": APP.replace("android", "ios")},
            {"key": "bad"},
            {"key": "AIza" + "placeholder".ljust(35, "k")},
        ):
            with self.subTest(field=next(iter(changes))):
                self.write_config(**changes)
                self.verify()

    def test_rejects_malformed_or_missing_inputs_without_echoing_values(self):
        self.bundle.write_bytes(KEY.encode())
        self.verify(bundle=True)
        self.config.write_text(KEY, encoding="utf-8")
        self.verify()
        self.config.write_text("{}", encoding="utf-8")
        self.verify()
        self.verify(config=self.config.with_name("absent.json"))

    def test_bundle_requires_all_four_complete_values(self):
        for index in range(len(VALUES)):
            with self.subTest(index=index):
                values = list(VALUES)
                values[index] += "x"
                self.write_bundle(values)
                self.verify(bundle=True)

    def test_bundle_rejects_mixed_in_debug_resources(self):
        for dummy in (
            "dummy-project-id",
            "dummy_api_key_value",
            "1:1234567890:android:abcdef123456",
            "1234567890",
        ):
            with self.subTest(dummy=dummy):
                self.write_bundle((*VALUES, dummy))
                self.verify(bundle=True)
