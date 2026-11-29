# Changelog: fix-profile

## 2026-11-29

- Created from a real fix: a rinse at 10:42 (Amsterdam) was not counted. Its 6-second
  curve started straight at 47 W, while the only Rinsing off example had a 2-second 15 W
  start, so the curves were 12% apart (limit 8%). Adding the wave as a second example and
  correcting the counter with `set_count` fixed it.
- The listing, the comparison and the import data are a script (`scripts/waves.py`) because
  they are the same every time and need the integration's own matching code to give the same
  scores as Home Assistant.
- The skill only reads the storage file and changes things through the integration's
  actions: the storage file is Home Assistant's internal state, and the actions validate
  their input.
- Short waves (a rinse) are fragile: a few seconds that start differently are a large part of
  the curve. Adding examples is the first fix; changing the matching is for when it keeps
  happening.
