#!/usr/bin/env python3
"""The `bq` of the bug rehearsal: the vendor's command line, answered from one JSON file (the first argument). The file is
`{"<a word of a query>": [rows]}`: the first word that is in the query gives the rows it prints. A query with none of the
words is an error, and so is anything but a query. Every call is written down."""

import json
import sys


def main(path, argv):
    with open(path + ".calls", "a", encoding="utf-8") as f:
        f.write(json.dumps(argv) + "\n")
    if "query" not in argv or "--format=json" not in argv:
        sys.exit(f"bq {' '.join(argv[:6])}: not known here")
    with open(path, encoding="utf-8") as f:
        answers = json.load(f)
    rows = next((rows for word, rows in answers.items() if word in argv[-1]), None)
    if rows is None:
        sys.exit("Error in query string: no table of that name")
    print(json.dumps(rows))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
