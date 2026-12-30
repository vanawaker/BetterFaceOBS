"""Offline checks for the OBS helpers. No OBS process or credentials required."""
import os
from pathlib import Path
import runpy
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import obsctl
import record_ab


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.addCleanup(os.umask, os.umask(0o077))
        self.client = Mock()
        self.client.send.side_effect = self.respond
        self.replies = {
            "GetSceneCollectionList": {"currentSceneCollectionName": "BetterFace Safety Test"},
            "GetProfileList": {"currentProfileName": "BetterFace Safety Test"},
            "GetCurrentProgramScene": {"currentProgramSceneName": "Stability Test"},
            "GetStreamServiceSettings": {"streamServiceSettings": {"server": "rtmp://127.0.0.1:19358/live"}},
            "GetStreamStatus": {"outputActive": True, "outputReconnecting": False},
            "GetOutputList": {"outputs": [{"outputKind": "rtmp_output", "outputActive": True}]},
            "GetRecordStatus": {"outputActive": False},
            "GetSourceFilter": {"filterEnabled": False},
        }
        self.log = self.root / "test.log"
        version = (obsctl.ROOT / "VERSION").read_text().strip()
        self.log.write_text(f"[BetterFace] loaded, version {version}-test\n")
        self.changes = []

    def respond(self, name, data=None, raw=False):
        if name.startswith("Get"):
            return self.replies[name]
        self.changes.append((name, data))
        if name == "TriggerMediaInputAction":
            raise RuntimeError("Simulated interruption")

    def fault_test(self):
        script = obsctl.ROOT / "tools/test_safety_obs.py"
        with patch.object(obsctl, "client", return_value=self.client), \
                patch.object(obsctl, "latest_log", return_value=self.log), \
                patch.object(sys, "argv", [str(script), str(self.root / "results")]):
            runpy.run_path(str(script), run_name="__main__")

    def test_fault_test_refuses_wrong_destination(self):
        self.replies["GetStreamServiceSettings"]["streamServiceSettings"]["server"] = "rtmp://localhost/other"
        with self.assertRaisesRegex(RuntimeError, "loopback"):
            self.fault_test()
        self.assertFalse(self.changes)

    def test_fault_test_refuses_wrong_profile(self):
        self.replies["GetProfileList"]["currentProfileName"] = "Other"
        with self.assertRaisesRegex(RuntimeError, "profile"):
            self.fault_test()
        self.assertFalse(self.changes)

    def test_recording_path_checked_before_stop(self):
        self.replies["GetRecordStatus"]["outputActive"] = True
        self.replies["GetOutputList"]["outputs"] = [{"outputName": "file", "outputActive": True}]
        self.replies["GetOutputSettings"] = {"outputSettings": {"path": "test.mp4"}}
        self.assertTrue(record_ab.still_recording(self.client, "test.mp4"))
        self.replies["GetOutputSettings"]["outputSettings"]["path"] = "other.mp4"
        self.assertFalse(record_ab.still_recording(self.client, "test.mp4"))

    def test_fault_test_refuses_stale_build(self):
        with self.log.open("a") as f:
            f.write("[BetterFace] loaded, version 0.0.1\n")
        with self.assertRaisesRegex(RuntimeError, "fault-injection"):
            self.fault_test()
        self.assertFalse(self.changes)

    def test_interruption_restores_disabled_filter(self):
        with self.assertRaisesRegex(RuntimeError, "Simulated interruption"):
            self.fault_test()
        self.assertEqual([name for name, _ in self.changes],
                         ["SetSourceFilterEnabled", "TriggerMediaInputAction", "SetSourceFilterEnabled"])
        self.assertIs(self.changes[-1][1]["filterEnabled"], False)

    def test_replacement_recording_is_left_alone(self):
        self.replies["GetSceneCollectionList"]["currentSceneCollectionName"] = "BF Test"
        self.replies["GetProfileList"]["currentProfileName"] = "BF Test"
        self.replies["GetOutputList"]["outputs"] = []
        self.replies["GetStreamStatus"]["outputActive"] = False
        with patch.object(obsctl, "connection_options", return_value={}), \
                patch.dict(os.environ, BETTERFACE_TEST_COLLECTION="BF Test", BETTERFACE_TEST_PROFILE="BF Test"), \
                patch.object(record_ab.obs, "EventClient") as factory:
            events = factory.return_value.__enter__.return_value

            def emit(state, path):
                callback = events.callback.register.call_args.args[0]
                callback(SimpleNamespace(output_state="OBS_WEBSOCKET_OUTPUT_" + state, output_path=path))
                self.replies["GetRecordStatus"]["outputActive"] = state == "STARTED"
                self.replies["GetOutputList"]["outputs"] = [{"outputName": "file", "outputActive": True}]
                self.replies["GetOutputSettings"] = {"outputSettings": {"path": path}}

            def replace(*args):
                emit("STOPPED", "test.mp4")
                emit("STARTED", "other.mp4")

            self.client.start_record.side_effect = lambda: emit("STARTED", "test.mp4")
            self.client.trigger_media_input_action.side_effect = replace
            with self.assertRaisesRegex(RuntimeError, "ownership lost"):
                record_ab.record_take(self.client, 1)
            self.client.stop_record.assert_not_called()

    def test_setup_requires_idle_test_collection_before_sync(self):
        with patch.object(obsctl, "client", return_value=self.client), \
                patch.dict(os.environ, BETTERFACE_TEST_COLLECTION="BF Test", BETTERFACE_TEST_PROFILE="BF Test"), \
                patch.object(obsctl, "sync_data") as sync:
            with self.assertRaisesRegex(RuntimeError, "active OBS outputs"):
                obsctl.cmd_setup(None)
            self.replies["GetOutputList"]["outputs"] = []
            self.replies["GetStreamStatus"]["outputActive"] = False
            with self.assertRaisesRegex(RuntimeError, "collection"):
                obsctl.cmd_setup(None)
            sync.assert_not_called()
            self.replies["GetSceneCollectionList"]["currentSceneCollectionName"] = "BF Test"
            with self.assertRaisesRegex(RuntimeError, "profile"):
                obsctl.cmd_setup(None)
            sync.assert_not_called()
            self.replies["GetProfileList"]["currentProfileName"] = "BF Test"
            self.assertIs(obsctl.idle_client(), self.client)


if __name__ == "__main__":
    unittest.main()
