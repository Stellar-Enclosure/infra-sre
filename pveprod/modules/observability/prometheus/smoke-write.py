#!/usr/bin/env python3
"""Verify Prometheus receives a test sample and its exemplar over remote write."""

import json
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from smoke_telegram import check_target, forward, get


def varint(value):
    encoded = bytearray()
    while value > 127:
        encoded.append((value & 127) | 128)
        value >>= 7
    encoded.append(value)
    return bytes(encoded)


def protobuf(field, wire_type, payload):
    key = varint((field << 3) | wire_type)
    payload = varint(payload) if wire_type == 0 else payload
    return key + (varint(len(payload)) if wire_type == 2 else b"") + payload


def label(field, key, value):
    return protobuf(field, 2, protobuf(1, 2, key.encode()) + protobuf(2, 2, value.encode()))


def snappy_literal(payload):
    length = len(payload) - 1
    if length < 60:
        header = bytes([length << 2])
    else:
        size = (length.bit_length() + 7) // 8
        header = bytes([(59 + size) << 2]) + length.to_bytes(size, "little")
    return varint(len(payload)) + header + payload


def post(base, payload):
    request = urllib.request.Request(base + "/api/v1/write", data=payload, headers={
        "Content-Encoding": "snappy",
        "Content-Type": "application/x-protobuf",
        "X-Prometheus-Remote-Write-Version": "0.1.0",
    })
    try:
        with urllib.request.urlopen(request, timeout=6) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


def main():
    check_target()
    timestamp = time.time()
    milliseconds = int(timestamp * 1000)
    trace_id = uuid.uuid4().hex
    metric = "cnpl_stage12_remote_write_acceptance"
    value = struct.pack("<d", 1.0)
    sample = protobuf(1, 1, value) + protobuf(2, 0, milliseconds)
    exemplar = label(1, "trace_id", trace_id) + protobuf(2, 1, value) + protobuf(3, 0, milliseconds)
    timeseries = label(1, "__name__", metric) + protobuf(2, 2, sample) + protobuf(3, 2, exemplar)
    payload = snappy_literal(protobuf(1, 2, timeseries))
    with forward("prometheus", 9090) as prometheus:
        rejected = post(prometheus, b"invalid")
        if rejected != 400:
            raise SystemExit(f"Malformed write should return 400, got {rejected}")
        received = post(prometheus, payload)
        if received != 204:
            raise SystemExit(f"Remote write should return 204, got {received}")
        series = json.loads(get(prometheus, "/api/v1/query?" + urllib.parse.urlencode({"query": metric})))
        if series["status"] != "success" or series["data"]["result"][0]["value"][1] != "1":
            raise SystemExit("Remote-written sample was not queryable")
        query = urllib.parse.urlencode({"query": metric, "start": timestamp - 10, "end": timestamp + 10})
        matches = json.loads(get(prometheus, "/api/v1/query_exemplars?" + query))
        if matches["status"] != "success" or not any(
            result["labels"].get("trace_id") == trace_id for item in matches["data"] for result in item["exemplars"]
        ):
            raise SystemExit("Remote-written exemplar was not queryable")
        targets = json.loads(get(prometheus, "/api/v1/targets"))["data"]
        if targets["activeTargets"] or targets["droppedTargets"]:
            raise SystemExit("Prometheus still has scrape targets")
        print("Remote write: malformed 400, valid 204, metric and exemplar readback matched, zero scrape targets")


if __name__ == "__main__":
    main()
