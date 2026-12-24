"""Talks to Docker (or a compatible engine) over its local socket.

Running the `docker` command takes about 30 ms a time and several would be
needed. One request to the socket takes one or two.
"""

import json
import os
import re
import time

from .paths import HOME

KINDS = ("container", "image", "volume", "network")
LABELS = {"container": "Docker container", "image": "Docker image", "volume": "Docker volume", "network": "Docker network"}


def socket_path():
    """The engine's socket, or None when Docker isn't running here."""
    host = os.environ.get("DOCKER_HOST")
    if host:
        return host[7:] if host.startswith("unix://") and os.path.exists(host[7:]) else None
    candidates = [_context_socket(), "/var/run/docker.sock", HOME + "/.docker/run/docker.sock", HOME + "/.orbstack/run/docker.sock",
                  HOME + "/.colima/default/docker.sock", HOME + "/.rd/docker.sock",
                  "/run/user/%d/docker.sock" % (os.getuid() if hasattr(os, "getuid") else 0),
                  "/run/user/%d/podman/podman.sock" % (os.getuid() if hasattr(os, "getuid") else 0)]
    for path in candidates:
        if path and os.path.exists(path):
            return path
    return None


def _context_socket():
    name = os.environ.get("DOCKER_CONTEXT")
    base = os.environ.get("DOCKER_CONFIG") or HOME + "/.docker"
    try:
        if not name:
            with open(base + "/config.json") as handle:
                name = json.load(handle).get("currentContext")
        if not name or name == "default":
            return None
        # The folders are named after a hash of the name. Reading them is quicker than loading hashlib.
        for folder in os.listdir(base + "/contexts/meta"):
            with open("%s/contexts/meta/%s/meta.json" % (base, folder)) as handle:
                context = json.load(handle)
            if context.get("Name") == name:
                host = context["Endpoints"]["docker"]["Host"]
                return host[7:] if host.startswith("unix://") else None
        return None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def request(path, timeout=1.5, sock=None):
    """GET a path from the engine. Returns parsed JSON, or None on any failure."""
    sock = sock or socket_path()
    if not sock:
        return None
    try:
        import _socket as socket  # what `socket` is built on, for a fraction of its loading time
    except ImportError:
        import socket

    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    connection.settimeout(timeout)
    try:
        connection.connect(sock)
        connection.sendall(("GET %s HTTP/1.0\r\nHost: docker\r\n\r\n" % path).encode())
        chunks, deadline = [], time.monotonic() + timeout
        while time.monotonic() < deadline:
            chunk = connection.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
    except OSError:
        return None
    finally:
        connection.close()
    head, _, body = b"".join(chunks).partition(b"\r\n\r\n")
    if b" 200 " not in head.split(b"\r\n", 1)[0]:
        return None
    if b"transfer-encoding: chunked" in head.lower():
        body = _dechunk(body)
    text = body.decode("utf-8", "replace").strip()
    if not text:
        return []
    try:
        return json.loads(text)
    except ValueError:
        try:
            return [json.loads(line) for line in text.splitlines() if line.strip()]
        except ValueError:
            return None


def _quote(text, safe=""):
    """Percent-encode for a URL. Loading urllib for this would cost 5 ms on every hook."""
    return "".join(c if c.isalnum() and c.isascii() or c in "-._~" + safe else "".join("%%%02X" % b for b in c.encode()) for c in text)


def _dechunk(body):
    out = b""
    while body:
        size, _, rest = body.partition(b"\r\n")
        try:
            count = int(size.split(b";")[0], 16)
        except ValueError:
            break
        if not count:
            break
        out += rest[:count]
        body = rest[count + 2:]
    return out


def _seconds(value):
    """Docker writes times as numbers or as RFC 3339 text."""
    if isinstance(value, (int, float)):
        return float(value)
    match = re.match(r"(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)(?:\.\d+)?(Z|[+-]\d\d:\d\d)?", str(value or ""))
    if not match:
        return None
    import calendar

    seconds = calendar.timegm(tuple(int(g) for g in match.groups()[:6]) + (0, 0, 0))
    zone = match.group(7)
    if zone and zone != "Z":
        sign = -1 if zone[0] == "-" else 1
        seconds -= sign * (int(zone[1:3]) * 3600 + int(zone[4:6]) * 60)
    return float(seconds)


def changed_since(when):
    """Did the engine create or delete anything since then? None when unknown."""
    filters = '{"type":["container","image","volume","network"],"event":["create","destroy","pull","tag","untag","delete","import","load"]}'
    events = request("/events?since=%.9f&until=%.9f&filters=%s" % (when - 1, time.time(), _quote(filters)))
    if events is None:
        return None
    if isinstance(events, dict):
        events = [events]
    # The engine remembers a limited number of events; assume the worst near it.
    return bool(events)


def listing():
    """Everything the engine holds: {kind: {id: info}}. None when it isn't running."""
    sock = socket_path()
    if not sock:
        return None
    containers = request("/containers/json?all=1", sock=sock)
    if not isinstance(containers, list):
        return None
    out = {k: {} for k in KINDS}
    for item in containers:
        if not isinstance(item, dict) or "Id" not in item:
            continue
        labels = item.get("Labels") or {}
        names = item.get("Names") or ["/" + item["Id"][:12]]
        out["container"][item["Id"]] = {
            "name": min(names, key=len).lstrip("/"), "image": item.get("Image", ""), "state": item.get("State", ""),
            "born": _seconds(item.get("Created")), "project": labels.get("com.docker.compose.project"),
            "ports": sorted({p["PublicPort"] for p in item.get("Ports") or [] if p.get("PublicPort")}),
            "volumes": [m["Name"] for m in item.get("Mounts") or [] if m.get("Type") == "volume" and m.get("Name")],
        }
    for item in _list(request("/images/json", sock=sock)):
        tags = [t for t in item.get("RepoTags") or [] if t != "<none>:<none>"]
        out["image"][item["Id"]] = {"name": ", ".join(sorted(tags)) or "untagged", "tags": tags, "size": item.get("Size") or 0, "born": None}
    volumes = request("/volumes", sock=sock)
    for item in _list(volumes.get("Volumes") if isinstance(volumes, dict) else None):
        labels = item.get("Labels") or {}
        out["volume"][item["Name"]] = {
            "name": item["Name"], "born": _seconds(item.get("CreatedAt")), "project": labels.get("com.docker.compose.project"),
            "anonymous": bool(re.match(r"^[0-9a-f]{64}$", item["Name"])),
        }
    for item in _list(request("/networks", sock=sock)):
        if item.get("Name") in ("bridge", "host", "none"):
            continue
        labels = item.get("Labels") or {}
        out["network"][item["Id"]] = {"name": item["Name"], "born": _seconds(item.get("Created")), "project": labels.get("com.docker.compose.project")}
    return out


def _list(value):
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def exists(kind, identifier):
    """Is this exact object still there? None when the engine can't be reached."""
    if not socket_path():
        return None
    path = {"container": "/containers/%s/json", "image": "/images/%s/json", "volume": "/volumes/%s", "network": "/networks/%s"}[kind]
    if request(path % _quote(identifier, safe=":")) is not None:
        return True
    return False if request("/_ping") is not None or request("/version") is not None else None


def container_size(identifier):
    """Bytes the container itself wrote, on top of its image."""
    info = request("/containers/%s/json?size=1" % identifier, timeout=3)
    return int(info.get("SizeRw") or 0) if isinstance(info, dict) else 0
