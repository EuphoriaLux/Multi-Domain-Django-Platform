"""Upload the verified staging APK and distribute it to one Firebase group."""

import argparse
import json
import os
import re
import sys
import time
from http.client import HTTPSConnection
from pathlib import Path

HOST = "firebaseappdistribution.googleapis.com"
APP = "projects/297130634516/apps/1:297130634516:android:82e4a162a68a458a9ca601"
GROUP = "crush-android-staging"
RELEASE = re.compile(rf"{APP}/releases/([A-Za-z0-9_-]+)")
OPERATION = re.compile(rf"{RELEASE.pattern}/operations/[A-Za-z0-9_~-][A-Za-z0-9_.=~-]*")


def request(method, path, body=None, **headers):
    # A fixed HTTPS origin, with no redirects or automatic POST retries.
    connection = HTTPSConnection(
        HOST, timeout=120 if path.startswith("/upload/") else 30
    )
    try:
        headers["Authorization"] = "Bearer " + os.environ["FIREBASE_TOKEN"]
        connection.request(method, path, body, headers)
        response = connection.getresponse()
        if not 200 <= response.status < 300:
            sys.exit(f"Firebase request failed (HTTP {response.status}).")
        return json.loads(response.read() or b"{}")
    finally:
        connection.close()


def upload(apk, version_code):
    size = apk.stat().st_size
    if apk.suffix != ".apk" or not size:
        sys.exit("Expected a non-empty staging APK.")
    with apk.open("rb") as binary:
        operation = request(
            "POST",
            f"/upload/v1/{APP}/releases:upload",
            binary,
            **{
                "Content-Length": str(size),
                "Content-Type": "application/octet-stream",
                "X-Goog-Upload-Protocol": "raw",
                "X-Goog-Upload-File-Name": "app-release.apk",
            },
        )

    name = operation["name"]
    match = OPERATION.fullmatch(name)
    if not match:
        sys.exit("Unexpected Firebase upload operation.")
    for attempt in range(61):
        if operation["name"] != name or "error" in operation:
            sys.exit("Firebase rejected the staging upload.")
        if operation.get("done") is True:
            break
        if attempt == 60:
            sys.exit("Firebase upload timed out.")
        time.sleep(5)
        operation = request("GET", f"/v1/{name}")

    release = operation["response"]["release"]
    target = RELEASE.fullmatch(release["name"])
    # Pending uploads may use a dash until Firebase has assigned a release ID.
    if (
        not target
        or target[1] == "-"
        or match[1] not in ("-", target[1])
        or release["buildVersion"] != version_code
        or not release["displayVersion"].endswith("-staging")
    ):
        sys.exit("Firebase returned an unexpected app or staging version.")
    return release["name"]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apk", type=Path)
    parser.add_argument("--version-code", required=True)
    args = parser.parse_args(argv)
    if not os.environ.get("FIREBASE_TOKEN", "").strip():
        sys.exit("Missing Firebase OAuth access token.")
    if not re.fullmatch(r"[1-9][0-9]{0,9}", args.version_code):
        sys.exit("Invalid Android version code.")
    try:
        name = upload(args.apk, args.version_code)
        request(
            "POST",
            f"/v1/{name}:distribute",
            json.dumps({"groupAliases": [GROUP]}).encode(),
            **{"Content-Type": "application/json"},
        )
    except Exception:
        # Exceptions and response fields can contain credentials or signed URLs.
        sys.exit("Could not read the APK or complete the Firebase request.")
    print(f"Distributed staging build {args.version_code} to {GROUP}.")


if __name__ == "__main__":
    main()
