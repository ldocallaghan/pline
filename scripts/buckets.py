"""Create the artefact and backup buckets in the local S3 store."""

import base64
import json
import subprocess

import boto3


def secret(ns: str, name: str, key: str) -> str:
    out = subprocess.check_output(["kubectl", "-n", ns, "get", "secret", name, "-o", "json"])
    return base64.b64decode(json.loads(out)["data"][key]).decode()


def client():
    return boto3.client(
        "s3",
        endpoint_url="http://127.0.0.1:8333",
        aws_access_key_id=secret("plumbline", "plumbline-s3-credentials", "AWS_ACCESS_KEY_ID"),
        aws_secret_access_key=secret("plumbline", "plumbline-s3-credentials", "AWS_SECRET_ACCESS_KEY"),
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
