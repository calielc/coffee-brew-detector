# Changelog

From 0.2.1 on, every merge into `main` makes a release, and the changes are listed in the
[GitHub releases](https://github.com/calielc/coffee-brew-detector/releases). This file keeps
the history before that. The project uses [Semantic Versioning](https://semver.org/).

## [0.2.0] - 2026-11-28

### Added
- `detect_profile` action: call it while the machine is idle, do the action, and it records the
  wave and stops by itself once the machine is idle again. It cancels when no action starts
  within a minute. A `coffee_brew_detector_detect_profile` event reports the result.
- `detect_profile` options: `timeout` (default 60 s), `settle_time` (idle time that ends the
  wave, default 30 s, saved with the profile) and `min_power` (lowest peak to learn and later
  count the profile; default half the smallest example peak).
- `cancel_detect_profile` action.
- `export_profile` and `import_profile` actions, sharing one data format, to back up, copy or
  share profiles. Import adds examples to an existing profile, or replaces them.
- `set_count` action to correct a profile's lifetime count.
- The idle level is learned: a wave starts 3 W above the highest idle reading (at least 5 W).
- A wave must reach half the smallest peak of a profile to match it, so small standby blips
  are never counted.
- Waves with several peaks and valleys stay one wave: the wait for idle is at least 30 s, and
  longer than the longest valley in any profile.
- Peak count as a matching feature.
- Brand icon, entity icons and action icons.
- Unit tests, linting and CI (tests, hassfest and HACS validation).

### Changed
- `delete_profile` also removes the profile's counter entity and count, unless `keep_counter`
  is set.
- Profile counters use the `total` state class, so a corrected count is corrected in the
  statistics too.
- Time since the previous wave counts as "long ago" after 5 minutes (was 10).

### Removed
- `start_recording` and `stop_recording`, replaced by `detect_profile`.
- `label_wave`: learning is done by `detect_profile` and count corrections by `set_count`.

## [0.1.0] - 2026-11-27

### Added
- Wave detection from a Shelly plug read every 0.5 s, or any power sensor.
- Profiles learned from recordings, one lifetime counter per profile, drink event.
- Running and Profile entities, wave log of the last 1000 waves.
