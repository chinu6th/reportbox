"""Database access: adapters, guarded query service, MCP client and gateway (P2)."""
from .adapters import Catalog, available_adapters, create_adapter, dialect_for
from .gateway import DatabaseGateway, get_gateway, set_gateway

__all__ = [
    "Catalog", "DatabaseGateway", "available_adapters", "create_adapter",
    "dialect_for", "get_gateway", "set_gateway",
]
