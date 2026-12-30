#!/usr/bin/env python3
"""Record the test clip once per configuration through OBS's own recorder.

record_ab.py VIDEO TAG [--fps N] CONFIG...
CONFIG is "off" (filter disabled) or "name:key=value,key=value" (filter enabled with those settings).
Output in OBS recording directory: TAG_<name>.<format>, each starting at the beginning of the clip.
"""
import argparse
import os
import time
from pathlib import Path
from threading import Event

import obsws_python as obs

import obsctl


def still_recording(cl, path):
    if not path or not cl.send("GetRecordStatus", raw=True)["outputActive"]:
        return False
    outputs = cl.send("GetOutputList", raw=True)["outputs"]
    active = [item for item in outputs if item["outputActive"]]
    if len(active) != 1:
        return False
    settings = cl.send("GetOutputSettings", {"outputName": active[0]["outputName"]}, raw=True)["outputSettings"]
    return (settings.get("path") or settings.get("url")) == path


def record_take(cl, duration):
    # An OBS collection can be changed, or another recording started, during a take.
    # Listen before starting and relinquish ownership on the first stop or restart.
    started, lost = Event(), Event()
    initial_path = None

    def on_record_state_changed(data):
        nonlocal initial_path
        if data.output_state == "OBS_WEBSOCKET_OUTPUT_STARTED" and not started.is_set():
            initial_path = data.output_path
            started.set()
        elif data.output_state != "OBS_WEBSOCKET_OUTPUT_STARTING" or started.is_set():
            lost.set()

    with obs.EventClient(subs=obs.Subs.OUTPUTS, **obsctl.connection_options()) as events:
        events.callback.register(on_record_state_changed)
        obsctl.require_idle(cl)
        cl.start_record()
        if not started.wait(5) or lost.is_set():
            raise RuntimeError("Recording start not confirmed. Check OBS before continuing")
        try:
            # The first play after seeking can report playing without advancing.
            for delay in (0.5, 0.3):
                if lost.wait(delay):
                    raise RuntimeError("Test recording interrupted")
                cl.trigger_media_input_action(obsctl.INPUT, "OBS_WEBSOCKET_MEDIA_INPUT_ACTION_PLAY")
            lost.wait(max(0, duration - 0.3))
        finally:
            obsctl.require_test_context(cl)
            if not still_recording(cl, initial_path) or lost.is_set() or not events.worker.is_alive():
                raise RuntimeError("Recording ownership lost. Check OBS before continuing")
            path = Path(cl.stop_record().output_path)
        if not initial_path or Path(initial_path) != path:
            raise RuntimeError("Recording path changed. Output left in the OBS recording directory")
        return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("tag")
    ap.add_argument("configs", nargs="+")
    ap.add_argument("--fps", type=int, default=0)
    ap.add_argument("--seconds", type=float, default=0)
    a = ap.parse_args()

    os.umask(0o077)
    obsctl.file_label(a.tag)
    for config in a.configs:
        obsctl.file_label(config.partition(":")[0])
    obsctl.cmd_setup(a)
    cl = obsctl.idle_client()
    time.sleep(1.5)
    base = dict(cl.get_source_filter(obsctl.INPUT, obsctl.FILTER).filter_settings)
    dur = a.seconds or float(cl.get_media_input_status(obsctl.INPUT).media_duration or 10000) / 1000.0 - 0.3
    enabled = cl.get_source_filter(obsctl.INPUT, obsctl.FILTER).filter_enabled
    try:
        for cfg in a.configs:
            obsctl.require_idle(cl)
            name, _, pairs = cfg.partition(":")
            on = name != "off"
            if on:
                s = dict(base)
                s["debug"] = False
                for kv in filter(None, pairs.split(",")):
                    k, val = kv.split("=", 1)
                    x = obsctl.parse_value(val)
                    s[k] = int(x) if isinstance(x, float) and x.is_integer() else x
                cl.set_source_filter_settings(obsctl.INPUT, obsctl.FILTER, s, False)
            cl.set_source_filter_enabled(obsctl.INPUT, obsctl.FILTER, on)
            cl.trigger_media_input_action(obsctl.INPUT, "OBS_WEBSOCKET_MEDIA_INPUT_ACTION_PAUSE")
            cl.set_media_input_cursor(obsctl.INPUT, 0)
            time.sleep(1.5)
            path = record_take(cl, dur)
            time.sleep(1.5)
            obsctl.require_idle(cl)
            dst = path.with_name(f"{a.tag}_{name}{path.suffix}")
            # Keep the recording if a previous take already uses this name.
            os.link(path, dst)
            path.unlink()
            print("recorded", dst.name)
    finally:
        obsctl.require_idle(cl)
        cl.set_source_filter_settings(obsctl.INPUT, obsctl.FILTER, base, False)
        cl.set_source_filter_enabled(obsctl.INPUT, obsctl.FILTER, enabled)


if __name__ == "__main__":
    main()
