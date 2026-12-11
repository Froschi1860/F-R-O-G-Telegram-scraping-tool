"""Most frequent words, overall and per channel.

Output: results/word_frequencies.csv, results/word_frequencies_by_channel.csv
"""

import pandas as pd
from sklearn.feature_extraction.text import CountVectorizer

from frog_corpus import RESULTS, TOKEN_PATTERN, describe, load_corpus, stopwords

TOP_OVERALL = 100
TOP_PER_CHANNEL = 30

corpus = load_corpus()
print(describe(corpus))
vectorizer = CountVectorizer(
    lowercase=True, token_pattern=TOKEN_PATTERN, stop_words=stopwords(), min_df=2
)
counts = vectorizer.fit_transform(corpus["text"])
terms = vectorizer.get_feature_names_out()
documents = (counts > 0).sum(axis=0).A1

overall = pd.DataFrame(
    {"term": terms, "count": counts.sum(axis=0).A1, "documents": documents}
).sort_values(["count", "term"], ascending=[False, True])
overall.head(TOP_OVERALL).to_csv(RESULTS / "word_frequencies.csv", index=False)

rows = []
for channel, index in corpus.groupby("channel").groups.items():
    sub = counts[list(index)]
    frame = pd.DataFrame({"term": terms, "count": sub.sum(axis=0).A1})
    frame = frame[frame["count"] > 0].sort_values(
        ["count", "term"], ascending=[False, True]
    )
    frame.insert(0, "channel", channel)
    rows.append(frame.head(TOP_PER_CHANNEL))
pd.concat(rows).to_csv(RESULTS / "word_frequencies_by_channel.csv", index=False)
print("Top words:", ", ".join(overall["term"].head(15)))
