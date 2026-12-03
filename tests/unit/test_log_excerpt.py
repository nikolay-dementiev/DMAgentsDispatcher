"""Tests of the log excerpt: bounded in bytes, redacted before it is cut, hashed whole."""

import hashlib
import unittest

from agents_dispatcher.adapters.system.log_excerpt import (
    compile_patterns,
    excerpt_of,
    result_of_output,
)

PATTERNS = compile_patterns((r"sk-[A-Za-z0-9]{10,}", r"(?i)bearer\s+[A-Za-z0-9._-]+"))


class ExcerptBoundTests(unittest.TestCase):
    """The excerpt never exceeds its bound, counted in bytes."""

    def test_text_within_the_bound_is_kept_as_it_is(self) -> None:
        """Exactly at the bound nothing is cut."""
        self.assertEqual(excerpt_of("abcd", 4, PATTERNS), "abcd", msg="at the bound")

    def test_text_over_the_bound_is_cut_to_at_most_the_bound_in_bytes(self) -> None:
        """One byte over is cut; the result is within the bound."""
        shown = excerpt_of("abcde", 4, PATTERNS)
        self.assertEqual(shown, "abcd", msg="the first bytes")
        self.assertLessEqual(len(shown.encode("utf-8")), 4, msg="within the bound")

    def test_a_multibyte_character_is_never_split(self) -> None:
        """Each of these characters is two bytes; a bound of 5 keeps two of them."""
        shown = excerpt_of("ééé", 5, PATTERNS)
        self.assertEqual(shown, "éé", msg="whole characters only")
        self.assertLessEqual(len(shown.encode("utf-8")), 5, msg="within the bound")

    def test_a_bound_of_zero_keeps_nothing(self) -> None:
        """An excerpt can be turned off."""
        self.assertEqual(excerpt_of("anything", 0, PATTERNS), "", msg="empty")


class RedactionTests(unittest.TestCase):
    """A value that matches a pattern never reaches the excerpt."""

    def test_a_matching_value_is_replaced(self) -> None:
        """The secret goes, the text around it stays."""
        shown = excerpt_of("key sk-ABCDEFGHIJKLMN used", 200, PATTERNS)
        self.assertNotIn("sk-ABCDEFGHIJKLMN", shown, msg="the key is gone")
        self.assertIn("[redacted]", shown, msg="the place is marked")
        self.assertTrue(shown.startswith("key "), msg="the text before stays")
        self.assertTrue(shown.endswith(" used"), msg="the text after stays")

    def test_every_pattern_applies(self) -> None:
        """Two patterns, two secrets."""
        shown = excerpt_of("Authorization: Bearer abc.DEF-123 and sk-ABCDEFGHIJKLMN", 200, PATTERNS)
        self.assertNotIn("abc.DEF-123", shown, msg="the bearer value is gone")
        self.assertNotIn("sk-ABCDEFGHIJKLMN", shown, msg="the key is gone")

    def test_a_secret_that_straddles_the_bound_leaves_no_part_of_itself(self) -> None:
        """Redacted first, cut second: a cut cannot leave the front of a key in clear."""
        shown = excerpt_of("x" * 10 + "sk-ABCDEFGHIJKLMN", 16, PATTERNS)
        self.assertNotIn("sk-", shown, msg="no front of the key")

    def test_a_pattern_that_is_not_a_regular_expression_is_refused_by_name(self) -> None:
        """A bad setting is a clear failure, not a silent skip."""
        with self.assertRaises(ValueError) as caught:
            compile_patterns(("sk-(",))
        self.assertIn("sk-(", str(caught.exception), msg="the pattern is named")


class ResultTests(unittest.TestCase):
    """The size and the hash describe the whole output, the excerpt only a part."""

    def test_size_and_hash_are_of_the_whole_output_and_the_excerpt_is_bounded(self) -> None:
        """The output is larger than the bound."""
        output = b"line one\nline two\nline three\n"
        result = result_of_output(
            exit_code=0,
            signal=None,
            duration_s=1.5,
            output=output,
            excerpt_bytes=8,
            patterns=PATTERNS,
        )
        self.assertEqual(result.output_bytes, len(output), msg="the whole size")
        self.assertEqual(
            result.output_sha256, hashlib.sha256(output).hexdigest(), msg="the whole hash"
        )
        self.assertEqual(result.excerpt, "line one", msg="the bounded excerpt")
        self.assertEqual((result.exit_code, result.signal, result.duration_s), (0, None, 1.5))

    def test_bytes_that_are_not_text_do_not_break_the_excerpt(self) -> None:
        """Invalid UTF-8 is replaced, not raised."""
        result = result_of_output(
            exit_code=1,
            signal=None,
            duration_s=0.1,
            output=b"ok \xff\xfe end",
            excerpt_bytes=100,
            patterns=PATTERNS,
        )
        self.assertIsNotNone(result.excerpt, msg="there is an excerpt")
        self.assertTrue(str(result.excerpt).startswith("ok "), msg="the readable part is kept")

    def test_a_pattern_that_matches_the_empty_text_is_refused(self) -> None:
        """It would insert the marker between every character and destroy the excerpt."""
        for bad in ("x*", "a?", "(?:)"):
            with self.subTest(pattern=bad), self.assertRaises(ValueError, msg="refused") as caught:
                compile_patterns((bad,))
            self.assertIn(bad, str(caught.exception), msg="the pattern is named")


if __name__ == "__main__":
    unittest.main()
