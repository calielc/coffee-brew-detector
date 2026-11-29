---
name: fix-profile
description: >
  Fix a Coffee Brew Detector wave that was missed, counted as the wrong profile, or counted
  when it should not have been: find the wave, see why it matched as it did, add it as an
  example of the right profile, and correct the counters. Use when the user says a cup,
  espresso, rinse or other action "did not count", "counted wrong" or "counted twice", or asks
  to import a wave into a profile.
---

# Fix a profile

Work through the integration's actions only. Read the storage file, never write it.

Inputs: the Home Assistant config folder (or the file `.storage/coffee_brew_detector.<entry_id>`)
and, from the user, what happened and roughly when.

## 1. Find the wave

```bash
python .claude/skills/fix-profile/scripts/waves.py list --storage <config> --last 15
```

Times are UTC; convert them to Home Assistant's time zone when talking to the user. Pick the
wave by time, peak and length. A wave with `profile: null` was not recognised; `counted` shows
which counter it went to.

If there is no wave at the time, nothing was detected: check the Status sensor's
`start_threshold_w` and `reading_source`, and stop here.

## 2. See why

```bash
python .claude/skills/fix-profile/scripts/waves.py compare --storage <config> --wave <id> --profile "<right profile>"
```

Each example has a `score` (up to 1.0 matches). Compare `wave_first_points` with each example's
`first_points` and the active times, and tell the user in one or two sentences what differs
(for example a slower start, a longer brew, a pause).

- All scores a little above 1 → normal variation: go to step 3.
- Far above 1, or the active times differ a lot → it may be a different action (a double, hot
  water): ask the user before adding it, or record a new profile with `record_profile`.

## 3. Add the wave as an example

```bash
python .claude/skills/fix-profile/scripts/waves.py example --storage <config> --wave <id> --profile "<right profile>"
```

Call `coffee_brew_detector.import_profile` with that JSON as `profile_data` (no `replace`), so
the example is added next to the existing ones.

## 4. Correct the counters

Read the current counter sensors, then call `coffee_brew_detector.set_count`:

- Missed wave: the right counter + the profile's `count` (1, or 2 for a double).
- Wrong profile: also the wrong counter − its amount.
- Counted but nothing happened: only the wrong counter − its amount.

## 5. Check

Run `compare` again on the same wave: the new example scores 0. Read the counter sensors and
report the old and new values to the user.
