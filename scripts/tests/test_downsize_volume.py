"""Exercise the minimal downsize-volume against simulated kubectl/pv-migrate clients."""

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[2]
loader = importlib.machinery.SourceFileLoader("downsize_volume", str(ROOT / "scripts/downsize-volume"))
spec = importlib.util.spec_from_loader(loader.name, loader)
module = importlib.util.module_from_spec(spec)
loader.exec_module(module)


def pvc(name, size, labels=None):
    return {"metadata": {"name": name, "labels": labels or {"app": "x"}},
            "spec": {"storageClassName": "longhorn", "accessModes": ["ReadWriteOnce"],
                     "volumeName": "pv-" + name, "resources": {"requests": {"storage": size}}},
            "status": {"phase": "Bound", "capacity": {"storage": size}}}


class StupidDownsizeTests(unittest.TestCase):
    def setUp(self):
        self.state = {"pvc": {"data": pvc("data", "1Gi")}, "pods": {"items": []}}
        self.calls = []
        self.buffer = io.StringIO()
        self.output = contextlib.redirect_stdout(self.buffer)
        self.output.__enter__()
        self.addCleanup(self.output.__exit__, None, None, None)

    def output_for(self, command, **kwargs):
        if command[:2] == ["kubectl", "config"]:
            return ""
        if "get" in command and "pods" in command:
            return json.dumps(self.state["pods"])
        if "get" in command and "pvc" in command:
            name = command[command.index("pvc") + 1]
            if name not in self.state["pvc"]:
                raise subprocess.CalledProcessError(1, command)
            return json.dumps(self.state["pvc"][name])
        raise AssertionError(f"unexpected get: {command}")

    def execute(self, command, **kwargs):
        self.calls.append(command)
        if command[0] == "pv-migrate":
            return
        if "delete" in command:
            self.state["pvc"].pop(command[-1], None)
        elif "apply" in command:
            claim = yaml.safe_load(kwargs["input"])
            name = claim["metadata"]["name"]
            size = claim["spec"]["resources"]["requests"]["storage"]
            self.state["pvc"][name] = pvc(name, size, claim["metadata"].get("labels"))

    def run_downsize(self, *argv, failure=False):
        def execute(command, **kwargs):
            if failure and command[0] == "pv-migrate":
                raise subprocess.CalledProcessError(23, command)
            self.execute(command, **kwargs)

        with patch.object(module.subprocess, "check_output", side_effect=self.output_for), \
                patch.object(module.subprocess, "run", side_effect=execute), \
                patch.object(module.time, "sleep", lambda _: None):
            return module.main(["downsize-volume", *argv])

    def test_success_double_hops_and_recreates_same_name(self):
        self.assertEqual(self.run_downsize("monitoring/data", "256Mi"), 0)
        copies = [c for c in self.calls if c[0] == "pv-migrate"]
        self.assertEqual(len(copies), 2)
        self.assertEqual(copies[0][copies[0].index("--source") + 1], "data")
        self.assertEqual(copies[0][copies[0].index("--dest") + 1], module.TMP_NAME)
        self.assertEqual(copies[1][copies[1].index("--source") + 1], module.TMP_NAME)
        self.assertEqual(copies[1][copies[1].index("--dest") + 1], "data")
        self.assertEqual(self.state["pvc"]["data"]["status"]["capacity"]["storage"], "256Mi")
        self.assertNotIn(module.TMP_NAME, self.state["pvc"])
        self.assertIn("GitOps", self.buffer.getvalue())

    def test_bare_name_uses_default_namespace(self):
        self.assertEqual(self.run_downsize("data", "256Mi"), 0)

    def test_rejects_mounted_volume(self):
        self.state["pods"] = {"items": [{"metadata": {"name": "app-0", "namespace": "monitoring"},
                                         "status": {"phase": "Running"},
                                         "spec": {"volumes": [{"persistentVolumeClaim": {"claimName": "data"}}]}}]}
        self.assertEqual(self.run_downsize("monitoring/data", "256Mi"), 1)
        self.assertEqual(self.calls, [])

    def test_rejects_non_smaller_size(self):
        for size in ("1Gi", "2Gi", "256", "0Mi"):
            with self.subTest(size=size):
                self.assertEqual(self.run_downsize("monitoring/data", size), 1)
        self.assertEqual(self.calls, [])

    def test_rejects_existing_tmp(self):
        self.state["pvc"][module.TMP_NAME] = pvc(module.TMP_NAME, "1Gi")
        self.assertEqual(self.run_downsize("monitoring/data", "256Mi"), 1)
        self.assertEqual(self.calls, [])

    def test_failed_copy_leaves_tmp_for_inspection(self):
        self.assertEqual(self.run_downsize("monitoring/data", "256Mi", failure=True), 1)
        self.assertIn("data", self.state["pvc"])
        self.assertIn(module.TMP_NAME, self.state["pvc"])

    def test_usage_requires_exactly_two_args(self):
        self.assertEqual(module.main(["downsize-volume"]), 2)
        self.assertEqual(module.main(["downsize-volume", "a", "b", "c"]), 2)


if __name__ == "__main__":
    unittest.main()
