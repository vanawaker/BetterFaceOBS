# Development

## Components

- `plugin/src/tracker.mm`: Apple Vision face detection, tracking, landmarks, and person segmentation.
- `plugin/src/geometry.cpp`: face geometry and skin masks.
- `plugin/src/frame-convert.cpp`: input-frame conversion.
- `plugin/src/betterface-filter.cpp`: OBS callbacks, GPU passes, and failure bypass.
- `plugin/data/betterface.effect`: skin processing and geometric warp shaders.

Source frames and inference remain in the local process. The plugin does not implement a network
client. Optional diagnostic dumps are enabled only through `BETTERFACE_DUMP`; they contain facial
landmarks and should remain private unless reviewed and intentionally shared.

## Dependencies

OBS headers are fetched from the official OBS repository at tag `31.0.0`, commit
`0b2c85845e20f41c612cfe2583e380bd436b6b3c`. Keep the upstream license with the header checkout.
The compiled plugin links to libobs inside the installed OBS application and system frameworks.
The tracker uses the system Vision API rather than a separately distributed model.
BetterFace is licensed under GPL-2.0-or-later. See LICENSE and THIRD_PARTY_NOTICES.md;
both documents are copied into the installed bundle resources.

## Packaging

Run `./tools/package.sh` to build the version in `VERSION`. To package a tested plugin,
run `./tools/package.sh "$(cat VERSION)" build/BetterFace.plugin`. Keep intermediate files in
`build/` private. These can contain file ownership metadata even when the final package is clean.
The verifier accepts the unsigned product archive and ad-hoc signed plugin used here.
Use it only on trusted local builds. Check the downloaded installer against the tested plugin
before announcing a release.

```sh
python3 tools/package_verify.py "$(cat VERSION)" "dist/BetterFace-for-OBS-$(cat VERSION).pkg" --reference build/BetterFace.plugin
```

## Local test tools

Optional Python dependencies: `obsws-python`, `numpy`, and `Pillow`; video comparisons also need
FFmpeg. Use a separate OBS test profile and scene collection. Test scripts can change settings,
recreate filters and sources, start recording, or restart OBS; never run them during a live show.
Provide your own redistributable or private test clips. No captured footage is included here.

Configure local obs-websocket credentials using `OBS_WEBSOCKET_PASSWORD`, or the gitignored
`.obsws_password` file at the checkout root. Do not put a real password in commands, examples,
source files, logs, or Git commits. The helper connects only to localhost.

```sh
python3 tools/obsctl.py setup testmedia/duo.mp4
python3 tools/obsctl.py set smooth=60 slim=30
python3 tools/obsctl.py shot comparison --at 4 --settle 2.5
```

Select the `BF Test` scene collection and profile before using the commands above. Set
`BETTERFACE_TEST_COLLECTION` and `BETTERFACE_TEST_PROFILE` to use other dedicated names. The tools check for
active outputs before changing OBS. Use fresh names for captures and keep recordings private.
`obsctl.py load` can replace the shader only in an ad-hoc signed test build. It preserves the
license files and verifies the new signature. Install candidates only with OBS closed.
Use a standard single-file recording output for `record_ab.py`. Keep the test session
dedicated to the run. If the tool loses track of the recording, check its state in OBS
before continuing. The check and the stop request are separate operations.

`tools/build_replay.sh` builds offline landmark and warp-analysis tools. `BETTERFACE_PROFILE=1`
enables timing logs. `BETTERFACE_TEST_FAULTS=1 ./tools/build_plugin.sh` builds a plugin with
the `-test` version suffix. It accepts hidden fault injection settings. Keep it in the test
environment. Run `python3 -O tools/test_guards.py` to test the helper checks without contacting OBS.

The fault test expects a profile and collection both named `BetterFace Safety Test`, scene `Stability Test`,
media input `Audit Portrait`, normal filter `BetterFace Audit`, and a loopback RTMP endpoint at
`rtmp://127.0.0.1:19358/live`. It requires the matching test build with only the local RTMP
stream active. Run `python3 tools/test_safety_obs.py build/new-private-results` with a fresh
output directory. It creates and removes its own `Safety Injection Test` filter.

For rotation regression testing, build the replay tools and run
`python3 tools/test_rotation.py portrait.mp4 build/rotation-check`. Use a clear upright 9:16
single-face clip with at least 125 frames, visible background, and a nearly still ending.
The check compares exported source landmarks and the final person mask against the upright
baseline. It checks each mask's frame number and exercises direction changes, gaps, cancellation,
and segmentation off and on within one tracker. A paused frame keeps its matching mask.
The first new frame after a gap of over 250 ms discards the old mask. The waits for analysis
are confined to replay.
Raw tracker dumps stay in upright coordinates. Use a new private output directory
for each run as it contains derived footage, landmarks and masks.

## Rendering constraints

OBS clears effect parameters after each technique; set all uniforms for every pass. Preserve blend,
framebuffer, and linear-sRGB state before handing control back to OBS. Background protection must
remain disabled until temporal alignment and compositing have independent validation.

Compare face tracking and geometry under motion, turns, occlusions, and different face sizes.
Use static comparisons for image regressions and moving video for temporal behavior. Keep test
results separate from portable source archives and review any screenshots before publishing them.
