"""Exercise the distribution checks without a signing key or a macOS keychain."""

import os
import plistlib
import ssl
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import verify_testflight as verify


class TestStagingDistribution(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.entitlements = {
            "application-identifier": "C5XDPB2G33.lu.crush.app.staging",
            "com.apple.developer.team-identifier": "C5XDPB2G33",
            "aps-environment": "production",
            "get-task-allow": False,
            "beta-reports-active": True,
        }
        self.profile = {
            "Name": "CrushLU Staging App Store",
            "UUID": "11D49870-799C-41F8-88A1-8694CB2587F2",
            "Entitlements": self.entitlements,
            "TeamIdentifier": ["C5XDPB2G33"],
            "ExpirationDate": datetime(2100, 1, 1),
            "DeveloperCertificates": [b"distribution certificate"],
        }
        self.identity = b"distribution certificate"
        self.profile_file = self.root / "staging.mobileprovision"
        self.profile_file.write_bytes(b"staging profile")

    def test_export_is_manual_and_scoped_to_staging(self):
        env = self.root / "github_env"
        with patch.dict(os.environ, GITHUB_ENV=str(env)), patch.object(
            Path, "home", return_value=self.root
        ), patch.object(
            verify,
            "run",
            side_effect=[
                plistlib.dumps(self.profile),
                ssl.DER_cert_to_PEM_cert(self.identity).encode("ascii"),
            ],
        ):
            verify.install_profile(self.profile_file)
        self.assertIn("STAGING_PROFILE=CrushLU Staging App Store", env.read_text())
        options = plistlib.loads((self.root / "ExportOptions.plist").read_bytes())
        self.assertEqual(options["method"], "app-store-connect")
        self.assertEqual(options["destination"], "export")
        self.assertEqual(options["signingStyle"], "manual")
        self.assertFalse(options["manageAppVersionAndBuildNumber"])
        self.assertEqual(
            options["provisioningProfiles"],
            {"lu.crush.app.staging": self.profile["Name"]},
        )

    def test_rejects_non_store_or_mismatched_profiles(self):
        for field, value in {
            "ProvisionedDevices": ["phone"],
            "ProvisionsAllDevices": True,
            "DeveloperCertificates": [b"other certificate"],
            "ExpirationDate": datetime(2001, 1, 1),
            "Entitlements": dict(self.entitlements, **{"beta-reports-active": False}),
        }.items():
            with self.subTest(field=field), self.assertRaises(verify.InvalidBuild):
                verify.check_profile({**self.profile, field: value}, [self.identity])

    def test_rejects_production_bundle_debug_or_wrong_push_environment(self):
        for field, value in {
            "application-identifier": "C5XDPB2G33.lu.crush.app",
            "aps-environment": "development",
            "get-task-allow": True,
            "com.apple.developer.associated-domains": ["applinks:crush.lu"],
        }.items():
            with self.subTest(field=field), self.assertRaises(verify.InvalidBuild):
                verify.check_entitlements({**self.entitlements, field: value})

    def make_product(self, product, **overrides):
        source = Path(__file__).parent / "CrushLU/Staging/Info.plist"
        info = plistlib.loads(source.read_bytes())
        info.update(
            CFBundleIdentifier="lu.crush.app.staging",
            CFBundleExecutable="CrushLUStaging",
            CFBundleVersion="14.1",
            UIDeviceFamily=[1],
            CFBundleIcons={
                "CFBundlePrimaryIcon": {"CFBundleIconName": "AppIconStaging"}
            },
        )
        info.update(overrides)
        (product / "Info.plist").write_bytes(
            plistlib.dumps(info, fmt=plistlib.FMT_BINARY)
        )
        (product / "CrushLUStaging").write_bytes(
            b"https://test.crush.lu crushluiosstaging"
        )

    def test_rejects_wrong_product_or_swift_configuration(self):
        for field, value in {
            "CFBundleIdentifier": "lu.crush.app",
            "CFBundleDisplayName": "Crush.lu",
            "CFBundleVersion": "14.2",
            "CFBundleIcons": {},
            "CFBundleURLTypes": [{"CFBundleURLSchemes": ["crushlu"]}],
            "CrushBaseURL": "https://crush.lu",
        }.items():
            with self.subTest(field=field), self.assertRaises(verify.InvalidBuild):
                self.make_product(self.root, **{field: value})
                verify.check_app(self.root, "14.1")
        self.make_product(self.root)
        (self.root / "CrushLUStaging").write_bytes(b"https://crush.lu crushlu://auth")
        with self.assertRaises(verify.InvalidBuild):
            verify.check_app(self.root, "14.1")

    def test_rejects_universal_ipad_and_missing_device_families(self):
        for family in ([1, 2], [2], []):
            with self.subTest(family=family), self.assertRaisesRegex(
                verify.InvalidBuild, "iPhone only"
            ):
                self.make_product(self.root, UIDeviceFamily=family)
                verify.check_app(self.root, "14.1")
        self.make_product(self.root)
        path = self.root / "Info.plist"
        info = plistlib.loads(path.read_bytes())
        del info["UIDeviceFamily"]
        path.write_bytes(plistlib.dumps(info))
        with self.assertRaisesRegex(verify.InvalidBuild, "iPhone only"):
            verify.check_app(self.root, "14.1")

    def test_requires_exact_staging_host_and_no_live_host(self):
        self.make_product(self.root)
        for strings in (
            b"https://test.crush.lu.example",
            b"https://test.crush.lu\0https://crush.lu",
            b"https://test.crush.lu\0https://www.crush.lu/",
        ):
            with self.subTest(strings=strings), self.assertRaises(verify.InvalidBuild):
                (self.root / "CrushLUStaging").write_bytes(
                    strings + b"\0crushluiosstaging"
                )
                verify.check_app(self.root, "14.1")

    def test_signed_ipa_requires_original_profile(self):
        def fake_mac_tool(*args):
            if args[0] == "ditto":
                app = Path(args[-1]) / "Payload/CrushLUStaging.app"
                app.mkdir(parents=True)
                self.make_product(app)
                (app / "embedded.mobileprovision").write_bytes(b"staging profile")
            elif args[:2] == ("codesign", "--display"):
                self.assertIn("--xml", args)
                return plistlib.dumps(self.entitlements)

        with patch.object(verify, "run", side_effect=fake_mac_tool):
            verify.check_ipa("app.ipa", "14.1", self.profile_file)
            self.profile_file.write_bytes(b"wrong profile")
            with self.assertRaises(verify.InvalidBuild):
                verify.check_ipa("app.ipa", "14.1", self.profile_file)
