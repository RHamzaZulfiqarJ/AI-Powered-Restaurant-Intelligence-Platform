"""The pipeline contract between the Python pipeline and the ASP.NET Core server
(Module 3.7). ``v1`` holds the message models, ``convert`` turns history rows into
messages, ``export`` writes the JSON Schemas and examples (``contracts/v1/``)."""

from restaurant_ai.contract.v1 import CONTRACT_VERSION, MAJOR

__all__ = ["CONTRACT_VERSION", "MAJOR"]
