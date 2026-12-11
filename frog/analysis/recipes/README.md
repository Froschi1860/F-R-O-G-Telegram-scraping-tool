# Text-analysis recipes for F-R-O-G exports

Ready-to-run scripts for common text analyses of the exported posts, in
Python (`python/`) and R (`R/`, quanteda). No large language models are used.
Results are written to `results/`.

| Script | What it does |
|---|---|
| `01_word_frequencies` | most frequent words overall and per channel |
| `02_keywords` | keyness: words typical of a channel compared with the others (chi²) |
| `03_topics` | topic model (LDA) with top words, topic shares per post and per month |
| `04_dictionary` | dictionary analysis with `dictionary_example.csv` (edit it) |
| `05_term_trends` | share of posts per week containing selected terms |

**Python** (`pip install pandas scikit-learn`): open a terminal in
`recipes/python` and run e.g. `python 01_word_frequencies.py`.

**R** (R ≥ 4.1; packages: readr, dplyr, quanteda, quanteda.textstats, stopwords,
topicmodels): open a script in RStudio, choose *Session → Set Working
Directory → To Source File Location*, run it.

Shared preparation (`python/frog_corpus.py`, `R/00_prepare.R`): only posts
with text; forwarded posts and comments left out by default; links and
@mentions removed; duplicate texts kept once; very short texts dropped.
Change these decisions there and report them in your methods section.
Stop words: `stopwords_de_en.txt` (German and English; add your own).

Topic models and dictionaries need validation: read the posts behind
topics and dictionary hits before interpreting them.
