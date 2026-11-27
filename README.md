# Coffee Brew Detector

Home Assistant integration that counts what a coffee maker does from its power curve.

- Add a device by picking the coffee maker's power sensor. A Shelly plug behind it is
  read directly every 0.5 s; otherwise the sensor's own updates are used.
- Entities: **Running** (a wave is in progress) and **Profile** (the last matched
  profile), plus one lifetime counter per profile you record.
- A wave starts above 5 W and ends after 20 s below it. Each wave is matched to the
  nearest recorded example; waves too far from every example stay unknown.
- Drinkable profiles fire a `coffee_brew_detector_drink` event when counted.

## Record a profile

1. Call `coffee_brew_detector.start_recording`.
2. Do the action on the coffee maker (power up, espresso, cup, ...).
3. Call `coffee_brew_detector.stop_recording` with `profile` (for example
   `Espresso`) and `drink` (`true` or `false`).

The recording keeps its main wave (most energy) as the example; the idle time
before and after it is trimmed. A counter for the profile is created.

## Actions

`start_recording`, `stop_recording`, `label_wave` (label the last wave),
`delete_profile`, `start_detection`, `stop_detection`. Each takes an optional
`config_entry_id` when there is more than one coffee maker.
