"""Exercise the staging APK gate with synthetic SDK output and multidex data."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

ANDROID = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(ANDROID), *sys.path]):
    import verify_staging as verifier

BADGING = """package: name='lu.crush.app.staging' versionCode='123' versionName='1.0.6-staging'
application-label:'Crush (Staging)'"""
TREE = """E: queries (line=1)
  E: data (line=2)
    A: android:scheme(0x01010027)="https"
E: application (line=3)
  E: data (line=4)
    A: android:scheme(0x01010027)="https"
    A: android:host(0x01010028)="test.crush.lu"
  E: data (line=5)
    A: android:scheme(0x01010027)="crushlustaging"
    A: android:host(0x01010028)="auth" """


class VerifyStagingTests(unittest.TestCase):
    def test_only_the_expected_signer(self):
        digest = f"Signer #1 certificate SHA-256 digest: {verifier.SIGNER}"
        verifier.check_signer(["Number of signers: 1", digest])
        for lines in (
            ["Number of signers: 1", digest.replace(verifier.SIGNER, "0" * 64)],
            ["Number of signers: 2", digest],
            [],
        ):
            with self.assertRaises(verifier.InvalidConfig):
                verifier.check_signer(lines)

    def test_release_identity_and_routes(self):
        def verify(badging=BADGING, tree=TREE):
            verifier.check_manifest(badging.splitlines(), tree.splitlines(), "123")

        verify()
        path = '\nE: data (line=6)\n  A: android:pathPattern(0x0101002c)="/../id/.*"'
        verify(tree=TREE + path)
        site = "\n".join(TREE.splitlines()[4:7])
        verify(tree=f"{TREE}\n{site}{path}")
        for badging in (
            BADGING.replace(".staging", ""),
            BADGING.replace("123", "124"),
            BADGING.replace("-staging", ""),
            BADGING.replace(" (Staging)", ""),
            BADGING + "\napplication-label-fr:'Crush'",
            BADGING + "\napplication-debuggable",
        ):
            with self.assertRaises(verifier.InvalidConfig):
                verify(badging)
        for tree in (
            TREE.replace("test.crush.lu", "crush.lu"),
            TREE.replace("crushlustaging", "crushlu"),
            TREE.replace("auth", "wrong"),
            TREE + "\nE: data (line=6)",
            TREE + path + '\n  A: android:host(0x01010028)="crush.lu"',
        ):
            with self.assertRaises(verifier.InvalidConfig):
                verify(tree=tree)

    @patch.object(verifier, "firebase_values")
    def test_exact_firebase_client_and_all_four_compiled_fields(self, config):
        fields = {
            "project_id": verifier.PROJECT,
            "gcm_defaultSenderId": "297130634516",
            "google_app_id": verifier.APP_ID,
            "google_api_key": "test-key",
        }
        config.return_value = tuple(fields.values())
        resources = [
            f'resource 0x7f120001 string/{name}\n    () "{value}"'
            for name, value in fields.items()
        ]
        verifier.check_firebase(resources)
        config.assert_called_once_with(
            verifier.CONFIG, verifier.PROJECT, package=verifier.PACKAGE
        )
        for index in range(len(resources)):
            with self.assertRaises(verifier.InvalidConfig):
                verifier.check_firebase(resources[:index] + resources[index + 1 :])
        with self.assertRaises(verifier.InvalidConfig) as failure:
            verifier.check_firebase(
                resources[:-1] + [resources[-1].replace('key"', 'key2"')]
            )
        self.assertNotIn("test-key", str(failure.exception))
        config.return_value = (
            verifier.PROJECT,
            "297130634516",
            "wrong-app",
            "test-key",
        )
        with self.assertRaisesRegex(
            verifier.InvalidConfig, "Wrong staging Firebase app"
        ):
            verifier.check_firebase(resources)

    def test_dex_requires_staging_and_excludes_other_targets(self):
        def dex(value):
            return bytes([len(value)]) + value + b"\0"

        with tempfile.TemporaryDirectory() as work:
            apk = Path(work) / "app.apk"
            base = dex(b"https://test.crush.lu")
            home = dex(b"https://test.crush.lu/en/dashboard/?source=android_app")
            callback = dex(b"crushlustaging://auth")

            def write(second):
                with ZipFile(apk, "w") as archive:
                    archive.writestr("classes.dex", base + home)
                    archive.writestr("classes2.dex", second)

            write(callback)
            verifier.check_dex(apk)
            for bad in (
                b"",
                dex(b"crushlustaging://auth2"),
                callback + dex(b"https://crush.lu"),
                callback + dex(b"http://10.0.2.2:8000"),
                callback + dex(b"crushlu://auth"),
            ):
                write(bad)
                with self.assertRaises(verifier.InvalidConfig):
                    verifier.check_dex(apk)

    def test_flutter_code_targets_staging_for_every_processor(self):
        with tempfile.TemporaryDirectory() as work:
            apk = Path(work) / "app.apk"

            def check(**code):
                with ZipFile(apk, "w") as archive:
                    archive.writestr("lib/arm64-v8a/libflutter.so", b"engine")
                    for processor, content in code.items():
                        archive.writestr(f"lib/{processor}/libapp.so", content)
                verifier.check_flutter(apk)

            good = b"\0https://test.crush.lu\0"
            check(arm64=good, arm=good)
            for bad in (
                {},
                {"arm64": good, "arm": b""},
                {"arm64": good, "arm": good + b"https://crush.lu"},
                {"arm64": good + b"http://10.0.2.2:8000"},
            ):
                with self.assertRaises(verifier.InvalidConfig):
                    check(**bad)

    @patch.object(verifier, "build_tools", return_value=ANDROID)
    @patch.object(verifier, "run", side_effect=ValueError("test-secret"))
    def test_sdk_errors_are_redacted(self, run, tools):
        with self.assertRaises(SystemExit) as failure:
            verifier.main(["fake.apk", "--version-code", "123"])
        self.assertNotIn("test-secret", str(failure.exception))
