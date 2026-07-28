# Changelog

All notable public changes are documented in this file.

## [1.11.0] - 2026-07-28

Initial open-source release.

### Added

- Windows launcher, local FastAPI admin console, browser Profile management, and Android client.
- Short-lived App pairing codes and per-install authentication tokens.
- Ordered account rotation with per-account runtime limits and latest-heartbeat account visibility.
- Multi-image rule references and optional local ONNX CLIP similarity filtering.
- Automatic visual model setup, validation, cancellation, diagnostics, and cache maintenance.

### Fixed

- Hardened long-running backend, watchdog, launch-intent, and Profile ownership behavior.
- Improved native quick-login clicking and background click diagnostics.
- Bound visual embedding caches to the installed model revision.
- Added a bounded visual inference queue and isolated image input failures from model circuit breaking.
- Prevented model setup progress from being overwritten by periodic admin UI refreshes.

### Security

- Replaced shared credentials with locally generated tokens and explicit App pairing.
- Added private security reporting guidance and release secret scanning.

[1.11.0]: https://github.com/ruoxingzhi/Xianyu-Hunter-Pro/releases/tag/v1.11.0
