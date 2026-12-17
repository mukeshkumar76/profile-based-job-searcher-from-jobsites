"""Verified job sources backed by official public APIs."""

from __future__ import annotations

from core.sources.adzuna import AdzunaSource
from core.sources.base import JobSource
from core.sources.employer_boards import EmployerBoardsSource
from core.sources.himalayas import HimalayasSource

SOURCE_REGISTRY = {
    "Direct employers": EmployerBoardsSource,
    "Remote jobs (Himalayas)": HimalayasSource,
    "Adzuna": AdzunaSource,
}

__all__ = [
    "JobSource",
    "SOURCE_REGISTRY",
    "AdzunaSource",
    "EmployerBoardsSource",
    "HimalayasSource",
]
