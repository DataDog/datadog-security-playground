"""Offline tests of the temporary workload grant and its cancellation path."""

import json
import unittest
from subprocess import CompletedProcess
from unittest.mock import patch

import detonate


class GrantTests(unittest.TestCase):
    def setUp(self):
        self.runner = detonate.Runner(silent=True)
        self.objects = {}
        self.deleted = []
        self.interrupt_create = None
        self.race_create = None
        process = patch("subprocess.run", side_effect=AssertionError("unexpected process"))
        process.start()
        self.addCleanup(process.stop)
        client = patch.object(self.runner, "kubectl", side_effect=self.client)
        client.start()
        self.addCleanup(client.stop)

    def client(self, verb, *args, input=None, **kwargs):
        if verb == "get" and args[-1] == "name":
            output = "\n".join(self.objects)
        elif verb == "get":
            resource = args[0].split("/")[0]
            obj = self.objects.get(resource)
            output = json.dumps({"metadata": obj}) if obj else ""
        elif verb == "create":
            kind = next(line for line in input.splitlines() if line.startswith("kind: "))
            resource = {"kind: Role": "roles", "kind: RoleBinding": "rolebindings"}[kind]
            if resource == self.race_create:
                self.objects[resource] = {"uid": "other-run"}
            if resource in self.objects:
                raise RuntimeError("AlreadyExists")
            manager = args[args.index("--field-manager") + 1]
            output = f"uid-{resource}"
            self.objects[resource] = {"uid": output, "managedFields": [{"manager": manager}]}
            if resource == self.interrupt_create:
                raise KeyboardInterrupt
        elif verb == "delete":
            uri = args[args.index("--raw") + 1]
            resource = uri.split("/")[-2]
            self.assertTrue(uri.endswith(f"/{resource}/{detonate.GRANT_NAME}"))
            self.assertEqual(json.loads(input)["preconditions"]["uid"], self.objects[resource]["uid"])
            del self.objects[resource]
            self.deleted.append(resource)
            output = ""
        else:
            self.fail(f"Unexpected operation {verb}")
        return CompletedProcess([], 0, stdout=output, stderr="")

    def test_interrupt_at_first_prompt(self):
        with (
            patch.object(detonate.Runner, "from_args", return_value=self.runner),
            patch.object(detonate, "get_langflow_pod", return_value=("fixture", "node", "image")),
            patch.object(self.runner, "pod_uid", return_value="fixture-uid"),
            patch.object(self.runner, "confirm", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            detonate.main()
        self.assertEqual(self.deleted, ["rolebindings", "roles"])

    def test_normal_exit(self):
        with detonate.temporary_workload_access(self.runner):
            self.assertIn("rolebindings", self.objects)
        self.assertEqual(self.deleted, ["rolebindings", "roles"])

    def test_exception(self):
        with self.assertRaisesRegex(ValueError, "fixture"):
            with detonate.temporary_workload_access(self.runner):
                raise ValueError("fixture")
        self.assertEqual(self.deleted, ["rolebindings", "roles"])

    def test_refuses_preexisting_grant(self):
        for resource in ("roles", "rolebindings"):
            with self.subTest(resource=resource):
                self.objects = {resource: {"uid": "existing"}}
                with self.assertRaisesRegex(RuntimeError, "already exists"):
                    with detonate.temporary_workload_access(self.runner):
                        self.fail("Unexpected grant")
                self.assertEqual(self.objects, {resource: {"uid": "existing"}})
                self.assertEqual(self.deleted, [])

    def test_interrupted_create_with_lost_receipt(self):
        self.interrupt_create = "rolebindings"
        with self.assertRaises(KeyboardInterrupt):
            with detonate.temporary_workload_access(self.runner):
                self.fail("Creation was interrupted")
        self.assertEqual(self.deleted, ["rolebindings", "roles"])

    def test_conflict_after_preflight_preserves_other_run(self):
        for resource in ("roles", "rolebindings"):
            with self.subTest(resource=resource):
                self.objects.clear()
                self.race_create = resource
                with self.assertRaisesRegex(RuntimeError, "AlreadyExists"):
                    with detonate.temporary_workload_access(self.runner):
                        self.fail("Creation conflicted")
                self.assertEqual(self.objects, {resource: {"uid": "other-run"}})

    def test_preserves_replacement(self):
        with detonate.temporary_workload_access(self.runner):
            self.objects["rolebindings"] = {"uid": "replacement"}
        self.assertEqual(self.deleted, ["roles"])
        self.assertEqual(self.objects["rolebindings"]["uid"], "replacement")


if __name__ == "__main__":
    unittest.main()
