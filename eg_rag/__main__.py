"""Keep python -m eg_rag as the public command entry point."""

from .api.cli import main


if __name__ == "__main__":
    raise SystemExit(main())
