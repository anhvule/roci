"""The pack loader: good packs load, each bad file of CONTRACTS § 7 is rejected naming file and field."""

import os
import tempfile
import textwrap
import unittest

from roci.packs import LoadError, load_pack, load_packs

SAMPLE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures", "pack_sample")

PACK = """
name = "{name}"
version = "1"
intake = [{{ kind = "thing", workflow = "flow", describe = "a thing" }}]
[[effect]]
kind = "note.send"
class = "adapters.note.Note"
policy = "tap"
"""
WORKER = """
name = "w"
backend = "fake"
"""
FLOW = """
name = "flow"
handles = ["thing"]
start = "build"

[step.build]
type = "job"
worker = "w"
enter = ["note.send:hi"]
on.ok = "wait"
on.partial = "manager"
on.failed = "end.dropped"
on.lost = "manager"

[step.wait]
type = "wait"
for = ["github.pr.merged"]
on."github.pr.merged" = "end.done"
after = "1d -> end.parked"
"""
HOOKS = "def route(view):\n    return 'w'\n"
NOTE = "class Note:\n    kind = 'note.send'\n"


class LoaderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def make(self, name="p", **files):
        root = os.path.join(self.tmp.name, name)
        base = {"pack.toml": PACK.format(name=name), "workers/w.toml": WORKER, "workflows/flow.toml": FLOW,
                "hooks.py": HOOKS, "adapters/note.py": NOTE}
        base.update(files)
        for rel, text in base.items():
            if text is None:
                continue
            path = os.path.join(root, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write(textwrap.dedent(text))
        return root

    def rejects(self, root, file, field, text=""):
        with self.assertRaises(LoadError) as cm:
            load_packs([root])
        msg = str(cm.exception)
        self.assertIn(os.path.join(root, file) + ": " + field, msg)
        self.assertIn(text, msg)
        return msg

    def flow(self, old, new):
        self.assertIn(old, FLOW)
        return FLOW.replace(old, new)

    # --- good packs -------------------------------------------------------------

    def test_good_pack_loads(self):
        reg = load_packs([self.make()])
        wf = reg.workflow("flow")
        self.assertEqual((wf.start, wf.pack), ("build", "p"))
        self.assertEqual(wf.steps["wait"].after[:2], (86400, "end.parked"))
        self.assertEqual(wf.steps["build"].enter, [("note.send", "hi")])
        self.assertEqual(reg.workflow_for_kind("thing").name, "flow")
        self.assertFalse(reg.worker("w").live)
        self.assertEqual(reg.effect_policy("note.send"), "tap")
        self.assertEqual(reg.effect_policy("telegram.send"), "auto")
        self.assertEqual(reg.intake(), [{"kind": "thing", "workflow": "flow", "describe": "a thing", "pack": "p"}])
        self.assertTrue(callable(reg.hooks_for("flow").route))

    def test_sample_pack_loads_with_adapters(self):
        reg = load_packs([SAMPLE], import_adapters=True)
        self.assertEqual(sorted(reg.workflows), ["sample-flow", "sample-task"])
        cls = reg.load_class("adapters.note.NoteEffect", "sample")
        self.assertEqual(cls.kind, "note.send")
        pack = load_pack(SAMPLE)
        self.assertEqual([os.path.basename(t) for t in pack.tests], ["happy.json", "lost_child.json", "timeout.json"])
        self.assertEqual(pack.space_policy("sample"), "per_goal")
        self.assertEqual(pack.space_policy("sample-part"), "shared")

    # --- the four rejections named in CONTRACTS § 7 -----------------------------------

    def test_unknown_step_type(self):
        root = self.make(**{"workflows/flow.toml": self.flow('type = "job"', 'type = "jbo"')})
        self.rejects(root, "workflows/flow.toml", "step.build.type", "unknown step type 'jbo'")

    def test_transition_to_missing_step(self):
        root = self.make(**{"workflows/flow.toml": self.flow('on.ok = "wait"', 'on.ok = "review"')})
        self.rejects(root, "workflows/flow.toml", "step.build.on.ok", "missing step 'review'")
        root = self.make("p2", **{"workflows/flow.toml": self.flow("1d -> end.parked", "1d -> later")})
        self.rejects(root, "workflows/flow.toml", "step.wait.after", "missing step 'later'")

    def test_outcome_with_no_transition(self):
        root = self.make(**{"workflows/flow.toml": self.flow('on.lost = "manager"\n', "")})
        self.rejects(root, "workflows/flow.toml", "step.build.on.lost", "outcome has no transition")
        ask = FLOW + textwrap.dedent("""
            [step.ask]
            type = "ask"
            text = "?"
            options = [{ id = "a", label = "A" }, { id = "b", label = "B" }]
            on.a = "end.done"
            """)
        self.rejects(self.make("p2", **{"workflows/flow.toml": ask}), "workflows/flow.toml", "step.ask.on.b",
                     "outcome has no transition")
        fan = FLOW + '\n[step.fan]\ntype = "fanout"\nitems = "route"\non.all_done = "end.done"\n'
        self.rejects(self.make("p3", **{"workflows/flow.toml": fan}), "workflows/flow.toml",
                     "step.fan.on.any_dropped", "outcome has no transition")
        eff = FLOW + '\n[step.post]\ntype = "effect"\neffect = "note.send"\non.sent = "end.done"\non.declined = "end.done"\n'
        self.rejects(self.make("p4", **{"workflows/flow.toml": eff}), "workflows/flow.toml",
                     "step.post.on.failed", "outcome has no transition")

    def test_worker_no_pack_defines(self):
        root = self.make(**{"workflows/flow.toml": self.flow('worker = "w"', 'worker = "ghost"')})
        self.rejects(root, "workflows/flow.toml", "step.build.worker", "no loaded pack defines worker 'ghost'")

    def test_effect_kind_no_pack_defines(self):
        root = self.make(**{"workflows/flow.toml": self.flow("note.send:hi", "linear.status:started")})
        self.rejects(root, "workflows/flow.toml", "step.build.enter", "effect kind 'linear.status'")
        eff = FLOW + textwrap.dedent("""
            [step.post]
            type = "effect"
            effect = "slack.reply"
            on.sent = "end.done"
            on.declined = "end.done"
            on.failed = "end.done"
            """)
        self.rejects(self.make("p2", **{"workflows/flow.toml": eff}), "workflows/flow.toml", "step.post.effect",
                     "effect kind 'slack.reply'")

    def test_kinds_from_another_loaded_pack_are_fine(self):
        a = self.make("a", **{"workflows/flow.toml": self.flow('worker = "w"', 'worker = "wb"')})
        b = self.make("b", **{"pack.toml": 'name = "b"\n', "workers/w.toml": 'name = "wb"\nbackend = "fake"\n',
                              "workflows/flow.toml": None, "hooks.py": None})
        reg = load_packs([a, b])
        self.assertEqual(reg.worker("wb").pack, "b")
        with self.assertRaises(LoadError):
            load_packs([a])

    # --- more checks ---------------------------------------------------------------------

    def test_more_workflow_rejections(self):
        cases = [
            (self.flow('for = ["github.pr.merged"]', 'for = ["github.pr.changed"]'), "step.wait.on.github.pr.merged",
             "not in 'for'"),
            (self.flow("1d -> end.parked", "soon -> end.parked"), "step.wait.after", "bad duration"),
            (self.flow('worker = "w"', 'worker = "w"\nretries = -1'), "step.build.retries", ">= 0"),
            (self.flow('worker = "w"', 'worker = "w"\nwokrer = "x"'), "step.build.wokrer", "unknown field"),
            (self.flow('worker = "w"', 'worker = "w"\ninputs = { t = "{secret.token}" }'), "step.build.inputs",
             "must start with goal, result, facts"),
            (self.flow('worker = "w"', 'worker = "w"\ninputs = { t = "{result.nope.summary}" }'),
             "step.build.inputs", "names no step"),
            (self.flow('start = "build"', 'start = "go"'), "start", "no step 'go'"),
            (self.flow('worker = "w"', 'worker = "@route"'), None, None),
            (FLOW + '\n[step.fan]\ntype = "fanout"\nitems = "nothere"\non.all_done = "end.done"\non.any_dropped = "end.done"\n',
             "step.fan.items", "hook 'nothere' is not in hooks.py"),
            (FLOW.replace('handles = ["thing"]', 'handles = ["thing"]\nmanager_may = ["zzz"]'), "manager_may", "no step"),
            ("name = \"flow\"\nstart = [", "toml", ""),
        ]
        for i, (text, field, msg) in enumerate(cases):
            root = self.make(f"c{i}", **{"workflows/flow.toml": text})
            if field is None:
                load_packs([root])
                continue
            with self.subTest(field=field):
                self.rejects(root, "workflows/flow.toml", field, msg)

    def test_worker_words_for_people_load_and_bad_ones_are_rejected(self):
        # Optional words the board's Workers page shows: a plain name, what the worker does, the
        # team it is shown with, and a picture. The engine never reads them.
        text = 'name = "w"\nbackend = "fake"\ntitle = "Docs builder"\nrole = "Writes the docs."\nteam = "Builders"\nicon = "D"\n'
        w = load_packs([self.make(**{"workers/w.toml": text})]).worker("w")
        self.assertEqual((w.title, w.role, w.team, w.icon), ("Docs builder", "Writes the docs.", "Builders", "D"))
        plain = load_packs([self.make("plain")]).worker("w")
        self.assertEqual((plain.title, plain.role, plain.team, plain.icon), ("", "", "", ""))
        for i, (line, field) in enumerate([("title = 3", "title"), ('icon = "a long word"', "icon"),
                                           ('team = "' + "x" * 61 + '"', "team"), ("role = true", "role")]):
            with self.subTest(field=field):
                bad = 'name = "w"\nbackend = "fake"\n' + line + "\n"
                self.rejects(self.make(f"ww{i}", **{"workers/w.toml": bad}), "workers/w.toml", field, "must be text")

    def test_words_for_people_load_and_bad_ones_are_rejected(self):
        # Optional words the board shows: a workflow's title, description and what starts it; a
        # step's note, the effects its hook may send (`fires`) and where its hook may go (`moves`).
        text = (self.flow('name = "flow"', 'name = "flow"\ntitle = "Do a thing"\ndescription = "Does one thing."\n'
                                           'starts = "You hand a thing over."')
                .replace('worker = "w"', 'worker = "w"\nnote = "The worker builds."\n'
                                         'fires = ["note.send", "telegram.send:auto", "note.send:tap"]\n'
                                         'moves = { wait = "the build is skipped", "end.done" = "nothing to do" }'))
        wf = load_packs([self.make(**{"workflows/flow.toml": text})]).workflow("flow")
        self.assertEqual((wf.title, wf.description, wf.starts), ("Do a thing", "Does one thing.", "You hand a thing over."))
        build = wf.steps["build"]
        self.assertEqual(build.note, "The worker builds.")
        self.assertEqual(build.fires, ["note.send", "telegram.send:auto", "note.send:tap"])
        self.assertEqual(build.moves, {"wait": "the build is skipped", "end.done": "nothing to do"})
        plain = load_packs([self.make("plain")]).workflow("flow")
        self.assertEqual((plain.title, plain.description, plain.starts), (None, None, None))
        self.assertEqual((plain.steps["build"].note, plain.steps["build"].fires, plain.steps["build"].moves), (None, [], {}))
        cases = [
            (self.flow('worker = "w"', 'worker = "w"\nfires = ["nope.send"]'), "step.build.fires", "nope.send"),
            (self.flow('worker = "w"', 'worker = "w"\nfires = ["note.send:later"]'), "step.build.fires[0]", "'<kind>:auto' or"),
            (self.flow('worker = "w"', 'worker = "w"\nfires = "note.send"'), "step.build.fires", ""),
            (self.flow('worker = "w"', 'worker = "w"\nmoves = { review = "x" }'), "step.build.moves.review",
             "missing step 'review'"),
            (self.flow('worker = "w"', 'worker = "w"\nmoves = { wait = 3 }'), "step.build.moves", "target = when"),
            (self.flow('worker = "w"', 'worker = "w"\nnote = 3'), "step.build.note", ""),
            (self.flow('name = "flow"', 'name = "flow"\ntitle = 3'), "title", ""),
        ]
        for i, (bad, field, msg) in enumerate(cases):
            with self.subTest(field=field):
                self.rejects(self.make(f"w{i}", **{"workflows/flow.toml": bad}), "workflows/flow.toml", field, msg)

    def test_hook_needs_hooks_py(self):
        root = self.make(**{"workflows/flow.toml": self.flow('worker = "w"', 'worker = "@route"'), "hooks.py": None})
        self.rejects(root, "workflows/flow.toml", "step.build.worker", "needs a hooks.py")

    def test_ask_options_limits(self):
        opts = ", ".join(f'{{ id = "o{i}", label = "x" }}' for i in range(7))
        ask = FLOW + f'\n[step.ask]\ntype = "ask"\ntext = "?"\noptions = [{opts}]\n'
        self.rejects(self.make(**{"workflows/flow.toml": ask}), "workflows/flow.toml", "step.ask.options", "1 to 6")

    def test_pack_toml_rejections(self):
        cases = [
            ('version = "1"\n', "name", "non-empty"),
            (PACK.format(name="p").replace('workflow = "flow"', 'workflow = "other"'), "intake[0].workflow", "no workflow"),
            ('answerer = "nobody"\n' + PACK.format(name="p"), "answerer", "no loaded pack defines worker"),
            ('space_by_input = "Bad Key!"\n' + PACK.format(name="p"), "space_by_input", "input key"),
            (PACK.format(name="p").replace("adapters.note.Note", "adapters.missing.Note"), "class", "no file"),
            (PACK.format(name="p").replace('policy = "tap"', 'policy = "maybe"'), "effect[0].policy", "auto or tap"),
            (PACK.format(name="p").replace('policy = "tap"', 'policy = "tap"\nmay_skip_tap = "yes"'), "effect[0].may_skip_tap",
             "true or false"),
            ("space = \"Every where\"\n" + PACK.format(name="p"), "space", "per_goal"),
            (PACK.format(name="p") + '[[schedule]]\nname = "s"\ncron = "* *"\ngoal_kind = "thing"\n',
             "schedule[0].cron", "5 fields"),
            (PACK.format(name="p") + '[[schedule]]\nname = "s"\ncron = "30 8 * * *"\ngoal_kind = "nope"\n',
             "schedule[0].goal_kind", "no workflow handles"),
            (PACK.format(name="p") + '[[trigger]]\nname = "t"\nclass = "adapters.note.Note"\ninterval_s = 0\n',
             "trigger[0].interval_s", "> 0"),
        ]
        for i, (text, field, msg) in enumerate(cases):
            with self.subTest(field=field):
                self.rejects(self.make(f"c{i}", **{"pack.toml": text}), "pack.toml", field, msg)

    def with_fields(self, fields):
        return PACK.format(name="p").replace('describe = "a thing"', f'describe = "a thing", fields = {fields}')

    def test_intake_fields_load(self):
        text = self.with_fields('[{ name = "ticket", label = "Ticket", kind = "link", required = true, watch = true }, '
                                '{ name = "repo", label = "Repo", kind = "choice", options_from = "repos" }, '
                                '{ name = "size", label = "Size", kind = "choice", options = ["s", "l"] }, '
                                '{ name = "more", label = "More", kind = "links" }, '
                                '{ name = "who", label = "Who", kind = "text" }, '
                                '{ name = "notes", label = "Notes", kind = "long_text" }]')
        row = load_packs([self.make(**{"pack.toml": text})]).intake()[0]
        self.assertEqual([f["kind"] for f in row["fields"]], ["link", "choice", "choice", "links", "text", "long_text"])
        self.assertEqual(row["fields"][0], {"name": "ticket", "label": "Ticket", "kind": "link",
                                            "required": True, "watch": True})
        # an empty list is the same as no list
        self.assertEqual(load_packs([self.make("e", **{"pack.toml": self.with_fields("[]")})]).intake()[0]["fields"], [])

    def test_a_field_required_by_a_key_of_the_config(self):
        text = self.with_fields('[{ name = "a", label = "A", kind = "text", required_from = "strict" }]')
        self.assertEqual(load_packs([self.make(**{"pack.toml": text})]).intake()[0]["fields"][0]["required_from"], "strict")

    def test_bad_intake_fields_name_the_file_and_the_field(self):
        ok = 'name = "a", label = "A", kind = "text"'
        cases = [
            ('"ticket"', "intake[0].fields", "list of tables"),
            ('["ticket"]', "intake[0].fields[0]", "must be a table"),
            ('[{ label = "A", kind = "text" }]', "intake[0].fields[0].name", "is required"),
            ('[{ name = "a", kind = "text" }]', "intake[0].fields[0].label", "is required"),
            ('[{ name = "a", label = "A" }]', "intake[0].fields[0].kind", "is required"),
            ('[{ name = "a", label = "A", kind = "date" }]', "intake[0].fields[0].kind", "unknown kind 'date'"),
            ('[{ name = "a b", label = "A", kind = "text" }]', "intake[0].fields[0].name", "input key name"),
            ('[{ name = "agent", label = "A", kind = "text" }]', "intake[0].fields[0].name", "the form itself"),
            (f"[{{ {ok} }}, {{ {ok} }}]", "intake[0].fields[1].name", "'a' is there twice"),
            (f'[{{ {ok}, required = "yes" }}]', "intake[0].fields[0].required", "true or false"),
            (f"[{{ {ok}, required_from = true }}]", "intake[0].fields[0].required_from", "non-empty string"),
            (f"[{{ {ok}, watch = 1 }}]", "intake[0].fields[0].watch", "true or false"),
            (f"[{{ {ok}, requierd = true }}]", "intake[0].fields[0].requierd", "unknown key"),
            (f'[{{ {ok}, options = ["x"] }}]', "intake[0].fields[0].options", "only a choice"),
            (f'[{{ {ok}, options_from = "x" }}]', "intake[0].fields[0].options_from", "only a choice"),
            ('[{ name = "a", label = "A", kind = "choice" }]', "intake[0].fields[0].options", "options or options_from"),
            ('[{ name = "a", label = "A", kind = "choice", options = ["x"], options_from = "y" }]',
             "intake[0].fields[0].options", "options or options_from"),
            ('[{ name = "a", label = "A", kind = "choice", options = [] }]', "intake[0].fields[0].options", "at least one"),
            ('[{ name = "a", label = "A", kind = "choice", options = [1] }]', "intake[0].fields[0].options", "list of strings"),
            ('[{ name = "a", label = "A", kind = "choice", options_from = 3 }]', "intake[0].fields[0].options_from",
             "non-empty string"),
        ]
        for i, (fields, field, msg) in enumerate(cases):
            with self.subTest(fields=fields):
                self.rejects(self.make(f"f{i}", **{"pack.toml": self.with_fields(fields)}), "pack.toml", field + ":", msg)

    def test_missing_pack_toml(self):
        root = self.make(**{"pack.toml": None})
        self.rejects(root, "pack.toml", "file", "missing")

    def test_worker_rejections(self):
        cases = [('backend = "fake"\n', "name"), ('name = "w"\nbackend = "fake"\nhost = "gpt"\n', "host"),
                 ('name = "w"\nbackend = "fake"\nlive = "yes"\n', "live"),
                 ('name = "w"\nbackend = "fake"\ncap = 0\n', "cap"), ('name = "w"\n', "backend")]
        for i, (text, field) in enumerate(cases):
            with self.subTest(field=field):
                self.rejects(self.make(f"c{i}", **{"workers/w.toml": text}), "workers/w.toml", field)

    def test_duplicates_across_packs(self):
        a = self.make("a")
        b = self.make("b")
        with self.assertRaises(LoadError) as cm:
            load_packs([a, b])
        self.assertIn("workflow 'flow' is also in", str(cm.exception))
        c = self.make("c", **{"workflows/flow.toml": FLOW.replace('name = "flow"', 'name = "flow2"'),
                              "workers/w.toml": 'name = "w3"\nbackend = "fake"\n',
                              "pack.toml": PACK.format(name="c").replace('workflow = "flow"', 'workflow = "flow2"')
                              .replace("note.send", "note.other")})
        with self.assertRaises(LoadError) as cm:
            load_packs([a, c])
        self.assertIn("goal kind 'thing' is also handled by flow", str(cm.exception))

    def test_broken_hooks_py(self):
        root = self.make(**{"hooks.py": "def route(:\n"})
        self.rejects(root, "hooks.py", "import", "SyntaxError")

    def test_import_adapters_reports_missing_class(self):
        root = self.make(**{"adapters/note.py": "class Other:\n    pass\n"})
        load_packs([root])
        with self.assertRaises(LoadError) as cm:
            load_packs([root], import_adapters=True)
        self.assertIn("has no 'Note'", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
