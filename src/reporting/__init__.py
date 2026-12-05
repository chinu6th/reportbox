"""Deterministic reporting: dataset facts, charts, verification, PDF/CSV/XLSX delivery.

No LLM, RAG, agent or workflow imports (enforced by tests/unit/test_architecture.py),
so the PROD runtime can reuse everything here.
"""
from .charts import plot_data, render_chart, render_charts
from .dataset import mask_rows, profile
from .exports import ReportPackage, check_delivery_gate, deliver
from .verify import extract_numbers, verify_report

__all__ = ["ReportPackage", "check_delivery_gate", "deliver", "extract_numbers", "mask_rows", "plot_data",
           "profile", "render_chart", "render_charts", "verify_report"]
