"""Verify the signed Android artifact before distributing it to staging testers."""

import argparse
import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

from verify_firebase import InvalidConfig, firebase_values

PACKAGE = "lu.crush.app.staging"
PROJECT = "project-2dcadfa2-93e4-4d72-8a8"
APP_ID = "1:297130634516:android:82e4a162a68a458a9ca601"
SIGNER = "86ba49d8e765bee4bc6f78cc8510733b139df375d526dad4b8f4d1157304de9e"
CONFIG = Path(__file__).parent / "app/src/release/google-services.json"
FLUTTER_CONFIG = (
    Path(__file__).parents[2] / "app/android/app/src/staging/google-services.json"
)
AAPT = "aapt2.exe" if os.name == "nt" else "aapt2"


def build_tools():
    home = Path.home()
    roots = [
        os.environ.get("ANDROID_HOME"),
        os.environ.get("ANDROID_SDK_ROOT"),
        home / "AppData/Local/Android/Sdk",
        home / "Library/Android/sdk",
        home / "Android/Sdk",
    ]
    for root in filter(None, roots):
        versions = [
            path
            for path in (Path(root) / "build-tools").glob("*")
            if re.fullmatch(r"\d+\.\d+\.\d+", path.name)
            and (path / AAPT).is_file()
            and (path / "lib/apksigner.jar").is_file()
        ]
        if versions:
            return max(versions, key=lambda p: tuple(map(int, p.name.split("."))))
    raise InvalidConfig("Android SDK build tools are missing.")


def run(*args):
    # Keep resource dumps (including Firebase API keys) out of job logs.
    result = subprocess.run(args, capture_output=True, timeout=60, check=True)
    return result.stdout.decode("utf-8", errors="replace").splitlines()


def check_signer(lines):
    digests = {
        s.split()[-1].lower() for s in lines if "certificate SHA-256 digest:" in s
    }
    if "Number of signers: 1" not in lines or digests != {SIGNER}:
        raise InvalidConfig("Unexpected APK signer.")


def check_manifest(badging, tree, code):
    package = next((line for line in badging if line.startswith("package:")), "")
    attrs = dict(re.findall(r"(\w+)='([^']*)'", package))
    labels = {s.partition(":")[2] for s in badging if s.startswith("application-label")}
    if (
        attrs.get("name") != PACKAGE
        or not re.fullmatch(r"[1-9][0-9]{0,9}", code)
        or attrs.get("versionCode") != code
        or not attrs.get("versionName", "").endswith("-staging")
        or labels != {"'Crush (Staging)'"}
        or any(line.startswith("application-debuggable") for line in badging)
    ):
        raise InvalidConfig("Wrong Android package, version, label or build type.")
    # Exclude browser package queries, which also contain a data element.
    application = "\n".join(tree).partition("E: application ")[2]
    routes = []
    for node in re.split(r"(?m)^\s*E: ", application):
        if node.startswith("data "):
            data = dict(re.findall(r':(\w+)\([^)]+\)="([^"]+)"', node))
            # A path only narrows the link of its filter.
            if not data or set(data) - {"path", "pathPrefix", "pathPattern"}:
                routes.append(data)
    # More than one filter may use the site's address.
    expected = (
        {"scheme": "https", "host": "test.crush.lu"},
        {"scheme": "crushlustaging", "host": "auth"},
    )
    if any(route not in expected for route in routes) or any(
        route not in routes for route in expected
    ):
        raise InvalidConfig("Unexpected app link or authentication callback.")


def check_firebase(resources, config=CONFIG):
    values = firebase_values(config, PROJECT, package=PACKAGE)
    if values[2] != APP_ID:
        raise InvalidConfig("Wrong staging Firebase app.")
    names = ("project_id", "gcm_defaultSenderId", "google_app_id", "google_api_key")
    dump = "\n".join(resources)
    for name, value in zip(names, values):
        entries = re.findall(
            rf'(?m)^\s*resource \S+ string/{name}\n\s*\(\) "([^"]+)"$', dump
        )
        if entries != [value]:
            raise InvalidConfig("Missing or incorrect compiled Firebase setting.")


def check_dex(apk):
    with ZipFile(apk) as archive:
        dex = b"".join(
            archive.read(name)
            for name in archive.namelist()
            if re.fullmatch(r"classes\d*\.dex", name)
        )
    # Each short ASCII string in a DEX file has a one-byte length and trailing NUL.
    required = (
        b"https://test.crush.lu",
        b"https://test.crush.lu/en/dashboard/?source=android_app",
        b"crushlustaging://auth",
    )
    if not all(bytes([len(s)]) + s + b"\0" in dex for s in required) or re.search(
        rb"https?://(?:(?:www\.)?crush\.lu|10\.0\.2\.2)|crushlu(?:local)?://|http://test\.crush\.lu",
        dex,
    ):
        raise InvalidConfig("APK does not exclusively target staging.")


def check_flutter(apk):
    # Dart code is not in the DEX files. The compiler leaves out the servers of
    # the other flavors (mobile/app/lib/src/config.dart).
    with ZipFile(apk) as archive:
        code = [
            archive.read(name)
            for name in archive.namelist()
            if re.fullmatch(r"lib/[^/]+/libapp\.so", name)
        ]
    if not code or any(
        not re.search(rb"https://test\.crush\.lu", part)
        or re.search(rb"https?://(?:crush\.lu|10\.0\.2\.2)", part)
        for part in code
    ):
        raise InvalidConfig("APK does not exclusively target staging.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apk", type=Path)
    parser.add_argument("--version-code", required=True)
    parser.add_argument(
        "--flutter", action="store_true", help="the APK is built from mobile/app"
    )
    args = parser.parse_args(argv)
    apk = args.apk.resolve()
    try:
        tools = build_tools()
        signer = tools / "lib/apksigner.jar"
        check_signer(
            run("java", "-jar", signer, "verify", "--verbose", "--print-certs", apk)
        )
        check_manifest(
            run(tools / AAPT, "dump", "badging", apk),
            run(tools / AAPT, "dump", "xmltree", "--file", "AndroidManifest.xml", apk),
            args.version_code,
        )
        check_firebase(
            run(tools / AAPT, "dump", "resources", apk),
            FLUTTER_CONFIG if args.flutter else CONFIG,
        )
        if args.flutter:
            check_flutter(apk)
        else:
            check_dex(apk)
        digest = hashlib.sha256(apk.read_bytes()).hexdigest()
    except InvalidConfig as error:
        sys.exit(str(error))
    except Exception:
        sys.exit("Could not verify the staging APK, signature or Firebase settings.")
    print(f"Verified staging APK SHA-256 {digest}")


if __name__ == "__main__":
    main()
