#!/usr/bin/env python3
"""Minimal RTMP server/client probe for the liveHub push path.

No third-party dependency: the server implements the RTMP v3 handshake and
just enough chunk/AMF0 handling to accept one ffmpeg publisher. The client
mirrors ``broadcast_director.streamer.play()`` so a successful probe proves
the real push path can reach an RTMP endpoint.

Usage:
    python3 scripts/rtmp_probe.py serve --port 1935
    python3 scripts/rtmp_probe.py push  --port 1935 --seconds 5
"""
from __future__ import annotations

import argparse
import os
import socket
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

CHUNK_SIZE = 128
HANDSHAKE_SIZE = 1536
WINDOW_ACK = 5_000_000
BANDWIDTH = 5_000_000
MSG_SET_CHUNK_SIZE = 1
MSG_ACK = 3
MSG_USER_CONTROL = 4
MSG_WINDOW_ACK = 5
MSG_SET_BANDWIDTH = 6
MSG_AUDIO = 8
MSG_VIDEO = 9
MSG_AMF0_DATA = 18
MSG_AMF0_COMMAND = 20
EXPECTED_COMMANDS = frozenset({
    "connect", "createStream", "publish", "releaseStream",
    "FCPublish", "FCUnpublish", "getStreamLength", "deleteStream",
})


class RtmpError(RuntimeError):
    """RTMP handshake or protocol violation with actionable context."""


class RtmpEof(RtmpError):
    """Publisher closed the connection; normal at the end of a probe."""


@dataclass
class Message:
    msg_type: int
    stream_id: int
    timestamp: int
    payload: bytes


@dataclass
class Stats:
    messages: int = 0
    audio: int = 0
    video: int = 0
    data: int = 0
    first_ts: int = 0
    last_ts: int = 0
    publishing: bool = False
    published: bool = False

    def add(self, msg: Message) -> None:
        self.messages += 1
        if msg.msg_type == MSG_AUDIO:
            self.audio += 1
        elif msg.msg_type == MSG_VIDEO:
            self.video += 1
        elif msg.msg_type == MSG_AMF0_DATA:
            self.data += 1
        else:
            return
        if self.first_ts == 0:
            self.first_ts = msg.timestamp
        self.last_ts = msg.timestamp

    def ok(self) -> bool:
        return self.published and (self.audio > 0 or self.video > 0)

    def summary(self) -> str:
        return (f"messages={self.messages} audio={self.audio} "
                f"video={self.video} data={self.data} "
                f"ts=[{self.first_ts},{self.last_ts}] "
                f"published={self.published} ok={self.ok()}")


class BufferedSocket:
    """Exact-length reader over a blocking socket."""

    def __init__(self, conn: socket.socket) -> None:
        self._conn = conn
        self._buf = bytearray()

    def read(self, size: int) -> bytes:
        while len(self._buf) < size:
            chunk = self._conn.recv(65536)
            if not chunk:
                raise RtmpEof("publisher disconnected")
            self._buf.extend(chunk)
        out = bytes(self._buf[:size])
        del self._buf[:size]
        return out

    def send(self, data: bytes) -> None:
        try:
            self._conn.sendall(data)
        except BrokenPipeError as exc:
            raise RtmpEof("publisher closed before reply") from exc


@dataclass
class ChunkState:
    timestamp: int = 0
    delta: int = 0
    length: int = 0
    msg_type: int = 0
    stream_id: int = 0
    extended: bool = False
    received: int = 0
    payload: bytearray = field(default_factory=bytearray)


class ChunkReader:
    """Reassembles one RTMP message per call, following chunk-size changes."""

    def __init__(self, io: BufferedSocket) -> None:
        self._io = io
        self._chunk_size = CHUNK_SIZE
        self._states: dict[int, ChunkState] = {}

    def read_message(self) -> Message:
        while True:
            first = self._io.read(1)[0]
            fmt, csid = first >> 6, first & 0x3F
            if csid == 0:
                csid = 8 + self._io.read(1)[0]
            elif csid == 1:
                csid = 8 + int.from_bytes(self._io.read(2), "little")

            state = self._states.setdefault(csid, ChunkState())
            self._read_header(fmt, state)

            size = min(self._chunk_size, state.length - state.received)
            if size <= 0:
                raise RtmpError(f"invalid chunk length {state.length} on csid {csid}")
            state.payload.extend(self._io.read(size))
            state.received += size
            if state.received < state.length:
                continue

            payload = bytes(state.payload)
            state.received = 0
            state.payload = bytearray()
            if state.msg_type == MSG_SET_CHUNK_SIZE and len(payload) >= 4:
                self._chunk_size = int.from_bytes(payload[:4], "big") & 0x7FFFFFFF
            return Message(state.msg_type, state.stream_id, state.timestamp, payload)

    def _read_header(self, fmt: int, state: ChunkState) -> None:
        if fmt == 0:
            head = self._io.read(11)
            raw_ts = int.from_bytes(head[0:3], "big")
            state.length = int.from_bytes(head[3:6], "big")
            state.msg_type = head[6]
            state.stream_id = int.from_bytes(head[7:11], "little")
            state.extended = raw_ts == 0xFFFFFF
            state.timestamp = self._extended_ts(raw_ts) if state.extended else raw_ts
            state.delta = 0
            return
        if fmt == 1:
            head = self._io.read(7)
            raw_delta = int.from_bytes(head[0:3], "big")
            state.length = int.from_bytes(head[3:6], "big")
            state.msg_type = head[6]
            state.extended = raw_delta == 0xFFFFFF
            state.delta = self._extended_ts(raw_delta) if state.extended else raw_delta
            state.timestamp += state.delta
            return
        if fmt == 2:
            raw_delta = int.from_bytes(self._io.read(3), "big")
            state.extended = raw_delta == 0xFFFFFF
            state.delta = self._extended_ts(raw_delta) if state.extended else raw_delta
            state.timestamp += state.delta
            return
        if fmt == 3 and state.extended:
            state.timestamp += int.from_bytes(self._io.read(4), "big")
        elif fmt == 3 and state.length == 0:
            raise RtmpError("fmt=3 chunk without prior message state")

    def _extended_ts(self, raw: int) -> int:
        if raw != 0xFFFFFF:
            return raw
        return int.from_bytes(self._io.read(4), "big")


def amf_string(value: str) -> bytes:
    raw = value.encode("utf-8")
    return b"\x02" + len(raw).to_bytes(2, "big") + raw


def amf_number(value: float) -> bytes:
    return b"\x00" + struct.pack(">d", value)


def amf_null() -> bytes:
    return b"\x05"


def amf_object(fields: dict[str, object]) -> bytes:
    out = bytearray(b"\x03")
    for key, value in fields.items():
        raw = key.encode("utf-8")
        out += len(raw).to_bytes(2, "big") + raw
        if isinstance(value, str):
            out += amf_string(value)
        elif isinstance(value, (int, float)):
            out += amf_number(float(value))
        elif value is None:
            out += amf_null()
        else:
            raise ValueError(f"unsupported AMF0 value type: {type(value).__name__}")
    out += b"\x00\x00\x09"
    return bytes(out)


def amf_read_string(payload: bytes, pos: int) -> tuple[str, int]:
    if len(payload) < pos + 3 or payload[pos] != 0x02:
        return "", pos
    size = int.from_bytes(payload[pos + 1:pos + 3], "big")
    return payload[pos + 3:pos + 3 + size].decode("utf-8", "replace"), pos + 3 + size


def amf_read_number(payload: bytes, pos: int) -> float:
    if len(payload) < pos + 9 or payload[pos] != 0x00:
        return 0.0
    return struct.unpack(">d", payload[pos + 1:pos + 9])[0]


def command(name: str, tx: float, *args: bytes) -> bytes:
    return amf_string(name) + amf_number(tx) + b"".join(args)


def write_message(io: BufferedSocket, csid: int, stream_id: int,
                  msg_type: int, payload: bytes) -> None:
    head = (bytes([csid]) + b"\x00\x00\x00" + len(payload).to_bytes(3, "big")
            + bytes([msg_type]) + stream_id.to_bytes(4, "little"))
    io.send(head + payload[:CHUNK_SIZE])
    for offset in range(CHUNK_SIZE, len(payload), CHUNK_SIZE):
        io.send(bytes([0xC0 | csid]) + payload[offset:offset + CHUNK_SIZE])


def handshake(io: BufferedSocket) -> None:
    c0c1 = io.read(1 + HANDSHAKE_SIZE)
    if c0c1[0] != 3:
        raise RtmpError(f"unsupported RTMP version {c0c1[0]}")
    s1 = struct.pack(">II", 0, 0) + os.urandom(HANDSHAKE_SIZE - 8)
    io.send(b"\x03" + s1 + c0c1[1:])
    io.read(HANDSHAKE_SIZE)


def handle_command(io: BufferedSocket, msg: Message, stats: Stats) -> None:
    name, pos = amf_read_string(msg.payload, 0)
    tx = amf_read_number(msg.payload, pos)
    if name == "connect":
        props = amf_object({"fmsVer": "FMS/3,0,1,123", "capabilities": 31.0})
        info = amf_object({
            "level": "status", "code": "NetConnection.Connect.Success",
            "description": "Connection succeeded.", "objectEncoding": 0.0,
        })
        write_message(io, 3, 0, MSG_AMF0_COMMAND, command("_result", tx, props, info))
    elif name == "createStream":
        write_message(io, 3, 0, MSG_AMF0_COMMAND,
                      command("_result", tx, amf_null(), amf_number(1.0)))
    elif name == "publish":
        info = amf_object({
            "level": "status", "code": "NetStream.Publish.Start",
            "description": "Publish started.",
        })
        write_message(io, 5, msg.stream_id, MSG_AMF0_COMMAND,
                      command("onStatus", 0.0, amf_null(), info))
        stats.publishing = True
        stats.published = True
    elif name in {"releaseStream", "FCPublish", "FCUnpublish", "deleteStream"}:
        if name == "deleteStream":
            stats.publishing = False
        write_message(io, 3, 0, MSG_AMF0_COMMAND, command("_result", tx, amf_null()))
    elif name == "getStreamLength":
        write_message(io, 3, 0, MSG_AMF0_COMMAND,
                      command("_result", tx, amf_null(), amf_number(0.0)))
    elif name:
        raise RtmpError(f"unexpected AMF0 command: {name}")


def write_flv_tag(handle: BinaryIO, msg: Message) -> None:
    ts = msg.timestamp & 0xFFFFFF
    ext = (msg.timestamp >> 24) & 0xFF
    handle.write(bytes([msg.msg_type]) + len(msg.payload).to_bytes(3, "big")
                 + ts.to_bytes(3, "big") + bytes([ext]) + b"\x00\x00\x00")
    handle.write(msg.payload)
    handle.write((11 + len(msg.payload)).to_bytes(4, "big"))


def serve_client(conn: socket.socket, out_path: Path | None) -> Stats:
    io = BufferedSocket(conn)
    handshake(io)
    write_message(io, 3, 0, MSG_WINDOW_ACK, struct.pack(">I", WINDOW_ACK))
    write_message(io, 3, 0, MSG_SET_BANDWIDTH,
                  struct.pack(">IB", BANDWIDTH, 2))

    reader = ChunkReader(io)
    stats = Stats()
    handle: BinaryIO | None = None
    try:
        if out_path is not None:
            handle = out_path.open("wb")
            handle.write(b"FLV\x01\x05" + (9).to_bytes(4, "big") + (0).to_bytes(4, "big"))
        while True:
            try:
                msg = reader.read_message()
                if msg.msg_type in {MSG_ACK, MSG_USER_CONTROL, MSG_SET_BANDWIDTH}:
                    continue
                if msg.msg_type == MSG_AMF0_COMMAND:
                    handle_command(io, msg, stats)
                    continue
                stats.add(msg)
                if handle is not None and msg.msg_type in {MSG_AUDIO, MSG_VIDEO, MSG_AMF0_DATA}:
                    write_flv_tag(handle, msg)
            except RtmpEof:
                break
    finally:
        if handle is not None:
            handle.close()
    return stats


def run_server(args: argparse.Namespace) -> int:
    """循环接受 publisher，断开后可重连；Ctrl-C 优雅退出。"""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind((args.host, args.port))
    server.listen(5)
    print(f"[server] listening rtmp://{args.host}:{args.port}{args.path} "
          f"(persistent; Ctrl-C to stop)", flush=True)
    session = 0
    try:
        while True:
            try:
                server.settimeout(1.0)
                conn, addr = server.accept()
            except socket.timeout:
                continue
            session += 1
            out_path = Path(args.output) if args.output else None
            if out_path is not None and session > 1:
                out_path = out_path.with_name(f"{out_path.stem}-{session}{out_path.suffix}")
            conn.settimeout(args.timeout)
            print(f"[server] publisher #{session} {addr[0]}:{addr[1]} connected", flush=True)
            try:
                stats = serve_client(conn, out_path)
                print(f"[server] session #{session}: {stats.summary()}", flush=True)
                if out_path is not None and stats.ok():
                    print(f"[server] FLV written to {out_path}", flush=True)
            except (RtmpError, OSError, ValueError) as exc:
                print(f"[server] session #{session} FAIL: "
                      f"{type(exc).__name__}: {exc}", file=sys.stderr)
            finally:
                conn.close()
    except KeyboardInterrupt:
        print("[server] stopped", flush=True)
    finally:
        server.close()
    return 0


def make_test_source(directory: Path) -> Path:
    target = directory / "source.mp4"
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
           "-f", "lavfi", "-i", "testsrc=size=320x240:rate=15",
           "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100",
           "-t", "2", "-c:v", "libx264", "-pix_fmt", "yuv420p",
           "-c:a", "aac", str(target)]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg source generation failed: {result.stderr[-500:]}")
    return target


def run_client(args: argparse.Namespace) -> int:
    with tempfile.TemporaryDirectory(prefix="rtmp-probe-") as tmp:
        source = Path(args.input) if args.input else make_test_source(Path(tmp))
        url = f"rtmp://{args.host}:{args.port}{args.path}"
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "warning",
               "-re", "-stream_loop", "-1", "-i", str(source),
               "-c", "copy", "-f", "flv", url]
        log_path = Path(tmp) / "ffmpeg.log"
        print(f"[client] pushing {source.name} -> {url} for {args.seconds}s", flush=True)
        with log_path.open("wb") as log:
            proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT)
            try:
                code = proc.wait(timeout=args.seconds)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                code = 0
        if code not in (0, 1, 143, -15):
            print(f"[client] FAIL ffmpeg exit={code}: {log_path.read_text(errors='replace')[-600:]}",
                  file=sys.stderr)
            return 1
        print(f"[client] ffmpeg stopped (exit={code})", flush=True)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    for mode in ("serve", "push"):
        p = sub.add_parser(mode)
        p.add_argument("--host", default="127.0.0.1")
        p.add_argument("--port", type=int, default=1935)
        p.add_argument("--path", default="/live/test")
        p.add_argument("--timeout", type=int, default=30)
        if mode == "serve":
            p.add_argument("--output", default="", help="optional FLV capture path")
        else:
            p.add_argument("--seconds", type=int, default=5)
            p.add_argument("--input", default="", help="optional local media file")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        return run_server(args) if args.mode == "serve" else run_client(args)
    except (OSError, RuntimeError) as exc:
        print(f"[{args.mode}] FAIL: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
