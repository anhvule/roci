"""An ask that carries several questions: `question.asked` with a list `questions`, each `{id, text, options?,
allow_text?}` (their shape: `model.validate_question`). Its answer is one `question.answered` with the map
`answers`: question id -> `{option: <id>}` or `{text: <words>}`, one for each question. Pure.
"""

from __future__ import annotations


def _ids(rows) -> str:
    return ", ".join(str(r.get("id")) for r in rows)


def problems(questions: list, answers) -> list[str]:
    """Why `answers` does not answer `questions`; empty when it does."""
    if not isinstance(answers, dict) or not answers:
        return [f"it has {count(questions)} and needs answers for each: {_ids(questions)}"]
    out = []
    known = {q["id"] for q in questions}
    for qid in answers:
        if qid not in known:
            out.append(f"no question {qid!r} (questions: {_ids(questions)})")
    missing = [q for q in questions if q["id"] not in answers]
    if missing:
        out.append(f"no answer for {_ids(missing)}")
    for q in questions:
        if q["id"] not in answers:
            continue
        a, opts = answers[q["id"]], q.get("options") or []
        option, text = (a.get("option"), a.get("text")) if isinstance(a, dict) else (None, None)
        words = isinstance(text, str) and bool(text.strip())
        if (option is None) == (text is None) or (option is None and not words):
            out.append(f"{q['id']} needs an option or a text")
        elif option is not None and option not in [o["id"] for o in opts]:
            out.append(f"{q['id']} has no option {option!r} ({f'options: {_ids(opts)}' if opts else 'it takes text'})")
        elif words and not q.get("allow_text"):
            out.append(f"{q['id']} takes an option, not text")
    return out


def count(questions: list) -> str:
    return f"{len(questions)} question" + ("" if len(questions) == 1 else "s")


def chosen(questions: list, answers: dict) -> dict:
    """The answers as a question row has them: id -> `{option, text}`, with the option's label as the text."""
    out = {}
    for q in questions:
        a = answers[q["id"]]
        label = next((o.get("label") or o["id"] for o in q.get("options") or [] if o["id"] == a.get("option")), None)
        out[q["id"]] = {"option": a.get("option"), "text": label if label is not None else a["text"].strip()}
    return out


def answer_text(questions: list, answers: dict) -> str:
    """All of it as one text, for whoever reads an answer as text: a session, a log line, an older pack."""
    got = chosen(questions, answers)
    return "\n".join(f"{n}. {' '.join(q['text'].split())} -> {got[q['id']]['text']}"
                     for n, q in enumerate(questions, 1))


def recommended(questions: list) -> dict | None:
    """The answers that take the recommended option of every question, or None when one has none."""
    out = {}
    for q in questions:
        opt = next((o["id"] for o in q.get("options") or [] if o.get("recommended")), None)
        if opt is None:
            return None
        out[q["id"]] = {"option": opt}
    return out or None


def body(questions: list, answers: dict, source: str) -> dict:
    """The body of the owner's `question.answered`. `answer` is there for readers that know only that field."""
    return {"by": "you", "source": source, "answers": answers, "answer": answer_text(questions, answers)}
