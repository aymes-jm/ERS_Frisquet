#!/usr/bin/env python3
"""Minimal MQTT 3.1.1 broker and Tasmota sensor simulator for QEMU tests.

Only the subset needed by the firmware is implemented:
  * CONNECT / CONNACK
  * SUBSCRIBE / SUBACK (QoS 0)
  * PUBLISH QoS 0 (broker -> subscribers)
  * PINGREQ / PINGRESP
  * DISCONNECT

The simulator periodically publishes the two Tasmota SENSOR payloads
subscribed by the application.
"""

from __future__ import annotations

import argparse
import json
import socket
import struct
import threading
import time
from typing import Dict, Optional, Set, Tuple


def _encode_remaining_length(length: int) -> bytes:
    out = bytearray()
    while True:
        digit = length % 128
        length //= 128
        if length > 0:
            digit |= 0x80
        out.append(digit)
        if length == 0:
            return bytes(out)


def _recv_exact(conn: socket.socket, count: int) -> Optional[bytes]:
    data = bytearray()
    while len(data) < count:
        chunk = conn.recv(count - len(data))
        if not chunk:
            return None
        data.extend(chunk)
    return bytes(data)


def _recv_packet(conn: socket.socket) -> Optional[Tuple[int, bytes]]:
    first = _recv_exact(conn, 1)
    if first is None:
        return None
    multiplier = 1
    remaining = 0
    while True:
        raw = _recv_exact(conn, 1)
        if raw is None:
            return None
        byte = raw[0]
        remaining += (byte & 0x7F) * multiplier
        if not (byte & 0x80):
            break
        multiplier *= 128
        if multiplier > 128 * 128 * 128:
            raise ValueError("invalid MQTT remaining length")
    body = _recv_exact(conn, remaining) if remaining else b""
    if body is None:
        return None
    return first[0], body


def _topic_matches(topic_filter: str, topic: str) -> bool:
    if topic_filter == "#":
        return True
    filter_parts = topic_filter.split("/")
    topic_parts = topic.split("/")
    for i, part in enumerate(filter_parts):
        if part == "#":
            return True
        if i >= len(topic_parts):
            return False
        if part != "+" and part != topic_parts[i]:
            return False
    return len(filter_parts) == len(topic_parts)


class _Client:
    def __init__(self, conn: socket.socket, addr: Tuple[str, int]):
        self.conn = conn
        self.addr = addr
        self.client_id = ""
        self.subscriptions: Set[str] = set()
        self.send_lock = threading.Lock()


class MQTTBroker:
    def __init__(self, host: str = "0.0.0.0", port: int = 1883, verbose: bool = True):
        self.host = host
        self.port = port
        self.verbose = verbose
        self._server: Optional[socket.socket] = None
        self._stop = threading.Event()
        self._clients: Dict[int, _Client] = {}
        self._clients_lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._client_seq = 0
        self.published_count = 0

    def log(self, message: str) -> None:
        if self.verbose:
            print(f"[mqtt-broker] {message}", flush=True)

    def start(self) -> None:
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((self.host, self.port))
        server.listen(8)
        server.settimeout(0.5)
        self._server = server
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()
        self.log(f"listening on {self.host}:{self.port}")

    def stop(self) -> None:
        self._stop.set()
        if self._server:
            try:
                self._server.close()
            except OSError:
                pass
        with self._clients_lock:
            clients = list(self._clients.values())
            self._clients.clear()
        for client in clients:
            try:
                client.conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                client.conn.close()
            except OSError:
                pass
        if self._thread:
            self._thread.join(timeout=2.0)

    def _accept_loop(self) -> None:
        assert self._server is not None
        while not self._stop.is_set():
            try:
                conn, addr = self._server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self._clients_lock:
                self._client_seq += 1
                cid = self._client_seq
                client = _Client(conn, addr)
                self._clients[cid] = client
            threading.Thread(target=self._client_loop, args=(cid, client), daemon=True).start()

    def _remove_client(self, cid: int, client: _Client) -> None:
        with self._clients_lock:
            self._clients.pop(cid, None)
        try:
            client.conn.close()
        except OSError:
            pass

    def _send(self, client: _Client, data: bytes) -> bool:
        try:
            with client.send_lock:
                client.conn.sendall(data)
            return True
        except OSError:
            return False

    def _client_loop(self, cid: int, client: _Client) -> None:
        self.log(f"client connected from {client.addr[0]}:{client.addr[1]}")
        try:
            while not self._stop.is_set():
                packet = _recv_packet(client.conn)
                if packet is None:
                    break
                header, body = packet
                packet_type = header >> 4
                flags = header & 0x0F

                if packet_type == 1:  # CONNECT
                    self._handle_connect(client, body)
                elif packet_type == 3:  # PUBLISH (client -> broker)
                    self._handle_client_publish(client, flags, body)
                elif packet_type == 8:  # SUBSCRIBE
                    self._handle_subscribe(client, body)
                elif packet_type == 10:  # UNSUBSCRIBE
                    self._handle_unsubscribe(client, body)
                elif packet_type == 12:  # PINGREQ
                    self._send(client, b"\xD0\x00")
                elif packet_type == 14:  # DISCONNECT
                    break
                else:
                    self.log(f"unsupported packet type {packet_type}")
        except Exception as exc:  # keep the test broker alive
            self.log(f"client error: {exc}")
        finally:
            self.log(f"client disconnected: {client.client_id or client.addr}")
            self._remove_client(cid, client)

    def _handle_connect(self, client: _Client, body: bytes) -> None:
        idx = 0
        proto_len = struct.unpack("!H", body[idx : idx + 2])[0]
        idx += 2
        proto_name = body[idx : idx + proto_len].decode("utf-8", "replace")
        idx += proto_len
        level = body[idx]
        flags = body[idx + 1]
        idx += 4  # level, flags, keepalive (2)
        cid_len = struct.unpack("!H", body[idx : idx + 2])[0]
        idx += 2
        client.client_id = body[idx : idx + cid_len].decode("utf-8", "replace")
        self.log(
            f"CONNECT client_id={client.client_id!r} proto={proto_name} level={level} "
            f"flags=0x{flags:02x}"
        )
        self._send(client, b"\x20\x02\x00\x00")

    def _handle_subscribe(self, client: _Client, body: bytes) -> None:
        packet_id = body[:2]
        idx = 2
        granted = []
        filters = []
        while idx < len(body):
            tlen = struct.unpack("!H", body[idx : idx + 2])[0]
            idx += 2
            topic_filter = body[idx : idx + tlen].decode("utf-8", "replace")
            idx += tlen
            _qos = body[idx]
            idx += 1
            client.subscriptions.add(topic_filter)
            filters.append(topic_filter)
            granted.append(0)
        self.log(f"SUBSCRIBE client={client.client_id!r} filters={filters}")
        payload = packet_id + bytes(granted)
        self._send(client, bytes([0x90]) + _encode_remaining_length(len(payload)) + payload)

    def _handle_unsubscribe(self, client: _Client, body: bytes) -> None:
        packet_id = body[:2]
        idx = 2
        while idx < len(body):
            tlen = struct.unpack("!H", body[idx : idx + 2])[0]
            idx += 2
            topic_filter = body[idx : idx + tlen].decode("utf-8", "replace")
            idx += tlen
            client.subscriptions.discard(topic_filter)
        self.log(f"UNSUBSCRIBE client={client.client_id!r}")
        self._send(client, b"\xB0\x02" + packet_id)

    def _handle_client_publish(self, client: _Client, flags: int, body: bytes) -> None:
        qos = (flags >> 1) & 0x03
        tlen = struct.unpack("!H", body[:2])[0]
        topic = body[2 : 2 + tlen].decode("utf-8", "replace")
        idx = 2 + tlen
        packet_id = None
        if qos > 0:
            packet_id = body[idx : idx + 2]
            idx += 2
        payload = body[idx:]
        self.log(f"PUBLISH from {client.client_id!r} topic={topic!r} len={len(payload)}")
        if qos == 1 and packet_id:
            self._send(client, b"\x40\x02" + packet_id)
        self.publish(topic, payload)

    def publish(self, topic: str, payload: bytes | str) -> None:
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        topic_bytes = topic.encode("utf-8")
        body = (
            struct.pack("!H", len(topic_bytes))
            + topic_bytes
            + payload
        )
        packet = b"\x30" + _encode_remaining_length(len(body)) + body
        with self._clients_lock:
            clients = list(self._clients.values())
        for client in clients:
            if not any(_topic_matches(f, topic) for f in client.subscriptions):
                continue
            if not self._send(client, packet):
                self.log(f"send failed for client {client.client_id!r}")
            else:
                self.published_count += 1

    @property
    def connected_clients(self) -> int:
        with self._clients_lock:
            return len(self._clients)


class SensorSimulator:
    def __init__(
        self,
        broker: MQTTBroker,
        interval: float = 1.0,
        indoor_temp: float = 16.5,
        indoor_hum: float = 50.0,
        indoor_press: float = 1013.0,
        outdoor_temp: float = 5.0,
        outdoor_hum: float = 80.0,
        wind_speed: float = 3.2,
    ):
        self.broker = broker
        self.interval = interval
        self.indoor_temp = indoor_temp
        self.indoor_hum = indoor_hum
        self.indoor_press = indoor_press
        self.outdoor_temp = outdoor_temp
        self.outdoor_hum = outdoor_hum
        self.wind_speed = wind_speed
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.indoor_payload = ""
        self.wind_payload = ""

    def _build_payloads(self) -> None:
        now = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
        indoor = {
            "Time": now,
            "BME280": {
                "Temperature": self.indoor_temp,
                "Humidity": self.indoor_hum,
                "Pressure": self.indoor_press,
            },
            "TempUnit": "C",
        }
        wind = {
            "Time": now,
            "SHT3X": {
                "Temperature": self.outdoor_temp,
                "Humidity": self.outdoor_hum,
                "DewPoint": round(self.outdoor_temp - 4.0, 1),
            },
            "TX20": {
                "Speed": {
                    "Act": self.wind_speed,
                    "Avg": round(self.wind_speed * 0.8, 2),
                    "Max": round(self.wind_speed * 1.5, 2),
                },
                "Dir": {"Card": "N", "Deg": 350},
            },
            "TempUnit": "C",
            "SpeedUnit": "m/s",
        }
        self.indoor_payload = json.dumps(indoor, separators=(",", ":"))
        self.wind_payload = json.dumps(wind, separators=(",", ":"))

    def start(self) -> None:
        self._build_payloads()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2.0)

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.broker.publish("tele/LAMPESALON/SENSOR", self.indoor_payload)
            self.broker.publish("tele/WIND/SENSOR", self.wind_payload)
            self._stop.wait(self.interval)


def main() -> None:
    parser = argparse.ArgumentParser(description="Simulateur broker MQTT Tasmota")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=1883)
    parser.add_argument("--interval", type=float, default=1.0)
    args = parser.parse_args()
    broker = MQTTBroker(args.host, args.port)
    broker.start()
    sim = SensorSimulator(broker, interval=args.interval)
    sim.start()
    try:
        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        pass
    finally:
        sim.stop()
        broker.stop()


if __name__ == "__main__":
    main()
