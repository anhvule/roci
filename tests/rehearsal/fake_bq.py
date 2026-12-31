#!/usr/bin/env python3
"""The `bq` of the bug rehearsal: the vendor's command line, answered from one JSON file (the first argument). The file is
`{"<a word of a query>": [rows]}`: the first word that is in the query gives the rows it prints. A query with none of the
words is an error, and so is anything but a query. With `"needs": <bytes>` in the file a query whose `--maximum_bytes_billed`
is below that is refused in the vendor's words, as one that would bill more. Every call is written down."""

import json
import sys


def main(path, argv):
    with open(path + ".calls", "a", encoding="utf-8") as f:
        f.write(json.dumps(argv) + "\n")
    if "query" not in argv or "--format=json" not in argv:
        sys.exit(f"bq {' '.join(argv[:6])}: not known here")
    with open(path, encoding="utf-8") as f:
        answers = json.load(f)
    needs, limit = answers.pop("needs", None), next((int(a.partition("=")[2]) for a in argv if a.startswith("--maximum_bytes_billed=")), None)
    if needs is not None and limit is not None and limit < needs:
        print(f"BigQuery error in query operation: Error processing job 'proj-1:bqjob_r1_1': Query exceeded limit for bytes billed: {limit}. "
              f"{needs} or higher required.")
        sys.exit(1)
    rows = next((rows for word, rows in answers.items() if word in argv[-1]), None)
    if rows is None:
        sys.exit("Error in query string: no table of that name")
    print(json.dumps(rows))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
