"""The shipped defaults explain every key they set, so the starter file built from them can too."""

import re
import unittest

from agents_dispatcher.adapters.system.settings_loader import shipped_defaults_text

KEY_LINE = re.compile(r"^[A-Za-z_][\w.-]*\s*=")


class DefaultsCommentTests(unittest.TestCase):
    """Every setting is described where it is written."""

    def lines(self) -> list[str]:
        """Return the lines of the shipped defaults."""
        return shipped_defaults_text().splitlines()

    def test_every_key_has_a_comment_line_right_above_it(self) -> None:
        """A key without its own explanation is named here."""
        lines = self.lines()
        bare = [
            line
            for index, line in enumerate(lines)
            if KEY_LINE.match(line) and not lines[index - 1].startswith("# ")
        ]
        self.assertEqual(bare, [], msg="keys with no comment line directly above them")

    def test_prose_is_a_hash_and_one_space_so_a_commented_out_line_stays_distinct(self) -> None:
        """The starter marks a commented-out line with `#` and no single space; prose never does."""
        odd = [
            line
            for line in self.lines()
            if line.startswith("#") and line != "#" and (line[1:2] != " " or line[2:3] == " ")
        ]
        self.assertEqual(odd, [], msg="comment lines that are not '# ' and then text")


if __name__ == "__main__":
    unittest.main()
