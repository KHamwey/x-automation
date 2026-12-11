"""S3-compatible inbox. SigV4 is implemented here so the channel does not
need boto3. Cloudflare R2's free tier is the $0 bucket; any other endpoint
works the same way.
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timezone
from typing import Iterable
from urllib.parse import quote, urlparse
from xml.etree import ElementTree

EMPTY_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def _hmac(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()


def signing_key(secret: str, date_stamp: str, region: str, service: str = "s3") -> bytes:
    key = _hmac(("AWS4" + secret).encode("utf-8"), date_stamp)
    key = _hmac(key, region)
    key = _hmac(key, service)
    return _hmac(key, "aws4_request")


def canonical_uri(path: str) -> str:
    if not path.startswith("/"):
        path = "/" + path
    segments = [quote(part, safe="-_.~") for part in path.split("/")[1:]]
    return "/" + "/".join(segments)


def canonical_query(params: Iterable[tuple[str, str]]) -> str:
    encoded = [
        (quote(key, safe="-_.~"), quote(value, safe="-_.~"))
        for key, value in params
    ]
    encoded.sort()
    return "&".join(f"{key}={value}" for key, value in encoded)


def canonical_request(
    method: str,
    uri: str,
    query: str,
    headers: dict[str, str],
    payload_hash: str = EMPTY_SHA256,
) -> tuple[str, str]:
    signed = sorted(key.lower() for key in headers)
    lowered = {key.lower(): " ".join(value.strip().split()) for key, value in headers.items()}
    # Each header line already ends in a newline. The canonical request
    # inserts one more newline before the signed-header list.
    header_block = "".join(f"{key}:{lowered[key]}\n" for key in signed)
    request = (
        f"{method.upper()}\n{uri}\n{query}\n"
        f"{header_block}\n{';'.join(signed)}\n{payload_hash}"
    )
    return request, ";".join(signed)


def authorization(
    *,
    method: str,
    uri: str,
    query: str,
    headers: dict[str, str],
    access_key: str,
    secret_key: str,
    region: str,
    amz_date: str,
    payload_hash: str = EMPTY_SHA256,
) -> str:
    request, signed_headers = canonical_request(method, uri, query, headers, payload_hash)
    date_stamp = amz_date[:8]
    scope = f"{date_stamp}/{region}/s3/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            scope,
            hashlib.sha256(request.encode("utf-8")).hexdigest(),
        ]
    )
    signature = hmac.new(
        signing_key(secret_key, date_stamp, region),
        string_to_sign.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )


def signed_get_headers(
    *,
    url: str,
    access_key: str,
    secret_key: str,
    region: str,
    now: datetime | None = None,
    extra_headers: dict[str, str] | None = None,
) -> dict[str, str]:
    moment = now or datetime.now(timezone.utc)
    amz_date = moment.strftime("%Y%m%dT%H%M%SZ")
    parsed = urlparse(url)
    headers = {
        "host": parsed.netloc,
        "x-amz-date": amz_date,
        "x-amz-content-sha256": EMPTY_SHA256,
    }
    for key, value in (extra_headers or {}).items():
        headers[key.lower()] = value
    # object_url already percent-encodes the path. Encode only a raw path.
    uri = parsed.path or "/"
    if " " in uri:
        uri = canonical_uri(uri)
    auth = authorization(
        method="GET",
        uri=uri,
        query=parsed.query,
        headers=headers,
        access_key=access_key,
        secret_key=secret_key,
        region=region,
        amz_date=amz_date,
    )
    headers["Authorization"] = auth
    return headers


def object_url(endpoint: str, bucket: str, key: str, query: list[tuple[str, str]] | None = None) -> str:
    base = endpoint.rstrip("/")
    path = canonical_uri(f"/{bucket}/{key}" if key else f"/{bucket}")
    url = base + path
    if query:
        url += "?" + canonical_query(query)
    return url


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_list_objects(xml_text: str) -> list[tuple[str, int]]:
    root = ElementTree.fromstring(xml_text)
    found: list[tuple[str, int]] = []
    for element in root.iter():
        if local_name(element.tag) != "Contents":
            continue
        key = ""
        size = 0
        for child in list(element):
            name = local_name(child.tag)
            if name == "Key":
                key = child.text or ""
            elif name == "Size" and child.text:
                size = int(child.text)
        if key and not key.endswith("/"):
            found.append((key, size))
    return found


def list_is_truncated(xml_text: str) -> str | None:
    root = ElementTree.fromstring(xml_text)
    truncated = False
    token = None
    for element in root.iter():
        name = local_name(element.tag)
        if name == "IsTruncated" and (element.text or "").lower() == "true":
            truncated = True
        elif name == "NextContinuationToken" and element.text:
            token = element.text
    if truncated and token:
        return token
    return None
