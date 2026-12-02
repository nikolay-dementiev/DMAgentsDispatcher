"""The starter settings file: every default, commented out, so it changes nothing until edited."""

import tomllib
import unittest

from agents_dispatcher.adapters.system.settings_loader import load_settings, shipped_defaults_text
from agents_dispatcher.adapters.system.settings_starter import starter_text

HOME = "/home/example"


def is_prose(line: str) -> bool:
    """Return whether a comment line is prose: `# ` and then text, never more spaces."""
    return line == "#" or (line.startswith("# ") and line[2:3] != " ")


def uncommented(text: str) -> str:
    """Return the text with every commented-out line restored; prose comments stay comments."""
    restored = [
        line[1:] if line.startswith("#") and not is_prose(line) else line
        for line in text.splitlines()
    ]
    return "\n".join(restored) + "\n"


class StarterTests(unittest.TestCase):
    """What the file `config init` writes holds."""

    def setUp(self) -> None:
        """Build the starter from the shipped defaults."""
        self.defaults = shipped_defaults_text()
        self.starter = starter_text(self.defaults)

    def test_it_parses_to_nothing_so_no_default_changes(self) -> None:
        """Every value is commented out."""
        self.assertEqual(tomllib.loads(self.starter), {}, msg="the starter sets no key")

    def test_loading_it_as_the_user_file_gives_the_settings_of_no_file(self) -> None:
        """The file is valid settings and moves no default."""
        with_file = load_settings(
            defaults_text=self.defaults, user_text=self.starter, account_home=HOME
        )
        without = load_settings(defaults_text=self.defaults, user_text=None, account_home=HOME)
        self.assertEqual(with_file, without, msg="the starter changes no setting")

    def test_every_key_of_the_defaults_is_there_commented_exactly_once(self) -> None:
        """Uncommenting the starter gives back the defaults, key for key and value for value."""
        restored = uncommented(self.starter)
        self.assertEqual(
            tomllib.loads(restored),
            tomllib.loads(self.defaults),
            msg="the commented keys are the defaults' keys, with the same values",
        )

    def test_the_explanations_of_the_defaults_are_kept(self) -> None:
        """A person reading the starter sees what each key means."""
        prose = [
            line
            for line in self.defaults.splitlines()
            if line.startswith("# ") and line.strip("# ")
        ]
        missing = [line for line in prose if line not in self.starter.splitlines()]
        self.assertEqual(missing, [], msg="comment lines of the defaults missing from the starter")

    def test_the_header_says_what_the_file_is_and_that_every_line_is_optional(self) -> None:
        """The first lines tell the reader how to use it."""
        head = "\n".join(self.starter.splitlines()[:6])
        self.assertIn("optional", head.lower(), msg="the file says its lines are optional")
        self.assertIn("settings.toml", head, msg="the file names itself")

    def test_the_text_is_deterministic_and_ends_with_a_newline(self) -> None:
        """Two builds are the same bytes."""
        self.assertEqual(starter_text(self.defaults), self.starter, msg="same input, same text")
        self.assertTrue(self.starter.endswith("\n"), msg="a final newline")


if __name__ == "__main__":
    unittest.main()
