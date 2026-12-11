# Shared preparation for the F-R-O-G text recipes (R, quanteda).
#
# The recipes live in the folder "recipes" of a FROG dataset export.
# In RStudio: open a script, then Session > Set Working Directory >
# To Source File Location, and run it. Results go to recipes/results.
#
# Packages (once):
# install.packages(c("readr", "dplyr", "quanteda", "quanteda.textstats",
#                    "stopwords", "topicmodels"))
#
# Decisions (change them in load_corpus()):
# - only messages with text, no service messages;
# - forwarded messages are left out by default (no double counting of
#   content that many channels forward);
# - comments (messages of linked discussion groups) are left out by default;
# - links and @mentions are removed from the text;
# - identical texts (after cleaning, ignoring case) are kept once;
# - texts shorter than min_chars characters are dropped.

suppressPackageStartupMessages({
  library(readr)
  library(dplyr)
  library(quanteda)
})

EXPORT_DIR <- file.path("..", "..")   # recipes/R -> export folder
RESULTS_DIR <- file.path("..", "results")
dir.create(RESULTS_DIR, showWarnings = FALSE)

# All columns are read as text: Telegram IDs exceed R's integer range and
# would otherwise be shown in scientific notation; dates are parsed below.
read_table <- function(name) {
  read_csv(file.path(EXPORT_DIR, paste0(name, ".csv")), na = "",
           col_types = cols(.default = col_character()), show_col_types = FALSE)
}

frog_stopwords <- function() {
  words <- readLines(file.path("..", "stopwords_de_en.txt"), encoding = "UTF-8")
  words <- tolower(trimws(words))
  unique(c(words[words != "" & !startsWith(words, "#")],
           stopwords::stopwords("de"), stopwords::stopwords("en")))
}

clean_text <- function(text) {
  text <- gsub("(https?://\\S+|www\\.\\S+|t\\.me/\\S+|telegram\\.me/\\S+)", " ",
               text, ignore.case = TRUE, perl = TRUE)
  text <- gsub("@\\w+", " ", text, perl = TRUE)
  trimws(gsub("\\s+", " ", text, perl = TRUE))
}

load_corpus <- function(include_forwards = FALSE, include_comments = FALSE,
                        deduplicate = TRUE, min_chars = 20) {
  messages <- read_table("messages") |>
    filter(message_kind == "message", !is.na(text))
  if (!include_comments && file.exists(file.path(EXPORT_DIR, "comment_threads.csv"))) {
    groups <- read_table("comment_threads")$discussion_channel_id
    messages <- filter(messages, !(channel_id %in% groups))
  }
  if (!include_forwards) {
    forwards <- read_table("message_forwards") |>
      transmute(channel_id, message_id, is_forward = TRUE)
    messages <- messages |>
      left_join(forwards, by = c("channel_id", "message_id")) |>
      filter(is.na(is_forward)) |>
      select(-is_forward)
  }
  channels <- read_table("channels") |>
    transmute(channel_id, channel = coalesce(title, username, channel_id))
  messages <- messages |>
    left_join(channels, by = "channel_id") |>
    mutate(channel = coalesce(channel, channel_id),
           text = clean_text(text)) |>
    filter(nchar(text) >= min_chars)
  if (deduplicate) messages <- messages[!duplicated(tolower(messages$text)), ]
  date <- as.POSIXct(messages$date_utc, format = "%Y-%m-%dT%H:%M:%OS", tz = "UTC")
  docs <- data.frame(
    doc_id = paste(messages$channel_id, messages$message_id, sep = "_"),
    channel = messages$channel,
    date = date,
    week = as.Date(cut(as.Date(date), "week")),
    month = format(date, "%Y-%m"),
    text = messages$text,
    stringsAsFactors = FALSE
  )
  message(nrow(docs), " documents from ", length(unique(docs$channel)), " channel(s)")
  docs
}

frog_dfm <- function(docs) {
  corp <- corpus(docs, docid_field = "doc_id", text_field = "text")
  toks <- tokens(corp, remove_punct = TRUE, remove_numbers = TRUE,
                 remove_symbols = TRUE, remove_url = TRUE) |>
    tokens_tolower() |>
    tokens_remove(frog_stopwords()) |>
    tokens_select(pattern = "*", min_nchar = 2)
  dfm(toks)
}
