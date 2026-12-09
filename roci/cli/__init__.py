"""The `roci` command line (CONTRACTS § 16). Entry point: `roci.cli.main(argv)`."""

from .client import Client, ClientError
from .main import main

__all__ = ["Client", "ClientError", "main"]
