# 01: A pack declares a form for starting a goal

**What to build:** the owner starts a goal from a form with one field per input, instead of one text box. Spec: "A form for starting a goal".

- A pack's intake entry may carry an optional list of fields: name, label, kind (text, long text, link, list of links, choice), required or not. A choice takes its options from a list or from a named key of the pack's config.
- The board draws the form for an entry with fields and creates the goal through the existing route, with the values as inputs. A field may be marked as a link Roci watches, and then goes to the goal's links.
- An entry without fields keeps today's text box. The sample pack under `tests/fixtures` gains one entry with fields.
- `BUILD-WORKFLOWS.md` and `README-dev.md` describe the new keys.

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

- [ ] A pack with fields shows a form on the board; submitting it creates a goal whose inputs and links hold the values
- [ ] A required field left empty stops the submit with a message at the field
- [ ] A pack without fields looks and works as before
- [ ] A bad field (unknown kind, no name) fails the pack load with the file and field named
- [ ] Board browser tests cover the form on a phone width and a desktop width
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [ ] A dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request
