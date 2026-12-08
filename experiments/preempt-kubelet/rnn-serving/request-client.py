#!/usr/bin/env python3

"""
Sends gRPC requests (helloworld.Greeter/SayHello) to a set of Knative services
through the Kourier internal gateway. Each service is retried until its first
successful response (a reply containing "output:") or until the global timeout expires.

Output: one CSV row per attempt
    service, attempt, send_ns, recv_ns, status, output, detail

Exit code: 0 if every service answered successfully, 1 otherwise.
"""

import argparse
import asyncio
import csv
import sys
import time

import grpc

METHOD = "/helloworld.Greeter/SayHello"
OUTPUT_MARKER = "output:"
OUTPUT_END = " | "
DETAIL_MAX_LENGTH = 200


def parse_args():
    """
    Retrieves the input arguments of the script
    """
    parser = argparse.ArgumentParser(description="First successful response probe for Knative services")
    parser.add_argument("-g", dest="gateway", required=True, help="Kourier internal gateway address (IP:PORT)")
    parser.add_argument("-o", dest="output", required=True, help="output CSV file")
    parser.add_argument("-t", dest="timeout", type=float, required=True, help="global timeout (s)")
    parser.add_argument("-i", dest="interval", type=float, default=100, help="interval between attempts (ms)")
    parser.add_argument("-r", dest="request_timeout", type=float, default=60, help="single request timeout (s)")
    parser.add_argument("hosts", nargs="+", help="service hosts (<ksvc>.<namespace>.svc.cluster.local)")
    return parser.parse_args()


def decode_reply(data):
    """
    Decodes a serialized HelloReply: field 1 (message) is encoded as
    tag 0x0A, length as a varint, then the UTF-8 text
    """
    if len(data) == 0 or data[0] != 0x0A:
        return None
    length = 0
    shift = 0
    pos = 1
    while pos < len(data):
        byte = data[pos]
        pos += 1
        length |= (byte & 0x7F) << shift
        shift += 7
        if byte & 0x80 == 0:
            break
    return data[pos:pos + length].decode(errors="replace")


def extract_output(message):
    """
    Returns the generated strings of the reply (e.g. "['Yanter']"), None if missing
    """
    if message is None:
        return None
    start = message.find(OUTPUT_MARKER)
    if start == -1:
        return None
    start += len(OUTPUT_MARKER)
    end = message.find(OUTPUT_END, start)
    if end == -1:
        return message[start:].strip()
    return message[start:end].strip()


async def probe(host, args, deadline_ns, rows):
    """
    Retries a single service until its first successful response or the global deadline
    """
    service = host.split(".")[0]

    # The authority selects the Knative route inside Kourier
    channel = grpc.aio.insecure_channel(args.gateway, options=[("grpc.default_authority", host)])

    # Raw bytes in and out: an empty HelloRequest is an empty message,
    # the relay generates the function input by itself
    call = channel.unary_unary(METHOD, request_serializer=None, response_deserializer=None)

    attempt = 0
    success = False
    while time.time_ns() < deadline_ns:
        attempt += 1
        send_ns = time.time_ns()
        remaining = (deadline_ns - send_ns) / 1e9
        try:
            response = await call(b"", timeout=min(args.request_timeout, remaining))
            recv_ns = time.time_ns()
            message = decode_reply(response)
            output = extract_output(message)
            if output is not None:
                rows.append([service, attempt, send_ns, recv_ns, "OK", output, ""])
                success = True
                break
            detail = (message or response.decode(errors="replace"))[:DETAIL_MAX_LENGTH]
            rows.append([service, attempt, send_ns, recv_ns, "BAD_RESPONSE", "", detail])
        except grpc.aio.AioRpcError as e:
            recv_ns = time.time_ns()
            detail = (e.details() or "")[:DETAIL_MAX_LENGTH]
            rows.append([service, attempt, send_ns, recv_ns, e.code().name, "", detail])
        await asyncio.sleep(args.interval / 1000)

    await channel.close()
    return success


async def run(args):
    deadline_ns = time.time_ns() + int(args.timeout * 1e9)
    rows = []
    results = await asyncio.gather(*(probe(host, args, deadline_ns, rows) for host in args.hosts))

    rows.sort(key=lambda r: (r[0], r[1]))
    with open(args.output, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["service", "attempt", "send_ns", "recv_ns", "status", "output", "detail"])
        writer.writerows(rows)

    if all(results):
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(asyncio.run(run(parse_args())))
