"""Notifications: tell admins in Slack or any webhook that something needs them.

``messages`` builds what is sent, ``outbox`` queues it in the event's own
transaction, and ``delivery`` sends it from ``control`` copies.
"""
