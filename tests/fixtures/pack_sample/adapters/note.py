"""A do-nothing effect for tests."""


class NoteEffect:
    kind = "note.send"

    def describe(self, payload, ctx):
        return {"target": "the test log", "draft": str(payload.get("text", ""))}

    def send(self, payload, ctx):
        return {"noted": True}
