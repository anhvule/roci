# 01: A pack declares a form for starting a goal

**What to build:** the owner starts a goal from a form with one field per input, instead of one text box. Spec: "A form for starting a goal".

- A pack's intake entry may carry an optional list of fields: name, label, kind (text, long text, link, list of links, choice), required or not. A choice takes its options from a list or from a named key of the pack's config.
- The board draws the form for an entry with fields and creates the goal through the existing route, with the values as inputs. A field may be marked as a link Roci watches, and then goes to the goal's links.
- An entry without fields keeps today's text box. The sample pack under `tests/fixtures` gains one entry with fields.
- `BUILD-WORKFLOWS.md` and `README-dev.md` describe the new keys.

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] A pack with fields shows a form on the board; submitting it creates a goal whose inputs and links hold the values
- [x] A required field left empty stops the submit with a message at the field
- [x] A pack without fields looks and works as before
- [x] A bad field (unknown kind, no name) fails the pack load with the file and field named
- [x] Board browser tests cover the form on a phone width and a desktop width
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [x] A dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request

## Answer

An intake entry in `pack.toml` may carry `fields`. Each has a `name`, a `label` and a `kind` (`text`,
`long_text`, `link`, `links`, `choice`), and may have `required` and `watch`. A choice has `options`
(a list) or `options_from` (a key of the pack's config). The loader checks them, `/v1/workflows`
serves them, and "Start goal" on the board draws the form and posts to `v1/goals` as before.

**Decided here**

- **A title is always asked.** The route needs one, so the form starts with a title box; the fields
  take the place of the "Details" box. The goal's words are its title.
- **A watched field is an input and a link.** The ticket form of the board already sends both, and a
  template can then read the value in one place. A field that is not watched is an input only.
- **Every field is sent, also an empty one** (`""`, or `[]` for a list of links). A template that names
  a missing input is an error, so an optional field left empty would stop the goal. An empty watched
  field gives no link.
- **`watch` works for any kind**, because a ticket can be linked by its key, which is not a URL.
- **`options_from` takes a list of words, or of tables with a `name`** (the shape the spec gives the
  repos). Only the names reach the board; paths and commands stay in the core.
- **A choice with no options** is not a load error, since a home may not have set the key. The form says
  which key to set.
- **`agent`, `ai` and `machine` cannot be field names**: the form sets those inputs with its own
  selectors. An unknown key in a field fails the load, as in a workflow step.
- A link must start with `http://` or `https://`; else the message is at the field.

**Differs from the ticket:** nothing.

**Shown by:** the loader tests (each bad field with its file and field), the view data tests (what the
board is served, the instance's config on top) and the browser tests at 390 and 1440 px. An older core
loads a pack with fields and shows its text box.

**Left open**

- The checks are the board's. A goal of such a kind started by the CLI, HTTP, a schedule or chat is not
  checked against the fields, so its inputs may be missing. Checking them in the route would refuse
  goals that start today.
- The front door agent is not told about the fields.
- An entry of `options_from` that has no name is left out without a message.
- The box about existing packs is not ticked: no key was renamed or removed and the built-in packs load
  as before, but the homes' packs were not loaded here. An intake entry of a home that already has a key
  `fields` with another meaning would now fail to load.
- The boxes about the homes' pack suites, CI and the pull request are the overseer's.
