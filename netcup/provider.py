#!/usr/bin/env python3
"""netcup's Server Control Panel. REST API at <BASE>/scp-core/api/v1/openapi."""
import base64
import contextlib
import hashlib
import http.client
import ipaddress
import json
import mmap
import os
import re
import signal
import ssl
import sys
import time
import urllib.parse

BASE = "https://www.servercontrolpanel.de"
CLIENT_ID = "scp"
AUTH = "/realms/scp/protocol/openid-connect"
API = "/scp-core/api/v1"
HTTP_TIMEOUT = 120
TASK_SECONDS = 2
TASK_TIMEOUT = 900
CHANGED = "The install media changed during upload. Nothing was attached. Make the install media again."
# What the installer calls a disk behind each of netcup's drivers.
DEVICE_BY_DRIVER = {"VIRTIO": "/dev/vda", "VIRTIO_SCSI": "/dev/sda", "SATA": "/dev/sda", "IDE": "/dev/sda"}


def send(**line):
    print(json.dumps(line), flush=True)


class Error(Exception):
    def __init__(self, kind, text):
        super().__init__(text)
        self.kind = kind


def kind(status):
    if status >= 500 or status == 408:
        return "away"
    return {401: "sign-in", 404: "not-found", 409: "busy", 429: "busy"}.get(status, "refused")


def timeout(*_):
    raise TimeoutError()


def changed(f, ranges):
    for at, start, end in ranges:
        f.seek(start)
        while f.tell() < end:
            piece = f.read(min(65536, end - f.tell()))     # four base64 characters make three bytes
            if not piece:
                raise Error("refused", CHANGED)
            data = base64.b64decode(piece, validate=True)
            yield at, data
            at += len(data)


@contextlib.contextmanager
def media(path):
    # A control node keeps only the ranges that differ from the stock image (kiwi-server's thin.py).
    if not path.endswith(".thin"):
        with open(path, "rb") as f:
            yield f, os.fstat(f.fileno()).st_size, None
        return

    # Each range is [offset, "base64"]. Give the JSON reader the positions of the bytes.
    # One changed range alone can be 64 MiB. Read it only as the upload reaches it.
    def positions(m):
        return b"[%s,%d,%d]" % (m[1], m.start(2), m.end(2))

    with open(path, "rb") as diff:
        with mmap.mmap(diff.fileno(), 0, access=mmap.ACCESS_READ) as image:
            d = json.loads(re.sub(rb'\[\s*(\d+)\s*,\s*"([A-Za-z0-9+/=]*)"\s*\]', positions, image))
        try:
            st = os.stat(d["base"])
        except OSError:
            st = None
        if not st or [st.st_size, st.st_mtime_ns] != d["stock"]:
            raise Error("refused", "The stock image these install media were made from is gone or another one now: make them again")
        with open(d["base"], "rb") as f:
            yield f, d["size"], changed(diff, d["ranges"])


class _Told:
    """How far the upload is, every few minutes. A job that says nothing for an hour is ended."""
    EVERY = 300

    def __init__(self, f, size, ranges, say):
        self.f, self.size, self.ranges, self.say = f, size, ranges, say
        self.patch = next(ranges, None) if ranges is not None else None
        self.sent, self.last = 0, time.monotonic()
        self.digest = hashlib.sha256()

    def read(self, n):
        n = min(n, self.size - self.sent)
        data = self.f.read(n)
        if self.ranges is not None:
            data = bytearray(data.ljust(n, b"\0"))     # the new image can be longer than the stock one
            while self.patch and self.patch[0] < self.sent + n:
                at, own = self.patch
                lo, hi = max(at, self.sent), min(at + len(own), self.sent + n)
                if lo < hi:
                    data[lo - self.sent:hi - self.sent] = own[lo - at:hi - at]
                if at + len(own) > self.sent + n:
                    break
                self.patch = next(self.ranges, None)
        if len(data) != n:
            raise Error("refused", CHANGED)
        self.digest.update(data)
        self.sent += len(data)
        if data and time.monotonic() - self.last >= self.EVERY:
            self.last = time.monotonic()
            self.say("%d of %d MB uploaded" % (self.sent >> 20, self.size >> 20))
        return data


class Netcup:
    def __init__(self, token, base):
        self.base = base.rstrip("/")
        self.refresh = token.get("refresh_token")
        self.access, self.expires = None, 0
        self.secrets = list(token.values())

    def _safe(self, text):
        # A file name can repeat a token. The new one can start with the old one.
        for value in reversed(self.secrets):
            if isinstance(value, str) and value:
                text = text.replace(urllib.parse.quote(value, safe="", errors="replace"), "…").replace(value, "…")
        return text

    def _say(self, text):
        send(say=self._safe(text))

    # ---- HTTP -----------------------------------------------------------------

    def _http(self, method, url, data=None, headers=None):
        # No proxy from the environment, no redirects. A signed storage URL gets only the ISO.
        u = urllib.parse.urlsplit(url)
        local = u.hostname in ("127.0.0.1", "::1", "localhost")
        seconds = 2 if local else HTTP_TIMEOUT
        if u.scheme == "https":
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.load_default_certs()
            conn = http.client.HTTPSConnection(u.hostname, u.port, timeout=seconds, context=context)
        elif u.scheme == "http" and local:
            conn = http.client.HTTPConnection(u.hostname, u.port, timeout=seconds)
        else:
            raise Error("refused", "Check the address of the netcup API.")
        try:
            with contextlib.closing(conn):
                conn.request(method, u.path + ("?" + u.query if u.query else ""), data, headers or {})
                # A peer can send one byte just before every socket timeout. Limit the whole reply too.
                if hasattr(signal, "alarm"):
                    signal.alarm(seconds)
                with conn.getresponse() as r:
                    # Only the device flow needs an error body (authorization_pending or slow_down).
                    if method == "PUT" or r.status >= 300 and not (r.status == 400 and url == self.base + AUTH + "/token"):
                        return r.status, b""
                    return r.status, r.read()
        except (OSError, http.client.HTTPException) as e:
            path = url.split("?")[0].removeprefix(self.base + API)
            if method == "PUT":
                what = "the ISO upload"
            elif url.startswith(self.base + AUTH):
                what = "the login"
            elif path == "/servers":
                what = "the list of servers"
            elif path.startswith("/servers/"):
                sid, _, part = path.removeprefix("/servers/").partition("/")
                what = {"iso": "the ISO on ", "disks": "the disks of ", "snapshots": "the snapshots of "}.get(part, "") + "server " + sid
            elif path.startswith("/tasks/"):
                what = "the running task"
            elif path.startswith("/users/"):
                what = "the stored ISO"
            else:
                what = "the request"
            raise Error("away", "netcup did not answer for %s (%s). Please try again in a minute." % (what, type(e).__name__))
        finally:
            if hasattr(signal, "alarm"):
                signal.alarm(0)

    def _form(self, path, **fields):
        status, payload = self._http("POST", self.base + AUTH + path, urllib.parse.urlencode(fields).encode(),
                                     {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
        if status >= 500:
            raise Error("away", "netcup's login is not available just now (%d)" % status)
        try:
            return status, json.loads(payload or b"{}")
        except ValueError:
            raise Error(kind(status) if status >= 300 else "away", "netcup's login answered %d with something that is not JSON" % status)

    def _api(self, method, path, body=None, query=None, content_type="application/json"):
        url = self.base + API + path + ("?" + urllib.parse.urlencode(query) if query else "")
        headers = {"Authorization": "Bearer " + self._token(), "Accept": "application/json"}
        data = json.dumps(body).encode() if body is not None else None
        if method != "GET":      # netcup answers 400 to a POST without one, body or not
            headers["Content-Type"] = content_type
        status, payload = self._http(method, url, data, headers)
        if status >= 300:
            # An error page can repeat the request, including its headers.
            raise Error(kind(status), "netcup %s %s: %d %s" % (method, path, status, http.client.responses.get(status, "")))
        try:
            return json.loads(payload) if payload else None
        except ValueError:
            raise Error("away", "netcup answered with something that is not JSON. Please try again in a minute.")

    # ---- login ----------------------------------------------------------------

    def sign_in(self, code=None):
        if code is None:
            status, d = self._form("/auth/device", client_id=CLIENT_ID, scope="offline_access openid")
            if status != 200:
                raise Error(kind(status), "netcup refused the login: %d" % status)
            # Show only user_code. The next process needs the private device code to poll.
            return {"show": d["verification_uri_complete"], "code": {"user_code": str(d.get("user_code") or ""), "device_code": d["device_code"],
                    "interval": int(d.get("interval") or 5), "expires_at": int(time.time()) + int(d.get("expires_in") or 600)}}
        self.secrets.append(code["device_code"])
        interval = max(1, code["interval"])
        deadline = time.monotonic() + min(3600, code["expires_at"] - time.time())
        self._say("waiting for the netcup login")
        while time.monotonic() + interval <= deadline:
            time.sleep(interval)
            status, t = self._form("/token", grant_type="urn:ietf:params:oauth:grant-type:device_code",
                                   device_code=code["device_code"], client_id=CLIENT_ID)
            if status == 200:
                return {"token": self._keep(t)}
            if t.get("error") == "authorization_pending":
                continue
            if t.get("error") == "slow_down":
                interval += 5
                continue
            raise Error("sign-in" if status == 400 else kind(status), "netcup login failed: %d" % status)
        raise Error("sign-in", "the netcup login timed out: nobody confirmed it in time")

    def _keep(self, t):
        self.access, self.refresh = t["access_token"], t["refresh_token"]
        self.secrets.extend([self.access, self.refresh])
        self.expires = time.monotonic() + int(t.get("expires_in") or 300)
        return {"refresh_token": self.refresh, "at": int(time.time())}

    def _token(self):
        if self.access and time.monotonic() < self.expires - 20:
            return self.access
        if not self.refresh:
            raise Error("sign-in", "not logged in to netcup: kiwi-server vps login <network>")
        status, t = self._form("/token", grant_type="refresh_token", refresh_token=self.refresh, client_id=CLIENT_ID)
        if status in (400, 401, 403):
            raise Error("sign-in", "the netcup login has expired: log in to netcup again")
        if status != 200:
            raise Error(kind(status), "netcup refused the login: %d" % status)
        was = self.refresh
        token = self._keep(t)
        if was != self.refresh:
            send(token=token)      # even if the next request fails, the old one is spent
        return self.access

    def account(self):
        status, payload = self._http("GET", self.base + AUTH + "/userinfo",
                                     headers={"Authorization": "Bearer " + self._token(), "Accept": "application/json"})
        info = json.loads(payload or b"{}") if status == 200 else {}
        if not info.get("id"):
            raise Error(kind(status), "netcup did not say which user this is (userinfo answered %d)" % status)
        return {"id": str(info["id"])}

    # ---- servers --------------------------------------------------------------

    def _server(self, id):
        return self._api("GET", "/servers/%d" % int(id), query={"loadServerLiveInfo": "true"})

    def servers(self):
        rows = []
        for s in self._api("GET", "/servers") or []:
            d = self._server(s["id"])
            ips = [a["ip"] for a in d.get("ipv4Addresses") or []]
            if ips:
                rows.append({"id": str(d["id"]), "name": str(d.get("nickname") or d.get("name") or d["id"]), "address": ips[0],
                             "label": " · ".join(str(x) for x in (d.get("nickname"), d.get("name"), ips[0]) if x)})
        return rows

    def server(self, id):
        d = self._server(id)
        live = d.get("serverLiveInfo") or {}
        return {"id": str(d["id"]), "name": str(d.get("nickname") or d.get("name") or d["id"]),
                "addresses": [a["ip"] for a in d.get("ipv4Addresses") or []], "state": self._state(d), "arch": d.get("architecture"),
                "memory_mb": live.get("maxServerMemoryInMiB"), "raw": d,
                "disks": [{k: disk[k] for k in ("name", "size_gb", "key")} for disk in self.disks(id)]}

    def find(self, word):
        """A server by id, address, name, hostname or nickname."""
        ref = str(word)
        if ref.isdecimal():
            return self.server(int(ref))
        try:
            ipaddress.ip_address(ref)
        except ValueError:
            rows = [s for s in self._api("GET", "/servers") or [] if ref in (s.get("name"), s.get("hostname"), s.get("nickname"))]
        else:
            rows = self._api("GET", "/servers", query={"ip": ref}) or []
        if len(rows) != 1:
            raise Error("not-found", "%s names %s netcup servers" % (ref, len(rows) or "no"))
        return self.server(rows[0]["id"])

    def disks(self, id):
        # A disk can be replaced by one of the same name and size between the question and the answer.
        return [{"name": d["name"], "size_gb": d["capacityInMiB"] / 1024 if d.get("capacityInMiB") is not None else None,
                 "driver": d.get("storageDriver"), "device": DEVICE_BY_DRIVER.get(d.get("storageDriver")),
                 "key": sorted((str(k), repr(v)) for k, v in d.items())} for d in self._api("GET", "/servers/%d/disks" % id) or []]

    def format_disk(self, id, name):
        self._wait(self._api("POST", "/servers/%d/disks/%s:format" % (id, urllib.parse.quote(name, safe=""))), "formatting the disk %s" % name)

    def _state(self, server):
        state = (server.get("serverLiveInfo") or {}).get("state")
        return {"RUNNING": "on", "SHUTOFF": "off"}.get(state, state)

    def state(self, id):
        return self._state(self._server(id))

    def _wait(self, task, what, id=None, wanted=None):
        self._say(what)
        uuid = (task or {}).get("uuid")
        deadline = time.monotonic() + TASK_TIMEOUT
        while time.monotonic() < deadline:
            if uuid:
                t = self._api("GET", "/tasks/%s" % urllib.parse.quote(uuid, safe=""))
                if t["state"] in ("ERROR", "CANCELED", "ROLLBACK"):
                    raise Error("refused", "netcup: %s failed: %s" % (what, t["state"]))
                if t["state"] == "FINISHED":
                    uuid = None
            if not uuid and (wanted is None or self.state(id) == wanted):
                return
            time.sleep(TASK_SECONDS)
        raise Error("away", "netcup: %s did not finish" % what)

    def power(self, id, on):
        if not isinstance(on, bool):
            raise Error("refused", "Say whether to power the server on or off.")
        q = None if on else {"stateOption": "POWEROFF"}
        task = self._api("PATCH", "/servers/%d" % id, {"state": "ON" if on else "OFF"}, q, "application/merge-patch+json")
        wanted = "on" if on else "off"
        self._wait(task, "powering %s" % wanted, id, wanted)

    def boot_order(self, id, order):
        self._wait(self._api("PATCH", "/servers/%d" % id, {"bootorder": order}, None, "application/merge-patch+json"), "the boot order")

    # ---- ISOs -----------------------------------------------------------------

    def upload(self, key, file, sha256=None):
        with media(file) as (f, size, ranges):
            d = self._api("POST", "/users/%s/isos/%s" % (self.account()["id"], urllib.parse.quote(key, safe="")), query={"multipart": "false"})
            self._say("uploading %s (%d MB)" % (os.path.basename(file).removesuffix(".thin"), size >> 20))
            sent = _Told(f, size, ranges, self._say)
            status, _ = self._http("PUT", d["presignedUrl"], sent, {"Content-Length": str(size), "Content-Type": "application/octet-stream"})
        if status >= 300:
            raise Error(kind(status), "netcup's storage refused the ISO: %d" % status)
        if sha256 and sent.digest.hexdigest() != sha256:
            raise Error("refused", CHANGED)

    def delete_media(self, key):
        self._api("DELETE", "/users/%s/isos/%s" % (self.account()["id"], urllib.parse.quote(key, safe="")))

    def stored(self):
        return [str(x.get("key") or "") for x in self._api("GET", "/users/%s/isos" % self.account()["id"]) or [] if isinstance(x, dict)]

    def attach(self, id, key):
        self._wait(self._api("POST", "/servers/%d/iso" % id, {"userIsoName": key, "changeBootDeviceToCdrom": True}), "attaching the ISO")

    def detach(self, id):
        self._wait(self._api("DELETE", "/servers/%d/iso" % id), "detaching the ISO")

    def attached(self, id):
        d = self._api("GET", "/servers/%d/iso" % id)
        if isinstance(d, dict):
            if d.get("isoAttached") is False:
                return None
            if d.get("isoAttached") is True and isinstance(d.get("iso"), str) and d["iso"]:
                return d["iso"]
        raise Error("refused", "Cannot tell which ISO is attached to server %s. Check it at netcup." % id)

    # ---- snapshots ------------------------------------------------------------

    def snapshots(self, id):
        return sorted(self._api("GET", "/servers/%d/snapshots" % id) or [], key=lambda x: x.get("creationTime") or "")

    def snapshot_problems(self, id, online):
        found = self._api("POST", "/servers/%d/snapshots:dryrun" % id, {"onlineSnapshot": bool(online)}) or []
        return [str(x.get("message") or x.get("code") or x) for x in found if isinstance(x, dict)] if isinstance(found, list) else []

    def snapshot(self, id, name, description="", online=True):
        self._wait(self._api("POST", "/servers/%d/snapshots" % id,
                             {"name": name, "description": description or None, "onlineSnapshot": bool(online)}),
                   "the snapshot")

    def revert(self, id, name):
        self._wait(self._api("POST", "/servers/%d/snapshots/%s/revert" % (id, urllib.parse.quote(name, safe=""))),
                   "going back to the snapshot")

    def delete_snapshot(self, id, name):
        self._wait(self._api("DELETE", "/servers/%d/snapshots/%s" % (id, urllib.parse.quote(name, safe=""))),
                   "removing the snapshot")

    # ---- the rescue system -----------------------------------------------------

    def rescue(self, id):
        return self._api("GET", "/servers/%d/rescuesystem" % id) or {}

    def rescue_on(self, id):
        self._wait(self._api("POST", "/servers/%d/rescuesystem" % id), "starting the rescue system")

    def rescue_off(self, id):
        self._wait(self._api("DELETE", "/servers/%d/rescuesystem" % id), "leaving the rescue system")


def main():
    try:
        q = json.loads(sys.stdin.readline())
        client = Netcup(q.get("token", {}), q.get("api") or BASE)
        method, args = q["do"], q.get("args", {})
        if method.startswith("_") or method not in vars(Netcup):
            raise Error("not-able", "netcup makes no servers over its API: rent it there first" if method in ("create", "offers", "delete")
                        else "netcup cannot do that.")
        if "id" in args:
            if not str(args["id"]).isdecimal():
                raise Error("refused", "Give the number of the netcup server.")
            args["id"] = int(args["id"])
        send(ok=getattr(client, method)(**args))
    except Error as e:
        send(error={"kind": e.kind, "text": client._safe(str(e))})
    except OSError:
        send(error={"kind": "refused", "text": "Cannot read the install media. Check the file."})
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
        send(error={"kind": "refused", "text": "Check the question and the answer from netcup."})


if __name__ == "__main__":
    if hasattr(signal, "alarm"):
        signal.signal(signal.SIGALRM, timeout)
    main()
