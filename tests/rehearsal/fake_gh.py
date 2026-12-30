#!/usr/bin/env python3
"""The `gh` of the feature rehearsal: a code host kept in one JSON file (the first argument). It knows only what the
feature pack may call: `pr create`, `pr view`, `pr ready` and `pr close`. Anything else (a merge too) is an error, and
every call is written down. A test merges a pull request itself, as the owner would."""

import json
import os
import sys


def main(path, argv):
    with open(path + ".calls", "a", encoding="utf-8") as f:
        f.write(json.dumps(argv[:2]) + "\n")
    try:
        with open(path, encoding="utf-8") as f:
            pulls = json.load(f)
    except FileNotFoundError:
        pulls = {}
    if argv[:2] == ["pr", "create"]:
        if "--draft" not in argv:
            sys.exit("the pull request is not a draft")
        url = f"https://git.example/o/shop/pull/{len(pulls) + 1}"
        pulls[url] = {"url": url, "number": len(pulls) + 1, "state": "OPEN", "isDraft": True,
                      "title": argv[argv.index("--title") + 1], "headRefName": argv[argv.index("--head") + 1]}
        print(url)
    elif argv[:2] == ["pr", "ready"]:
        pulls[argv[2]]["isDraft"] = False
    elif argv[:2] == ["pr", "close"]:
        pulls[argv[2]]["state"] = "CLOSED"
    elif argv[:2] == ["pr", "view"]:
        return print(json.dumps(pulls[argv[2]]))
    else:
        sys.exit(f"gh {' '.join(argv)}: not known here")
    with open(path + ".new", "w", encoding="utf-8") as f:
        json.dump(pulls, f)
    os.replace(path + ".new", path)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
