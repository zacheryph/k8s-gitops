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


class OperatorDownsizeTests(unittest.TestCase):
    """Operator-generated StatefulSet claims (e.g. Alertmanager) double-hop through a tmp PVC."""

    STORAGE_PATH = "alertmanager.alertmanagerSpec.storage.volumeClaimTemplate.spec.resources.requests.storage"
    SOURCE = "alertmanager-kube-prometheus-stack-db-alertmanager-kube-prometheus-stack-0"

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "prometheus-stack.yaml"
        self.original = (ROOT / "platform/monitoring/prometheus-stack.yaml").read_text()
        self.path.write_text(self.original)
        self.args = argparse.Namespace(manifest=self.path, namespace="monitoring", source=self.SOURCE,
                                       dest=None, size="256Mi", storage_path=self.STORAGE_PATH,
                                       tmp="alertmanager-tmp", tmp_size=None, write=True,
                                       context="test-cluster", execute=True)
        self.output = contextlib.redirect_stdout(io.StringIO())
        self.output.__enter__()
        self.addCleanup(self.output.__exit__, None, None, None)

    def prepare(self):
        module.operator_prepare(self.args)
        return self.path.read_text()

    def cluster(self):
        release = next(doc for doc in yaml.safe_load_all(self.path.read_text())
                       if doc.get("kind") == "HelmRelease")
        # The live release is suspended, so Flux has not applied the new size yet.
        release["spec"]["values"]["alertmanager"]["alertmanagerSpec"]["storage"][
            "volumeClaimTemplate"]["spec"]["resources"]["requests"]["storage"] = "1Gi"
        claims = {}
        pvs = {}
        for name, size in ((self.SOURCE, "1Gi"), (self.args.tmp, "1Gi")):
            claims[name] = {"metadata": {"name": name, "uid": name, "labels": {module.LABEL: self.SOURCE}},
                            "spec": {"storageClassName": "longhorn", "accessModes": ["ReadWriteOnce"],
                                     "volumeName": "pv-" + name, "resources": {"requests": {"storage": size}}},
                            "status": {"phase": "Bound", "capacity": {"storage": size}}}
            pvs["pv-" + name] = {"spec": {"csi": {"driver": "driver.longhorn.io"},
                                         "claimRef": {"uid": name}, "persistentVolumeReclaimPolicy": "Retain"}}
        volumes = [{"persistentVolumeClaim": {"claimName": self.SOURCE}}]
        return {"helmreleases.helm.toolkit.fluxcd.io": release, "pvc": claims, "pv": pvs,
                "pods": {"items": []}, "hpa": {"items": []},
                "deployments,statefulsets": {"items": [{"kind": "StatefulSet", "metadata": {"name": "alertmanager"},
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
                if command[index + 2] not in value:
                    raise subprocess.CalledProcessError(1, command)
                value = value[command[index + 2]]
            return json.dumps(value)

        def execute(command, **kwargs):
            calls.append((command, kwargs.get("input")))
            if failure:
                raise subprocess.CalledProcessError(23, command)
            if "delete" in command and "pvc" in command:
                state["pvc"].pop(command[-1], None)
            if "apply" in command:
                claim = yaml.safe_load(kwargs["input"])
                name = claim["metadata"]["name"]
                size = claim["spec"]["resources"]["requests"]["storage"]
                state["pvc"][name] = {"metadata": {"name": name, "uid": "new-" + name, "labels": {}},
                                      "spec": {"storageClassName": "longhorn", "accessModes": ["ReadWriteOnce"],
                                               "volumeName": "pv-new", "resources": {"requests": {"storage": size}}},
                                      "status": {"phase": "Bound", "capacity": {"storage": size}}}
                state["pv"]["pv-new"] = {"spec": {"csi": {"driver": "driver.longhorn.io"},
                                                  "claimRef": {"uid": "new-" + name},
                                                  "persistentVolumeReclaimPolicy": "Retain"}}

        with patch.object(module.subprocess, "check_output", side_effect=output), \
                patch.object(module, "run", side_effect=execute), \
                patch.object(module.time, "sleep", lambda _: None):
            module.operator_migrate(self.args)
        return calls

    def test_prepare_preview_does_not_write_or_call_cluster(self):
        self.args.write = False
        with patch.object(module.subprocess, "check_output", side_effect=AssertionError("cluster accessed")):
            module.operator_prepare(self.args)
        self.assertEqual(self.path.read_text(), self.original)

    def test_prepare_suspends_updates_size_and_adds_tmp(self):
        result = self.prepare()
        docs = list(yaml.safe_load_all(result))
        release = next(doc for doc in docs if doc.get("kind") == "HelmRelease")
        self.assertTrue(release["spec"]["suspend"])
        storage = release["spec"]["values"]["alertmanager"]["alertmanagerSpec"]["storage"]
        self.assertEqual(storage["volumeClaimTemplate"]["spec"]["resources"]["requests"]["storage"], "256Mi")
        claims = [d for d in docs if d.get("kind") == "PersistentVolumeClaim"]
        self.assertEqual(len(claims), 1)
        self.assertEqual(claims[0]["metadata"]["name"], "alertmanager-tmp")
        self.assertEqual(claims[0]["metadata"]["labels"], {module.LABEL: self.SOURCE})
        self.assertEqual(claims[0]["spec"]["resources"]["requests"]["storage"], "1Gi")

    def test_prepare_rejects_bad_path_and_non_smaller_sizes(self):
        for key, value in (("storage_path", "alertmanager.nope"), ("size", "1Gi"), ("size", "2Gi")):
            with self.subTest(key=key, value=value):
                args = copy.copy(self.args)
                setattr(args, key, value)
                with self.assertRaises(ValueError):
                    module.operator_prepare(args)
                self.assertEqual(self.path.read_text(), self.original)

    def test_migrate_preview_has_no_external_calls(self):
        before = self.prepare()
        self.args.execute = False
        with patch.object(module.subprocess, "check_output", side_effect=AssertionError("cluster accessed")):
            module.operator_migrate(self.args)
        self.assertEqual(self.path.read_text(), before)

    def test_migrate_double_hops_and_recreates_same_name_claim(self):
        before = self.prepare()
        state = self.cluster()
        calls = self.simulate(state)
        commands = [command for command, _ in calls]
        copies = [command for command in commands if command[0] == "pv-migrate"]
        self.assertEqual(len(copies), 2)
        self.assertEqual(copies[0][copies[0].index("--source") + 1], self.SOURCE)
        self.assertEqual(copies[0][copies[0].index("--dest") + 1], self.args.tmp)
        self.assertEqual(copies[1][copies[1].index("--source") + 1], self.args.tmp)
        self.assertEqual(copies[1][copies[1].index("--dest") + 1], self.SOURCE)
        self.assertTrue(any("delete" in command and "pvc" in command for command in commands))
        applies = [(command, data) for command, data in calls if "apply" in command]
        self.assertEqual(len(applies), 1)
        recreated = yaml.safe_load(applies[0][1])
        self.assertEqual(recreated["metadata"]["name"], self.SOURCE)
        self.assertEqual(recreated["spec"]["resources"]["requests"]["storage"], "256Mi")
        self.assertEqual(state["pvc"][self.SOURCE]["status"]["capacity"]["storage"], "256Mi")
        self.assertIn(self.args.tmp, state["pvc"])
        self.assertEqual(self.path.read_text(), before)

    def test_migrate_rejects_running_consumer_without_copying(self):
        self.prepare()
        state = self.cluster()
        state["deployments,statefulsets"]["items"][0]["spec"]["replicas"] = 1
        with self.assertRaises(ValueError), patch.object(module, "run") as run:
            self.simulate(state)
        run.assert_not_called()

    def test_failed_first_copy_leaves_claims_intact(self):
        self.prepare()
        state = self.cluster()
        with self.assertRaises(subprocess.CalledProcessError):
            self.simulate(state, failure=True)
        self.assertIn(self.SOURCE, state["pvc"])
        self.assertIn(self.args.tmp, state["pvc"])


if __name__ == "__main__":
    unittest.main()
