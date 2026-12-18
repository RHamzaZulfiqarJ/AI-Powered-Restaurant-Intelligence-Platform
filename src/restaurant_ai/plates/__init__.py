"""Plates on tables: has food or empty (Module 4.2)."""

from restaurant_ai.plates.analyzer import (
    PlateAnalyzer,
    PlateState,
    PlateView,
    TablePlates,
)
from restaurant_ai.plates.config import PlatesConfig, load_plates_config
from restaurant_ai.plates.labels import (
    Box,
    EmptyEvidence,
    PlateLabel,
    empty_evidence,
    label_plate,
)
from restaurant_ai.plates.models import PlateModel, PlateModels

__all__ = [
    "Box",
    "EmptyEvidence",
    "PlateAnalyzer",
    "PlateLabel",
    "PlateModel",
    "PlateModels",
    "PlateState",
    "PlateView",
    "PlatesConfig",
    "TablePlates",
    "empty_evidence",
    "label_plate",
    "load_plates_config",
]
