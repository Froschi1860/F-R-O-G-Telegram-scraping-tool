# Keywords (keyness): words typical of one channel compared with all others
# (chi-squared; positive = more frequent in the channel).
# Output: results/keywords_by_channel.csv
source("00_prepare.R")
suppressPackageStartupMessages(library(quanteda.textstats))

docs <- load_corpus()
d <- dfm_trim(frog_dfm(docs), min_docfreq = 2)
grouped <- dfm_group(d, groups = docvars(d, "channel"))
if (ndoc(grouped) < 2) stop("Keywords need at least two channels to compare.")
results <- lapply(docnames(grouped), function(channel) {
  keys <- textstat_keyness(grouped, target = channel, measure = "chi2")
  keys <- keys[keys$chi2 > 0 & keys$n_target >= 5, ]
  if (nrow(keys) == 0) return(NULL)
  data.frame(channel = channel, head(keys[, c("feature", "chi2", "n_target", "n_reference")], 30))
})
write_csv(do.call(rbind, results), file.path(RESULTS_DIR, "keywords_by_channel.csv"))
