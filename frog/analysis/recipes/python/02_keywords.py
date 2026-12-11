"""Keywords (keyness): words typical of one channel compared with all others.

Chi-squared statistic of a 2x2 table (word vs. other words, channel vs.
rest), with sign: positive = more frequent in the channel than elsewhere.
Output: results/keywords_by_channel.csv
"""

import numpy as np
import pandas as pd
from sklearn.feature_extraction.text import CountVectorizer

from frog_corpus import RESULTS, TOKEN_PATTERN, describe, load_corpus, stopwords

TOP = 30
MIN_COUNT = 5  # in the channel

corpus = load_corpus()
print(describe(corpus))
vectorizer = CountVectorizer(
    lowercase=True, token_pattern=TOKEN_PATTERN, stop_words=stopwords(), min_df=2
)
counts = vectorizer.fit_transform(corpus["text"])
terms = vectorizer.get_feature_names_out()
total = counts.sum(axis=0).A1.astype(float)

rows = []
for channel, index in corpus.groupby("channel").groups.items():
    a = counts[list(index)].sum(axis=0).A1.astype(float)  # in channel
    b = total - a  # elsewhere
    c = a.sum() - a  # other words in channel
    d = b.sum() - b  # other words elsewhere
    n = a + b + c + d
    with np.errstate(divide="ignore", invalid="ignore"):
        chi2 = n * (a * d - b * c) ** 2 / ((a + b) * (c + d) * (a + c) * (b + d))
        sign = np.where(a / (a + c) >= b / (b + d), 1.0, -1.0)
    frame = pd.DataFrame(
        {
            "channel": channel,
            "term": terms,
            "count_channel": a.astype(int),
            "count_rest": b.astype(int),
            "chi2": np.nan_to_num(chi2 * sign),
        }
    )
    frame = frame[(frame["count_channel"] >= MIN_COUNT) & (frame["chi2"] > 0)]
    rows.append(frame.sort_values("chi2", ascending=False).head(TOP))
result = pd.concat(rows) if rows else pd.DataFrame()
result.to_csv(RESULTS / "keywords_by_channel.csv", index=False)
print(f"{len(result)} keywords written")
