#!/usr/bin/env python3
"""Check every provider, including the example. No account or network needed."""
import ast
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]
ISO = b"ISO"
ID = {"id": "7"}
NAMED = dict(ID, name="example")
GROUPS = {
    "servers": {"servers": {}, "server": ID, "find": {"word": "example"}},
    "disks": {"disks": ID, "format_disk": NAMED},
    "power": {"state": ID, "power": dict(ID, on=False), "boot_order": dict(ID, order=["HDD"])},
    "media": {"upload": {"key": "x.iso", "file": "x.iso", "sha256": hashlib.sha256(ISO).hexdigest()}, "stored": {}, "attach": dict(ID, key="x.iso"),
              "attached": ID, "detach": ID, "delete_media": {"key": "x.iso"}},
    "snapshots": {"snapshots": ID, "snapshot": dict(NAMED, description="", online=True), "snapshot_problems": dict(ID, online=True),
                  "revert": NAMED, "delete_snapshot": NAMED},
    "rescue": {"rescue": ID, "rescue_on": ID, "rescue_off": ID},
    "reinstall": {"reinstall_ready": ID, "reinstall": dict(ID, start={"cloud-init": "#!/bin/bash\n", "ignition": "{}", "public": "ssh-ed25519 AAAA"})},
    "create": {"offers": {}, "create": dict(name="example", offer="small", place="here", user_data="", ssh_key=""), "delete": ID},
}
KINDS = ("sign-in", "not-found", "busy", "refused", "away", "not-able")


def need(ok, what):
    if not ok:
        raise ValueError(what)


def read(path):
    """Just this YAML. One key per line, plain words, and lists on one line. Field records use JSON spelling."""
    data = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, sep, value = line.partition(": ")
        need(sep and key not in data, "missing colon or duplicate key " + key)
        value = value.strip()
        if value.startswith(('"', "{", "[")) and '"' in value:
            parsed, end = json.JSONDecoder().raw_decode(value)
            tail, value = value[end:].strip(), parsed
            need(not tail or tail.startswith("#"), "check " + key)
        else:
            value = value.partition(" #")[0].strip()
            if re.fullmatch(r"\[\s*[a-z]+(\s*,\s*[a-z]+)*\s*\]", value):
                value = [v.strip() for v in value[1:-1].split(",")]
            elif value.startswith(("[", "{")) or value in ("true", "false", "null") or value.isdecimal():
                value = json.loads(value)
        data[key] = value
    return data


def text(s):
    return isinstance(s, str) and bool(s.strip())


def manifest(folder):
    path = folder / "provider.yaml"
    need(path.is_file(), "missing provider.yaml")
    d = read(path)
    keys = set("name title version kind status sign_in fields ids iso can api".split())
    need(set(d) - {"reinstall"} == keys, "missing or unknown fields " + ", ".join(sorted(set(d) ^ keys)))
    need(d["name"] == folder.name, "name must match the folder")
    need(text(d["title"]), "missing title")
    need(text(d["version"]) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", d["version"]), "use a version like 1.0.0")
    need(d["kind"] in ("hosting", "storage", "machines"), "unknown kind")
    need(d["status"] in ("ready", "untested", "planned"), "unknown status")
    need(d["sign_in"] in ("keys", "code"), "unknown sign_in")
    fields, can = d["fields"], d["can"]
    need(isinstance(fields, list) and bool(fields) == (d["sign_in"] == "keys"), "only sign_in keys needs fields")
    seen = set()
    for f in fields:
        need(isinstance(f, dict) and set(f) == {"key", "title", "secret", "help"}, "wrong sign-in fields")
        need(all(text(f[k]) for k in ("key", "title", "help")) and isinstance(f["secret"], bool), "check the sign-in field values")
        need(f["key"] not in seen, "duplicate sign-in field")
        seen.add(f["key"])
    need(isinstance(can, list) and all(text(g) and g in GROUPS for g in can) and len(set(can)) == len(can), "check can")
    try:
        need(text(d["ids"]) and re.compile(d["ids"]).groups == 0, "check ids")
    except re.error:
        need(False, "check ids")
    iso = d["iso"]
    if d["kind"] == "hosting":
        need(isinstance(iso, dict) and set(iso) == {"way", "how", "cost"} and all(isinstance(v, str) for v in iso.values()), "check iso")
        need(len(iso["way"]) <= 50 and (not iso["way"] or iso["way"].startswith("ISO ")), "iso: way is at most 50 characters and starts with ISO")
        need(all(len(iso[k]) <= 140 and (not iso[k] or iso[k].endswith(".")) for k in ("how", "cost")) and iso["how"], "iso: how and cost are sentences")
        need(iso["way"] or not iso["cost"], "iso: no way, no cost")
        # Where it was read, and when: a company changes this without telling anybody.
        above = path.read_text(encoding="utf-8").split("\niso: ")[0].rpartition("\n")[2]
        need(re.fullmatch(r"# https://\S+.*, read \d{4}-\d\d-\d\d", above), "iso: name the page and the day above it")
    else:
        need(iso is None, "iso is for hosting")
    if "reinstall" in d:        # what the question before a reinstall says besides, such as a cost
        need("reinstall" in can and text(d["reinstall"]) and len(d["reinstall"]) <= 140 and d["reinstall"].endswith("."), "reinstall is a sentence")
    addresses = d["api"] if isinstance(d["api"], list) else [d["api"]]
    for address in addresses:
        need(text(address) and not re.search(r"\s", address), "check api")
        u = urllib.parse.urlsplit(address)
        need(u.scheme in ("https", "http") and u.hostname and u.username is None and u.port != 0, "check api")
    return d


def run(program):
    """Run one question in a fresh working folder. Catch accidental writes even when a library opens the file."""
    here = Path.cwd()

    class Environment:
        def __getitem__(self, *_):
            sys.exit("provider read the environment")

        get = __iter__ = __len__ = __contains__ = __getattr__ = __getitem__

    def inside(path):
        if not isinstance(path, (str, bytes)) or not Path(os.fsdecode(path)).resolve().is_relative_to(here):
            sys.exit("provider wrote outside its working folder")

    def audit(event, args):
        if event == "open" and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
            inside(args[0])
        if event in ("os.remove", "os.mkdir", "os.rmdir", "os.chmod", "os.chown", "os.truncate", "os.utime", "os.rename", "os.link", "os.symlink"):
            inside(args[0])
            if event in ("os.rename", "os.link", "os.symlink"):
                inside(args[1])
        if event in ("os.system", "subprocess.Popen", "os.exec", "os.posix_spawn"):
            sys.exit("cannot check another process")
        if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
            raise OSError("no network in the check")

    os.environ = os.environb = Environment()
    sys.addaudithook(audit)
    runpy.run_path(program, run_name="__main__")


def ask(program, question):
    with tempfile.TemporaryDirectory() as work:
        if question["do"] == "upload":
            (Path(work) / "x.iso").write_bytes(ISO)
        result = subprocess.run([sys.executable, "-I", "-B", "-S", __file__, "--run", str(program.resolve())],
                                input=json.dumps(question) + "\n", text=True, capture_output=True, timeout=5, cwd=work, env={})
    need(result.returncode == 0 and not result.stderr, result.stderr.strip() or "provider failed")
    lines = [json.loads(line) for line in result.stdout.splitlines()]
    need(lines and all(isinstance(line, dict) and len(line) == 1 for line in lines), "expected one object per line")
    for line in lines[:-1]:
        need(text(line.get("say")) or text(line.get("made")) or isinstance(line.get("token"), dict), "expected say, made or token before the answer")
    answer = lines[-1]
    if "ok" not in answer:
        e = answer.get("error")
        need(isinstance(e, dict) and set(e) == {"kind", "text"} and e["kind"] in KINDS and text(e["text"]), "expected ok or error")
    return answer


def calls(function):
    """The methods of its own object that a function calls."""
    return {c.func.attr for c in ast.walk(function) if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
            and isinstance(c.func.value, ast.Name) and c.func.value.id == "self"}


def waits(body, methods, seen):
    """Check direct waits and unconditional helpers on the simple paths used by providers."""
    for stmt in body:
        if isinstance(stmt, ast.Raise):
            return True
        if isinstance(stmt, ast.If):
            left = waits(stmt.body, methods, seen)
            right = waits(stmt.orelse, methods, seen)
            if left is False or right is False:
                return False
            if left and right:
                return True
            continue
        if isinstance(stmt, (ast.Expr, ast.Assign, ast.Return)):
            call = stmt.value
            if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                    and isinstance(call.func.value, ast.Name) and call.func.value.id == "self"):
                name = call.func.attr
                if name in methods and name not in seen and (name.startswith(("_wait", "_await"))
                        or waits(methods[name].body, methods, seen | {name})):
                    return True
        if any(isinstance(n, ast.Return) for n in ast.walk(stmt)):
            return False
    return None  # Falls through to the next statement without waiting.


def habits(tree):
    for scope in ast.walk(tree):
        if not isinstance(scope, (ast.Module, ast.ClassDef)):
            continue
        methods = {}
        for node in scope.body:
            if isinstance(node, ast.FunctionDef):
                need(node.name not in methods, "duplicate method " + node.name)
                methods[node.name] = node
        if "create" in methods:
            need(waits(methods["create"].body, methods, {"create"}),
                 "create returns before the server is there: call a _wait or _await method")
        if "find" in methods:
            # A fleet records the ID. A name can change or be given twice.
            first = min((node for node in ast.walk(methods["find"]) if isinstance(node, ast.If)), key=lambda node: node.lineno, default=None)
            found = first and any(isinstance(node, ast.Return) and node.value and "server" in calls(node.value) for node in first.body)
            need(found, "find looks for a server's ID first: return self.server(...) for it")


def folder(path):
    d = manifest(path)
    program = path / "provider.py"
    if d["status"] == "planned":
        programs = [f for f in path.iterdir() if f.is_file() and f.name != "provider.yaml"
                    and (f.stem == "provider" or f.suffix == ".py" or os.access(f, os.X_OK))]
        need(not d["can"] and not programs, "planned providers have no program and offer nothing")
        return
    need(program.is_file(), "missing provider.py")
    # A branch that runs only after a real login may never be reached below.
    environment = {"environ", "environb", "getenv", "getenvb"}
    tree = ast.parse(program.read_bytes(), str(program))
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            need(node.attr not in environment, "provider reads the environment")
        if isinstance(node, ast.ImportFrom) and node.module == "os":
            need(not any(a.name in environment for a in node.names), "provider imports the environment")
    habits(tree)
    # Ask about omitted groups too. Missing credentials still distinguish a method from an unknown one.
    always = {"sign_in": {f["key"]: "example" for f in d["fields"]}, "account": {}}
    for group, methods in {"always": always, **GROUPS, "unknown": {"unknown_method": {}}}.items():
        for method, args in methods.items():
            answer = ask(program, {"do": method, "args": args, "token": {}, "api": "http://127.0.0.1:1"})
            knows = answer.get("error", {}).get("kind") != "not-able"
            need(knows == (group == "always" or group in d["can"]), "can disagrees with " + method)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--run"]:
        run(sys.argv[2])
    else:
        for path in sorted(ROOT.iterdir()):
            if path.is_dir() and not path.name.startswith(".") and path.name not in ("tests", "__pycache__"):
                if path.name == "_given" and all(f.suffix == ".md" for f in path.iterdir()):
                    continue
                try:
                    folder(path)
                except (ValueError, OSError, SyntaxError, subprocess.TimeoutExpired) as e:
                    sys.exit("%s: %s" % (path.name, e))
                print(path.name, "ok")
