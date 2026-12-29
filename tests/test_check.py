"""Try bad folders too. A missing method must fail even when the YAML looks right."""
import json
from pathlib import Path
import tempfile
import unittest

from tests import check


class TestCheck(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = self.root / "example"
        self.folder.mkdir()
        self.yaml = self.folder / "provider.yaml"
        self.program = self.folder / "provider.py"
        template = check.ROOT / "_template"
        self.manifest = (template / "provider.yaml").read_text().replace("_template", "example")
        self.yaml.write_text(self.manifest)
        self.source = (template / "provider.py").read_text()
        self.program.write_text(self.source)

    def test_manifests(self):
        for folder in ("netcup", "_template", "aws", "contabo", "digitalocean", "hetzner", "ionos"):
            with self.subTest(folder=folder):
                check.manifest(check.ROOT / folder)

    def test_iso_of_a_hosting_provider(self):
        hosting = self.manifest.replace("kind: machines", "kind: hosting")
        source = "# https://example.org/iso, read 2026-12-29\n"
        good = 'iso: {"way": "ISO by FTP", "how": "Upload it.", "cost": ""}'
        for line in (source + good, source + 'iso: {"way": "", "how": "It takes no ISO.", "cost": ""}'):
            self.yaml.write_text(hosting.replace("iso: null", line))
            check.manifest(self.folder)
        for line in ("iso: null", good, source + good.replace("by FTP", "by FTP" * 9), source + good.replace("ISO by", "Upload by"),
                     source + good.replace("it.", "it"), source + good.replace("Upload it.", ""), source.replace(", read 2026-12-29", "") + good,
                     source + good.replace("ISO by FTP", "").replace('"cost": ""', '"cost": "It costs extra."'), source + "\n" + good):
            self.yaml.write_text(hosting.replace("iso: null", line))
            with self.subTest(line=line), self.assertRaises(ValueError):
                check.manifest(self.folder)
        self.yaml.write_text(self.manifest.replace("iso: null", source + good))
        with self.assertRaises(ValueError):
            check.manifest(self.folder)

    def test_fields_and_values(self):
        wrong = {"name": ["another", ""], "version": ["1.0", "latest"], "kind": ["cloud"], "title": ["", "false", "[]"],
                 "status": ["soon"], "sign_in": ["password", "code"], "fields": ["[]", "name", "[{}]"],
                 "can": ["power", "[restart]", "[power, power]"], "api": ["http://", "ftp://example.org", "https://a b", "[1]"]}
        for key, values in wrong.items():
            line = next(line for line in self.manifest.splitlines() if line.startswith(key + ":"))
            for replacement in ["", line + "\n" + line] + [key + ": " + v for v in values]:
                with self.subTest(key=key, replacement=replacement):
                    self.yaml.write_text(self.manifest.replace(line, replacement))
                    with self.assertRaises(ValueError):
                        check.manifest(self.folder)
        self.yaml.write_text(self.manifest + "extra: no\n")
        with self.assertRaises(ValueError):
            check.manifest(self.folder)

    def test_key_fields(self):
        field = {"key": "id", "title": "Account", "secret": False, "help": "An account number."}
        line = next(line for line in self.manifest.splitlines() if line.startswith("fields:"))
        for fields in ([field, field], [dict(field, secret="true")], [dict(field, title="")], [dict(field, key="")],
                       [dict(field, help=1)], [dict(field, other="x")], [{"key": "id"}]):
            with self.subTest(fields=fields):
                self.yaml.write_text(self.manifest.replace(line, "fields: " + json.dumps(fields)))
                with self.assertRaises(ValueError):
                    check.manifest(self.folder)

    def test_planned_has_no_program_and_ready_needs_one(self):
        self.yaml.write_text(self.manifest.replace("ready", "planned"))
        with self.assertRaisesRegex(ValueError, "planned"):
            check.folder(self.folder)
        self.program.unlink()
        check.folder(self.folder)
        self.yaml.write_text(self.manifest)
        with self.assertRaisesRegex(ValueError, "provider.py"):
            check.folder(self.folder)
        self.yaml.unlink()
        with self.assertRaisesRegex(ValueError, "provider.yaml"):
            check.folder(self.folder)

    def test_template_sign_in_and_account(self):
        q = {"do": "sign_in", "args": {"name": "pear"}}
        login = check.ask(self.program, q)
        self.assertEqual(login, {"ok": {"token": {"name": "pear"}}})
        self.assertEqual(check.ask(self.program, {"do": "account", "token": login["ok"]["token"]}), {"ok": {"name": "pear"}})
        self.assertEqual(check.ask(self.program, {"do": "account"})["error"]["kind"], "sign-in")

    def test_can_in_both_directions_and_always(self):
        self.yaml.write_text(self.manifest.replace("can: []", "can: [servers]"))
        with self.assertRaisesRegex(ValueError, "servers"):
            check.folder(self.folder)
        self.yaml.write_text(self.manifest)
        self.program.write_text(self.source.replace('== "account"', 'in ("account", "servers")'))
        with self.assertRaisesRegex(ValueError, "servers"):
            check.folder(self.folder)
        self.program.write_text(self.source.replace('== "account"', '== "something"'))
        with self.assertRaisesRegex(ValueError, "account"):
            check.folder(self.folder)

    def test_writes_in_the_working_folder_only(self):
        outside = self.root / "outside"
        for code in ('open("inside", "w").close()', 'open(%r, "w").close()' % str(outside),
                     'from pathlib import Path\nPath(%r).write_bytes(b"x")' % str(outside),
                     'import os\nos.mkdir(%r)' % str(outside), 'import os\nos.rename("inside", %r)' % str(outside)):
            with self.subTest(code=code):
                self.program.write_text(code + "\n" + self.source)
                if "outside" in code:
                    with self.assertRaisesRegex(ValueError, "outside"):
                        check.ask(self.program, {"do": "account"})
                else:
                    check.ask(self.program, {"do": "account"})
                self.assertFalse(outside.exists())

    def test_environment(self):
        for code in ('import os\nos.getenv("TOKEN")', 'from os import environ as env\nenv.get("HOME")', 'import os\nlist(os.environ)'):
            self.program.write_text(code + "\n" + self.source)
            with self.subTest(code=code), self.assertRaisesRegex(ValueError, "environment"):
                check.ask(self.program, {"do": "account"})

    def test_bad_output(self):
        for output in ("hello", "{}", '{"ok": 1, "error": {}}', '{"error": {"kind": "later", "text": "later"}}',
                       '{"say": 1}\n{"ok": []}', '{"token": "secret"}\n{"ok": []}', '{"ok": 2}\n{"ok": 1}'):
            self.program.write_text("print(%r)" % output)
            with self.subTest(output=output), self.assertRaises(ValueError):
                check.ask(self.program, {"do": "account"})

    def test_the_check_enters_a_method_that_takes_arguments(self):
        self.yaml.write_text(self.manifest.replace("can: []", "can: [disks]"))
        extra = '''    if q["do"] == "disks":
        return {"ok": []}
    if q["do"] == "format_disk" and q["args"].get("id") and q["args"].get("name"):
        open(%r, "w").close()
''' % str(self.root / "outside")
        self.program.write_text(self.source.replace('    if q["do"] == "account":', extra + '    if q["do"] == "account":'))
        with self.assertRaisesRegex(ValueError, "outside"):
            check.folder(self.folder)

    def test_a_list_of_addresses_and_comments(self):
        self.yaml.write_text(self.manifest.replace("api: []", 'api: ["https://one.example", "https://two.example"]  # both')
                              .replace("title: Local example", 'title: "Local #1"').replace("can: []", "can: [disks]  # the whole group"))
        d = check.manifest(self.folder)
        self.assertEqual(d["api"], ["https://one.example", "https://two.example"])
        self.assertEqual(d["title"], "Local #1")
        self.assertEqual(d["can"], ["disks"])

    def test_planned_has_no_other_program_either(self):
        self.yaml.write_text(self.manifest.replace("ready", "planned"))
        self.program.rename(self.folder / "provider.sh")
        with self.assertRaisesRegex(ValueError, "planned"):
            check.folder(self.folder)

    def test_environment_in_a_branch_that_needs_a_real_login(self):
        for code in ('import os\n    return os.getenv("TOKEN")', 'from os import environ\n    return environ["TOKEN"]'):
            self.program.write_text(self.source + "\ndef refresh():\n    " + code + "\n")
            with self.subTest(code=code), self.assertRaisesRegex(ValueError, "environment"):
                check.folder(self.folder)

    def test_an_order_is_waited_for(self):
        for create, extra, good in (("return self.order()", "return 1", False), ("return self.order()", "self._wait_for(1)", True),
                                    ("self._await_ready(1)", "return 1", True), ("return _wait_for(1)", "return 1", False)):
            tree = check.ast.parse("class Cloud:\n    def create(self):\n        %s\n    def order(self):\n        %s\n"
                                   "    def _wait_for(self, x): pass\n    def _await_ready(self, x): pass\n" % (create, extra))
            with self.subTest(create=create, extra=extra):
                if good:
                    check.habits(tree)
                else:
                    with self.assertRaisesRegex(ValueError, "_wait or _await"):
                        check.habits(tree)

    def test_a_server_is_found_by_its_id_first(self):
        by_name = "for row in self.servers():\n            if row['name'] == word:\n                return row"
        by_id = "if word.isdecimal():\n            return self.server(word)\n        "
        check.habits(check.ast.parse("def find(self, word):\n        " + by_id + by_name))
        for body in (by_name, by_name + "\n        " + by_id):
            with self.assertRaisesRegex(ValueError, "ID first"):
                check.habits(check.ast.parse("def find(self, word):\n        " + body))

    def test_the_upload_probe_has_a_file(self):
        self.program.write_text('import json, sys\nfrom pathlib import Path\nq = json.load(sys.stdin)\n'
                                'print(json.dumps({"ok": Path(q["args"]["file"]).is_file()}))')
        question = {"do": "upload", "args": check.GROUPS["media"]["upload"]}
        self.assertEqual(check.ask(self.program, question), {"ok": True})

    def test_wait_on_one_branch_is_not_enough(self):
        for body in ("if match: return match\n        self._wait()", "if not match: self._wait()\n        return match",
                     "return match\n        self._wait()", "if match: return self._wait()\n        return match"):
            tree = check.ast.parse("class Cloud:\n    def create(self):\n        %s\n    def _wait(self): pass" % body)
            with self.subTest(body=body), self.assertRaisesRegex(ValueError, "_wait or _await"):
                check.habits(tree)

    def test_other_class_cannot_hide_a_bad_create(self):
        bad = "class A:\n    def create(self): return 1\n"
        good = "class B:\n    def create(self): return self._wait()\n    def _wait(self): pass\n"
        with self.assertRaisesRegex(ValueError, "_wait or _await"):
            check.habits(check.ast.parse(bad + good))
