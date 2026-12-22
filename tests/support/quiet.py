"""An attention reader for a test that does not look at attention."""

from agents_dispatcher.application.attention import Attention


class NoAttention:
    """Looks at nothing and says nothing."""

    def read(self) -> Attention:
        """Return that attention was not looked at."""
        return None, ()
