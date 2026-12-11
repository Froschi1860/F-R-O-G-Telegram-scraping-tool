# Most frequent words, overall and per channel.
# Output: results/word_frequencies.csv, results/word_frequencies_by_channel.csv
source("00_prepare.R")
suppressPackageStartupMessages(library(quanteda.textstats))

docs <- load_corpus()
d <- dfm_trim(frog_dfm(docs), min_docfreq = 2)
overall <- textstat_frequency(d, n = 100)
write_csv(overall[, c("feature", "frequency", "docfreq")],
          file.path(RESULTS_DIR, "word_frequencies.csv"))
by_channel <- textstat_frequency(d, n = 30, groups = docvars(d, "channel"))
write_csv(by_channel[, c("group", "feature", "frequency", "docfreq")],
          file.path(RESULTS_DIR, "word_frequencies_by_channel.csv"))
print(head(overall[, c("feature", "frequency")], 15))
