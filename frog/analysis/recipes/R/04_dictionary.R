# Dictionary analysis with ../dictionary_example.csv (columns category, term;
# a trailing * matches any ending). Validate by reading matched posts.
# Output: results/dictionary_by_document.csv, results/dictionary_by_month.csv
source("00_prepare.R")

entries <- read_csv(file.path("..", "dictionary_example.csv"), show_col_types = FALSE)
dict <- dictionary(split(tolower(entries$term), entries$category))
docs <- load_corpus()
d <- frog_dfm(docs)
hits <- convert(dfm_lookup(d, dictionary = dict), to = "data.frame")
hits <- cbind(docvars(d)[, c("channel", "month")], hits)
write_csv(hits, file.path(RESULTS_DIR, "dictionary_by_document.csv"))
categories <- names(dict)
share <- hits |>
  group_by(month, channel) |>
  summarise(across(all_of(categories), ~ mean(.x > 0)), .groups = "drop")
write_csv(share, file.path(RESULTS_DIR, "dictionary_by_month.csv"))
print(share)
