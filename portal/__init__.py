"""A small web front door for running the suite on one shared machine.

People upload an input sheet, see a plain-language plan, press Start, and later
download one result sheet. The shared credentials live on the server, in its
environment; they are never typed into, stored by or shown in the browser.
"""

from .app import create_app

__all__ = ["create_app"]
