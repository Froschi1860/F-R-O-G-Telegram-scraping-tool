"""Topic model (LDA) of the posts.

Topic models need interpretation and validation: try several numbers of
topics (K), read the top words and typical posts of every topic, and check
stability with other random seeds before using topics in an analysis.
Output: results/topics.csv (top words), results/topic_documents.csv
(topic shares per post), results/topics_by_month.csv (mean share)
"""

import pandas as pd
from sklearn.decomposition import LatentDirichletAllocation
from sklearn.feature_extraction.text import CountVectorizer

from frog_corpus import RESULTS, TOKEN_PATTERN, describe, load_corpus, stopwords

K = 10
TOP_WORDS = 15
SEED = 1

corpus = load_corpus()
print(describe(corpus))
vectorizer = CountVectorizer(
    lowercase=True,
    token_pattern=TOKEN_PATTERN,
    stop_words=stopwords(),
    min_df=5,
    max_df=0.5,
)
counts = vectorizer.fit_transform(corpus["text"])
keep = counts.sum(axis=1).A1 > 0
counts, docs = counts[keep], corpus[keep].reset_index(drop=True)
terms = vectorizer.get_feature_names_out()
k = min(K, max(2, counts.shape[0] - 1))
model = LatentDirichletAllocation(
    n_components=k, random_state=SEED, learning_method="batch"
)
shares = model.fit_transform(counts)

topics = pd.DataFrame(
    [
        {
            "topic": t + 1,
            "top_words": " ".join(
                terms[i] for i in weights.argsort()[::-1][:TOP_WORDS]
            ),
        }
        for t, weights in enumerate(model.components_)
    ]
)
topics.to_csv(RESULTS / "topics.csv", index=False)
share_columns = [f"topic_{t + 1}" for t in range(k)]
documents = pd.concat(
    [
        docs[["doc_id", "channel", "date", "month"]],
        pd.DataFrame(shares, columns=share_columns),
    ],
    axis=1,
)
documents.to_csv(RESULTS / "topic_documents.csv", index=False)
documents.groupby(["month", "channel"])[share_columns].mean().reset_index().to_csv(
    RESULTS / "topics_by_month.csv", index=False
)
print(topics.to_string(index=False))
