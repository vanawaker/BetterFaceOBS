# Privacy

Face detection and beauty processing run locally inside OBS using Apple's Vision framework.
The plugin implements no network client or analytics. Optional development diagnostics can
contain face landmarks. Review them before sharing.

## Release checks

The original v2.0.5 and v2.0.6 installer archives included the build account name in their
outer XAR directory. The initial check of the expanded files missed this metadata. Both
installers and checksum lists were replaced on 2026-12-30. The plugin, resources and component
payloads match the originals. Previously downloaded copies retain their original metadata.

The packaging tool checks the outer directory, bill of materials, expanded contents, version
and plugin signature. It compares each installed file with the input bundle. Builds remap
local source paths and omit debug information. The plugin is ad-hoc signed. The installer
itself is unsigned. See [Development](DEVELOPMENT.md) for the verification command.

The project is associated with the maintainer's public GitHub account, `vanawaker`.
Review future source archives, history and release assets separately for credentials,
private footage, diagnostics and identifying details outside these checks.
