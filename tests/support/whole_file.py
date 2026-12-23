"""Source that a child process runs to leave a file another process waits for.

A test waits for the file to exist and reads it at once, so the file has to appear whole. These
helpers return the writer as source, because the writer runs in a child of the test: sometimes one
with an empty environment, which cannot import this package.
"""


def python_writer(path: str, text: str, *, before_write: str = "pass") -> str:
    """Return one line of Python that writes the value of `text` to the file named by `path`.

    `path` and `text` are Python expressions. `before_write` runs after the file is opened and
    before anything is written to it, so a test can make the writer slow there.
    """
    return (
        f"_whole = {path}; _out = open(_whole + '.new', 'w'); {before_write}; "
        f"_out.write({text}); _out.close(); __import__('os').replace(_whole + '.new', _whole)"
    )
