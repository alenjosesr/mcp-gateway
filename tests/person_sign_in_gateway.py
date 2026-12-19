"""A gateway copy where ``fixed`` sign-ins count as signing in as the calling person.

No sign-in type acts as a person before release 4 (``user_account``,
``token_exchange``), so the Try it test that such a server is refused runs a
real gateway process with this one classification changed, and nothing else.
"""

from mcpgw.cli import main
from mcpgw.sign_in import types

types.SERVICE_LEVEL = types.SERVICE_LEVEL - {"fixed"}

if __name__ == "__main__":
    main(["serve"])
