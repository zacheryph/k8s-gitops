"""Exercise offline Git edits and fail-closed migration against simulated clients."""

import argparse
import contextlib
import copy
import importlib.machinery
import importlib.util
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml


ROOT = Path(__file__).resolve().parents[2]
loader = importlib.machinery.SourceFileLoader("downsize_volume", str(ROOT / "scripts/downsize-volume"))
spec = importlib.util.spec_from_loader(loader.name, loader)
module = importlib.util.module_from_spec(spec)
loader.exec_module(module)


class DownsizeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "actual.yaml"
        self.original = (ROOT / "services/general/actual.yaml").read_text()
        self.path.write_text(self.original)
        self.args = argparse.Namespace(manifest=self.path, namespace="actual", source="actual-data",
                                       dest="actual-data-2gi", size="2Gi", write=True,
                                       context="test-cluster", execute=True)
        self.output = contextlib.redirect_stdout(io.StringIO())
        self.output.__enter__()
        self.addCleanup(self.output.__exit__, None, None, None)

    def prepare(self):
        module.prepare(self.args)
        return self.path.read_text()

    def cluster(self):
        release = next(doc for doc in yaml.safe_load_all(self.path.read_text())
                       if doc.get("kind") == "HelmRelease")
        claims = {}
        pvs = {}
        for name, size in ((self.args.source, "4Gi"), (self.args.dest, "2Gi")):
            claims[name] = {"metadata": {"name": name, "uid": name, "labels": {module.LABEL: self.args.source}},
                            "spec": {"storageClassName": "longhorn", "accessModes": ["ReadWriteOnce"],
                                     "volumeName": "pv-" + name, "resources": {"requests": {"storage": size}}},
                            "status": {"phase": "Bound", "capacity": {"storage": size}}}
            pvs["pv-" + name] = {"spec": {"csi": {"driver": "driver.longhorn.io"},
                                         "claimRef": {"uid": name}, "persistentVolumeReclaimPolicy": "Retain"}}
        volumes = [{"persistentVolumeClaim": {"claimName": self.args.source}}]
        return {"helmreleases.helm.toolkit.fluxcd.io": release, "pvc": claims, "pv": pvs,
                "pods": {"items": []}, "hpa": {"items": []},
                "deployments,statefulsets": {"items": [{"kind": "Deployment", "metadata": {"name": "actual"},
                    "spec": {"replicas": 0, "template": {"spec": {"volumes": volumes}}}}]}}

    def simulate(self, state, failure=False):
        calls = []

        def output(command, **kwargs):
            if command == ["pv-migrate", "--help"]:
                return "pv-migrate [command] --ignore-sizes --source-context [mount,clusterip]"
            self.assertEqual(command[:3], ["kubectl", "--context", "test-cluster"])
            index = command.index("get")
            resource = command[index + 1]
            value = state[resource]
            if resource in ("pvc", "pv"):
                value = value[command[index + 2]]
            return json.dumps(value)

        def execute(command, **kwargs):
            calls.append(command)
            if failure:
                raise subprocess.CalledProcessError(23, command)

        with patch.object(module.subprocess, "check_output", side_effect=output), \
                patch.object(module.subprocess, "run", side_effect=execute):
            module.migrate(self.args)
        return calls

    def test_prepare_preserves_original_claim_comments_and_anchors(self):
        result = self.prepare()
        self.assertTrue(result.startswith(self.original.replace("spec:\n  interval:", "spec:\n  suspend: true\n  interval:")))
        docs = list(yaml.safe_load_all(result))
        claims = [d for d in docs if d.get("kind") == "PersistentVolumeClaim"]
        self.assertEqual([c["spec"]["resources"]["requests"]["storage"] for c in claims], ["4Gi", "2Gi"])

    def test_prepare_preview_does_not_write_or_call_cluster(self):
        self.args.write = False
        with patch.object(module.subprocess, "check_output", side_effect=AssertionError("cluster accessed")):
            module.prepare(self.args)
        self.assertEqual(self.path.read_text(), self.original)

    def test_namespace_inherited_from_kustomize(self):
        self.path.write_text((ROOT / "services/media/plex.yaml").read_text())
        self.args.namespace, self.args.source, self.args.dest, self.args.size = "media", "plex-config", "plex-small", "24Gi"
        self.prepare()
        self.assertEqual(list(yaml.safe_load_all(self.path.read_text()))[-1]["metadata"]["namespace"], "media")

    def test_existing_suspend_replaced(self):
        self.path.write_text(self.original.replace("spec:\n  interval:", "spec:\n  suspend: false\n  interval:"))
        self.assertIn('suspend: true', self.prepare())

    def test_invalid_sizes_and_names_rejected_without_edits(self):
        for key, value in (("size", "0Gi"), ("size", "4Gi"), ("size", "8Gi"),
                           ("dest", "actual-data"), ("dest", "Bad_Name"), ("namespace", "wrong")):
            with self.subTest(key=key, value=value):
                args = copy.copy(self.args)
                setattr(args, key, value)
                with self.assertRaises(ValueError):
                    module.prepare(args)
                self.assertEqual(self.path.read_text(), self.original)

    def test_clone_and_raw_block_rejected(self):
        for field in ('  volumeMode: Block\n', '  volumeName: bound-pv\n', '  dataSource: {}\n'):
            self.path.write_text(self.original.replace('  storageClassName: longhorn\n', '  storageClassName: longhorn\n' + field))
            with self.assertRaises(ValueError):
                module.prepare(self.args)

    def test_migrate_preview_has_no_external_calls(self):
        before = self.prepare()
        self.args.execute = False
        with patch.object(module.subprocess, "check_output", side_effect=AssertionError("cluster accessed")):
            module.migrate(self.args)
        self.assertEqual(self.path.read_text(), before)

    def test_migration_rejects_modified_target_and_aliased_reference(self):
        before = self.prepare()
        for replacement in (before.replace('storage: 2Gi', 'storage: 3Gi'),
                            before.replace('existingClaim: actual-data', 'existingClaim: &shared actual-data')):
            self.path.write_text(replacement)
            with self.assertRaises(ValueError), patch.object(module.subprocess, 'check_output') as client:
                module.migrate(self.args)
            client.assert_not_called()
            self.assertEqual(self.path.read_text(), replacement)

    def test_concurrent_manifest_edit_is_not_overwritten(self):
        before = self.prepare()
        with patch.object(module, 'run', side_effect=lambda command: self.path.write_text(before + '# edited\n')):
            with self.assertRaisesRegex(ValueError, 'Manifest changed during copy'):
                self.simulate(self.cluster())
        self.assertEqual(self.path.read_text(), before + '# edited\n')

    def test_success_changes_only_existing_claim(self):
        before = self.prepare()
        calls = self.simulate(self.cluster())
        self.assertEqual(self.path.read_text(), before.replace("existingClaim: actual-data", 'existingClaim: "actual-data-2gi"'))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "pv-migrate")
        self.assertIn("--ignore-sizes", calls[0])
        self.assertNotIn("--ignore-mounted", calls[0])
        self.assertEqual(calls[0][calls[0].index("--strategies") + 1], "mount")

    def test_failed_copy_does_not_cut_over_or_resume(self):
        before = self.prepare()
        with self.assertRaises(subprocess.CalledProcessError):
            self.simulate(self.cluster(), failure=True)
        self.assertEqual(self.path.read_text(), before)

    def test_unsafe_live_states_never_start_copy(self):
        before = self.prepare()
        for case in ("unsuspended", "reconciling", "wrong_driver", "delete_policy", "wrong_uid",
                     "unbound", "wrong_size", "unrelated_dest", "running_pod", "pending_pod",
                     "terminating_pod", "replicas", "hpa", "wrong_live_ref"):
            with self.subTest(case=case):
                state = self.cluster()
                release = state["helmreleases.helm.toolkit.fluxcd.io"]
                if case == "unsuspended":
                    release["spec"]["suspend"] = False
                elif case == "reconciling":
                    release["status"] = {"conditions": [{"type": "Reconciling", "status": "True"}]}
                elif case == "wrong_driver":
                    state["pv"]["pv-actual-data"]["spec"]["csi"]["driver"] = "other.csi"
                elif case == "delete_policy":
                    state["pv"]["pv-actual-data"]["spec"]["persistentVolumeReclaimPolicy"] = "Delete"
                elif case == "wrong_uid":
                    state["pv"]["pv-actual-data"]["spec"]["claimRef"]["uid"] = "recreated-claim"
                elif case == "unbound":
                    state["pvc"][self.args.dest]["status"]["phase"] = "Pending"
                elif case == "wrong_size":
                    state["pvc"][self.args.dest]["status"]["capacity"]["storage"] = "8Gi"
                elif case == "unrelated_dest":
                    state["pvc"][self.args.dest]["metadata"]["labels"] = {}
                elif case.endswith("_pod"):
                    phase = "Pending" if case == "pending_pod" else "Running"
                    state["pods"]["items"] = [{"metadata": {"name": "busy"}, "status": {"phase": phase},
                        "spec": {"volumes": [{"persistentVolumeClaim": {"claimName": self.args.source}}]}}]
                    if case == "terminating_pod":
                        state["pods"]["items"][0]["metadata"]["deletionTimestamp"] = "2026-12-04T00:00:00Z"
                elif case == "replicas":
                    state["deployments,statefulsets"]["items"][0]["spec"]["replicas"] = 1
                elif case == "hpa":
                    state["hpa"]["items"] = [{"spec": {"scaleTargetRef": {"kind": "Deployment", "name": "actual"}}}]
                elif case == "wrong_live_ref":
                    release["spec"]["values"]["persistence"]["data"]["existingClaim"] = "another-claim"
                with self.assertRaises(ValueError), patch.object(module, "run") as run:
                    self.simulate(state)
                run.assert_not_called()
                self.assertEqual(self.path.read_text(), before)


if __name__ == "__main__":
    unittest.main()
