"""How often selected terms appear over time (share of posts per week).

Set TERMS (a trailing * matches any ending).
Output: results/term_trends.csv
"""

import re

import pandas as pd

from frog_corpus import RESULTS, describe, load_corpus

TERMS = ["impf*", "demo*", "medien"]

corpus = load_corpus()
print(describe(corpus))
trends = corpus[["week"]].copy()
for term in TERMS:
    body = re.escape(term.rstrip("*").lower()) + (r"\w*" if term.endswith("*") else "")
    pattern = re.compile(r"(?<!\w)" + body + r"(?!\w)", re.IGNORECASE)
    trends[term] = corpus["text"].map(lambda text: bool(pattern.search(text)))
result = trends.groupby("week").agg(
    posts=("week", "size"), **{t: (t, "mean") for t in TERMS}
)
result.reset_index().to_csv(RESULTS / "term_trends.csv", index=False)
print(result.round(3).to_string())
