"""Namespaced EC2 and STS Query replies, one signed POST per operation."""
import base64
import hashlib
import http.client
import time
import unittest
import urllib.parse
import xml.etree.ElementTree as ET
from unittest import mock

from aws import provider
from tests import check
from tests.cloud import Cloud, ECHO, Handler, SECRET, SESSION

SID = "i-1234567890abcdef0"
OTHER = "i-abcdef12"
NEW = "i-11111111"
TYPE = "t3.micro"
REGION = "eu-central-1"
IMAGE = "ami-12345678"
VOLUME = "vol-12345678"
SNAP = "snap-12345678"
TASK = "replacevol-0123456789abcdef0"
LOGIN = dict(access_key_id="AKIDEXAMPLE", secret_access_key=SECRET, session_token=SESSION, region=REGION, image_id=IMAGE)
CREATE = dict(name="new", offer=TYPE, place=REGION, ssh_key="existing", user_data="#cloud-config\nname: α + &")
IDENTITY = dict(Account="123456789012", Arn="arn:aws:iam::123456789012:user/test", UserId="AIDATEST")


def xml(tag, fields):
    def fill(node, value):
        if isinstance(value, dict):
            for key, child in value.items():
                fill(ET.SubElement(node, key), child)
        elif isinstance(value, list):
            for child in value:
                fill(ET.SubElement(node, "item"), child)
        else:
            node.text = str(value)

    root = ET.Element(tag, xmlns="https://ec2.amazonaws.com/doc/2016-11-15/")
    fill(root, fields)
    return ET.tostring(root)


def instance(sid, name):
    return dict(instanceId=sid, instanceType=TYPE, instanceState={"name": "running"}, architecture="x86_64",
                ipAddress="192.0.2.1", privateIpAddress="10.0.0.1", dnsName="fruit.example",
                networkInterfaceSet=[dict(ipv6AddressesSet=[{"ipv6Address": "2001:db8::1"}])],
                rootDeviceName="/dev/sda1", rootDeviceType="ebs", tagSet=[{"key": "Name", "value": name}],
                blockDeviceMapping=[dict(deviceName="/dev/sda1", ebs=dict(volumeId=VOLUME, deleteOnTermination="false"))])


def snapshot(sid, name, key):
    return dict(snapshotId=key, volumeId=VOLUME, description="root", status="completed", startTime="2026-12-29",
                tagSet=[{"key": "Name", "value": name}, {"key": "kiwi:instance", "value": sid}])


class AwsHandler(Handler):
    def respond(self, raw):
        s = self.server
        params = dict(urllib.parse.parse_qsl(raw.decode(), keep_blank_values=True))
        action = params.pop("Action", "")
        s.calls.append((action, params))
        identity = action == "GetCallerIdentity"
        if (self.command != "POST" or self.path != "/" or not self.headers["Content-Type"].startswith(
                "application/x-www-form-urlencoded") or params.pop("Version", "") != ("2011-06-15" if identity else "2016-11-15")):
            return self.reply(400)
        headers = {k: self.headers[k] for k in ("Host", "Content-Type", "X-Amz-Date")}
        if self.headers.get("X-Amz-Security-Token"):
            headers["X-Amz-Security-Token"] = self.headers["X-Amz-Security-Token"]
        signature = provider.sign(LOGIN["access_key_id"], SECRET, REGION, "sts" if identity else "ec2", headers, raw)
        if self.headers.get("Authorization") != signature or headers.get("X-Amz-Security-Token") != s.session:
            return self.reply(403, xml("ErrorResponse", {"Error": {"Code": "InvalidClientTokenId", "Message": ECHO}}))
        if action == "DescribeInstances" and "InstanceId.1" in params and self.failure("DescribeOne"):
            return
        if self.failure(action):
            return
        if s.bad is not None:
            return self.reply(200, s.bad)
        if s.error == action:
            return self.reply(s.status, xml("Response", {"Errors": {"Error": {"Code": s.code, "Message": ECHO}}}))

        def answer(**fields):
            self.reply(200, xml(action + "Response", fields))

        def page(key, items):
            offset = int(params.get("NextToken", 0))
            fields = {key: items[offset:offset + 1]}
            if offset + 1 < len(items):
                fields["nextToken"] = str(offset + 1)
            answer(**fields)

        if identity:
            return answer(GetCallerIdentityResult=IDENTITY)
        if action == "DescribeInstances":
            items = s.instances
            if "InstanceId.1" in params:
                items = [i for i in items if i["instanceId"] == params["InstanceId.1"]]
                if s.states:
                    s.record["instanceState"]["name"] = s.states.pop(0)
            return page("reservationSet", [dict(instancesSet=[item]) for item in items])
        if action == "DescribeInstanceTypes":
            types = [dict(instanceType=t, memoryInfo=dict(sizeInMiB=mb),
                          processorInfo={"supportedArchitectures": [arch]})
                     for t, mb, arch in [(TYPE, 1024, "x86_64"), ("t4g.micro", 1024, "arm64")]]
            if "InstanceType.1" in params:
                types = [i for i in types if i["instanceType"] == params["InstanceType.1"]]
            return page("instanceTypeSet", types)
        if action == "DescribeImages":
            return page("imagesSet", [dict(imageId=IMAGE, architecture="x86_64", rootDeviceName="/dev/sda1",
                                           blockDeviceMapping=[dict(deviceName="/dev/sda1", ebs={"volumeSize": 12})])])
        if action == "DescribeVolumes":
            return page("volumeSet", [dict(volumeId=v, size=20) for k, v in params.items() if k.startswith("VolumeId.")])
        if action in ("StartInstances", "StopInstances", "TerminateInstances"):
            state = {"StartInstances": "running", "StopInstances": "stopped", "TerminateInstances": "shutting-down"}[action]
            if not s.states:
                s.record["instanceState"]["name"] = state
            return answer(instancesSet=[dict(instanceId=params["InstanceId.1"], currentState=dict(name=s.change or state))])
        if action == "RunInstances":
            token = params["ClientToken"]
            if token in s.refused:
                return self.reply(400, xml("Response", {"Errors": {"Error": {"Code": s.refused[token], "Message": ECHO}}}))
            s.rented.add(token)
            if not s.hidden and NEW not in [i["instanceId"] for i in s.instances]:
                s.instances.append(dict(instance(NEW, params["TagSpecification.1.Tag.1.Value"]), clientToken=token))
            if s.lost:
                return
            return answer(instancesSet=[dict(instanceId=NEW, instanceState={"name": getattr(s, "launch", "pending")})])
        if action == "DescribeSnapshots":
            if "SnapshotId.1" in params:
                rows = [row for row in s.snaps if row["snapshotId"] == params["SnapshotId.1"]]
                if s.snap_states:
                    rows[0]["status"] = s.snap_states.pop(0)
                return page("snapshotSet", rows)
            return page("snapshotSet", s.snaps)
        if action == "CreateSnapshot":
            snap = snapshot(params["TagSpecification.1.Tag.2.Value"], params["TagSpecification.1.Tag.1.Value"], SNAP)
            s.snaps.append(snap)
            return answer(snapshotId=SNAP, status="pending")
        if action == "CreateReplaceRootVolumeTask":
            return answer(replaceRootVolumeTask={"replaceRootVolumeTaskId": TASK, "taskState": "pending"})
        if action == "DescribeReplaceRootVolumeTasks":
            return page("replaceRootVolumeTaskSet", [dict(replaceRootVolumeTaskId=TASK,
                                                           taskState=s.tasks.pop(0) if s.tasks else "succeeded")])
        if action == "DeleteSnapshot":
            s.snaps = [snap for snap in s.snaps if snap["snapshotId"] != params["SnapshotId"]]
            return answer(**{"return": "true"})
        self.reply(404)


class TestSigning(unittest.TestCase):
    def test_s3_documentation_get_object_and_put_object(self):
        # Published AWS values from sig-v4-header-based-auth.html, 24 May 2013.
        key, secret = "AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
        for method, path, body, extra, expected in (
                ("GET", "/test.txt", b"", {"Range": "bytes=0-9"},
                 "f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"),
                ("PUT", "/test%24file.text", b"Welcome to Amazon S3.",
                 {"Date": "Fri, 24 May 2013 00:00:00 GMT", "x-amz-storage-class": "REDUCED_REDUNDANCY"},
                 "98ad721746da40c64f1a55b78f14c238d841ea1380cd77a1b5971af0ece108bd")):
            headers = {"Host": "examplebucket.s3.amazonaws.com", "x-amz-date": "20130524T000000Z",
                       "x-amz-content-sha256": hashlib.sha256(body).hexdigest(), **extra}
            auth = provider.sign(key, secret, "us-east-1", "s3", headers, body, method, path)
            self.assertEqual(auth.split("Signature=")[1], expected)


class TestAWS(Cloud, unittest.TestCase):
    provider, handler, client = provider, AwsHandler, provider.EC2
    login, private = LOGIN, {"secret_access_key", "session_token"}
    read, write = "GetCallerIdentity", "TerminateInstances"
    inventory, rent, create = "DescribeInstances", "RunInstances", CREATE
    before_delete = 1
    other_offer = "t3.large"
    sid, bad_ids = SID, ("i-1", "i-123456789", "i-gggggggg", "vol-abcdef12", SID + "0")
    groups = {"servers", "power", "snapshots", "create", "reinstall"}

    def setUp(self):
        super().setUp()
        s = self.api
        s.record = instance(SID, "fruit")
        s.instances = [instance(OTHER, "other"), s.record]
        s.status = 400
        s.session, s.error, s.bad, s.change = SESSION, None, None, None
        s.tasks, s.states, s.snap_states = [], [], []
        s.snaps = [snapshot(OTHER, "before", "snap-ffffaaaa")]
        s.rented, s.lost, s.hidden, s.refused = set(), False, False, {}

    unreadable = 200

    def fail_order(self, status):
        if status == "cut" or status == 200:
            return super().fail_order(status)
        self.api.error, self.api.status, self.api.code = self.rent, status, "UnauthorizedOperation"

    def after_delete(self):
        # Terminated instances can remain in DescribeInstances.
        self.assertEqual(self.api.record["instanceState"]["name"], "shutting-down")

    def test_login_temporary_and_long_lived(self):
        self.token = {}
        self.token = self.ok("sign_in", **LOGIN)["token"]
        self.assertEqual(self.api.calls, [("GetCallerIdentity", {})])
        self.assertEqual(self.ok("account"), dict(id=IDENTITY["Account"], name=IDENTITY["Arn"], user_id=IDENTITY["UserId"]))
        for bad in (dict(secret_access_key="wrong"), dict(session_token="wrong"), dict(access_key_id="bad")):
            self.error("sign-in", "sign_in", **dict(LOGIN, **bad))
        self.api.session = None
        self.token = self.ok("sign_in", **dict(LOGIN, session_token="", image_id=""))["token"]
        self.assertNotIn("session_token", self.token)
        self.assertEqual(self.ok("account")["id"], IDENTITY["Account"])

    def test_delete_rotates_only_this_names_token_and_lost_answer_does_not(self):
        s = self.api
        first = hashlib.sha256(("kiwi/" + REGION + "/new").encode()).hexdigest()
        self.ok("create", **CREATE)
        self.assertEqual(s.rented, {first})
        s.record = s.instances[-1]
        self.ok("delete", id=NEW)
        s.record["instanceState"]["name"] = "terminated"
        s.error, s.code = self.rent, "InvalidAMIID.NotFound"
        self.error("not-found", "create", **CREATE)
        refused = s.calls[-1][1]["ClientToken"]
        s.error = None
        before_order = self.token
        s.lost = s.hidden = True
        self.error("away", "create", **CREATE)
        second = s.calls[-1][1]["ClientToken"]
        self.assertNotEqual(second, first)
        self.assertEqual(second, refused)
        self.ok("delete", id=NEW)  # Repeating the old termination cannot release the hidden replacement.
        self.error("refused", "create", **CREATE)
        self.assertEqual(self.order_count(), 3)
        # Even if the caller lost the renewal too, the request has the very same ClientToken.
        self.token = before_order
        self.error("away", "create", **CREATE)
        self.assertEqual(s.calls[-1][1]["ClientToken"], second)
        self.assertEqual(s.rented, {first, second})
        self.error("away", "create", **dict(CREATE, name="another"))
        self.assertEqual(s.calls[-1][1]["ClientToken"], hashlib.sha256(("kiwi/" + REGION + "/another").encode()).hexdigest())

    def test_legacy_order_and_uncertain_error_codes_stay_remembered(self):
        s = self.api
        self.token["orders"] = ["legacy"]
        s.error = self.rent
        for s.code in ("Client.IdempotentParameterMismatch", "Client.RequestLimitExceeded", "Throttling", "ThrottlingException", ""):
            args = dict(CREATE, name="name-" + s.code)
            count = self.order_count()
            self.assertIn("error", self.ask("create", **args))
            self.error("refused", "create", **args)
            self.assertEqual(self.order_count(), count + 1)
        self.error("refused", "create", **dict(CREATE, name="legacy"))
        self.assertEqual(self.order_count(), 5)

    def test_refused_read_after_acceptance_keeps_order(self):
        s = self.api
        s.fail, s.failures = "DescribeOne", [403]
        self.error("refused", "create", **CREATE)
        s.instances.pop()
        self.error("refused", "create", **CREATE)
        self.assertEqual(self.order_count(), 1)

    def test_ended_name_never_rotates_token(self):
        s = self.api
        self.ok("create", **CREATE)
        s.instances[-1]["instanceState"]["name"] = "shutting-down"
        self.assertNotIn(NEW, [row["id"] for row in self.ok("servers")])
        self.error("refused", "create", **CREATE)
        s.instances.pop()
        self.error("refused", "create", **CREATE)
        self.assertEqual([a for a, _ in s.calls].count("RunInstances"), 1)

    def test_used_token_without_visible_tag(self):
        s = self.api
        s.record["clientToken"] = hashlib.sha256(("kiwi/" + REGION + "/new").encode()).hexdigest()
        s.record["instanceState"]["name"] = "terminated"
        self.error("refused", "create", **CREATE)
        self.assertNotIn("RunInstances", [a for a, _ in s.calls])

    def test_idempotency_errors_are_terminal(self):
        s = self.api
        for code in ("IdempotentInstanceTerminated", "IdempotentParameterMismatch"):
            first = hashlib.sha256(("kiwi/" + REGION + "/" + code).encode()).hexdigest()
            s.refused[first] = code
            self.error("refused", "create", **dict(CREATE, name=code))
            self.assertIn("EC2", self.ask("create", **dict(CREATE, name=code))["error"]["text"])
        self.assertEqual([a for a, _ in s.calls].count("RunInstances"), 2)
        self.assertFalse(s.rented)

    def test_immediate_launch_failure_names_id_and_stops(self):
        s = self.api
        s.launch = "terminated"
        self.error("refused", "create", **CREATE)
        self.assertIn(NEW, self.progress[0]["say"])
        self.assertEqual([a for a, _ in s.calls].count("RunInstances"), 1)

    def test_found_pending_then_running_or_stopped(self):
        s = self.api
        s.record["instanceState"]["name"] = "pending"
        s.states = ["pending", "running"]
        with mock.patch.object(time, "sleep"), mock.patch.object(provider, "send"):
            self.assertEqual(self.client(LOGIN, self.url).create(**dict(CREATE, name="fruit")), {"id": SID})
        self.assertFalse(s.states)
        s.record["instanceState"]["name"] = "stopped"
        self.error("refused", "create", **dict(CREATE, name="fruit"))
        self.assertEqual({a for a, _ in s.calls}, {"DescribeInstances"})

    def test_wrong_or_ambiguous_instance_while_waiting(self):
        client = self.client(LOGIN, self.url)

        def row(sid):
            return provider.parse(xml("item", instance(sid, "fruit")))
        for rows in ([row(OTHER)], [row(SID), row(OTHER)]):
            with mock.patch.object(client, "_instances", return_value=rows), self.assertRaises(provider.Error):
                client._await_running(SID)

    def test_running_without_an_address(self):
        for key in ("ipAddress", "privateIpAddress", "networkInterfaceSet"):
            del self.api.record[key]
        self.assertIn("address", self.ask("create", **dict(CREATE, name="fruit"))["error"]["text"])

    def test_create_waits_until_ec2_shows_and_runs_the_instance(self):
        s = self.api
        s.hidden = True
        looks = []

        def later(_):
            looks.append(len(s.calls))
            s.instances = s.instances[:2] + [dict(instance(NEW, s.end), instanceState={"name": "pending" if len(looks) < 3 else s.end})]

        for s.end, kind in (("running", None), ("terminated", "refused")):
            looks.clear()
            s.instances = s.instances[:2]
            with mock.patch.object(time, "sleep", side_effect=later), mock.patch.object(provider, "send"):
                if kind is None:
                    self.assertEqual(self.client(LOGIN, self.url).create(**dict(CREATE, name=s.end)), {"id": NEW})
                else:
                    with self.assertRaises(provider.Error) as failure:
                        self.client(LOGIN, self.url).create(**dict(CREATE, name=s.end))
                    self.assertEqual(failure.exception.kind, kind)
            self.assertEqual(len(looks), 3)

    def test_error_codes_of_the_documentation(self):
        # Codes and their meaning: "Error codes for the Amazon EC2 API"; the shape: "Example error response" there.
        s = self.api
        s.error = "DeleteSnapshot"
        s.snaps.append(snapshot(SID, "before", SNAP))
        for s.code, kind in (("InvalidSnapshot.InUse", "busy"), ("RequestLimitExceeded", "busy"), ("UnauthorizedOperation", "refused")):
            self.error(kind, "delete_snapshot", id=SID, name="before")
        for code in ("PendingSnapshotLimitExceeded", "ConcurrentSnapshotLimitExceeded", "SnapshotCreationPerVolumeRateExceeded"):
            self.assertEqual(provider.error_kind(400, code), "busy")
        self.assertEqual(provider.error_kind(503, "RequestLimitExceeded"), "busy")

    def test_a_throttled_question_is_asked_again_and_an_order_is_not(self):
        s = self.api
        s.error, s.code = "DescribeInstances", "RequestLimitExceeded"
        with mock.patch.object(time, "sleep") as pause:
            with self.assertRaises(provider.Error):
                self.client(LOGIN, self.url).servers()
        self.assertEqual((len(s.calls), pause.call_count), (4, 3))
        s.error = "RunInstances"
        self.error("busy", "create", **CREATE)
        self.assertEqual([action for action, _ in s.calls].count("RunInstances"), 1)

    def test_a_new_snapshot_may_be_unknown_at_first(self):
        s = self.api
        s.error, s.code = None, "InvalidSnapshot.NotFound"
        client = self.client(LOGIN, self.url)
        query = client._query

        def once(action, **params):
            if action == "DescribeSnapshots" and "SnapshotId.1" in params and not late.called:
                s.error = "DescribeSnapshots"
            return query(action, **params)

        with mock.patch.object(time, "sleep", side_effect=lambda _: setattr(s, "error", None)) as late, \
                mock.patch.object(client, "_query", side_effect=once), mock.patch.object(provider, "send"):
            client.snapshot(SID, "before")
        late.assert_called_once()

    def test_offers_leave_out_what_create_cannot_order(self):
        rows = [dict(instanceType=t, memoryInfo=dict(sizeInMiB=1), supportedUsageClasses=uses, processorInfo={"supportedArchitectures": [a]})
                for t, uses, a in (("mac2.metal", ["on-demand"], "arm64_mac"), ("p5.48xlarge", ["capacity-block"], "x86_64"),
                                   ("m5.large", ["on-demand", "spot"], "x86_64"))]
        del self.token["image_id"]
        self.api.bad = xml("DescribeInstanceTypesResponse", {"instanceTypeSet": rows})
        self.assertEqual([row["id"] for row in self.ok("offers")], ["m5.large"])

    def test_no_metadata_or_unlisted_region(self):
        endpoints = check.manifest(self.program.parent)["api"]
        self.assertEqual(set(endpoints), {"https://%s.%s.amazonaws.com" % (service, region)
                                          for region in provider.REGIONS for service in ("ec2", "sts")} | {"https://builds.coreos.fedoraproject.org"})
        with mock.patch.object(http.client, "HTTPConnection") as plain, mock.patch.object(http.client, "HTTPSConnection") as https:
            with self.assertRaises(provider.Error):
                self.client(dict(LOGIN, region="169.254.169.254")).account()
            with self.assertRaises(provider.Error):
                self.client({}).account()
            self.assertFalse(plain.called or https.called)
        with mock.patch.object(http.client, "HTTPSConnection", side_effect=OSError) as https:
            with self.assertRaises(OSError):
                self.client(dict(LOGIN, region="us-west-2")).servers()
            self.assertEqual(https.call_args.args[0], "ec2.us-west-2.amazonaws.com")

    def test_entity_declarations_rejected_even_in_utf16(self):
        doc = ('<!DOCTYPE GetCallerIdentityResponse [<!ENTITY x "123456789012">]>'
               '<GetCallerIdentityResponse><GetCallerIdentityResult><Account>&x;</Account>'
               '<Arn>test</Arn><UserId>test</UserId></GetCallerIdentityResult></GetCallerIdentityResponse>')
        for encoding in ("utf-8", "utf-16"):
            self.api.bad = doc.encode(encoding)
            self.error("away", "account")

    def test_same_instance_on_two_pages_cannot_rent(self):
        self.api.instances.append(self.api.record)
        self.error("away", "create", **CREATE)
        self.assertNotIn("RunInstances", [action for action, _ in self.api.calls])

    def test_incomplete_or_repeated_inventory_cannot_rent(self):
        for page in ({}, {"reservationSet": [{}]}, {"reservationSet": [], "nextToken": "same"}):
            self.api.bad = xml("DescribeInstancesResponse", page)
            self.error("away", "create", **CREATE)
        self.assertEqual([action for action, _ in self.api.calls], ["DescribeInstances"] * 4)

    def test_pages_find_and_details(self):
        self.assertEqual([r["id"] for r in self.ok("servers")], [OTHER, SID])
        self.assertEqual(self.api.calls[-1], ("DescribeInstances", {"NextToken": "1"}))
        self.api.record["blockDeviceMapping"].append(dict(deviceName="/dev/sdb", ebs=dict(volumeId="vol-00000000")))
        item = self.ok("server", id=SID)
        self.assertEqual(item["addresses"], ["192.0.2.1", "10.0.0.1", "2001:db8::1"])
        self.assertEqual((item["id"], item["name"], item["state"], item["arch"], item["memory_mb"]),
                         (SID, "fruit", "on", "AMD64", 1024))
        self.assertEqual(item["raw"]["instanceId"], SID)
        self.assertEqual(item["disks"], [{"name": "/dev/sda1", "size_gb": 20, "key": VOLUME},
                                         {"name": "/dev/sdb", "size_gb": 20, "key": "vol-00000000"}])
        self.assertEqual(self.ok("find", word="fruit"), item)
        self.assertEqual(self.ok("find", word=SID), item)
        self.error("not-found", "find", word="192.0.2.1")
        self.api.instances.pop(0)
        self.assertEqual(self.ok("find", word="2001:db8::1"), item)
        self.api.record.update(instanceType="t4g.micro", architecture="arm64")
        self.assertEqual(self.ok("server", id=SID)["arch"], "ARM64")

    def test_power_checks_state_and_forces_only_when_stuck(self):
        s = self.api
        s.states = ["running", "stopping", "stopping", "stopped"]
        with mock.patch.object(provider, "GRACE", 0), mock.patch.object(time, "sleep"), mock.patch.object(provider, "send"):
            self.client(LOGIN, self.url).power(SID, False)
        params = {"InstanceId.1": SID}
        self.assertEqual([p for action, p in s.calls if action == "StopInstances"], [params, dict(params, Force="true")])
        self.assertEqual(self.ok("state", id=SID), "off")
        self.ok("power", id=SID, on=True)
        self.assertTrue(self.progress)
        self.assertEqual(s.calls[-2:], [("StartInstances", params), ("DescribeInstances", params)])
        self.ok("power", id=SID, on=False)
        self.assertEqual(s.calls[-2:], [("StopInstances", params), ("DescribeInstances", params)])
        self.ok("boot_order", id=SID, order=["HDD"])
        self.error("refused", "boot_order", id=SID, order=["CDROM"])

    def test_busy_transitions_errors_and_timeout(self):
        s = self.api
        s.states = ["pending", "stopping"]
        self.assertEqual(self.ok("state", id=SID), "pending")
        self.error("busy", "power", id=SID, on=False)
        self.assertTrue(all(action == "DescribeInstances" for action, _ in s.calls))
        s.record["instanceState"]["name"] = "running"
        s.error, s.code = "StopInstances", "IncorrectInstanceState"
        self.error("busy", "power", id=SID, on=False)
        s.error, s.code = "DescribeInstances", "InvalidInstanceID.NotFound"
        self.error("not-found", "server", id=SID)
        s.error, s.states = None, ["running", "stopping"]
        with mock.patch.object(provider, "TIMEOUT", 1), mock.patch.object(provider, "send"):
            with self.assertRaisesRegex(provider.Error, "timed out"):
                self.client(LOGIN, self.url).power(SID, False)
        self.assertEqual(s.calls[-1][0], "DescribeInstances")

    def test_failed_power_action_stops_polling(self):
        self.api.change = "shutting-down"
        self.error("refused", "power", id=SID, on=False)
        self.assertEqual([action for action, _ in self.api.calls], ["DescribeInstances", "StopInstances"])

    def test_snapshot_root_only_and_wait_for_completion(self):
        s = self.api
        self.assertTrue(self.ok("snapshot_problems", id=SID, online=False))
        self.error("refused", "snapshot", id=SID, name="before", online=False)
        self.assertEqual(self.ok("snapshot_problems", id=SID, online=True), [])
        s.snap_states = ["pending", "completed"]
        with mock.patch.object(time, "sleep"), mock.patch.object(provider, "send"):
            self.client(LOGIN, self.url).snapshot(SID, "before", "root")
        self.assertEqual(s.calls[-3], ("CreateSnapshot", {"VolumeId": VOLUME, "Description": "root",
                          "TagSpecification.1.ResourceType": "snapshot", "TagSpecification.1.Tag.1.Key": "Name",
                          "TagSpecification.1.Tag.1.Value": "before", "TagSpecification.1.Tag.2.Key": "kiwi:instance",
                          "TagSpecification.1.Tag.2.Value": SID}))
        self.assertEqual(s.calls[-1], ("DescribeSnapshots", {"Owner.1": "self", "SnapshotId.1": SNAP}))
        self.assertEqual([r["id"] for r in self.ok("snapshots", id=SID)], [SNAP])
        self.assertEqual(s.calls[-1][1], {"Owner.1": "self", "Filter.1.Name": "tag:kiwi:instance",
                                          "Filter.1.Value.1": SID, "NextToken": "1"})
        self.error("refused", "snapshot", id=SID, name="before")
        self.ok("delete_snapshot", id=SID, name="before")
        self.assertEqual(s.calls[-1], ("DeleteSnapshot", {"SnapshotId": SNAP}))
        self.error("not-found", "delete_snapshot", id=SID, name="before")
        self.assertEqual(len(s.snaps), 1)

    def test_revert_waits_for_exact_task_and_errors_are_terminal(self):
        s = self.api
        s.snap_states = ["error"]
        self.error("refused", "snapshot", id=SID, name="before")
        self.error("busy", "revert", id=SID, name="before")
        s.snaps[-1]["status"] = "completed"
        s.tasks = ["failed"]
        self.error("refused", "revert", id=SID, name="before")
        self.assertEqual(s.calls[-2:], [("CreateReplaceRootVolumeTask", {"InstanceId": SID, "SnapshotId": SNAP,
                                                                         "DeleteReplacedRootVolume": "false"}),
                                        ("DescribeReplaceRootVolumeTasks", {"ReplaceRootVolumeTaskId.1": TASK})])
        s.tasks = ["pending", "in-progress", "succeeded"]
        with mock.patch.object(time, "sleep"), mock.patch.object(provider, "send") as said:
            self.client(LOGIN, self.url).revert(SID, "before")
        self.assertIn(VOLUME, said.call_args.kwargs["say"])
        self.assertFalse(s.tasks)
        s.snaps.append(snapshot(SID, "before", "snap-33333333"))
        self.error("not-found", "delete_snapshot", id=SID, name="before")
        self.assertFalse(any(action == "DeleteSnapshot" for action, _ in s.calls))

    def test_offers_and_delete_one(self):
        self.assertEqual(self.ok("offers"), [{"id": TYPE, "title": TYPE, "memory_mb": 1024, "price": None,
                                             "arch": "AMD64", "places": [REGION], "disk_gb": 12}])
        self.assertEqual(self.api.calls[-1], ("DescribeInstanceTypes", {"NextToken": "1"}))
        del self.token["image_id"]
        self.assertEqual(len(self.ok("offers")), 2)
        self.error("refused", "create", **CREATE)
        self.ok("delete", id=SID)
        self.assertEqual(self.api.calls[-1], ("TerminateInstances", {"InstanceId.1": SID}))

    def test_create_once_and_recover_lost_answer_by_name(self):
        s = self.api
        s.lost = True
        self.error("away", "create", **CREATE)
        self.assertEqual([action for action, _ in s.calls], ["DescribeInstances", "DescribeInstances", "RunInstances"])
        params = s.calls[-1][1]
        self.assertEqual((params["MinCount"], params["MaxCount"], params["ImageId"], params["InstanceType"]),
                         ("1", "1", IMAGE, TYPE))
        self.assertEqual(params["TagSpecification.1.ResourceType"], "instance")
        self.assertEqual(params["TagSpecification.1.Tag.1.Key"], "Name")
        self.assertEqual(params["TagSpecification.1.Tag.1.Value"], CREATE["name"])
        self.assertEqual(base64.b64decode(params["UserData"]).decode(), CREATE["user_data"])
        self.assertEqual(params["KeyName"], CREATE["ssh_key"])
        self.assertEqual(self.ok("create", **CREATE), {"id": NEW})
        s.instances[0]["tagSet"][0]["value"] = "new"
        self.error("refused", "create", **CREATE)
        self.assertEqual(sum(action == "RunInstances" for action, _ in s.calls), 1)

    def test_hidden_order_waits_for_visibility_without_resubmitting(self):
        s = self.api
        s.hidden = s.lost = True
        self.error("away", "create", **CREATE)
        s.hidden = s.lost = False
        self.error("refused", "create", **CREATE)
        self.assertEqual([a for a, _ in s.calls].count("RunInstances"), 1)
        s.instances.append(instance(NEW, "new"))
        self.assertEqual(self.ok("create", **CREATE), {"id": NEW})
        self.assertIn(NEW, self.progress[0]["say"])
        self.assertEqual(len(s.rented), 1)
        token, = s.rented
        self.assertRegex(token, "^[0-9a-f]{64}$")
        self.ok("create", **dict(CREATE, name="different"))
        self.assertEqual(len(s.rented), 2)

    def test_xml_throttling_on_429_and_503(self):
        s = self.api
        for s.status in (429, 503):
            s.error, s.code = "DescribeInstances", "RequestLimitExceeded"
            with mock.patch.object(time, "sleep") as pause, self.assertRaises(provider.Error) as failure:
                self.client(LOGIN, self.url).servers()
            self.assertEqual((pause.call_count, failure.exception.kind, failure.exception.code), (3, "busy", s.code))
            s.error = "RunInstances"
            self.error("busy", "create", **dict(CREATE, name=str(s.status)))
        self.assertEqual([a for a, _ in s.calls].count("RunInstances"), 2)

    def test_missing_replacement_task_is_polled_again(self):
        s = self.api
        s.snaps.append(snapshot(SID, "before", SNAP))
        s.error, s.code = "DescribeReplaceRootVolumeTasks", "InvalidReplaceRootVolumeTaskId.NotFound"
        with mock.patch.object(time, "sleep", side_effect=lambda _: setattr(s, "error", None)), mock.patch.object(provider, "send"):
            self.client(LOGIN, self.url).revert(SID, "before")
        self.assertEqual([a for a, _ in s.calls][-3:], ["CreateReplaceRootVolumeTask"] + ["DescribeReplaceRootVolumeTasks"] * 2)

    def test_untrusted_root_volume_is_not_printed(self):
        s = self.api
        s.record["blockDeviceMapping"][0]["ebs"]["volumeId"] = SECRET
        s.snaps.append(snapshot(SID, "before", SNAP))
        self.error("refused", "revert", id=SID, name="before")
        self.assertNotIn("CreateReplaceRootVolumeTask", [a for a, _ in s.calls])

    def test_termination_allows_the_root_and_retained_data(self):
        disks = self.api.record["blockDeviceMapping"]
        disks[0]["ebs"]["deleteOnTermination"] = "true"
        disks.append(dict(deviceName="/dev/sdb", ebs=dict(volumeId="vol-aaaaaaaa", deleteOnTermination="false")))
        disks.append(dict(deviceName="/dev/sdc", ebs=dict(volumeId="vol-bbbbbbbb", status="detached")))
        self.ok("delete", id=SID)
        del disks[0]["ebs"]["deleteOnTermination"]
        self.ok("delete", id=SID)
        self.assertEqual([a for a, _ in self.api.calls].count("TerminateInstances"), 2)

    def test_termination_must_not_erase_a_volume(self):
        for flag in ("true", None):
            disk = {"volumeId": "vol-aaaaaaaa"}
            if flag:
                disk["deleteOnTermination"] = flag
            self.api.record["blockDeviceMapping"] = [{"deviceName": "/dev/sdb", "ebs": disk}]
            self.error("refused", "delete", id=SID)
            self.assertIn(disk["volumeId"], self.answer["error"]["text"])
        self.assertNotIn("TerminateInstances", [a for a, _ in self.api.calls])
