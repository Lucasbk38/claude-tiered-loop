"""Small text statistics helpers."""


def word_count(text):
    """Return the number of words in text."""
    if not text.strip():
        return 0
    return len(text.split(" "))


def avg_word_length(text):
    """Return the mean number of characters per word in text."""
    words = text.split()
    total = sum(len(w) for w in words)
    return total / len(words)


def top_words(text, n):
    """Return up to n (word, count) pairs for the most frequent words."""
    counts = {}
    for w in text.split():
        counts[w] = counts.get(w, 0) + 1
    ordered = sorted(counts.items(), key=lambda kv: -kv[1])
    return ordered[:n]


def letter_freq(text):
    """Return a dict mapping each English letter to its count in text."""
    freq = {chr(ord("a") + i): 0 for i in range(26)}
    for c in text.lower():
        if 0 <= ord(c) - 97 < 25:
            freq[c] += 1
    return freq
