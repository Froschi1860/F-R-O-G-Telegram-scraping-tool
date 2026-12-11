# Share of posts per week that contain selected terms (* = any ending).
# Output: results/term_trends.csv
source("00_prepare.R")

TERMS <- c("impf*", "demo*", "medien")

docs <- load_corpus()
d <- frog_dfm(docs)
# Column names without special characters: impf* -> impf_
keys <- gsub("[^A-Za-z0-9]+", "_", TERMS)
dict <- dictionary(setNames(as.list(TERMS), keys))
hits <- convert(dfm_lookup(d, dictionary = dict), to = "data.frame")
hits$week <- docvars(d, "week")
trends <- hits |>
  group_by(week) |>
  summarise(posts = n(), across(all_of(keys), ~ mean(.x > 0)), .groups = "drop")
write_csv(trends, file.path(RESULTS_DIR, "term_trends.csv"))
print(trends)
