"""Bridge to the ASP.NET Core server (Module 3.9).

* ``bridge.config`` — settings (``config/bridge.json``);
* ``bridge.outbox`` — the change log the server has not confirmed yet;
* ``bridge.bridge`` — the event sender and the live link.

Nothing is imported here: the API imports the settings at start-up, and the bridge
itself imports the API, so importing both from this package would be circular.
"""
