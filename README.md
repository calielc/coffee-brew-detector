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
- [Recording profiles](#recording-profiles)
- [Entities](#entities)
- [Actions](#actions)
- [Events](#events)
- [Examples](#examples)
- [Tips and troubleshooting](#tips-and-troubleshooting)
- [Development](#development)

## Features

- **Learns by example.** You teach each action once: start a recording, do the action on
  the machine, stop the recording with a name. No thresholds to tune.
- **Fast, local readings.** A Shelly plug is read directly every 0.5 s, so a 30 s brew
  gives a real curve. Any other power sensor works too, at its own update rate.
- **One counter per action.** Every profile you record gets a lifetime counter, ready
  for statistics, dashboards and the Energy panel.
- **Drink events.** Drinkable profiles fire an event each time they are counted, for
  your own automations.
- **Wave log.** The last 1000 waves are kept with their features and curve, for later
  analysis.

## How it works

1. **Waves.** The power is split into *waves*. A wave starts when the power goes above
   5 W and ends after 20 s below 5 W. Idle time at the end is trimmed off.
2. **Features.** Each wave is described by its peak power, energy, duration, the time
   above 1000 W (heater) and above 1600 W (power-up burst), the power at the start, and
   the time since the previous wave.
3. **Matching.** A finished wave is compared with every recorded example. The nearest
   example names the wave. When no example is close enough, the wave stays *unknown*
   and is not counted.
4. **Counting.** A matched wave adds one to its profile's counter. If the profile is
   drinkable, a drink event is fired.

## Requirements

- Home Assistant 2025.6 or newer (2026.3 or newer to show the integration's icon).
- A smart plug with a power sensor between the wall and the coffee maker.
- Recommended: a **Shelly** plug (gen 1 or gen 2+) on the local network. Shelly's own
  Home Assistant sensor updates only every 5 to 15 s, which is too slow for short brews,
  so the integration reads the plug directly over HTTP. No cloud, no password needed.

## Installation

### HACS (custom repository)

1. In HACS, open the menu (three dots) and select **Custom repositories**.
2. Add `https://github.com/calielc/coffee-brew-detector` with the type **Integration**.
3. Find **Coffee Brew Detector** in HACS and select **Download**.
4. Restart Home Assistant.

> The repository is private. HACS needs a GitHub token with access to it.

### Manual

1. Copy `custom_components/coffee_brew_detector` into the `custom_components` folder of
   your Home Assistant configuration.
2. Restart Home Assistant.

## Configuration

1. Go to **Settings → Devices & services → Add integration** and select
   **Coffee Brew Detector**.
2. Give the coffee maker a name and pick the **power sensor** of its plug.
3. On the next step, check the **plug address**. When the power sensor belongs to a
   Shelly device, the address is filled in for you. Leave it empty to use the power
   sensor's own updates instead.
4. Set **Read every** (default 0.5 s).

You can change the plug address and the reading interval later with **Configure**.
Add one entry per coffee maker.

## Recording profiles

A profile is one thing the machine does: a power-up, a rinse, a cup, an espresso. Record
each one like this:

1. Call **Start recording** (`coffee_brew_detector.start_recording`).
2. Do the action on the coffee maker and wait until it is finished.
3. Call **Stop recording** (`coffee_brew_detector.stop_recording`) with:
   - `profile`: a name, for example `Espresso`;
   - `drink`: `true` if it makes something to drink, else `false`.

```yaml
action: coffee_brew_detector.stop_recording
data:
  profile: Espresso
  drink: true
```

The recording keeps its main wave (the one with the most energy) as the example. Other
waves in the same recording, such as a short preheat, are logged but do not teach the
profile. You can start the recording a few seconds early and stop it a few seconds late:
the quiet time around the wave is trimmed off.

A counter for the profile appears right away. Record each action again in other
situations (cold machine, warm machine, right after another drink) to make matching
more reliable. Each recording adds an example to the profile.

To fix a wave that was counted wrong, call **Label wave** right after it. It moves the
last wave to the profile you name. To take back a count altogether, call
**Remove last count**:

```yaml
action: coffee_brew_detector.remove_last_count
data:
  profile: Rinsing off
```

## Entities

Each coffee maker is one device with these entities:

| Entity | Type | Description |
| --- | --- | --- |
| **Running** | Binary sensor | On while a wave is in progress. |
| **Profile** | Sensor | The profile of the last wave, `unknown` when nothing matched, or `recording` / `detecting` while busy. Attributes show the recorded profiles, the reading source, and the features and curve of the last wave. |
| **&lt;Profile name&gt;** | Sensor | One per recorded profile: how many times it was counted in total (state class `total`, so a removed count lowers it in the statistics too). Attributes show whether it is drinkable and how many examples it has. |

## Actions

All actions take an optional `config_entry_id`. You only need it when you have more than
one coffee maker.

| Action | Fields | Description |
| --- | --- | --- |
| `start_recording` | | Start a recording. Waves are kept apart instead of being counted. |
| `stop_recording` | `profile`, `drink` (both required) | Stop the recording and save its main wave as an example of the profile. Creates the profile and its counter when the name is new. Returns the saved example. |
| `label_wave` | `profile`, `drink` (optional) | Label the last wave (or the recorded waves) as a profile, without a new recording. |
| `remove_last_count` | `profile` (optional) | Undo the most recent count, or the most recent count of one profile. The wave stays in the log but is no longer counted. Returns the profile and its new count. |
| `delete_profile` | `profile` | Forget a profile and its examples. Its counter keeps its value. |
| `start_detection` | | Resume detection. |
| `stop_detection` | | Pause detection, for example while descaling. Nothing is counted until it is resumed. |

## Events

`coffee_brew_detector_drink` is fired each time a drinkable profile is counted:

| Field | Example | Description |
| --- | --- | --- |
| `entry_id` | `01M8GNT3S6…` | The coffee maker's config entry. |
| `profile` | `Cup` | The matched profile. |
| `count` | `42` | The profile's new lifetime count. |
| `energy_wh` | `10.71` | Energy of the wave. |
| `duration_s` | `50.4` | Length of the wave. |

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

Count drinks per day with a **Utility meter** helper: use a profile's counter as the
input sensor and set the meter cycle to **Daily**.

## Tips and troubleshooting

- **A wave stays `unknown`.** It is not close enough to any example. Record the action
  once more in the same situation to add an example.
- **Short standby blips.** Some machines draw a few watts now and then while idle. They
  make short waves that the *Running* sensor shows. They are normally `unknown` and are
  not counted.
- **The Profile sensor says `entity` as reading source.** The plug did not answer 10
  times in a row, so the integration fell back to the power sensor. It switches back
  by itself when the plug answers again.
- **Descaling or cleaning.** Use `stop_detection` before and `start_detection` after, so
  those waves are not counted.

## Development

`detector.py` has no Home Assistant imports, so the wave detection can be tested with
plain Python. The scripts in `tests/` replay recorded power data through it. The input
is a JSON list of `[unix_seconds, watts]` pairs, for example exported from the power
sensor's history:

```bash
python tests/replay_check.py power.json    # wave detection
python tests/profile_check.py power.json   # profile matching (N=examples per profile)
```
