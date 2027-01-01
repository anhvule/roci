# What Autopilot's `status --json` says

Copies from the Autopilot repo, `tests/fixtures/status-json-full.json` (`full.json`) and `tests/fixtures/status-json-v1.json`
(`oldest.json`), at 0.7.117. Copy them again when Autopilot adds a key; its `docs/status-for-programs.md` says which, and what for.

- `full.json` has every key Autopilot can say. Since the last copy, which was of 0.7.111, these came: `day` (0.7.113, and its
  `token_ceiling`, `reached` and `waiting` in 0.7.117), `tickets[].cap` (0.7.114), `tickets[].warned` (0.7.115) and `tickets[].questions`
  (0.7.116), with the ticket APP-27, which waits at its token cap.
- `oldest.json` is the oldest status the pack supports: version 1 with none of the optional keys.

Only names differ from the originals: the ticket ids and the repo are example names, because this repo names no install
(`tests/test_generic.py`). From a checkout of Autopilot:

```
for f in full:full v1:oldest; do
  sed -e 's/IOS-/APP-/g' -e 's/"ios"/"my-app"/g' -e 's#/repos/ios/#/repos/my-app/#g' \
    tests/fixtures/status-json-${f%:*}.json > <this folder>/${f#*:}.json
done
```

Then run `python3 -m unittest tests.autopilot.test_status_fixtures`. A key that the pack does not read fails it: have the pack read the
key, or name it in `UNREAD` there with the reason. `tests/live/autopilot_contract.py` says whether the copies are still up to date.
