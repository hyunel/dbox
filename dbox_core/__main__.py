from __future__ import annotations

import sys

from .cli import DboxApp


def main() -> None:
    sys.exit(DboxApp().run())


if __name__ == "__main__":
    main()
