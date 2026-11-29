"""Create the artefact and backup buckets in the local S3 store."""

import base64
import configparser
import json
import subprocess

import boto3


def secret(ns: str, name: str, key: str) -> str:
    out = subprocess.check_output(["kubectl", "-n", ns, "get", "secret", name, "-o", "json"])
    return base64.b64decode(json.loads(out)["data"][key]).decode()


def client():
    creds = configparser.ConfigParser()
    creds.read_string(secret("plumbline", "plumbline-s3-credentials", "credentials"))
    return boto3.client(
        "s3",
        endpoint_url="http://127.0.0.1:8333",
        aws_access_key_id=creds["default"]["aws_access_key_id"],
        aws_secret_access_key=creds["default"]["aws_secret_access_key"],
        region_name="us-east-1",
    )


def main() -> None:
    s3 = client()
    have = {b["Name"] for b in s3.list_buckets().get("Buckets", [])}
    for bucket in ("plumbline-artefacts", "plumbline-backups"):
        if bucket not in have:
            s3.create_bucket(Bucket=bucket)
        print("bucket", bucket)


if __name__ == "__main__":
    main()
