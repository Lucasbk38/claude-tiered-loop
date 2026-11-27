# textstats spec

A word is a maximal run of non-whitespace characters. Any whitespace
(spaces, tabs, newlines) separates words.

## word_count(text) -> int
- Number of words in text.
- Runs of whitespace count as a single separator.
- Empty or whitespace-only text gives 0.

## avg_word_length(text) -> float
- Mean number of characters per word, using the word definition above.
- Empty or whitespace-only text gives 0.0.

## top_words(text, n) -> list of (word, count) tuples
- Words are lowercased before counting, so "The" and "the" are one word.
- Returns at most n entries.
- Ordered by count descending, then word ascending (alphabetical).
- Ties are always broken alphabetically.

## letter_freq(text) -> dict
- Keys are exactly the 26 lowercase ASCII letters a..z, in that order.
- Counting is case-insensitive.
- Every letter appears as a key, with 0 if it does not occur.
- Non-letter characters (digits, punctuation, whitespace) are ignored.

The public API is these four functions, with the signatures above.
