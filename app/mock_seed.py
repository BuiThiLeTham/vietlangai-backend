"""Backward-compatible import path for local demo fixtures."""

from app.demo_seed import seed_demo_data as seed_mock_data

__all__ = ["seed_mock_data"]
