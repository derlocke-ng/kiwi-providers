"""What a company says about a refusal reaches the person: its own sentence, never a login or what was sent."""
import http.server
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parent.parent
SECRET = "very-private-value"
HTML = b"<html>not what the documentation says</html>"
CARD = {"id": "11111111-1111-4111-8111-111111111111", "properties": {"ips": ["203.0.113.7"]}}


def as_json(answer):
    return lambda said: json.dumps(answer(said)).encode()


def aws(said):
    said = said.replace("&", "&amp;").replace("<", "&lt;")
    return ("<Response><Errors><Error><Code>UnsupportedOperation</Code><Message>%s</Message></Error></Errors></Response>" % said).encode()


# (the login, how the company writes a refusal. Contabo's description names no error body: its form is an assumption)
COMPANIES = {
    "hetzner": ({"token": SECRET}, as_json(lambda said: {"error": {"code": "invalid_input", "message": said, "details": None}})),
    "digitalocean": ({"token": SECRET}, as_json(lambda said: {"id": "unprocessable_entity", "message": said})),
    "contabo": ({"client_id": "pear", "client_secret": SECRET, "username": "ann", "password": "another-value"},
                as_json(lambda said: {"statusCode": 422, "message": [said]})),
    "ionos": ({"token": SECRET}, as_json(lambda said: {"httpStatus": 422, "messages": [{"errorCode": "100", "message": said}]})),
    "aws": ({"access_key_id": "AKIAEXAMPLE", "secret_access_key": SECRET, "region": "eu-central-1"}, aws),
}


class Refuses(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        login = self.path.endswith("/token")
        data = json.dumps({"access_token": "session-of-contabo", "expires_in": 300}).encode() if login else self.server.body
        self.send_response(200 if login else 422)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_POST = do_GET


class TestReason(unittest.TestCase):
    def setUp(self):
        self.api = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Refuses)
        threading.Thread(target=self.api.serve_forever, kwargs={"poll_interval": .01}, daemon=True).start()
        self.addCleanup(self.api.server_close)
        self.addCleanup(self.api.shutdown)
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())

    def error(self, name, login, body):
        self.api.body = body
        q = {"do": "servers", "args": {}, "token": login, "api": "http://127.0.0.1:%d" % self.api.server_port}
        r = subprocess.run([sys.executable, "-I", "-B", str(ROOT / name / "provider.py")], input=json.dumps(q) + "\n", cwd=self.tmp,
                           text=True, capture_output=True, timeout=20)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        return json.loads(r.stdout.splitlines()[-1])["error"]["text"]

    def test_the_companys_own_sentence(self):
        for name, (login, write) in COMPANIES.items():
            for said, shown in (("The project has reached its limit\nof servers.", " It said: The project has reached its limit of servers."),
                                ("Unknown field: " + "eyJ" * 30, " It said: Unknown field: …"), ("a b " * 90, " It said: " + ("a b " * 50)[:199] + "…"),
                                ("Not for " + SECRET, ""), ("Authorization: Basic abc", ""), ("Bearer abcdefghijklmnop", ""), ("", "")):
                with self.subTest(name=name, said=said[:30]):
                    text = self.error(name, login, write(said))
                    self.assertIn("422", text)
                    self.assertEqual(text.partition(".")[2], shown)

    def test_an_answer_of_another_form_leaves_the_number(self):
        for name, (login, _write) in COMPANIES.items():
            for body in (HTML, b"", b"[]", b'{"error": "x", "messages": [1]}', b"[" * 30000):
                with self.subTest(name=name, body=body[:12]):
                    text = self.error(name, login, body)
                    self.assertRegex(text, r"422\)?\.$")


class TestLoginAndNote(unittest.TestCase):
    def test_contabo_names_its_login_user(self):
        from contabo import provider
        record = {"instanceId": 7, "name": "vmi7", "displayName": "pear", "status": "running", "diskMb": 1024, "ramMb": 4096, "defaultUser": "admin"}
        self.assertEqual(provider.Contabo({})._describe(record)["login"], "admin")

    def test_ionos_says_that_a_server_has_no_network_card(self):
        from unittest import mock
        from ionos import provider
        client = provider.Ionos({"token": SECRET})
        for cards, want in (([], ([], {"note": provider.NO_CARD})), ([CARD], (["203.0.113.7"], {}))):
            with mock.patch.object(client, "_items", return_value=cards):
                self.assertEqual(client._cards(CARD["id"] + "/" + CARD["id"]), want)


if __name__ == "__main__":
    unittest.main()
