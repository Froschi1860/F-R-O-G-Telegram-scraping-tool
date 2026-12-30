# Topic model (LDA, package topicmodels). Topic models need interpretation
# and validation: try several K, read top words and typical posts, check
# stability with other seeds.
# Output: results/topics.csv, results/topic_documents.csv,
#         results/topics_by_month.csv
source("00_prepare.R")
suppressPackageStartupMessages(library(topicmodels))

K <- 10
SEED <- 1

docs <- load_corpus()
d <- frog_dfm(docs) |>
  dfm_trim(min_docfreq = 5) |>
  dfm_trim(max_docfreq = 0.5, docfreq_type = "prop")
d <- dfm_subset(d, ntoken(d) > 0)
model <- LDA(convert(d, to = "topicmodels"), k = K, control = list(seed = SEED))
top <- terms(model, 15)
topics <- data.frame(topic = seq_len(K),
                     top_words = apply(top, 2, paste, collapse = " "))
write_csv(topics, file.path(RESULTS_DIR, "topics.csv"))
shares <- as.data.frame(posterior(model)$topics)
names(shares) <- paste0("topic_", seq_len(K))
meta <- docvars(d)[, c("channel", "month")]
documents <- data.frame(doc_id = docnames(d), meta, shares)
write_csv(documents, file.path(RESULTS_DIR, "topic_documents.csv"))
by_month <- documents |>
  group_by(month, channel) |>
  summarise(across(starts_with("topic_"), mean), .groups = "drop")
write_csv(by_month, file.path(RESULTS_DIR, "topics_by_month.csv"))
print(topics)
