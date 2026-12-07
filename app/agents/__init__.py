"""Multi-agent layer. Importing this package registers the five core agents.

To add an agent: create a module with an @register'ed Agent subclass and import it here.
"""

from app.agents import actions, configuration, data_management, intelligence, operations  # noqa: F401
