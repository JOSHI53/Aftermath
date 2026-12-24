"""A stand-in Docker engine: answers on a socket, and a `docker` command that changes it."""

import json
import os
import socketserver
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler
from urllib.parse import unquote, urlparse

from .support import BASE, BIN, write

SOCKET, STATE = BASE + "/docker.sock", BASE + "/docker.json"

_CLI = r'''#!%s -IS
import json, sys, time
path, args = %r, sys.argv[1:]
state = json.load(open(path))
words = [a for a in args if not a.startswith("-")]
def note(): state["events"].append(time.time())
if args[0] == "run":
    name = args[args.index("--name") + 1]
    image = words[-1] if ":" in words[-1] else words[-1] + ":latest"
    if not any(image in i["RepoTags"] for i in state["images"]):
        state["images"].append({"Id": "sha256:" + image, "RepoTags": [image], "Size": 300000000})
    volume = "f" * 64
    state["volumes"].append({"Name": volume, "CreatedAt": time.time()})
    state["containers"].append({"Id": "id-" + name, "Names": ["/" + name], "Image": image, "State": "running", "Created": time.time(),
                                "Ports": [{"PublicPort": 5433}], "Mounts": [{"Type": "volume", "Name": volume}], "Labels": {}})
elif args[0] == "rm":
    gone = [c for c in state["containers"] if c["Names"][0][1:] in words]
    state["containers"] = [c for c in state["containers"] if c not in gone]
    volumes = {m["Name"] for c in gone for m in c["Mounts"]}
    state["volumes"] = [v for v in state["volumes"] if v["Name"] not in volumes]
elif args[0] == "rmi":
    used = {c["Image"] for c in state["containers"]}
    if used & set(words):
        sys.exit("Error response from daemon: conflict: image is being used by a container")
    state["images"] = [i for i in state["images"] if not set(i["RepoTags"]) & set(words)]
elif args[:2] == ["volume", "create"]:
    state["volumes"].append({"Name": words[-1], "CreatedAt": time.time()})
elif args[:2] == ["volume", "rm"]:
    state["volumes"] = [v for v in state["volumes"] if v["Name"] not in words]
note()
json.dump(state, open(path, "w"))
'''


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        with open(STATE) as handle:
            state = json.load(handle)
        url = urlparse(self.path)
        parts = unquote(url.path).strip("/").split("/")
        if url.path == "/events":
            since = float(dict(p.split("=", 1) for p in url.query.split("&"))["since"])
            body = "\n".join(json.dumps({"time": e}) for e in state["events"] if e >= since)
        elif url.path == "/containers/json":
            body = json.dumps(state["containers"])
        elif url.path == "/images/json":
            body = json.dumps(state["images"])
        elif url.path == "/volumes":
            body = json.dumps({"Volumes": state["volumes"]})
        elif url.path == "/networks":
            body = json.dumps(state["networks"])
        elif parts[0] == "containers" and any(c["Id"] == parts[1] for c in state["containers"]):
            body = json.dumps({"SizeRw": 5000000})
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *_):
        pass

    def address_string(self):
        return "socket"


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def start(case, **state):
    """Run the engine for one test."""
    write(STATE, json.dumps(dict({"containers": [], "images": [], "volumes": [], "networks": [{"Name": "bridge", "Id": "b"}], "events": []}, **state)))
    if os.path.exists(SOCKET):
        os.unlink(SOCKET)
    server = _Server(SOCKET, _Handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    os.environ["DOCKER_HOST"] = "unix://" + SOCKET
    write(BIN + "/docker", _CLI % (sys.executable, STATE))
    os.chmod(BIN + "/docker", 0o755)

    def end():
        os.environ["DOCKER_HOST"] = "unix:///nonexistent/docker.sock"
        server.shutdown()
        server.server_close()
        os.unlink(SOCKET)

    case.addCleanup(end)


def state():
    with open(STATE) as handle:
        return json.load(handle)
