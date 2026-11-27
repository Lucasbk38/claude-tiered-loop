import unittest

from textstats import word_count, avg_word_length, top_words, letter_freq


class TestTextStats(unittest.TestCase):
    def test_word_count_simple_sentence(self):
        self.assertEqual(word_count("the quick brown fox"), 4)

    def test_word_count_single_spaces(self):
        self.assertEqual(word_count("one two three"), 3)

    def test_avg_word_length_non_empty(self):
        self.assertAlmostEqual(avg_word_length("ab cd"), 2.0)

    def test_top_words_no_ties(self):
        self.assertEqual(top_words("a b a c a b", 2), [("a", 3), ("b", 2)])

    def test_letter_freq_simple_text(self):
        freq = letter_freq("abc")
        self.assertEqual(freq["a"], 1)
        self.assertEqual(freq["b"], 1)
        self.assertEqual(freq["c"], 1)


if __name__ == "__main__":
    unittest.main()
