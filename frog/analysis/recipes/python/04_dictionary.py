"""Dictionary analysis: which posts use words of predefined categories.

Edit dictionary_example.csv (columns category, term; a trailing * matches
any ending, e.g. impf* = impfung, impfen, ...) or point DICTIONARY to your
own file. Validate dictionaries by reading matched posts.
Output: results/dictionary_by_document.csv (hits per category and post),
results/dictionary_by_month.csv (share of posts with at least one hit)
"""

import re

import pandas as pd

from frog_corpus import HERE, RESULTS, describe, load_corpus

DICTIONARY = HERE.parent / "dictionary_example.csv"

corpus = load_corpus()
print(describe(corpus))
dictionary = pd.read_csv(DICTIONARY)
patterns = {}
for category, terms in dictionary.groupby("category")["term"]:
    parts = []
    for term in terms:
        term = str(term).strip().lower()
        if term.endswith("*"):
            parts.append(re.escape(term[:-1]) + r"\w*")
        else:
            parts.append(re.escape(term))
    patterns[category] = re.compile(
        r"(?<!\w)(?:" + "|".join(parts) + r")(?!\w)", re.IGNORECASE
    )

hits = corpus[["doc_id", "channel", "date", "month"]].copy()
for category, pattern in patterns.items():
    hits[category] = corpus["text"].map(lambda text: len(pattern.findall(text)))
hits.to_csv(RESULTS / "dictionary_by_document.csv", index=False)
categories = list(patterns)
share = (
    hits.assign(**{c: hits[c] > 0 for c in categories})
    .groupby(["month", "channel"])[categories]
    .mean()
)
share.reset_index().to_csv(RESULTS / "dictionary_by_month.csv", index=False)
print(share.round(3).to_string())
