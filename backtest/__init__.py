"""Offline backtest for the Hermes worker. Replays historical bars through the live worker code.

Never imports anything that talks to the broker, never reads or writes ../state or the cloud.
"""
