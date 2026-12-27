---
status: accepted
---

# Keep watchdog threshold as an integer count of missed CoAP intervals

We keep the watchdog threshold option (`missed_package_count`) as an integer count of consecutive missed CoAP update intervals (presented in the options flow as a `NumberSelector` in `box` mode with a translated `intervals` unit) and omit it on status-nudge models (which keep a fixed 30-minute window), rather than migrating to a wall-clock `DurationSelector`.

## Considered Options

- **Keep integer missed-interval count (`missed_package_count`, `1–20`, `box` selector):** Non-breaking for existing config entries and scales faithfully with the device-reported CoAP `Max-Age` interval (`self._timeout`, defaulting to 60 seconds).
- **Migrate to a wall-clock `DurationSelector`:** Reads more directly as minutes/seconds, but decouples from device-reported CoAP `Max-Age` values and requires migrating existing `entry.options`.
- **Expose configurable timeout on status-nudge models:** Unnecessary complexity for push-on-change firmware where short windows trigger frequent display nudges and CoAP stack stalls.

## Consequences

- Existing `entry.options["missed_package_count"]` values continue working without a config entry migration.
- Options forms pre-fill from each model's configured default (`model_config.missed_package_count`) and omit `missed_package_count` from `entry.options` when the submitted value equals that default, so entries continue inheriting future model-default tuning.
- Status-nudge models render only the **Enable update watchdog** toggle with copy documenting their fixed 30-minute interval.
