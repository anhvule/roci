"""The ticket status effect of the rehearsal pack: it says what it would do and does nothing."""


class TicketStatus:
    kind = "linear.status"

    def describe(self, payload, ctx):
        return {"target": "no ticket tracker", "draft": str(payload.get("arg", ""))}

    def send(self, payload, ctx):
        return {"status": payload.get("arg")}
