"""The text of the starter settings file: the shipped defaults, every one commented out."""

HEADER = (
    "# Optional settings of agentsd: this file is the settings.toml of your account.\n"
    "# Every setting below is optional and commented out, so the file changes nothing.\n"
    "# To change a value, remove the leading # of its line and edit the value; a key left\n"
    "# commented keeps its shipped default.\n"
    "# `agentsd config show --effective --explain` lists every value and where it comes from.\n"
    "#\n"
)


def starter_text(defaults_text: str) -> str:
    """Return the defaults as a settings file in which no setting is active.

    A line of prose keeps its `# ` and is explanation; any other line is a setting or a table
    header and gets a bare `#` in front, so a person removes one character to switch it on.
    """
    lines = [
        line if not line or line.startswith("#") else f"#{line}"
        for line in defaults_text.splitlines()
    ]
    return HEADER + "\n".join(lines) + "\n"
