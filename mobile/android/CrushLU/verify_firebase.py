"""Fail the Play release if Firebase client settings are missing or still fake."""

import argparse
import json
import re
import sys
from pathlib import Path
from zipfile import ZipFile

PACKAGE = "lu.crush.app"
RESOURCES = "base/resources.pb"
PLACEHOLDER = re.compile(r"dummy|placeholder|replace[_-]?me|your[_-]?api[_-]?key", re.I)


class InvalidConfig(Exception):
    """Only fixed, non-sensitive messages may be printed by the release job."""


def firebase_values(path, expected_project, package=PACKAGE):
    config = json.loads(path.read_text(encoding="utf-8-sig"))
    info = config["project_info"]
    project = info["project_id"]
    sender = info["project_number"]
    if project != expected_project or not re.fullmatch(
        r"[a-z][a-z0-9-]{4,28}[a-z0-9]", project
    ):
        raise InvalidConfig("Wrong Firebase project.")
    if sender == "1234567890" or not re.fullmatch(r"[1-9][0-9]{5,14}", sender):
        raise InvalidConfig("Invalid Firebase sender ID.")

    clients = [
        client
        for client in config["client"]
        if client["client_info"]["android_client_info"]["package_name"] == package
    ]
    if len(clients) != 1:
        raise InvalidConfig("Expected exactly one matching Android client.")
    app_id = clients[0]["client_info"]["mobilesdk_app_id"]
    key = clients[0]["api_key"][0]["current_key"]
    if not re.fullmatch(rf"1:{sender}:android:[a-f0-9]{{16,64}}", app_id):
        raise InvalidConfig("Invalid Firebase Android app ID or sender mismatch.")
    if not re.fullmatch(r"AIza[A-Za-z0-9_-]{35}", key):
        raise InvalidConfig("Invalid Firebase Android API key.")
    if PLACEHOLDER.search(project) or PLACEHOLDER.search(key):
        raise InvalidConfig("Placeholder Firebase configuration.")
    return project, sender, app_id, key


def check_bundle(path, values):
    with ZipFile(path) as bundle:
        if bundle.namelist().count(RESOURCES) != 1:
            raise InvalidConfig("Expected one base resource table in the bundle.")
        resources = bundle.read(RESOURCES)
    # AAPT2 String.value is protobuf field 1, length-delimited. All four
    # validated ASCII values are shorter than 128 bytes (one-byte lengths).
    # Substring checks would accept a prefix, e.g. a different project ID or
    # a sender number that appears only inside the Firebase app ID.
    for value in values:
        if b"\x0a" + bytes([len(value)]) + value.encode("ascii") not in resources:
            raise InvalidConfig("Bundle is missing an exact Firebase client value.")
    if any(
        marker in resources
        for marker in (
            b"dummy-project-id",
            b"dummy_api_key_value",
            b"1:1234567890:android:",
            b"\x0a\x0a1234567890",
        )
    ):
        raise InvalidConfig("Bundle contains placeholder Firebase resources.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("--project-id", required=True)
    parser.add_argument("--bundle", type=Path)
    args = parser.parse_args()
    try:
        values = firebase_values(args.config, args.project_id)
        if args.bundle:
            check_bundle(args.bundle, values)
    except InvalidConfig as error:
        sys.exit(str(error))
    except Exception:
        # Parser and archive exceptions can include data from the input.
        sys.exit("Cannot read Firebase configuration or Android bundle.")
    print("Firebase release checks passed.")


if __name__ == "__main__":
    main()
