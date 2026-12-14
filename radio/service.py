"""The few requests the radio makes to the ACE Music service (docs/API.md)."""

from __future__ import annotations

import json
import urllib.error
import urllib.request

ADDRESS = "http://127.0.0.1:23765"
RATE = 48_000
FRAME = 8  # Bytes of one stereo float32 sample.
LONGEST_RANGE = 30 * RATE
TIMEOUT = 60


class ServiceError(Exception):
    """The service answered with an error, or did not answer (`status` is then None)."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class Service:
    def __init__(self, address: str = ADDRESS):
        self.address = address.rstrip("/")

    def open(self, path: str, body: dict | None = None):
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.address + path, data=data, headers={"Content-Type": "application/json"})
        try:
            return urllib.request.urlopen(request, timeout=TIMEOUT)
        except urllib.error.HTTPError as error:
            try:
                message = json.load(error)["error"]
            except (ValueError, KeyError, TypeError):
                message = str(error)
            raise ServiceError(message, error.code) from error
        except OSError as error:
            raise ServiceError(str(getattr(error, "reason", error))) from error

    def call(self, path: str, body: dict | None = None) -> dict:
        try:
            with self.open(path, body) as reply:
                return json.load(reply)
        except (OSError, ValueError) as error:
            raise ServiceError(str(error)) from error

    def info(self) -> dict:
        return self.call("/api/info")

    def shutdown(self) -> None:
        """Ask the service to stop its models and itself. It answers until they have ended."""
        self.call("/api/shutdown", {})

    def workspace(self, name: str) -> str:
        """The ID of the library workspace with this name, made when there is none."""
        for library in (lambda: self.call("/api/library"), lambda: self.create_workspace(name)):
            for entry in library()["workspaces"]:
                if entry["name"] == name:
                    return entry["id"]
        raise ServiceError(f"Could not create the workspace {name}")

    def create_workspace(self, name: str) -> dict:
        return self.call("/api/library", {"action": "create_workspace", "name": name})

    def create(self, request: dict) -> str:
        return self.call("/api/sessions", request)["id"]

    def events(self, session: str, since: int) -> dict:
        return self.call(f"/api/sessions/{session}/events?since={since}")

    def stop(self, session: str) -> None:
        self.call(f"/api/sessions/{session}/stop", {})

    def update(self, session: str, **entry) -> None:
        self.call(f"/api/sessions/{session}/song", entry)

    def pcm(self, session: str, start: int, end: int) -> bytes:
        """Samples start to end as the model wrote them.

        `mix=preview` gives the same level while the song is written and after it, so the gain
        is the radio's alone and does not change halfway through a song.
        """
        parts = []
        while start < end:
            stop = min(end, start + LONGEST_RANGE)
            try:
                with self.open(f"/api/sessions/{session}/pcm?start={start}&end={stop}&mix=preview") as reply:
                    part = reply.read()
            except OSError as error:
                raise ServiceError(str(error)) from error
            if len(part) != (stop - start) * FRAME:
                raise ServiceError("The service sent an incomplete audio range")
            parts.append(part)
            start = stop
        return b"".join(parts)
