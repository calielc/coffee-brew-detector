<p align="center">
  <img src="assets/icon@2x.png" alt="Coffee Brew Detector" width="160">
</p>

<h1 align="center">Coffee Brew Detector</h1>

<p align="center">
  A Home Assistant integration that learns what your coffee maker does from its power curve,
  and counts every cup, espresso and power-up.
</p>

<p align="center">
  <img alt="Home Assistant" src="https://img.shields.io/badge/Home%20Assistant-2025.6%2B-41BDF5?logo=homeassistant&logoColor=white">
  <img alt="HACS" src="https://img.shields.io/badge/HACS-custom-orange">
  <img alt="IoT class" src="https://img.shields.io/badge/IoT-local%20polling-success">
</p>

---

## Contents

- [Features](#features)
- [How it works](#how-it-works)
- [Requirements](#requirements)
- [Installation](#installation)
- [Configuration](#configuration)
- [Learning profiles](#learning-profiles)
- [Maintenance](#maintenance)
- [Sharing profiles](#sharing-profiles)
- [Entities](#entities)
- [Actions](#actions)
- [Events](#events)
- [Examples](#examples)
- [Tips and troubleshooting](#tips-and-troubleshooting)
- [Development](#development)

## Features

- **Learns by example.** Open the **Record a profile** dialog (or call one action), give a
  name, do the thing on the machine, and the profile is learned. No thresholds to tune: the
  idle level, the minimum power and the length of pauses inside an action are learned too.
- **Fast, local readings.** A Shelly plug is read directly every 0.5 s, so a 30 s brew
  gives a real curve. Any other power sensor works too, at its own update rate.
- **Counters.** A profile adds to one or more lifetime counters, with an amount each: a
  double espresso adds 2 to Espresso, a power-up followed by a cup adds 1 to Power up and 1
  to Cup. The counters are ready for statistics, dashboards and the Energy panel.
- **Live view.** A sensor shows what the machine is doing while it does it: a power-up
  within seconds, `brewing` about 8 s into a drink, and the drink's name as soon as only one
  is left. A binary sensor is on while a drink is on its way, and each drink fires an event,
  for your own automations.
- **Device controls.** A switch pauses detection (for example while descaling), and a
  button cancels a profile recording.
- **Maintenance.** When the water filter was replaced and the machine descaled, when each
  is due, and a reminder when it is.
- **Wave log.** The last 1000 waves are kept with their features and curve, for later
  analysis.

## How it works

1. **Waves.** The power is split into *waves*. A wave starts 3 W above the learned idle
   level, and at least at 10 W so the machine's idle twitches (up to about 8 W) never
   start or extend a wave. It ends after the machine has been idle for 30 s, or longer than
   the longest pause inside any recorded profile. So an action with several peaks and
   valleys, such as a power-up followed by a preheat, stays one wave. Idle time at the
   end is trimmed off.
2. **Curves.** Each wave keeps its power curve, one reading every 0.5 s, and every
   example of a profile keeps the curve it was learned from.
3. **Matching.** The same action never gives exactly the same curve twice: a burst
   comes a few seconds earlier, a brew runs a bit longer, the power is a little higher.
   So a new wave is compared with each example using
   [dynamic time warping](https://en.wikipedia.org/wiki/Dynamic_time_warping), which
   stretches and shifts the curves in time to line them up first. The distance is the
   average gap that is left, as a share of the peak: two cups are about 2.5% apart, a
   cup and a power-up 14% or more. Up to 8% counts as a match; the nearest example
   names the wave. A wave must also reach half the smallest peak of a profile, so
   standby blips never count. When nothing is close enough, the wave stays *unknown*
   and is not counted. Examples saved without a curve are compared on summary
   features instead (peak, energy, duration, peaks, time above 1000 W and 1600 W).
4. **Two actions in one wave.** When two actions come close together (a power-up and a cup less than 30 s apart), they end up in one wave that matches nothing. Such a wave is split at its idle gaps of 10 s or more, and the split in which every part matches a profile is used (the fewest parts first), so each action is counted. While a wave runs, the early naming looks only at what came after the last such gap, once what came before matches a profile on its own.
5. **Counting.** A matched wave adds to each counter of its profile (see
   [Counters](#counters)). If the profile is brewing, a drink event is fired.
6. **Phases.** A coffee maker works in steps, each at its own power level: grinding and the
   pump alone (about 100 W), pre-heating (600 W), brewing with the heater and pump (1250 W),
   and full heat at power-up (1800 W). The levels are learned from the examples, so another
   machine gets its own. Each step takes about the same time every run, so each profile
   learns its seconds per level, from its examples and from the waves it counted. On one
   machine:

   | Profile | L1 | L2 | L3 (brew) | L4 (full heat) |
   | --- | --- | --- | --- | --- |
   | Rinsing off | 6 s | | | |
   | Power up | 3–7 s | 13–19 s | | 5–15 s |
   | Espresso | 8–10 s | 9 s | 16–18 s | |
   | Cup | 6–10 s | 5–11 s | 27–30 s | |

   The order of the steps is not used: the start (grinding, pre-heating) shuffles a bit
   from run to run, the time per level does not.
7. **Live view.** While a wave runs, its seconds per level only go up. So a profile drops
   out as soon as the wave stays at a level longer than that profile ever does (25% or 3 s
   of margin), and a power-up drops out when there is no full heat within a few seconds.
   The **Current action** sensor shows what is left: `Power up` about 6 s in, `brewing`
   about 8 s into a drink (only drinks are left), and `Cup` once an espresso's time at the
   brew level has passed. The **Brewing** sensor turns on with `brewing`. A cup and an
   espresso start the same way, so which one it is shows only when the espresso would
   stop. The checks run every 2 s in the background, off Home Assistant's event loop.
8. **Ties.** The curves of a cup and an espresso can look alike. When the nearest example
   belongs to a profile whose times per level the wave does not fit, and another matching
   profile does fit them, that one is counted. When the wave matches a profile it does not fit the
   times of, it is also tried as a split: a cold machine heats up, pauses, and then brews a
   cup, and the whole wave can look like a double espresso. If every part matches a profile,
   the parts are counted (a power-up and a cup), not the wave. The **Recent profile** sensor still names a
   profile early when the curve alone is sure.

## Requirements

- Home Assistant 2025.6 or newer (2026.3 or newer to show the integration's icon).
- A smart plug with a power sensor between the wall and the coffee maker.
- Recommended: a **Shelly** plug (gen 1 or gen 2+) on the local network. Shelly's own
  Home Assistant sensor updates only every 5 to 15 s, which is too slow for short brews,
  so the integration reads the plug directly over HTTP. No cloud, no password needed.

## Installation

### Marketplace (recommended)

[![Open your Home Assistant instance and open a repository inside the Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=calielc&repository=coffee-brew-detector&category=integration)

1. Select the button above, or open the Marketplace and search for **Coffee Brew Detector**.
2. Select **Download**.
3. Restart Home Assistant if it asks you to.

### Manual

1. Download `coffee_brew_detector.zip` from the
   [latest release](https://github.com/calielc/coffee-brew-detector/releases/latest).
2. Unzip it into `custom_components/coffee_brew_detector` in your Home Assistant
   configuration folder.
3. Restart Home Assistant.

## Configuration

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=coffee_brew_detector)

Or set it up by hand:

1. Go to **Settings → Devices & services → Add integration** and select
   **Coffee Brew Detector**.
2. Give the coffee maker a name and pick the **power sensor** of its plug.
3. On the next step, check the **plug address**. When the power sensor belongs to a
   Shelly device, the address is filled in for you. Leave it empty to use the power
   sensor's own updates instead.
4. Set **Read every** (default 0.5 s).

You can change the plug address and the reading interval later with **Configure → Fast readings**.
Add one entry per coffee maker.

## Learning profiles

A profile is one thing the machine does: a power-up, a rinse, a cup, an espresso. Learn
each one like this:

1. With the machine idle, open **Settings → Devices & services → Coffee Brew Detector**,
   press **Configure** on the coffee maker and pick **Record a profile**. The dialog has the
   same fields as the **Record profile** action (`coffee_brew_detector.record_profile`),
   which scripts and automations can call instead. Fill in at least:
   - **Profile**: pick an existing profile to add another example, or type a new name, for example `Espresso`;
   - **Brewing**: on if it makes a drink (it turns the **Brewing** sensor on and fires the drink event).

   Press **Submit**. Detection must be on (the **Detection** switch).
2. Do the action on the coffee maker within a minute.
3. That's it. The integration:
   1. confirms the machine is idle and learns its idle level;
   2. records the wave when the action starts;
   3. waits until the machine is idle again, saves the wave as an example and stops.

```yaml
action: coffee_brew_detector.record_profile
data:
  profile: Espresso
  brewing: true
```

Optional fields (the dialog has the same ones):

| Field | Default | Description |
| --- | --- | --- |
| `timeout` | `60` s | How long to wait for the machine to be idle, and again for the action once it is. |
| `settle_time` | `30` s | How long the machine must be idle after the action before the wave is saved. Use more for an action with long pauses. Saved with the profile, so normal detection waits as long. |
| `min_power` | learned | A wave must peak at least this high (W) to be learned, and later to count as this profile. Without it, half the smallest peak of the profile's examples is used. |
| `counters` | the profile's own counter, +1 | What one wave of this profile adds, per counter. See [Counters](#counters). |

The **Status** sensor shows where it is: `waiting_for_idle` (the machine must be idle for a few
seconds first), `waiting_for_wave` (do the action now) and `recording` (the action is running).
Its `recording_step` attribute shows the same step. When it is done, a
`coffee_brew_detector_record_profile` event reports `saved`, `timeout` (no action in
time) or `cancelled`. To stop it early, press the **Cancel recording** button on the device,
or call **Cancel profile recording** (`coffee_brew_detector.cancel_record_profile`).

The recorded wave is counted too, and a counter sensor appears for each new counter right
away. Run it again for the same profile in other
situations (cold machine, warm machine, right after another drink): each run adds an
example next to the others, so matching gets more reliable with every run.

### Counters

Each profile adds to one or more counters, with an amount each. Without `counters`, a
profile adds 1 to a counter with its own name. Some examples:

```yaml
- profile: Power up
  brewing: false
  counters: {"Power up": 1}
- profile: Cup
  brewing: true
  counters: {"Cup": 1}
- profile: Power up + cup          # the morning routine, recorded as one action
  brewing: true
  counters: {"Power up": 1, "Cup": 1}
- profile: Double espresso
  brewing: true
  counters: {"Espresso": 2}
```

In the **Record a profile** dialog, **Counters** is a list. Press **Add** for each counter
one wave adds to, pick the counter (or type a new name) and set the amount. For a double
espresso, add one row: `Espresso`, amount `2`. For the morning routine, add two rows:
`Power up` 1 and `Cup` 1. Leave the list empty for the profile's own counter, +1.

In an action, `counters` is a map of counter to amount:

```yaml
action: coffee_brew_detector.record_profile
data:
  profile: Double espresso
  brewing: true
  counters:
    Espresso: 2
```

There is one sensor per counter, whatever profiles add to it. A double can never be counted
as a single cup by mistake: a wave whose brewing time differs by more than 40% from an
example never matches it. Without a Double espresso profile, a double is not recognised at
all.

To change a profile's counters or brewing flag later, without recording it again, use
**Update profile**:

```yaml
action: coffee_brew_detector.update_profile
data:
  profile: Cup
  counters:
    Cup: 1
    Coffee: 1                       # also keep a total of all drinks
```

The old fields `drink` (for `brewing`) and `counter` + `count` (for one counter) still work.

### Correcting a count

To correct a counter, call **Set count** with the value it should have. The `profile`
field takes the counter's name (for a Double espresso, that is `Espresso`):

```yaml
action: coffee_brew_detector.set_count
data:
  profile: Rinsing off
  count: 1
```

## Maintenance

The integration tracks two maintenance tasks by date: replacing the **water filter** and
**descaling** the machine. Both have the same five entities:

| Entity | Water filter | Descaling |
| --- | --- | --- |
| Last done (date) | Filter last done | Descale last done |
| Next due (date) | Filter due | Descale due |
| Due now (problem) | Filter overdue | Descale overdue |
| How often (days) | Filter interval (default 60) | Descale interval (default 90) |
| Mark as done (button) | Filter mark done | Descale mark done |

1. After replacing the filter or descaling, press its **mark done** button.
2. Set the intervals on the device page. The defaults follow Philips: a filter every 2
   months, descaling about every 3 months.
3. The **overdue** sensor turns on from the due day. Use it for a notification or a red
   tile.

To enter a date from before the integration, use the action:

```yaml
action: coffee_brew_detector.mark_done
data:
  task: filter
  date: "2026-10-02"
```

## Sharing profiles

**Export to file** returns a profile as data, and can write it to a file. **Import from
file** and **Import from data** read the same data back. Use it as a backup before
deleting a profile, to copy profiles to a second coffee maker of the same model, or to
share them with someone who has the same machine.

```yaml
action: coffee_brew_detector.export_to_file
data:
  profile: Cup
  file: coffee/cup.json   # optional; leave it out to only return the data
```

A relative `file` is inside the Home Assistant config folder. Another folder must be in
`allowlist_external_dirs`. The file must end in `.json`, and `.storage` is not allowed. The action returns:

```yaml
format: coffee_brew_detector.profile
version: 2
name: Cup
brewing: true
min_power_w: null
settle_s: null
counters:
  Cup: 1
examples:
  - peak_w: 1353.3
    energy_wh: 10.71
    duration_s: 50.4
    above_heater_s: 27.7
    above_powerup_s: 0
    since_prev_s: 84.4
    start_w: 14.6
    peaks: 2
    longest_valley_s: 4
    curve: [[0, 14.6], [0.5, 14.6], [1, 620.3], ...]
```

Import it from the file, or paste the data under `profile_data`:

```yaml
action: coffee_brew_detector.import_from_file
data:
  file: coffee/cup.json
```

```yaml
action: coffee_brew_detector.import_from_data
data:
  profile_data:
    format: coffee_brew_detector.profile
    version: 2
    name: Cup
    # ...the rest of the exported data
```

An existing profile gets the examples added, or replaced with `replace: true`. `profile`
imports it under another name.

Each example carries its curve, so an imported profile matches just as well as on the
coffee maker it came from. Files exported without curves still import; those examples are
compared on their summary features. Files from older versions (version 1, with `drink`,
`counter` and `count`) still import. Counts are not part of a profile and are not exported.

The older names `export_profile` and `import_profile` still work, with a warning in the log,
and will be removed in a later release. Use `export_to_file` and `import_from_data`.

### Adding a bare wave

A file or `profile_data` does not need to be a whole profile. A single wave is enough: a
`curve` (a list of `[seconds, watts]` points), several `curves`, or `watts` (a list of
readings, with `interval` in seconds, default 0.5). The wave is cleaned the same way as a
live one: the idle before and after is cut off and the time starts at 0.

```yaml
action: coffee_brew_detector.import_from_data
data:
  profile: Lungo
  brewing: true            # needed for a new profile
  counters:
    Lungo: 1
  profile_data:
    watts: [12, 15, 640, 1290, 1300, 1280, 1250, 5]
    interval: 2
```

`profile` is needed for a bare wave. `brewing`, `counters`, `min_power` and `settle_time`
work as in `record_profile`: a new profile needs `brewing`; an existing profile keeps what
it has for fields left out. Fields given here also win over the ones in exported data.

### Adding a wave from history

**Import from history** takes a wave from the recorder's history of the power sensor, for
a drink that was never learned or was missed. Give the time range in which it happened (at
most 2 hours, and within the days the recorder keeps, 10 by default):

```yaml
action: coffee_brew_detector.import_from_history
data:
  profile: Cup
  start: "2026-12-08 09:05:30"   # Home Assistant's time zone
  end: "2026-12-08 09:07:10"
```

By default it only previews and changes nothing. It returns the waves it found in the
range, each with its duration, peak, seconds per power level, how near each profile is
(1 or less matches) and the profile the detector would pick, plus a warning when that is
not the profile given:

```yaml
found_waves: 1
waves:
  - wave_number: 1
    started: "2026-12-08T09:05:41+01:00"
    duration_s: 52.5
    peak_w: 1834
    scores: {Cup: 0.41, Espresso: 1.38}
    detector_would_pick: Cup
added: false
```

Run it again with `preview: false` to add the wave as an example. With `add_counts: true`
the drink is also added to the profile's counters (no drink event is fired for it). When
the range holds more than one wave, give `wave_number`. `entity_id` reads another power
sensor than the coffee maker's.

Seconds of quiet before and after the wave help: the quiet readings at the edges of the
range (below 5% of its peak, at least 3 s in all) give the noise of the idle machine (their
90th percentile, so the tail of a wave at the edge does not count), and
the wave starts 3 W above it, never below 10 W. The response shows it as `idle_level_w` and
`start_level_w`. Without a wave or without that much quiet, the usual start level of the
coffee maker is used. A range of only noise finds no wave.

The recorder stores a reading only when the value changes, so the curve can be coarser
than a live one. The readings are held until the next one and laid on the same 0.5 s grid
as live detection. Where the wave is still in the wave log (`Recent profile` attributes),
`import_from_data` with its curve is exact.

## Entities

Each coffee maker is one device with these entities:

| Entity | Type | Description |
| --- | --- | --- |
| **Status** | Sensor | What the integration is doing: `idle`, `detecting` (a wave is in progress), `waiting_for_idle`, `waiting_for_wave` or `recording` (the three steps of a profile recording) or `paused` (detection is stopped). Attributes: `recording_profile` and `recording_step` while recording, `reading_source` (`plug` or `entity`), the learned idle level (`idle_max_w`), the start threshold (`start_threshold_w`) and the idle time that ends a wave (`quiet_s`). |
| **Recent profile** | Sensor | The last recognised profile, for example `Cup`. It keeps showing it until another profile is recognised. While a wave runs, it changes as soon as only one profile can still fit it, often halfway through brewing; the final match at the end of the wave wins. Attributes: `level_bounds_w` (the learned watts between the power levels); `profiles`, with per profile `brewing`, `counters`, `examples`, `examples_with_curve`, `min_peak_w` and `level_seconds` (shortest and longest seconds per level); and the last wave: its profile (`last_wave_profile`, empty when it matched nothing), `match_distance` (0 is identical to an example, up to 1 is a match), `last_wave_level_seconds`, `last_wave_phase_fits` (the profiles its times fit), `started`, its features and its curve. |
| **Current action** | Sensor | What the machine is doing now: `idle`, `starting` (a wave runs, nothing ruled out yet), `brewing` (only drinks are left), a profile name (only that one is left, for example `Power up` or `Cup`) or `unknown` (no profile does this). See [How it works](#how-it-works). Attributes: `candidates` (the profiles still left), `level` (the power level now) and `level_seconds` (seconds at each level so far). |
| **Brewing** | Binary sensor | On while a drink is on its way: as soon as only drinks are left by their times per level, about 8 s into a drink. Off 5 s after the machine goes idle (short dips inside a cup keep it on), or as soon as only non-drinks (power-up, rinse) are left. Useful for occupancy or lights. |
| **Filter / Descale last done** | Sensor (date) | When the filter was last replaced, or the machine last descaled. |
| **Filter / Descale due** | Sensor (date) | Last done plus the interval. |
| **Filter / Descale overdue** | Binary sensor | On from the due day. |
| **Filter / Descale interval** | Number | Days between, defaults 60 and 90. |
| **Filter / Descale mark done** | Button | Done today. |
| **Detection** | Switch | Off pauses detection (for example while descaling); on resumes it. The same as `stop_detection` and `start_detection`. It is on again after a restart. |
| **Cancel recording** | Button | Stops a running profile recording without saving. Available only while one runs. |
| **&lt;Counter name&gt;** | Sensor | One per counter, whatever profiles add to it (Espresso for Espresso and Double espresso). The lifetime total in `times`, with state class `total`, so a corrected count is also corrected in the statistics. Attributes: `drinkable` (a brewing profile adds to it alone) and `profiles` (which profiles add how much). |

## Actions

All actions take an optional `config_entry_id`. You only need it when you have more than
one coffee maker.

| Action | Fields | Description |
| --- | --- | --- |
| `record_profile` | `profile`, `brewing` (required); `timeout`, `settle_time`, `min_power`, `counters` (optional) | Learn a profile from the next action, then stop by itself. Creates the profile and its counters when the name is new; adds an example otherwise. |
| `update_profile` | `profile`; at least one of `brewing`, `counters`, `settle_time`, `min_power` | Change a profile without recording it again. Counters it no longer adds to keep their count. |
| `cancel_record_profile` | | Stop a running profile recording without saving. |
| `export_to_file` | `profile` (required); `file` (optional) | Return a profile as data, and write it to `file` when given (see [Sharing profiles](#sharing-profiles)). |
| `import_from_data` | `profile_data` (required); `profile`, `brewing`, `counters`, `min_power`, `settle_time`, `replace` (optional) | Add a profile, or bare waves, given in the action. An existing profile gets the examples added, or replaced with `replace: true`. A new profile made from bare waves needs `brewing`. |
| `import_from_file` | `file` (required); the same optional fields | The same, read from a JSON file. |
| `import_from_history` | `profile`, `start`, `end` (required); `brewing`, `counters`, `min_power`, `settle_time`, `entity_id`, `wave_number`, `add_counts`, `replace`, `preview` (optional) | Take a wave from the recorder's history and add it as an example. Previews by default. |
| `export_profile`, `import_profile` | | Old names of `export_to_file` and `import_from_data`, to be removed. |
| `set_count` | `profile` (the counter's name), `count` (both required) | Set a counter's lifetime count, for example to correct a wrong count. Returns the previous and the new count. |
| `delete_profile` | `profile`, `keep_counter` (optional) | Forget a profile and its examples, and remove its counters that no other profile adds to. With `keep_counter: true` the counters and their counts stay. |
| `mark_done` | `task` (`filter` or `descale`), `date` (optional) | The filter was replaced or the machine descaled, today or on `date`. Returns the last done and due dates. |
| `start_detection` | | Resume detection. The same as turning the **Detection** switch on. |
| `stop_detection` | | Pause detection, for example while descaling. Nothing is counted until it is resumed. The pause lasts through a restart. A running profile recording is cancelled. The same as turning the **Detection** switch off. |

## Events

`coffee_brew_detector_drink` is fired each time a brewing profile is counted:

| Field | Example | Description |
| --- | --- | --- |
| `entry_id` | `01M8GNT3S6…` | The coffee maker's config entry. |
| `profile` | `Double espresso` | The matched profile. |
| `added` | `2` | How many drinks it made: the amounts on drink counters only. A counter is a drink counter when a brewing profile adds to it alone (Cup, Espresso), so "Power up + cup" makes 1 drink. |
| `counter` | `Espresso` | The (first) drink counter it added to. |
| `count` | `42` | That counter's new lifetime count. |
| `counters` | `{"Espresso": {"added": 2, "count": 42}}` | Every counter it added to, with the amount and the new count. |
| `energy_wh` | `10.71` | Energy of the wave. |
| `duration_s` | `50.4` | Length of the wave. |

`coffee_brew_detector_record_profile` is fired when a profile recording ends:

| Field | Example | Description |
| --- | --- | --- |
| `entry_id` | `01M8GNT3S6…` | The coffee maker's config entry. |
| `profile` | `Espresso` | The profile being learned. |
| `result` | `saved` | `saved`, `timeout` or `cancelled`. |
| `examples` | `2` | With `saved`: how many examples the profile has now. |
| `features` | `{peak_w: 1340, …}` | With `saved`: the features of the learned wave. |

## Examples

Notify when a drink is made:

```yaml
triggers:
  - trigger: event
    event_type: coffee_brew_detector_drink
actions:
  - action: notify.notify
    data:
      message: "{{ trigger.event.data.profile }} number {{ trigger.event.data.count }} is ready"
```

Count drinks per day with a **Utility meter** helper: use a counter sensor (for example
Cup) as the input sensor and set the meter cycle to **Daily**.

Turn on a light while a drink is on its way:

```yaml
triggers:
  - trigger: state
    entity_id: binary_sensor.coffee_maker_brewing
    to: "on"
actions:
  - action: light.turn_on
    target:
      entity_id: light.kitchen
```

## Tips and troubleshooting

- **Current action stays on `brewing` until the end.** Two profiles with the same times per
  level are still left, for example a cup and a double espresso. Record the action you
  make less often once more, so its times are learned from more than one example.
- **A wave is not recognised** (the **Recent profile** attribute `last_wave_profile` is
  empty, nothing counted). It is not close enough to any example. Record that profile once
  more in the same situation (the **Record a profile** dialog, pick the existing profile) to
  add an example.
- **A count is wrong.** Correct it with `set_count`.
- **Record a profile says detection is off.** Turn the **Detection** switch on first.
- **Short standby blips.** Some machines draw a few watts now and then while idle. They
  stay below the 10 W start threshold, so they start no wave. A blip a bit above it never
  reaches half the smallest profile peak, so it is not counted.
- **The Status sensor says `entity` as reading source.** The plug did not answer 10
  times in a row, so the integration fell back to the power sensor. It switches back
  by itself when the plug answers again.
- **Descaling or cleaning.** Turn the **Detection** switch off before and on after, so
  those waves are not counted, then press **Descale mark done**.

## Development

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/pytest
```

`detector.py` has no Home Assistant imports, so the wave detection tests run on plain
Python; the engine tests need the `homeassistant` package. CI runs the same checks plus
[hassfest](https://developers.home-assistant.io/blog/2020/04/16/hassfest/) and the HACS
validation on every push and pull request.

### Releases

Every pull request is squash merged into `main`, and every merge makes a release with a
new [semantic version](https://semver.org/). The pull request title picks the version, in
the [Conventional Commits](https://www.conventionalcommits.org/) form:

| Title | Version | Example |
| --- | --- | --- |
| `feat!: ...` or a `BREAKING CHANGE:` line | major | 0.2.1 → 1.0.0 |
| `feat: ...` | minor | 0.2.1 → 0.3.0 |
| `fix: ...`, `docs: ...`, `ci: ...` or any other type | patch | 0.2.1 → 0.2.2 |

A check rejects titles that do not have this form. The release workflow writes the version
into the manifest of the release zip; the manifest in the repository stays at `0.0.0`.

`tools/` has scripts that replay recorded power data through the detector. The input is a
JSON list of `[unix_seconds, watts]` pairs, for example exported from the power sensor's
history:

```bash
python tools/replay_check.py power.json    # wave detection
python tools/profile_check.py power.json   # profile matching (N=examples per profile)
python tools/phase_check.py <config>/.storage/coffee_brew_detector.<entry_id>   # phases: replay the wave log
```

## License

[MIT](LICENSE)
