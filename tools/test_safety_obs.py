#!/usr/bin/env python3
"""Fault-injection integration test against local OBS and the dedicated audit collection.

Requires a BETTERFACE_TEST_FAULTS build and a running loopback-only RTMP stream.
Never run against a user's live collection. Results/screenshots go to the supplied directory.
"""
import base64
from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import sys
import time

import numpy as np
from PIL import Image
from obsctl import ROOT, client, latest_log


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def check_environment():
    require(req('GetProfileList')['currentProfileName'] == 'BetterFace Safety Test',
            'Select the dedicated safety test profile')
    require(req('GetSceneCollectionList')['currentSceneCollectionName'] == 'BetterFace Safety Test',
            'Select the dedicated safety test collection')
    require(req('GetCurrentProgramScene')['currentProgramSceneName'] == scene, 'Wrong test scene')
    service = req('GetStreamServiceSettings')['streamServiceSettings']
    require(service['server'] == 'rtmp://127.0.0.1:19358/live', 'Expected the loopback RTMP service')
    stream = req('GetStreamStatus')
    require(stream['outputActive'] and not stream['outputReconnecting'], 'Local test stream unavailable')
    require(not req('GetRecordStatus')['outputActive'], 'OBS is recording')
    active = [item for item in req('GetOutputList')['outputs'] if item['outputActive']]
    require(len(active) == 1 and active[0]['outputKind'] == 'rtmp_output', 'Expected only the RTMP test output')
    expected = (ROOT / 'VERSION').read_text().strip() + '-test'
    prefix = '[BetterFace] loaded, version '
    lines = log.read_text(errors='replace').splitlines()
    loads = [line.split(prefix, 1)[1] for line in lines if prefix in line]
    require(loads and loads[-1] == expected, 'Expected a matching fault-injection build')


@contextmanager
def disable_normal_filter():
    args = dict(sourceName=source, filterName='BetterFace Audit')
    original = req('GetSourceFilter', **args)['filterEnabled']
    try:
        req('SetSourceFilterEnabled', **args, filterEnabled=False)
        yield
    finally:
        req('SetSourceFilterEnabled', **args, filterEnabled=original)


def req(name, **args):
    return c.send(name, args, raw=True)


def media(action):
    req('TriggerMediaInputAction', inputName=source, mediaAction='OBS_WEBSOCKET_MEDIA_INPUT_ACTION_'+action)


def shot(label):
    s = req('GetSourceScreenshot', sourceName=scene, imageFormat='png', imageWidth=540, imageHeight=960)
    data = base64.b64decode(s['imageData'].split(',', 1)[1])
    (out/(label+'.png')).write_bytes(data)
    return np.asarray(Image.open(io.BytesIO(data)).convert('RGB'))


def set_enabled(target, enabled):
    req('SetSourceFilterEnabled', sourceName=target, filterName=name, filterEnabled=enabled)
    time.sleep(.15)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit('usage: test_safety_obs.py NEW_PRIVATE_OUTPUT_DIRECTORY')
    os.umask(0o077)
    source, scene, name = 'Audit Portrait', 'Stability Test', 'Safety Injection Test'
    c = client()
    log = latest_log()
    check_environment()
    out = Path(sys.argv[1])
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    cases = [(p, source) for p in ['conversion', 'input', 'vb_create', 'vb_data', 'mask',
             'geom_pass', 'seg_texture', 'warp_texture', 'BlurH', 'Down', 'Smooth',
             'technique', 'pass_begin', 'Final']]
    cases += [(p, scene) for p in ['stage_create', 'stage_map', 'Draw']]
    with (out/'fault-results.jsonl').open('x', buffering=1) as report, disable_normal_filter():
        for point, target in cases:
            check_environment()
            row = {'point': point, 'target': target, 'start': time.time()}
            mark = len(log.read_text(errors='replace'))
            before = req('GetStreamStatus')
            media('RESTART')
            time.sleep(.4)
            req('CreateSourceFilter', sourceName=target, filterName=name, filterKind='betterface_filter',
                filterSettings={'smooth':60, 'slim':30, 'whiten':10, 'rosy':20, 'lift':50,
                                'neck':True, 'protect':True, 'debug':False, '_test_fault':point})
            try:
                deadline = time.monotonic()+15
                while '[BetterFace] safety bypass:' not in log.read_text(errors='replace')[mark:]:
                    require(time.monotonic()<deadline, f'{point}: failure was not triggered')
                    time.sleep(.2)
                # Even a saved or API-supplied true must be normalized back to false.
                settings = req('GetSourceFilter', sourceName=target, filterName=name)['filterSettings']
                require(settings['protect'] is False, f'{point}: background protection was enabled')
                media('PAUSE')
                # FFmpeg/OBS may still drain queued 59.94 fps frames after acknowledging pause.
                # Wait for identical pictures; never loosen the raw-pixel assertion to mask motion.
                time.sleep(1)
                failed = shot(point+'_failed')
                for _ in range(10):
                    time.sleep(.3)
                    settled = shot(point+'_settled')
                    if np.array_equal(failed, settled):
                        break
                    failed = settled
                else:
                    raise RuntimeError(f'{point}: media did not settle after pause')
                row['paused_media'] = req('GetMediaInputStatus', inputName=source)
                set_enabled(target, False)
                raw = shot(point+'_raw')
                require(np.array_equal(failed, raw), f'{point}: failed output differs from original')
                require(float(raw.std())>5, f'{point}: image is blank')
                # Remove the simulated fault and toggle the filter: the bypass must stay latched.
                req('SetSourceFilterSettings', sourceName=target, filterName=name,
                    filterSettings={'_test_fault':'', 'protect':True})
                set_enabled(target, True)
                latched = shot(point+'_latched')
                require(np.array_equal(latched, raw), f'{point}: settings/toggle reset the bypass')
                media('PLAY')
                media('PLAY')
                time.sleep(.5)
                moving1 = shot(point+'_moving1')
                time.sleep(2.6)
                moving2 = shot(point+'_moving2')
                require(not np.array_equal(moving1, moving2), f'{point}: picture stopped advancing')
                after = req('GetStreamStatus')
                require(after['outputActive'] and not after['outputReconnecting'], f'{point}: test stream stopped')
                require(after['outputTotalFrames']>before['outputTotalFrames']+60, f'{point}: too few frames')
                require(after['outputSkippedFrames']==before['outputSkippedFrames'], f'{point}: frames skipped')
                output = log.read_text(errors='replace')[mark:].splitlines()
                injected = '[BetterFace] injected fault: '
                hits = [line.split(injected, 1)[1] for line in output if injected in line]
                require(hits == [point], f'{point}: wrong or missing fault injection')
                lines = [line for line in output if '[BetterFace] safety bypass:' in line]
                require(len(lines)==1, f'{point}: repeated failure logging/retries')
                row.update(passed=True, raw_equal=True, latch_preserved=True, moving=True,
                           output_frames=after['outputTotalFrames']-before['outputTotalFrames'], bypass_count=len(lines))
            except Exception as e:
                row.update(passed=False, error=type(e).__name__)
                raise
            finally:
                row['end']=time.time()
                try:
                    req('RemoveSourceFilter', sourceName=target, filterName=name)
                    media('PLAY')
                except Exception:
                    row.update(passed=False, cleanup_failed=True)
                    raise
                finally:
                    result = json.dumps(row, ensure_ascii=False)
                    report.write(result+'\n')
                    print(result, flush=True)
    print(json.dumps({'completed':True,'cases':len(cases)}, ensure_ascii=False), flush=True)
