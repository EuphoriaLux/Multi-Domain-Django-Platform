"""Install the private App Store profile and check staging products before upload."""

import argparse
import os
import plistlib
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

TEAM = "C5XDPB2G33"
BUNDLE = "lu.crush.app.staging"


class InvalidBuild(ValueError):
    pass


def check_entitlements(values):
    if (
        values.get("application-identifier") != f"{TEAM}.{BUNDLE}"
        or values.get("com.apple.developer.team-identifier") != TEAM
        or values.get("aps-environment") != "production"
        or values.get("get-task-allow")
        or "com.apple.developer.associated-domains" in values
    ):
        raise InvalidBuild("Invalid staging App ID, APNs or distribution entitlements.")


def check_profile(profile, certificates):
    entitlements = profile["Entitlements"]
    check_entitlements(entitlements)
    if (
        profile["TeamIdentifier"] != [TEAM]
        or profile["ExpirationDate"] <= datetime.now(timezone.utc).replace(tzinfo=None)
        or "ProvisionedDevices" in profile
        or profile.get("ProvisionsAllDevices")
        or entitlements.get("beta-reports-active") is not True
    ):
        raise InvalidBuild("Expected an unexpired staging App Store profile.")

    # Compare complete DER certificates. Xcode requires the matching private
    # key to sign the archive and codesign verifies the exported app.
    if not set(profile["DeveloperCertificates"]).intersection(certificates):
        raise InvalidBuild("Profile does not allow the imported distribution identity.")


def run(*args):
    # Never print a decoded profile or a keychain listing to the public job log.
    return subprocess.run(args, check=True, capture_output=True, timeout=60).stdout


def install_profile(path):
    profile = plistlib.loads(run("security", "cms", "-D", "-i", path))
    pem = run("security", "find-certificate", "-a", "-p", "-c", "Apple Distribution:")
    certificates = [
        ssl.PEM_cert_to_DER_cert(block.decode("ascii"))
        for block in re.findall(
            rb"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", pem, re.S
        )
    ]
    check_profile(profile, certificates)
    name = profile["Name"]
    if not name or name.splitlines() != [name]:
        raise InvalidBuild("Invalid provisioning profile name.")
    profiles = Path.home() / "Library/Developer/Xcode/UserData/Provisioning Profiles"
    profiles.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(
        path, profiles / f"{str(UUID(profile['UUID'])).upper()}.mobileprovision"
    )
    options = {
        "method": "app-store-connect",
        "destination": "export",
        "teamID": TEAM,
        "signingStyle": "manual",
        "signingCertificate": "Apple Distribution",
        "provisioningProfiles": {BUNDLE: name},
        "manageAppVersionAndBuildNumber": False,
    }
    (path.parent / "ExportOptions.plist").write_bytes(plistlib.dumps(options))
    with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as env:
        print(f"STAGING_PROFILE={name}", file=env)


def check_app(app, build):
    info = plistlib.loads((app / "Info.plist").read_bytes())
    # XcodeGen can override the project setting with a universal iOS target.
    # Only the compiled plist tells us which devices Apple will validate.
    if info.get("UIDeviceFamily") != [1]:
        raise InvalidBuild("The staging archive must target iPhone only.")
    primary = info.get("CFBundleIcons", {}).get("CFBundlePrimaryIcon", {})
    schemes = [
        scheme
        for entry in info.get("CFBundleURLTypes", [])
        for scheme in entry["CFBundleURLSchemes"]
    ]
    if (
        info.get("CFBundleIdentifier") != BUNDLE
        or info.get("CFBundleVersion") != build
        or info.get("CFBundleDisplayName") != "Crush (Staging)"
        or primary.get("CFBundleIconName") != "AppIconStaging"
        or info.get("CrushBaseURL") != "https://test.crush.lu"
        or schemes != ["crushluiosstaging"]
        or info.get("ITSAppUsesNonExemptEncryption") is not False
    ):
        raise InvalidBuild("Wrong staging bundle, build, branding, host or callback.")
    # The Swift compiler selects the host and the authentication callback separately
    # from Info.plist. A missing CRUSH_STAGING flag must fail before distribution.
    binary = (app / info["CFBundleExecutable"]).read_bytes()
    # Match entire host names in the compiled string constants.
    origins = set(re.findall(rb"https://[A-Za-z0-9.-]+", binary))
    if (
        b"https://test.crush.lu" not in origins
        or b"crushluiosstaging" not in binary
        or origins.intersection({b"https://crush.lu", b"https://www.crush.lu"})
        or b"crushlu://auth" in binary
    ):
        raise InvalidBuild("Unexpected server or callback in the staging executable.")


def check_ipa(ipa, build, profile):
    with tempfile.TemporaryDirectory() as temp:
        run("ditto", "-x", "-k", ipa, temp)
        (app,) = (Path(temp) / "Payload").glob("*.app")
        run("codesign", "--verify", "--deep", "--strict", app)
        check_app(app, build)
        signed = run("codesign", "--display", "--entitlements", "-", "--xml", app)
        check_entitlements(plistlib.loads(signed))
        embedded = (app / "embedded.mobileprovision").read_bytes()
        if embedded != profile.read_bytes():
            raise InvalidBuild(
                "IPA was exported with a different provisioning profile."
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--install-profile", type=Path)
    mode.add_argument("--unsigned-app", type=Path)
    mode.add_argument("--ipa", type=Path)
    parser.add_argument("--build")
    args = parser.parse_args()
    if args.install_profile:
        install_profile(args.install_profile)
        return
    if not args.build:
        parser.error("--build is required when verifying a product")
    if args.ipa:
        check_ipa(
            args.ipa,
            args.build,
            Path(os.environ["RUNNER_TEMP"]) / "staging.mobileprovision",
        )
    else:
        check_app(args.unsigned_app, args.build)
    print(f"Verified {BUNDLE} build {args.build}")


if __name__ == "__main__":
    try:
        main()
    except InvalidBuild as error:
        sys.exit(str(error))
    except Exception:
        sys.exit("Could not verify the staging profile, app or signature.")
